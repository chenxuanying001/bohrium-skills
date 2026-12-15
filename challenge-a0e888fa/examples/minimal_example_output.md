# Minimal Invocation Walkthrough (Live-Regenerated v3.0 Synthetic Example)

> **Notice**: All inputs and outputs below are **synthetic illustrative examples** regenerated directly from an actual `v3.0.0` CLI run of `examples/minimal_example_input.json`. They demonstrate the 4-step workflow, pointer/scope `bindings`, optional contract property omission (`stratum_plot_png`), and `incomplete_strata` subtotal evaluation. They do **not** represent any formal contest case or prepared answer.

---

## 1. Materialize Synthetic Fixture & Run Full 4-Step Workflow

```bash
# 0. Materialize synthetic input files from examples/minimal_example_input.json into /tmp/demo_*
python3 -B -c '
import json, pathlib
ex = json.loads(pathlib.Path("examples/minimal_example_input.json").read_text(encoding="utf-8"))
for d in ("/tmp/demo_in", "/tmp/demo_work", "/tmp/demo_out"):
    pathlib.Path(d).mkdir(parents=True, exist_ok=True)
pathlib.Path("/tmp/demo_in/case.json").write_text(json.dumps(ex["synthetic_case_json"], indent=2), encoding="utf-8")
pathlib.Path("/tmp/demo_in/workorder.json").write_text(json.dumps(ex["synthetic_cleaning_workorder"], indent=2), encoding="utf-8")
pathlib.Path("/tmp/demo_in/raw_cu.csv").write_text("\n".join(ex["synthetic_dirty_csv_lines"]) + "\n", encoding="utf-8")
pathlib.Path("/tmp/demo_work/agent_patch.json").write_text(json.dumps(ex["synthetic_agent_patch"], indent=2), encoding="utf-8")
'

# Step 1: Non-destructive result.json checkpoint (omitting optional stratum_plot_png) + unified inventory & draft spec
python3 -B scripts/data_toolkit.py run \
  --case /tmp/demo_in/case.json \
  --work /tmp/demo_work \
  --output /tmp/demo_out

# Step 2: Preflight validation of compiled spec & workorder instructions
python3 -B scripts/data_toolkit.py preflight \
  --case /tmp/demo_in/case.json \
  --spec /tmp/demo_work/cleaning_spec.json \
  --work /tmp/demo_work

# Step 3: Stage, verify full-disk parity, and atomically commit generation + evidence_index.json
python3 -B scripts/data_toolkit.py clean \
  --case /tmp/demo_in/case.json \
  --spec /tmp/demo_work/cleaning_spec.json \
  --work /tmp/demo_work \
  --output /tmp/demo_out

# Optional standalone disk verification
python3 -B scripts/data_toolkit.py reconcile \
  --cleaned /tmp/demo_out/cleaned_data.csv \
  --report /tmp/demo_out/quality_report.json

# Step 4: Resolve scoped evidence bindings + literal patches and strictly validate final serialized result.json bytes
python3 -B scripts/contract_guard.py finalize \
  --case /tmp/demo_in/case.json \
  --result /tmp/demo_out/result.json \
  --patch-if-present /tmp/demo_work/agent_patch.json \
  --provenance /tmp/demo_out/input_manifest.json \
  --evidence-index /tmp/demo_work/evidence_index.json \
  --output-root /tmp/demo_out \
  --strict
```

---

## 2. Verified Outputs Produced Under `/tmp/demo_out`

### A. `cleaned_data.csv` (Canonical Dictionary Schema; Zero Imputation)

```csv
sample_id,batch_id,cu_mg_l
S-01,B1,2.50
S-01,B2,0.00
S-02,B1,
S-03,B1,
S-04,B1,
```

### B. `cleaned_data_annotated.csv` (7-State & 4-Zero Audit View with Record Join Key)

```csv
__record_id__,sample_id,batch_id,cu_mg_l,sample_id__status,batch_id__status,cu_mg_l__status,cu_mg_l__censor_limit,cu_mg_l__dispersion,__is_summary_row__,__rounded_to_zero_cols__,__exact_affine_zero_cols__,__shifted_from_zero_cols__,__censor_meta_json__,__dispersions_json__,__qc_flags__,__source_locator__
rec_00002,S-01,B1,2.50,valid,valid,valid,,0.15,false,,,,{},"{""cu_mg_l"": ""0.15""}",,raw_cu#row3
rec_00003,S-01,B2,0.00,valid,valid,true_zero,,,false,,,,{},{},,raw_cu#row4
rec_00004,S-02,B1,,valid,valid,not_detected,ND,,false,,,,"{""cu_mg_l"": {""bound"": null, ""bound_status"": ""not_detected"", ""operator"": ""ND"", ""source_unit"": ""mg/L"", ""target_unit"": ""mg/L"", ""token"": ""ND""}}",{},,raw_cu#row5
rec_00005,S-03,B1,,valid,valid,below_detection_limit,<0.01,,false,,,,"{""cu_mg_l"": {""bound"": ""0.01"", ""bound_status"": ""resolved_numeric"", ""operator"": ""<"", ""source_unit"": ""μg/L"", ""symbolic_kind"": null, ""target_unit"": ""mg/L"", ""token"": ""< 10.0 μg/L""}}",{},,raw_cu#row6
rec_00006,S-04,B1,,valid,valid,missing_entry,,,false,,,,{},{},,raw_cu#row7
```

Key verified `v3.0` behaviors:
- `S-01|B1` (`2.50 ± 0.15 μg/mL` -> `unit_normalization_1to1` to `2.50 ± 0.15 mg/L`) and `s_01|b1` (`2500 μg/L` -> `2.50 mg/L`) consolidated as 1 `harmonized_near_duplicate`, preserving the complementary `± 0.15` dispersion with donor provenance while keeping `S-01|B2` (`0.00 mg/L`, `true_zero`) as a distinct batch.
- `S-02|B1` (`ND`), `S-03|B1` (`< 10.0 μg/L` -> converted bound `<0.01 mg/L`), and `S-04|B1` (`-999`) remain distinct states (`quantitative_numeric_count = 2`, `unit_conversions_in_cleaned_rows = 2`, `final_null_count = 3`).
- `Total` (`5.00 mg/L` vs deduplicated quantitative partial sum `2.500 mg/L` with `3` missing/censored strata) is isolated to `separated_summary_rows.csv` and evaluated honestly as `"evaluation_status": "incomplete_strata"` with `"consistent_within_rounding": null` (because `2.500 <= 5.00` and missing/censored strata are never imputed).
- Optional `stratum_evidence_plot.svg`/`.png` is rendered under `/tmp/demo_out/` showing composite stratum labels (`S-01|B1`..`S-04|B1`), `2.50 ± 0.15` dispersion bars, and the directional `<0.01` censor marker, while optional contract property `stratum_plot_png` remains cleanly omitted from `result.json` without triggering false `partial`.

### C. Final Validated `result.json` (`exit code 0` under `--strict`)

```json
{
  "case_id": "demo-synthetic-001",
  "status": "success",
  "cleaned_csv": "/tmp/demo_out/cleaned_data.csv",
  "cleaned_row_count": 5,
  "quantitative_cu_count": 2,
  "unit_conversions_count": 2,
  "sources": [
    "/tmp/demo_in/raw_cu.csv",
    "/tmp/demo_in/workorder.json"
  ],
  "uncertainty": [
    "Published Total (5.00 mg/L) vs quantitative partial sum (2.50 mg/L) has 3 non-quantitative strata (ND, <0.01 mg/L, missing_entry); evaluated as incomplete_strata without imputation."
  ]
}
```
