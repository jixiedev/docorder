"""Collect the cases into one eval file: {"models": [...], "cases": [...], "failed": [...]}.

Cases are in golden-list order and case names are made unique. ``failed`` lists
the rows whose every attempt failed, with the last error.
"""

from __future__ import annotations

import json

from docorder.functions.reduce_function import ReduceFunction
from docorder.utils.errors import FatalError

DEFAULT_MODELS = ["MiniMax-M3"]


class CombineCases(ReduceFunction):
    def transform_data(self, sources, target):
        if not sources:
            raise FatalError(f"{self.operator_name}: no cases")
        cases, failed = [], []
        names: set[str] = set()
        for source in sorted(
            sources, key=lambda item: (item.tag.get("row_id", "~"), item.name)
        ):
            try:
                report = json.loads(source.read_text())
            except ValueError:
                failed.append({"model": source.name, "last_error": "unreadable report"})
                continue
            if report.get("status") != "written":
                errors = report.get("errors") or [""]
                failed.append(
                    {
                        "row_id": report.get("row_id"),
                        "target": report.get("target"),
                        "last_error": str(errors[-1])[:2000],
                    }
                )
                continue
            case = report["case"]
            base = case["name"]
            name, suffix = base, 2
            while name in names:
                name, suffix = f"{base}_{suffix}", suffix + 1
            names.add(name)
            case["name"] = name
            cases.append(case)
        self._counts = {"cases": len(cases), "failed": len(failed)}
        target.staging_data = (
            json.dumps(
                {"models": self._models(), "cases": cases, "failed": failed},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )

    def transform_props(self, sources, target):
        target.tag = dict(self._counts)

    def _models(self) -> list[str]:
        raw = self.environment.operator_props.get("eval_models", DEFAULT_MODELS)
        if (
            not isinstance(raw, list)
            or not raw
            or not all(isinstance(item, str) and item for item in raw)
        ):
            raise FatalError(
                f"{self.operator_name}: eval_models must be a non-empty list of strings"
            )
        return raw
