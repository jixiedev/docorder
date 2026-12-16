# data-governance examples

[中文](README.md)

Real data-governance work built with docorder. The jobs turn a warehouse of Hive tables and Tableau dashboards into:

- dbt models;
- a shared metric ontology (business concepts and the ways each one is measured);
- golden eval cases for a data agent.

Chapter 11 of the guide (`docs/guide.en.md`) walks through `hive_ontology` in detail.

## The jobs

```mermaid
flowchart LR
  docs[Hive table docs] --> hive_model
  hive_model --> hm[(Hive dbt models)]
  hm --> hive_ontology
  hive_ontology --> onto[(roots, members, metric placements)]
  onto --> hive_golden_query
  prompts[Tableau datasource prompts] --> tableau_model
  hm --> tableau_model
  tableau_model --> tm[(Tableau dbt models)]
  tm --> tableau_ontology
  onto --> tableau_ontology
  tableau_ontology --> exp[(expanded roots and members)]
  exp --> model_assign
  onto --> model_assign
  hm --> model_assign
  tm --> model_assign
  model_assign --> all[(metric placements of Hive and Tableau models)]
  all --> golden_query
```

| Job | Reads | Produces |
| --- | --- | --- |
| [`documentation`](documentation/README.en.md) | 3 table definitions in `.input/` | One rendered documentation prompt per table. No model call; this is what `make quality` runs. |
| [`hive_model`](hive_model/README.en.md) | Hive table docs | A dbt model (`.sql` and `.yml`) per Hive table |
| [`hive_ontology`](hive_ontology/README.en.md) | A sample of 39 Hive dbt models | The ontology: 75 roots, 455 members, and every sampled metric's root and member |
| [`hive_golden_query`](hive_golden_query/README.en.md) | 70 hand-picked root/member/metric rows, plus the Hive models | Golden eval cases for the Hive models |
| [`tableau_model`](tableau_model/README.en.md) | Compiled Tableau datasource prompts, plus the Hive models | A dbt model per Tableau datasource, written into the data-governance repo |
| [`tableau_ontology`](tableau_ontology/README.en.md) | A sample of 80 Tableau models, plus hive_ontology's output | Proposed new roots and members, and expanded drafts of the ontology |
| [`model_assign`](model_assign/README.en.md) | The expanded ontology (176 roots, 1,143 members), plus the 39 Hive and 80 Tableau models | Every metric of both kinds of model placed on the expanded ontology, in one assignment file |
| [`golden_query`](golden_query/README.en.md) | model_assign's ontology and placements | Golden eval cases per member; the expected answer is the Hive or Tableau model that computes it, with reference SQL on Hive tables |

## Terms

| Term | Meaning | Example |
| --- | --- | --- |
| root | A business concept | `gmv`, `refund_amount`, `time_to_delivery` |
| member | One way to measure a root: scope filter, time basis, attribution. Ids are unique within their root. | `time_to_delivery.p90` |
| placement | The root and member a model metric belongs to | `audit__….avg_order_value` belongs to `atv.avg_per_merchant_order` |
| golden case | A business question, the expected `{database}.{table}` or `{database}.{table}.{metric}`, and the golden SQL | see `hive_golden_query` |

## Shared conventions

- **Layout:**
  - `job.py` builds and runs the job.
  - `.op_home/<node>/` holds each operator: `props.json`, plus `primary.py` or a template.
  - `.input/` holds the inputs.
  - `.env` holds the settings.
- **Outputs:** each node writes its entities to `runs/<node>/<epoch>/<entity>/{data,tag.json}`. Final files go to `runs/.staging/`.
- **Running:** run every command from the repo root:

  ```bash
  uv run python examples/data-governance/<job>/job.py
  ```
- **Resuming:** a rerun with the same `--epoch` skips entities whose inputs are unchanged. Jobs with `--retry-failed` record failures instead of stopping, and that flag runs the failed entities again.
- **The data-governance repo:** most jobs need `DATA_GOVERNANCE_REPO` (or a models directory) set in `.env`. Only `tableau_model` writes into that repo; the others only read it.
- **Agent tool:** `DOCORDER_LLM` picks it. `cursor` (Cursor Agent CLI) is the default. `hive_ontology` and `hive_golden_query` can also use `minimax` (MiniMax Code).
