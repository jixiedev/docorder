# documentation

[English](README.en.md) · [全部 data-governance 作业](../README.md)

案例中最小的作业。它为每张 Hive 表渲染一份表文档提示词，并写到 `.output/`。它不调用模型，也不依赖外部仓库，所以 `make quality` 用它做冒烟测试。

## 流程

```text
read_table_list → json_to_common_prompt → output
```

| 节点 | 类型 | 作用 |
| --- | --- | --- |
| `read_table_list` | source（`DirectorySource`） | `.input/` 下每个目录一个实体，其 `tag.json` 为 `{"table", "database", "platform"}`。 |
| `json_to_common_prompt` | map（`TemplateToPrompt`） | 用实体的 tag 渲染 `.op_home/json_to_common_prompt/lib/common.prompt`。 |
| `output` | apply（`Output`） | 把每份提示词写到 `.output/<entity>`。 |

`.op_home/` 里还有 `json_to_field_prompt`、`json_to_mapping_prompt` 和 `json_to_time_prompt`。这些是 `job.py` 没有接入的其他提示词模板，要使用时加一个节点即可。

## 输入

`.input/` 中有三张表：`core_data_fct_dau`、`core_data_fct_gmv` 和 `core_data_fct_trans`。

## 输出

`.output/<entity>`：每张表一份渲染好的提示词。

## 运行

```bash
uv run python examples/data-governance/documentation/job.py
```

或者 `make quality`。每次运行都使用 epoch `demo`，并从头开始。
