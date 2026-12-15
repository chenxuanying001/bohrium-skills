---
name: sci-figure-bilingual-typesetter
description: "Precision scientific figure label correction, chemical/math symbol verification, strict English/Chinese/bilingual version control, anti-collision typography layout, and non-target graphic preservation Skill. Use whenever an Agent must fix typos/units/symbols on research figures (SVG, PNG, JPG, WEBP, PDF), render Chinese, English, or bilingual figure editions, or steer and audit image-generation models against a label correction table or bilingual glossary."
---

# Scientific Figure Text Correction & Bilingual Typesetter (`sci-figure-bilingual-typesetter`)

## 1. Purpose & Four Core Rubric Guarantees

Directly sending a scientific figure to an unguided image-generation prompt or ad-hoc script regularly mutates numbers and Greek/chemical symbols (`μm` → `um`, `Fe₂O₃` → `Fe2O3`, `ΔG°` → `dG`), drops scientific modifiers to fit tight boxes, translates an English-target figure into Chinese merely because the task prompt is written in Chinese, causes crowded/overlapping bilingual labels or unbalanced sibling font sizes (`字号失衡`), and drifts non-target curves, arrows, or colors.

This Skill combines an executable layout, rendering, and audit toolkit (`scripts/figure_typesetter.py` + `scripts/contract_guard.py`) with strict image-generation guidance rules enforcing all four G04 evaluation dimensions:

1. **Exact Text, Numbers, Units & Scientific Symbols (`文字、数字和符号准确`)**: Preserves 100% of authoritative characters, tolerances (`±`), exponents (`× 10⁻⁶`, `mol·L⁻¹·s⁻¹`), Greek symbols (`μ`, `Δ`, `α`, `Ω`), subscripts (`CO₂`, `Fe₂O₃`, `H₂O₂`), temperatures (`°C`), and statistical bounds (`p < 0.01`). **Never abbreviates or drops scientific modifiers to shorten text.**
2. **Strict Language Version Lock (`语言版本严格合规`)**: Enforces `"en"` (English-only), `"zh"` (Chinese-only), or `"bilingual"` (Chinese + English) strictly per case specification, outputting **only** the requested language version. Built-in negation-masked resolution prevents the **Chinese-prompt trap** (never turning an English-target figure into Chinese just because instructions are written in Chinese or a reference bilingual glossary is attached).
3. **Legible Anti-Collision Typography (`文字排版清楚易读`)**: Keeps atomic scientific expressions (`24.5 ± 0.8 mg·L⁻¹`, `p < 0.01`, `Fe₂O₃/CNT`) unbroken across line wraps, harmonizes font sizes within functional groups (`max/min <= 1.15`) to avoid unbalanced font sizes (`字号失衡`), centers/pads labels inside enclosing flowchart containers, and repels curves/arrows/sibling labels (`max_pairwise_iou == 0.0`) while maintaining Voronoi anchor ownership so pointer/callout relationships never flip.
4. **Non-Target Graphic Invariance (`不该改的图形和关系保持原样`)**:
   - **Vector SVG**: Surgically edits only matched `<text>`/`<tspan>` nodes (inverting ancestor `<g transform>` matrices) so 100% of non-text `<path>`, `<rect>`, `<circle>`, `<line>`, `<polygon>`, `<marker>`, and color attributes remain byte-identical.
   - **Raster PNG/JPG/WEBP & PDF**: Protects border-crossing structural lines/box walls during connected-component glyph erasure, reconstructs shaded container backgrounds via harmonic boundary diffusion, renders crisp per-glyph CJK+Latin+Math FreeType typography, and provides `composite-guard` to restore 100% of non-target pixels outside edited text masks whenever an external image-generation model is invoked.

---

## 2. Locate the Installed Skill Root

In Harbor evaluation containers, this Skill is mounted at `/skills/weekly-skill`. Always resolve `SKILL_ROOT` first:

```bash
for d in /skills/weekly-skill /app/submission ./p2_submissions/challenge-f2630d48 .; do
  if [ -f "$d/scripts/figure_typesetter.py" ]; then SKILL_ROOT="$d"; break; fi
done
echo "Using SKILL_ROOT=$SKILL_ROOT"
```

---

## 3. Standard Harbor Execution Workflow (Budget-Safe: <= 8 Tool Calls, < 900s)

> **Budget & Checkpoint Rule**: Under Harbor's 64-request / 900-second budget, run Step 1 immediately on turn 1. It writes an atomic partial `/app/output/result.json` checkpoint in `< 30 ms`, solves the full obstacle-aware typography plan, generates the updated target-language figure and `label_check_report.{json,md}`, and prepares `image_gen_prompt.txt` in `< 2 seconds`.

### Step 1 — Immediate Checkpoint + Deterministic Layout, Rendering & Blueprint (1 Command)

```bash
python3 "$SKILL_ROOT/scripts/figure_typesetter.py" run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

*(For standalone tasks without `case.json`, run: `python3 "$SKILL_ROOT/scripts/figure_typesetter.py" standalone --image <fig> --spec <labels.json_or_csv> --lang <en|zh|bilingual> --output <out_dir>`.)*

Step 1 produces:
- `/app/output/<updated_figure>`: The updated figure in the **exact single requested language version** (`en`, `zh`, or `bilingual`).
- `/app/output/label_check_report.json` & `/app/output/label_check_report.md`: Item-by-item verification table (`original_text`, `expected_text`, `actual_rendered_text`, `language_mode`, `bbox`, `font_size`, `overlap_check_pass`, `non_target_graphic_preserved`).
- `/app/output/result.json`: Schema-validated Harbor result payload preserving `case_id` and all `output_contract` fields (including `additionalProperties: false` closed schemas and custom enums).
- `/app/work/layout_plan.json`, `/app/work/image_gen_prompt.txt`, & `/app/work/annotated_source_guide.png`: Pre-computed coordinates, line breaks, and region-locked prompt blueprint for steering external image-generation tools.

### Step 2 — Inspect Case Requirements, `environment/resources.yaml` & Visual Output

1. Read `/input/case.json`, `/input/task.md` (if present), and `environment/resources.yaml` (if present) to verify:
   - Exact target language requirement (`en` vs `zh` vs `bilingual`) and any custom `output_contract` fields or specific output filenames.
   - Whether `environment/resources.yaml` or the Harness runtime exposes a mandatory image-generation / image-editing tool for raster scenes.
2. Inspect `/app/output/label_check_report.md` and visually inspect the rendered output figure (plus `/app/work/annotated_source_guide.png` if multimodal viewing is available). Confirm:
   - `all_text_and_symbols_accurate: true` (every Greek letter, subscript/superscript, number, sign, and scientific modifier matches the authoritative table verbatim).
   - `language_version_compliant: true` (zero unsolicited Chinese characters in `en` mode; no unrequested extra language image files in `/app/output/`).
   - `all_labels_overlap_free: true` (`max_pairwise_label_iou == 0.0`) and no label occludes curves, arrowheads, or box borders.

### Step 3 — Image-Generation Model Workflow + Mandatory `composite-guard`

Whenever the Harness environment or `environment/resources.yaml` provides an image-generation / image-editing model tool for raster figures:

1. Pass the source image together with the pre-computed region-locked prompt in `/app/work/image_gen_prompt.txt` (never write a vague free-form prompt; always supply the exact verbatim strings, pre-solved line breaks, harmonized font hierarchy, and target language lock).
2. Save the model's candidate output to `/app/work/raw_image_gen_candidate.png`, then **immediately enforce 100% non-target pixel invariance** via `composite-guard`:

```bash
python3 "$SKILL_ROOT/scripts/figure_typesetter.py" composite-guard \
  --source <path_to_source_raster> \
  --candidate /app/work/raw_image_gen_candidate.png \
  --plan /app/work/layout_plan.json \
  --out /app/work/guarded_candidate.png
```

3. Visually audit `/app/work/guarded_candidate.png` against the deterministic FreeType render in `/app/output/`:
   - Promote `guarded_candidate.png` over the target `/app/output/` image path **only** if every scientific symbol (`μ`, `Δ`, `±`, `Fe₂O₃`, `10⁻⁶`), digit, space, and CJK stroke is 100% accurate and sharper on complex photo/textured backgrounds; otherwise retain the deterministic FreeType render so zero scientific symbol corruption ever enters `/app/output/`.

### Step 4 — Patch Custom Contract Fields (If Needed) & Finalize `result.json`

If `case.json`'s `output_contract` contains bespoke prose/nested answer fields beyond standard image/report metadata, write them into `/app/work/agent_patch.json` and run:

```bash
python3 "$SKILL_ROOT/scripts/contract_guard.py" finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output
```

Confirm that the `finalize` command stdout reports `"unresolved_required_fields": []`, then read back `/app/output/result.json` once to verify completeness and check that `/app/output/` contains only the requested target-language deliverables.

---

## 4. Non-Negotiable Scientific & Typography Guardrails

1. **Zero Modifier Dropping (`严禁删减科学限定语`)**: Never delete parenthetical conditions `(p < 0.01)`, `(AM 1.5G)`, material qualifiers `N-doped`, or units `mol·L⁻¹·s⁻¹` to make a long label shorter. Always accommodate length via semantic multi-line wrapping, harmonized font step-down (within legible bounds `>= 7–8 px`), and obstacle-free spatial nudging.
2. **Chinese-Prompt Trap Immunity (`严防中文提问误转中文图`)**: Chinese instructions asking to fix English typos/symbols (even when accompanied by a reference bilingual glossary) MUST remain `"en"` unless Chinese or bilingual output is explicitly requested.
3. **Single Language Version Output (`仅输出要求版本`)**: Do not generate unrequested extra language editions in `/app/output/`.
4. **Honest Reporting**: If a source figure is missing, corrupted, or lacks target match coordinates, record exact diagnostics in `uncertainty` and keep `status` honest (`partial` / `unverifiable`) — never fabricate verification results.

---

## 5. Bundled References & Self-Verification

- Scientific symbol rules, line-wrap grammar & image-gen prompt engineering: `references/typography_and_image_gen_playbook.md`
- Harbor `output_contract` schema variants & fallback matrix: `references/runtime_contract_and_fallbacks.md`
- Minimal synthetic case walkthrough: `examples/minimal_case_example.json` & `examples/minimal_output_walkthrough.md`
- Compliance & 5-case regression self-test: `python3 -B "$SKILL_ROOT/scripts/package_audit.py"` and `python3 -B "$SKILL_ROOT/scripts/self_benchmark.py"`
