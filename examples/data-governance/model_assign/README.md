# model_assign

[English](README.en.md) · [所有 data-governance 任务](../README.md)

把 Hive 模型和 Tableau 模型的每个指标放到扩展后的指标本体上，并为这两类模型写出同一个分配文件。

`hive_ontology` 用 Hive 模型构建了本体，`tableau_ontology` 用 Tableau 模型扩展了它。两个任务都只分配了自己的模型，而且分配时本体还在变化。本任务在最终的本体上重新分配所有模型，这样 Hive 指标可以落到 Tableau 模型新增的成员上，反之亦然。

本体在这里是固定的：任务只选择成员，从不新增根或成员。没有任何成员能覆盖的业务指标记为 `no_fit`，留给下一轮本体扩展。

## 流程

```text
source → assign_metrics → combine → publish_files
```

| 节点 | 类型 | 作用 |
| --- | --- | --- |
| `source` | source | `.input/models.txt` 中每个模型一个实体。内容：模型类型（`hive` 或 `tableau`）、数据库和文件、描述、每个指标的定义，以及 `prior`（之前的任务把每个指标放在哪里，该成员是否仍然存在）。Tableau 模型还包含项目、工作簿、它读取的 Hive 表，以及 `hive_evidence`（这些 Hive 模型指标之前的分配）。Tag：模型 sha、本体 sha 和之前分配的 sha。 |
| `assign_metrics` | map | 每个模型调用一次 agent。每个指标成为 `assigned`（一个根和成员，带 `related_ratio`）、`no_fit` 或 `not_business`。回复会对照本体检查；不合格的回复会带着错误发回。所有尝试都失败的模型会被记录，而不是抛出异常。 |
| `combine` | reduce | 生成下面的输出文件。 |
| `publish_files` | apply | 写入 `runs/.staging/`。 |

## 输入

- `.input/models.txt`：每行一个 `hive/<db>/<model>` 或 `tableau/<project>/<workbook>/<model>`，相对于 `<repo>/semantic_layer/models`。目前列出 hive_ontology 的 39 个 Hive 模型和 tableau_ontology 分配过的 80 个 Tableau 模型。
- 本体：tableau_ontology 的 `expanded_final_root.csv` 和 `expanded_root_member.csv`。
- 之前的分配：hive_ontology 的 `root_member_assign.json`（最新一次运行）和 tableau_ontology 的 `tableau_metric_assign.csv`。

## 输出（`runs/.staging/`）

| 文件 | 内容 |
| --- | --- |
| `final_root.csv`、`root_member.csv` | 分配所用的本体（复制），保证三个主文件始终配套 |
| `root_member_assign.json` | `{"models": [...]}`，Hive 模型在前。每个模型有 `model`、`kind`、`database`、`path`、`model_description`、`hive_table`（Hive）或 `tableau`（Tableau），以及其 `assigned` 指标：`metric`、`label`、`root_id`、`member_id`、`related_ratio`、`agg`、`kind`、`confidence`、`metric_description`、`evidence`。格式与 hive_ontology 的文件相同，另加模型字段 |
| `unplaced_metrics.csv` | `no_fit` 和 `not_business` 指标，供审核 |
| `member_usage.csv` | 每个成员上有多少 Hive 和 Tableau 指标与模型 |
| `model_assign_summary.json` | 各类型模型数、各状态指标数、与之前分配相比的变化（`same`、`moved`、`newly_assigned`、`unassigned_now`）、被覆盖的成员数、失败的模型 |

`related_ratio` 用于给同一 member 上的模型排序。提示词给出评分标准：成员口径完全一致、粒度不粗于成员、覆盖全部历史时为 1.0（通常是度量所在的基础事实表）；预聚合或受抽取窗口限制的副本为 0.9；多了限制条件或固定时间窗口为 0.8；近似值（join 后可能放大、代理列）为 0.7；更低则为 `no_fit`。

`agg` 来自指标 yml（简单指标取其 `agg`，否则取其类型，如 `ratio`），`kind` 来自根；这两项不由 agent 填写。

最新一次运行（2026-11-30，Claude Code，本体为 176 个 root、1,143 个 member）：

| | 已分配 | `no_fit` | `not_business` | `related_ratio` 1.0 | 0.9–0.95 | 0.8–0.85 | 0.7–0.75 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Hive（39 个模型） | 674 | 10 | 30 | 533 | 97 | 22 | 22 |
| Tableau（80 个模型） | 1,405 | 32 | 66 | 19 | 685 | 327 | 374 |

1,143 个 member 中有 1,125 个有模型：441 个有 Hive 模型，684 个只有 Tableau 模型。扩展阈值和 `related_ratio` 评分标准的调整过程见 [golden_query：遇到的问题和修复](../golden_query/README.md#遇到的问题和修复)。

## 运行

```bash
uv run python examples/data-governance/model_assign/job.py
uv run python examples/data-governance/model_assign/job.py --retry-failed
```

重新运行会跳过内容未变的模型。模型的 yml、本体或之前的分配变化时，该模型会被重做。保持 `--epoch` 不变（默认 `expanded`）即可续跑。

## 设置（`.env`）

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | 必填 | data-governance 仓库根目录 |
| `DOCORDER_LLM` | `cursor` | agent 工具预设：`cursor` 或 `claude`（Claude Code 打印模式，只读工具） |
| `CLAUDE_BIN` | `claude` | Claude Code 可执行文件，用于 `DOCORDER_LLM=claude` |
| `TABLEAU_ONTOLOGY_OUTPUT` | `../tableau_ontology/runs/.staging` | 扩展后的本体和 Tableau 分配 |
| `HIVE_ONTOLOGY_OUTPUT` | `../hive_ontology/runs/.staging` | Hive 分配（该目录，或其中最新的完整子目录） |
| `MODEL_ASSIGN_MODELS` | `./.input/models.txt` | 模型列表 |
| `MODEL_ASSIGN_PARALLELISM` | `8` | 同时进行的 agent 调用数 |
| `MODEL_ASSIGN_ATTEMPTS` | `3` | 每个模型的 agent 调用次数 |
| `MODEL_ASSIGN_TIMEOUT` | `1200` | 每次 agent 调用的超时秒数 |
