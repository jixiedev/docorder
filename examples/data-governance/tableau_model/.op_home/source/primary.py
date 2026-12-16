"""One entity per compiled Tableau datasource prompt named in the datasource list.

The body is the compiled prompt. The tag carries the paths the generator needs
and a hash of every Hive model the datasource reads, so a Hive model change
makes the downstream entity stale and it is generated again.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

from docorder.core.entity import entity_name_ok
from docorder.functions.source_function import SourceFunction, SourceRecord
from docorder.utils.errors import FatalError

PROMPTS = "semantic_layer/prompts/prompt_released/tableau"
CATALOGS = "semantic_layer/prompts/src/tableau"
TABLEAU_MODELS = "semantic_layer/models/tableau"
HIVE_MODELS = "semantic_layer/models/hive"


class TableauPromptSource(SourceFunction):
    """Config keys:

    - ``repo``: data-governance repo root.
    - ``datasources``: list file. One ``<project>/<workbook>/<stem>`` per line,
      relative to ``semantic_layer/prompts/prompt_released/tableau``. ``#``
      starts a comment. ``*`` alone selects every compiled prompt.
    """

    def emit(self) -> Iterable[SourceRecord]:
        repo = self._path("repo", directory=True)
        seen: dict[str, str] = {}
        for rel in self._selected(repo):
            stem = rel.rsplit("/", 1)[-1]
            if not entity_name_ok(stem):
                raise FatalError(f"{self.operator_name}: bad datasource name {rel!r}")
            if stem in seen:
                raise FatalError(
                    f"{self.operator_name}: {stem} is listed twice ({seen[stem]}, {rel})"
                )
            seen[stem] = rel
            yield self._record(repo, rel, stem)

    def _selected(self, repo: Path) -> list[str]:
        listing = self._path("datasources", directory=False)
        prompts = repo / PROMPTS
        lines = []
        for raw in listing.read_text(encoding="utf-8").splitlines():
            line = raw.split("#", 1)[0].strip().strip("/")
            if line.endswith(".prompt"):
                line = line[: -len(".prompt")]
            if line:
                lines.append(line)
        if lines == ["*"]:
            return sorted(
                str(p.relative_to(prompts))[: -len(".prompt")] for p in prompts.rglob("*.prompt")
            )
        if "*" in lines:
            raise FatalError(f"{self.operator_name}: '*' must be the only entry in {listing}")
        return lines

    def _record(self, repo: Path, rel: str, stem: str) -> SourceRecord:
        prompt = repo / PROMPTS / f"{rel}.prompt"
        catalog = repo / CATALOGS / f"{rel}.json"
        for path in (prompt, catalog):
            if not path.is_file():
                raise FatalError(f"{self.operator_name}:{stem}: missing {path}")
        try:
            payload = json.loads(catalog.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise FatalError(f"{self.operator_name}:{stem}: catalog is not JSON: {exc}") from exc
        tables = payload.get("physical_tables") or []
        if not tables and payload.get("physical_table"):
            tables = [payload["physical_table"]]
        hive: dict[str, str] = {}
        missing: list[str] = []
        for table in tables:
            found = _hive_model(repo, str(table))
            if found is None:
                missing.append(str(table))
                continue
            for path in found:
                hive[str(path.relative_to(repo))] = _sha(path)
        blocked = ""
        if missing:
            blocked = f"missing Hive models: {', '.join(missing)}"
        elif not tables or not str((payload.get("view") or {}).get("sql") or "").strip():
            blocked = "catalog has no physical_tables or no view.sql"
        tag = {
            "datasource": rel,
            "model": stem,
            "prompt": str(prompt),
            "catalog": str(catalog),
            "catalog_sha": _sha(catalog),
            "sql": str(repo / TABLEAU_MODELS / f"{rel}.sql"),
            "yml": str(repo / TABLEAU_MODELS / f"{rel}.yml"),
            "physical_tables": [str(t) for t in tables],
            "hive_models": dict(sorted(hive.items())),
            "missing_hive": missing,
            "blocked_reason": blocked,
        }
        return SourceRecord(stem, prompt.read_text(encoding="utf-8"), tag)

    def _path(self, key: str, *, directory: bool) -> Path:
        raw = self.environment.operator_props.get(key)
        if not isinstance(raw, str) or not raw:
            raise FatalError(f"{self.operator_name}: config {key} is required")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = self.artifact.home / path
        ok = path.is_dir() if directory else path.is_file()
        if not ok:
            raise FatalError(f"{self.operator_name}: {key} not found: {path}")
        return path.resolve()


def _hive_model(repo: Path, table: str) -> tuple[Path, Path] | None:
    """The .sql and .yml for ``schema.table``. Files are named ``table`` or ``schema__table``."""
    table = table.strip().removeprefix("hive.")
    if "." not in table:
        return None
    schema, name = table.split(".", 1)
    folder = repo / HIVE_MODELS / schema
    for base in (name, f"{schema}__{name}"):
        sql, yml = folder / f"{base}.sql", folder / f"{base}.yml"
        if sql.is_file() and yml.is_file():
            return sql, yml
    return None


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
