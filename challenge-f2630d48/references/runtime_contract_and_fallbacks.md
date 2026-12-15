# Harbor Runtime Contract Variations & Fallback Matrix

## 1. Harbor Container Paths & Budget Invariants

| Resource | Path / Limit | Handling in `sci-figure-bilingual-typesetter` |
|---|---|---|
| Skill Mount | `/skills/weekly-skill` (or `/app/submission`) | Resolved dynamically via `SKILL_ROOT` probe loop. |
| Case Input | `/input/case.json` + `/input/task.md` | Parsed by `inspect_case_contract()`; auxiliary CSV/JSON/YAML tables auto-discovered. |
| Environment Manifest | `environment/resources.yaml` | Parsed by `load_resources_manifest()` for bundled figures, fonts (`.ttf`/`.ttc`/`.otf`), and image tools. |
| Working Scratch | `/app/work` | Stores `layout_plan.json`, `image_gen_prompt.txt`, `annotated_source_guide.png`, and `auto_patch.json`. |
| Final Deliverables | `/app/output` | Updated target-language figure, `label_check_report.json`, `label_check_report.md`, and `result.json`. |
| Execution Budget | 64 requests / 900s / 16384 tokens | Step 1 completes checkpoint + deterministic layout + rendering + reports in `< 2 seconds` (`1` tool call). |

---

## 2. `output_contract` Schema Compatibility

`scripts/contract_guard.py` and `auto_build_contract_patch()` automatically adapt to all Harbor `output_contract` formats:

1. **Closed JSON Schema (`additionalProperties: false`)**:
   - Strips any undeclared top-level or nested keys recursively via `sanitize_against_schema()`.
   - Maps `status` and language version values to exact declared `enum` literals (e.g., `"completed"` vs `"success"`, `"English"` / `"英文"` vs `"en"`).
2. **Field Descriptor List (`{"fields": [{"name": ..., "type": ...}]}`)**:
   - Populates every required field by semantic role and declared JSON type (`string` path vs `array` of items vs `object` report).
3. **Field Map / Key List / Unspecified**:
   - Emits canonical `case_id`, `status`, `updated_image`, `output_images`, `language_mode`, `label_check_report_path`, `label_check_report`, `summary`, `sources`, `uncertainty`, and `change_records`.

---

## 3. Anomaly & Edge-Case Disposal Rules

| Anomaly | Detection | Deterministic Disposal |
|---|---|---|
| Missing or unreadable source figure | `discover_source_figure()` returns `None` | Preserves `case_id`, sets `status` to `"unverifiable"` / `"partial"`, records `missing_source_figure` in `uncertainty`. |
| Loose input `bbox` touching box border or axis line | 8-connected component spans ROI opposite walls | Marks border-crossing line as `protected_graphic_stroke` (never erased; added to obstacle map). |
| Missing Unicode sub/superscript in system fonts | `FontStack.resolve_char()` checks `TTFont` `cmap` | Decomposes `₀-₉` / `⁰-⁹` / `⁺⁻` into `0.72×` base glyphs with exact `+0.22 em` / `-0.34 em` baseline shift. |
| Ancestor `<g transform="translate/scale/matrix">` in SVG | Cumulative CTM tracked during XML walk | Applies analytical inverse affine matrix `M⁻¹` when writing updated `<text>` and `<tspan>` coordinates. |
| External image-gen model shifts background/curves | Pixel diff outside dilated edit boxes `> 0` | `composite-guard` restores 100% of original source pixels outside target edit masks. |
