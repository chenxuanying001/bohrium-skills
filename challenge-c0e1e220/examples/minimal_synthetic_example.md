# Minimal Reproducible Invocation Example (SYNTHETIC ILLUSTRATIVE FIXTURE)

> **Disclaimer (`示意示例声明`)**: Every file and number below comes from an inline **16-row synthetic illustrative fixture** so users and Agents can run and reproduce every digit end-to-end. It is **not** a formal contest evaluation case.

## 1. Create the Inline Synthetic Fixture (`/tmp/demo_case/`)

Save `/tmp/demo_case/synthetic_enzyme_assay.csv` (includes mixed compatible SI concentration units `mg/L` and `μg/L`, one `"NA"` sentinel, and a right-skewed outlier `6.90 mg/L`):

```csv
sample_id,group_name,enzyme_conc
S01,Control,1.10 mg/L
S02,Control,1.25 mg/L
S03,Control,1.18 mg/L
S04,Control,1.32 mg/L
S05,Control,1.22 mg/L
S06,Control,1290 μg/L
S07,Control,1.15 mg/L
S08,Control,NA
S09,Treated,2.40 mg/L
S10,Treated,2.85 mg/L
S11,Treated,3.10 mg/L
S12,Treated,2.62 mg/L
S13,Treated,6.90 mg/L
S14,Treated,2550 μg/L
S15,Treated,2.74 mg/L
S16,Treated,2.95 mg/L
```

Save `/tmp/demo_case/case.json`:

```json
{
  "case_id": "synthetic-demo-001",
  "dataset": "synthetic_enzyme_assay.csv",
  "output_contract": {
    "type": "object",
    "additionalProperties": false,
    "required": ["case_id", "status", "selected_test", "p_value", "effect_size", "ci_95", "interpretation", "sources", "uncertainty", "change_records"],
    "properties": {
      "case_id": {"type": "string"},
      "status": {"type": "string", "enum": ["partial", "success", "unverifiable"]},
      "selected_test": {"type": "string"},
      "p_value": {"type": "number"},
      "effect_size": {"type": "object"},
      "ci_95": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
      "interpretation": {"type": "string"},
      "sources": {"type": "array"},
      "uncertainty": {"type": "array"},
      "change_records": {"type": "array"}
    }
  }
}
```

## 2. Run the 1-Command Pipeline (Auto-Checkpoint, Analyze, Plot & Finalize)

```bash
python3 -B scripts/stats_toolkit.py run \
  --case /tmp/demo_case/case.json \
  --work /tmp/demo_work \
  --output /tmp/demo_output \
  --seed 42
```

`stats_toolkit.py run` automatically projects all required leaves into `/tmp/demo_output/result.json` and reports `"strict_contract_passed": true`. Optionally, to customize `/interpretation` or `/effect_size` with task-specific details, save `/tmp/demo_work/agent_patch.json` citing verified `evidence_ids` from `/tmp/demo_work/evidence_ledger.jsonl` and run `finalize --strict`:

```json
{
  "patches": [
    {"path": "/effect_size", "value": {"name": "rank_biserial_r", "value": -1.0, "hodges_lehmann_median_diff_mg_L": -1.575}, "evidence_ids": ["ev_ds1_gtest_01"]},
    {"path": "/interpretation", "value": "[SYNTHETIC EXAMPLE] After normalizing 2 μg/L rows to mg/L and excluding 1 'NA' row (Control n=7, Treated n=8), Mann-Whitney U was selected (small n < 15 and right-skewed outlier 6.90 mg/L in Treated, Shapiro p=0.00083) showing complete rank separation (exact p=0.0003108, rank_biserial_r=-1.0, Hodges-Lehmann shift=-1.575 mg/L; bootstrap rank CI [-1.0, -1.0] collapsed at boundary). Observational fixture without verified randomization; represents distributional difference rather than causal proof.", "evidence_ids": ["ev_ds1_hygiene", "ev_ds1_gtest_01", "ev_ds1_fig_01"]}
  ]
}
```

```bash
python3 -B scripts/contract_guard.py finalize \
  --case /tmp/demo_case/case.json \
  --result /tmp/demo_output/result.json \
  --patch-if-present /tmp/demo_work/agent_patch.json \
  --evidence /tmp/demo_work/evidence_ledger.jsonl \
  --work-dir /tmp/demo_work \
  --output-root /tmp/demo_output \
  --strict
```

## 3. Exact Verified Output (`/tmp/demo_output/result.json`, `strict_passed: true`)

```json
{
  "case_id": "synthetic-demo-001",
  "status": "success",
  "selected_test": "Mann-Whitney U test (two-sided)",
  "p_value": 0.0003108003108003108,
  "effect_size": {
    "name": "rank_biserial_r",
    "value": -1.0,
    "hodges_lehmann_median_diff_mg_L": -1.575
  },
  "ci_95": [-1.0, -1.0],
  "interpretation": "[SYNTHETIC EXAMPLE] After normalizing 2 μg/L rows to mg/L and excluding 1 'NA' row (Control n=7, Treated n=8), Mann-Whitney U was selected (small n < 15 and right-skewed outlier 6.90 mg/L in Treated, Shapiro p=0.00083) showing complete rank separation (exact p=0.0003108, rank_biserial_r=-1.0, Hodges-Lehmann shift=-1.575 mg/L; bootstrap rank CI [-1.0, -1.0] collapsed at boundary). Observational fixture without verified randomization; represents distributional difference rather than causal proof.",
  "sources": ["... verified evidence_ledger entries ..."],
  "uncertainty": ["... mixed_embedded_units_normalized (mg/L, μg/L) & missing_values_present (1/16, 6.25%) ..."],
  "change_records": ["... init_checkpoint -> automated_statistical_pipeline_and_projection_complete -> finalize ..."]
}
```
