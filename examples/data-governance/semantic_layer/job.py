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
# LLM concurrency on map/fanout. optimizer_root must stay at 1 (threads would
# edit the same patch file concurrently).
MAP_PARALLELISM = int(os.environ.get("SEMANTIC_LAYER_PARALLELISM", "8"))


def _require_path(env_name: str) -> str:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        raise SystemExit(
            f"{env_name} is required. Set it in {JOB_ROOT / '.env'} "
            f"(e.g. {env_name}=/path/to/semantic_layer/models/hive)."
        )
    return str(Path(raw).expanduser().resolve())


def _model_home() -> str:
    return _require_path("SEMANTIC_LAYER_MODELS")


def _incoming() -> str:
    raw = os.environ.get("SEMANTIC_LAYER_INPUT", "").strip()
    if raw:
        return str(Path(raw).expanduser().resolve())
    return str(JOB_ROOT / ".input")


def build_root_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    model_home = _model_home()
    incoming = _incoming()
    job = Job("raw_root", output_root)

    # Input db+table maps to model_home/{db}/{table}.sql and .yml.
    # Entity body is the input payload. fingerprint.record hashes both files;
    # tags carry absolute paths.
    job.add_operator_node(
        "source",
        "source",
        config={"directory": incoming, "model_home": model_home},
    )

    # map: one JSON per model with a metrics[] list.
    job.add_operator_node(
        "librarian",
        "librarian",
        upstream="source",
        parallelism=MAP_PARALLELISM,
    )

    # reduce: one LLM call over all model JSON → raw_root body.
    job.add_operator_node(
        "taxonomist_root",
        "taxonomist_root",
        upstream="librarian",
        config={
            "output": "raw_root",
            "workspace": str(JOB_ROOT),
            "tool": _llm_tool(),
        },
    )

    # apply: shared publish home; config.filename → .staging/raw_root.csv.
    job.add_operator_node(
        "publish",
        "publish",
        upstream="taxonomist_root",
        config={"filename": "raw_root.csv"},
    )
    return job


def build_root_refine_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    model_home = _model_home()
    incoming = _incoming()
    llm = {"workspace": str(JOB_ROOT), "tool": _llm_tool()}

    job = Job("refine_root", output_root)

    # Same source as raw_root: fingerprint.record hashes sql/yml; tags carry paths.
    job.add_operator_node(
        "source",
        "source",
        config={"directory": incoming, "model_home": model_home},
    )

    # map: one LLM call per model. Prompt edits .staging/raw_root_patch_log.csv
    # in place. record hashes the patch file; depend hashes raw_root.csv so a
    # root-table change reruns. parallelism=1 avoids concurrent edits. Models
    # whose upstream and root-table hashes are unchanged are skipped.
    job.add_operator_node(
        "optimizer_root",
        "optimizer_root",
        upstream="source",
        parallelism=1,
        config=llm,
    )

    # reduce: one LLM call reads patch log + raw_root.csv → final_root body.
    # Both files are in fingerprint.depend; any model hash change or file change
    # triggers a rerun.
    job.add_operator_node(
        "merge_root",
        "merge_root",
        upstream="optimizer_root",
        config=llm,
    )

    # apply: write .staging/final_root.csv without overwriting raw_root.csv.
    job.add_operator_node(
        "publish_final",
        "publish",
        upstream="merge_root",
        config={"filename": "final_root.csv"},
    )
    return job


def build_root_assigner_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    model_home = _model_home()
    incoming = _incoming()
    llm = {"workspace": str(JOB_ROOT), "tool": _llm_tool()}
    catalog = output_root / ".staging" / "final_root.csv"

    job = Job("root_assigner", output_root)

    # Dedicated source. fingerprint.record hashes sql, yml, and final_root.csv.
    # Root-table changes force a rerun. Node is not named "source" so it does
    # not write into the other jobs' runs/source. A config fingerprint fully
    # replaces the home fingerprint, so sql/yml must be listed here too.
    job.add_operator_node(
        "source_assign",
        "source",
        config={
            "directory": incoming,
            "model_home": model_home,
            "catalog": str(catalog),
            "fingerprint": {
                "record": {
                    "{model_home}/{db}/{table}.sql": "",
                    "{model_home}/{db}/{table}.yml": "",
                    "{catalog}": "",
                }
            },
        },
    )

    # map: one LLM call per model; body is that model's assignment JSON.
    # final_root.csv hash is in fingerprint.depend → root-table change reruns.
    job.add_operator_node(
        "root_assigner",
        "root_assigner",
        upstream="source_assign",
        parallelism=MAP_PARALLELISM,
        config=llm,
    )

    # reduce: fold per-model JSON into {"models": [...]}.
    job.add_operator_node("reduce_assigner", "reduce_assigner", upstream="root_assigner")

    # apply: write .staging/root_assign.json.
    job.add_operator_node(
        "publish_assigner",
        "publish",
        upstream="reduce_assigner",
        config={"filename": "root_assign.json"},
    )

    # fanout: split by root_id, skip unassigned. Entity body includes that
    # root's row from the root table. final_root.csv is in fingerprint.depend,
    # so a root-table change reruns even if assignment JSON is unchanged.
    job.add_operator_node(
        "extract_root",
        "extract_root",
        upstream="reduce_assigner",
        parallelism=MAP_PARALLELISM,
    )

    # map: one LLM call per root; body is that root's member CSV.
    job.add_operator_node(
        "taxonomist_member",
        "taxonomist_member",
        upstream="extract_root",
        parallelism=MAP_PARALLELISM,
        config=llm,
    )

    # reduce: concatenate into one CSV with a single header.
    job.add_operator_node(
        "combine_root_member",
        "combine_root_member",
        upstream="taxonomist_member",
    )

    # apply: write .staging/root_member.csv.
    job.add_operator_node(
        "publish_root_member",
        "publish",
        upstream="combine_root_member",
        config={"filename": "root_member.csv"},
    )
    return job


def build_member_attribute_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    model_home = _model_home()
    incoming = _incoming()
    llm = {"workspace": str(JOB_ROOT), "tool": _llm_tool()}
    staging = output_root / ".staging"
    root_assign = staging / "root_assign.json"
    root_member = staging / "root_member.csv"

    job = Job("member_attribute", output_root)

    # fingerprint.record hashes sql, yml, root_assign.json, and root_member.csv.
    job.add_operator_node(
        "source_member",
        "source_member",
        config={
            "directory": incoming,
            "model_home": model_home,
            "root_assign": str(root_assign),
            "root_member": str(root_member),
        },
    )

    job.add_operator_node(
        "assign_member",
        "assign_member",
        upstream="source_member",
        parallelism=MAP_PARALLELISM,
        config=llm,
    )

    job.add_operator_node(
        "combine_assign_member",
        "combine_assign_member",
        upstream="assign_member",
    )

    job.add_operator_node(
        "publish_assign_member",
        "publish",
        upstream="combine_assign_member",
        config={"filename": "root_member_assign.json"},
    )
    return job


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


_JOBS = {
    "raw_root": build_root_job,
    "refine": build_root_refine_job,
    "assign": build_root_assigner_job,
    "member_attribute": build_member_attribute_job,
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run semantic layer docorder jobs.")
    parser.add_argument(
        "job",
        choices=tuple(_JOBS),
        help="Pipeline stage: raw_root → refine → assign → member_attribute.",
    )
    parser.add_argument("--epoch", default="demo", help="Epoch name passed to execute.")
    parser.add_argument(
        "--from-scratch",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Clear prior outputs for this job before running (default: true).",
    )
    args = parser.parse_args(argv)
    execute(_JOBS[args.job](), args.epoch, start_from_scratch=args.from_scratch)


if __name__ == "__main__":
    main()
