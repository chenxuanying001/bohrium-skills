# 最小调用示例与示意输出说明（`[EXAMPLE / 示意文档]`）

> **声明**：本文档展示的输入、命令与 JSON 输出均为**接口用法示意（Example Illustration）**，仅用于演示 `academic-ppt-template-adapter` (v3) 的完整调用链路，不代表任何正式测试案例结果。

---

## 1. 示意输入目录结构

假设 `/input/` 下包含以下文件：
- `/input/case.json`：声明 `case_id`、`template_pptx`（目标 `16:9` 机构模板）、`paper_pdf`（源科研论文 PDF）或 `starting_deck`（待迁移旧初稿 `.pptx`）、汇报时长/页数约束及 `output_contract`。
- `/input/target_template.pptx`：包含一个或多个 `SlideMaster`、主题配色 `<a:clrScheme>` 及多个 `SlideLayout` 的目标模板。
- `/input/example_paper.pdf`：源科研论文（含矢量图与数据表）。

---

## 2. 完整 CLI 调用步骤（v3 紧凑编审流）

```bash
# 步骤 1：写入 /app/output/result.json 早期检查点，剖析多母版版式（layout_partname）、本机字体及论文分页证据索引（/app/work/source_index.json）
python /skills/weekly-skill/scripts/ppt_toolkit.py inspect \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output

# 步骤 2：对照 source_index.json 编写紧凑 /app/work/edits.json（参见 examples/compact_edits_example.json，置 "reviewed_by_agent": true），执行隔离暂存构建、Office 导出与 7 门禁核验
python /skills/weekly-skill/scripts/ppt_toolkit.py build \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output \
  --edits /app/work/edits.json \
  --pptx-name presentation_adapted.pptx

# 步骤 3：检视 /app/output/previews/contact_sheet.png、flagged_crops/ 与 conformance_report.json；若 case.json 声明了额外自定义契约字段，通过 finalize 安全合并
python /skills/weekly-skill/scripts/ppt_toolkit.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output
```

---

## 3. 示意结构化输出（`/app/output/result.json` 示例片段）

```json
{
  "_note": "EXAMPLE OUTPUT ONLY / 示意输出（非正式案例结果）",
  "case_id": "example-demo-case",
  "status": "success",
  "editable_pptx": "/app/output/presentation_adapted.pptx",
  "rendered_pdf": "/app/output/presentation_adapted.pdf",
  "contact_sheet_png": "/app/output/previews/contact_sheet.png",
  "preview_pngs": [
    "/app/output/previews/slide_01.png",
    "/app/output/previews/slide_02.png",
    "/app/output/previews/slide_03.png",
    "/app/output/previews/slide_04.png"
  ],
  "storyline": {
    "research_problem": "高电压下界面副反应导致循环阻抗上升",
    "methodology": "原位构筑纳米氟化物梯度缓冲层",
    "key_results": [
      "梯度缓冲层将界面阻抗降低 64.0% 并实现 91.5 ± 0.4% 保持率"
    ],
    "limitations_and_scope": "低温（< -20 °C）离子电导率衰减仍待优化",
    "conclusion": "梯度缓冲层有效兼顾高电压界面稳定与长循环寿命"
  },
  "evidence_mapping": [
    {
      "slide_number": 3,
      "section_role": "results",
      "claim": "梯度缓冲层将界面阻抗降低 64.0% 并实现 91.5 ± 0.4% 保持率",
      "source_file": "example_paper.pdf",
      "locator": "example_paper.pdf p.4 §3 Results | example_paper.pdf p.4 (Table 1)",
      "figures_cited": [],
      "tables_cited": ["表 1"],
      "quantitative_anchors": ["64.0%", "91.5 ± 0.4%", "p < 0.01", "61.5%"],
      "confidence": "high"
    }
  ],
  "render_and_version_record": {
    "renderer_backend": "libreoffice_soffice_headless",
    "real_office_render_verified": true,
    "diagnostic_preview_only": false,
    "canvas_aspect_ratio": "16:9",
    "resolved_fonts": {
      "major_latin": "Calibri",
      "minor_latin": "Calibri",
      "major_ea": "Noto Sans CJK SC",
      "minor_ea": "Noto Sans CJK SC"
    },
    "layout_deviations_and_fallbacks": []
  },
  "conformance_summary": {
    "overall_passed": true,
    "gates_passed": 7,
    "gates_total": 7,
    "slide_count": 4
  },
  "sources": [
    "/input/target_template.pptx",
    "/input/example_paper.pdf"
  ],
  "uncertainty": [],
  "change_records": [
    {
      "timestamp": "2026-12-14T09:30:00+00:00",
      "stage": "init_checkpoint",
      "detail": "Initialized early checkpoint via ppt_toolkit inspect."
    },
    {
      "timestamp": "2026-12-14T09:30:05+00:00",
      "stage": "finalize",
      "detail": "Finalized result.json (contract=json_schema, schema_errors=0)."
    }
  ]
}
```
