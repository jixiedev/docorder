"""Fold every model's placements into the output files. Nothing here calls the agent.

The body is ``{"files": {name: text}}``; ``publish_files`` writes each file to the
job staging directory.

- ``final_root.csv`` / ``root_member.csv``: the ontology the metrics were placed on,
  copied, so the three files below always belong together.
- ``root_member_assign.json``: ``{"models": [...]}``, Hive models first, then Tableau
  models. Each model has ``model``, ``kind`` (``hive``/``tableau``), ``database``,
  ``path``, ``model_description``, ``hive_table`` (Hive) or ``tableau`` (Tableau), and
  ``metrics``: its ``assigned`` metrics with ``root_id``, ``member_id``,
  ``related_ratio``, ``agg``, ``kind``, ``confidence``, ``metric_description``,
  ``evidence``. The same shape as hive_ontology's file, plus the model fields.
- ``unplaced_metrics.csv``: the ``no_fit`` and ``not_business`` metrics, to review.
- ``member_usage.csv``: for each member, how many Hive and Tableau model metrics sit on it.
- ``model_assign_summary.json``: counts, changes against the prior placements, failures.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from docorder.functions.reduce_function import ReduceFunction
from docorder.utils.errors import FatalError


def _shared():
    name = "model_assign_shared"
    if name not in sys.modules:
        path = Path(__file__).resolve().parent.parent / "_shared" / "ontology.py"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


S = _shared()
METRIC_KEYS = (
    "metric",
    "label",
    "root_id",
    "member_id",
    "related_ratio",
    "agg",
    "kind",
    "confidence",
    "metric_description",
    "evidence",
)
UNPLACED_COLUMNS = ("kind", "model", "path", "metric", "label", "status", "confidence", "evidence")
USAGE_COLUMNS = ("root_id", "member_id", "hive_metrics", "tableau_metrics", "hive_models", "tableau_models")


class Combine(ReduceFunction):
    """Config keys: ``roots``, ``members`` (the ontology CSVs)."""

    def transform_data(self, sources, target):
        props = self.environment.operator_props
        roots_path, members_path = Path(props["roots"]), Path(props["members"])
        _, members = S.ontology(props)

        reports, failed = [], []
        for source in sources:
            try:
                report = json.loads(source.read_text())
            except ValueError:
                failed.append({"model": source.name, "last_error": "unreadable report"})
                continue
            if report.get("status") != "assigned":
                errors = report.get("errors") or [""]
                failed.append(
                    {"model": report.get("model"), "kind": report.get("kind"),
                     "last_error": str(errors[-1])[:2000]}
                )
                continue
            reports.append(report)
        if not reports:
            raise FatalError(f"{self.operator_name}: no model was assigned")
        reports.sort(key=lambda r: (r["kind"] != "hive", r["path"]))

        models, unplaced = [], []
        usage: dict[tuple[str, str], Counter] = {key: Counter() for key in members}
        usage_models: dict[tuple[str, str], dict[str, set]] = {
            key: {"hive": set(), "tableau": set()} for key in members
        }
        status_counts: dict[str, Counter] = {"hive": Counter(), "tableau": Counter()}
        changes: dict[str, Counter] = {"hive": Counter(), "tableau": Counter()}
        for report in reports:
            kind = report["kind"]
            entry: dict[str, Any] = {
                "model": report["model"],
                "kind": kind,
                "database": report["database"],
                "path": report["path"],
                "model_description": report["description"],
            }
            if kind == "hive":
                entry["hive_table"] = report["hive_table"]
            else:
                entry["tableau"] = report["tableau"]
            entry["metrics"] = []
            for row in report["metrics"]:
                status_counts[kind][row["status"]] += 1
                changes[kind][_change(row)] += 1
                if row["status"] != "assigned":
                    unplaced.append({"kind": kind, "model": report["model"], "path": report["path"], **row})
                    continue
                entry["metrics"].append({key: row[key] for key in METRIC_KEYS})
                key = (row["root_id"], row["member_id"])
                usage[key][kind] += 1
                usage_models[key][kind].add(report["model"])
            models.append(entry)

        usage_rows = [
            {
                "root_id": root_id,
                "member_id": member_id,
                "hive_metrics": usage[(root_id, member_id)]["hive"],
                "tableau_metrics": usage[(root_id, member_id)]["tableau"],
                "hive_models": len(usage_models[(root_id, member_id)]["hive"]),
                "tableau_models": len(usage_models[(root_id, member_id)]["tableau"]),
            }
            for root_id, member_id in members
        ]
        covered = [r for r in usage_rows if r["hive_metrics"] or r["tableau_metrics"]]
        summary = {
            "models": dict(Counter(r["kind"] for r in reports)),
            "failed_models": failed,
            "metrics_by_status": {kind: dict(c) for kind, c in status_counts.items()},
            "changes_vs_prior": {kind: dict(c) for kind, c in changes.items()},
            "members": len(members),
            "members_with_a_model": len(covered),
            "members_with_hive_model": sum(1 for r in usage_rows if r["hive_metrics"]),
            "members_with_tableau_model_only": sum(
                1 for r in usage_rows if r["tableau_metrics"] and not r["hive_metrics"]
            ),
        }
        files = {
            "final_root.csv": roots_path.read_text(encoding="utf-8"),
            "root_member.csv": members_path.read_text(encoding="utf-8"),
            "root_member_assign.json": json.dumps({"models": models}, ensure_ascii=False, indent=2) + "\n",
            "unplaced_metrics.csv": S.write_table(UNPLACED_COLUMNS, unplaced),
            "member_usage.csv": S.write_table(USAGE_COLUMNS, usage_rows),
            "model_assign_summary.json": json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        }
        self._counts = {
            "models": len(reports),
            "failed": len(failed),
            "assigned": sum(c["assigned"] for c in status_counts.values()),
        }
        target.staging_data = json.dumps({"files": files}, ensure_ascii=False) + "\n"

    def transform_props(self, sources, target):
        target.tag = dict(self._counts)


def _change(row: dict[str, Any]) -> str:
    """How a metric's placement compares with its prior one."""
    now = f"{row['root_id']}/{row['member_id']}" if row["status"] == "assigned" else ""
    before = row.get("prior") or ""
    if now and before:
        return "same" if now == before else "moved"
    if now:
        return "newly_assigned"
    return "unassigned_now" if before else "still_unassigned"
