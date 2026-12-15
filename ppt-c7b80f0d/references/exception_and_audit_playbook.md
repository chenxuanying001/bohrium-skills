# Technical Architecture: Master Binding, Cross-Package OPC Migration & 12-Check Audit (v3.0)

## 1. Master-Aware Placeholder Inheritance & Cross-Package OPC Migration

`template_and_deck_builder.py` separates **same-package adaptation** from **cross-package two-PPTX migration**:

1. **Master-Specific Theme & Placeholder Binding**:
   - Inspects every `slide_master` and `slide_layout` via `extract_theme_profile_for_master(slide.slide_layout.slide_master)` rather than assuming master `0`.
   - Resolves `(left, top, width, height)` in EMU (`1 inch = 914400 EMU`, `1 pt = 12700 EMU`) across `SlidePlaceholder -> LayoutPlaceholder -> SlideMasterPlaceholder` and writes all four coordinates atomically whenever splitting or resizing a placeholder.
   - Removes sample slides via `prs.part.drop_rel(sldId.rId)` + `_sldIdLst.remove(sldId)` and cleans stale `<p:sldRg>` / `<p:custShow>` / `<p:showPr>` references so presentation settings never point to deleted custom shows.
2. **Aspect-Preserving Cross-Package Migration & Target Identity (`source_shape_to_dest_map`)**:
   - Same-package `keep` (`preservation_mode = "same_package_readonly"`) leaves the slide and notes XML parts untouched.
   - Two-PPTX migration (`retemplate_starting_deck`) binds placeholders one-to-one by semantic role and capacity (preserving run-level bold/italic/size/color), clones non-placeholder shapes with a preallocated `slide_part_map` for internal slide hyperlinks (stripping links to unretained slides instead of recursively cloning dead slides/masters), checks destination part-name occupancy in `_mint_unique_part_uri`, rewrites all `r:*` relationship attributes, assigns collision-free `<p:cNvPr>` shape IDs, and records `source_shape_to_dest_map` (including grouped children) so `edit_in_place` hits the exact migrated object.
   - `<p:pic>` and `<p:grpSp>` transforms use uniform `min(sx, sy)` aspect-preserving scaling (preventing 4:3-to-16:9 horizontal stretching), while native tables scale `<a:gridCol>` widths and `<a:tr>` row heights alongside the graphic frame.

---

## 2. Positive Fit Checking Before Placement

- `choose_fitted_font_pt` returns `(best_pt, fits)` using resolved text-frame margins, paragraph spacing, and CJK/Latin glyph widths against role-specific floors (`>= 20 pt` title, `>= 14 pt` body, `>= 10.5 pt` caption).
- Callers check `fits` **before** placement: when a narrow box overflows at the readability floor, the builder upgrades to a higher-capacity compatible layout or applies an explicit author-traceable excerpt marker (`[Excerpt: R/T rows, C/K cols — full table in Table X]`) with content-weighted column widths and per-cell fit checks.

---

## 3. Summary of the 12 Automated Audit Checks (`render_and_audit.py`)

1. `pptx_roundtrip_and_xml_integrity`: Reopens saved `.pptx` and runs `verify_saved_pptx_integrity` (unique `<p:cNvPr>` shape IDs per slide, all `r:*` attributes bound in `.rels`, all internal slide links pointing to retained slides in `sldIdLst`).
2. `exact_slide_count_compliance`: Enforces frozen `exact_slide_count` or `[min_slides, max_slides]` (never treating advisory `suggested_slide_count` as a hard failure).
3. `master_and_layout_inheritance`: Confirms template dimensions, placeholder usage, and removal of template sample text.
4. `assertion_headline_check`: Flags empty or generic 1-word titles on content slides.
5. `density_font_floor_and_overflow`: Evaluates actual run font sizes and observed line/paragraph spacing for non-kept slides (`<= 4` top-level bullets, readability floors, `< 8%` mutual box overlap).
6. `figure_aspect_ratio_and_bounds`: Checks crop-adjusted image aspect-ratio distortion (`<= 2%`) and canvas bounds recursively (including `<p:grpSp>` children).
7. `schematic_vs_empirical_attribution`: Ensures `schematic_conceptual`, `prior_work_baseline`, and `setup_or_taxonomy` visuals are never badged or claimed as empirical measurement data.
8. `figure_table_id_existence`: Verifies every cited `Fig. X` / `Table Y` exists in `paper_evidence.json`.
9. `quantitative_number_and_unit_traceability`: Occurrence-level verification of slide prose, native table cells, AND cached native `Chart` series values against `(value_float, sign, exponent, unit, metric_name, condition_or_method, evidence_scope, doc_id)`.
10. `speaker_notes_completeness_and_non_redundancy`: Checks notes presence (`>= 25` chars), lexical `Jaccard < 0.45`, and zero verbatim bullet repetition on non-kept slides.
11. `evidence_map_completeness` & `font_portability_audit`: Verifies per-document page bounds (rejecting unknown `source_file` paths), `[80%, 115%]` speaking-time pacing against frozen `duration_minutes`, and run-level or master-inherited `<a:ea>` CJK font coverage.
12. `preview_artifacts_verified`: Combines interior non-blank raster verification with an independent native PDF text-span, coordinate, glyph/tofu, and banner-only blank-slide audit (`pass` / `fail` / `unavailable` / `not_run`), producing a numbered `overview_grid.png` and `previews/flagged_crops/`.
