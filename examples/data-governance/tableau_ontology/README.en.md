# tableau_ontology

[中文](README.md) · [All data-governance jobs](../README.en.md)

Grows the metric ontology that `hive_ontology` built, using the Tableau dbt models. It starts from hive_ontology's roots, members and metric placements, and places every metric of a sample of Tableau models. Where a metric fits nothing that exists, it proposes new roots and members. hive_ontology's files are only read, never written. Everything goes to this job's `runs/.staging/` for review.

## Pipeline

```text
source → assign_metrics → collect → propose_roots → split_root → propose_members → combine → publish_files
```

| Node | Type | What it does |
| --- | --- | --- |
| `source` | source | One entity per sampled Tableau model. Body: the Tableau context (project, workbook, physical tables), every metric definition, and how hive_ontology placed the metrics of the Hive models it reads. Tag: the model sha and the ontology sha. |
| `assign_metrics` | map | One agent call per model. Each metric becomes `existing_member`, `new_member` (of an existing root), `new_root`, or `not_business`. The reply is validated against the ontology, and bad replies are retried with the error. |
| `collect` | reduce | Every metric row from every model, plus the failed models. |
| `propose_roots` | map | One agent call over all proposed new roots. It merges proposals that mean the same thing, or maps them onto existing roots. |
| `split_root` | fanout | One entity per root, plus `unassigned-metrics`. |
| `propose_members` | map | One agent call per root that has proposed members. It merges them, or maps them onto existing members of that root. |
| `combine` | reduce | Builds the review files. No agent call. |
| `publish_files` | apply | Writes each review file to `runs/.staging/`. |

When every attempt of a merge fails, the proposals are kept unmerged and marked unreviewed (`roots_reviewed` / `members_reviewed` is false). `--retry-failed` redoes those merges.

## Input

- `DATA_GOVERNANCE_REPO`: Tableau models are read from `<repo>/semantic_layer/models/tableau`, and the agent works in `<repo>/semantic_layer`.
- hive_ontology's output: `final_root.csv`, `root_member.csv` and `root_member_assign.json`, from the newest subfolder of `../hive_ontology/runs/.staging` that has all three.
- `.input/models.txt`: the sample, one `<project>/<workbook>/<stem>` per line. `*` alone selects every Tableau model.

### Choosing the sample

`select_models.py` writes `.input/models.txt`. It is deterministic and makes no LLM call:

1. It drops noise: test, dev, copy, temp, deprecated and wip datasources; models with fewer than `--min-metrics` business metrics; and exact copies (the same view SQL).
2. It keeps one model per set of Hive tables read.
3. It scores each metric signature (type, aggregation, expression, filter). A metric hive_ontology has not seen weighs 1.0; one it has seen weighs `--known-weight`.
4. It takes one model per Tableau project first, then fills the budget greedily, at most `--per-project` per project.

```bash
uv run python examples/data-governance/tableau_ontology/select_models.py --budget 80 --per-project 8
```

The current sample is 80 models. They cover 1,190 of the 1,783 distinct metric signatures.

## Output

All files are written to `runs/.staging/`. Member ids are unique within a root, so members are always keyed by `(root_id, member_id)`.

| File | Contents |
| --- | --- |
| `tableau_metric_assign.csv` | Every Tableau metric with its status, final root and member, confidence and evidence |
| `proposed_root.csv` | Every proposed new root, in `final_root.csv`'s columns plus `metrics`, `workbooks` and `strength` |
| `proposed_member.csv` | Every proposed new member, in `root_member.csv`'s columns plus the same three |
| `member_usage.csv` | How many Tableau metrics and workbooks use each existing hive member |
| `expanded_final_root.csv` | Draft: hive_ontology's roots, unchanged, plus the new roots with `strength = proposed` |
| `expanded_root_member.csv` | Draft: hive_ontology's members, unchanged, plus every member of the new roots in the draft (each new root gets one default), plus the new members of existing roots with `strength = proposed` |
| `tableau_ontology_summary.json` | Counts and failures |

A proposal's `strength` is `proposed` when at least `TABLEAU_ONTOLOGY_MIN_WORKBOOKS` distinct workbooks use it; otherwise it is `weak`. A new root in the draft brings all its members, because members are split more thinly than their root. Otherwise, weak proposals appear only in the `proposed_*` files. Every run redoes `combine` and `publish_files` (no agent calls), so a threshold change takes effect on the next run.

The `expanded_*` files use hive_ontology's columns, so once reviewed they can replace `final_root.csv` and `root_member.csv`.

Latest run:
- 1,503 metrics: 438 existing members, 576 new members, 418 new roots, 71 not business.
- 101 proposed roots and 688 proposed members, all strong at `TABLEAU_ONTOLOGY_MIN_WORKBOOKS=1` (at 2: 36 roots and 74 members).
- Drafts of 176 roots and 1,143 members (at 2: 111 and 652).

## Run

```bash
uv run python examples/data-governance/tableau_ontology/job.py
uv run python examples/data-governance/tableau_ontology/job.py --retry-failed
```

A rerun skips models whose `.yml` and the hive_ontology output are unchanged. `--retry-failed` deletes failed assignments and merges that fell back, so they run again. Keep `--epoch` fixed (default `tableau`) to resume.

## Settings (`.env`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | required | data-governance repo root |
| `DOCORDER_LLM` | `cursor` | agent tool preset |
| `HIVE_ONTOLOGY_OUTPUT` | `../hive_ontology/runs/.staging` | hive_ontology output folder, or its parent |
| `TABLEAU_ONTOLOGY_MODELS` | `./.input/models.txt` | model list file |
| `TABLEAU_ONTOLOGY_PARALLELISM` | `8` | agent calls at once |
| `TABLEAU_ONTOLOGY_ATTEMPTS` | `3` | agent calls per step |
| `TABLEAU_ONTOLOGY_TIMEOUT` | `1200` | seconds per agent call |
| `TABLEAU_ONTOLOGY_MIN_WORKBOOKS` | `1` | workbooks a proposal needs to enter the drafts |
