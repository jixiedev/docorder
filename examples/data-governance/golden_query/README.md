# golden_query

[English](README.en.md) · [所有 data-governance 任务](../README.md)

根据指标本体编写黄金评测用例。每个用例是一个关于某个 member（某个 root 的一种计量口径）的业务问题，期望答案是计算它的模型：Hive 模型或 Tableau 模型。本任务读取 `model_assign` 的输出，其中两类模型的指标都放在同一个本体上。

这些用例用于评测数据 agent（tahoepilot 的 Warehouse agent）：给定业务问题，它能否找到正确的 member，以及一个能计算它的模型指标？

## 流程

```text
select_golden.py → .input/golden_rows.csv
source → write_case → combine_cases → publish_eval
```

| 节点 | 类型 | 作用 |
| --- | --- | --- |
| `source` | source | 每个黄金行一个实体。内容：一份 JSON 简报（见下文）。Tag：该行，以及目标模型文件和 model_assign 分配结果的 sha。 |
| `write_case` | map | 每行调用一次 agent。回复会被检查：格式；不泄露答案（模型名、表名、指标名、`semantic_bi`、哈希后缀）；`expected_models` 来自该 member 的模型且以目标开头；参考 SQL 是单条语句，只读取 Hive 表，并读取 `expected_tables` 中的全部表（Tableau 目标的每张表必须在其 `physical_tables` 中，或被其 SQL 读取）。设置了 `GOLDEN_SQL_CHECK` 时，SQL 还必须能在 Trino 上编译。不合格的回复会带着错误发回。所有尝试都失败的行会被记录，而不是抛出异常。 |
| `combine_cases` | reduce | `{"models": [...], "cases": [...], "failed": [...]}`，按行顺序。重名用例会加后缀。 |
| `publish_eval` | apply | 写入 `runs/.staging/golden_query_eval.json`。 |

每行的简报包含：
- `root` 和 `member`：完整定义。
- `sibling_members`（该 root 的其他 member）和 `lookalike_roots`（其 `not_a`）：问题必须排除它们。
- `target`：用例围绕的模型和指标，包括指标的 yml 定义以及模型的 `yml`/`sql` 路径。
- `member_models`：放在该 member 上的所有模型指标。对问题所述范围计算出相同数值的，也是正确答案。
- `nearby_models`：该 root 其他 member 上的模型指标，它们不能回答这个问题。

提示词（`.op_home/write_case/lib/prompt.jinja`）要求问题描述业务数值，而不是数据集：不写 join、上游来源或存储细节。只有在会改变数值时才加粒度或范围；只有当数值只存在于某个 Tableau 看板时才点名该看板。`expected_models` 必须包含该 member 上对该范围计算出相同数值的每个模型；只有出于具体原因才能排除一个模型：时间窗口、人群或过滤条件不同，粒度无法得到所问的粒度，或有 join 放大风险。

## 选择黄金行

`select_golden.py` 写出 `.input/golden_rows.csv`。它是确定性的，不调用 LLM。一个模型指标以 `high` 置信度、且 `related_ratio` 不低于 `--min-ratio`（0.8）放在某个 member 上时，才是该 member 的候选。member 按能回答它的模型类型分组：

| 分组 | 能回答该 member 的模型 | 目标 |
| --- | --- | --- |
| `hive_only` | 只有 Hive 模型 | Hive 模型 |
| `tableau_only` | 只有 Tableau 模型 | Tableau 模型 |
| `both` | Hive 和 Tableau 模型 | 交替：Hive、Tableau |

每组最多 `--per-group` 行（50）。各 root 轮流选取，每个 root 在每组最多 `--per-root`（2）行：先默认 member，再是 Tableau 模型新增的 member，然后其余。目标是 `related_ratio` 最高的候选，其次是在该 member 上指标最少的模型。

```bash
uv run python examples/data-governance/golden_query/select_golden.py --per-group 50
```

最新列表共 150 行，覆盖 69 个 root 和 65 个目标模型：75 个 Hive 目标，75 个 Tableau 目标。

## 输出

`runs/.staging/golden_query_eval.json`。每个用例包含：

| 字段 | 含义 |
| --- | --- |
| `name`、`query` | 意图和问题。问题以答案格式句（`{database}.{table}.{metric}`）结尾。 |
| `coverage`、`target_kind`、`root_id`、`member_id` | 该行：哪些模型能回答该 member、目标的类型、被测的 member |
| `expected_models` | 正确答案，目标在前。Hive 模型写作 `<hive db>.<table>.<metric>`；Tableau 模型写作 `semantic_bi.<model>.<metric>`。 |
| `expected_tables` | 参考 SQL 读取的 Hive 表 |
| `expected_sql` | 在这些 Hive 表上的一条 Trino 语句。Tableau 目标会内联模型的 SQL，因为 `semantic_bi` 不是 Trino 上的 schema。 |

最新一次运行（2026-11-30，Claude Code）：

- 149 个用例，1 个失败（见[已知问题](#已知问题和后续工作)）。覆盖 68 个 root 下的 149 个 member。
- 目标：`hive_only` 49，`tableau_only` 50，`both` 50（25 个 Hive 目标、25 个 Tableau 目标）。
- 每个用例接受的答案数：1 个的 101 例，2 个的 34 例，3 个的 9 例，4 个的 4 例，8 个的 1 例。22 个用例同时接受 Hive 模型和 Tableau 模型。
- 26 个问题点名了看板或工作簿，其中 21 个是 Tableau 目标。
- 参考 SQL：116 例读取一张 Hive 表，33 例读取 2 到 5 张。149 条全部能在 Trino 上编译（EXPLAIN）。
- 141 行第一次就写成；9 行需要多次尝试（含失败的那一行）。

## 运行

```bash
uv run python examples/data-governance/golden_query/job.py
uv run python examples/data-governance/golden_query/job.py --retry-failed
```

每个用例在其 agent 调用返回后立即保存到 `runs/write_case/<epoch>/<row>/`，所以中途停止的运行可以从断点继续：再次运行同一命令即可（保持 `--epoch`，默认 `golden`）。只会编写以下行：还没有保存用例的行，简报变化的行（`golden_rows.csv`、model_assign 的分配结果或目标模型文件变化），以及加上 `--retry-failed` 时的失败行。要重做指定的行，把它们的 `runs/write_case/<epoch>/<row>/` 目录移走再运行。用例结构变化时，修改 `.op_home/source/primary.py` 中的 `CASE_FORMAT`，所有行都会重写。仅修改提示词不会重写已保存的行。

## 设置（`.env`）

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | 必填 | data-governance 仓库根目录 |
| `DOCORDER_LLM` | `cursor` | agent 工具预设：`cursor` 或 `claude`（Claude Code 打印模式，只读工具） |
| `CLAUDE_BIN` | `claude` | Claude Code 可执行文件，用于 `DOCORDER_LLM=claude` |
| `MODEL_ASSIGN_OUTPUT` | `../model_assign/runs/.staging` | 本体以及所有模型的分配结果 |
| `GOLDEN_LIST` | `./.input/golden_rows.csv` | 黄金行列表 |
| `GOLDEN_SQL_CHECK` | 空（不检查） | 一条命令：从 stdin 读一条 SQL，能编译时退出码 0，不能编译时退出码 1（错误写到 stdout），检查本身出错时为其他退出码（任务停止）。当前 `.env` 使用 tahoepilot 的 `scripts/trino_explain.py`（只做 EXPLAIN，不执行）。 |
| `GOLDEN_PARALLELISM` | `8` | 同时进行的 agent 调用数 |
| `GOLDEN_ATTEMPTS` | `3` | 每行的 agent 调用次数 |
| `GOLDEN_TIMEOUT` | `900` | 每次 agent 调用的超时秒数 |
| `GOLDEN_EVAL_MODELS` | `MiniMax-M3` | 写入文件的评测模型名 |

当前 `.env` 使用 Claude Code（`DOCORDER_LLM=claude`，`CLAUDE_BIN` 指向 Claude 桌面应用自带的可执行文件）。运行前需要用 `/login` 登录一次。

## 这套黄金集是如何构建的

黄金集位于一串任务的末端。下面每一步说明运行了什么、做了什么决定。

1. **Hive 本体**（`hive_ontology`，运行 `1107`）：从 39 个 Hive 模型得到 75 个 root 和 455 个 member，每个 Hive 指标都放在一个 member 上。
2. **Tableau 扩展**（`tableau_ontology`）：把 80 个 Tableau 模型放到该本体上。放不进去的指标产生了 101 个提议的 root 和 688 个提议的 member。`TABLEAU_ONTOLOGY_MIN_WORKBOOKS` 决定哪些提议进入扩展后的本体。它从 2 降到了 1，得到 176 个 root 和 1,143 个 member（见问题 1）。
3. **分配**（`model_assign`，新任务）：把 39 个 Hive 模型和 80 个 Tableau 模型的每个指标重新放到最终本体上，两类模型写入同一个文件，并用 `related_ratio` 给共享同一 member 的模型排序。结果：674 个 Hive 指标和 1,405 个 Tableau 指标被分配；1,143 个 member 中 1,125 个有模型，441 个有 Hive 模型，684 个只有 Tableau 模型。
4. **黄金行**（`select_golden.py`）：150 个 member，每个覆盖分组 50 个，分散在各 root 上。
5. **黄金用例**（本任务）：先用 4 行和 3 行的试运行调整提示词，然后完整运行，再加上编译检查并重做 15 个有问题的行。

之前的尝试以及被替换的原因：
- `tableau_golden_query`（已删除）编写的用例，答案永远是 Tableau 模型（`semantic_bi.<model>.<metric>`）。Hive 模型从不被接受，尽管这 48 个 Tableau 模型中有 27 个建立在 agent 同样能看到的 Hive 模型之上。另外 `semantic_bi` 不是 Trino 上的 schema，agent 无法检查或运行这个答案。
- 一个中间方案把 Tableau 和 Hive 目录分开（`hive`、`bi`、`mixed`），按 Tableau 答案或其底层的 Hive 表给 agent 评分。最终改为一个本体、两类模型都放在其上，并按 member 编写用例，接受任何能计算该数值的模型。

## 遇到的问题和修复

| # | 问题 | 表现 | 修复 |
| --- | --- | --- | --- |
| 1 | 扩展阈值丢掉了大部分 Tableau 概念 | `MIN_WORKBOOKS=2` 时，101 个提议 root 中有 65 个、688 个 member 中有 614 个被排除。在 `model_assign` 中有 573 个 Tableau 指标找不到 member，其中 556 个是因为它们的提议被丢掉了。 | 降为 1（在 `tableau_ontology/job.py`、`combine` 和 README 中）。Tableau 的 `no_fit` 从 573 降到 9。只来自一个工作簿的概念没有第二个看板确认；见已知问题。 |
| 2 | 修改阈值后不生效 | 重跑 `tableau_ontology` 时 `combine` 显示未变化，仍是 `min_workbooks: 2`：docorder 的变更检查只看上游数据和 tag，不看节点配置。 | `tableau_ontology/job.py` 现在每次运行前清除 `combine` 的输出（不调用 agent），因此它总会重跑。 |
| 3 | `related_ratio` 无法排序 | 第一次 `model_assign` 后，95% 的 Hive 分配（676 中的 643）和 62% 的 Tableau 分配恰好是 1.0；hive_ontology 中只有 676 中的 42 个是 1.0。提示词把 1.0 定义为"口径相同"，而每个被分配的指标都满足这一点。在 317 个有多个模型指标的 member 中，251 个的所有候选都在 0.95 以上。 | 在 `model_assign` 提示词中加入评分标准：在不粗于成员粒度、覆盖全部历史时口径完全一致为 1.0；预聚合或受抽取窗口限制为 0.9；多了限制条件或固定时间窗口为 0.8；近似值为 0.7；更低为 `no_fit`。其 source tag 中的 `ASSIGN_FORMAT` 让修改提示词后所有模型都重新分配。之后：Hive 79% 为 1.0，Tableau 1% 为 1.0（大多为 0.7–0.9）。`gmv/sum_excl_ltd` 在 0.8 以上的候选从 22 个降到 16 个，因为按时间窗口截取的指标（本周、首周、d90）降到了 0.8 或以下。 |
| 4 | Cursor token 额度 | Cursor 套餐额度快用完了。 | 在 `model_assign` 和 `golden_query` 中加入 `claude` 工具预设：Claude Code 打印模式，只读工具（`Read Grep Glob`），用 `--add-dir` 加入任务目录。`claude` 不在 PATH 上时，用 `CLAUDE_BIN` 指向可执行文件。需要先 `/login` 一次。 |
| 5 | 问题描述的是表，不是数值 | 第一次试运行中，`gmv/sum_excl_ltd` 用例（22 个候选）为了让答案唯一，写了"使用连接了 commerce transactions、merchant transactions 和 order tracking 的合并 commerce 事实表"。这样 agent 选了另一张计算相同 GMV 的表就会被判错。 | 提示词规则：描述业务数值，不描述数据集；只有改变数值时才加粒度或范围；逐个检查 `member_models`，包含每个计算相同数值的模型，只有出于具体原因才排除。重跑后问题按口径和日期基准（UTC 交易日，而不是收款日）提问，并接受两张行级 GMV 事实表。 |
| 6 | Tableau 模型的元数据漏了一张表 | 第 097 行所有尝试都失败：模型读取 `bi.repurchase_60`，但其 yml 的 `physical_tables` 没有列出它。 | Tableau 目标的表规则现在也接受模型 SQL 读取的表（按名称或 `ref()`）。 |
| 7 | 参考 SQL 无法编译 | 149 条参考 SQL 中有 14 条 EXPLAIN 失败：8 条把日期和字符串比较（字符串列上的 `date BETWEEN '...'`、`varchar = date`），5 条使用了模型 SQL 派生出的列却没有内联那一步，1 条读取了 Trino 上不存在的表。 | `GOLDEN_SQL_CHECK`：`write_case` 运行 tahoepilot 的 `scripts/trino_explain.py`（只做 EXPLAIN），把 Trino 的错误发回 agent。只把 15 个有问题的行（14 条加第 097 行）移走后重跑：14 条现在都能编译；缺表的那一行按预期失败。 |

其他决定：
- `expected_sql` 始终读取 Hive 表，评分时可以编译或执行。Tableau 目标会内联模型的 SQL，并把每个 `ref()` 映射到其物理表。
- Hive 模型的答案字符串是它的 Hive 表（`meta.hive_table`），不是 dbt 模型名（写作 `wish.dim_all_merchants.<metric>`，不是 `wish__dim_all_merchants`）。
- 按覆盖分组选行，使黄金集分别测量只有 Hive、只有 Tableau 和两者共有的概念；`coverage` 和 `target_kind` 让结果也能按同样方式拆分。

## 已知问题和后续工作

- **第 038 行（`erp_partners/authorized`）** 按预期失败：Hive 模型 `wish__merchant_authorization` 的表是 `wish.merchant_authorization`，而 Trino 上没有这张表。请在 data-governance 中修正该模型的 `hive_table`，或删除该模型；它也是 hive_ontology 所用的 39 个模型之一。
- **`physical_tables` 缺漏**：第 097 行说明 Tableau 模型的元数据可能漏掉其 SQL 读取的表，其他 Tableau 模型也可能有同样问题。
- **未经确认的概念**：阈值为 1 时，65 个 root 和大部分新 member 只来自一个看板。请审核 `tableau_ontology` 的 `proposed_root.csv` 和 `proposed_member.csv`，找出近似重复或过窄的概念。
- **覆盖面**：480 个 Tableau 模型中已分配 80 个。18 个 member 没有任何模型。
- **答案集由编写者判断**：member 上的另一个模型是否"计算相同数值"，是 agent 根据元数据做出的判断。请抽查有多个 `expected_models` 的用例。
- **评分**：在 tahoepilot 中，回复包含任一 `expected_models` 即应算通过，其 SQL 应读取 `expected_tables` 且能编译。更强的检查是在固定时间窗口上运行 agent 的 SQL 和 `expected_sql`，并比较结果。
