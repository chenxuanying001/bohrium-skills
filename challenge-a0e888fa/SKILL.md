---
name: sci-data-cleaning-auditor
description: "Clean published tables with dictionaries, workorders and per-metric QC. 科研表格清洗、乱码修复、单位换算、缺失与异常判定、主键去重、质量报告和逐格复核。"
---

# 科研数据清洗与处理

读清工单后，先明确一行是原始观测、分层汇总还是合计行。已发表汇总值不作为个体样本，不补造缺测或无效数值。

先读 `/input/task.md`、`/input/case.json` 和实际材料，列出每个要回答的问题、输出路径和 `output_contract` 必填项。保留原始输入。下面按安装路径运行，本地复现可替换四个路径。

```bash
S=/skills/weekly-skill/scripts
C=/input/case.json
W=/app/work
O=/app/output
```

## 对照原始材料确认规则

```bash
python3 -B "$S/data_toolkit.py" run --case "$C" --work "$W" --output "$O"
```

核对 `workorder_compilation.json`、`cleaning_spec.draft.json` 与原文件。若控制台出现 `draft_metric_binding`，先比对各指标的字典行、源记录数、目标单位和阈值。检查 `unresolved`、`unused` 和 `review`，逐一处理未匹配与冲突。查明来源后再映射异写，无法确认的指标须留空标记。若未识别长表，按下面示例显式配置，并移除草案中误作字段的指标名。复跑时核对保留的 `cleaning_spec.json` 是否仍适用。

只把有证据的修改写入 `/app/work/cleaning_overlay.json`。确认字符集、表头、源行定位、类型、主键、负值哨兵、重复冲突策略和合计行去向。若要覆盖 `metric_rules`，应提供该列完整的指标映射。

长表用 `metric_by` 区分指标，保留 `unit_column`。各指标的目标单位、舍入前界限和哨兵单独设定。仅在字典明确时填源单位。未知、冲突、单位前缀大小写存在歧义时分别标记，不据范围猜值。以下结构仅演示规则写法，列名和单位换成任务实际值。

```json
{"settings":{"primary_key":["site","metric"]},"columns":{"site":{"type":"string"},"metric":{"type":"string"},"unit":{"type":"string"},"value":{"type":"numeric","metric_by":"metric","unit_column":"unit","metric_rules":{"T":{"target_unit":"°C","decimal_places":2},"C":{"target_unit":"mg/L","min_value":0,"qc_violation_policy":"nullify_invalid"}}}}}
```

数值列先检查字典中的缺失、错误和未检出代码。`-999.0000` 和 `-9.99×10² mg/L` 在换算前可与 `-999` 精确相等。真实负值允许取此数时，在对应指标启用 `disable_negative_sentinels`。查看 `cell_provenance_ledger.jsonl` 的 `numeric_code_equivalence` 记录，按原文和注释表确认。避免把舍入后碰巧显示为该数的有效值再次置空。

## 预检和处理

```bash
python3 -B "$S/data_toolkit.py" preflight --case "$C" --spec "$W/cleaning_spec.json" --overlay "$W/cleaning_overlay.json" --work "$W"
python3 -B "$S/data_toolkit.py" clean --case "$C" --spec "$W/cleaning_spec.json" --overlay "$W/cleaning_overlay.json" --work "$W" --output "$O"
```

出现同一去重键对应多种指标时，按字典复查记录粒度和主键。先留原表，不能靠保留第一条消除冲突。核对 `cleaned_data.csv`、`cleaned_data_annotated.csv`、原值快照、变更和换算记录。`quality_report.json` 中 `row_accounting` 区分分析行与输出行，`columns` 下按指标复查 `detail_by_metric`、`zero_audit`、缺失和异常位置。检查 `reconciliation` 并抽查至少一个有效值、一个异常和一条单位换算。原始零、仿射换算后恰好为零、显示精度舍入为零是三种情形。

## 交付

按原契约在 `/app/work/agent_patch.json` 使用 `bindings` 绑定证据文件、JSON 指针和范围，叙述和文件路径用 `patches`。总表计数不能充当子组计数。格式和策略见 `README.md` 与 `references/cleaning_spec_reference.md`。

```bash
python3 -B "$S/contract_guard.py" finalize --case "$C" --result "$O/result.json" --patch-if-present "$W/agent_patch.json" --provenance "$O/input_manifest.json" --evidence-index "$W/evidence_index.json" --output-root "$O" --strict
```

检查处理结果确实属于当前一轮。预检或清洗失败后旧表只能作为上次成功结果。

最终核对 `/app/output/result.json` 的 `case_id`、必填项、类型、文件路径和实际产物。让每个结论都有对应证据。写清来源、变化与未决事项。若资料、工具或有效样本不足，交回可核验部分并说明限制。依赖与完整命令见 `README.md`。
