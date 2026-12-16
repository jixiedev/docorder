"""Run one compiled Tableau prompt through the LLM tool, then check the model it wrote.

The agent writes ``semantic_layer/models/tableau/<project>/<workbook>/<stem>.sql``
and ``.yml`` in the data-governance repo. The check parses that model in an
isolated copy of the dbt project (the baseline ``job.py`` builds: Hive model
SQL, sources, time spine, plus this one model), so another model's errors
cannot hide or cause a failure here. Metric names that repeat across models
are not checked; the repo's review prompt resolves those afterwards.

The entity body is a JSON report. ``status`` is one of:

- ``generated``: the agent wrote both files and they passed the check.
- ``existing``: both files were there before this run and ``overwrite`` is off.
  They are checked and reported, never rewritten.
- ``blocked``: a Hive model the datasource reads is missing, or the catalog has no
  tables or no view SQL. The LLM is not called.
- ``failed``: every attempt failed. The files are removed from the repo and
  kept in the report. Rerun the job with ``--retry-failed`` to try again.

A failure is recorded instead of raised so one bad datasource does not stop
the rest of the run.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

from docorder.core.entity import Entity
from docorder.functions.map_function import MapFunction
from docorder.utils.errors import FatalError
from docorder.utils.llm_tool import LLMTool

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# The compiled prompt only names `<schema>/<table>.sql`, but some Hive model
# files follow the repo convention `<schema>/<schema>__<table>.sql`. Without
# this note the agent stops on the Hive check for those tables.
HIVE_NAMING_NOTE = """

## Note on Hive model file names

A Hive model may be named either `semantic_layer/models/hive/<schema>/<table>.sql` (+ `.yml`) or
`semantic_layer/models/hive/<schema>/<schema>__<table>.sql` (+ `.yml`). Either form counts as the
Hive model existing for the Step 1 check. The dbt model name is the file name without `.sql`, so
`ref()` the name of the file that exists (for example `{{ ref('wish__dim_all_merchants') }}`).
"""


class GenerateTableauModel(MapFunction):
    """Config keys:

    - ``repo``: data-governance repo root. Also the agent workspace.
    - ``tool``: LLM tool preset name, file path, or object (see ``LLMTool``).
    - ``work``: scratch directory for per-entity dbt targets and parse copies.
    - ``attempts``: LLM calls per datasource. Later calls get the check error. Default 2.
    - ``timeout_seconds``: limit for one LLM call. Default 1800.
    - ``overwrite``: ``"true"`` regenerates models that already exist. Default off.
    - ``pyenv_version``: ``PYENV_VERSION`` for dbt. Default ``3.10.0``.
    """

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.tag
        self._report: dict[str, Any] = {
            "model": tag.get("model"),
            "datasource": tag.get("datasource"),
        }
        sql, yml = Path(tag["sql"]), Path(tag["yml"])
        blocked = tag.get("blocked_reason")
        if blocked:
            self._report.update(status="blocked", error=blocked)
        elif sql.is_file() and yml.is_file() and not self._overwrite():
            problems = self._check(tag)
            self._report.update(status="existing", check_errors=problems)
        else:
            self._generate(source_entity.read_text(), tag)
        self._report["files"] = _hashes(sql, yml)
        target_entity.staging_data = json.dumps(self._report, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.carried_tag()
        tag["status"] = self._report["status"]
        tag["files"] = self._report["files"]
        target_entity.tag = tag

    # ---- generation -----------------------------------------------------

    def _generate(self, prompt: str, tag: dict[str, Any]) -> None:
        sql, yml = Path(tag["sql"]), Path(tag["yml"])
        attempts = int(self._props().get("attempts", 2))
        errors: list[str] = []
        for attempt in range(1, attempts + 1):
            for path in (sql, yml):
                path.unlink(missing_ok=True)
            text = prompt + HIVE_NAMING_NOTE
            if attempt > 1:
                text += _feedback(errors[-1])
            try:
                answer = self._run_agent(text, tag["model"])
            except _AgentError as exc:
                errors.append(str(exc))
                continue
            if not (sql.is_file() and yml.is_file()):
                written = [p.name for p in (sql, yml) if p.is_file()]
                errors.append(
                    f"the agent did not write both model files (written: {written or 'none'}). "
                    f"Agent output tail:\n{answer[-1500:]}"
                )
                continue
            problems = self._check(tag)
            if not problems:
                self._report.update(status="generated", attempts=attempt)
                if errors:
                    self._report["earlier_errors"] = errors
                return
            errors.append("\n".join(problems))
        kept = {p.name: p.read_text(encoding="utf-8") for p in (sql, yml) if p.is_file()}
        for path in (sql, yml):
            path.unlink(missing_ok=True)
        self._report.update(status="failed", attempts=attempts, errors=errors, removed_files=kept)

    def _run_agent(self, prompt: str, model: str) -> str:
        tool = LLMTool.resolve(self._props(), self.artifact)
        repo = self._repo()
        argv = [arg.replace("{workspace}", str(repo)) for arg in tool.run]
        if tool.prompt == "arg":
            argv.append(prompt)
            stdin = None
        else:
            stdin = prompt
        # Each agent runs `dbt parse` itself. A shared target/ corrupts the
        # manifest when agents run at once, so each gets its own.
        dbt_dir = self._work() / "agent" / model
        env = dict(os.environ)
        env.update(
            DBT_TARGET_PATH=str(dbt_dir / "target"),
            DBT_LOG_PATH=str(dbt_dir / "logs"),
            PYENV_VERSION=str(self._props().get("pyenv_version", "3.10.0")),
        )
        timeout = float(self._props().get("timeout_seconds", 1800))
        try:
            done = subprocess.run(
                argv,
                input=stdin,
                capture_output=True,
                text=True,
                cwd=repo,
                env=env,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise FatalError(f"{tool.name} executable is not on PATH: {argv[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise _AgentError(f"{tool.name} timed out after {timeout:.0f}s") from exc
        finally:
            shutil.rmtree(dbt_dir, ignore_errors=True)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip()
            raise _AgentError(f"{tool.name} exited {done.returncode}: {detail[-1500:]}")
        return done.stdout

    # ---- check ----------------------------------------------------------

    def _check(self, tag: dict[str, Any]) -> list[str]:
        """Problems with the written model. Empty means it passed."""
        model = tag["model"]
        sql, yml = Path(tag["sql"]), Path(tag["yml"])
        sql_text = sql.read_text(encoding="utf-8")
        problems: list[str] = []
        if re.search(r"\bsource\s*\(", _strip_jinja_comments(sql_text)):
            problems.append("the SQL uses source(); every FROM/JOIN must ref() a Hive model")
        try:
            doc = yaml.safe_load(yml.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            return problems + [f"the YAML does not load: {exc}"]
        names = [m.get("name") for m in (doc or {}).get("models", []) if isinstance(m, dict)]
        if model not in names:
            problems.append(f"the YAML has no model named {model} (found {names})")
        return problems + self._parse_isolated(tag, doc)

    def _parse_isolated(self, tag: dict[str, Any], doc: Any) -> list[str]:
        """Run ``dbt parse`` on the baseline project plus this one model.

        The baseline (built by ``job.py``) holds the Hive model SQL and a
        Jinja-escaped ``sources.yml``. Hive YAML is left out: it carries
        duplicate metric names and other errors of its own, and a Tableau
        model only needs the Hive nodes to resolve its ``ref()`` calls.
        """
        baseline = Path(str(self._props().get("baseline", "")))
        if not (baseline / "dbt_project.yml").is_file():
            raise FatalError(f"{self.operator_name}: baseline dbt project not found: {baseline}")
        model = tag["model"]
        root = self._work() / "parse" / model
        shutil.rmtree(root, ignore_errors=True)
        try:
            shutil.copytree(baseline, root, ignore=shutil.ignore_patterns("target", "logs"))
            rel = Path("models") / "tableau" / Path(tag["datasource"])
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tag["sql"], root / rel.with_suffix(".sql"))
            shutil.copy2(tag["yml"], root / rel.with_suffix(".yml"))
            env = dict(os.environ)
            env.update(
                DBT_TARGET_PATH=str(root / "target"),
                DBT_LOG_PATH=str(root / "logs"),
                PYENV_VERSION=str(self._props().get("pyenv_version", "3.10.0")),
            )
            try:
                done = subprocess.run(
                    ["dbt", "parse", "--no-partial-parse"],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=600,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return ["dbt parse timed out"]
            if done.returncode != 0:
                return ["dbt parse failed:\n" + _dbt_error(done.stdout + done.stderr)]
            return _manifest_problems(root / "target" / "manifest.json", model)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    # ---- config ---------------------------------------------------------

    def _props(self) -> dict[str, Any]:
        return self.environment.operator_props

    def _repo(self) -> Path:
        raw = self._props().get("repo")
        if not isinstance(raw, str) or not Path(raw).is_dir():
            raise FatalError(f"{self.operator_name}: repo must be an existing directory")
        return Path(raw)

    def _work(self) -> Path:
        raw = self._props().get("work")
        if not isinstance(raw, str) or not raw:
            raise FatalError(f"{self.operator_name}: work is required")
        path = Path(raw)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _overwrite(self) -> bool:
        return str(self._props().get("overwrite", "")).lower() in {"1", "true", "yes"}


class _AgentError(Exception):
    """One agent call failed. Another attempt may pass."""


def _feedback(error: str) -> str:
    return (
        "\n\n## Previous attempt failed\n\n"
        "An earlier attempt at this task did not pass the check below. Write both output files "
        "again from scratch and fix this problem. The same hard rules apply.\n\n"
        f"```\n{error[-3000:]}\n```\n"
    )


def _manifest_problems(path: Path, model: str) -> list[str]:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"dbt parse wrote no readable manifest: {exc}"]
    node = manifest.get("nodes", {}).get(f"model.semantic_layer.{model}")
    if node is None:
        return [f"dbt did not register model {model}"]
    problems = []
    if node.get("config", {}).get("materialized") != "view":
        problems.append(
            f"model is materialized as {node.get('config', {}).get('materialized')}, not view"
        )
    depends = node.get("depends_on", {}).get("nodes", [])
    if not depends:
        problems.append("model refs no Hive model")
    for dep in depends:
        target = manifest.get("nodes", {}).get(dep) or manifest.get("sources", {}).get(dep) or {}
        if not str(target.get("original_file_path", "")).startswith("models/hive/"):
            problems.append(f"model depends on {dep}, which is not a Hive model")
    if not any(
        sm.get("model", "").endswith(f"'{model}')")
        for sm in manifest.get("semantic_models", {}).values()
    ):
        problems.append("the YAML defines no semantic model on this model")
    return problems


def _dbt_error(output: str) -> str:
    """The error block plus any warning about the model.

    MetricFlow prints the reasons for "Semantic Manifest validation failed" as
    warning lines before the error. Warnings about Hive tests are noise here:
    the baseline drops Hive YAML, so their tests point at nothing.
    """
    lines = [_ANSI.sub("", line) for line in output.splitlines() if "keyring" not in line]
    start = next(
        (i for i, line in enumerate(lines) if "Encountered an error" in line or "[ERROR]" in line),
        None,
    )
    if start is None:
        return "\n".join(lines[-40:])
    warnings = [
        line
        for line in lines[:start]
        if "[WARNING]" in line and "depends on a node named" not in line
    ]
    return "\n".join(warnings + lines[start:])[-3000:]


def _strip_jinja_comments(text: str) -> str:
    return re.sub(r"\{#.*?#\}", "", text, flags=re.S)


def _hashes(*paths: Path) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths if path.is_file()
    }
