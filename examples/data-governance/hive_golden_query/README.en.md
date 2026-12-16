# hive_golden_query

[中文](README.md) · [All data-governance jobs](../README.en.md)

Writes golden eval cases for the Hive dbt models. A case is a business question, plus the table or metric a data agent should answer with and the golden SQL. The cases are built on the ontology: each one tests whether the agent can get from a concept (root) and a recipe (member) to the right table and metric.

## Pipeline

```text
source → split_golden_metric → golden_case_writer → combine_golden_cases → publish_golden_eval
```

| Node | Type | What it does |
| --- | --- | --- |
| `source` | source | Reads `.input/golden_query_metrics/` (one CSV entity). |
| `split_golden_metric` | fanout | One entity per CSV row (`{db}__{model}__{metric}`). Body: the metric, member and root, the model's `.yml` and `.sql` paths, and the sibling rows of the same root. `fingerprint.record` hashes the model files, so a model change regenerates its case. |
| `golden_case_writer` | map | One agent call per row. The agent reads the brief and the model files and writes one case. The reply is checked: the format, the answer must not appear in the question, and `expected_output` must be a table or `table.metric`. A bad reply is retried. |
| `combine_golden_cases` | reduce | `{"models": [...], "cases": [...]}`, in CSV row order. Duplicate case names get a suffix. |
| `publish_golden_eval` | apply | Writes `runs/.staging/hive_golden_query_eval.json`. |

## Input

`.input/golden_query_metrics/data` is a CSV of 70 hand-picked rows covering 46 roots and 25 Hive models. Each row joins one ontology placement to one dbt metric:

- root: `golden_group`, `root_id`, `root_zh`, `root_kind`
- member: `member_id`, `member_zh`, `is_default`, `scope_filter`, `time_basis`, `member_aliases`
- metric: `db`, `model`, `metric`, `metric_type`, `metric_spec`, `agg`, `metric_description`, `related_ratio`, `confidence`
- `selection_reason`, which decides the kind of question:

| `selection_reason` | Rows | The question asks for |
| --- | --- | --- |
| `root_primary` | 46 | The canonical dataset for the concept |
| `same_member_other_table` | 12 | The same measurement on this table, using grain, scope or source to rule out the sibling table |
| `member_variant` | 12 | A specific variant (filter, status or scope), answered with the metric |

## Output

`runs/.staging/hive_golden_query_eval.json`. Each case has `name`, `query`, `tools`, `expected_table_cards`, `expected_output` and `expected_sql`. The file kept from the last run is still named `golden_query_eval.json`, the name the job used before the rename.

## Run

```bash
uv run python examples/data-governance/hive_golden_query/job.py
```

By default the run clears previous outputs (`--from-scratch`) and writes every case again. Pass `--no-from-scratch` to keep finished cases.

## Settings (`.env`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `HIVE_GOLDEN_QUERY_MODELS` | required | Hive dbt models directory, `<repo>/semantic_layer/models/hive` |
| `HIVE_GOLDEN_QUERY_INPUT` | `./.input` | input directory |
| `GOLDEN_EVAL_MODELS` | `MiniMax-M3` | eval model labels written into the file |
| `DOCORDER_LLM` | `cursor` | `cursor` or `minimax` |
| `MCODE_BIN`, `MCODE_MODEL`, `MCODE_TIMEOUT` | see `.env` | MiniMax Code client, when `DOCORDER_LLM=minimax` |
