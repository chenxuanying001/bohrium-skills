# Minimal Invocation Walkthrough (`[ILLUSTRATIVE EXAMPLE ONLY]`)

> **Important Notice**: All inputs (`examples/example_source_notes.md`), metrics (`89.6%`, `84.2%`, `38.5%`), and outputs below are **synthetic illustrative examples** demonstrating CLI interfaces. They are **not** formal contest case outputs.

## 1. Harbor 3-Action Workflow (`prepare` -> `run` -> `finalize`)

```bash
# Action 1: Prepare frozen context & compact inventory
PYTHONDONTWRITEBYTECODE=1 python3 scripts/ppt_pipeline.py prepare \
  --case /input/case.json \
  --work-dir /tmp/demo_work \
  --out-dir /tmp/demo_out

# Action 2: Run one unified author plan (fresh build spec OR surgical edit plan)
PYTHONDONTWRITEBYTECODE=1 python3 scripts/ppt_pipeline.py run \
  --plan examples/minimal_build_spec.json \
  --case /input/case.json \
  --work-dir /tmp/demo_work \
  --out-dir /tmp/demo_out

# Action 3: Finalize against output_contract from persisted run_manifest.json
PYTHONDONTWRITEBYTECODE=1 python3 scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /tmp/demo_out/result.json \
  --output-root /tmp/demo_out \
  --strict-exit
```

## 2. Standalone Fresh Build from `examples/minimal_build_spec.json`

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/ppt_pipeline.py build \
  --spec examples/minimal_build_spec.json \
  --sources examples/example_source_notes.md \
  --out-dir /tmp/illustrative_demo_out
```

### Expected Illustrative Output Tree (`/tmp/illustrative_demo_out`)
- `presentation.pptx` — 3-slide editable 16:9 widescreen PowerPoint deck
- `presentation.pdf` — 3-page native PDF when Office export succeeds. Without `soffice`, consult `render_manifest.json`. Both PDF names refer to the same diagnostic preview and native layout remains unverified.
- `previews/slide_01.png`, `slide_02.png`, `slide_03.png`, `contact_sheet.png` — Visual inspection previews
- `slide_evidence_map.json` — Verified slide-to-source mapping (`pptx_sha256` bound)
- `audit_report.json` — Science, fit & render audit report (`passed: true`, `error_count: 0`)

## 3. Surgical In-Place Edit + Slide-Level Diff (`v0 -> v1`) & Rollback (`v1 -> v0`)

```bash
cp /tmp/illustrative_demo_out/presentation.pptx /tmp/starting_v0.pptx

PYTHONDONTWRITEBYTECODE=1 python3 scripts/ppt_pipeline.py edit \
  --input-pptx /tmp/starting_v0.pptx \
  --plan examples/minimal_edit_plan.json \
  --sources examples/example_source_notes.md \
  --out-dir /tmp/illustrative_edit_out

python3 scripts/ppt_pipeline.py rollback \
  --ledger /tmp/illustrative_edit_out/version_ledger.json \
  --to-version v0 \
  --output-pptx /tmp/illustrative_edit_out/presentation.pptx
```
