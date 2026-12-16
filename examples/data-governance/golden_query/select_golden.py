"""Choose the golden rows and write them to ``.input/golden_rows.csv``.

One row is one member of the ontology and one target model whose metric sits on
it. The choice is deterministic and makes no LLM call. It reads model_assign's
output (``final_root.csv``, ``root_member.csv``, ``root_member_assign.json``) and
hive_ontology's members (to tell the members the Tableau models added).

A model metric is a candidate answer for its member when it was placed with
``high`` confidence and a ``related_ratio`` of at least ``--min-ratio``. Members
are split by which kinds of model answer them:

- ``hive_only``: only Hive models;
- ``tableau_only``: only Tableau models;
- ``both``: Hive and Tableau models. The target alternates between the two kinds.

Each group gets up to ``--per-group`` rows. Within a group, roots take turns
(default member first, then members the Tableau models added, then the rest), with at
most ``--per-root`` rows per root, so the set spreads across the ontology. The
target is the candidate with the highest ``related_ratio``, then the model with
the fewest metrics on that member (so the expected metric is clear inside it).

Usage:
    uv run python examples/data-governance/golden_query/select_golden.py
    uv run python examples/data-governance/golden_query/select_golden.py --per-group 40
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

from job import JOB_ROOT, _assign_dir

COLUMNS = (
    "row_id",
    "coverage",
    "target_kind",
    "root_id",
    "member_id",
    "member_origin",
    "target_path",
    "target_model",
    "target_metric",
    "target_answer",
    "candidates",
)
GROUPS = ("hive_only", "tableau_only", "both")


def answer_id(model: dict, metric: str) -> str:
    """How an agent names a model's metric: ``<table>.<metric>``.

    A Hive model is its Hive table; a Tableau model is ``semantic_bi.<model>``.
    """
    table = model.get("hive_table") if model["kind"] == "hive" else f"{model['database']}.{model['model']}"
    return f"{table}.{metric}"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Choose the golden rows.")
    parser.add_argument("--per-group", type=int, default=50, help="Rows per coverage group.")
    parser.add_argument("--per-root", type=int, default=2, help="Rows per root in each group.")
    parser.add_argument("--min-ratio", type=float, default=0.8, help="Lowest related_ratio of a candidate.")
    parser.add_argument(
        "--hive-members",
        default=str(JOB_ROOT.parent / "hive_ontology" / "runs" / ".staging"),
        help="hive_ontology output (folder or its newest complete subfolder), to mark original members.",
    )
    parser.add_argument("--output", default=str(JOB_ROOT / ".input" / "golden_rows.csv"))
    args = parser.parse_args(argv)

    assign = _assign_dir()
    members = {(m["root_id"], m["member_id"]): m for m in _read(assign / "root_member.csv")}
    root_order = [r["root_id"] for r in _read(assign / "final_root.csv")]
    original = _original_members(Path(args.hive_members))
    models = json.loads((assign / "root_member_assign.json").read_text(encoding="utf-8"))["models"]

    candidates: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for model in models:
        on_member: dict[tuple[str, str], int] = defaultdict(int)
        for m in model["metrics"]:
            on_member[(m["root_id"], m["member_id"])] += 1
        for m in model["metrics"]:
            key = (m["root_id"], m["member_id"])
            if key not in members or m["confidence"] != "high" or m["related_ratio"] < args.min_ratio:
                continue
            candidates[key].append(
                {
                    "kind": model["kind"],
                    "path": model["path"],
                    "model": model["model"],
                    "metric": m["metric"],
                    "answer": answer_id(model, m["metric"]),
                    "ratio": m["related_ratio"],
                    "same_member_metrics": on_member[key],
                }
            )

    grouped: dict[str, dict[str, list[tuple[str, str]]]] = {g: defaultdict(list) for g in GROUPS}
    for key, items in candidates.items():
        kinds = {c["kind"] for c in items}
        group = "both" if kinds == {"hive", "tableau"} else f"{kinds.pop()}_only"
        grouped[group][key[0]].append(key)

    rows: list[dict] = []
    for group in GROUPS:
        by_root = grouped[group]
        for keys in by_root.values():
            keys.sort(key=lambda k: (members[k]["is_default"] != "Y", k in original, k[1]))
        picked: list[tuple[str, str]] = []
        for turn in range(args.per_root):
            for root_id in [r for r in root_order if r in by_root]:
                if len(picked) >= args.per_group:
                    break
                if turn < len(by_root[root_id]):
                    picked.append(by_root[root_id][turn])
        for index, key in enumerate(picked):
            items = candidates[key]
            target_kind = (
                ("hive" if index % 2 == 0 else "tableau") if group == "both" else group.removesuffix("_only")
            )
            target = sorted(
                (c for c in items if c["kind"] == target_kind),
                key=lambda c: (-c["ratio"], c["same_member_metrics"], c["model"], c["metric"]),
            )[0]
            rows.append(
                {
                    "row_id": f"{len(rows) + 1:03d}",
                    "coverage": group,
                    "target_kind": target_kind,
                    "root_id": key[0],
                    "member_id": key[1],
                    "member_origin": "hive" if key in original else "tableau",
                    "target_path": target["path"],
                    "target_model": target["model"],
                    "target_metric": target["metric"],
                    "target_answer": target["answer"],
                    "candidates": len(items),
                }
            )

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    counts = {g: sum(r["coverage"] == g for r in rows) for g in GROUPS}
    print(f"{len(rows)} rows -> {out} {counts}")


def _original_members(path: Path) -> set[tuple[str, str]]:
    folders = [path, *sorted((p for p in path.iterdir() if p.is_dir()), reverse=True)] if path.is_dir() else []
    for folder in folders:
        if (folder / "root_member.csv").is_file():
            return {(m["root_id"], m["member_id"]) for m in _read(folder / "root_member.csv")}
    raise SystemExit(f"no hive_ontology root_member.csv in {path}")


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return [{k: (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(handle, delimiter="|")]


if __name__ == "__main__":
    main()
