"""One agent call per golden row. The body is a JSON report with one validated case.

``status`` is ``written`` (``case`` holds the eval case) or ``failed`` (every
attempt failed; ``errors`` lists why). A reply that does not validate is sent
back to the agent with the error. A failure is recorded instead of raised so one
bad row does not stop the rest of the run.

A case: ``name``, ``query``, ``expected_models`` (answers of the form
``<table>.<metric>``: the target first, then other models on the member that
answer the question just as well), ``expected_tables`` (Hive tables the
reference SQL reads) and ``expected_sql`` (one Trino statement on those tables).
The row's root, member, coverage and target kind are added from the brief.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from docorder.core.entity import Entity
from docorder.functions.impl.template_to_llm import prompt_values, render_template, workspace
from docorder.functions.map_function import MapFunction
from docorder.utils.errors import FatalError
from docorder.utils.llm_tool import LLMTool

CASE_KEYS = ("name", "query", "expected_models", "expected_tables", "expected_sql")
NAME = re.compile(r"^[a-z][a-z0-9_]{2,79}$")
TABLE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
SQL_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
FORMAT_SENTENCE = (
    "Reply with only the metric in the form {database}.{table}.{metric}. "
    "Do not wrap it in markdown fences and do not add any other text."
)


class _Invalid(Exception):
    """The reply is not a valid case. The message goes back to the agent."""


class _AgentError(Exception):
    """The agent process failed (exit code or timeout)."""


class WriteCase(MapFunction):
    """Config keys: ``workspace``, ``tool``, ``attempts`` (default 3), ``timeout_seconds`` (default 900),
    ``sql_check`` (optional command line; see :func:`_check_sql`)."""

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        brief = json.loads(source_entity.read_text())
        values = prompt_values(self, source=source_entity, target=target_entity)
        prompt = render_template(self, self.artifact.read_text(self._props()["template"]), values, source_entity.name)
        report: dict[str, Any] = {
            "row_id": brief["row_id"],
            "root_id": brief["root"]["root_id"],
            "member_id": brief["member"]["member_id"],
            "target": brief["target"]["answer"],
        }
        errors: list[str] = []
        attempts = int(self._props().get("attempts", 3))
        for attempt in range(1, attempts + 1):
            text = prompt if not errors else prompt + _feedback(errors[-1])
            try:
                case = _validate(_parse(self._run_agent(text)), brief)
                _check_sql(self._props().get("sql_check") or "", case["expected_sql"])
            except (_Invalid, _AgentError) as exc:
                errors.append(str(exc))
                continue
            report.update(status="written", attempts=attempt, case=case)
            if errors:
                report["earlier_errors"] = errors
            break
        else:
            report.update(status="failed", attempts=attempts, errors=errors)
        self._report = report
        target_entity.staging_data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.carried_tag()
        tag["status"] = self._report["status"]
        target_entity.tag = tag

    def _run_agent(self, prompt: str) -> str:
        tool = LLMTool.resolve(self._props(), self.artifact)
        cwd = workspace(self)
        argv = [arg.replace("{workspace}", str(cwd)) for arg in tool.run]
        stdin: str | None = prompt
        if tool.prompt == "arg":
            argv.append(prompt)
            stdin = None
        timeout = int(self._props().get("timeout_seconds", 900))
        try:
            done = subprocess.run(
                argv, input=stdin, capture_output=True, text=True, cwd=cwd, timeout=timeout, check=False
            )
        except FileNotFoundError as exc:
            raise FatalError(f"{tool.name} executable is not on PATH: {argv[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise _AgentError(f"{tool.name} timed out after {timeout}s") from exc
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip()
            raise _AgentError(f"{tool.name} exited {done.returncode}: {detail[-1500:]}")
        return done.stdout

    def _props(self) -> dict[str, Any]:
        return self.environment.operator_props


def _check_sql(command: str, sql: str) -> None:
    """Run the optional ``sql_check`` command with ``sql`` on stdin.

    Exit 0: the SQL compiles. Exit 1: it does not; stdout (the engine's error)
    goes back to the agent. Any other exit: the check itself is broken, which
    stops the job instead of failing the SQL.
    """
    if not command.strip():
        return
    try:
        done = subprocess.run(
            shlex.split(command), input=sql, capture_output=True, text=True, timeout=300, check=False
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise FatalError(f"sql_check failed to run: {exc}") from exc
    if done.returncode == 0:
        return
    detail = (done.stdout or done.stderr or "").strip()[-1500:]
    if done.returncode == 1:
        raise _Invalid(
            f"expected_sql does not compile on Trino: {detail}. Check the column types "
            "(compare dates with dates and strings with strings) and that every column "
            "exists in the table you read; inline any column the model SQL derives."
        )
    raise FatalError(f"sql_check exited {done.returncode}: {detail}")


def _feedback(error: str) -> str:
    return f"\n\n## Your previous reply was rejected\n\n{error}\n\nFix that and return the whole JSON object again.\n"


def _parse(reply: str) -> dict:
    fenced = re.search(r"```(?:json)?\s*\n(.*?)```", reply, re.DOTALL)
    body = fenced.group(1) if fenced else reply
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        raise _Invalid(f"the reply has no JSON object. Reply tail: {reply[-500:]}")
    try:
        payload = json.loads(body[start : end + 1])
    except json.JSONDecodeError as exc:
        raise _Invalid(f"the reply JSON is invalid: {exc}") from exc
    if not isinstance(payload, dict):
        raise _Invalid("the reply is not a JSON object")
    return payload


def _validate(case: dict, brief: dict) -> dict:
    """Return a clean case, or raise ``_Invalid``."""
    missing = [key for key in CASE_KEYS if key not in case]
    if missing:
        raise _Invalid(f"the case is missing {missing}")
    target = brief["target"]

    name = case["name"]
    if not isinstance(name, str) or not NAME.match(name):
        raise _Invalid(f"name {name!r} must be lower snake_case, 3-80 characters")

    query = case["query"]
    if not isinstance(query, str) or not query.strip():
        raise _Invalid("query is empty")
    query = " ".join(query.split())
    if not query.endswith(FORMAT_SENTENCE):
        raise _Invalid(f"query must end with exactly: {FORMAT_SENTENCE}")

    answers = [m["answer"] for m in brief["member_models"]]
    expected = case["expected_models"]
    if not isinstance(expected, list) or not expected or not all(isinstance(a, str) for a in expected):
        raise _Invalid("expected_models must be a non-empty list of answers")
    expected = list(dict.fromkeys(a.strip() for a in expected))
    if expected[0] != target["answer"]:
        raise _Invalid(f"expected_models must start with the target {target['answer']!r}")
    unknown = [a for a in expected if a not in answers]
    if unknown:
        raise _Invalid(f"expected_models {unknown} are not answers in member_models")

    lowered = query.lower()
    leaks = {"semantic_bi"}
    for answer in expected:
        table, metric = answer.rsplit(".", 1)
        base = table.split(".", 1)[1]
        leaks.update({answer, table, base})
        if "__" in base:
            leaks.add(base.rsplit("__", 1)[-1])
        if "_" in metric:
            leaks.add(metric)
    leaks.add(target["model"])
    for leaked in sorted(leaks):
        if leaked and leaked.lower() in lowered and ("_" in leaked or "." in leaked):
            raise _Invalid(f"query leaks the answer {leaked!r}; describe it in business words instead")

    tables = case["expected_tables"]
    if not isinstance(tables, list) or not tables or not all(isinstance(t, str) for t in tables):
        raise _Invalid("expected_tables must be a non-empty list of {database}.{table}")
    tables = list(dict.fromkeys(t.strip().lower() for t in tables))
    bad = [t for t in tables if not TABLE.match(t) or t.startswith("semantic_bi.")]
    if bad:
        raise _Invalid(f"expected_tables must be Hive tables as {{database}}.{{table}}, got {bad}")
    if target["kind"] == "hive":
        if tables[0] != target["hive_table"].lower():
            raise _Invalid(f"expected_tables must start with the target's Hive table {target['hive_table']!r}")
    else:
        physical = [t.lower() for t in (target.get("tableau") or {}).get("physical_tables") or []]
        # physical_tables can miss a table the model SQL reads (by name or by ref()).
        model_sql = Path(target["sql"]).read_text(encoding="utf-8").lower() if target.get("sql") else ""
        outside = [
            t for t in tables if t not in physical and t not in model_sql and t.split(".", 1)[1] not in model_sql
        ]
        if outside:
            raise _Invalid(
                f"expected_tables {outside} are neither in the target's physical_tables {physical} "
                "nor read by its SQL"
            )

    sql = case["expected_sql"]
    if not isinstance(sql, str) or not sql.strip():
        raise _Invalid("expected_sql is empty")
    sql = sql.strip().rstrip(";").strip()
    if sql.startswith("```"):
        raise _Invalid("expected_sql must not be fenced")
    if not SQL_START.match(sql):
        raise _Invalid("expected_sql must be one SELECT or WITH statement")
    if ";" in sql:
        raise _Invalid("expected_sql must be a single statement")
    sql_lower = sql.lower()
    if "semantic_bi" in sql_lower:
        raise _Invalid("expected_sql must read Hive tables, not semantic_bi")
    for marker in ("Dimension(", "{{", "}}", "{%", "ref(", "source("):
        if marker in sql:
            raise _Invalid(f"expected_sql has unresolved dbt syntax {marker!r}")
    unread = [t for t in tables if t not in sql_lower]
    if unread:
        raise _Invalid(f"expected_sql does not read {unread} from expected_tables")

    return {
        "name": name,
        "query": query,
        "coverage": brief["coverage"],
        "target_kind": target["kind"],
        "root_id": brief["root"]["root_id"],
        "member_id": brief["member"]["member_id"],
        "expected_models": expected,
        "expected_tables": tables,
        "expected_sql": sql,
    }
