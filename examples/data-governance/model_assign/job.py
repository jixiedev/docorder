"""Place every metric of the Hive and Tableau models on the expanded metric ontology.

The ontology is the expanded one from ``tableau_ontology`` (hive_ontology's roots
and members plus the ones the Tableau models added). It is fixed here: this job
only chooses members, it never adds one. Each model in ``.input/models.txt`` (Hive
or Tableau) gets one agent call that places each metric as ``assigned`` (a root
and member), ``no_fit`` (a business quantity no member covers), or
``not_business``. Earlier placements (hive_ontology for Hive models,
tableau_ontology for Tableau models) are passed as hints, because members added
later may fit better.

1. ``source``: one entity per model. Body: a JSON brief (kind, metric
   definitions, prior placements; Tableau context and Hive evidence).
2. ``assign_metrics`` (one agent call per model): the reply is validated against
   the ontology; a bad reply is sent back with the error.
3. ``combine``: ``final_root.csv``, ``root_member.csv``, ``root_member_assign.json``
   (Hive and Tableau models), ``unplaced_metrics.csv``, ``member_usage.csv``,
   ``model_assign_summary.json``.
4. ``publish_files``: writes them to ``runs/.staging``.

Rerunning skips models whose brief is unchanged. A model is redone when its yml,
the ontology, or the prior placements change. Failed models are recorded, not
retried, until ``--retry-failed`` is passed.

Usage:
    uv run python examples/data-governance/model_assign/job.py
    uv run python examples/data-governance/model_assign/job.py --retry-failed
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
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
# Claude Code in print mode: read-only tools, the prompt on stdin, the reply on stdout.
# CLAUDE_BIN names the executable when ``claude`` is not on PATH.
CLAUDE_TOOL = {
    "name": "claude",
    "run": [
        os.environ.get("CLAUDE_BIN", "").strip() or "claude",
        "-p",
        "--output-format",
        "text",
        "--allowedTools",
        "Read Grep Glob",
        "--disallowedTools",
        "Bash Edit Write NotebookEdit WebFetch WebSearch",
        # The briefs live under this job's runs/; the models under {workspace}.
        "--add-dir",
        str(JOB_ROOT),
    ],
    "prompt": "stdin",
}
TOOLS = {"cursor": CURSOR_TOOL, "claude": CLAUDE_TOOL}
ASSIGN = "assign_metrics"
HIVE_ONTOLOGY_FILES = ("final_root.csv", "root_member.csv", "root_member_assign.json")


def _repo() -> Path:
    raw = os.environ.get("DATA_GOVERNANCE_REPO", "").strip()
    if not raw:
        raise SystemExit(f"DATA_GOVERNANCE_REPO is required. Set it in {JOB_ROOT / '.env'}.")
    path = Path(raw).expanduser().resolve()
    if not (path / "semantic_layer" / "models").is_dir():
        raise SystemExit(f"DATA_GOVERNANCE_REPO has no semantic_layer/models: {path}")
    return path


def _dir(env: str, default: str) -> Path:
    raw = os.environ.get(env, "").strip() or default
    path = Path(raw).expanduser()
    return (path if path.is_absolute() else JOB_ROOT / path).resolve()


def _tableau_ontology_dir() -> Path:
    """tableau_ontology's output: the expanded ontology and the Tableau placements. Read only."""
    path = _dir("TABLEAU_ONTOLOGY_OUTPUT", "../tableau_ontology/runs/.staging")
    needed = ("expanded_final_root.csv", "expanded_root_member.csv", "tableau_metric_assign.csv")
    missing = [name for name in needed if not (path / name).is_file()]
    if missing:
        raise SystemExit(
            f"tableau_ontology output in {path} lacks {missing}. "
            "Run tableau_ontology first, or set TABLEAU_ONTOLOGY_OUTPUT."
        )
    return path


def _hive_ontology_dir() -> Path:
    """hive_ontology's output (the prior Hive placements). Read only.

    Like tableau_ontology: the folder itself, else its last subfolder (by name)
    that has all three files.
    """
    path = _dir("HIVE_ONTOLOGY_OUTPUT", "../hive_ontology/runs/.staging")
    if all((path / name).is_file() for name in HIVE_ONTOLOGY_FILES):
        return path
    epochs = [
        p
        for p in (sorted(path.iterdir()) if path.is_dir() else [])
        if all((p / name).is_file() for name in HIVE_ONTOLOGY_FILES)
    ]
    if not epochs:
        raise SystemExit(f"no hive_ontology output in {path}. Set HIVE_ONTOLOGY_OUTPUT.")
    return epochs[-1]


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


def build_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    repo = _repo()
    tableau = _tableau_ontology_dir()
    hive = _hive_ontology_dir()
    listing = os.environ.get("MODEL_ASSIGN_MODELS", "").strip() or str(
        JOB_ROOT / ".input" / "models.txt"
    )
    files = {
        "roots": str(tableau / "expanded_final_root.csv"),
        "members": str(tableau / "expanded_root_member.csv"),
    }
    job = Job("model_assign", output_root)

    # source: one entity per model. Body: the brief. Tag: model, ontology and prior shas.
    job.add_operator_node(
        "source",
        "source",
        config={
            "models_dir": str(repo / "semantic_layer" / "models"),
            "models": str(Path(listing).expanduser()),
            "hive_assign": str(hive / "root_member_assign.json"),
            "tableau_assign": str(tableau / "tableau_metric_assign.csv"),
            **files,
        },
    )

    # map: one agent call per model. Body: each metric's status, root, member.
    job.add_operator_node(
        ASSIGN,
        ASSIGN,
        upstream="source",
        parallelism=int(os.environ.get("MODEL_ASSIGN_PARALLELISM", "8")),
        config={
            **files,
            "workspace": str(repo / "semantic_layer"),
            "tool": _llm_tool(),
            "attempts": os.environ.get("MODEL_ASSIGN_ATTEMPTS", "3"),
            "timeout_seconds": os.environ.get("MODEL_ASSIGN_TIMEOUT", "1200"),
        },
    )

    # reduce: the output files.
    job.add_operator_node("combine", "combine", upstream=ASSIGN, config=files)

    # apply: write each file to runs/.staging.
    job.add_operator_node("publish_files", "publish_files", upstream="combine")
    return job


def drop_failed(job: Job, epoch: str) -> list[str]:
    """Delete failed assignment entities so the next run assigns them again."""
    epoch_dir = job.get_operator_node(ASSIGN).output_path / epoch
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
    parser = argparse.ArgumentParser(
        description="Place Hive and Tableau model metrics on the expanded ontology."
    )
    parser.add_argument("--epoch", default="expanded", help="Epoch name. Keep it fixed to resume.")
    parser.add_argument("--retry-failed", action="store_true", help="Assign failed models again.")
    args = parser.parse_args(argv)
    job = build_job()
    if args.retry_failed:
        print(f"retrying {len(drop_failed(job, args.epoch))} failed model(s)")
    # The source always re-reads the models. Entities whose inputs are unchanged are skipped.
    execute(job, args.epoch, start_from_scratch=True)
    summary = job.staging_path / "model_assign_summary.json"
    if summary.is_file():
        print(summary.read_text())


if __name__ == "__main__":
    main()
