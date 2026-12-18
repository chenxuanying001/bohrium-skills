---
name: academic-ppt-template-adapter
description: "Adapt an existing editable PowerPoint deck to actual target masters and layouts. Preserve editable charts, process nodes, connector endpoints and references. 学术 PPT 模板迁移。"
---

# 学术 PPT 模板与格式适配

先辨认原稿、目标模板和证据来源。目标是让原稿的科学内容在指定版式下仍能继续编辑，保留原图表、备注、图号和比较条件。

先读 `/input/task.md`、`/input/case.json` 和实际材料，列出每个要回答的问题、输出路径和 `output_contract` 必填项。保留原始输入。下面按安装路径运行，本地复现可替换四个路径。

```bash
S=/skills/weekly-skill/scripts
C=/input/case.json
W=/app/work
O=/app/output
```

## 识别原稿和目标模板

```bash
python3 -B "$S/ppt_toolkit.py" inspect --case "$C" --work-dir "$W" --out-dir "$O"
```

有多个 PPTX 时用 `--template` 和 `--starting-deck` 显式绑定。看 `inspection_bundle.json`、`template_profile.json`、`starting_deck_profile.json` 和 `source_index.json`，核对页数、语言、听众和时长。先对照原稿清点可编辑对象，再看模板的母版、实际版式路径、占位符和安全区域。版式同名时使用 `target_layout_partname`。

## 只写必要改动

在 `/app/work/edits.json` 使用 `examples/compact_edits_example.json` 中一种模式的内层对象。不要把两种模式一起写入。

- 有初稿时优先用 `slide_edits`。用 `source_slide_number` 定位原页，用当前页编号定位拆分后的页，不混用。保留原稿的图表、表格、文本和可编辑图形。含多个未组合流程框的页核对 `diagram_groups` 中的成员 ID、相对位置与连线。编号会重排，导出后按端点和文本核验关系。
- 仅有论文时用 `slides`，逐页指定标题、讲解、要点与来自本次 `source_index.json` 的 `evidence_ids`。开场交代问题，方法说明过程，结果给出数据与条件，结束说明限制。核对数字、负号、误差线和引用对象。
- 审核过页序、版式和证据后才设置 `reviewed_by_agent`。保留原稿中无法迁移元素的说明。图形密集时优先选宽版式或按允许的页数拆页。

## 迁移科研表格

1. 原稿、原页和对象编号保持对应。表中文字未改时，主流程按单元格核对来源，再按目标模板排字，保留上下标、局部强调、分段和可恢复的外部链接。无需把含公式的整张表改为截图。
2. 检查 `adaptation_manifest.json` 中每页的 `table_text_fidelity`。若有 `manual_review`，按行列回查原稿。已修改内容优先，避免将原单元格的字符样式错误套入新增文字。涉及重排行列时单独复核。
3. 重开成品，核对下标化学式、上标单位、斜体变量、表头合并、图表数据和备注。对公式对象、文内跳转等复杂结构，实际放映并测试编辑，记录遗漏。

## 生成、打开和核对

```bash
python3 -B "$S/ppt_toolkit.py" build --case "$C" --work-dir "$W" --out-dir "$O" --edits "$W/edits.json" --pptx-name presentation_adapted.pptx
python3 -B "$S/page_review.py" --out "$O" --work "$W"
```

重新打开 PPTX 检查母版继承、原生表格、图表数值、连线、讲稿和引用。逐页对照实际 PDF/PNG，特别看版心、长标题和缩放后的图例。对照 `conformance_report.json`、`evidence_map.json` 和 `adaptation_manifest.json`。缺原生渲染器时，诊断预览不能作为真实导出证明。

按原契约补齐可核验的叙述项，再执行以下命令。不得用补丁覆盖审计结果。

```bash
python3 -B "$S/ppt_toolkit.py" finalize --case "$C" --result "$O/result.json" --patch-if-present "$W/agent_patch.json" --output-root "$O"
```

最终核对 `/app/output/result.json` 的 `case_id`、必填项、类型、文件路径和实际产物。让每个结论都有对应证据。写清来源、变化与未决事项。若资料、工具或有效样本不足，交回可核验部分并说明限制。依赖与完整命令见 `README.md`。
