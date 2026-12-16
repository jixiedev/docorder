# hive_ontology

[中文](README.md) · [All data-governance jobs](../README.en.md)

Builds the metric ontology from a sample of the Hive dbt models.

- A **root** is a business concept, such as `gmv`, `refund_amount` or `dau`.
- A **member** is one way of measuring a root: its scope filter, time basis and attribution, such as `time_to_delivery.p90`.
- Every metric of every sampled model is then placed on a root and a member.

Chapter 11 of the guide (`docs/guide.en.md`) walks through this job in detail.

## Pipeline

The job is four sub-jobs, run in this order. Each one writes its result to `runs/.staging/`, where the next one reads it.

| Sub-job | Nodes | Writes |
| --- | --- | --- |
| `raw_root` | `source → librarian → taxonomist_root → publish` | `raw_root.csv`: the first draft of the roots |
| `refine` | `source → optimizer_root → merge_root → publish_final` | `raw_root_patch_log.csv`, `final_root.csv`: the corrected roots |
| `assign` | `source_assign → root_assigner → reduce_assigner → publish_assigner`, then `extract_root → taxonomist_member → combine_root_member → publish_root_member` | `root_assign.json`: each model metric's root; `root_member.csv`: each root's members |
| `member_attribute` | `source_member → assign_member → combine_assign_member → publish_assign_member` | `root_member_assign.json`: each model metric's root and member |

What each node does:
- `librarian`: one call per model; lists its metrics.
- `taxonomist_root`: one call over all models; drafts the roots.
- `optimizer_root`: one call per model; edits a shared patch log. It runs with parallelism 1 because the calls edit the same file.
- `merge_root`: applies the patch log.
- `root_assigner`: places each metric on a root.
- `taxonomist_member`: one call per root; writes its members.
- `assign_member`: places each metric on a member.

`job-topology.html` and the `job-*.html` pages show each sub-job's graph.

## Input

- `HIVE_ONTOLOGY_MODELS`: the Hive dbt models directory, `<repo>/semantic_layer/models/hive`.
- `.input/<name>/`: one folder per sampled model (39). Its `tag.json` holds `{"db", "table"}`, and the model is read from `<models>/<db>/<table>.sql|yml`.

## Output

| File | Contents (latest run) |
| --- | --- |
| `final_root.csv` | 75 roots: `root_id\|root_zh\|kind\|definition\|not_a\|aliases` |
| `root_member.csv` | 455 members: `root_id\|member_id\|member_zh\|definition\|is_default\|scope_filter\|time_basis\|attribution\|aliases`. Member ids are unique within their root only. |
| `root_member_assign.json` | `{"models": [{"model", "model_description", "metrics": [{metric, root_id, member_id, ...}]}]}` |
| `root_assign.json`, `raw_root.csv`, `raw_root_patch_log.csv` | intermediate results |

Finished runs are kept in numbered subfolders of `runs/.staging/`; the latest is `1107/`. `tableau_ontology` reads the newest subfolder that has all three main files.

## Run

```bash
uv run python examples/data-governance/hive_ontology/job.py raw_root
uv run python examples/data-governance/hive_ontology/job.py refine
uv run python examples/data-governance/hive_ontology/job.py assign
uv run python examples/data-governance/hive_ontology/job.py member_attribute
```

By default each sub-job clears its previous outputs (`--from-scratch`). Pass `--no-from-scratch` to resume one instead.

## Settings (`.env`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `HIVE_ONTOLOGY_MODELS` | required | Hive dbt models directory |
| `HIVE_ONTOLOGY_INPUT` | `./.input` | sampled model folders |
| `HIVE_ONTOLOGY_PARALLELISM` | `8` | agent calls at once in map and fanout nodes |
| `DOCORDER_LLM` | `cursor` | `cursor` or `minimax` |
| `MCODE_BIN`, `MCODE_MODEL`, `MCODE_TIMEOUT` | see `.env` | MiniMax Code client, when `DOCORDER_LLM=minimax` |
