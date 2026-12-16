# data-governance 示例

[English](README.en.md)

用 docorder 完成的真实数据治理工作。这些作业把一个由 Hive 表和 Tableau 看板组成的数仓，整理成：

- dbt 模型；
- 一套共享的指标本体（业务概念，以及每个概念的不同口径）；
- 给数据 agent 用的黄金评测用例。

指南第 11 章（`docs/guide.md`）详细讲解了 `hive_ontology`。

## 作业

```mermaid
flowchart LR
  docs[Hive 表文档] --> hive_model
  hive_model --> hm[(Hive dbt 模型)]
  hm --> hive_ontology
  hive_ontology --> onto[(root、member、指标归属)]
  onto --> hive_golden_query
  prompts[Tableau 数据源提示词] --> tableau_model
  hm --> tableau_model
  tableau_model --> tm[(Tableau dbt 模型)]
  tm --> tableau_ontology
  onto --> tableau_ontology
  tableau_ontology --> exp[(扩充后的 root 和 member)]
  exp --> model_assign
  onto --> model_assign
  hm --> model_assign
  tm --> model_assign
  model_assign --> all[(Hive 和 Tableau 模型的指标分配)]
  all --> golden_query
```

| 作业 | 读取 | 产出 |
| --- | --- | --- |
| [`documentation`](documentation/README.md) | `.input/` 中的 3 个表定义 | 每张表一份渲染好的文档提示词。不调用模型；`make quality` 运行的就是它。 |
| [`hive_model`](hive_model/README.md) | Hive 表文档 | 每张 Hive 表一个 dbt 模型（`.sql` 和 `.yml`） |
| [`hive_ontology`](hive_ontology/README.md) | 39 个抽样 Hive dbt 模型 | 本体：75 个 root、455 个 member，以及每个抽样指标的 root 和 member |
| [`hive_golden_query`](hive_golden_query/README.md) | 70 行人工挑选的 root/member/指标，以及 Hive 模型 | Hive 模型的黄金评测用例 |
| [`tableau_model`](tableau_model/README.md) | 编译好的 Tableau 数据源提示词，以及 Hive 模型 | 每个 Tableau 数据源一个 dbt 模型，写入 data-governance 仓库 |
| [`tableau_ontology`](tableau_ontology/README.md) | 80 个抽样 Tableau 模型，以及 hive_ontology 的输出 | 新 root 和 member 的提议，以及扩充后的本体草稿 |
| [`model_assign`](model_assign/README.md) | 扩充后的本体，以及 39 个 Hive 模型和 80 个 Tableau 模型 | 两类模型的每个指标都放到扩充后的本体上，写入同一个分配文件 |
| [`golden_query`](golden_query/README.md) | model_assign 的本体和分配结果 | 按 member 编写的黄金评测用例；期望答案是计算它的 Hive 或 Tableau 模型，参考 SQL 读取 Hive 表 |

## 术语

| 术语 | 含义 | 例子 |
| --- | --- | --- |
| root | 一个业务概念 | `gmv`、`refund_amount`、`time_to_delivery` |
| member | root 的一种口径：范围过滤、时间口径、归因方式。id 只在所属 root 内唯一。 | `time_to_delivery.p90` |
| 归属 | 模型指标所属的 root 和 member | `audit__….avg_order_value` 归属 `atv.avg_per_merchant_order` |
| 黄金用例 | 一个业务问题、期望的 `{database}.{table}` 或 `{database}.{table}.{metric}`，以及标准 SQL | 见 `hive_golden_query` |

## 共同约定

- **目录结构：**
  - `job.py` 构建并运行作业。
  - `.op_home/<node>/` 存放每个算子：`props.json`，加上 `primary.py` 或模板。
  - `.input/` 存放输入。
  - `.env` 存放配置。
- **输出：** 每个节点把实体写到 `runs/<node>/<epoch>/<entity>/{data,tag.json}`，最终文件写到 `runs/.staging/`。
- **运行：** 所有命令都在仓库根目录执行：

  ```bash
  uv run python examples/data-governance/<job>/job.py
  ```
- **续跑：** 用同一个 `--epoch` 再次运行时，输入没变的实体会被跳过。支持 `--retry-failed` 的作业会记录失败而不是中断，加上这个参数会重跑失败的实体。
- **data-governance 仓库：** 大多数作业需要在 `.env` 里设置 `DATA_GOVERNANCE_REPO`（或模型目录）。只有 `tableau_model` 会写入这个仓库，其他作业只读。
- **agent 工具：** 由 `DOCORDER_LLM` 选择，默认是 `cursor`（Cursor Agent CLI）。`hive_ontology` 和 `hive_golden_query` 也可以用 `minimax`（MiniMax Code）。
