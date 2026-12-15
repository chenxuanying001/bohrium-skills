---
name: paper-to-academic-slides
description: 将 PDF、LaTeX、Markdown 或 DOCX 论文整理为可编辑学术报告。按指定听众、模板、时长和页数组织主张与证据，提供分时讲稿和逐页核对记录。
---

# 论文转学术 PPT

Read the actual case and task before choosing the page order. Prioritize the requested deliverables and output filenames over example defaults. Preserve the requested language, audience, slide count and talk length. Write one supported takeaway per content slide and cite the exact source in its notes or evidence map. Do not copy illustrative findings or auto-generated scaffolding into a submission. Keep an editable checkpoint before rendering and leave time for a targeted correction.

The extracted draft is a reading aid. Rewrite each heading as the actual finding in the requested language. Replace generic cues with an oral explanation and one comparison or caveat per result. Match each number with its method, cohort, unit, uncertainty, and comparator in the cited sentence. Check the full paragraph including wrapped lines. Do not infer causation or invent ablations; use assumptions or an alternative explanation if justified by the paper.

## Quick check after saving each revision

Run the command below after the build. Add `--pptx PATH` if there are multiple decks and `--pdf PATH` only when the Office export for this revision succeeded. Use the flags to check images and source claims, then correct the author plan. Rerun after editing. The report stays in the work directory. Diagnostic previews cannot verify Office playback.

```bash
python3 /skills/weekly-skill/scripts/page_review.py --out /app/output --work /app/work
```



## Purpose & Scope

This Skill compiles research papers (and optional editable `.pptx` templates or starting `.pptx` decks) into an editable `.pptx` presentation, a post-save slide-to-paper evidence map (`slide_evidence_map.json` / `.md`), rendered `.pdf` / `.png` previews with a numbered contact sheet, and a schema-validated `/app/output/result.json`.

**Out of scope:**
- Inventing unmeasured experimental metrics or claiming schematic diagrams / cited prior-work baselines as this paper's empirical proof.
- Bypassing password-locked PDFs (record `encrypted_pdf_unreadable` in `uncertainty` and report `unverifiable`).
- Disguising diagnostic geometry previews (`geometry_preview_<stem>.pdf`) as native LibreOffice renders (`<stem>.pdf`).

---

## Normal-Path 4-Action Workflow

Resolve `SKILL_DIR` once:

```bash
SKILL_DIR="/skills/weekly-skill"
[ -f "$SKILL_DIR/scripts/ppt_toolkit.py" ] || SKILL_DIR="$(pwd)"
```

### Action 1 — Inspect Once

Read `/input/case.json` and `/input/task.md` (if present), then run discovery, extraction, and PPTX inspection once:

```bash
python3 "$SKILL_DIR/scripts/ppt_toolkit.py" extract-and-inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

Review `/app/work/task_summary.json` first:
- Confirm `task_mode` (`from_scratch`, `build_from_template`, `adapt_starting_deck`, or `retemplate_starting_deck`), `frozen_constraints` (`exact_slide_count`, `min_slides`/`max_slides`, `duration_minutes`, `audience`, `language`) versus advisory `suggested_slide_count`, `document_catalog` (`doc_01`, `doc_02`, ...), `colliding_visual_ids`, `template_capacity_summary`, and `starting_deck_summary`.
- If `blocking_discovery_issues` or `material_role_conflicts` flags an unresolved role ambiguity (such as two unlabeled `.pptx` files), write `/app/work/discovery_override.json` (`{"template_pptx": "...", "starting_deck_pptx": "..."}`) and re-run `extract-and-inspect`. (`draft_deck_spec.json` is create-once and will not overwrite authored plans.)
- Query specific visual captions, sections, or occurrence-level numbers (`value_float`, `sign`, `exponent`, `unit`, `metric_name`, `condition_or_method`, `evidence_scope`) on demand instead of dumping the full evidence bundle:

```bash
python3 "$SKILL_DIR/scripts/ppt_toolkit.py" query-evidence \
  --work /app/work \
  --visual-id "Fig. 2"
```

---

### Action 2 — Author One Concise Plan (`/app/work/deck_spec.json`)

Author `/app/work/deck_spec.json` (schema in `references/deck_spec_schema.json`). `slide_number`, `target_slide_count`, and deterministic integer `allocated_seconds` summing to `round(duration_minutes * 60)` are derived automatically when omitted and validated strictly when supplied.

Follow these **5 Authoring Rules**:
1. **Fixed Budget & Reserved Narrative Slots**:
   - Match frozen `exact_slide_count` (or `[min_slides, max_slides]`). Reserve distinct slots for **problem/gap, core mechanism, strongest empirical result, and supported scope/limitations**—even in a 4-slide short talk, never evict the primary empirical result.
2. **Assertion-Evidence Headlines & Positive Fit**:
   - Every content slide (`slide >= 2`) uses a claim-driven `assertion_title` stating the supported conclusion (never bare labels like `"Results"` or `"方法"`), paired with `<= 4` concise bullets (`<= 28` CJK chars or `<= 18` English words each, preserving negative signs such as `-12 ms` and uncertainty intervals `±`).
   - Give primary empirical results a figure-dominant or balanced visual layout with an explicit condition/unit caption; reserve two-column text layouts for genuine comparisons or mechanism steps.
3. **Document-Scoped Visual & Quantitative Attribution**:
   - Bind visuals by `doc_XX::Fig. Y` whenever `colliding_visual_ids` is non-empty (or `Fig. Y` in single-paper tasks).
   - Keep `schematic_conceptual` (architecture/mechanism diagrams), `experimental_data` (this paper's measured plots/tables), `mixed_comparison` (tables comparing prior baselines and this paper), `prior_work_baseline` (external literature), `setup_or_taxonomy` (hyperparameter/configuration tables), and `unverified` strictly distinct. Visually inspect any `unverified` crop under `/app/work/extracted_assets/` before classifying it.
   - Cite quantitative values with their exact source unit, metric, condition, and `own_empirical` vs `prior_work_baseline` scope.
4. **Starting-Deck & Cross-Template Operations (`keep` / `edit_in_place` / `add`)**:
   - `"operation": "keep"` + `"source_slide_number": k`: retains slide `k` and its notes intact (read-only in same-package adaptation; aspect-preserving OPC part-graph migration of charts + `.xlsx`, `<p:grpSp>` groups, merged tables, and internal slide links in two-PPTX re-templating).
   - `"operation": "edit_in_place"` + `"source_slide_number": k`: patches targeted text via explicit `target_shape_id` (including grouped child IDs from `starting_deck_diagnosis.json`, tracked via `source_shape_to_dest_map`) or `target_placeholder_idx`. Empty `bullets: []` leaves body text untouched unless `"clear_bullets": true` is set; visual replacement requires `"replace_target_shape_id"`.
   - `"operation": "add"`: creates a new slide bound to the active template master/layout placeholders.
5. **Timed, Non-Redundant Speaker Notes**:
   - Provide `speaker_notes` (`transition_hook`, `core_explanation`, `qa_backup`) covering oral transitions, axis/condition reading cues, and source-linked Q&A backup (`Jaccard < 0.45` against on-slide text).

Illustrative 2-slide `/app/work/deck_spec.json` excerpt:

```json
{
  "deck_title": "Dual-Channel Sparse Attention for Low-Latency Scientific Inference",
  "language": "zh",
  "audience": "Peer Conference Session",
  "duration_minutes": 3,
  "footer_text": "DCSA | Conference Session",
  "slides": [
    {
      "operation": "add",
      "narrative_role": "cover",
      "assertion_title": "双通道稀疏注意力（DCSA）：低延迟长序列科学推理",
      "subtitle": "同行会议报告 | 证据可追溯版",
      "evidence_links": [{"doc_id": "doc_01", "source_file": "/input/paper.pdf", "section": "Title", "page": 1}]
    },
    {
      "operation": "add",
      "narrative_role": "key_results",
      "assertion_title": "关键实测结果：DCSA 在 64k 序列上将推理延迟降低 38.4%（Fig. 2）",
      "bullets": [
        "端到端延迟由 Full Attention 的 62.5 ms 降至 38.5 ms（n = 48 项任务）",
        "实测准确率 94.2% ± 0.4%，优于静态剪枝基线 [12] 的 88.7%（p < 0.01）",
        "峰值显存控制在 12.4 GB（满足 16 GB 单卡预算）"
      ],
      "visual": {
        "visual_id": "Fig. 2",
        "evidence_kind": "experimental_data",
        "caption": "Fig. 2 (p.2): End-to-end latency (ms) and accuracy across n = 48 tasks (mean ± SD, p < 0.01)."
      },
      "speaker_notes": {
        "transition_hook": "明确问题与双通道机制后，我们通过 48 项基准实测检验 64k 上下文下的延迟—精度权衡。",
        "core_explanation": "请先看纵轴延迟（ms）：蓝色柱将全注意力的 62.5 ms 压至 38.5 ms，同时消除了橙色静态剪枝基线的精度折损。",
        "qa_backup": "追问备查：完整消融与 24.8 GB 显存对照见 Section 4 第 2 页 Table 1。"
      },
      "evidence_links": [
        {
          "doc_id": "doc_01",
          "source_file": "/input/paper.pdf",
          "section": "4. Results and Ablation",
          "page": 2,
          "figure_or_table_id": "Fig. 2",
          "verbatim_quote_or_numbers": "94.2% ± 0.4%, 38.5 ms, 38.4%, p < 0.01"
        }
      ]
    }
  ]
}
```

---

### Action 3 — Build and Review

Compile the plan in an isolated generation directory, verify PPTX reopen integrity, publish the editable `.pptx` and `slide_evidence_map.json` early, render previews once from the saved `.pptx`, and run the auditor:

```bash
python3 "$SKILL_DIR/scripts/ppt_toolkit.py" build-deck \
  --case /input/case.json \
  --spec /app/work/deck_spec.json \
  --work /app/work \
  --output /app/output
```

Review three artifacts together:
1. **Numbered Contact Sheet & Issue Crops**: Inspect `/app/output/previews/overview_grid.png` (`Slide 01` .. `Slide NN`, with `[REVIEW]` badges on flagged slides) and any local crops in `/app/output/previews/flagged_crops/` (plus full `/app/output/previews/slide_XX.png` on dense visual slides).
2. **Slide-Indexed Repair List**: Check top-level `issues` and `slide_repair_index` in `/app/output/render_and_audit_report.json`, plus `native_render_status` (`pass` / `fail` / `unavailable`).
3. **Contract Completeness**: Check `schema_valid`, `unresolved_required_fields`, and `schema_warnings` in the CLI output.

---

### Action 4 — Patch Locally

- **Slide / Evidence Repair**: Apply targeted edits to `/app/work/deck_spec.json` for slides listed in `slide_repair_index` or visual review, then re-run `build-deck` (extraction and PPTX inspection caches are reused automatically; any rejected edit leaves the previous coherent generation in `/app/output/` intact). Prioritize scientific accuracy, readable layout fit, and template fidelity over mechanically chasing empty warnings.
- **Persistent Custom Contract Prose**: If `unresolved_required_fields` lists contract-specific prose fields, write a **prose-only** `/app/work/agent_patch.json` (never set `case_id`, `status`, renderer provenance, or artifact paths—pipeline-verified facts are write-protected, and custom prose persists across rebuilds) and run `finalize`:

```json
{
  "executive_takeaway": "DCSA reduces 64k inference latency from 62.5 ms to 38.5 ms (-38.4%) at 94.2% ± 0.4% accuracy within 12.4 GB memory."
}
```

```bash
python3 "$SKILL_DIR/scripts/ppt_toolkit.py" finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output \
  --work /app/work
```

---

## Edge-Case & Degraded-Environment Rules

| Scenario | Pipeline Behavior & Required Discipline |
|---|---|
| **Encrypted / Unreadable Scanned PDF** | Stops without bypassing access controls or inventing text; logs `encrypted_pdf_unreadable` or `unreadable_scanned_no_ocr` and sets `status` to `unverifiable`. |
| **Multi-Document ID Collisions (`Fig. 1` in 2 PDFs)** | `task_summary.json` lists `colliding_visual_ids`; always reference `doc_01::Fig. 1` / `doc_02::Fig. 1` and matching `doc_id` in `evidence_links`. |
| **Missing Declared Template / Unlabeled Decks** | Blocks silent substitution (`blocking_discovery_issues`); use `discovery_override.json` only when task prose disambiguates roles, otherwise report partial status honestly. |
| **Headless Office Renderer Unavailable / Failed** | Saves diagnostic preview separately as `geometry_preview_<stem>.pdf`, leaves native-only PDF fields `null`/unresolved, and sets `status` to `partial` (`native_render_completed: false`). |
