"""Run one compiled physical-table prompt through the LLM agent.

The agent reads the table documentation named in the prompt and writes the dbt
model to ``<staging>/models/hive/<schema>/<table>.sql`` and ``.yml`` (or
``<schema>__<table>``). The data-governance repo is read, never written.
``fingerprint.record`` in ``props.json`` hashes the two files into the entity tag.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from docorder.core.entity import Entity
from docorder.functions.map_function import MapFunction
from docorder.utils.errors import DocorderError, FatalError
from docorder.utils.llm_tool import LLMTool

# The compiled prompt targets the repo's models folder. This keeps the repo
# read-only and puts the model in the job output instead.
OUTPUT_NOTE = """

## Output location (overrides the paths above)

Do not modify any file in the repo. Write the two model files to this folder instead:

`{folder}`

Name them `{table}.sql` and `{table}.yml`, or `{schema}__{table}.sql` and `.yml` if that is the
model name you choose. Skip the `sources.yml` edit.
"""


class GenerateHiveModel(MapFunction):
    """Config keys:

    - ``repo``: data-governance repo root. The agent workspace.
    - ``tool``: LLM tool preset name, file path, or object (see ``LLMTool``).
    """

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.tag
        folder = self._folder(tag["schema"])
        folder.mkdir(parents=True, exist_ok=True)
        prompt = source_entity.read_text() + OUTPUT_NOTE.format(
            folder=folder, schema=tag["schema"], table=tag["table"]
        )
        tool = LLMTool.resolve(self._props(), self.artifact)
        tool.complete(prompt, self._repo())
        self._model_files(tag["schema"], tag["table"], source_entity.name)

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.carried_tag()
        sql, yml = self._model_files(tag["schema"], tag["table"], source_entity.name)
        target_entity.tag = {
            "schema": tag["schema"],
            "table": tag["table"],
            "model": sql.stem,
            "doc": tag["doc"],
            "sql": str(sql),
            "yml": str(yml),
        }

    def _model_files(self, schema: str, table: str, name: str) -> tuple[Path, Path]:
        folder = self._folder(schema)
        for base in (table, f"{schema}__{table}"):
            sql, yml = folder / f"{base}.sql", folder / f"{base}.yml"
            if sql.is_file() and yml.is_file():
                return sql, yml
        raise DocorderError(
            f"{self.operator_name}:{name}: model files were not written to {folder}"
        )

    def _folder(self, schema: str) -> Path:
        return self.operator.run_context.job.staging_path / "models" / "hive" / schema

    def _repo(self) -> Path:
        raw = self._props().get("repo")
        if not isinstance(raw, str) or not Path(raw).is_dir():
            raise FatalError(f"{self.operator_name}: repo must be an existing directory")
        return Path(raw)

    def _props(self) -> dict[str, Any]:
        return self.environment.operator_props
