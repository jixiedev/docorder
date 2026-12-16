# hive_model

[English](README.en.md) · [全部 data-governance 作业](../README.md)

为每张有文档的 Hive 表生成一个 dbt 模型（`.sql` 和 `.yml`）。这些模型是整个案例的底层：`hive_ontology` 读取它们的指标，Tableau 模型也从它们取数。

## 流程

```text
source → compile_prompt → generate_hive_model
```

| 节点 | 类型 | 作用 |
| --- | --- | --- |
| `source` | source | 列表中每张 Hive 表一个实体。正文是表文档 `<repo>/documentation/llm_generated/hive/<schema>/<table>.md`。tag 记录输入路径，以及文档、字段 JSON、jsonnet 源文件和提示词模板的 sha。 |
| `compile_prompt` | map | 用仓库里的 jsonnet 模板编译物理表提示词，不调用模型。正文是提示词。 |
| `generate_hive_model` | map | 每张表调用一次 agent。agent 写出 `runs/.staging/models/hive/<schema>/<model>.sql` 和 `.yml`，`fingerprint.record` 把这两个文件的哈希记进 tag。出错时重试一次。 |

## 输入

- `DATA_GOVERNANCE_REPO`：data-governance 仓库。表文档从 `documentation/llm_generated/hive` 读取，仓库只读不写。
- `.input/tables.txt`：每行一个 `<schema>.<table>`。单独一个 `*` 表示所有有文档的表（当前设置）。

## 输出

`runs/.staging/models/hive/<schema>/<model>.sql|yml`：当前一次运行共 369 个模型，分布在 35 个 schema。

## 运行

```bash
uv run python examples/data-governance/hive_model/job.py
```

再次运行时，文档、字段 JSON、jsonnet 源文件和提示词模板都没变的表会被跳过。保持 `--epoch` 不变（默认 `hive`）即可续跑。

## 配置（`.env`）

| 变量 | 默认值 | 含义 |
| --- | --- | --- |
| `DATA_GOVERNANCE_REPO` | 必填 | data-governance 仓库根目录 |
| `DOCORDER_LLM` | `cursor` | agent 工具预设 |
| `HIVE_MODEL_TABLES` | `./.input/tables.txt` | 表列表文件 |
| `HIVE_MODEL_PARALLELISM` | `8` | 同时运行的 agent 数 |
