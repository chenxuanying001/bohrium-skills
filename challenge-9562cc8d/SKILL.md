---
name: sci-dataviz-publication-skill
description: "Publication-ready research figures from SQLite and tables. Trace marks to plotted rows, tests, units, captions and replay scripts. 科研数据可视化与图件核验。"
---

# 科研数据可视化

先判断读者要比较哪些量。单张主图只承担一个清楚的问题，补充图按原题安排。

先读 `/input/task.md`、`/input/case.json` 和实际材料，列出每个要回答的问题、输出路径和 `output_contract` 必填项。保留原始输入。下面按安装路径运行，本地复现可替换四个路径。

```bash
S=/skills/weekly-skill/scripts
C=/input/case.json
W=/app/work
O=/app/output
```

## 选取图中实际使用的记录

```bash
python3 -B "$S/viz_toolkit.py" inspect --case "$C" --work "$W" --output "$O"
```

打开 `/app/work/analysis_plan.json`。确认 `source` 的表、主键、连接与单位。逐个检查 `figure_jobs` 的 `intent`、分组、横纵轴、`facets`、`required_features` 和图幅。主图放第一项。指定子集时只读查询写入对应的 `sql_override`，各任务使用唯一 `figure_stem`。`dedup_policy` 默认保留并标记重复，同值不代表同一样本。

- 独立类别比较画分布、原始点和区间，标注每组有效数。量纲不同时可以标准化概览，同时保留原单位的细节。若题目逐项要求原始分布，另分批指定 `small_multiples_grouped_comparison` 和相应特征。
- 连续响应区分未调整的散点和相关，与调整后的模型系数。不同对象的龄期分层不连成单个对象的轨迹。矩阵标明相关方法、范围和每格有效样本。
- 系列不能只靠色相区分。核对单位、缺失、轴基线与变换、误差线定义、检验族以及多重校正范围。未给单位时标注未知。

## 出图与逐项核对

```bash
python3 -B "$S/viz_toolkit.py" run --case "$C" --work "$W" --output "$O" --plan "$W/analysis_plan.json"
```

1. 主摘要与 `cleaned_data.csv` 跟随第一张图。若主图覆盖查询或去重，`source_cleaned_data.csv` 另存原总体。`statistical_summary.json` 中的 `analysis_populations` 逐图记录表和 SQL。`panel_row_index` 里的行号从首条数据记录 1 起，排除表头。标准化概览看 `feature_cells`，逐个回算组均值和有效数。
2. 打开 `/app/work/visual_contact_sheet.png` 及实际导出的 PDF 或 PNG。检查标签裁切、字形、图例、分母与颜色。在目标栏宽下确认可读。核对 `plot_manifest.json`、`figure_caption.md` 和 `figure_audit.json`。`plot_reproduce.py` 应可由记录的数据重绘。查清失败项后只重跑受影响的图。
3. 程序退出 2 时，检查是否只余契约字段。按缺失指针将确有依据的值写入 `/app/work/agent_patch.json`。退出 1 先解决输入、渲染或审计错误。不能仅修改状态字段。

```bash
python3 -B "$S/contract_guard.py" finalize --case "$C" --result "$O/result.json" --patch-if-present "$W/agent_patch.json" --output-root "$O" --work "$W"
```

仅在各图和必填字段都通过并完成肉眼检查后交付。具体图型与术语见 `references/chart_selection_matrix.md` 和 `references/journal_export_specs.md`。

审阅相关热图时，沿 `statistical_summary.json` 的 `panel_row_index` 查所有展示列共同完整的记录。对照 `pairs`、图注及 SVG。完整子集内常量或观测不足时，格子显示 NA，JSON 值为 null，不据此宣称无相关。报告共同样本数、剔除数、相关方法和实际参与 Holm 校正的检验数。

最终核对 `/app/output/result.json` 的 `case_id`、必填项、类型、文件路径和实际产物。让每个结论都有对应证据。写清来源、变化与未决事项。若资料、工具或有效样本不足，交回可核验部分并说明限制。依赖与完整命令见 `README.md`。
