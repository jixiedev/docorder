# hive_ontology

[English](README.en.md) · [全部 data-governance 作业](../README.md)

从一批抽样的 Hive dbt 模型构建指标本体。

- **root** 是一个业务概念，例如 `gmv`、`refund_amount`、`dau`。
- **member** 是 root 的一种口径：范围过滤、时间口径、归因方式，例如 `time_to_delivery.p90`。
- 然后把每个抽样模型的每个指标都挂到一个 root 和一个 member 上。

指南第 11 章（`docs/guide.md`）详细讲解了这个作业。

## 流程

作业由四个子作业组成，按下面的顺序运行。每个子作业把结果写进 `runs/.staging/`，下一个子作业从那里读取。

| 子作业 | 节点 | 产出 |
| --- | --- | --- |
| `raw_root` | `source → librarian → taxonomist_root → publish` | `raw_root.csv`：root 初稿 |
| `refine` | `source → optimizer_root → merge_root → publish_final` | `raw_root_patch_log.csv`、`final_root.csv`：修订后的 root |
| `assign` | `source_assign → root_assigner → reduce_assigner → publish_assigner`，然后 `extract_root → taxonomist_member → combine_root_member → publish_root_member` | `root_assign.json`：每个模型指标的 root；`root_member.csv`：每个 root 的 member |
| `member_attribute` | `source_member → assign_member → combine_assign_member → publish_assign_member` | `root_member_assign.json`：每个模型指标的 root 和 member |

各节点的作用：
- `librarian`：每个模型调用一次，列出它的指标。
- `taxonomist_root`：对全部模型调用一次，起草 root。
- `optimizer_root`：每个模型调用一次，修改同一份补丁日志。因为这些调用改的是同一个文件，所以并行度为 1。
- `merge_root`：应用补丁日志。
- `root_assigner`：把每个指标挂到 root 上。
- `taxonomist_member`：每个 root 调用一次，写出它的 member。
- `assign_member`：把每个指标挂到 member 上。

`job-topology.html` 和各个 `job-*.html` 页面画出了每个子作业的图。

## 输入

- `HIVE_ONTOLOGY_MODELS`：Hive dbt 模型目录，即 `<repo>/semantic_layer/models/hive`。
- `.input/<name>/`：每个抽样模型一个目录（共 39 个）。其中 `tag.json` 为 `{"db", "table"}`，模型从 `<models>/<db>/<table>.sql|yml` 读取。

## 输出

| 文件 | 内容（最近一次运行） |
| --- | --- |
| `final_root.csv` | 75 个 root：`root_id\|root_zh\|kind\|definition\|not_a\|aliases` |
| `root_member.csv` | 455 个 member：`root_id\|member_id\|member_zh\|definition\|is_default\|scope_filter\|time_basis\|attribution\|aliases`。member id 只在所属 root 内唯一。 |
| `root_member_assign.json` | `{"models": [{"model", "model_description", "metrics": [{metric, root_id, member_id, ...}]}]}` |
| `root_assign.json`、`raw_root.csv`、`raw_root_patch_log.csv` | 中间结果 |

已完成的运行结果保存在 `runs/.staging/` 下按编号命名的子目录里，最新的是 `1107/`。`tableau_ontology` 读取同时含有三个主文件的最新子目录。

## 运行

```bash
uv run python examples/data-governance/hive_ontology/job.py raw_root
uv run python examples/data-governance/hive_ontology/job.py refine
uv run python examples/data-governance/hive_ontology/job.py assign
uv run python examples/data-governance/hive_ontology/job.py member_attribute
```

每个子作业默认会清除自己上次的输出（`--from-scratch`）。要续跑某个子作业，加 `--no-from-scratch`。

## 配置（`.env`）

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `HIVE_ONTOLOGY_MODELS` | 必填 | Hive dbt 模型目录 |
| `HIVE_ONTOLOGY_INPUT` | `./.input` | 抽样模型目录 |
| `HIVE_ONTOLOGY_PARALLELISM` | `8` | map 和 fanout 节点同时运行的 agent 数 |
| `DOCORDER_LLM` | `cursor` | `cursor` 或 `minimax` |
| `MCODE_BIN`、`MCODE_MODEL`、`MCODE_TIMEOUT` | 见 `.env` | `DOCORDER_LLM=minimax` 时使用的 MiniMax Code 客户端 |
