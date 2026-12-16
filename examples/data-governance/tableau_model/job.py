"""Generate dbt models for Tableau datasources from the compiled datasource prompts.

Each line of the datasource list (``.input/datasources.txt`` by default) names
one compiled prompt under
``<repo>/semantic_layer/prompts/prompt_released/tableau``. The LLM agent writes
``<repo>/semantic_layer/models/tableau/<project>/<workbook>/<stem>.sql`` and
``.yml``. Each model is then parsed in an isolated copy of the dbt project.

Rerunning skips datasources that are already done. A datasource is redone when
its prompt, catalog, or any Hive model it reads changes. Failed ones are
recorded, not retried, until ``--retry-failed`` is passed.

Usage:
    uv run python examples/data-governance/tableau_model/job.py
    uv run python examples/data-governance/tableau_model/job.py --retry-failed
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from dotenv import load_dotenv

from docorder.core.job import Job
from docorder.core.runner import execute

JOB_ROOT = Path(__file__).resolve().parent
load_dotenv(JOB_ROOT / ".env")
# Fall back to ./.op_home when DOCORDER_HOMES is unset in .env.
os.environ.setdefault("DOCORDER_HOMES", str(JOB_ROOT / ".op_home"))

CURSOR_TOOL = {
    "name": "cursor",
    "run": [
        "cursor",
        "agent",
        "--print",
        "--force",
        "--approve-mcps",
        "--trust",
        "--sandbox",
        "disabled",
        "--workspace",
        "{workspace}",
    ],
    "prompt": "stdin",
}
TOOLS = {"cursor": CURSOR_TOOL}
GENERATE = "generate_tableau_model"


def _repo() -> str:
    raw = os.environ.get("DATA_GOVERNANCE_REPO", "").strip()
    if not raw:
        raise SystemExit(f"DATA_GOVERNANCE_REPO is required. Set it in {JOB_ROOT / '.env'}.")
    path = Path(raw).expanduser().resolve()
    if not (path / "semantic_layer" / "dbt_project.yml").is_file():
        raise SystemExit(f"DATA_GOVERNANCE_REPO has no semantic_layer/dbt_project.yml: {path}")
    return str(path)


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


def build_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    repo = _repo()
    listing = os.environ.get("TABLEAU_MODEL_DATASOURCES", "").strip() or str(
        JOB_ROOT / ".input" / "datasources.txt"
    )
    job = Job("tableau_model", output_root)

    # source: one entity per listed datasource. Body is the compiled prompt.
    # The tag carries output paths and the hash of every Hive model it reads.
    job.add_operator_node(
        "source",
        "source",
        config={"repo": repo, "datasources": str(Path(listing).expanduser())},
    )

    # map: one agent call per datasource, then an isolated dbt parse of the
    # new model. Body is a JSON report with the status.
    job.add_operator_node(
        GENERATE,
        GENERATE,
        upstream="source",
        parallelism=int(os.environ.get("TABLEAU_MODEL_PARALLELISM", "8")),
        config={
            "repo": repo,
            "tool": _llm_tool(),
            "work": str(output_root / ".work"),
            "baseline": str(_baseline_dir(output_root)),
            "attempts": os.environ.get("TABLEAU_MODEL_ATTEMPTS", "2"),
            "timeout_seconds": os.environ.get("TABLEAU_MODEL_TIMEOUT", "1800"),
            "overwrite": os.environ.get("TABLEAU_MODEL_OVERWRITE", ""),
        },
    )

    # reduce: counts by status plus every failed, blocked, or flagged model.
    job.add_operator_node("summarize", "summarize", upstream=GENERATE)

    # apply: write .staging/tableau_model_summary.json.
    job.add_operator_node(
        "publish_summary",
        "publish",
        upstream="summarize",
        config={"filename": "tableau_model_summary.json"},
    )
    return job


def _baseline_dir(output_root: Path) -> Path:
    return output_root / ".work" / "baseline"


def build_baseline(repo: str, dest: Path) -> None:
    """Build the dbt project each new model is parsed against, and check it parses.

    It holds ``dbt_project.yml``, ``macros/``, ``groups.yml``, every Hive model
    ``.sql``, and ``sources.yml`` with ``{{``/``{%`` escaped (some source
    descriptions quote Airflow Jinja such as ``{{ macros.ds_add(ds, 1) }}``,
    which dbt cannot render). Hive YAML is left out because it has duplicate
    metric names that stop ``dbt parse`` before it reaches the new model. The
    exception is the YAML that declares the MetricFlow time spine.
    """
    project = Path(repo) / "semantic_layer"
    shutil.rmtree(dest, ignore_errors=True)
    (dest / "models").mkdir(parents=True)
    shutil.copy2(project / "dbt_project.yml", dest / "dbt_project.yml")
    shutil.copytree(project / "macros", dest / "macros")
    groups = project / "models" / "groups.yml"
    if groups.is_file():
        shutil.copy2(groups, dest / "models" / "groups.yml")
    sources = (project / "models" / "sources.yml").read_text(encoding="utf-8")
    sources = re.sub(r"\{\{|\}\}|\{%|%\}", lambda m: " ".join(m.group(0)), sources)
    (dest / "models" / "sources.yml").write_text(sources, encoding="utf-8")
    shutil.copytree(
        project / "models" / "hive",
        dest / "models" / "hive",
        ignore=lambda folder, names: [
            n for n in names if n.endswith(".yml") and not _is_time_spine(Path(folder) / n)
        ],
    )
    env = dict(os.environ)
    env.update(
        DBT_TARGET_PATH=str(dest / "target"),
        DBT_LOG_PATH=str(dest / "logs"),
        PYENV_VERSION=os.environ.get("PYENV_VERSION", "3.10.0"),
    )
    done = subprocess.run(
        ["dbt", "parse", "--no-partial-parse"],
        cwd=dest,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise SystemExit(f"baseline dbt project at {dest} does not parse:\n{done.stdout[-3000:]}")
    shutil.rmtree(dest / "target", ignore_errors=True)
    shutil.rmtree(dest / "logs", ignore_errors=True)


def _is_time_spine(path: Path) -> bool:
    """MetricFlow needs the time spine YAML, so the baseline keeps that one Hive YAML."""
    return "time_spine:" in path.read_text(encoding="utf-8")


def drop_failed(job: Job, epoch: str) -> list[str]:
    """Delete failed map entities so the next run generates them again."""
    epoch_dir = job.get_operator_node(GENERATE).output_path / epoch
    dropped = []
    for tag_file in sorted(epoch_dir.glob("*/tag.json")):
        try:
            status = json.loads(tag_file.read_text(encoding="utf-8")).get("status")
        except ValueError:
            status = None
        if status == "failed":
            shutil.rmtree(tag_file.parent)
            dropped.append(tag_file.parent.name)
    return dropped


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Generate Tableau dbt models with docorder.")
    parser.add_argument("--epoch", default="tableau", help="Epoch name. Keep it fixed to resume.")
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Generate datasources whose last attempt failed again.",
    )
    args = parser.parse_args(argv)
    job = build_job()
    build_baseline(_repo(), _baseline_dir(job.root_path))
    if args.retry_failed:
        dropped = drop_failed(job, args.epoch)
        print(f"retrying {len(dropped)} failed datasource(s)")
    # The source always re-reads the list, prompts, and Hive models. Map
    # entities whose inputs are unchanged are skipped.
    execute(job, args.epoch, start_from_scratch=True)
    summary = job.staging_path / "tableau_model_summary.json"
    if summary.is_file():
        print(json.dumps(json.loads(summary.read_text())["counts"]))


if __name__ == "__main__":
    main()
