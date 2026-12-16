from __future__ import annotations

import argparse
import os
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
# MiniMax Code client: prompt on stdin, answer on stdout.
MCODE_BIN = os.environ.get("MCODE_BIN") or ""
if not MCODE_BIN:
    installed = Path.home() / ".minimax-code" / "bin" / "mcode"
    MCODE_BIN = str(installed) if installed.is_file() else "mcode"
MCODE_MODEL = os.environ.get("MCODE_MODEL", "minimax/MiniMax-M3.1-Flash")
MCODE_TIMEOUT = os.environ.get("MCODE_TIMEOUT", "30m")
MINIMAX_TOOL = {
    "name": "minimax",
    "run": [
        MCODE_BIN,
        "exec",
        "--input", "-",
        "--cwd", "{workspace}",
        "--permission", "full",
        "--output-format", "text",
        "--model", MCODE_MODEL,
        "--timeout", MCODE_TIMEOUT,
    ],
    "prompt": "stdin",
}
# DOCORDER_LLM set to a key below selects that tool; anything else is treated
# as a preset name or file path by docorder.
TOOLS = {"cursor": CURSOR_TOOL, "minimax": MINIMAX_TOOL}
# LLM concurrency on map.
MAP_PARALLELISM = int(os.environ.get("HIVE_GOLDEN_QUERY_PARALLELISM", "8"))


def _model_home() -> str:
    raw = os.environ.get("HIVE_GOLDEN_QUERY_MODELS", "").strip()
    if not raw:
        raise SystemExit(
            "HIVE_GOLDEN_QUERY_MODELS is required. Set it in "
            f"{JOB_ROOT / '.env'} "
            "(e.g. HIVE_GOLDEN_QUERY_MODELS=/path/to/semantic_layer/models/hive)."
        )
    return str(Path(raw).expanduser().resolve())


def build_golden_eval_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    model_home = _model_home()
    incoming_raw = os.environ.get("HIVE_GOLDEN_QUERY_INPUT", "").strip()
    incoming = (
        str(Path(incoming_raw).expanduser().resolve())
        if incoming_raw
        else str(JOB_ROOT / ".input")
    )
    eval_models = [
        item.strip()
        for item in os.environ.get("GOLDEN_EVAL_MODELS", "MiniMax-M3").split(",")
        if item.strip()
    ]
    llm = {"workspace": str(JOB_ROOT), "tool": _llm_tool()}

    job = Job("golden_eval", output_root)

    # source: each directory under input is an entity (data + tag.json).
    # .input/golden_query_metrics/data is the golden metric CSV payload.
    job.add_operator_node("source", "source", config={"directory": incoming})

    # fanout: one entity per row ({db}__{model}__{metric}). Body is a clean JSON
    # brief: metric / member / root, model yml+sql paths, and sibling rows.
    # fingerprint.record hashes sql/yml so model-file changes regenerate the case.
    job.add_operator_node(
        "split_golden_metric",
        "split_golden_metric",
        upstream="source",
        config={"model_home": model_home},
    )

    # map: one LLM call per metric; read brief + model files, write one eval case.
    # Reply is validated first (format, answer must not appear in the question,
    # expected_output must be a table or table.metric); invalid replies retry.
    job.add_operator_node(
        "golden_case_writer",
        "golden_case_writer",
        upstream="split_golden_metric",
        parallelism=MAP_PARALLELISM,
        config=llm,
    )

    # reduce: fold into {"models": [...], "cases": [...]} in CSV row order;
    # dedupe case names.
    job.add_operator_node(
        "combine_golden_cases",
        "combine_golden_cases",
        upstream="golden_case_writer",
        config={"eval_models": eval_models},
    )

    # apply: write .staging/hive_golden_query_eval.json.
    job.add_operator_node(
        "publish_golden_eval",
        "publish",
        upstream="combine_golden_cases",
        config={"filename": "hive_golden_query_eval.json"},
    )
    return job


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Generate golden query eval cases with docorder.")
    parser.add_argument("--epoch", default="demo", help="Epoch name passed to execute.")
    parser.add_argument(
        "--from-scratch",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Clear prior outputs for this job before running (default: true).",
    )
    args = parser.parse_args(argv)
    execute(build_golden_eval_job(), args.epoch, start_from_scratch=args.from_scratch)


if __name__ == "__main__":
    main()
