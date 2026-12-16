"""One agent call over every proposed new root: merge them into a short root list.

Different models propose the same quantity under different ids (``orders``,
``order_count``). The agent sees each proposed id once, with how many metrics
and workbooks proposed it and example definitions, and maps every proposed id
to an existing root or to one of the roots it proposes.

The body is the collected rows with ``root_id`` rewritten through that mapping,
plus the proposed roots. When every attempt fails, each proposed id is kept as
its own root and ``roots_reviewed`` is false.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import defaultdict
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
MAX_EXAMPLES = 6


class ProposeRoots(MapFunction):
    """Config keys: ``roots``, ``members``, ``work`` (scratch directory),
    ``workspace``, ``tool``, ``attempts``, ``timeout_seconds``."""

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        props = self.environment.operator_props
        payload = json.loads(source_entity.read_text())
        rows = payload["rows"]
        roots, _members = S.ontology(props)
        candidates = _candidates(rows)
        result: dict[str, Any] = {"failed": payload["failed"], "roots_reviewed": True}
        if candidates:
            work = Path(props["work"])
            work.mkdir(parents=True, exist_ok=True)
            path = work / "root_candidates.json"
            path.write_text(
                json.dumps(candidates, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            prompt = S.render(
                self.artifact.read_text(props["template"]),
                {"candidates": path, "roots": props["roots"], "count": len(candidates)},
            )
            reply, errors, attempts = S.ask(self, prompt, lambda r: _validate(r, candidates, roots))
            if reply is None:
                reply = _fallback(candidates)
                result.update(roots_reviewed=False, errors=errors)
            result["attempts"] = attempts
            mapping, proposed = reply
        else:
            mapping, proposed = {}, {}
        for row in rows:
            if row["status"] == "new_root":
                row["proposed_root_id"] = row["root_id"]
                row["root_id"] = mapping[row["root_id"]]
                row.pop("root", None)
        result["rows"] = rows
        result["proposed_roots"] = proposed
        self._tag = {"candidates": len(candidates), "proposed_roots": len(proposed)}
        target_entity.staging_data = json.dumps(result, ensure_ascii=False) + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        target_entity.tag = dict(self._tag)


def _candidates(rows: list[dict]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row["status"] == "new_root":
            grouped[row["root_id"]].append(row)
    out = []
    for root_id, items in sorted(grouped.items()):
        definitions = list(dict.fromkeys(item["root"]["definition"] for item in items))
        out.append(
            {
                "proposed_root_id": root_id,
                "metrics": len(items),
                "workbooks": len({(i["project"], i["workbook"]) for i in items}),
                "kinds": sorted({item["root"]["kind"] for item in items}),
                "root_zh": items[0]["root"]["root_zh"],
                "definitions": definitions[:3],
                "examples": [
                    {
                        "workbook": f"{i['project']} / {i['workbook']}",
                        "metric": i["metric"],
                        "label": i.get("label", ""),
                        "member": i["member"]["definition"],
                    }
                    for i in items[:MAX_EXAMPLES]
                ],
            }
        )
    return out


def _validate(reply: dict, candidates: list[dict], roots: dict) -> tuple[dict, dict]:
    raw_roots = reply.get("roots")
    raw_mapping = reply.get("mapping")
    if not isinstance(raw_roots, list) or not isinstance(raw_mapping, dict):
        raise S.Invalid('the reply must be {"roots": [...], "mapping": {...}}')
    proposed: dict[str, dict] = {}
    for index, item in enumerate(raw_roots):
        if not isinstance(item, dict):
            raise S.Invalid(f"roots[{index}] is not an object")
        root_id = S.check_id(item.get("root_id"), f"roots[{index}].root_id")
        if root_id in roots:
            raise S.Invalid(f"roots[{index}].root_id {root_id!r} already exists; map to it instead")
        if root_id in proposed:
            raise S.Invalid(f"root {root_id!r} is proposed twice")
        proposed[root_id] = {"root_id": root_id, **S.check_root(item, f"root {root_id}")}
    wanted = {c["proposed_root_id"] for c in candidates}
    missing = sorted(wanted - set(raw_mapping))
    if missing:
        raise S.Invalid(f"mapping is missing these proposed ids: {missing[:40]}")
    extra = sorted(set(raw_mapping) - wanted)
    if extra:
        raise S.Invalid(f"mapping has ids that were not proposed: {extra[:40]}")
    for key, value in raw_mapping.items():
        if value not in roots and value not in proposed:
            raise S.Invalid(
                f"mapping[{key!r}] = {value!r} is neither an existing root nor in roots"
            )
    unused = sorted(set(proposed) - set(raw_mapping.values()))
    if unused:
        raise S.Invalid(f"these roots are proposed but nothing maps to them: {unused}")
    return dict(raw_mapping), proposed


def _fallback(candidates: list[dict]) -> tuple[dict, dict]:
    mapping, proposed = {}, {}
    for c in candidates:
        root_id = c["proposed_root_id"]
        mapping[root_id] = root_id
        proposed[root_id] = {
            "root_id": root_id,
            "root_zh": c["root_zh"],
            "kind": c["kinds"][0],
            "definition": c["definitions"][0],
            "not_a": "",
            "aliases": "",
        }
    return mapping, proposed
