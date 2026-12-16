# tableau_ontology

[English](README.en.md) · [全部 data-governance 作业](../README.md)

用 Tableau dbt 模型扩充 `hive_ontology` 构建的指标本体。它从 hive_ontology 的 root、member 和指标归属出发，为一批抽样 Tableau 模型的每个指标确定归属；当某个指标与现有内容都不匹配时，提出新的 root 和 member。hive_ontology 的文件只读不写，所有结果都写到本作业的 `runs/.staging/` 供审阅。

## 流程

```text
source → assign_metrics → collect → propose_roots → split_root → propose_members → combine → publish_files
```

| 节点 | 类型 | 作用 |
| --- | --- | --- |
| `source` | source | 每个抽样 Tableau 模型一个实体。正文包括 Tableau 上下文（项目、工作簿、物理表）、所有指标定义，以及 hive_ontology 对它所读 Hive 模型中指标的归属。tag 记录模型 sha 和本体 sha。 |
| `assign_metrics` | map | 每个模型调用一次 agent。每个指标归为 `existing_member`、`new_member`（现有 root 的新 member）、`new_root` 或 `not_business`。回复会对照本体校验，不合格就带着错误重试。 |
| `collect` | reduce | 汇总所有模型的所有指标行，以及失败的模型。 |
| `propose_roots` | map | 对所有提出的新 root 调用一次 agent，把含义相同的提议合并，或映射到现有 root。 |
| `split_root` | fanout | 每个 root 一个实体，外加 `unassigned-metrics`。 |
| `propose_members` | map | 每个有新 member 提议的 root 调用一次 agent，把提议合并，或映射到该 root 的现有 member。 |
| `combine` | reduce | 生成审阅文件，不调用 agent。 |
| `publish_files` | apply | 把每个审阅文件写到 `runs/.staging/`。 |

如果某次合并的所有尝试都失败，提议会保持未合并状态，并标记为未审阅（`roots_reviewed` / `members_reviewed` 为 false）。`--retry-failed` 会重做这些合并。

## 输入

- `DATA_GOVERNANCE_REPO`：Tableau 模型从 `<repo>/semantic_layer/models/tableau` 读取，agent 在 `<repo>/semantic_layer` 中工作。
- hive_ontology 的输出：`final_root.csv`、`root_member.csv` 和 `root_member_assign.json`，取自 `../hive_ontology/runs/.staging` 下同时含有这三个文件的最新子目录。
- `.input/models.txt`：抽样列表，每行一个 `<project>/<workbook>/<stem>`。单独一个 `*` 表示所有 Tableau 模型。

### 抽样

`select_models.py` 生成 `.input/models.txt`。它是确定性的，不调用模型：

1. 去掉噪声：test、dev、copy、temp、deprecated、wip 数据源；业务指标少于 `--min-metrics` 的模型；完全相同的副本（视图 SQL 相同）。
2. 读取同一组 Hive 表的模型只保留一个。
3. 给每个指标签名（类型、聚合、表达式、过滤条件）打分。hive_ontology 没见过的指标权重为 1.0，见过的权重为 `--known-weight`。
4. 先从每个 Tableau 项目各取一个模型，再贪心地补满预算，每个项目最多 `--per-project` 个。

```bash
uv run python examples/data-governance/tableau_ontology/select_models.py --budget 80 --per-project 8
```

当前样本为 80 个模型，覆盖 1,783 个不同指标签名中的 1,190 个。

## 输出

所有文件都写到 `runs/.staging/`。member id 只在所属 root 内唯一，所以 member 一律以 `(root_id, member_id)` 为键。

| 文件 | 内容 |
| --- | --- |
| `tableau_metric_assign.csv` | 每个 Tableau 指标的状态、最终 root 和 member、置信度和依据 |
| `proposed_root.csv` | 所有提出的新 root，列与 `final_root.csv` 相同，另加 `metrics`、`workbooks`、`strength` |
| `proposed_member.csv` | 所有提出的新 member，列与 `root_member.csv` 相同，另加同样三列 |
| `member_usage.csv` | 每个现有 hive member 被多少 Tableau 指标和工作簿使用 |
| `expanded_final_root.csv` | 草稿：hive_ontology 的 root（原样保留）加上 `strength = proposed` 的新 root |
| `expanded_root_member.csv` | 草稿：hive_ontology 的 member（原样保留），加上草稿中新 root 的全部 member（每个新 root 有一个默认 member），再加上现有 root 下 `strength = proposed` 的新 member |
| `tableau_ontology_summary.json` | 计数和失败情况 |

一个提议被至少 `TABLEAU_ONTOLOGY_MIN_WORKBOOKS` 个不同工作簿使用时，`strength` 为 `proposed`，否则为 `weak`。草稿中的新 root 会带上它的全部 member，因为 member 的支持度比所属 root 分散得多。除此之外，weak 的提议只出现在 `proposed_*` 文件里。每次运行都会重做 `combine` 和 `publish_files`（不调用 agent），所以修改阈值后下次运行即生效。

`expanded_*` 文件的列与 hive_ontology 相同，审阅后可以直接替换 `final_root.csv` 和 `root_member.csv`。

最近一次运行：
- 1,503 个指标：438 个现有 member，576 个新 member，418 个新 root，71 个非业务指标。
- 提出 101 个 root 和 688 个 member，在 `TABLEAU_ONTOLOGY_MIN_WORKBOOKS=1` 下全部为 strong（阈值为 2 时：36 个 root、74 个 member）。
- 草稿共 176 个 root、1,143 个 member（阈值为 2 时：111 和 652）。

## 运行

```bash
uv run python examples/data-governance/tableau_ontology/job.py
uv run python examples/data-governance/tableau_ontology/job.py --retry-failed
```

再次运行时，`.yml` 和 hive_ontology 输出都没变的模型会被跳过。`--retry-failed` 会删除失败的归属和退回兜底的合并结果，让它们重新运行。保持 `--epoch` 不变（默认 `tableau`）即可续跑。

## 配置（`.env`）

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | 必填 | data-governance 仓库根目录 |
| `DOCORDER_LLM` | `cursor` | agent 工具预设 |
| `HIVE_ONTOLOGY_OUTPUT` | `../hive_ontology/runs/.staging` | hive_ontology 输出目录或其上级目录 |
| `TABLEAU_ONTOLOGY_MODELS` | `./.input/models.txt` | 模型列表文件 |
| `TABLEAU_ONTOLOGY_PARALLELISM` | `8` | 同时运行的 agent 数 |
| `TABLEAU_ONTOLOGY_ATTEMPTS` | `3` | 每一步的 agent 调用次数 |
| `TABLEAU_ONTOLOGY_TIMEOUT` | `1200` | 每次 agent 调用的超时秒数 |
| `TABLEAU_ONTOLOGY_MIN_WORKBOOKS` | `1` | 提议进入草稿所需的工作簿数 |
