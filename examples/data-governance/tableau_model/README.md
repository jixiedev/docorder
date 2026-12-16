# tableau_model

[English](README.en.md) · [全部 data-governance 作业](../README.md)

为每个 Tableau 数据源生成一个 dbt 模型。每个 Tableau 数据源都读取 Hive 表，所以它的模型从 Hive dbt 模型（见 `hive_model`）取数，并带上数据源的指标，以及记在 `meta.tableau` 里的 Tableau 项目、工作簿和物理表。

与其他作业不同，这个作业会写入 data-governance 仓库：模型写到 `<repo>/semantic_layer/models/tableau/`。

## 流程

```text
source → generate_tableau_model → summarize → publish_summary
```

| 节点 | 类型 | 作用 |
| --- | --- | --- |
| `source` | source | 列表中每个编译好的数据源提示词一个实体，来自 `<repo>/semantic_layer/prompts/prompt_released/tableau/<project>/<workbook>/<stem>`。正文是提示词。tag 记录生成所需的路径，以及该数据源读取的每个 Hive 模型的哈希。某个 Hive 模型一变，读取它的数据源就会重新生成。 |
| `generate_tableau_model` | map | 每个数据源调用一次 agent。agent 写出 `<repo>/semantic_layer/models/tableau/<project>/<workbook>/<stem>.sql` 和 `.yml`。随后在一份隔离的 dbt 项目副本里用 `dbt parse` 检查新模型，这样别的模型出错既不会掩盖、也不会造成这里的失败。正文是带 `status` 的 JSON 报告。 |
| `summarize` | reduce | 统计各状态数量，列出问题。 |
| `publish_summary` | apply | 写出 `runs/.staging/tableau_model_summary.json`。 |

状态有四种：

- `generated`：agent 写出了两个文件，并通过了解析。
- `existing`：两个文件本来就在，且未开启覆盖。只检查，不重写。
- `blocked`：数据源读取的某个 Hive 模型不存在，或者 catalog 里没有表或视图 SQL。不调用 agent。
- `failed`：所有尝试都失败。文件会从仓库中删除，保留在报告里。

失败会被记录而不是抛出异常，所以一个数据源出问题不会中断整次运行。

运行前，`job.py` 会在 `runs/.work/baseline` 构建隔离的 dbt 项目：
- `dbt_project.yml`、宏和 `sources.yml`（Jinja 已转义）；
- 所有 Hive 模型的 `.sql`，以及时间维度（time spine）的 YAML；
- 不包含其他 Hive YAML，因为重名指标会让 `dbt parse` 中断。

开始前，`job.py` 会确认这个基线项目能通过解析。

## 输入

- `DATA_GOVERNANCE_REPO`：data-governance 仓库。提示词从 `semantic_layer/prompts/prompt_released/tableau` 读取，catalog 从 `semantic_layer/prompts/src/tableau` 读取，Hive 模型从 `semantic_layer/models/hive` 读取。
- `.input/datasources.txt`：每行一个 `<project>/<workbook>/<stem>`。单独一个 `*` 表示所有编译好的提示词（当前设置）。

## 输出

- 模型，写在 `<repo>/semantic_layer/models/tableau/`。
- `runs/.staging/tableau_model_summary.json`。上次运行共 483 个数据源：463 个 generated，17 个 existing，3 个 blocked。

## 运行

```bash
uv run python examples/data-governance/tableau_model/job.py
uv run python examples/data-governance/tableau_model/job.py --retry-failed
```

再次运行时，提示词、catalog 和 Hive 模型都没变的数据源会被跳过。`--retry-failed` 会先删除失败的结果，让它们重新生成。保持 `--epoch` 不变（默认 `tableau`）即可续跑。

## 配置（`.env`）

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | 必填 | data-governance 仓库根目录 |
| `DOCORDER_LLM` | `cursor` | agent 工具预设 |
| `TABLEAU_MODEL_DATASOURCES` | `./.input/datasources.txt` | 数据源列表文件 |
| `TABLEAU_MODEL_PARALLELISM` | `8` | 同时运行的 agent 数 |
| `TABLEAU_MODEL_ATTEMPTS` | `2` | 每个数据源的 agent 调用次数 |
| `TABLEAU_MODEL_TIMEOUT` | `1800` | 每次 agent 调用的超时秒数 |
| `TABLEAU_MODEL_OVERWRITE` | 关闭 | 重新生成已存在的模型 |

`PATH` 上需要有 `dbt`。
