# hive_golden_query

[English](README.en.md) · [全部 data-governance 作业](../README.md)

为 Hive dbt 模型编写黄金评测用例。每个用例包含一个业务问题、数据 agent 应该给出的表或指标，以及标准 SQL。用例建立在本体之上：每个用例检验 agent 能否从一个概念（root）和一种口径（member）找到正确的表和指标。

## 流程

```text
source → split_golden_metric → golden_case_writer → combine_golden_cases → publish_golden_eval
```

| 节点 | 类型 | 作用 |
| --- | --- | --- |
| `source` | source | 读取 `.input/golden_query_metrics/`（一个 CSV 实体）。 |
| `split_golden_metric` | fanout | CSV 每行一个实体（`{db}__{model}__{metric}`）。正文包括指标、member 和 root，模型 `.yml` 和 `.sql` 的路径，以及同一 root 下的兄弟行。`fingerprint.record` 记录模型文件的哈希，模型一变，对应用例就会重新生成。 |
| `golden_case_writer` | map | 每行调用一次 agent。agent 读取简报和模型文件，写出一个用例。回复会被检查：格式是否正确，问题里不能出现答案，`expected_output` 必须是表或 `表.指标`。不合格的回复会重试。 |
| `combine_golden_cases` | reduce | 按 CSV 行序合并为 `{"models": [...], "cases": [...]}`，重名用例加后缀。 |
| `publish_golden_eval` | apply | 写出 `runs/.staging/hive_golden_query_eval.json`。 |

## 输入

`.input/golden_query_metrics/data` 是一份人工挑选的 CSV，共 70 行，覆盖 46 个 root 和 25 个 Hive 模型。每行把一个本体归属和一个 dbt 指标对应起来：

- root：`golden_group`、`root_id`、`root_zh`、`root_kind`
- member：`member_id`、`member_zh`、`is_default`、`scope_filter`、`time_basis`、`member_aliases`
- 指标：`db`、`model`、`metric`、`metric_type`、`metric_spec`、`agg`、`metric_description`、`related_ratio`、`confidence`
- `selection_reason`，决定问题的类型：

| `selection_reason` | 行数 | 问题问的是 |
| --- | --- | --- |
| `root_primary` | 46 | 这个概念的标准数据集 |
| `same_member_other_table` | 12 | 同一口径在这张表上的版本，用粒度、范围或来源排除兄弟表 |
| `member_variant` | 12 | 某个具体变体（过滤条件、状态或范围），答案是指标 |

## 输出

`runs/.staging/hive_golden_query_eval.json`。每个用例包含 `name`、`query`、`tools`、`expected_table_cards`、`expected_output` 和 `expected_sql`。上次运行留下的文件仍叫 `golden_query_eval.json`，这是作业改名前使用的文件名。

## 运行

```bash
uv run python examples/data-governance/hive_golden_query/job.py
```

默认会清除上次的输出（`--from-scratch`），重新写出所有用例。要保留已完成的用例，加 `--no-from-scratch`。

## 配置（`.env`）

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `HIVE_GOLDEN_QUERY_MODELS` | 必填 | Hive dbt 模型目录，即 `<repo>/semantic_layer/models/hive` |
| `HIVE_GOLDEN_QUERY_INPUT` | `./.input` | 输入目录 |
| `GOLDEN_EVAL_MODELS` | `MiniMax-M3` | 写入文件的评测模型标签 |
| `DOCORDER_LLM` | `cursor` | `cursor` 或 `minimax` |
| `MCODE_BIN`、`MCODE_MODEL`、`MCODE_TIMEOUT` | 见 `.env` | `DOCORDER_LLM=minimax` 时使用的 MiniMax Code 客户端 |
