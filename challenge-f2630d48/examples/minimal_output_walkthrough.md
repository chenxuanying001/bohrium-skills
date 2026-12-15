# Minimal Output Walkthrough (Synthetic Example)

> **Note**: Illustrative walkthrough corresponding to `examples/minimal_case_example.json`.

## 1. Command Invoked

```bash
python3 /skills/weekly-skill/scripts/figure_typesetter.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

## 2. Generated Deliverables in `/app/output/`

1. `/app/output/catalysis_pathway_bilingual.svg` & `/app/output/catalysis_pathway_bilingual.png` — Updated figure in the single requested `bilingual` version, with 100% of non-text `<path>`, `<rect>`, `<line>`, and `<circle>` elements untouched.
2. `/app/output/label_check_report.json` & `/app/output/label_check_report.md` — Item-by-item verification table:
   - `L01`: `"Catlyst: Fe2O3"` → `"氮掺杂碳负载 Fe₂O₃ 催化剂\nFe₂O₃/N-doped Carbon Catalyst"` (`text_and_symbol_exact: true`, `overlap_check_pass: true`, `non_target_graphic_preserved: true`)
   - `L02`: `"Gibbs Energy dg = -24.5 +- 0.8 kJ/mol"` → `"吉布斯自由能变 ΔG° = -24.5 ± 0.8 kJ·mol⁻¹\nGibbs Free Energy ΔG° = -24.5 ± 0.8 kJ·mol⁻¹"` (`scientific_symbols_verified: ["°", "±", "Δ", "⁻", "¹"]`)
3. `/app/output/result.json` — Strictly conforms to the `additionalProperties: false` schema in `output_contract` with `"status": "success"`.
