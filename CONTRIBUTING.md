# 参与贡献

## 提交前

1. 跑一遍测试：`cd src && .venv/Scripts/python tests/harness.py`，应显示 `通过 37/37`。
2. 若改了 `docs/` 里的业务文档，重跑 `scripts/build_index.py` 更新索引与图谱。
3. 检查数字口径：报价类文档统一用 v7（成本 55,436 / 首年 71,940 / 续年 26,580）。

## 提交规范

```
类型(范围): 描述
```

| 类型 | 用途 |
| --- | --- |
| feat | 新功能 |
| fix | 修缺陷 |
| docs | 文档 |
| test | 测试 |
| chore | 工程配置 |

范围取 `agent` / `api` / `forms` / `shot` 等模块名。

## 不要做的事

- 不要把 `src/.venv`、`src/runtime/`、`data/runtime/*.jsonl` 提交进来（已在 `.gitignore`）。
- 不要提交含学生个人信息的数据；样例必须脱敏。
- 不要改 `docs/` 里访谈证据的编号（`education-fNN`），它们是引用锚点。
- 不要在没有重新跑测试的情况下改 `app/` 下的代码。

## 目录约定

| 目录 | 放什么 |
| --- | --- |
| `docs/` | 业务文档、方案、报价、测试报告 |
| `docs/表单/` | 可直接用 Excel 打开的表单 |
| `docs/截图/` | 证据截图，文件名要能看出内容 |
| `src/app/` | 服务代码 |
| `src/tests/` | 端到端测试 |
