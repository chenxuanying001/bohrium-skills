---
name: academic-ppt-generator-editor
description: 从源材料生成可编辑的学术报告，或按指定页和对象修改现有报告。保留可回退版本，核对科学数值、图注和页面证据。
---

# 学术 PPT 生成与编辑

Read the actual case and task before choosing the page order. Prioritize the requested deliverables and output filenames over example defaults. Preserve the requested language, audience, slide count and talk length. Write one supported takeaway per content slide and cite the exact source in its notes or evidence map. Do not copy illustrative findings or auto-generated scaffolding into a submission. Keep an editable checkpoint before rendering and leave time for a targeted correction.

Use examples/minimal_build_spec.json or examples/minimal_edit_plan.json for the exact schema before authoring. Preserve original slide IDs, chart workbooks and unrequested content. For a local change, list the allowed object IDs and compare the page diff afterward. Separate percentage points from relative percentage change. Keep error bars and report their meaning only when stated in the source.

原生图表修改按 `slide_id`、`target_shape_id`、系列及类别定位。在 `update_chart_data` 的 `updates` 中逐点列出 `series`、`category`、`expected_old_value`、`new_value`。同名项加零基 `series_index` 或 `point_index`，两种定位需指向同一对象。工作表含公式、旧值与图表不一致或数据范围含糊时，先回到数据源核实。不得清空或覆盖公式。每批修改失败时回退该批图表数值。重开文件复核源工作表和缓存。重绘柱形图的数值轴默认包括零。明确要求局部轴域时才设置 `preserve_axis_limits: true`，核查图上截断提示及误差线。

## Quick check after saving each revision

Run the command below after the build. Add `--pptx PATH` if there are multiple decks and `--pdf PATH` only when the Office export for this revision succeeded. Use the flags to check images and source claims, then correct the author plan. Rerun after editing. The report stays in the work directory. Diagnostic previews cannot verify Office playback.

```bash
python3 /skills/weekly-skill/scripts/page_review.py --out /app/output --work /app/work
```

## Scope & Boundaries

- **Core capabilities**:
  1. **Context-Frozen Role & Constraint Authority**: Resolves `starting_deck_pptx` vs `template_pptx`, `rebind_template_required`, `slide_count`, `duration_minutes`, `audience`, `language`, `raw_output_contract`, and working `office-renderer` / `pdf-render-tool` commands from `case.json`, `task.md`, and `environment/resources.yaml`.
  2. **Lossless Surgical Editing & OPC Template Rebinding**: Executes edits (`update_slide`, `update_chart_data`, `replace_figure`, `insert_figure`, `insert_slide`, `delete_slide`, `merge_slides`, `reorder_slides`) against original `slide_id` and `shape_id` addresses first, then performs relationship-aware OPC transplant into `template_pptx` preserving native charts + embedded `.xlsx` workbooks, SmartArt, nested group transforms, crop/rotation, merged tables, internal slide links, sections, custom shows, and notes graphics.
  3. **Claim- & Cell-Bound Scientific Verification**: Consumes `claim_ledger` / `evidence` locators (`paper.pdf#p2_b4`, `paper.pdf#Table_p3_1!B2`, `results.xlsx#Main!C4`) to verify variable identity, comparator direction, strict units (`%` vs `pp`), sheet- and metric-paired uncertainties, and `Decimal` named-operand deltas.
  4. **Positive Template Fit & Staged Native Render Verification**: Enforces distinct typed placeholders, measured wrapped text & merged-cell height fit, pre-render editable `.pptx` checkpointing, staged native PDF -> PNG export, and single-pass `output_contract` projection.
- **Out of scope**: Never fabricates unmeasured experimental values or digitizes curves by eye from raster bitmaps without raw tabular numbers; does not transplant VBA/ActiveX macros into macro-free `.pptx`.

---

## Harbor Execution Protocol (3 Executable Actions)

Inputs live under `/input` (`/input/case.json`, `/input/task.md`, papers, `.xlsx`/`.csv` tables, images, `template.pptx`, and/or `starting_deck.pptx`). Stage working files in `/app/work` and publish final deliverables + `/app/output/result.json` into `/app/output`.

```bash
export PYTHONDONTWRITEBYTECODE=1
SKILL_DIR="/skills/weekly-skill"
[ -d "$SKILL_DIR/scripts" ] || SKILL_DIR="$(pwd)"
mkdir -p /app/work /app/output
```

### Action 1: Prepare Frozen Context & Compact Inventory

Run `ppt_pipeline.py prepare` once to checkpoint `/app/output/result.json`, resolve asset roles & constraints into `/app/work/context.json`, ingest all papers, A1-indexed `.xlsx`/`.csv` worksheets, standalone images, and `.pptx` files into `/app/work/source_bundle.json`, and emit `/app/work/compact_inventory.json`:

```bash
python3 "$SKILL_DIR/scripts/ppt_pipeline.py" prepare \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output \
  --result /app/output/result.json
```

Read `/input/task.md`, `/app/work/context.json`, and `/app/work/compact_inventory.json` (do **not** dump the entire `source_bundle.json` into context):
- Check `mode` (`"build"` vs `"edit"`), `rebind_template_required`, `frozen_constraints` (`slide_count`, `duration_minutes`, `audience`, `language`), `tools` (`office-renderer`), and `raw_output_contract`.
- Query `/app/work/source_bundle.json` on demand via short Python snippets for specific PDF page blocks (`documents[*].pages[*].blocks`), structured PDF tables (`pdf_tables`), worksheet cells (`tables[*].sheets[*].rows`), or starting-deck selectors (`slide_id`, `shape_id`, `table_structures`, `charts`).

### Action 2: Author One Plan File & Run

Consult `$SKILL_DIR/references/narrative_archetypes.md`, `$SKILL_DIR/references/template_and_figure_rules.md`, and (for edits) `$SKILL_DIR/references/editing_and_diff_guide.md`. Write **one authoritative plan** at `/app/work/author_plan.json` (either a `slides` build spec or an `operations` surgical edit plan):

- **Narrative & Pacing**: Reserve case-mandated slide functions first, then assign roles strictly from evidence actually present (never pad with a fake ablation if the paper has none). Put essential condition (`n`, `L`), comparator, uncertainty (`±`), and source locator beside the visual; write oral `speaker_notes` that cue what to look at, explain the caveat, and transition to the next claim. Allocate positive `speaking_seconds` summing to `round(duration_minutes * 60)`.
- **Exact Claim & Visual Grounding**:
  - Bind every slide's scientific headline, body/table metrics, and notes numbers via `evidence` (and optional `claims` / `--claim-ledger`) to exact `source_file` + `locator` (`paper.pdf#p3`, `data.xlsx#Sheet1!B2:D6`), specifying `delta_operands` when presenting computed differences.
  - Use `"mode": "replot_from_data"` with `data_file` (`sheet_name`, `cell_range` for `.xlsx`) only for verified tabular numbers; use `"mode": "crop_pdf_figure"` (`pdf_path`, `page`, `caption_anchor` or `bbox_pt`) for architecture diagrams, multi-panel figures, and qualitative images.
- **Surgical Edit Selectors**: Target existing slides by `"slide_id"` (and newly inserted slides by `"slide_alias"`), target shapes/tables/charts by `"target_shape_id"`, specify `"secondary_objects_policy": "carry"` or `"drop_authorized"` on `merge_slides` when the secondary slide holds visuals/tables, and use `"op": "update_chart_data"` to keep native chart XML caches and embedded `.xlsx` workbooks synchronized.

Execute the unified runner (add `--require-native-render` whenever `context.json` `tools` includes `office-renderer`):

```bash
python3 "$SKILL_DIR/scripts/ppt_pipeline.py" run \
  --plan /app/work/author_plan.json \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output \
  --result /app/output/result.json \
  --require-native-render
```

*(Note: `run` saves the verified editable `.pptx` checkpoint and `/app/work/run_manifest.json` before rendering, applies lossless OPC template rebinding automatically when `rebind_template_required` is true, and stages outputs per revision. If a multi-round edit needs reversion, run `ppt_pipeline.py rollback --ledger /app/output/version_ledger.json --to-version v0 --output-pptx /app/output/presentation.pptx --work-dir /app/work --case /input/case.json --result /app/output/result.json`.)*

### Action 3: Review Contact Sheet & Finalize Contract

1. Inspect `/app/output/audit_report.json` (`passed: true`, `error_count == 0`, `native_office_render_verified: true`) and visually review `/app/output/previews/contact_sheet.png` once, opening full-size `/app/output/previews/slide_XX.png` (and `*_crop_context.png` overlays) for any flagged or evidence-critical slides.
2. If `audit_report.json` or visual review flags a specific overflow, crop clip, or claim mismatch, edit `/app/work/author_plan.json` at that exact slide/operation (preserving the frozen `slide_count`) and re-run Action 2.
3. Check `unresolved_required_fields` from the `run` output against `raw_output_contract` in `/app/work/context.json`. Only if custom contract paths remain unresolved, write `/app/work/final_patch.json` supplying those exact facts/pointers and finalize from the persisted run manifest:

```bash
python3 "$SKILL_DIR/scripts/contract_guard.py" finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/final_patch.json \
  --output-root /app/output \
  --strict-exit
```

Confirm `"active_blockers": []`, `"unresolved_required_fields": []`, and `"schema_errors": []` before concluding.
