"""One entity per model in the model list, Hive or Tableau.

The body is a JSON brief: the model's kind (``hive`` or ``tableau``), its
database and files, description and usage notes, every metric definition from
its YAML, and ``prior``: where an earlier job placed each metric (hive_ontology
for Hive models, tableau_ontology for Tableau models), with whether that member
is still in the ontology. A Tableau brief also has its project/workbook, the
Hive tables it reads, and ``hive_evidence``: the earlier placements of those
Hive models' metrics.

The tag carries the model sha, the ontology sha, and the sha of the prior
placements, so a change to any of them makes the model's assignment stale.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from docorder.core.entity import entity_name_ok
from docorder.functions.source_function import SourceFunction, SourceRecord
from docorder.utils.errors import FatalError

KINDS = ("hive", "tableau")
#: Version of the placement rules; bump it when the prompt changes so every
#: model is placed again. 2: the related_ratio rubric.
ASSIGN_FORMAT = 2
#: Database of the Tableau models (dbt_project.yml puts models/tableau there).
TABLEAU_SCHEMA = "semantic_bi"


class ModelSource(SourceFunction):
    """Config keys:

    - ``models_dir``: the data-governance ``semantic_layer/models`` directory, with
      ``hive/<db>/<model>.yml`` and ``tableau/<project>/<workbook>/<model>.yml``.
    - ``models``: list file. One ``hive/<db>/<model>`` or
      ``tableau/<project>/<workbook>/<model>`` per line, relative to ``models_dir``.
      ``#`` starts a comment.
    - ``roots``, ``members``: the ontology to place metrics on.
    - ``hive_assign``: hive_ontology's ``root_member_assign.json`` (prior Hive placements).
    - ``tableau_assign``: tableau_ontology's ``tableau_metric_assign.csv`` (prior
      Tableau placements).
    """

    def emit(self) -> Iterable[SourceRecord]:
        models_dir = self._path("models_dir", directory=True)
        roots_path = self._path("roots", directory=False)
        members_path = self._path("members", directory=False)
        hive_assign = self._path("hive_assign", directory=False)
        tableau_assign = self._path("tableau_assign", directory=False)
        ontology_sha = _sha_text(_sha(roots_path) + _sha(members_path))
        prior_sha = _sha_text(_sha(hive_assign) + _sha(tableau_assign))
        pairs = {(r["root_id"], r["member_id"]) for r in _read_pipe(members_path)}
        hive_prior = _hive_prior(hive_assign)
        tableau_prior = _tableau_prior(tableau_assign)
        seen: set[str] = set()
        for rel in self._selected():
            kind = rel.split("/", 1)[0]
            yml = models_dir / f"{rel}.yml"
            if kind not in KINDS:
                raise FatalError(f"{self.operator_name}: {rel!r} must start with hive/ or tableau/")
            if not yml.is_file():
                raise FatalError(f"{self.operator_name}: no model {yml}")
            brief = _brief(kind, rel, yml)
            name = brief["model"]
            if not entity_name_ok(name):
                raise FatalError(f"{self.operator_name}: bad model name {name!r}")
            if name in seen:
                raise FatalError(f"{self.operator_name}: model {name!r} is listed twice")
            seen.add(name)
            prior = hive_prior.get(name, {}) if kind == "hive" else tableau_prior.get(name, {})
            brief["prior"] = [
                {**prior[m["name"]], "still_in_ontology": _still(prior[m["name"]], pairs)}
                for m in brief["metrics"]
                if m["name"] in prior
            ]
            if kind == "tableau":
                brief["hive_evidence"] = _evidence(brief["tableau"]["physical_tables"], hive_prior)
            tag = {
                "assign_format": ASSIGN_FORMAT,
                "path": rel,
                "kind": kind,
                "model": name,
                "metrics": len(brief["metrics"]),
                "yml_sha": _sha(yml),
                "ontology_sha": ontology_sha,
                "prior_sha": prior_sha,
            }
            yield SourceRecord(name, json.dumps(brief, ensure_ascii=False, indent=2) + "\n", tag)

    def _selected(self) -> list[str]:
        listing = self._path("models", directory=False)
        lines = []
        for raw in listing.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip().strip("/").removesuffix(".yml").removesuffix(".sql")
            if line:
                lines.append(line)
        if len(set(lines)) != len(lines):
            raise FatalError(f"{self.operator_name}: {listing} lists a model twice")
        if not lines:
            raise FatalError(f"{self.operator_name}: {listing} lists no model")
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


def _brief(kind: str, rel: str, yml: Path) -> dict[str, Any]:
    payload = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
    models = payload.get("models") or []
    if not models or not isinstance(models[0], dict) or not models[0].get("name"):
        raise FatalError(f"{yml} has no model")
    model = models[0]
    meta = (model.get("config") or {}).get("meta") or {}
    semantic_meta = ((model.get("semantic_model") or {}).get("config") or {}).get("meta") or {}
    metrics = [
        _clean(item)
        for item in model.get("metrics") or []
        if isinstance(item, dict) and item.get("name")
    ]
    brief: dict[str, Any] = {
        "kind": kind,
        "path": rel,
        "model": str(model["name"]),
        "database": yml.parent.name if kind == "hive" else TABLEAU_SCHEMA,
        "yml": str(yml),
        "sql": str(yml.with_suffix(".sql")) if yml.with_suffix(".sql").is_file() else "",
        "description": _text(model.get("description")),
        "usage": _text(meta.get("usage") or semantic_meta.get("usage")),
        "agg_time_dimension": str(model.get("agg_time_dimension", "")),
        "metrics": metrics,
    }
    if kind == "hive":
        brief["hive_table"] = str(meta.get("hive_table") or f"{yml.parent.name}.{model['name']}")
    else:
        tableau = meta.get("tableau") or {}
        brief["tableau"] = {
            "project": str(tableau.get("project", "")),
            "workbook": str(tableau.get("workbook", "")),
            "view": str(tableau.get("view", "")),
            "physical_tables": [str(t) for t in tableau.get("physical_tables") or []],
        }
    return brief


def _hive_prior(path: Path) -> dict[str, dict[str, dict[str, str]]]:
    """Hive model -> metric -> its earlier root and member."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(model["model"]): {
            str(m["metric"]): {
                "metric": str(m["metric"]),
                "root_id": str(m.get("root_id", "")),
                "member_id": str(m.get("member_id", "")),
                "confidence": str(m.get("confidence", "")),
            }
            for m in model.get("metrics") or []
        }
        for model in payload.get("models") or []
    }


def _tableau_prior(path: Path) -> dict[str, dict[str, dict[str, str]]]:
    """Tableau model -> metric -> its earlier status, root and member."""
    out: dict[str, dict[str, dict[str, str]]] = {}
    for row in _read_pipe(path):
        out.setdefault(row["model"], {})[row["metric"]] = {
            "metric": row["metric"],
            "status": row.get("status", ""),
            "root_id": row.get("root_id", ""),
            "member_id": row.get("member_id", ""),
            "confidence": row.get("confidence", ""),
        }
    return out


def _still(prior: dict[str, str], pairs: set[tuple[str, str]]) -> bool:
    return (prior.get("root_id", ""), prior.get("member_id", "")) in pairs


def _evidence(tables: list[str], hive_prior: dict[str, dict[str, dict[str, str]]]) -> list[dict[str, Any]]:
    """For each ``schema.table`` read, the Hive model (``table`` or ``schema__table``) and its placements."""
    found = []
    for table in tables:
        name = table.strip().removeprefix("hive.")
        if "." not in name:
            continue
        schema, base = name.split(".", 1)
        for model in (base, f"{schema}__{base}"):
            if model in hive_prior:
                found.append(
                    {"table": name, "hive_model": model, "metrics": list(hive_prior[model].values())}
                )
                break
    return found


def _read_pipe(path: Path) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8")), delimiter="|")
    return [{k: (v or "").strip() for k, v in row.items() if k} for row in reader]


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
