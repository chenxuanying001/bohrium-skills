# `sci-stats-assumption-interpreter` — Task-Bound Scientific Statistical Analysis & Evidence-Bound Delivery Skill (v4.0)

Deterministic, task-bound, assumption-gated scientific statistical analysis, read-only SQLite & exact-mirror data hygiene auditing, curing-age curvature & cluster-robust regression, parameter-matched effect-size & 95% confidence-interval estimation, Holm/BH-FDR multiplicity control, dual PNG + editable SVG diagnostic plotting, and provenance-bound contract delivery Skill for AI Agents.

## 1. Supported Dependency Matrix & Environment

Requires Python `>= 3.10` with standard preinstalled `scientific-python` and `SQLite` libraries (zero network access required at runtime):

- Standard library: `sqlite3` (`URI mode=ro` + C authorizer + quoted-literal SQL lexer), `json`, `csv`, `math`, `decimal`, `hashlib`, `argparse`, `tempfile`, `pathlib`, `collections`
- Core scientific Python stack: `numpy` (`>= 1.23`, tested through `2.5+`), `scipy` (`>= 1.10`, tested through `1.18+`), `pandas` (`>= 1.5`, tested across `2.x` and `3.1+`), `matplotlib` (`>= 3.6`, tested through `3.11+`, headless `Agg` backend exporting `.png` + `.svg`)
- Optional packages (graceful built-in fallbacks when absent):
  - `pyyaml`: parses `environment/resources.yaml` and YAML dictionaries
  - `jsonschema`: Draft JSON Schema validator in `contract_guard.py` (falls back to built-in recursive validator supporting `allOf`/`anyOf`/`oneOf`, `patternProperties`, `additionalProperties: false`, `const`/`enum` with `bool != int` exactness, and numeric/string/array bounds; `$ref`/`not`/`if`/`dependentSchemas` delegate to `jsonschema`)
  - `openpyxl` / `pyarrow`: required only when reading `.xlsx` or `.parquet` inputs

Verify your local environment in one command:

```bash
python3 -B scripts/stats_toolkit.py self-check
```

## 2. Package Layout

```text
.
├── SKILL.md                                   # Lean 1-command Harbor workflow, role isolation & guardrails
├── SUBMISSION.md                              # 好任务 / 好作品 / 好效果 overview & verified v4.0 synthetic ablation
├── README.md                                  # Dependency matrix, schema/status semantics, CLI & replay guide
├── scripts/
│   ├── stats_toolkit.py                       # Unified CLI (`run`, `preflight`, `profile-db`, `query-sql`, `analyze`, `self-check`)
│   ├── data_loader.py                         # Read-only SQLite full-DB FK auditor, scoped dictionaries & exact mirror verifier
│   ├── assumption_and_stats.py                # Assumption-gated inference, ln(age) & CR1 cluster OLS, matched CIs, PNG+SVG plots
│   ├── contract_guard.py                      # <30ms checkpoint, exact-alias evidence projector & transactional finalizer
│   ├── self_benchmark.py                      # Reproducible 4-scenario ablation & 17-check P0/P1 adversarial regression suite
│   └── package_audit.py                       # Contest compliance auditor (YAML frontmatter, UTF-8, size, zero secrets)
├── references/
│   ├── statistical_decision_rules.md          # Estimands, pre-test gates, ln(age)/CR1 formulas, CI & multiplicity rules
│   └── harbor_contract_and_hygiene.md         # Provenance sidecar semantics & 7-dimension hygiene checklist
└── examples/
    └── minimal_synthetic_example.md           # Self-contained inline synthetic CSV, patch & reproducible output
```

## 3. Quickstart Usage & Status / Replay Semantics

### A. 1-Command Harbor Pipeline (`stats_toolkit.py run`)

```bash
# Optional <150ms schema/header preflight (zero bulk table loading) when candidate bindings are ambiguous:
python3 scripts/stats_toolkit.py preflight --case /input/case.json

# 1-command execution: <30ms checkpoint -> exact mirror verification -> stats -> pre-plot commit -> PNG+SVG figures -> finalize
python3 scripts/stats_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output

# Optional targeted patch & strict transactional commit when custom unmapped leaves remain:
python3 scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --evidence /app/work/evidence_ledger.jsonl \
  --work-dir /app/work \
  --output-root /app/output \
  --strict
```

- **Status & Transactional Semantics**: `finalize` evaluates `schema_valid` and `task_complete` separately after applying patches. A valid repair patch automatically promotes `partial -> success`, whereas failed required analyses or unverified citations forbid `success` and preserve the previous valid `result.json` checkpoint on disk.
- **Deterministic Replay**: `/app/output/reproduce_analysis.py` verifies recorded input and toolkit SHA-256 hashes from `/app/output/executed_plan.json` (unwrapping `resolved_plan` bindings, SQL, roles, and seed) and replays into `./repro_verify_output` without clobbering `/app/output/result.json`.

### B. Standalone SQLite Introspection, Read-Only SQL & Targeted Analysis

```bash
python3 scripts/stats_toolkit.py profile-db --db dataset.sqlite

python3 scripts/stats_toolkit.py query-sql \
  --db dataset.sqlite \
  --sql "SELECT s.group_name, m.value FROM measurements m JOIN samples s ON m.sample_id = s.sample_id" \
  --out ./work_sql --analyze --group-col group_name --target-col value

python3 scripts/stats_toolkit.py analyze \
  --input dataset.csv \
  --regression-target compressive_strength_mpa \
  --predictors cement_kg_m3,water_kg_m3,age_days \
  --out ./work_reg
```

## 4. Self-Verification & Package Compliance Audit

```bash
python3 -B scripts/self_benchmark.py
python3 -B scripts/package_audit.py .
```


## Revision 4 · offline verification

Run `python -B examples/test_sqlite.py` to check two generated SQLite fixtures against independent one-way ANOVA, least-squares coefficients, interval scaling and held-out cluster accounting.
