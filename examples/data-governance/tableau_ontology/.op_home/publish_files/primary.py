"""Write each file in the upstream ``{"files": {name: text}}`` body to the job staging directory.

Only the job's own ``.staging`` directory is written. Files this node published
before and no longer produces are removed.
"""

from __future__ import annotations

import json

from docorder.core.entity import Entity
from docorder.functions.apply_function import ApplyFunction
from docorder.utils.errors import FatalError

PUBLISHED = ".published-ontology-files"


class PublishFiles(ApplyFunction):
    def apply(self, entity: Entity) -> None:
        files = json.loads(entity.read_text()).get("files")
        if not isinstance(files, dict):
            raise FatalError(f"{self.operator_name}: {entity.name} has no files object")
        staging = self.operator.run_context.job.staging_path
        staging.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            if not isinstance(name, str) or "/" in name or name.startswith("."):
                raise FatalError(f"{self.operator_name}: bad file name {name!r}")
            (staging / name).write_text(text, encoding="utf-8")
        record = staging / PUBLISHED
        old = set(record.read_text().split()) if record.is_file() else set()
        for name in old - set(files):
            (staging / name).unlink(missing_ok=True)
        record.write_text("\n".join(sorted(files)) + "\n")
