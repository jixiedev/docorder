"""Fold every root's result into the review files. Nothing here calls the agent.

The body is ``{"files": {name: text}}``; ``publish_files`` writes each file to
the job staging directory. hive_ontology's files are only read, never written.

- ``tableau_metric_assign.csv``: one row per Tableau metric with its final root and member.
- ``proposed_root.csv``: new roots, in the ``final_root.csv`` columns plus support.
- ``proposed_member.csv``: new members, in the ``root_member.csv`` columns plus support.
- ``member_usage.csv``: how many Tableau metrics and workbooks use each existing member.
- ``expanded_final_root.csv`` / ``expanded_root_member.csv``: hive_ontology's rows
  followed by the proposed roots whose support meets ``min_workbooks``, all
  members of those roots (one marked default), and the new members of existing
  roots whose own support meets ``min_workbooks``, in hive_ontology's columns. These are drafts to review next to hive_ontology's
  ``final_root.csv`` and ``root_member.csv``.

Member ids are unique within a root, so members are counted by ``(root_id, member_id)``.
- ``tableau_ontology_summary.json``: counts and failures.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from docorder.functions.reduce_function import ReduceFunction


def _shared():
    name = "tableau_ontology_shared"
    if name not in sys.modules:
        path = Path(__file__).resolve().parent.parent / "_shared" / "ontology.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


S = _shared()
ASSIGN_COLUMNS = (
    "model",
    "datasource",
    "project",
    "workbook",
    "metric",
    "label",
    "status",
    "root_id",
    "member_id",
    "confidence",
    "evidence",
)
SUPPORT = ("metrics", "workbooks", "strength")


class Combine(ReduceFunction):
    """Config keys: ``roots``, ``members`` (ontology CSVs), ``min_workbooks`` (default 1)."""

    def transform_data(self, sources, target):
        props = self.environment.operator_props
        min_workbooks = int(props.get("min_workbooks", 1))
        roots, members = S.ontology(props)
        root_columns = list(S.read_table_columns(Path(props["roots"])))
        member_columns = list(S.read_table_columns(Path(props["members"])))

        rows, failed, unreviewed = [], [], []
        proposed_roots, proposed_members = {}, []
        roots_reviewed = True
        for source in sorted(sources, key=lambda item: item.name):
            body = json.loads(source.read_text())
            rows.extend(body["rows"])
            roots_reviewed = roots_reviewed and body.get("roots_reviewed", True)
            if "root_id" not in body:
                failed = body["failed"]
                continue
            if not body.get("members_reviewed", True):
                unreviewed.append(body["root_id"])
            if body["is_new_root"]:
                proposed_roots[body["root_id"]] = body["root"]
            proposed_members.extend(body["proposed_members"])

        root_support = _support(rows, lambda r: r.get("root_id"))
        root_rows = []
        for root_id, root in sorted(proposed_roots.items()):
            support = root_support.get(root_id, {"metrics": 0, "workbooks": 0})
            root_rows.append(
                {
                    **root,
                    "root_id": root_id,
                    **support,
                    "strength": _strength(support, min_workbooks),
                }
            )
        for member in proposed_members:
            member["strength"] = _strength(member, min_workbooks)
        proposed_members.sort(key=lambda m: (m["root_id"], -m.get("workbooks", 0), m["member_id"]))

        usage = _support(
            [r for r in rows if r["status"] == "existing_member"],
            lambda r: (r["root_id"], r["member_id"]),
        )
        usage_rows = [
            {
                "root_id": m["root_id"],
                "member_id": m["member_id"],
                **usage.get((m["root_id"], m["member_id"]), {"metrics": 0, "workbooks": 0}),
            }
            for m in members.values()
        ]

        strong_roots = {r["root_id"] for r in root_rows if r["strength"] == "proposed"}
        expanded_roots = list(roots.values()) + [
            r for r in root_rows if r["root_id"] in strong_roots
        ]
        # A new root in the draft brings all its members: the root already met
        # min_workbooks, and its members are split thinner than it is. Members
        # of existing roots still need min_workbooks themselves.
        new_root_members = [m for m in proposed_members if m["root_id"] in strong_roots]
        _ensure_default(new_root_members)
        expanded_members = (
            list(members.values())
            + [m for m in proposed_members if m["root_id"] in roots and m["strength"] == "proposed"]
            + new_root_members
        )
        rows.sort(key=lambda r: (r["datasource"], r["metric"]))
        statuses = Counter(r["status"] for r in rows)
        summary = {
            "metrics": len(rows),
            "by_status": dict(sorted(statuses.items())),
            "models_failed": len(failed),
            "existing_roots": len(roots),
            "existing_members": len(members),
            "proposed_roots": len(root_rows),
            "proposed_roots_strong": len(strong_roots),
            "proposed_members": len(proposed_members),
            "proposed_members_strong": sum(m["strength"] == "proposed" for m in proposed_members),
            "existing_members_used": sum(1 for u in usage_rows if u["metrics"]),
            "min_workbooks": min_workbooks,
            "roots_reviewed": roots_reviewed,
            "roots_with_unreviewed_members": unreviewed,
            "failed_models": failed,
        }
        self._summary = {k: v for k, v in summary.items() if not isinstance(v, list)}
        files = {
            "tableau_metric_assign.csv": S.write_table(ASSIGN_COLUMNS, rows),
            "proposed_root.csv": S.write_table([*S.ROOT_COLUMNS, *SUPPORT], root_rows),
            "proposed_member.csv": S.write_table([*S.MEMBER_COLUMNS, *SUPPORT], proposed_members),
            "member_usage.csv": S.write_table(
                ("root_id", "member_id", "metrics", "workbooks"), usage_rows
            ),
            "expanded_final_root.csv": S.write_table(root_columns, expanded_roots),
            "expanded_root_member.csv": S.write_table(member_columns, expanded_members),
            "tableau_ontology_summary.json": json.dumps(summary, ensure_ascii=False, indent=2)
            + "\n",
        }
        target.staging_data = json.dumps({"files": files}, ensure_ascii=False) + "\n"

    def transform_props(self, sources, target):
        target.tag = dict(self._summary)


def _support(rows: list[dict], key) -> dict:
    """Metrics and distinct workbooks per ``key(row)``. Rows whose key is empty are skipped."""
    metrics: Counter = Counter()
    workbooks: dict = defaultdict(set)
    for row in rows:
        value = key(row)
        if value:
            metrics[value] += 1
            workbooks[value].add((row["project"], row["workbook"]))
    return {k: {"metrics": metrics[k], "workbooks": len(workbooks[k])} for k in metrics}


def _ensure_default(members: list[dict]) -> None:
    """Give each root exactly one ``is_default=Y`` member: the most-used one when none is set."""
    by_root: dict[str, list[dict]] = defaultdict(list)
    for member in members:
        by_root[member["root_id"]].append(member)
    for group in by_root.values():
        if not any(m.get("is_default") == "Y" for m in group):
            top = max(
                group,
                key=lambda m: (m.get("workbooks", 0), m.get("metrics", 0), m["member_id"]),
            )
            top["is_default"] = "Y"


def _strength(support: dict, min_workbooks: int) -> str:
    """``proposed`` when enough workbooks use it, else ``weak`` (listed, not drafted)."""
    return "proposed" if support.get("workbooks", 0) >= min_workbooks else "weak"
