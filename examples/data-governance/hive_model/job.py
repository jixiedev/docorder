"""Generate Hive dbt models from the Hive table documentation.

Each line of the table list (``.input/tables.txt`` by default) names one Hive
table documented at ``<repo>/documentation/llm_generated/hive/<schema>/<table>.md``.

1. ``source``: one entity per table. Body: the table doc. Tag: input paths and hashes.
2. ``compile_prompt``: the physical-table prompt, compiled with the repo's
   jsonnet templates. No LLM call. Body: the prompt.
3. ``generate_hive_model``: the LLM agent runs the prompt and writes the model
   to ``runs/.staging/models/hive/<schema>/<model>.sql`` and ``.yml``.
   ``fingerprint.record`` hashes those files into the tag.

Rerunning skips tables that are already done. A table is redone when its doc,
fields JSON, jsonnet source, or the prompt templates change.

Usage:
    uv run python examples/data-governance/hive_model/job.py
"""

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
TOOLS = {"cursor": CURSOR_TOOL}


def _repo() -> str:
    raw = os.environ.get("DATA_GOVERNANCE_REPO", "").strip()
    if not raw:
        raise SystemExit(f"DATA_GOVERNANCE_REPO is required. Set it in {JOB_ROOT / '.env'}.")
    path = Path(raw).expanduser().resolve()
    if not (path / "documentation" / "llm_generated" / "hive").is_dir():
        raise SystemExit(f"DATA_GOVERNANCE_REPO has no documentation/llm_generated/hive: {path}")
    return str(path)


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


def build_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    repo = _repo()
    listing = os.environ.get("HIVE_MODEL_TABLES", "").strip() or str(
        JOB_ROOT / ".input" / "tables.txt"
    )
    job = Job("hive_model", output_root)

    # source: one entity per listed table. Body: the table doc. Tag: paths and
    # the sha of the doc, fields JSON, jsonnet source, and prompt templates.
    job.add_operator_node(
        "source",
        "source",
        config={"repo": repo, "tables": str(Path(listing).expanduser())},
    )

    # map: compile the physical-table prompt with the repo's jsonnet. No LLM.
    job.add_operator_node(
        "compile_prompt", "compile_prompt", upstream="source", config={"repo": repo}
    )

    # map: one agent call per table. Output: runs/.staging/models/hive/<schema>/
    # <model>.sql and .yml, hashed into the tag by fingerprint.record.
    job.add_operator_node(
        "generate_hive_model",
        "generate_hive_model",
        upstream="compile_prompt",
        parallelism=int(os.environ.get("HIVE_MODEL_PARALLELISM", "8")),
        config={"repo": repo, "tool": _llm_tool()},
    )
    return job


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Generate Hive dbt models with docorder.")
    parser.add_argument("--epoch", default="hive", help="Epoch name. Keep it fixed to resume.")
    args = parser.parse_args(argv)
    # The source always re-reads the list and docs. Entities whose inputs are
    # unchanged are skipped.
    execute(build_job(), args.epoch, start_from_scratch=True)


if __name__ == "__main__":
    main()
