# tableau_model

[中文](README.md) · [All data-governance jobs](../README.en.md)

Generates a dbt model for each Tableau datasource. Every Tableau datasource reads Hive tables, so its model selects from the Hive dbt models (see `hive_model`) and carries the datasource's metrics, together with its Tableau project, workbook and physical tables in `meta.tableau`.

Unlike the other jobs, this one writes into the data-governance repo: the models go to `<repo>/semantic_layer/models/tableau/`.

## Pipeline

```text
source → generate_tableau_model → summarize → publish_summary
```

| Node | Type | What it does |
| --- | --- | --- |
| `source` | source | One entity per compiled datasource prompt in the list, from `<repo>/semantic_layer/prompts/prompt_released/tableau/<project>/<workbook>/<stem>`. Body: the prompt. Tag: the paths the generator needs, and a hash of every Hive model the datasource reads. If a Hive model changes, its datasources are generated again. |
| `generate_tableau_model` | map | One agent call per datasource. The agent writes `<repo>/semantic_layer/models/tableau/<project>/<workbook>/<stem>.sql` and `.yml`. Then `dbt parse` checks the new model in an isolated copy of the dbt project, so another model's errors cannot hide or cause a failure. The body is a JSON report with a `status`. |
| `summarize` | reduce | Counts the statuses and lists the problems. |
| `publish_summary` | apply | Writes `runs/.staging/tableau_model_summary.json`. |

The statuses are:

- `generated`: the agent wrote both files and they parsed.
- `existing`: both files were already there and overwrite is off. They are checked, not rewritten.
- `blocked`: a Hive model the datasource reads is missing, or the catalog has no tables or no view SQL. The agent is not called.
- `failed`: every attempt failed. The files are removed from the repo and kept in the report.

A failure is recorded, not raised, so one bad datasource does not stop the run.

Before the run, `job.py` builds the isolated dbt project in `runs/.work/baseline`:
- `dbt_project.yml`, the macros and `sources.yml` (with Jinja escaped);
- every Hive model `.sql`, plus the time-spine YAML;
- no other Hive YAML, because duplicate metric names would stop `dbt parse`.

`job.py` checks that this baseline parses before it starts.

## Input

- `DATA_GOVERNANCE_REPO`: the data-governance repo. Prompts are read from `semantic_layer/prompts/prompt_released/tableau`, catalogs from `semantic_layer/prompts/src/tableau`, and Hive models from `semantic_layer/models/hive`.
- `.input/datasources.txt`: one `<project>/<workbook>/<stem>` per line. `*` alone selects every compiled prompt (the current setting).

## Output

- The models, in `<repo>/semantic_layer/models/tableau/`.
- `runs/.staging/tableau_model_summary.json`. The last run covered 483 datasources: 463 generated, 17 existing, 3 blocked.

## Run

```bash
uv run python examples/data-governance/tableau_model/job.py
uv run python examples/data-governance/tableau_model/job.py --retry-failed
```

A rerun skips datasources whose prompt, catalog and Hive models are unchanged. `--retry-failed` deletes the failed results first, so they are generated again. Keep `--epoch` fixed (default `tableau`) to resume.

## Settings (`.env`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | required | data-governance repo root |
| `DOCORDER_LLM` | `cursor` | agent tool preset |
| `TABLEAU_MODEL_DATASOURCES` | `./.input/datasources.txt` | datasource list file |
| `TABLEAU_MODEL_PARALLELISM` | `8` | agent calls at once |
| `TABLEAU_MODEL_ATTEMPTS` | `2` | agent calls per datasource |
| `TABLEAU_MODEL_TIMEOUT` | `1800` | seconds per agent call |
| `TABLEAU_MODEL_OVERWRITE` | off | regenerate models that already exist |

`dbt` must be on `PATH`.
