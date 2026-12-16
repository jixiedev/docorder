"""One entity per documented Hive table named in the table list.

The body is the table documentation (``documentation/llm_generated/hive/<schema>/<table>.md``).
The tag carries the paths the later steps need and the sha of every input the
model depends on: the markdown doc, the structured fields JSON, the table's
jsonnet source, and the prompt templates. A change to any of them makes the
table stale, and it is compiled and generated again.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path

from docorder.core.entity import entity_name_ok
from docorder.functions.source_function import SourceFunction, SourceRecord
from docorder.utils.errors import FatalError

DOCS = "documentation/llm_generated/hive"
JSONNET = "documentation/src/hive"
PROMPT_LIB = "semantic_layer/prompts/lib"


class HiveDocSource(SourceFunction):
    """Config keys:

    - ``repo``: data-governance repo root.
    - ``tables``: list file. One ``<schema>.<table>`` per line. ``#`` starts a
      comment. ``*`` alone selects every table with a markdown doc.
    """

    def emit(self) -> Iterable[SourceRecord]:
        repo = self._path("repo", directory=True)
        lib_sha = _sha_text(
            "".join(_sha(p) for p in sorted((repo / PROMPT_LIB).rglob("*")) if p.is_file())
        )
        for schema, table in self._selected(repo):
            name = f"{schema}__{table}"
            if not entity_name_ok(name):
                raise FatalError(f"{self.operator_name}: bad table name {schema}.{table}")
            doc = repo / DOCS / schema / f"{table}.md"
            if not doc.is_file():
                raise FatalError(f"{self.operator_name}:{name}: missing table doc {doc}")
            fields = repo / DOCS / schema / f"{table}.json"
            jsonnet = repo / JSONNET / schema / f"{table}.jsonnet"
            tag = {
                "schema": schema,
                "table": table,
                "doc": str(doc),
                "doc_sha": _sha(doc),
                "fields": str(fields) if fields.is_file() else "",
                "fields_sha": _sha(fields) if fields.is_file() else "",
                "jsonnet": str(jsonnet) if jsonnet.is_file() else "",
                "jsonnet_sha": _sha(jsonnet) if jsonnet.is_file() else "",
                "prompt_lib_sha": lib_sha,
            }
            yield SourceRecord(name, doc.read_text(encoding="utf-8"), tag)

    def _selected(self, repo: Path) -> list[tuple[str, str]]:
        listing = self._path("tables", directory=False)
        lines = []
        for raw in listing.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip().removeprefix("hive.")
            if line:
                lines.append(line)
        if lines == ["*"]:
            return [(p.parent.name, p.stem) for p in sorted((repo / DOCS).glob("*/*.md"))]
        if "*" in lines:
            raise FatalError(f"{self.operator_name}: '*' must be the only entry in {listing}")
        if len(set(lines)) != len(lines):
            raise FatalError(f"{self.operator_name}: {listing} lists a table twice")
        selected = []
        for line in lines:
            if line.count(".") != 1:
                raise FatalError(f"{self.operator_name}: {line!r} must be <schema>.<table>")
            schema, table = line.split(".")
            selected.append((schema, table))
        return selected

    def _path(self, key: str, *, directory: bool) -> Path:
        raw = self.environment.operator_props.get(key)
        if not isinstance(raw, str) or not raw:
            raise FatalError(f"{self.operator_name}: config {key} is required")
        path = Path(raw).expanduser()
        ok = path.is_dir() if directory else path.is_file()
        if not ok:
            raise FatalError(f"{self.operator_name}: {key} not found: {path}")
        return path.resolve()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
