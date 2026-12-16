"""One agent call per Tableau model: place each of its metrics in the ontology.

Each metric gets one ``status``:

- ``existing_member``: it matches an existing member (same recipe) of an existing root.
- ``new_member``: it belongs to an existing root, but no existing member has its recipe.
  The reply proposes the member.
- ``new_root``: no existing root fits. The reply proposes a root and a member.
- ``not_business``: a helper (ratio input, row count, technical counter) that is not a KPI.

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
    name = "tableau_ontology_shared"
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
            "model": brief["model"],
            "datasource": brief["datasource"],
            "tableau": brief["tableau"],
        }
        if not names:
            report.update(status="assigned", attempts=0, metrics=[])
        else:
            rows, errors, attempts = S.ask(
                self, prompt, lambda reply: _validate(reply, names, roots, members)
            )
            if rows is None:
                report.update(status="failed", attempts=attempts, errors=errors)
            else:
                labels = {m["name"]: m.get("label", "") for m in brief["metrics"]}
                for row in rows:
                    row["label"] = S.text(labels.get(row["metric"]))
                report.update(status="assigned", attempts=attempts, metrics=rows)
                if errors:
                    report["earlier_errors"] = errors
        self._report = report
        target_entity.staging_data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.carried_tag()
        tag["status"] = self._report["status"]
        target_entity.tag = tag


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
    if confidence not in ("high", "medium", "low"):
        raise S.Invalid(f"{name}: confidence must be high, medium, or low")
    row: dict[str, Any] = {
        "metric": name,
        "status": status,
        "root_id": "",
        "member_id": "",
        "confidence": confidence,
        "evidence": S.text(item.get("evidence")),
    }
    if not row["evidence"]:
        raise S.Invalid(f"{name}: evidence is empty")
    if status == "not_business":
        return row
    root_id = S.check_id(item.get("root_id"), f"{name}: root_id")
    member_id = S.check_id(item.get("member_id"), f"{name}: member_id")
    row.update(root_id=root_id, member_id=member_id)
    if status == "existing_member":
        if root_id not in roots:
            raise S.Invalid(f"{name}: root_id {root_id!r} is not an existing root")
        if (root_id, member_id) not in members:
            raise S.Invalid(
                f"{name}: member_id {member_id!r} is not an existing member of root {root_id!r}"
            )
        return row
    if (root_id, member_id) in members:
        raise S.Invalid(
            f"{name}: root {root_id!r} already has member {member_id!r}; "
            "use status existing_member or a new id"
        )
    row["member"] = S.check_member(item.get("member"), f"{name}: member")
    if status == "new_member":
        if root_id not in roots:
            raise S.Invalid(
                f"{name}: root_id {root_id!r} is not an existing root; use status new_root"
            )
        return row
    if root_id in roots:
        raise S.Invalid(f"{name}: root_id {root_id!r} already exists; use status new_member")
    row["root"] = S.check_root(item.get("root"), f"{name}: root")
    return row
