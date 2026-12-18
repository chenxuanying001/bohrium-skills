---
name: paper-to-academic-slides
description: "Turn a research paper into an editable, timed presentation with source-specific evidence, visual citations, reviewed slide text and speaker notes. 论文转学术 PPT。"
---

# 论文转学术 PPT

先读原文和任务，再提炼研究问题、做法、实验依据、结果和限制。草稿是检查材料的起点。需要用指定语言写出能直接口头表达的结论，并保留数字的来源和比较条件。

先读 `/input/task.md`、`/input/case.json` 和实际材料，列出每个要回答的问题、输出路径和 `output_contract` 必填项。保留原始输入。下面按安装路径运行，本地复现可替换四个路径。

```bash
S=/skills/weekly-skill/scripts
C=/input/case.json
W=/app/work
O=/app/output
```

## 提取证据

```bash
python3 -B "$S/ppt_toolkit.py" extract-and-inspect --case "$C" --work "$W" --output "$O"
python3 -B "$S/review_text.py" --draft "$W/draft_deck_spec.json"
```

对照 `task_summary.json` 锁定语言、听众、页数、时长、模板和起始稿。阅读整篇原文，优先核对方法、实验条件、图注和局限。可用 `ppt_toolkit.py query-evidence --work /app/work --visual-id` 加真实图号定位。比较图号、页码、正文段落、坐标单位、误差含义和引用归属。同号图表按 `doc_id` 区分，示意图不能当定量证据。

## 审稿并写出正式计划

`review_text.py` 返回逐页提纲、来源页、风险提示及草稿摘要值。自动提取可能保留原文语言，不要原样交付。按任务语言改写正文、标题和口播，保留条件、正负号与不确定性。公式与引导句在同一页，实验设置只写可核实条件。结果的对照对象要与原文完全一致。封面直接引入问题，结尾说明结论适用的边界。

从论文新建时，可把返回的 `draft_sha256` 和需要调整的 `edits` 写入 `/app/work/review.json`。每项包含整数 `slide` 以及要改的 `title`、字符串列表 `points`、`notes` 或 `uncertainty`。不必重抄图表和引用。

```bash
python3 -B "$S/review_text.py" --draft "$W/draft_deck_spec.json" --review "$W/review.json" --out "$W/deck_spec.json"
```

改稿工具核对数字及常见单位的对应关系，无法判断比较方向或语义。涉及新增来源、单位换算、改图或有原稿时，直接按 `references/deck_spec_schema.json` 编辑完整 `deck_spec.json`，不用上一步。保留原生对象时明确 `source_slide_number`、`operation` 和目标形状。每页 `evidence_links` 指明文档、真实页号、段落或图表和引文。没有证据时重新检索或说明缺口，不借用首页。整数秒数合计应等于规定时长。

## 让显示文字和原文证据分别可查

- 每张图表配对 `doc_id` 与 `visual_id`，并核对同一图号的证据链接。两篇论文都含图 1 时，明确指出哪一篇。正式输出遇到图号歧义会暂停，草案可留文字说明。核查修复记录 `visual_source_reconciliation` 和不确定性项目，必要时回原 PDF 修正索引，再生成。表格摘录应保留完整表头和对应原行。
- 使用短改稿时，封面页可填 `"audience_label":"学术年会同行报告"`，时长沿用任务约束。给有图表的页填 `"display_caption":"不同方法的端到端延迟与准确率"`，只写逐字复核过的说明。构建器从原索引补图表编号和页码，保留原始 caption、原图及引用。未审译文时保留原图注。图注不继承正文列表圆点。
- 特别检查数值是否还属于相同方法与单位。写有 Latency (ms) 的列可支持以 ms 复述的简单数值。复杂量纲、换算、分组统计须回原文查证。

## 生成与复核

```bash
python3 -B "$S/ppt_toolkit.py" build-deck --case "$C" --spec "$W/deck_spec.json" --work "$W" --output "$O"
python3 -B "$S/page_review.py" --out "$O" --work "$W"
```

打开实际 PPTX 和原生渲染结果。查正文语言、图表清晰度、溢出、讲稿与 `slide_evidence_map.json`。按 `render_and_audit_report.json` 局部修订后重新生成。几何预览只供诊断。若仍缺少自定义叙述字段，写入有原文依据的补丁并复核。

```bash
python3 -B "$S/ppt_toolkit.py" finalize --case "$C" --result "$O/result.json" --patch-if-present "$W/agent_patch.json" --output-root "$O" --work "$W"
```

最终核对 `/app/output/result.json` 的 `case_id`、必填项、类型、文件路径和实际产物。让每个结论都有对应证据。写清来源、变化与未决事项。若资料、工具或有效样本不足，交回可核验部分并说明限制。依赖与完整命令见 `README.md`。
