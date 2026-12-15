# Minimal Calling Example (Synthetic Illustrative Walkthrough)

> **ILLUSTRATIVE EXAMPLE ONLY (`示意输出 / 非正式测评结果`)**: All inputs and outputs below are synthetic examples demonstrating the residual-work CLI loop, `/app/output/` provenance layout, and typed `$metric` / `$evidence` backfill bindings. They do **not** represent any hidden or formal platform evaluation case.

---

## 1. Synthetic Input (`case.json` + CSV/SQLite Table)

Suppose `/tmp/demo_input/case.json` contains:

```json
{
  "case_id": "demo-synthetic-enzyme-01",
  "data_path": "/tmp/demo_input/enzyme_rates.csv",
  "data_dictionary": {
    "fields": [
      {"column_name": "sample_id", "canonical_name": "sample_id", "role": "id"},
      {"column_name": "buffer_group", "canonical_name": "buffer_group", "role": "group"},
      {"column_name": "rate_raw", "canonical_name": "reaction_rate_umol_min", "unit": "umol/min", "type": "float", "min_valid": 0.0}
    ]
  },
  "output_contract": {
    "type": "object",
    "additionalProperties": false,
    "required": ["case_id", "status", "cleaned_n", "summary", "cleaning_summary", "sources", "uncertainty"],
    "properties": {
      "case_id": {"type": "string"},
      "status": {"type": "string", "enum": ["partial", "success", "failed"]},
      "cleaned_n": {"type": "integer"},
      "summary": {"type": "string"},
      "cleaning_summary": {"type": "object"},
      "sources": {"type": "array"},
      "uncertainty": {"type": "array"}
    }
  }
}
```

And `/tmp/demo_input/enzyme_rates.csv` contains raw records including a duplicate `sample_id`, a negative physical domain violation (`-3.2`), and a missing sentinel (`"NA"`):

```csv
sample_id,buffer_group,rate_raw
E01,Buffer_Low,14.2
E02,Buffer_Low,15.1
E02,Buffer_Low,15.1
E03,Buffer_Low,-3.2
E04,Buffer_Low,13.8
E05,Buffer_Low,14.9
E06,Buffer_High,24.6
E07,Buffer_High,25.4
E08,Buffer_High,23.9
E09,Buffer_High,26.1
E10,Buffer_High,NA
```

---

## 2. Residual-Work Invocation Loop (`inspect` -> `run` -> `agent_patch.json` -> `run-stage 5` -> `verify`)

```bash
# Step 1: Fast <15ms checkpoint + compact plan proposal & required-answer inventory
python3 scripts/pipeline_toolkit.py inspect \
  --case /tmp/demo_input/case.json \
  --work /tmp/demo_work \
  --output /tmp/demo_output

# Step 2: Run all 5 checkpointed DAG stages
python3 scripts/pipeline_toolkit.py run \
  --case /tmp/demo_input/case.json \
  --work /tmp/demo_work \
  --output /tmp/demo_output

# Step 3: Bind exact metrics in /tmp/demo_work/agent_patch.json (zero manual float drift)
cat <<'EOF' > /tmp/demo_work/agent_patch.json
{
  "status": "success",
  "patches": [
    {"path": "/cleaned_n", "value": {"$metric": "row.cleaned_n"}},
    {
      "path": "/summary",
      "value": "Retained {{metric:row.cleaned_n}} records from {{metric:row.raw_n}} raw ({{metric:row.dropped_n}} dropped). For buffer_group, tested N={{metric:infer.reaction_rate_umol_min.valid_n}} (p={{metric:infer.reaction_rate_umol_min.raw_p}})."
    }
  ]
}
EOF

# Step 4: Seal Stage 5 (without re-running Stages 1-4 or importing matplotlib) & verify
python3 scripts/pipeline_toolkit.py run-stage --stage 5 \
  --case /tmp/demo_input/case.json \
  --work /tmp/demo_work \
  --output /tmp/demo_output \
  --require-complete-answers

python3 scripts/pipeline_toolkit.py verify \
  --work /tmp/demo_work \
  --output /tmp/demo_output \
  --case /tmp/demo_input/case.json \
  --require-complete-answers
```

---

## 3. Check the denominators

With the defaults, 11 rows enter, one duplicate and one out-of-range row are removed, and 9 remain. A row missing only the rate stays in the cleaned file. The test uses 4 observations per group (8 total); the two-sided exact rank-test p-value is 2/70, approximately 0.02857. Do not report all nine rows as tested.

Run `python3 examples/replicate_demo.py` for a self-contained version with a second field and a column-specific sentinel. The same numeric token is meaningful in the reference column. This test also changes the plan to require a nonmissing rate, checks that 8 rows remain, and verifies that ingestion was reused. Supply a fresh directory path as its argument to retain the outputs.
