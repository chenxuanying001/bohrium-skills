---
name: sci-stats-assumption-interpreter
description: "Statistical summaries, contrasts, inference and regression for scientific tables with explicit measurement units, diagnostics and reproducible evidence. 统计分析与结果解读。"
---

# 统计分析与结果解读

先从原题确定比较对象、分母和估计目标。报告应让读者知道变化有多大、以什么为参照、区间有多宽、哪些解释没有证据。

先读 `/input/task.md`、`/input/case.json` 和实际材料，列出每个要回答的问题、输出路径和 `output_contract` 必填项。保留原始输入。下面按安装路径运行，本地复现可替换四个路径。

```bash
S=/skills/weekly-skill/scripts
C=/input/case.json
W=/app/work
O=/app/output
```

## 确认数据结构

多库、多表或字段有歧义时可先执行 `python3 -B "$S/stats_toolkit.py" preflight --case "$C"`。检查主表、外键、记录粒度、字典和单位。`case.json` 内的 `data_dictionary.fields` 或 `columns` 支持按表声明字段。多表优先给 `table` 和 `source_file`。同名列有冲突时核对原文，未能确认就保留未知。行数、类别数和抽查值只作结构检验。

## 计算与解释

```bash
python3 -B "$S/stats_toolkit.py" run --case "$C" --work "$W" --output "$O"
```

上面是自动入口。题目指定对象时，直接在这条命令追加已核对的参数，或使用 `--plan "$W/plan.json"`。

- 用 `--data`、`--table`、`--sql`、`--obs-key` 明确输入和粒度。SQL 只读。核对重复记录、异号同值、相同对象的重复测量和镜像表。保留异常与剔除依据，按特征单独核算有效样本。
- 分组题指定 `--group-col` 和逗号分隔的 `--features`。由设计和目标决定比较均值或排序。配对题确认同一对象和配对顺序。写出每组描述量、对比方向、方法前提、统计量、自由度、p 值、效应量与区间。分开报告单对、特征内和跨特征的校正范围。未显著不等于等效。
- 连续响应指定 `--target-col` 和 `--features`。区分边际关联、其他变量固定时的条件斜率和预测误差。核对样本掩码、秩、杠杆值与方差假设。HC3 不能解决重复测量依赖。按配方聚类时记录分组依据、组数以及留出组是否重叠。只有两个龄期时不能从数据判断曲线形状。

对每个响应先核对 `group_accounting`。空白组名单独计数，已分组的记录再按有效与缺失拆分。任一已观察组整列缺测时，保留各组分母，不改为比较其余组。若必做检验不可估，`run` 可返回 2。查看本次结果与报告，区分部分完成、输入错误和执行失败，写明哪些目标未完成。

## 验收

读 `statistical_results.json`、`analysis_report.md` 和 `evidence_ledger.jsonl`，检查原始行与分析行、单位来源、图轴和结果方向。独立重算一个对比或回归斜率。未知或未映射字段按 `remaining_unprojected_leaves` 逐项补入 `/app/work/agent_patch.json`，每个 `patches` 元素给出原契约的 `path`、正确类型的 `value` 和从本次台账复制的 `evidence_ids`。

```bash
python3 -B "$S/contract_guard.py" finalize --case "$C" --result "$O/result.json" --patch-if-present "$W/agent_patch.json" --evidence "$W/evidence_ledger.jsonl" --work-dir "$W" --output-root "$O" --strict
```

确认复算脚本、图表和数字可追踪。方法细节见 `references/statistical_decision_rules.md`。

最终核对 `/app/output/result.json` 的 `case_id`、必填项、类型、文件路径和实际产物。让每个结论都有对应证据。写清来源、变化与未决事项。若资料、工具或有效样本不足，交回可核验部分并说明限制。依赖与完整命令见 `README.md`。
