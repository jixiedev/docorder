# golden_query

[中文](README.md) · [All data-governance jobs](../README.en.md)

Writes golden eval cases from the metric ontology. Each case is a business question about one member (a measurement recipe of a root), and its expected answer is the model that computes it: a Hive model or a Tableau model. It reads `model_assign`'s output, where the metrics of both kinds of model are placed on the same ontology.

The cases are for evaluating a data agent (tahoepilot's Warehouse agent): from a business question, does it find the right member, and a model whose metric computes it?

## Pipeline

```text
select_golden.py → .input/golden_rows.csv
source → write_case → combine_cases → publish_eval
```

| Node | Type | What it does |
| --- | --- | --- |
| `source` | source | One entity per golden row. Body: a JSON brief (see below). Tag: the row, and the sha of the target model files and of model_assign's placements. |
| `write_case` | map | One agent call per row. The reply is checked: the format; no answer leak (model, table, or metric names, `semantic_bi`, hash suffixes); `expected_models` come from this member's models and start with the target; the reference SQL is one statement that reads only Hive tables, and all of `expected_tables` (for a Tableau target, each table must be in its `physical_tables` or read by its SQL). With `GOLDEN_SQL_CHECK` set, the SQL must also compile on Trino. A bad reply is sent back with the error. A row whose attempts all fail is recorded, not raised. |
| `combine_cases` | reduce | `{"models": [...], "cases": [...], "failed": [...]}`, in row order. Duplicate case names get a suffix. |
| `publish_eval` | apply | Writes `runs/.staging/golden_query_eval.json`. |

The brief for each row contains:
- `root` and `member`: their full definitions.
- `sibling_members` (the root's other members) and `lookalike_roots` (its `not_a`): the question must rule them out.
- `target`: the model and metric the case is written around, with the metric's yml definition and the model's `yml`/`sql` paths.
- `member_models`: every model metric placed on this member. Those that compute the same number for the question's scope are also correct answers.
- `nearby_models`: model metrics on the root's other members, which must not answer the question.

The prompt (`.op_home/write_case/lib/prompt.jinja`) asks for a question about the business number, never about the dataset: no joins, upstream sources or storage details. It adds grain or scope only when they change the number, and names a Tableau dashboard only when the number exists only there. `expected_models` must include every model on the member that computes the same number for that scope. A model is left out only for a concrete reason: a different time window, population or filter, a grain that cannot give the asked grain, or a fan-out risk.

## Choosing the golden rows

`select_golden.py` writes `.input/golden_rows.csv`. It is deterministic and makes no LLM call. A model metric is a candidate for its member when it was placed with `high` confidence and `related_ratio` of at least `--min-ratio` (0.8). Members are split by which kinds of model answer them:

| Group | Members answered by | Target |
| --- | --- | --- |
| `hive_only` | Hive models only | a Hive model |
| `tableau_only` | Tableau models only | a Tableau model |
| `both` | Hive and Tableau models | alternates: Hive, Tableau |

Each group gets up to `--per-group` rows (50). Roots take turns, at most `--per-root` (2) rows per root and group: the default member first, then members the Tableau models added, then the rest. The target is the candidate with the highest `related_ratio`, then the model with the fewest metrics on that member.

```bash
uv run python examples/data-governance/golden_query/select_golden.py --per-group 50
```

The latest list has 150 rows over 69 roots and 65 target models: 75 Hive targets and 75 Tableau targets.

## Output

`runs/.staging/golden_query_eval.json`. Each case has:

| Field | Meaning |
| --- | --- |
| `name`, `query` | The intent and the question. The question ends with the answer-format sentence (`{database}.{table}.{metric}`). |
| `coverage`, `target_kind`, `root_id`, `member_id` | The row: which models answer the member, the target's kind, the member under test |
| `expected_models` | The correct answers, target first. A Hive model is `<hive db>.<table>.<metric>`; a Tableau model is `semantic_bi.<model>.<metric>`. |
| `expected_tables` | The Hive tables the reference SQL reads |
| `expected_sql` | One Trino statement on those Hive tables. For a Tableau target it inlines the model's SQL, because `semantic_bi` is not a schema on Trino. |

Latest run (2026-11-30, Claude Code):

- 149 cases, 1 failed (see [Known issues](#known-issues-and-next-steps)). 149 members over 68 roots.
- Targets: `hive_only` 49, `tableau_only` 50, `both` 50 (25 Hive and 25 Tableau targets).
- Accepted answers per case: 1 in 101 cases, 2 in 34, 3 in 9, 4 in 4, 8 in 1. 22 cases accept both a Hive and a Tableau model.
- 26 questions name a dashboard or workbook, 21 of them for Tableau targets.
- Reference SQL: 116 cases read one Hive table, 33 read two to five. All 149 compile on Trino (EXPLAIN).
- 141 rows were written on the first attempt; 9 needed more than one (the failed row included).

## Run

```bash
uv run python examples/data-governance/golden_query/job.py
uv run python examples/data-governance/golden_query/job.py --retry-failed
```

Each case is saved to `runs/write_case/<epoch>/<row>/` as soon as its agent call returns, so a stopped run resumes where it left off: run the same command again (keep `--epoch`, default `golden`). Only rows without a saved case, rows whose brief changed (`golden_rows.csv`, model_assign's placements, or the target model files), and, with `--retry-failed`, failed rows are written. To redo chosen rows, move their `runs/write_case/<epoch>/<row>/` folders away and run again. Bump `CASE_FORMAT` in `.op_home/source/primary.py` when the case shape changes, so every row is rewritten. A changed prompt alone does not rewrite saved rows.

## Settings (`.env`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | required | data-governance repo root |
| `DOCORDER_LLM` | `cursor` | agent tool preset: `cursor` or `claude` (Claude Code in print mode, read-only tools) |
| `CLAUDE_BIN` | `claude` | the Claude Code executable, for `DOCORDER_LLM=claude` |
| `MODEL_ASSIGN_OUTPUT` | `../model_assign/runs/.staging` | the ontology and the placements of every model |
| `GOLDEN_LIST` | `./.input/golden_rows.csv` | golden rows |
| `GOLDEN_SQL_CHECK` | empty (no check) | a command that reads one SQL statement on stdin and exits 0 when it compiles, 1 (error on stdout) when it does not, anything else when the check itself fails (the job stops). The current `.env` uses tahoepilot's `scripts/trino_explain.py` (EXPLAIN only, nothing runs). |
| `GOLDEN_PARALLELISM` | `8` | agent calls at once |
| `GOLDEN_ATTEMPTS` | `3` | agent calls per row |
| `GOLDEN_TIMEOUT` | `900` | seconds per agent call |
| `GOLDEN_EVAL_MODELS` | `MiniMax-M3` | eval model labels written into the file |

The current `.env` runs Claude Code (`DOCORDER_LLM=claude`, `CLAUDE_BIN` set to the binary bundled with the Claude desktop app). Sign it in once with `/login` before a run.

## How this golden set was built

The golden set sits at the end of a chain of jobs. Each step below says what was run and what was decided.

1. **Hive ontology** (`hive_ontology`, run `1107`): 75 roots and 455 members from 39 Hive models, each Hive metric placed on a member.
2. **Tableau expansion** (`tableau_ontology`): 80 Tableau models were placed on that ontology. Metrics that fit nothing produced 101 proposed roots and 688 proposed members. `TABLEAU_ONTOLOGY_MIN_WORKBOOKS` decides which proposals enter the expanded ontology. It was lowered from 2 to 1, giving 176 roots and 1,143 members (see problem 1).
3. **Placement** (`model_assign`, new): every metric of the 39 Hive and 80 Tableau models was placed again on the final ontology, in one file for both kinds of model, with a `related_ratio` that ranks the models sharing a member. Result: 674 Hive and 1,405 Tableau metrics placed; 1,125 of 1,143 members have a model, 441 a Hive model, 684 only Tableau models.
4. **Golden rows** (`select_golden.py`): 150 members, 50 per coverage group, spread over the roots.
5. **Golden cases** (this job): 4-row and 3-row dry runs to tune the prompt, a full run, then a compile check and a rerun of the 15 bad rows.

Earlier attempts and why they were replaced:
- `tableau_golden_query` (since removed) wrote cases whose answer was always the Tableau model (`semantic_bi.<model>.<metric>`). The Hive models were never accepted, though 27 of those 48 Tableau models are built on Hive models the agent also sees. Also, `semantic_bi` is not a schema on Trino, so an agent cannot check or run that answer.
- An intermediate design kept the Tableau and Hive catalogs apart (`hive`, `bi`, `mixed`) and scored the agent against the Tableau answer or the Hive tables under it. It was dropped for one ontology with both kinds of model placed on it, and cases written per member that accept any model computing the number.

## Problems and fixes

| # | Problem | How it showed | Fix |
| --- | --- | --- | --- |
| 1 | The expansion threshold dropped most Tableau concepts | With `MIN_WORKBOOKS=2`, 65 of 101 proposed roots and 614 of 688 members were left out. In `model_assign`, 573 Tableau metrics had no member, 556 of them because their proposal had been dropped. | Lowered to 1 (in `tableau_ontology/job.py`, `combine`, and the README). Tableau `no_fit` fell from 573 to 9. Single-workbook concepts are not confirmed by a second dashboard; see known issues. |
| 2 | A threshold change did not take effect | Rerunning `tableau_ontology` reported `combine` unchanged and kept `min_workbooks: 2`: docorder's change check sees upstream data and tags, not a node's config. | `tableau_ontology/job.py` now clears `combine`'s output before every run (no agent calls), so it always reruns. |
| 3 | `related_ratio` did not rank anything | After the first `model_assign` run, 95% of Hive placements (643 of 676) and 62% of Tableau placements were exactly 1.0; hive_ontology had 42 of 676 at 1.0. The prompt defined 1.0 as "same recipe", which every placed metric is. Of 317 members with several model metrics, 251 had all of them at 0.95 or more. | A rubric in the `model_assign` prompt: 1.0 for the exact recipe at the member's grain or finer over the full history; 0.9 pre-aggregated or extract-windowed; 0.8 extra restriction or fixed time window; 0.7 approximation; lower is `no_fit`. `ASSIGN_FORMAT` in its source tag makes a prompt change re-place every model. After: Hive 79% at 1.0, Tableau 1% at 1.0 (most 0.7–0.9). The `gmv/sum_excl_ltd` member dropped from 22 to 16 candidates at 0.8 or more, because window-limited metrics (current week, first week, d90) fell to 0.8 or below. |
| 4 | Cursor token budget | The Cursor plan was running out. | A `claude` tool preset in `model_assign` and `golden_query`: Claude Code in print mode, read-only tools (`Read Grep Glob`), the job folder added with `--add-dir`. `CLAUDE_BIN` points at the binary when `claude` is not on PATH. It needed a one-time `/login`. |
| 5 | Questions described the table, not the number | In the first dry run, the `gmv/sum_excl_ltd` case (22 candidates) said "use the consolidated commerce fact that joins commerce transactions, merchant transactions, and order tracking" to make one answer unique. That marks an agent wrong for picking another table that computes the same GMV. | Prompt rules: describe the business number, never the dataset; add grain or scope only when it changes the number; go through every `member_models` entry and include each one that computes the same number, leaving one out only for a concrete reason. The rerun asked by recipe and date basis (UTC transaction day, not payment-received day) and accepted both line-level GMV facts. |
| 6 | A Tableau model's metadata missed a table | Row 097 failed every attempt: the model reads `bi.repurchase_60`, but its yml `physical_tables` does not list it. | The table rule for Tableau targets now also accepts tables the model's SQL reads (by name or `ref()`). |
| 7 | Reference SQL that does not compile | 14 of 149 reference queries failed EXPLAIN: 8 compared dates with strings (`date BETWEEN '...'` on a string column, `varchar = date`), 5 used a column the model's SQL derives without inlining that step, 1 read a table that is not on Trino. | `GOLDEN_SQL_CHECK`: `write_case` runs tahoepilot's `scripts/trino_explain.py` (EXPLAIN only) and sends Trino's error back to the agent. Only the 15 bad rows (14 plus row 097) were moved away and rerun: 14 now compile; the missing-table row fails, as it should. |

Other decisions:
- `expected_sql` always reads Hive tables, so a grader can compile or run it. For a Tableau target the model's SQL is inlined, with each `ref()` mapped to its physical table.
- The answer string of a Hive model is its Hive table (`meta.hive_table`), not the dbt model name (`wish.dim_all_merchants.<metric>`, not `wish__dim_all_merchants`).
- Rows are chosen per coverage group so the set measures Hive-only, Tableau-only, and shared concepts separately; `coverage` and `target_kind` let results be split the same way.

## Known issues and next steps

- **Row 038 (`erp_partners/authorized`)** fails on purpose: the Hive model `wish__merchant_authorization` says its table is `wish.merchant_authorization`, which does not exist on Trino. Fix the model's `hive_table` in data-governance, or drop the model; it is also one of the 39 models hive_ontology was built from.
- **`physical_tables` gaps**: row 097 showed that a Tableau model's metadata can miss a table its SQL reads. Other Tableau models may have the same gap.
- **Unconfirmed concepts**: with the threshold at 1, 65 roots and most new members come from a single dashboard. Review `tableau_ontology`'s `proposed_root.csv` and `proposed_member.csv` for near-duplicates or concepts too narrow to keep.
- **Coverage**: 80 of the 480 Tableau models have been placed. 18 members have no model.
- **Answer sets are judged by the writer**: whether another model on the member "computes the same number" is the agent's judgment from metadata. Spot-check cases with several `expected_models`.
- **Scoring**: in tahoepilot, a case should pass when the reply names any of `expected_models`, and its SQL should read `expected_tables` and compile. A stronger check runs the agent's SQL and `expected_sql` on a fixed window and compares the results.
