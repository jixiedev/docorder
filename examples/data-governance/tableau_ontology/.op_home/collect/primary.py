"""Flatten every model's assignment into one list of metric rows.

Body: ``{"rows": [...], "failed": [...]}``. Each row is one Tableau metric with
its model, datasource, Tableau project/workbook, and assignment.
"""

from __future__ import annotations

import json

from docorder.functions.reduce_function import ReduceFunction


class Collect(ReduceFunction):
    def transform_data(self, sources, target):
        rows, failed = [], []
        for source in sorted(sources, key=lambda item: item.tag.get("datasource", item.name)):
            try:
                report = json.loads(source.read_text())
            except ValueError:
                failed.append({"model": source.name, "last_error": "unreadable report"})
                continue
            if report.get("status") != "assigned":
                errors = report.get("errors") or [""]
                failed.append(
                    {
                        "model": report.get("model"),
                        "datasource": report.get("datasource"),
                        "last_error": str(errors[-1])[:2000],
                    }
                )
                continue
            for row in report["metrics"]:
                rows.append(
                    {
                        "model": report["model"],
                        "datasource": report["datasource"],
                        "project": report["tableau"]["project"],
                        "workbook": report["tableau"]["workbook"],
                        **row,
                    }
                )
        self._counts = {"rows": len(rows), "failed_models": len(failed)}
        target.staging_data = (
            json.dumps({"rows": rows, "failed": failed}, ensure_ascii=False) + "\n"
        )

    def transform_props(self, sources, target):
        target.tag = dict(self._counts)
