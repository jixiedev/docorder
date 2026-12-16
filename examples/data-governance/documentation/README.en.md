# documentation

[中文](README.md) · [All data-governance jobs](../README.en.md)

The smallest job in the case. It renders a table-documentation prompt for each Hive table and writes the prompts to `.output/`. It calls no model and needs no external repo, so `make quality` runs it as a smoke test.

## Pipeline

```text
read_table_list → json_to_common_prompt → output
```

| Node | Type | What it does |
| --- | --- | --- |
| `read_table_list` | source (`DirectorySource`) | One entity per folder under `.input/`. Its `tag.json` holds `{"table", "database", "platform"}`. |
| `json_to_common_prompt` | map (`TemplateToPrompt`) | Renders `.op_home/json_to_common_prompt/lib/common.prompt` with the entity's tag. |
| `output` | apply (`Output`) | Writes each prompt to `.output/<entity>`. |

`.op_home/` also holds `json_to_field_prompt`, `json_to_mapping_prompt` and `json_to_time_prompt`. These are other prompt templates that `job.py` does not wire in; add a node to use one.

## Input

`.input/` holds three tables: `core_data_fct_dau`, `core_data_fct_gmv` and `core_data_fct_trans`.

## Output

`.output/<entity>`: one rendered prompt per table.

## Run

```bash
uv run python examples/data-governance/documentation/job.py
```

or `make quality`. Each run uses epoch `demo` and starts from scratch.
