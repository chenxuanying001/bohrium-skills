---
name: sci-multistep-analysis-orchestrator
description: "Multi-step research analysis for SQLite and tables, from source reconciliation to cleaned rows, inference, figures and a replayable report. 多步骤科研分析与分组验证。"
---

# 多步骤数据分析

用同一份可定位的清洗表完成导入、清洗、推断、绘图和报告。若任务只要求其中一项，优先满足原问题。

先读 `/input/task.md`、`/input/case.json` 和实际材料，列出每个要回答的问题、输出路径和 `output_contract` 必填项。保留原始输入。下面按安装路径运行，本地复现可替换四个路径。

```bash
S=/skills/weekly-skill/scripts
C=/input/case.json
W=/app/work
O=/app/output
```

## 确认来源和分析单位

```bash
python3 -B "$S/pipeline_toolkit.py" inspect --case "$C" --work "$W" --output "$O"
```

打开 `case_inspection.json`，逐项对照 `plan_proposal`、`required_answer_inventory` 和原题。确认主表、字段别名、单位、分组、响应、重复测量的单位。原库和文本快照同时出现时核对行数、字段与差异，保留 SQL、连接键和无法匹配的记录。不要把跨表同名 id 当作外键。

需要指定口径时按 `references/analysis_plan_schema.md` 写 `/app/work/analysis_plan.json`。同值异号先保留并单列敏感性结果。相同配方的多个龄期不代表独立配方，字段名包含 age 的一部分也不一定表示时间。优先使用字典声明的字段角色。

## 运行与复算

```bash
python3 -B "$S/pipeline_toolkit.py" run --case "$C" --work "$W" --output "$O"
```

1. 查看 `pipeline_ledger.json`、`analysis_report.md`、`canonical_metrics.json` 和 `verification_audit.json`。从原始行、排除原因、清洗行到每个检验的有效行逐段对账。抽一组从 CSV 重算统计量，打开图件检查图例、遮挡和实际分母。
2. 分组比较写明检验前提、效应量和多重校正范围。回归区分样本内误差与留组误差。使用 `stage3_statistics.ols_regression.model_comparison` 时，按 `held_out_index.source_index` 回连清洗表的 `_orig_row_index`。检查每折训练秩、组重叠和可用行。未通过的折不参加选模。只观察到两个龄期时，不据此区分线性和对数形状。
3. 结果缺少任务指定的解释字段时，以 `required_answer_inventory` 和未完成指针为准，写 `/app/work/agent_patch.json`。例如已有清洗行数可用 `{"patches":[{"path":"/cleaned_n","value":{"$metric":"row.cleaned_n"}}]}` 绑定。仅在原契约存在此路径时采用。人工结论要解释条件、精度与范围。

核对分母时从 `analysis_report.md` 打开相对链接与 PNG 预览，保留同级 `figures/` 和数据表。用 `descriptive_replay.csv` 对照每列单位、有效值数、缺失数与分位数。总清洗行数、单列有效数、模型完整行数和图中分组数可能不同。`descriptive_csv_replay` 报错时先按字段回查清洗表和第 3 阶段，再重新生成报告。

## 局部修复和验收

```bash
python3 -B "$S/pipeline_toolkit.py" run-stage --stage 5 --case "$C" --work "$W" --output "$O" --require-complete-answers
python3 -B "$S/pipeline_toolkit.py" verify --case "$C" --work "$W" --output "$O" --require-complete-answers
```

只改报告或补丁时可复跑第 5 阶段。改了数据或计划要从首个受影响的阶段重算，不能直接重签旧结果。核实 `complete_and_verified`，保留失败原因与已验证的部分。

最终核对 `/app/output/result.json` 的 `case_id`、必填项、类型、文件路径和实际产物。让每个结论都有对应证据。写清来源、变化与未决事项。若资料、工具或有效样本不足，交回可核验部分并说明限制。依赖与完整命令见 `README.md`。
