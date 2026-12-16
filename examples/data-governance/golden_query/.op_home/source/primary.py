"""One entity per golden row: a JSON brief for the case writer.

The brief has the row's root and member (full definitions), the root's other
members and its look-alike roots (``not_a``), which the question must rule out,
the target model (Hive or Tableau) with the metric's yml definition and files,
``member_models``: every model metric placed on this member, which may also
answer the question, and ``nearby_models``: model metrics on the root's other
members.

The tag carries the sha of the target model files and of model_assign's output,
so a model change or a new assignment rewrites the case.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from docorder.core.entity import entity_name_ok
from docorder.functions.source_function import SourceFunction, SourceRecord
from docorder.utils.errors import FatalError

REQUIRED = ("row_id", "coverage", "target_kind", "root_id", "member_id", "target_path", "target_metric")
MAX_NEARBY = 30
#: Version of the case shape the writer produces; bump it to rewrite every row.
CASE_FORMAT = 1


class GoldenRowSource(SourceFunction):
    """Config keys: ``models_dir`` (``semantic_layer/models``), ``golden`` (CSV),
    ``assign`` (model_assign's ``runs/.staging``)."""

    def emit(self) -> Iterable[SourceRecord]:
        props = self.environment.operator_props
        models_dir = Path(props["models_dir"])
        assign = Path(props["assign"])
        roots = {r["root_id"]: r for r in _read(assign / "final_root.csv")}
        members = {(m["root_id"], m["member_id"]): m for m in _read(assign / "root_member.csv")}
        payload = json.loads((assign / "root_member_assign.json").read_text(encoding="utf-8"))
        by_path = {m["path"]: m for m in payload["models"]}
        placed: dict[tuple[str, str], list[dict]] = {}
        for model in payload["models"]:
            for m in model["metrics"]:
                placed.setdefault((m["root_id"], m["member_id"]), []).append(_placement(model, m))
        assign_sha = _sha(assign / "root_member_assign.json")

        for row in self._rows(Path(props["golden"])):
            key = (row["root_id"], row["member_id"])
            if key not in members:
                raise FatalError(f"{self.operator_name}: row {row['row_id']}: {key} is not in the ontology")
            model = by_path.get(row["target_path"])
            if model is None:
                raise FatalError(f"{self.operator_name}: row {row['row_id']}: {row['target_path']} has no placements")
            yml = models_dir / f"{row['target_path']}.yml"
            sql = yml.with_suffix(".sql")
            spec = _model_spec(yml, self.operator_name)
            metric = next((m for m in spec.get("metrics") or [] if m.get("name") == row["target_metric"]), None)
            if metric is None:
                raise FatalError(f"{self.operator_name}: {yml} has no metric {row['target_metric']!r}")
            root = roots[row["root_id"]]
            target = {
                "kind": model["kind"],
                "model": model["model"],
                "database": model["database"],
                "answer": _answer(model, row["target_metric"]),
                "description": model["model_description"],
                "metric": _clean(metric),
                "yml": str(yml),
                "sql": str(sql) if sql.is_file() else "",
            }
            if model["kind"] == "hive":
                target["hive_table"] = model["hive_table"]
            else:
                target["tableau"] = model["tableau"]
            brief = {
                "row_id": row["row_id"],
                "coverage": row["coverage"],
                "root": _clean(root),
                "member": _clean(members[key]),
                "sibling_members": [
                    _clean(m) for (r, _), m in members.items() if r == row["root_id"] and (r, _) != key
                ],
                "lookalike_roots": [
                    _clean(roots[r]) for r in _split(root.get("not_a", "")) if r in roots
                ],
                "target": target,
                "member_models": placed.get(key, []),
                "nearby_models": [
                    p
                    for (r, mid), items in placed.items()
                    if r == row["root_id"] and mid != row["member_id"]
                    for p in items
                ][:MAX_NEARBY],
            }
            name = f"r{row['row_id']}_{row['root_id']}__{row['member_id']}"[:120]
            if not entity_name_ok(name):
                raise FatalError(f"{self.operator_name}: bad entity name {name!r}")
            tag = {
                "row_id": row["row_id"],
                "coverage": row["coverage"],
                "target_kind": model["kind"],
                "root_id": row["root_id"],
                "member_id": row["member_id"],
                "target": target["answer"],
                "yml_sha": _sha(yml),
                "sql_sha": _sha(sql) if sql.is_file() else "",
                "assign_sha": assign_sha,
                "case_format": CASE_FORMAT,
            }
            yield SourceRecord(name, json.dumps(brief, ensure_ascii=False, indent=2) + "\n", tag)

    def _rows(self, path: Path) -> list[dict[str, str]]:
        if not path.is_file():
            raise FatalError(f"{self.operator_name}: no golden list {path}. Run select_golden.py first.")
        with path.open(encoding="utf-8", newline="") as handle:
            rows = [{k: (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(handle)]
        if not rows:
            raise FatalError(f"{self.operator_name}: {path} has no rows")
        seen = set()
        for number, row in enumerate(rows, 1):
            missing = [k for k in REQUIRED if not row.get(k)]
            if missing:
                raise FatalError(f"{self.operator_name}: {path} row {number} lacks {missing}")
            if row["row_id"] in seen:
                raise FatalError(f"{self.operator_name}: {path} repeats row_id {row['row_id']}")
            seen.add(row["row_id"])
        return rows


def _answer(model: dict, metric: str) -> str:
    """``<table>.<metric>``: a Hive model is its Hive table, a Tableau model ``semantic_bi.<model>``."""
    table = model["hive_table"] if model["kind"] == "hive" else f"{model['database']}.{model['model']}"
    return f"{table}.{metric}"


def _placement(model: dict, metric: dict) -> dict[str, Any]:
    out = {
        "answer": _answer(model, metric["metric"]),
        "kind": model["kind"],
        "model": model["model"],
        "path": model["path"],
        "member_id": metric["member_id"],
        "metric_description": metric.get("metric_description", ""),
        "related_ratio": metric.get("related_ratio"),
        "confidence": metric.get("confidence"),
        "model_description": " ".join(str(model.get("model_description") or "").split())[:400],
    }
    if model["kind"] == "tableau":
        out["workbook"] = (model.get("tableau") or {}).get("workbook", "")
    return out


def _model_spec(yml: Path, owner: str) -> dict[str, Any]:
    if not yml.is_file():
        raise FatalError(f"{owner}: no model {yml}")
    models = (yaml.safe_load(yml.read_text(encoding="utf-8")) or {}).get("models") or []
    if not models or not isinstance(models[0], dict):
        raise FatalError(f"{owner}: {yml} has no model")
    return models[0]


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items() if v not in (None, "")}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        return " ".join(value.split())
    return value


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return [{k: (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(handle, delimiter="|")]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
