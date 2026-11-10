"""Collect every case into one eval file: {"models": [...], "cases": [...]}, in CSV row order."""

from __future__ import annotations

import json

from docorder.functions.reduce_function import ReduceFunction
from docorder.utils.errors import FatalError

DEFAULT_MODELS = ["MiniMax-M3"]


class CombineGoldenCases(ReduceFunction):
    def transform_data(self, sources, target):
        if not sources:
            raise FatalError(f"{self.operator_name}: no cases")
        ordered = sorted(sources, key=lambda item: (item.tag.get("row_index", 1 << 30), item.name))
        cases = []
        names: set[str] = set()
        for source in ordered:
            try:
                case = json.loads(source.read_text())
            except json.JSONDecodeError as exc:
                raise FatalError(f"{self.operator_name}:{source.name}: invalid JSON: {exc}") from exc
            base = case["name"]
            name, suffix = base, 2
            while name in names:
                name, suffix = f"{base}_{suffix}", suffix + 1
            names.add(name)
            case["name"] = name
            cases.append(case)
        target.staging_data = json.dumps(
            {"models": self._models(), "cases": cases},
            ensure_ascii=False,
            indent=2,
        ) + "\n"

    def transform_props(self, sources, target):
        target.tag = {"cases": len(sources)}

    def _models(self) -> list[str]:
        raw = self.environment.operator_props.get("eval_models", DEFAULT_MODELS)
        if not isinstance(raw, list) or not raw or not all(isinstance(item, str) and item for item in raw):
            raise FatalError(f"{self.operator_name}: eval_models must be a non-empty list of strings")
        return raw
