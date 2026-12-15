---
name: academic-ppt-template-adapter
description: 将论文或现有演示稿迁移到指定 PowerPoint 模板，保留母版继承关系和可编辑对象，逐页核查内容、图表、数值、讲稿与渲染。
---

# 学术 PPT 模板与格式适配

Read the actual case and task before choosing the page order. Prioritize the requested deliverables and output filenames over example defaults. Preserve the requested language, audience, slide count and talk length. Write one supported takeaway per content slide and cite the exact source in its notes or evidence map. Do not copy illustrative findings or auto-generated scaffolding into a submission. Keep an editable checkpoint before rendering and leave time for a targeted correction.

When migrating, retain source master-independent objects and design the target placeholder assignment for the densest page first. Use source_slide_number for an original identity, slide_number for the current position. After a split, address the desired half by current position. Do not combine slides and slide_edits. Check the actual source and target side by side, including the last page and any layout changes. Cite the original figure number and preserve its caption qualifiers.

## Quick check after saving each revision

Run the command below after the build. Add `--pptx PATH` if there are multiple decks and `--pdf PATH` only when the Office export for this revision succeeded. Use the flags to check images and source claims, then correct the author plan. Rerun after editing. The report stays in the work directory. Diagnostic previews cannot verify Office playback.

```bash
python3 /skills/weekly-skill/scripts/page_review.py --out /app/output --work /app/work
```



Use this Skill whenever a task requires migrating/reformatting an existing draft `.pptx` onto a target institutional or conference `.pptx` template, OR converting a scientific paper (`.pdf` / `.md` / `.tex` / `.txt` + figures/tables) into a template-compliant `.pptx` presentation with traceable page-level evidence mappings and rendered `.pdf`/`.png` previews.

---

## 1. Non-Negotiable Ground Rules

1. **Read Primary Inputs First & Lock Role Bindings**: Always read `/input/case.json`, `task.md`, and `environment/resources.yaml` first. Confirm which `.pptx` is `target_template_pptx` and which (if any) is `starting_deck_pptx`—passing explicit `--template <path>` and `--starting-deck <path>` flags whenever multiple `.pptx` files exist. Confirm fixed `audience`, `duration_minutes`, and `exact_slides` / `[min_slides, max_slides]`. Never invent scientific numbers, units, comparators, $p$-values, or software render states.
2. **Early Atomic Checkpoint & Immutable Edit Separation**: Run `ppt_toolkit.py inspect` on Turn 1 to initialize `/app/output/result.json` with exact `case_id` type and schema-valid defaults. `inspect` writes immutable `/app/work/source_index.json` and `/app/work/draft_slide_plan.json`, and **NEVER overwrites `/app/work/edits.json`**.
3. **Compact Source-Backed Scientific Authoring (`/app/work/edits.json`, `"reviewed_by_agent": true`)**: Never submit unreviewed auto-drafts and never hand-edit 500-line raw plan files when compact `/app/work/edits.json` suffices. Author `/app/work/edits.json` referencing stable IDs from `/app/work/source_index.json` (`P_...`, `FIG_...`, `TBL_...`, `SRC_S*_SHP*`), which validates every quantitative token and layout partname with JSON-pointer diagnostics.
4. **Lossless OPC Migration & Multi-Master Geometry Across All `1..N` Slides**:
   - When migrating `starting_deck.pptx`, preserve its slide count by default unless `case.json`/`task.md` explicitly specifies a different count. Preserve **100%** of native charts (XY scatter, combo + secondary axes, error bars, blank-vs-zero semantics, embedded `.xlsx` workbooks), nested groups + linked connectors, SmartArt/OLE parts, merged tables (`>= 12 pt`), cropped/rotated/`svgBlip` images, rich-text superscripts/subscripts/hyperlinks, non-cover subtitles, comparators/caveats, and original author speaker notes.
   - Select layouts unambiguously by `target_layout_partname` across multi-master light/dark templates (even when layouts share duplicate names), clear 2D banner/sidebar logo obstacles, scrub inherited demo textboxes, and keep live `<a:fld type="slidenum">` fields across slides `2..N`.
5. **Visual Contact-Sheet Inspection & Protected Contract Status**: After `build`, inspect `/app/output/conformance_report.json`, `/app/output/previews/contact_sheet.png`, and any `/app/output/previews/flagged_crops/*.png` (plus individual `slide_NN.png` for dense charts/tables) before finalizing.

---

## 2. Streamlined 4-Step Execution Workflow (Target: 4–7 Turns)

Resolve `SKILL_DIR` once (`/skills/weekly-skill` in Harbor, or package root locally):

```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/ppt_toolkit.py" ] || SKILL_DIR="$(pwd)"
```

### Step 1: Early Checkpoint, Role Binding & Paged Source Index (Turn 1)

Run `inspect` (include `--template` and `--starting-deck` whenever multiple `.pptx` inputs exist; overrides are persisted in `/app/work/role_overrides.json` for subsequent commands):

```bash
python3 "$SKILL_DIR/scripts/ppt_toolkit.py" inspect \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output
```

Read these compact summaries produced by `inspect`:
- `/app/work/inspection_bundle.json`: Resolved input roles, frozen constraints (`duration_seconds`, `exact_slides` / `min_slides` / `max_slides`), `template_summary.layouts` (with `layout_partname` and `is_dark_layout`), `hybrid_discrepancies` (draft-vs-paper numeric mismatches), and `required_contract_keys`.
- `/app/work/source_index.json`: Paged `paper_paragraphs` (`P_...` with `quant_tokens`), spatially caption-fenced `paper_figures` (`FIG_...`), verified `paper_tables` (`TBL_...` headers & rows), and `starting_deck_objects` (`SRC_S*_SHP*`).

---

### Step 2: Author Compact `/app/work/edits.json` (Turns 2–3)

Read the relevant paper sections / `starting_deck_profile.json` and write `/app/work/edits.json` with `"reviewed_by_agent": true`:

#### Mode A — Migrating an Existing `starting_deck.pptx` (`slide_edits` Delta)
Keep all `SRC_S*_SHP*` native objects intact while upgrading titles, selecting specific light/dark `target_layout_partname`s, or reconciling `hybrid_discrepancies` against the source paper:

```json
{
  "reviewed_by_agent": true,
  "slide_edits": [
    {
      "source_slide_number": 2,
      "target_layout_partname": "/ppt/slideLayouts/slideLayout2.xml",
      "title": "Dual-Site Catalyst Reaches Verified 91.5% Retention Over 500 Cycles",
      "bullets": [
        "Across 500 cycles at 25.0 °C, capacity retention reached 91.5% vs 61.5% unmodified baseline (see Figure 1)."
      ],
      "evidence_ids": ["P_paper_p4_b2"]
    }
  ]
}
```
*(Supported `"operation"` values on a `slide_edits` item when count adjustment is required: `"split"` partitions bullets/objects cleanly into `(1/2)` & `(2/2)` with zero duplication; `"merge_into_prev"` merges losslessly with zero object deletion.)*

#### Mode B — Authoring from a Research Paper (`slides` + `evidence_ids`)
Structure a complete scientific arc (`cover -> problem -> method -> results (1–4 slides) -> limitations -> conclusion`) matching fixed `audience`, `duration_minutes`, and `exact_slides` / `[min_slides, max_slides]`:

```json
{
  "reviewed_by_agent": true,
  "slides": [
    {
      "section_role": "cover",
      "title": "Sub-Millisecond Silicon Photonic Phase Arrays",
      "subtitle": "H. Zhou, R. Patel • CLEO Committee | 7.5 min",
      "evidence_ids": ["P_paper_p1_b1"],
      "bullets": [],
      "speaker_notes": "Frame the 64-channel beam-steering bottleneck and preview our 3 empirical benchmarks."
    },
    {
      "section_role": "results",
      "title": "Deep-Trench Pre-Emphasis Cuts Settling Time 14x to 6.4 µs",
      "evidence_ids": ["P_paper_p2_b3", "FIG_paper_p2_fig1", "TBL_paper_p3_t1"],
      "bullets": [
        "2.4 V feedforward pulses lock phase in 6.4 µs vs 92.0 µs unclad TiN baseline (p < 0.001, see Figure 1 and Table 1)."
      ],
      "speaker_notes": "Point out the overshoot-free knee on Figure 1's horizontal µs axis and compare columns 2–3 in Table 1."
    }
  ]
}
```

---

### Step 3: Staged Atomic `.pptx` Build, Office Render & 7-Gate Audit (Turn 4)

```bash
python3 "$SKILL_DIR/scripts/ppt_toolkit.py" build \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output \
  --edits /app/work/edits.json \
  --pptx-name presentation_adapted.pptx
```

`build` compiles `/app/work/edits.json` onto `draft_slide_plan.json` (preserving `edits.json` across any number of rebuilds), stages outputs in `/app/work/staging_gen_NNN/`, invokes runtime `office-renderer` (`soffice --headless` + `PyMuPDF`) to render `presentation_adapted.pdf`, `previews/slide_01.png..slide_NN.png`, `previews/contact_sheet.png`, and `previews/flagged_crops/`, runs all 7 conformance gates against `target_template_pptx`, promotes coherent artifacts atomically into `/app/output/`, and validates `/app/output/result.json` against the full Draft-7 JSON Schema.

---

### Step 4: Visual Contact-Sheet Review, Targeted Repair & `finalize` (Turns 5–6)

1. Check `/app/output/conformance_report.json` (`overall_passed: true`, `gates_passed: 7`, `dropped_quantitative_tokens: []`, `source_object_accounting.passed: true`) AND visually inspect `/app/output/previews/contact_sheet.png` (plus any `/app/output/previews/flagged_crops/*.png` and full-res `slide_NN.png` on chart/table slides) for:
   - Master branding, sidebar/header/footer obstacle clearance, and non-overlapping page numbers;
   - Legible stepped typography (`Body >= 14 pt`, `Table >= 12 pt`, `Caption/Footer >= 10.5 pt`) and WCAG contrast (`>= 4.5:1` body/subtitles, `>= 3.0:1` large titles) on both light and dark layouts;
   - Intact chart axes/legends/error bars, unclipped bottom table rows, and exact `Figure N` / `Table N` labels.
2. If any slide needs repair, update only that entry in `/app/work/edits.json` (e.g., tightening verbose bullet wording while keeping 100% of numbers/comparators, `"operation": "split"`, or switching `target_layout_partname`) and re-run `build`.
3. When `/input/case.json` defines extra custom `output_contract` fields, merge `/app/work/agent_patch.json` via `finalize` (which enforces full JSON Schema validation and protects audited status ceilings):

```bash
python3 "$SKILL_DIR/scripts/ppt_toolkit.py" finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output
```

---

## 3. Exception & Edge-Case Playbook

| Scenario | Deterministic Handling & Honest Disclosure |
| :--- | :--- |
| **Multiple `.pptx` inputs or explicit CLI flags** | Validates explicit `--template` / `--starting-deck` paths up front (failing loudly on nonexistent paths), persists overrides in `role_overrides.json`, and ignores output hints (`/app/output/*`). |
| **Native XY/combo charts, nested groups, SmartArt & vector SVG** | Transitive OPC part-graph cloning remaps fresh `/ppt/charts/*`, `/ppt/embeddings/*.xlsx`, `/ppt/diagrams/*`, `/ppt/media/*.svg` URIs and `rId`s losslessly across `4:3 -> 16:9` templates. |
| **Multi-master light/dark templates & sidebar logos** | Resolves `<p:clrMapOvr>` effective background/text WCAG contrast per layout, selects by `layout_partname`, clears 2D sidebar/banner obstacles, de-collides centered slide numbers vs footers, and scrubs inherited demo textboxes. |
| **Missing fonts or missing `office-renderer`** | Probes `fc-list` and `environment/resources.yaml`; records font substitutions and distinguishes `real_office_render_verified: true` (`soffice`) from `diagnostic_preview_only: true` honestly in `uncertainty`. |

Further specifications: `references/layout_typography_spec.md`, `references/evidence_and_audit_rubric.md`, `examples/compact_edits_example.json`, and `examples/example_walkthrough.md`.
