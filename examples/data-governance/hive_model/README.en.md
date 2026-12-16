# hive_model

[中文](README.md) · [All data-governance jobs](../README.en.md)

Generates a dbt model (`.sql` and `.yml`) for each documented Hive table. The models are the base layer the rest of the case builds on: `hive_ontology` reads their metrics, and the Tableau models select from them.

## Pipeline

```text
source → compile_prompt → generate_hive_model
```

| Node | Type | What it does |
| --- | --- | --- |
| `source` | source | One entity per Hive table in the list. Body: the table doc `<repo>/documentation/llm_generated/hive/<schema>/<table>.md`. Tag: input paths and the sha of the doc, fields JSON, jsonnet source and prompt templates. |
| `compile_prompt` | map | Compiles the physical-table prompt with the repo's jsonnet templates. No LLM call. Body: the prompt. |
| `generate_hive_model` | map | One agent call per table. The agent writes `runs/.staging/models/hive/<schema>/<model>.sql` and `.yml`. `fingerprint.record` hashes both files into the tag. Retried once on error. |

## Input

- `DATA_GOVERNANCE_REPO`: the data-governance repo. The table docs are read from `documentation/llm_generated/hive`. The repo is only read.
- `.input/tables.txt`: one `<schema>.<table>` per line. `*` alone selects every documented table (the current setting).

## Output

`runs/.staging/models/hive/<schema>/<model>.sql|yml`: 369 models across 35 schemas in the current run.

## Run

```bash
uv run python examples/data-governance/hive_model/job.py
```

A rerun skips tables whose doc, fields JSON, jsonnet source and prompt templates are unchanged. Keep `--epoch` fixed (default `hive`) to resume.

## Settings (`.env`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | required | data-governance repo root |
| `DOCORDER_LLM` | `cursor` | agent tool preset |
| `HIVE_MODEL_TABLES` | `./.input/tables.txt` | table list file |
| `HIVE_MODEL_PARALLELISM` | `8` | agent calls at once |
