"""One agent call per model: place each of its metrics on the fixed ontology.

Each metric gets one ``status``:

- ``assigned``: it is an existing member (``root_id`` + ``member_id``), with a
  ``related_ratio`` for how close the recipe is.
- ``no_fit``: a business quantity no member covers. Recorded so the ontology
  can grow later; never invented here.
- ``not_business``: a helper (ratio input, row count, technical counter).

The body is a JSON report. ``status`` is ``assigned`` or ``failed`` (every
attempt failed; ``errors`` lists why). A failure is recorded instead of raised.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from docorder.core.entity import Entity
from docorder.functions.map_function import MapFunction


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


class AssignMetrics(MapFunction):
    """Config keys: ``roots``, ``members`` (ontology CSVs), ``workspace``, ``tool``,
    ``attempts`` (default 3), ``timeout_seconds`` (default 1200)."""

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        props = self.environment.operator_props
        brief = json.loads(source_entity.read_text())
        roots, members = S.ontology(props)
        prompt = S.render(
            self.artifact.read_text(props["template"]),
            {
                "brief": source_entity.data_path,
                "roots": props["roots"],
                "members": props["members"],
            },
        )
        names = [m["name"] for m in brief["metrics"]]
        report: dict[str, Any] = {
            key: brief[key] for key in ("kind", "path", "model", "database", "description")
        }
        if brief["kind"] == "tableau":
            report["tableau"] = brief["tableau"]
        else:
            report["hive_table"] = brief["hive_table"]
        if not names:
            report.update(status="assigned", attempts=0, metrics=[])
        else:
            rows, errors, attempts = S.ask(
                self, prompt, lambda reply: _validate(reply, names, roots, members)
            )
            if rows is None:
                report.update(status="failed", attempts=attempts, errors=errors)
            else:
                definitions = {m["name"]: m for m in brief["metrics"]}
                prior = {p["metric"]: p for p in brief.get("prior") or []}
                for row in rows:
                    _describe(row, definitions[row["metric"]], roots)
                    earlier = prior.get(row["metric"]) or {}
                    row["prior"] = (
                        f"{earlier['root_id']}/{earlier['member_id']}"
                        if earlier.get("root_id") not in ("", "unassigned") and earlier.get("member_id")
                        else ""
                    )
                report.update(status="assigned", attempts=attempts, metrics=rows)
                if errors:
                    report["earlier_errors"] = errors
        self._report = report
        target_entity.staging_data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.carried_tag()
        tag["status"] = self._report["status"]
        target_entity.tag = tag


def _describe(row: dict[str, Any], definition: dict[str, Any], roots: dict) -> None:
    """Fields taken from the yml and the ontology, not from the agent."""
    kind = definition.get("type") or ""
    row["agg"] = str(definition.get("agg") or "") if kind in ("", "simple") else str(kind)
    row["label"] = S.text(definition.get("label"))
    row["metric_description"] = S.text(definition.get("description") or definition.get("label"))
    row["kind"] = roots[row["root_id"]]["kind"] if row["status"] == "assigned" else ""


def _validate(reply: dict, names: list[str], roots: dict, members: dict) -> list[dict[str, Any]]:
    items = reply.get("metrics")
    if not isinstance(items, list):
        raise S.Invalid('the reply must be {"metrics": [...]}')
    seen: dict[str, dict] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise S.Invalid(f"metrics[{index}] is not an object")
        name = item.get("metric")
        if name not in names:
            raise S.Invalid(f"metrics[{index}].metric {name!r} is not a metric of this model")
        if name in seen:
            raise S.Invalid(f"metric {name!r} appears twice")
        seen[name] = _row(item, roots, members)
    missing = [n for n in names if n not in seen]
    if missing:
        raise S.Invalid(f"these metrics are missing from the reply: {missing}")
    return [seen[n] for n in names]


def _row(item: dict, roots: dict, members: dict) -> dict[str, Any]:
    name = item["metric"]
    status = item.get("status")
    if status not in S.STATUSES:
        raise S.Invalid(f"{name}: status {status!r} must be one of {list(S.STATUSES)}")
    confidence = item.get("confidence")
    if confidence not in S.CONFIDENCES:
        raise S.Invalid(f"{name}: confidence must be one of {list(S.CONFIDENCES)}")
    row: dict[str, Any] = {
        "metric": name,
        "status": status,
        "root_id": "",
        "member_id": "",
        "related_ratio": 0.0,
        "confidence": confidence,
        "evidence": S.text(item.get("evidence")),
    }
    if not row["evidence"]:
        raise S.Invalid(f"{name}: evidence is empty")
    if status != "assigned":
        return row
    root_id = S.check_id(item.get("root_id"), f"{name}: root_id")
    member_id = S.check_id(item.get("member_id"), f"{name}: member_id")
    if root_id not in roots:
        raise S.Invalid(f"{name}: root_id {root_id!r} is not in the ontology; use status no_fit")
    if (root_id, member_id) not in members:
        valid = sorted(m for r, m in members if r == root_id)
        raise S.Invalid(
            f"{name}: {member_id!r} is not a member of root {root_id!r}; valid: {valid}. "
            "Use status no_fit if none of them fits"
        )
    ratio = item.get("related_ratio")
    if not isinstance(ratio, (int, float)) or isinstance(ratio, bool) or not 0 <= ratio <= 1:
        raise S.Invalid(f"{name}: related_ratio must be a number from 0 to 1")
    row.update(root_id=root_id, member_id=member_id, related_ratio=round(float(ratio), 3))
    return row
