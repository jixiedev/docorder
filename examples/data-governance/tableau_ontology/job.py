"""Expand the metric ontology (roots and members) with the Tableau dbt models.

Starts from the output of the ``hive_ontology`` job: its roots
(``final_root.csv``), members (``root_member.csv``), and the member of every
Hive model metric (``root_member_assign.json``). Reads every Tableau model under
``<repo>/semantic_layer/models/tableau`` and writes proposals to this job's
``runs/.staging``. hive_ontology's files are never written.

1. ``assign_metrics`` (one agent call per model): each Tableau metric is an
   existing member, a new member of an existing root, a new root, or not a
   business metric.
2. ``propose_roots`` (one agent call): proposed roots from all models are merged
   into one list, or mapped onto existing roots.
3. ``propose_members`` (one agent call per root): proposed members are merged,
   or mapped onto existing members.
4. ``combine``: review files. See ``.op_home/combine/primary.py``.

Rerunning skips models that are already done. A model is redone when its
``.yml`` or hive_ontology's output changes. Failed models are recorded, not retried,
until ``--retry-failed`` is passed. A root or member merge whose agent calls all
failed keeps the proposals unmerged; ``--retry-failed`` redoes those too.

Usage:
    uv run python examples/data-governance/tableau_ontology/job.py
    uv run python examples/data-governance/tableau_ontology/job.py --retry-failed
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
TOOLS = {"cursor": CURSOR_TOOL}
ASSIGN = "assign_metrics"


def _repo() -> Path:
    raw = os.environ.get("DATA_GOVERNANCE_REPO", "").strip()
    if not raw:
        raise SystemExit(f"DATA_GOVERNANCE_REPO is required. Set it in {JOB_ROOT / '.env'}.")
    path = Path(raw).expanduser().resolve()
    if not (path / "semantic_layer" / "models" / "tableau").is_dir():
        raise SystemExit(f"DATA_GOVERNANCE_REPO has no semantic_layer/models/tableau: {path}")
    return path


HIVE_ONTOLOGY_FILES = ("final_root.csv", "root_member.csv", "root_member_assign.json")


def _hive_ontology_dir() -> Path:
    """The hive_ontology output this job starts from. Read only.

    ``HIVE_ONTOLOGY_OUTPUT`` names the folder; a relative path is relative to
    this job. It defaults to hive_ontology's ``runs/.staging``. When the files
    are kept in one subfolder per epoch there, the last subfolder (by name)
    that has all three files is used.
    """
    raw = os.environ.get("HIVE_ONTOLOGY_OUTPUT", "").strip() or "../hive_ontology/runs/.staging"
    path = Path(raw).expanduser()
    path = (path if path.is_absolute() else JOB_ROOT / path).resolve()
    if _has_outputs(path):
        return path
    epochs = [p for p in sorted(path.iterdir()) if _has_outputs(p)] if path.is_dir() else []
    if not epochs:
        raise SystemExit(
            f"no hive_ontology output ({', '.join(HIVE_ONTOLOGY_FILES)}) in {path} "
            "or its subfolders. Run hive_ontology first, or set HIVE_ONTOLOGY_OUTPUT."
        )
    return epochs[-1]


def _has_outputs(path: Path) -> bool:
    return all((path / name).is_file() for name in HIVE_ONTOLOGY_FILES)


def _llm_tool() -> str | dict:
    configured = os.environ.get("DOCORDER_LLM", "").strip()
    if configured:
        return TOOLS.get(configured, configured)
    return CURSOR_TOOL


def build_job(root: Path | None = None) -> Job:
    output_root = JOB_ROOT / "runs" if root is None else root
    repo = _repo()
    ontology = _hive_ontology_dir()
    listing = os.environ.get("TABLEAU_ONTOLOGY_MODELS", "").strip() or str(
        JOB_ROOT / ".input" / "models.txt"
    )
    parallelism = int(os.environ.get("TABLEAU_ONTOLOGY_PARALLELISM", "8"))
    files = {
        "roots": str(ontology / "final_root.csv"),
        "members": str(ontology / "root_member.csv"),
        "hive_assign": str(ontology / "root_member_assign.json"),
    }
    llm = {
        "workspace": str(repo / "semantic_layer"),
        "tool": _llm_tool(),
        "attempts": os.environ.get("TABLEAU_ONTOLOGY_ATTEMPTS", "3"),
        "timeout_seconds": os.environ.get("TABLEAU_ONTOLOGY_TIMEOUT", "1200"),
    }
    job = Job("tableau_ontology", output_root)

    # source: one entity per Tableau model. Body: Tableau context and every
    # metric definition. Tag: model sha and ontology sha.
    job.add_operator_node(
        "source",
        "source",
        config={
            "models_dir": str(repo / "semantic_layer" / "models" / "tableau"),
            "models": str(Path(listing).expanduser()),
            **files,
        },
    )

    # map: one agent call per model. Body: each metric's status, root, member,
    # and any proposed root/member.
    job.add_operator_node(
        ASSIGN, ASSIGN, upstream="source", parallelism=parallelism, config={**files, **llm}
    )

    # reduce: every metric row from every model, plus failed models.
    job.add_operator_node("collect", "collect", upstream=ASSIGN)

    # map over the one collected entity: one agent call merges proposed roots.
    job.add_operator_node(
        "propose_roots",
        "propose_roots",
        upstream="collect",
        config={**files, **llm, "work": str(output_root / ".work")},
    )

    # fanout: one entity per root, plus "unassigned-metrics".
    job.add_operator_node("split_root", "split_root", upstream="propose_roots", config=files)

    # map: one agent call per root that has proposed members.
    job.add_operator_node(
        "propose_members",
        "propose_members",
        upstream="split_root",
        parallelism=parallelism,
        config={**files, **llm},
    )

    # reduce: the review files.
    job.add_operator_node(
        "combine",
        "combine",
        upstream="propose_members",
        config={**files, "min_workbooks": os.environ.get("TABLEAU_ONTOLOGY_MIN_WORKBOOKS", "1")},
    )

    # apply: write each review file to runs/.staging.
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


def drop_unreviewed(job: Job, epoch: str) -> list[str]:
    """Delete merge results that fell back after every agent attempt failed.

    A failed root or member merge keeps the proposals unmerged and is stored
    like a success, so without this a rerun would keep the fallback.
    """
    dropped = []
    for node, flag in (
        ("propose_roots", "roots_reviewed"),
        ("propose_members", "members_reviewed"),
    ):
        epoch_dir = job.get_operator_node(node).output_path / epoch
        for data in sorted(epoch_dir.glob("*/data")):
            try:
                reviewed = json.loads(data.read_text(encoding="utf-8")).get(flag, True)
            except ValueError:
                reviewed = False
            if reviewed is False:
                shutil.rmtree(data.parent)
                dropped.append(f"{node}/{data.parent.name}")
    return dropped


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Propose ontology roots and members from Tableau models."
    )
    parser.add_argument("--epoch", default="tableau", help="Epoch name. Keep it fixed to resume.")
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Assign failed models and redo merges that fell back.",
    )
    args = parser.parse_args(argv)
    job = build_job()
    if args.retry_failed:
        print(f"retrying {len(drop_failed(job, args.epoch))} failed model(s)")
        print(f"redoing {len(drop_unreviewed(job, args.epoch))} merge(s) that fell back")
    # combine reads its settings (min_workbooks) from config, which the change
    # check does not see; it calls no agent, so it always reruns.
    shutil.rmtree(job.get_operator_node("combine").output_path / args.epoch, ignore_errors=True)
    # The source always re-reads the models. Entities whose inputs are
    # unchanged are skipped.
    execute(job, args.epoch, start_from_scratch=True)
    summary = job.staging_path / "tableau_ontology_summary.json"
    if summary.is_file():
        payload = json.loads(summary.read_text())
        print(json.dumps({k: v for k, v in payload.items() if not isinstance(v, list)}))


if __name__ == "__main__":
    main()
