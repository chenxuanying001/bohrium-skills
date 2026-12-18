# Academic PPT Generator & Surgical Editor (`academic-ppt-generator-editor`)

A modular, reproducible Skill and Python toolkit for **generating master/layout-faithful editable academic PowerPoint (`.pptx`) decks** from scientific papers and A1-indexed worksheets (`.xlsx`/`.csv`/`.tsv`/`.json`) and **surgically editing or losslessly OPC-rebinding existing `.pptx` decks** with claim- and cell-bound scientific verification, multi-panel PDF crops, slide-level structural diff & synchronized rollback, and staged native Office PDF/PNG render verification.

---

## 1. Repository Layout

```text
academic-ppt-generator-editor/
├── SKILL.md                              # 3-Action Harbor execution playbook (prepare -> run -> finalize)
├── SUBMISSION.md                         # Contest overview, verified benchmark metrics & scoped limitations
├── README.md                             # Usage manual, dependencies, CLI reference & self-verification
├── scripts/
│   ├── contract_guard.py                 # Role/constraint resolver, JSON Schema validator & direct projector
│   ├── source_ingestor.py                # 2-column/table PDF & A1-indexed XLSX/CSV ingestor + PPTX inspector
│   ├── figure_pipeline.py                # Cell-provenance chart replotter & rotated/multi-panel PDF cropper
│   ├── deck_planner.py                   # Evidence-driven narrative role & exact positive time-budget planner
│   ├── deck_builder.py                   # Typed-placeholder PPTX builder with measured text/table fit checks
│   ├── deck_editor.py                    # Surgical PPTX editor, native chart+workbook updater & OPC rebinder
│   ├── deck_diff.py                      # Deep XML/chart/merge/SmartArt diff & atomic version rollback
│   ├── render_preview.py                 # Probed, budgeted, staged native PDF -> PNGs + contact sheet renderer
│   ├── deck_auditor.py                   # Claim/cell-bound science, template fingerprint & render auditor
│   ├── ppt_pipeline.py                   # Unified orchestrator (prepare / run / build / edit / rollback)
│   ├── self_benchmark.py                 # Comprehensive fresh-build, OPC-edit & adversarial release test suite
│   └── package_audit.py                  # Pure UTF-8 text / size / secret packaging compliance checker
├── references/
│   ├── narrative_archetypes.md           # Audience matrices, pacing budgets & Assertion-Evidence rules
│   ├── editing_and_diff_guide.md         # Surgical edit operations, chart updates, OPC rebind & rollback guide
│   └── template_and_figure_rules.md      # Typed slot budgets, font floors, replot-vs-crop & preview rules
└── examples/
    ├── example_source_notes.md           # Illustrative synthetic source notes for minimal examples
    ├── minimal_build_spec.json           # Illustrative minimal fresh-generation spec
    ├── minimal_edit_plan.json            # Illustrative minimal surgical edit plan
    └── example_walkthrough.md            # End-to-end CLI walkthrough (marked illustrative)
```

---

## 2. Dependencies & Installation

- **Python**: `>= 3.10` (verified on Python `3.12`)
- **Required Python packages**:
  - `python-pptx >= 0.6.23` (`1.0.2` tested)
  - `PyMuPDF >= 1.23.0` (`pymupdf` / `fitz`)
  - `Pillow >= 10.0.0`
  - `matplotlib >= 3.7.0`
  - `numpy >= 1.24.0`
  - `lxml >= 4.9.0`
  - `openpyxl >= 3.1.0` (optional; `source_ingestor.py` and `deck_editor.py` also include pure `zipfile + lxml` OOXML `.xlsx` readers/updaters)
  - `PyYAML >= 6.0` (optional; parses `environment/resources.yaml`)
- **Optional System Tools (probed from `environment/resources.yaml` first, then `PATH`)**:
  - `office-renderer` (`soffice` / `libreoffice`) and `pdf-render-tool` (`pdftoppm`, with `PyMuPDF` fallback on the same valid native PDF): Used for native Office vector PDF export (`native_office_render_verified: true`). When absent on bare hosts, `render_preview.py` writes `diagnostic_preview.pdf` via transform-aware geometry rendering and reports `native_office_rendered: false` honestly.

```bash
pip install python-pptx pymupdf Pillow matplotlib numpy lxml openpyxl pyyaml
```

---

## 3. Minimal Harbor 3-Action Workflow

### Action 1: Prepare Frozen Context & Compact Inventory
```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/ppt_pipeline.py prepare \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output \
  --result /app/output/result.json
```
Produces `/app/work/context.json`, `/app/work/source_bundle.json`, and token-lean `/app/work/compact_inventory.json`.

### Action 2: Author One Plan & Run (`build` or `edit` auto-routed)
```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/ppt_pipeline.py run \
  --plan /app/work/author_plan.json \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output \
  --result /app/output/result.json \
  --require-native-render
```
Saves the verified editable `.pptx` checkpoint + `/app/work/run_manifest.json` before rendering, executes lossless OPC template rebinding when `rebind_template_required` is true, stages previews & claim-bound audit per revision, and promotes coherent outputs + `result.json`.

### Action 3: Review Previews & Finalize Contract
```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/final_patch.json \
  --output-root /app/output \
  --strict-exit
```

Direct `build`, `edit`, and synchronized `rollback` subcommands remain available for standalone CLI use (see `examples/example_walkthrough.md`).

---

## 4. Scoped Constraints & Limitations

- **Positive Fit & Readability Floors**: Enforces `title >= 20pt`, `body >= 14pt`, `sub_bullet >= 13pt`, `table >= 11pt`, `caption >= 10.5pt`. Overflowing text or merged table cells at the readability floor return structured `fit_errors` (`excess_height_pt`) and downgrade status to `partial` until copy or layout is adjusted.
- **Exact Claim & Worksheet Traceability**: `.xlsx` formulas missing cached `<v>` values are flagged (`xlsx_uncached_formula`) and rejected for chart replots rather than guessing `0`. Raw `%` and `pp` are not interchangeable on non-delta metrics.
- **Unsupported Macro/ActiveX Binaries**: `opc_transplant_to_template` preserves native OOXML charts + `.xlsx` workbooks, SmartArt, groups, media, and hyperlinks; decks with VBA/ActiveX binaries retain the verified edited source checkpoint and report `incomplete_template_rebinding`.

---

## 5. Self-Verification Commands

```bash
python3 -B scripts/self_benchmark.py --work-dir /tmp/ppt_skill_bench
python3 -B scripts/package_audit.py .
```

## 复核每次修改

```bash
python3 -B scripts/page_review.py --out /app/output --work /app/work
```

目录中有多份演示稿时加 `--pptx 文件路径`。有本轮原生导出的 PDF 时加 `--pdf 文件路径`。文件均须来自同一轮构建。脚本重开可编辑演示稿，对照讲稿、来源和导出文字层，在工作目录保存 page_review.json。再次运行时按页序比较 XML、讲稿、媒体和引用的摘要值。遇到页码重排、数字转为轮廓、隐藏幻灯片或图表标签时，应回到原始页面人工复核。

## 原生数据图的可逆修改

原生图表修改按 `slide_id`、`target_shape_id`、系列及类别定位。在 `update_chart_data` 的 `updates` 中逐点列出 `series`、`category`、`expected_old_value`、`new_value`。同名项加零基 `series_index` 或 `point_index`，两种定位需指向同一对象。工作表含公式、旧值与图表不一致或数据范围含糊时，先回到数据源核实。不得清空或覆盖公式。每批修改失败时回退该批图表数值。重开文件复核源工作表和缓存。重绘柱形图的数值轴默认包括零。明确要求局部轴域时才设置 `preserve_axis_limits: true`，核查图上截断提示及误差线。

运行 `python3 -B examples/check_stability.py`。两条系列、三个时点的合成案例中，修改后重新读回原生图和工作簿，目标点由 3.3 更新为 3.7，对照点仍为 3.1。原程序在同名、冲突定位、工作簿不一致、公式和范围错位时可能写错值，或在异常后保留部分改动。现有八组异常均被拦截，数值恢复原样。另检查柱形图默认零基线、明确指定的截断范围和折线图范围。此测试不处理外部工作簿、复杂公式的重算与宏执行。
