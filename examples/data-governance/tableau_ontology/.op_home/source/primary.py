"""One entity per Tableau dbt model named in the model list.

The body is a JSON brief: the Tableau project/workbook, the model description
and usage notes, every metric definition from the model YAML, and
``hive_evidence``: the roots and members that hive_ontology assigned to the
metrics of each Hive table this datasource reads. The tag carries the model
sha and the sha of the hive_ontology output, so a model change or a new
hive_ontology run makes the model's assignment stale.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from docorder.core.entity import entity_name_ok
from docorder.functions.source_function import SourceFunction, SourceRecord
from docorder.utils.errors import FatalError


class TableauMetricSource(SourceFunction):
    """Config keys:

    - ``models_dir``: directory of Tableau dbt models (``<project>/<workbook>/<stem>.yml``).
    - ``models``: list file. One ``<project>/<workbook>/<stem>`` per line, relative to
      ``models_dir``. ``#`` starts a comment. ``*`` alone selects every model.
    - ``roots``, ``members``: hive_ontology's ``final_root.csv`` and
      ``root_member.csv``. Only their sha is used here.
    - ``hive_assign``: hive_ontology's ``root_member_assign.json``, the member
      of every Hive model metric.
    """

    def emit(self) -> Iterable[SourceRecord]:
        root = self._path("models_dir", directory=True)
        ontology_sha = _sha_text(
            "".join(
                _sha(self._path(key, directory=False))
                for key in ("roots", "members", "hive_assign")
            )
        )
        hive = _hive_index(self._path("hive_assign", directory=False))
        for rel in self._selected(root):
            yml = root / f"{rel}.yml"
            if not yml.is_file():
                raise FatalError(f"{self.operator_name}: no Tableau model {yml}")
            brief = _brief(rel, yml)
            brief["hive_evidence"] = _evidence(brief["physical_tables"], hive)
            name = brief["model"]
            if not entity_name_ok(name):
                raise FatalError(f"{self.operator_name}: bad model name {name!r}")
            tag = {
                "datasource": rel,
                "model": name,
                "metrics": len(brief["metrics"]),
                "yml_sha": _sha(yml),
                "ontology_sha": ontology_sha,
            }
            yield SourceRecord(name, json.dumps(brief, ensure_ascii=False, indent=2) + "\n", tag)

    def _selected(self, root: Path) -> list[str]:
        listing = self._path("models", directory=False)
        lines = []
        for raw in listing.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip().strip("/").removesuffix(".yml").removesuffix(".sql")
            if line:
                lines.append(line)
        if lines == ["*"]:
            return [
                str(p.relative_to(root))[: -len(".yml")]
                for p in sorted(root.rglob("*.yml"))
                if p.with_suffix(".sql").is_file()
            ]
        if "*" in lines:
            raise FatalError(f"{self.operator_name}: '*' must be the only entry in {listing}")
        if len(set(lines)) != len(lines):
            raise FatalError(f"{self.operator_name}: {listing} lists a model twice")
        return lines

    def _path(self, key: str, *, directory: bool) -> Path:
        raw = self.environment.operator_props.get(key)
        if not isinstance(raw, str) or not raw:
            raise FatalError(f"{self.operator_name}: config {key} is required")
        path = Path(raw).expanduser()
        ok = path.is_dir() if directory else path.is_file()
        if not ok:
            raise FatalError(f"{self.operator_name}: {key} not found: {path}")
        return path.resolve()


def _brief(rel: str, yml: Path) -> dict[str, Any]:
    payload = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
    models = payload.get("models") or []
    if not models or not isinstance(models[0], dict) or not models[0].get("name"):
        raise FatalError(f"{yml} has no model")
    model = models[0]
    meta = (model.get("config") or {}).get("meta") or {}
    tableau = meta.get("tableau") or {}
    metrics = [
        _clean(item)
        for item in model.get("metrics") or []
        if isinstance(item, dict) and item.get("name")
    ]
    return {
        "datasource": rel,
        "model": str(model["name"]),
        "tableau": {
            "project": str(tableau.get("project", "")),
            "workbook": str(tableau.get("workbook", "")),
            "view": str(tableau.get("view", "")),
        },
        "physical_tables": [str(t) for t in tableau.get("physical_tables") or []],
        "description": _text(model.get("description")),
        "usage": _text(meta.get("usage")),
        "agg_time_dimension": str(model.get("agg_time_dimension", "")),
        "metrics": metrics,
    }


def _hive_index(path: Path) -> dict[str, list[dict[str, str]]]:
    """Hive model name -> its metrics with their assigned root and member."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    index = {}
    for model in payload.get("models") or []:
        index[str(model["model"])] = [
            {
                "metric": str(m.get("metric", "")),
                "root_id": str(m.get("root_id", "")),
                "member_id": str(m.get("member_id", "")),
                "description": _text(m.get("metric_description"))[:300],
            }
            for m in model.get("metrics") or []
            if m.get("root_id")
        ]
    return index


def _evidence(tables: list[str], index: dict[str, list[dict[str, str]]]) -> list[dict[str, Any]]:
    """For each ``schema.table`` read, the Hive model (``table`` or ``schema__table``) and its members."""
    found = []
    for table in tables:
        name = table.strip().removeprefix("hive.")
        if "." not in name:
            continue
        schema, base = name.split(".", 1)
        for model in (base, f"{schema}__{base}"):
            if model in index:
                found.append({"table": name, "hive_model": model, "metrics": index[model]})
                break
    return found


def _clean(value: Any) -> Any:
    """YAML values as JSON-safe values with whitespace folded in strings."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        return _text(value)
    return value


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
