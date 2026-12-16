"""Helpers shared by the tableau_ontology operator homes.

Operator homes load this file with ``load_shared()`` in their ``primary.py``.
It reads the hive_ontology output (``final_root.csv`` and ``root_member.csv``,
pipe-delimited with a header line), runs the LLM agent with a timeout, and
parses the JSON object in its reply. Member ids are unique within a root, not
across roots, so members are keyed by ``(root_id, member_id)``.
"""

from __future__ import annotations

import csv
import io
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import jinja2

from docorder.utils.errors import FatalError
from docorder.utils.llm_tool import LLMTool

ID = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
KINDS = ("amount", "count", "rate", "duration", "score")
ROOT_COLUMNS = ("root_id", "root_zh", "kind", "definition", "not_a", "aliases")
MEMBER_COLUMNS = (
    "root_id",
    "member_id",
    "member_zh",
    "definition",
    "is_default",
    "scope_filter",
    "time_basis",
    "attribution",
    "aliases",
)
# Status of one Tableau metric after assignment.
STATUSES = ("existing_member", "new_member", "new_root", "not_business")


class Invalid(Exception):
    """The reply is not valid. The message goes back to the agent."""


class AgentError(Exception):
    """The agent process failed (exit code or timeout)."""


def read_table(path: Path) -> list[dict[str, str]]:
    """Rows of a pipe-delimited CSV with a header line."""
    text = path.read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(text), delimiter="|")
    return [{k: (v or "").strip() for k, v in row.items() if k} for row in reader]


def read_table_columns(path: Path) -> list[str]:
    """The header of a pipe-delimited CSV."""
    with path.open(encoding="utf-8") as handle:
        return [c.strip() for c in handle.readline().rstrip("\n").split("|")]


def write_table(columns: tuple[str, ...] | list[str], rows: list[dict[str, Any]]) -> str:
    """Pipe-delimited CSV text. ``|`` and newlines inside values become spaces."""
    lines = ["|".join(columns)]
    for row in rows:
        cells = [" ".join(str(row.get(c, "")).replace("|", "/").split()) for c in columns]
        lines.append("|".join(cells))
    return "\n".join(lines) + "\n"


def ontology(props: dict[str, Any]) -> tuple[dict[str, dict], dict[tuple[str, str], dict]]:
    """Existing roots by ``root_id`` and members by ``(root_id, member_id)``."""
    roots = {row["root_id"]: row for row in read_table(_path(props, "roots"))}
    members = {
        (row["root_id"], row["member_id"]): row for row in read_table(_path(props, "members"))
    }
    return roots, members


def _path(props: dict[str, Any], key: str) -> Path:
    raw = props.get(key)
    if not isinstance(raw, str) or not raw:
        raise FatalError(f"config {key} is required")
    path = Path(raw)
    if not path.is_file():
        raise FatalError(f"config {key} not found: {path}")
    return path


def render(template: str, values: dict[str, Any]) -> str:
    env = jinja2.Environment(
        undefined=jinja2.StrictUndefined, autoescape=False, keep_trailing_newline=True
    )
    return env.from_string(template).render(**values)


def run_agent(function, prompt: str) -> str:
    """Run the configured LLM tool in ``workspace`` with ``timeout_seconds``."""
    props = function.environment.operator_props
    tool = LLMTool.resolve(props, function.artifact)
    cwd = Path(props["workspace"])
    argv = [arg.replace("{workspace}", str(cwd)) for arg in tool.run]
    stdin: str | None = prompt
    if tool.prompt == "arg":
        argv.append(prompt)
        stdin = None
    timeout = int(props.get("timeout_seconds", 1200))
    try:
        done = subprocess.run(
            argv, input=stdin, capture_output=True, text=True, cwd=cwd, timeout=timeout, check=False
        )
    except FileNotFoundError as exc:
        raise FatalError(f"{tool.name} executable is not on PATH: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise AgentError(f"{tool.name} timed out after {timeout}s") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()
        raise AgentError(f"{tool.name} exited {done.returncode}: {detail[-1500:]}")
    return done.stdout


def ask(function, prompt: str, validate) -> tuple[Any, list[str], int]:
    """Call the agent until ``validate(parsed_reply)`` passes.

    Returns ``(result, errors, attempts)``. ``result`` is None when every
    attempt failed. A rejected reply is sent back with the error.
    """
    attempts = int(function.environment.operator_props.get("attempts", 3))
    errors: list[str] = []
    for attempt in range(1, attempts + 1):
        text = prompt
        if errors:
            text += (
                "\n\n## Your previous reply was rejected\n\n"
                f"{errors[-1]}\n\nFix that and return the whole JSON object again.\n"
            )
        try:
            return validate(parse(run_agent(function, text))), errors, attempt
        except (Invalid, AgentError) as exc:
            errors.append(str(exc))
    return None, errors, attempts


def parse(reply: str) -> dict:
    fenced = re.search(r"```(?:json)?\s*\n(.*?)```", reply, re.DOTALL)
    body = fenced.group(1) if fenced else reply
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        raise Invalid(f"the reply has no JSON object. Reply tail: {reply[-500:]}")
    try:
        payload = json.loads(body[start : end + 1])
    except json.JSONDecodeError as exc:
        raise Invalid(f"the reply JSON is invalid: {exc}") from exc
    if not isinstance(payload, dict):
        raise Invalid("the reply is not a JSON object")
    return payload


def text(value: Any) -> str:
    """One line of text. A list (such as aliases) becomes a comma-separated string."""
    if isinstance(value, list):
        value = ", ".join(" ".join(str(item).split()) for item in value if str(item).strip())
    return " ".join(str(value or "").split())


def check_id(value: Any, what: str) -> str:
    if not isinstance(value, str) or not ID.match(value):
        raise Invalid(f"{what} {value!r} must be lower snake_case (a-z, 0-9, _), 2-64 characters")
    return value


def check_member(raw: Any, what: str) -> dict[str, str]:
    """A member definition without root_id and member_id."""
    if not isinstance(raw, dict):
        raise Invalid(f"{what} must be an object")
    member = {key: text(raw.get(key)) for key in MEMBER_COLUMNS[2:]}
    for key in ("member_zh", "definition"):
        if not member[key]:
            raise Invalid(f"{what}.{key} is empty")
    if member["is_default"] not in ("Y", "N"):
        member["is_default"] = "N"
    return member


def check_root(raw: Any, what: str) -> dict[str, str]:
    """A root definition without root_id."""
    if not isinstance(raw, dict):
        raise Invalid(f"{what} must be an object")
    root = {key: text(raw.get(key)) for key in ROOT_COLUMNS[1:]}
    for key in ("root_zh", "definition"):
        if not root[key]:
            raise Invalid(f"{what}.{key} is empty")
    if root["kind"] not in KINDS:
        raise Invalid(f"{what}.kind {root['kind']!r} must be one of {list(KINDS)}")
    return root
