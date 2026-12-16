# model_assign

[中文](README.md) · [All data-governance jobs](../README.en.md)

Places every metric of the Hive models and the Tableau models on the expanded metric ontology, and writes one assignment file for both kinds of model.

`hive_ontology` built the ontology from Hive models, and `tableau_ontology` grew it from Tableau models. Each job placed only its own models, and each one placed them while the ontology was still changing. This job places them all again on the final ontology, so a Hive metric can land on a member that a Tableau model added, and the other way round.

The ontology is fixed here: the job chooses members, it never adds a root or a member. A business metric that no member covers is recorded as `no_fit`, for the next round of ontology growth.

## Pipeline

```text
source → assign_metrics → combine → publish_files
```

| Node | Type | What it does |
| --- | --- | --- |
| `source` | source | One entity per model in `.input/models.txt`. Body: the model's kind (`hive` or `tableau`), database and files, description, every metric definition, and `prior` (where an earlier job placed each metric, and whether that member still exists). A Tableau brief also has its project, workbook, the Hive tables it reads, and `hive_evidence` (the earlier placements of those Hive models' metrics). Tag: the model sha, the ontology sha, and the sha of the prior placements. |
| `assign_metrics` | map | One agent call per model. Each metric becomes `assigned` (a root and member, with `related_ratio`), `no_fit`, or `not_business`. The reply is checked against the ontology; a bad reply is sent back with the error. A model whose attempts all fail is recorded, not raised. |
| `combine` | reduce | The output files below. |
| `publish_files` | apply | Writes them to `runs/.staging/`. |

## Input

- `.input/models.txt`: one `hive/<db>/<model>` or `tableau/<project>/<workbook>/<model>` per line, relative to `<repo>/semantic_layer/models`. It lists hive_ontology's 39 Hive models and the 80 Tableau models tableau_ontology placed.
- The ontology: tableau_ontology's `expanded_final_root.csv` and `expanded_root_member.csv`.
- Prior placements: hive_ontology's `root_member_assign.json` (newest run) and tableau_ontology's `tableau_metric_assign.csv`.

## Output (`runs/.staging/`)

| File | Contents |
| --- | --- |
| `final_root.csv`, `root_member.csv` | The ontology the metrics were placed on, copied, so the three main files always belong together |
| `root_member_assign.json` | `{"models": [...]}`, Hive models first. Each model has `model`, `kind`, `database`, `path`, `model_description`, `hive_table` (Hive) or `tableau` (Tableau), and its `assigned` metrics: `metric`, `label`, `root_id`, `member_id`, `related_ratio`, `agg`, `kind`, `confidence`, `metric_description`, `evidence`. The same shape as hive_ontology's file, plus the model fields |
| `unplaced_metrics.csv` | The `no_fit` and `not_business` metrics, to review |
| `member_usage.csv` | For each member: how many Hive and Tableau metrics and models sit on it |
| `model_assign_summary.json` | Models per kind, metrics per status, changes against the prior placements (`same`, `moved`, `newly_assigned`, `unassigned_now`), members covered, failed models |

`related_ratio` ranks the models that share a member. The prompt gives a rubric: 1.0 for the exact recipe at the member's grain or finer over the full history (typically the base fact table); 0.9 for a pre-aggregated or extract-windowed copy; 0.8 for an extra restriction or a fixed time window; 0.7 for an approximation (fan-out risk, proxy column); below that, `no_fit`.

`agg` comes from the metric yml (its `agg` for a simple metric, else its type, such as `ratio`), and `kind` from the root; the agent does not write them.

Latest run (2026-11-30, Claude Code, ontology of 176 roots and 1,143 members):

| | Assigned | `no_fit` | `not_business` | `related_ratio` 1.0 | 0.9–0.95 | 0.8–0.85 | 0.7–0.75 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Hive (39 models) | 674 | 10 | 30 | 533 | 97 | 22 | 22 |
| Tableau (80 models) | 1,405 | 32 | 66 | 19 | 685 | 327 | 374 |

1,125 of the 1,143 members have a model: 441 a Hive model, 684 only Tableau models. How the expansion threshold and the `related_ratio` rubric were tuned is written up in [golden_query: problems and fixes](../golden_query/README.en.md#problems-and-fixes).

## Run

```bash
uv run python examples/data-governance/model_assign/job.py
uv run python examples/data-governance/model_assign/job.py --retry-failed
```

A rerun skips models whose brief is unchanged. A model is redone when its yml, the ontology, or the prior placements change. Keep `--epoch` fixed (default `expanded`) to resume.

## Settings (`.env`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | required | data-governance repo root |
| `DOCORDER_LLM` | `cursor` | agent tool preset: `cursor` or `claude` (Claude Code in print mode, read-only tools) |
| `CLAUDE_BIN` | `claude` | the Claude Code executable, for `DOCORDER_LLM=claude` |
| `TABLEAU_ONTOLOGY_OUTPUT` | `../tableau_ontology/runs/.staging` | the expanded ontology and the Tableau placements |
| `HIVE_ONTOLOGY_OUTPUT` | `../hive_ontology/runs/.staging` | the Hive placements (the folder, else its newest complete subfolder) |
| `MODEL_ASSIGN_MODELS` | `./.input/models.txt` | the model list |
| `MODEL_ASSIGN_PARALLELISM` | `8` | agent calls at once |
| `MODEL_ASSIGN_ATTEMPTS` | `3` | agent calls per model |
| `MODEL_ASSIGN_TIMEOUT` | `1200` | seconds per agent call |
