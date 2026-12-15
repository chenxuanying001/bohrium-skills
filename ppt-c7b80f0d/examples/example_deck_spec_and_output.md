# Minimal Invocation Example (Illustrative Synthetic Example Only)

> **声明 / Notice**：本文件仅用于展示 `paper-to-academic-slides`（v3.0）的 CLI 接口、独立编辑计划 `deck_spec.json` 与输出结构（基于合成示例材料），**不是**任何正式评测案例的预制答案。

## 1. CLI End-to-End Invocation (Generating Scratch Fixtures First)

Because the submission package is pure UTF-8 text (zero `.pdf`/`.pptx` binaries inside the package), materialize the synthetic `sample_paper.pdf` and `institutional_template.pptx` fixtures in an external scratch folder first:

```bash
# Step 0: Materialize synthetic sample_paper.pdf, institutional_template.pptx, and case.json in /tmp/demo_input
python3 -B scripts/self_benchmark.py --generate-example-fixtures /tmp/demo_input

# Action 1: Inspect once (fast checkpoint + discovery + 300 DPI extraction + task_summary.json)
python3 -B scripts/ppt_toolkit.py extract-and-inspect \
  --case /tmp/demo_input/case.json \
  --work /tmp/demo_work \
  --output /tmp/demo_output

# Action 2: Author /tmp/demo_work/deck_spec.json (copying from create-once draft_deck_spec.json only as a starting scaffold)
cp /tmp/demo_work/draft_deck_spec.json /tmp/demo_work/deck_spec.json

# Action 3: Validate plan, stage & verify PPTX, render previews + numbered contact sheet, and run 12-check audit
python3 -B scripts/ppt_toolkit.py build-deck \
  --case /tmp/demo_input/case.json \
  --spec /tmp/demo_work/deck_spec.json \
  --work /tmp/demo_work \
  --output /tmp/demo_output
```

## 2. Illustrative Output Directory Layout (`/tmp/demo_output`)

```text
/tmp/demo_output/
├── presentation.pptx                       # Editable deck inheriting template slide_masters & placeholders
├── presentation.pdf                        # Present ONLY when native LibreOffice (soffice --headless) succeeds
├── geometry_preview_presentation.pdf       # Present ONLY when native Office is unavailable/failed (never aliased as native PDF)
├── previews/
│   ├── overview_grid.png                   # Numbered contact sheet (Slide 01..NN, with [REVIEW] badges on flagged slides)
│   ├── flagged_crops/                      # Local padded PNG crops for any flagged slide regions (when issues exist)
│   ├── slide_01.png                        # Per-slide PNG preview (160 DPI)
│   └── ...
├── slide_evidence_map.json                 # Post-save per-slide claim -> doc_id/section/page/bbox/visual_id & preservation map
├── slide_evidence_map.md                   # Human-readable Markdown traceability table
├── render_and_audit_report.json            # 12-check audit + independent native PDF span audit + slide_repair_index
└── result.json                             # Validated Harbor output_contract payload
```

## 3. Illustrative `slide_evidence_map.md` Excerpt (Synthetic Demo)

| Slide | Operation | Role | Layout | Core Assertion | Visual & Kind | Paper Source Locator |
|---:|---|---|---|---|---|---|
| 1 | `add` | `cover` | Title Slide | 双通道稀疏注意力（DCSA）：低延迟长序列科学推理 | `text_only` | `doc_01` Title & Abstract p.1 |
| 3 | `add` | `method_overview` | Two Content | 方法架构：局部滑动窗口与谱地标路由双通道协同（Fig. 1） | `Fig. 1` (`schematic_conceptual`) | `doc_01` 2. Proposed Method p.1 |
| 6 | `add` | `key_results` | Two Content | 关键实测结果：DCSA 将推理延迟降低 38.4% 且保持 94.2% 准确率（Fig. 2） | `Fig. 2` (`experimental_data`) | `doc_01` 4. Results and Ablation p.2 |
| 7 | `add` | `ablation_analysis` | Two Content | 消融与显存对比：移除谱地标通道导致准确率跌至 90.8%（Table 1） | `Table 1` (`mixed_comparison`) | `doc_01` 4. Results and Ablation p.2 |

## 4. Standalone Synthetic Release Benchmark

```bash
python3 -B scripts/self_benchmark.py
```
