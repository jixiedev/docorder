"""Split the golden metric CSV into one entity per row (one metric on one model).

The body is a clean JSON brief for the case writer: the metric row with
``metric_spec`` parsed and aliases split, the model file paths, and the other
rows of the same golden group so the writer can phrase a question whose answer
is unique within that group.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from docorder.functions.fanout_function import FanoutFunction
from docorder.utils.errors import FatalError

REQUIRED = ("golden_group", "selection_reason", "db", "model", "metric")
# Column order of golden_query_metrics.csv. Used when the file has no header line.
COLUMNS = (
    "golden_group",
    "selection_reason",
    "root_id",
    "root_zh",
    "root_kind",
    "member_id",
    "member_zh",
    "is_default",
    "scope_filter",
    "time_basis",
    "db",
    "model",
    "metric",
    "metric_type",
    "metric_spec",
    "agg",
    "metric_description",
    "related_ratio",
    "confidence",
    "member_aliases",
)
SIBLING_FIELDS = (
    "db",
    "model",
    "metric",
    "selection_reason",
    "member_id",
    "is_default",
    "scope_filter",
    "metric_description",
)


class SplitGoldenMetric(FanoutFunction):
    def output_names(self, source_entity):
        names = [_entity_name(row) for row in self._rows(source_entity)]
        seen: set[str] = set()
        for name in names:
            if name in seen:
                raise FatalError(f"{self.operator_name}: duplicate metric row {name}")
            seen.add(name)
        return names

    def transform_data(self, source_entity, target_entity):
        rows = self._rows(source_entity)
        index, row = self._find(rows, target_entity.name)
        model_home = self._model_home()
        group = row["golden_group"]
        siblings = [
            {key: other.get(key, "") for key in SIBLING_FIELDS}
            for other in rows
            if other["golden_group"] == group and other is not row
        ]
        brief = {
            "golden_group": group,
            "selection_reason": row["selection_reason"],
            "root": {
                "root_id": row.get("root_id", ""),
                "root_zh": row.get("root_zh", ""),
                "root_kind": row.get("root_kind", ""),
            },
            "member": {
                "member_id": row.get("member_id", ""),
                "member_zh": row.get("member_zh", ""),
                "is_default": row.get("is_default", ""),
                "scope_filter": row.get("scope_filter", ""),
                "time_basis": row.get("time_basis", ""),
                "aliases": _split_aliases(row.get("member_aliases", "")),
            },
            "metric": {
                "name": row["metric"],
                "type": row.get("metric_type", ""),
                "agg": row.get("agg", ""),
                "spec": _parse_spec(row.get("metric_spec", "")),
                "description": row.get("metric_description", ""),
                "related_ratio": row.get("related_ratio", ""),
                "confidence": row.get("confidence", ""),
            },
            "model": {
                "db": row["db"],
                "table": row["model"],
                "table_identity": f"{row['db']}.{row['model']}",
                "yml": str(Path(model_home) / row["db"] / f"{row['model']}.yml"),
                "sql": str(Path(model_home) / row["db"] / f"{row['model']}.sql"),
            },
            "group_siblings": siblings,
            "row_index": index,
        }
        for key in ("yml", "sql"):
            if not Path(brief["model"][key]).is_file():
                raise FatalError(f"{self.operator_name}:{target_entity.name}: missing {brief['model'][key]}")
        target_entity.staging_data = json.dumps(brief, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity, target_entity):
        rows = self._rows(source_entity)
        index, row = self._find(rows, target_entity.name)
        target_entity.tag = {
            "db": row["db"],
            "golden_group": row["golden_group"],
            "metric": row["metric"],
            "model": row["model"],
            "row_index": index,
            "selection_reason": row["selection_reason"],
        }

    def _rows(self, source_entity) -> list[dict[str, str]]:
        text = source_entity.read_text()
        first = next(csv.reader(io.StringIO(text)), [])
        has_header = all(key in first for key in REQUIRED)
        if not has_header and len(first) != len(COLUMNS):
            raise FatalError(
                f"{self.operator_name}: csv has no header and {len(first)} columns, "
                f"expected a header with {list(REQUIRED)} or {len(COLUMNS)} columns in order {list(COLUMNS)}"
            )
        reader = csv.DictReader(io.StringIO(text), fieldnames=None if has_header else list(COLUMNS))
        rows = []
        for row in reader:
            clean = {key: (value or "").strip() for key, value in row.items() if key}
            if not all(clean.get(key) for key in REQUIRED):
                raise FatalError(f"{self.operator_name}: csv row lacks {REQUIRED}: {clean}")
            rows.append(clean)
        if not rows:
            raise FatalError(f"{self.operator_name}: csv has no rows")
        return rows

    def _find(self, rows, name):
        for index, row in enumerate(rows):
            if _entity_name(row) == name:
                return index, row
        raise FatalError(f"{self.operator_name}: no csv row for {name}")

    def _model_home(self) -> str:
        raw = self.environment.operator_props.get("model_home")
        if not isinstance(raw, str) or not raw:
            raise FatalError(f"{self.operator_name}: config missing model_home")
        return raw


def _entity_name(row: dict[str, str]) -> str:
    return f"{row['db']}__{row['model']}__{row['metric']}"


def _parse_spec(raw: str):
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _split_aliases(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]
