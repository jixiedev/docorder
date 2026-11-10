from __future__ import annotations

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
# MiniMax Code client on this machine: prompt on stdin, client reads/writes
# files in the workspace, answer on stdout. Tool loop, permissions, and retries
# are handled by the client.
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


def build_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    incoming_raw = os.environ.get("DBT_MODEL_INPUT", "").strip()
    incoming = (
        str(Path(incoming_raw).expanduser().resolve())
        if incoming_raw
        else str(JOB_ROOT / ".input")
    )
    docs_raw = os.environ.get("DBT_MODEL_DOCS", "").strip()
    doc_home = (
        str(Path(docs_raw).expanduser().resolve())
        if docs_raw
        else str(JOB_ROOT / "docs")
    )
    job = Job("dbt_model", output_root)
    staging = str(job.staging_path)

    # Each entity under .input maps to a table doc. Body is the input payload.
    # fingerprint.record hashes the doc; tags carry absolute paths.
    job.add_operator_node(
        "source",
        "source",
        config={"directory": incoming, "doc_home": doc_home},
    )

    # Render the prompt. Body is the prompt itself. The prompt references the
    # doc path and asks the model to create sql + yaml under staging.
    job.add_operator_node(
        "doc_to_generate_prompt",
        "doc_to_generate_prompt",
        upstream="source",
        config={"staging": staging},
    )

    # Hand the prompt to the LLM. After files are written, fingerprint.record
    # hashes sql and yaml separately.
    job.add_operator_node(
        "generate_model",
        "generate_model",
        upstream="doc_to_generate_prompt",
        config={"workspace": str(JOB_ROOT), "tool": _llm_tool(), "staging": staging},
    )

    # Review is not wired yet. Upstream is generate_model; rerun only when
    # sql/yaml hashes change.
    # job.add_operator_node("doc_to_review_prompt", "doc_to_review_prompt", upstream="generate_model")
    return job


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


def main() -> None:
    execute(build_job(), "demo", start_from_scratch=True)


if __name__ == "__main__":
    main()
