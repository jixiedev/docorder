"""Fold the per-datasource reports into one run summary."""

from __future__ import annotations

import json
from collections import Counter

from docorder.functions.reduce_function import ReduceFunction


class Summarize(ReduceFunction):
    def transform_data(self, sources, target):
        reports = []
        for source in sorted(sources, key=lambda item: item.name):
            try:
                reports.append(json.loads(source.read_text()))
            except ValueError:
                reports.append({"model": source.name, "status": "unreadable"})
        counts = Counter(report.get("status") for report in reports)
        problems = []
        for report in reports:
            status = report.get("status")
            if status in {"failed", "blocked", "unreadable"} or report.get("check_errors"):
                errors = (
                    report.get("errors") or report.get("check_errors") or [report.get("error", "")]
                )
                problems.append(
                    {
                        "model": report.get("model"),
                        "datasource": report.get("datasource"),
                        "status": status,
                        "last_error": str(errors[-1])[:2000] if errors else "",
                    }
                )
        self._counts = dict(sorted(counts.items()))
        target.staging_data = (
            json.dumps(
                {"total": len(reports), "counts": self._counts, "problems": problems},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )

    def transform_props(self, sources, target):
        target.tag = {"counts": self._counts}
