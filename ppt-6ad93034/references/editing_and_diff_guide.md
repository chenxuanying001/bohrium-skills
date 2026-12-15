# Surgical In-Place PPTX Editing, OPC Template Rebinding & Rollback Guide

When `/input` provides an existing `starting_deck.pptx`, use `ppt_pipeline.py run` (with an `operations` plan) or `ppt_pipeline.py edit` rather than regenerating a deck from scratch. All operations execute against the original `slide_id` and `shape_id` addresses **first**, followed by lossless relationship-aware OPC template transplantation when `rebind_template_required` (or `--template`) is active.

---

## 1. `edit_plan.json` Schema & Supported Operations

```json
{
  "version_tag": "v1",
  "target_slide_count": 6,
  "duration_minutes": 8,
  "audience": "grant_review",
  "language": "zh",
  "summary_rationale": "Compress 7-slide group meeting deck into 6-slide grant review deck, update chart & fix rounded metrics.",
  "operations": [
    {
      "op": "merge_slides",
      "primary_slide_id": 257,
      "secondary_slide_id": 258,
      "secondary_objects_policy": "carry",
      "title": "Merged Assertion-Evidence Headline",
      "bullets": ["**Point 1**: Verbatim metric", "**Point 2**: Verbatim baseline"],
      "speaker_notes": "Spoken transition explaining merged context.",
      "evidence": [{"claim_id": "C02", "source_file": "paper.pdf", "locator": "p1_b2"}],
      "rationale": "Combine setup and problem slides while carrying secondary table."
    },
    {
      "op": "update_slide",
      "slide_id": 260,
      "target_shape_id": 4,
      "text_replacements": {"约 91%": "91.4 ± 0.3%"},
      "expected_match_counts": {"约 91%": 1},
      "table_updates": [{"row": 1, "col": 2, "expected_old_value": "91%", "value": "91.4%"}],
      "rationale": "Fix impression-rounded percentage against Table 1."
    },
    {
      "op": "update_chart_data",
      "slide_id": 261,
      "target_shape_id": 7,
      "series": "BlockSparse-Ours",
      "category": "L=4096",
      "expected_old_value": 91.0,
      "new_value": 91.4,
      "rationale": "Synchronize native chart XML cache and embedded .xlsx workbook to verbatim 91.4."
    },
    {
      "op": "insert_slide",
      "position": 5,
      "slide_alias": "new_boundary_slide",
      "strict_layout": true,
      "layout": "Title and Content",
      "slide": {
        "narrative_role": "limitations_and_conclusion",
        "title": "Boundary condition: L < 512 incurs 0.18 ms dispatch overhead",
        "bullets": ["**Regime**: Dense fallback below **L = 512**"],
        "speaker_notes": "State clearly where sparse routing stops paying off.",
        "evidence": [{"claim_id": "C06", "source_file": "paper.pdf", "locator": "p3"}]
      },
      "rationale": "Add explicit boundary slide with monotonic slide_id above deck high-water mark."
    },
    {
      "op": "replace_figure",
      "slide_id": 259,
      "target_shape_id": 9,
      "figure": {
        "figure_id": "fig_ablation_v1",
        "mode": "replot_from_data",
        "chart_type": "horizontal_bar",
        "data_file": "results.xlsx",
        "sheet_name": "Ablation",
        "cell_range": "A1:B5",
        "x_col": "Variant",
        "y_cols": ["Accuracy"],
        "title": "Ablation Accuracy (%)",
        "source_citation": "results.xlsx#Ablation!A1:B5"
      },
      "rationale": "Replace outdated visual by explicit target_shape_id."
    },
    {
      "op": "reorder_slides",
      "new_order_slide_ids": [256, 257, 260, 259, "new_boundary_slide", 261],
      "rationale": "Lead with headline gain for grant review."
    }
  ]
}
```

---

## 2. Native Object & Identity Guarantees

- **Original-ID Execution + High-Water Allocator**: Edits run against `input_pptx` before template rebinding; `insert_slide` assigns `<p:sldId>` strictly greater than every original or deleted slide ID in the session so delete + insert is never misclassified as modify.
- **Break/Field-Safe Single-Pass Replacements**: `<a:br>` soft breaks and `<a:fld>` fields act as hard segment boundaries (`"9" + <a:br/> + "1"` never matches `"91"`), preserving neighboring `<a:rPr>` superscripts, hyperlinks, and fields. Zero-match keys fail fast unless `allow_zero_matches: true`.
- **Protected Tables & Secondary Merge Objects**: `replace_figure` never deletes a native table unless `allow_replace_table: true` is set and requires an explicit selector when multiple content pictures exist. `merge_slides` requires `secondary_objects_policy` (`"carry"` or `"drop_authorized"`) whenever the secondary slide holds tables, charts, SmartArt, pictures, or groups.
- **Lossless OPC Template Rebinding**: `opc_transplant_to_template` transplants `<p:cSld>` XML, recursively clones charts + `.xlsx` workbooks, SmartArt `diagrams/*`, images, and notes graphics, remaps internal slide hyperlinks, and adapts placeholder `idx`s (materializing geometry if a target layout omits a slot).

---

## 3. Deep Structural Diff & Synchronized Rollback

- `slide_diff_report.json` & `.md`: Compares shape XML hashes, rotations, crops, table merge spans, chart series + workbook SHA-256, SmartArt parts, internal slide links, and notes graphics, reporting `target_template_conformance` separately from `starting_deck_master_drift`.
- Synchronized rollback (`ppt_pipeline.py rollback`): Restores the snapshot `.pptx`, restores or removes stale `slide_evidence_map.json` / `slide_diff_report.*` (e.g., rolling back to `v0` without an evidence map), re-renders clean previews, re-audits with frozen constraints, and updates `result.json`.
