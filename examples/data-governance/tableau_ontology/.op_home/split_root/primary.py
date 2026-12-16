"""Split the assigned metrics into one entity per root (existing or proposed).

Each root entity's body has the root row, its existing members, every metric
row assigned to it, and the proposed new members grouped by proposed id. One
more entity, ``unassigned-metrics``, carries the ``not_business`` rows and the
failed models so they reach the combined output. Its name has a hyphen, so it
cannot clash with a root id.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from docorder.core.entity import Entity
from docorder.functions.fanout_function import FanoutFunction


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
UNASSIGNED = "unassigned-metrics"
MAX_EXAMPLES = 6


class SplitRoot(FanoutFunction):
    """Config keys: ``roots``, ``members`` (ontology CSVs)."""

    def output_names(self, source_entity: Entity) -> list[str]:
        payload = self._payload(source_entity)
        names = sorted(
            {row["root_id"] for row in payload["rows"] if row["status"] != "not_business"}
        )
        return [*names, UNASSIGNED]

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        payload = self._payload(source_entity)
        name = target_entity.name
        if name == UNASSIGNED:
            body = {
                "rows": [row for row in payload["rows"] if row["status"] == "not_business"],
                "failed": payload["failed"],
                "roots_reviewed": payload["roots_reviewed"],
            }
        else:
            body = self._root_body(payload, name)
        target_entity.staging_data = json.dumps(body, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        target_entity.tag = {"root_id": target_entity.name}

    def _root_body(self, payload: dict, root_id: str) -> dict[str, Any]:
        roots, members = S.ontology(self.environment.operator_props)
        rows = [
            r for r in payload["rows"] if r["status"] != "not_business" and r["root_id"] == root_id
        ]
        if root_id in roots:
            root, is_new = roots[root_id], False
        else:
            root, is_new = payload["proposed_roots"][root_id], True
        grouped: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            if row["status"] in ("new_member", "new_root"):
                grouped[row["member_id"]].append(row)
        candidates = []
        for member_id, items in sorted(grouped.items()):
            candidates.append(
                {
                    "proposed_member_id": member_id,
                    "metrics": len(items),
                    "workbooks": len({(i["project"], i["workbook"]) for i in items}),
                    "member": items[0]["member"],
                    "other_definitions": list(
                        dict.fromkeys(i["member"]["definition"] for i in items[1:])
                    )[:2],
                    "examples": [
                        {
                            "workbook": f"{i['project']} / {i['workbook']}",
                            "metric": i["metric"],
                            "label": i["label"],
                        }
                        for i in items[:MAX_EXAMPLES]
                    ],
                }
            )
        return {
            "root_id": root_id,
            "is_new_root": is_new,
            "root": root,
            "existing_members": [m for m in members.values() if m["root_id"] == root_id],
            "candidates": candidates,
            "rows": rows,
            "roots_reviewed": payload["roots_reviewed"],
        }

    def _payload(self, source_entity: Entity) -> dict:
        cached = getattr(self, "_cache", None)
        if cached is None or cached[0] != source_entity.name:
            cached = (source_entity.name, json.loads(source_entity.read_text()))
            self._cache = cached
        return cached[1]
