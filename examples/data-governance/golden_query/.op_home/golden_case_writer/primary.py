"""One LLM call per golden metric. The body is one validated eval case as JSON."""

from __future__ import annotations

import json
import re

from docorder.functions.impl.template_to_llm import complete_prompt
from docorder.functions.map_function import MapFunction
from docorder.utils.errors import DocorderError, FatalError

CASE_KEYS = ("name", "query", "tools", "expected_table_cards", "expected_output", "expected_sql")
SQL_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
TOOL_KEYS = ("required", "allowed", "forbidden")
NAME = re.compile(r"^[a-z][a-z0-9_]{2,79}$")
FORMAT_HINT = "Do not wrap it in markdown fences and do not add any other text."


class GoldenCaseWriter(MapFunction):
    def transform_data(self, source_entity, target_entity):
        brief = json.loads(source_entity.read_text())
        tools = self._agent_tools()
        reply = complete_prompt(self, source=source_entity, target=target_entity)
        case = _parse(reply, self.operator_name, source_entity.name)
        case = _validate(case, brief, tools, f"{self.operator_name}:{source_entity.name}")
        target_entity.staging_data = json.dumps(case, ensure_ascii=False, indent=2) + "\n"

    def transform_props(self, source_entity, target_entity):
        target_entity.tag = dict(source_entity.tag)

    def _agent_tools(self) -> set[str]:
        raw = self.environment.operator_props.get("agent_tools")
        if not isinstance(raw, dict) or not raw:
            raise FatalError(f"{self.operator_name}: agent_tools must be a non-empty object")
        return set(raw)


def _parse(reply: str, owner: str, name: str) -> dict:
    fenced = re.search(r"```(?:json)?\s*\n(.*?)```", reply, re.DOTALL)
    body = fenced.group(1) if fenced else reply
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        raise DocorderError(f"{owner}:{name}: reply has no JSON object")
    try:
        payload = json.loads(body[start : end + 1])
    except json.JSONDecodeError as exc:
        raise DocorderError(f"{owner}:{name}: reply JSON is invalid: {exc}") from exc
    # Accept the full file shape too: {"cases": [case]}.
    if isinstance(payload, dict) and isinstance(payload.get("cases"), list):
        if len(payload["cases"]) != 1:
            raise DocorderError(f"{owner}:{name}: expected exactly one case")
        payload = payload["cases"][0]
    if not isinstance(payload, dict):
        raise DocorderError(f"{owner}:{name}: case is not an object")
    return payload


def _validate(case: dict, brief: dict, agent_tools: set[str], owner: str) -> dict:
    """Return a clean case with only the eval keys. A bad reply is retryable."""
    missing = [key for key in CASE_KEYS if key not in case]
    if missing:
        raise DocorderError(f"{owner}: case is missing {missing}")

    name = case["name"]
    if not isinstance(name, str) or not NAME.match(name):
        raise DocorderError(f"{owner}: name {name!r} must be lower snake_case")

    query = case["query"]
    if not isinstance(query, str) or not query.strip():
        raise DocorderError(f"{owner}: query is empty")
    query = " ".join(query.split())
    if FORMAT_HINT not in query:
        raise DocorderError(f"{owner}: query must end with the answer-format instruction")

    model = brief["model"]
    table = model["table"]
    identity = model["table_identity"]
    metric = brief["metric"]["name"]
    # The answer must not be handed to the agent in the question.
    lowered = query.lower()
    # Identifier-like names (with an underscore) are answers, not business words.
    leaks = [identity.lower()] + [item.lower() for item in (table, metric) if "_" in item]
    for leaked in leaks:
        if leaked in lowered:
            raise DocorderError(f"{owner}: query leaks the answer {leaked!r}")

    tools = case["tools"]
    if not isinstance(tools, dict):
        raise DocorderError(f"{owner}: tools must be an object")
    clean_tools: dict[str, list[str]] = {}
    for key in TOOL_KEYS:
        items = tools.get(key, [])
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise DocorderError(f"{owner}: tools.{key} must be a list of strings")
        unknown = sorted(set(items) - agent_tools)
        if unknown:
            raise DocorderError(f"{owner}: tools.{key} names unknown tools {unknown}")
        clean_tools[key] = sorted(dict.fromkeys(items))
    if not clean_tools["required"]:
        raise DocorderError(f"{owner}: tools.required is empty")
    if not set(clean_tools["required"]) <= set(clean_tools["allowed"]):
        raise DocorderError(f"{owner}: tools.required must be a subset of tools.allowed")
    if set(clean_tools["allowed"]) & set(clean_tools["forbidden"]):
        raise DocorderError(f"{owner}: a tool is both allowed and forbidden")

    cards = case["expected_table_cards"]
    if not isinstance(cards, list) or not cards or not all(isinstance(item, str) and item for item in cards):
        raise DocorderError(f"{owner}: expected_table_cards must be a non-empty list of strings")
    bad = [item for item in cards if item.count(".") != 1]
    if bad:
        raise DocorderError(f"{owner}: expected_table_cards must be {{database}}.{{table}}, got {bad}")
    if identity not in cards:
        raise DocorderError(f"{owner}: expected_table_cards must include {identity!r}")

    expected = case["expected_output"]
    allowed_outputs = {identity, f"{identity}.{metric}"}
    if expected not in allowed_outputs:
        raise DocorderError(f"{owner}: expected_output {expected!r} must be one of {sorted(allowed_outputs)}")
    if expected == identity and "{database}.{table}.{metric}" in query:
        raise DocorderError(f"{owner}: query asks for a metric but expected_output is the table")
    if expected != identity and "{database}.{table}.{metric}" not in query:
        raise DocorderError(f"{owner}: query must ask for {{database}}.{{table}}.{{metric}}")

    sql = case["expected_sql"]
    if not isinstance(sql, str) or not sql.strip():
        raise DocorderError(f"{owner}: expected_sql is empty")
    sql = sql.strip().rstrip(";").strip()
    if sql.startswith("```"):
        raise DocorderError(f"{owner}: expected_sql must not be fenced")
    if not SQL_START.match(sql):
        raise DocorderError(f"{owner}: expected_sql must be one SELECT or WITH statement")
    if ";" in sql:
        raise DocorderError(f"{owner}: expected_sql must be a single statement")
    if identity.lower() not in sql.lower():
        raise DocorderError(f"{owner}: expected_sql must read from {identity}")
    for marker in ("Dimension(", "{{", "}}"):
        if marker in sql:
            raise DocorderError(f"{owner}: expected_sql has unresolved semantic-layer syntax {marker!r}")

    return {
        "name": name,
        "query": query,
        "tools": clean_tools,
        "expected_table_cards": list(dict.fromkeys(cards)),
        "expected_output": expected,
        "expected_sql": sql,
    }
