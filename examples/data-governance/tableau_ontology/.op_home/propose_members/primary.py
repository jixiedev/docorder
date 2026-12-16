"""One agent call per root: merge the proposed members into a clean member list.

Different workbooks propose the same recipe under different ids. The agent
maps every proposed member id to an existing member of this root or to one of
the members it proposes. Roots with no proposed members skip the agent.

The body keeps the root, the proposed members, and the metric rows with
``member_id`` rewritten through the mapping. When every attempt fails, each
proposed id is kept as its own member and ``members_reviewed`` is false. The
``unassigned-metrics`` entity passes through unchanged.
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


class ProposeMembers(MapFunction):
    """Config keys: ``roots``, ``members``, ``workspace``, ``tool``, ``attempts``,
    ``timeout_seconds``."""

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        body = json.loads(source_entity.read_text())
        if "root_id" not in body:  # unassigned-metrics
            self._tag = {"root_id": "", "proposed_members": 0}
            target_entity.staging_data = source_entity.read_text()
            return
        props = self.environment.operator_props
        _roots, members = S.ontology(props)
        candidates = body.pop("candidates")
        result: dict[str, Any] = {**body, "members_reviewed": True, "proposed_members": []}
        mapping: dict[str, str] = {}
        if candidates:
            prompt = S.render(
                self.artifact.read_text(props["template"]),
                {"brief": source_entity.data_path, "members": props["members"]},
            )
            existing = {m["member_id"] for m in body["existing_members"]}
            reply, errors, attempts = S.ask(
                self, prompt, lambda r: _validate(r, candidates, existing)
            )
            if reply is None:
                reply = _fallback(candidates)
                result.update(members_reviewed=False, errors=errors)
            result["attempts"] = attempts
            mapping, proposed = reply
            support = _support(body["rows"], mapping)
            result["proposed_members"] = [
                {"root_id": body["root_id"], **member, **support.get(member["member_id"], {})}
                for member in proposed.values()
            ]
        for row in body["rows"]:
            if row["status"] in ("new_member", "new_root"):
                row["proposed_member_id"] = row["member_id"]
                row["member_id"] = mapping[row["member_id"]]
                row.pop("member", None)
        result["rows"] = body["rows"]
        self._tag = {
            "root_id": body["root_id"],
            "proposed_members": len(result["proposed_members"]),
        }
        target_entity.staging_data = json.dumps(result, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        target_entity.tag = dict(self._tag)


def _support(rows: list[dict], mapping: dict[str, str]) -> dict[str, dict[str, int]]:
    metrics: dict[str, int] = {}
    workbooks: dict[str, set] = {}
    for row in rows:
        if row["status"] in ("new_member", "new_root"):
            target = mapping[row["member_id"]]
            metrics[target] = metrics.get(target, 0) + 1
            workbooks.setdefault(target, set()).add((row["project"], row["workbook"]))
    return {k: {"metrics": metrics[k], "workbooks": len(workbooks[k])} for k in metrics}


def _validate(reply: dict, candidates: list[dict], existing: set[str]):
    raw_members = reply.get("members")
    raw_mapping = reply.get("mapping")
    if not isinstance(raw_members, list) or not isinstance(raw_mapping, dict):
        raise S.Invalid('the reply must be {"members": [...], "mapping": {...}}')
    proposed: dict[str, dict] = {}
    for index, item in enumerate(raw_members):
        if not isinstance(item, dict):
            raise S.Invalid(f"members[{index}] is not an object")
        member_id = S.check_id(item.get("member_id"), f"members[{index}].member_id")
        if member_id in existing:
            raise S.Invalid(
                f"members[{index}].member_id {member_id!r} is already a member of this root; "
                "map to it instead"
            )
        if member_id in proposed:
            raise S.Invalid(f"member {member_id!r} is proposed twice")
        proposed[member_id] = {
            "member_id": member_id,
            **S.check_member(item, f"member {member_id}"),
        }
    wanted = {c["proposed_member_id"] for c in candidates}
    missing = sorted(wanted - set(raw_mapping))
    if missing:
        raise S.Invalid(f"mapping is missing these proposed ids: {missing[:40]}")
    extra = sorted(set(raw_mapping) - wanted)
    if extra:
        raise S.Invalid(f"mapping has ids that were not proposed: {extra[:40]}")
    for key, value in raw_mapping.items():
        if value not in existing and value not in proposed:
            raise S.Invalid(
                f"mapping[{key!r}] = {value!r} is neither an existing member of this root nor in members"
            )
    unused = sorted(set(proposed) - set(raw_mapping.values()))
    if unused:
        raise S.Invalid(f"these members are proposed but nothing maps to them: {unused}")
    defaults = [m for m in proposed.values() if m["is_default"] == "Y"]
    if len(defaults) > 1:
        raise S.Invalid(
            f"at most one proposed member may be is_default=Y, got {[m['member_id'] for m in defaults]}"
        )
    return dict(raw_mapping), proposed


def _fallback(candidates: list[dict]):
    mapping, proposed = {}, {}
    for c in candidates:
        member_id = c["proposed_member_id"]
        mapping[member_id] = member_id
        proposed[member_id] = {"member_id": member_id, **c["member"]}
    return mapping, proposed
