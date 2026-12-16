"""Generate golden eval cases from the metric ontology: one question per member, answered by models.

Each row of the golden list (``.input/golden_rows.csv``, written by
``select_golden.py``) is one member of the ontology and one target model (Hive or
Tableau) whose metric sits on it, from ``model_assign``'s output. The agent writes
one case per row: a business question that leads to that member, the models that
answer it (the target first, plus any other model on the member that answers it
just as well), the Hive tables the answer reads, and reference SQL on those Hive
tables. The question must rule out the root's other members and its look-alike
roots.

1. ``source``: one entity per row. Body: a JSON brief (root, member, sibling
   members, look-alike roots, the target model and metric, the other models on
   the member).
2. ``write_case`` (one agent call per row): the reply is validated (format, no
   answer leak, the expected models come from this member's models and start
   with the target, the SQL reads only Hive tables). A bad reply is sent back
   with the error.
3. ``combine_cases``: ``{"models": [...], "cases": [...], "failed": [...]}``.
4. ``publish_eval``: ``runs/.staging/golden_query_eval.json``.

Rerunning skips rows whose brief is unchanged. Failed rows are recorded, not
retried, until ``--retry-failed`` is passed.

Usage:
    uv run python examples/data-governance/golden_query/select_golden.py
    uv run python examples/data-governance/golden_query/job.py
    uv run python examples/data-governance/golden_query/job.py --retry-failed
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
WRITE = "write_case"
ASSIGN_FILES = ("final_root.csv", "root_member.csv", "root_member_assign.json")


def _repo() -> Path:
    raw = os.environ.get("DATA_GOVERNANCE_REPO", "").strip()
    if not raw:
        raise SystemExit(f"DATA_GOVERNANCE_REPO is required. Set it in {JOB_ROOT / '.env'}.")
    path = Path(raw).expanduser().resolve()
    if not (path / "semantic_layer" / "models").is_dir():
        raise SystemExit(f"DATA_GOVERNANCE_REPO has no semantic_layer/models: {path}")
    return path


def _assign_dir() -> Path:
    """model_assign's output: the ontology and the placements of every model. Read only."""
    raw = os.environ.get("MODEL_ASSIGN_OUTPUT", "").strip() or "../model_assign/runs/.staging"
    path = Path(raw).expanduser()
    path = (path if path.is_absolute() else JOB_ROOT / path).resolve()
    missing = [name for name in ASSIGN_FILES if not (path / name).is_file()]
    if missing:
        raise SystemExit(
            f"model_assign output in {path} lacks {missing}. "
            "Run model_assign first, or set MODEL_ASSIGN_OUTPUT."
        )
    return path


def _golden_list() -> Path:
    raw = os.environ.get("GOLDEN_LIST", "").strip()
    return Path(raw).expanduser() if raw else JOB_ROOT / ".input" / "golden_rows.csv"


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


def build_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    repo = _repo()
    assign = _assign_dir()
    eval_models = [
        item.strip()
        for item in os.environ.get("GOLDEN_EVAL_MODELS", "MiniMax-M3").split(",")
        if item.strip()
    ]
    job = Job("golden_query", output_root)

    # source: one entity per golden row. Body: the JSON brief.
    job.add_operator_node(
        "source",
        "source",
        config={
            "models_dir": str(repo / "semantic_layer" / "models"),
            "golden": str(_golden_list()),
            "assign": str(assign),
        },
    )
    # map: one agent call per row. Body: a JSON report with the case or the errors.
    job.add_operator_node(
        WRITE,
        WRITE,
        upstream="source",
        parallelism=int(os.environ.get("GOLDEN_PARALLELISM", "8")),
        config={
            "workspace": str(repo / "semantic_layer"),
            "tool": _llm_tool(),
            "attempts": os.environ.get("GOLDEN_ATTEMPTS", "3"),
            "timeout_seconds": os.environ.get("GOLDEN_TIMEOUT", "900"),
            # Optional: a command that reads one SQL statement on stdin and exits 0 when
            # it compiles, 1 (error on stdout) when it does not.
            "sql_check": os.environ.get("GOLDEN_SQL_CHECK", ""),
        },
    )
    # reduce: {"models": [...], "cases": [...], "failed": [...]}, in golden-list order.
    job.add_operator_node(
        "combine_cases", "combine_cases", upstream=WRITE, config={"eval_models": eval_models}
    )
    # apply: write .staging/golden_query_eval.json.
    job.add_operator_node(
        "publish_eval",
        "publish",
        upstream="combine_cases",
        config={"filename": "golden_query_eval.json"},
    )
    return job


def drop_failed(job: Job, epoch: str) -> list[str]:
    """Delete failed rows so the next run writes them again."""
    epoch_dir = job.get_operator_node(WRITE).output_path / epoch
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
    parser = argparse.ArgumentParser(description="Write golden eval cases from the ontology.")
    parser.add_argument("--epoch", default="golden", help="Epoch name. Keep it fixed to resume.")
    parser.add_argument("--retry-failed", action="store_true", help="Write failed rows again.")
    args = parser.parse_args(argv)
    job = build_job()
    if args.retry_failed:
        print(f"retrying {len(drop_failed(job, args.epoch))} failed row(s)")
    execute(job, args.epoch, start_from_scratch=True)
    staged = job.staging_path / "golden_query_eval.json"
    if staged.is_file():
        payload = json.loads(staged.read_text())
        print(json.dumps({"cases": len(payload["cases"]), "failed": len(payload["failed"])}))


if __name__ == "__main__":
    main()
