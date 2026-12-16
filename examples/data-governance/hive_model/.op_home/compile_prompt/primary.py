"""Compile the physical-table prompt for one Hive table. No LLM call.

Runs the repo's prompt compiler, the same command as
``documentation/Makefile`` target ``semantic-physical``::

    jsonnet -J semantic_layer/prompts/lib \\
        --ext-str platform=hive --ext-str container=<schema> --ext-str table_name=<table> \\
        semantic_layer/prompts/lib/cli_physical_table.jsonnet | jq -r .prompt

The body is the compiled prompt with the same three header lines the Makefile writes.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from docorder.core.entity import Entity
from docorder.functions.map_function import MapFunction
from docorder.utils.errors import DocorderError, FatalError

LIB = "semantic_layer/prompts/lib"


class CompilePrompt(MapFunction):
    """Config keys: ``repo`` (data-governance repo root)."""

    def transform_data(self, source_entity: Entity, target_entity: Entity) -> None:
        tag = source_entity.tag
        repo = Path(self.environment.operator_props["repo"])
        lib = repo / LIB
        argv = [
            "jsonnet",
            "-J",
            str(lib),
            "--ext-str",
            "platform=hive",
            "--ext-str",
            f"container={tag['schema']}",
            "--ext-str",
            f"table_name={tag['table']}",
            str(lib / "cli_physical_table.jsonnet"),
        ]
        try:
            done = subprocess.run(argv, capture_output=True, text=True, cwd=repo, check=False)
        except FileNotFoundError as exc:
            raise FatalError(f"{self.operator_name}: jsonnet is not on PATH") from exc
        if done.returncode != 0:
            raise DocorderError(f"{self.operator_name}:{source_entity.name}: {done.stderr[-2000:]}")
        prompt = json.loads(done.stdout)["prompt"]
        header = (
            "# create_physical_table prompt\n"
            f"# Source: documentation/src/hive/{tag['schema']}/{tag['table']}.jsonnet\n"
            "# Template: semantic_layer/prompts/lib/templates/create_physical_table.template\n\n"
        )
        target_entity.staging_data = header + prompt.rstrip("\n") + "\n"

    def transform_props(self, source_entity: Entity, target_entity: Entity) -> None:
        target_entity.tag = source_entity.carried_tag()
