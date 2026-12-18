# 多步骤数据分析

先看 `SKILL.md` 的最短流程。已有输入时按题目选择参数。独立验收可在作品根目录执行 `python3 -B examples/check_v5.py`，该测试使用合成材料，不依赖网络。

同配方不同龄期混入训练和验证会夸大泛化能力。若分组时把数值统一舍入，差值很小的独立配方又会无声合并。单独给出一个交叉验证误差，读者无法确认哪些行真的留出了。

先核对每个记录代表的对象，再将清洗表、分析、图和正文绑定到同一批原始索引。按可用配方列的数值元组分组，不额外舍入。每个候选保存留出预测向量、训练矩阵秩、各折样本量和重叠数。核验器从公开交付的清洗表重新取真实响应，分别重算分折和总体 RMSE、总体 MAE，拒绝缺失、重复或串组的索引。

满秩是这里比较线性模型的前提。某折不支持完整参数，保留诊断并撤下该模型的留出指标。两个龄期下，含截距的线性和对数主效应空间相同，不判胜。内部交叉验证用于比较候选，仍需外部数据检验泛化。

另见 `examples/replicate_demo.py` 和 `references/statistical_methodology_guide.md`。

下文列出主要模块、依赖和命令参数。示例中的文件名与字段仅用于说明，实际取值由输入决定。

Run `python3 examples/replicate_demo.py` for an offline end-to-end analysis with known counts. Use a fresh directory as an optional argument to retain the evidence. The walkthrough explains how 11 imported records yield 9 retained rows and 8 independent observations for the rate comparison.


A deterministic, stateful 5-stage scientific data analysis Skill and Python toolkit for AI Agents. It orchestrates **executed-SQL & tabular ingestion $\rightarrow$ dictionary-bound dual-source reconciliation & field/unit alignment $\rightarrow$ multi-grain PK/replicate/cluster cleaning $\rightarrow$ estimand-matched parametric/non-parametric contrasts, Z-profiles, scaled-SVD OLS & grouped-CV model comparison $\rightarrow$ cohort-verified triple-format visualization $\rightarrow$ typed canonical metric backfill & 4-dimensional contract verification**, with full-lineage SHA-256 checkpoints for zero-drift fault recovery.

---

## 从分析报告复算

打开 `analysis_report.md`，直接查看每幅 PNG，并从同一小节下载 PDF 或 SVG。相对链接随整个输出目录迁移。只复制 Markdown 会丢失依赖文件。

第 5 阶段使用独立的标准库读取器从 `cleaned_dataset.csv` 复算 `descriptive_replay.csv`。只复算已报告的描述变量，按有限数字计数，按样本标准差计算标准误，使用包含端点的线性插值四分位数。每列同时给出单位、有效数和缺失数。计数严格比较，数值采用相对容差 1e-8、绝对容差 1e-9。核验器还比较第 3 阶段记录和交付台账。该项核验不覆盖因果解释、分组检验或数据字典本身的准确性。

在作品根目录运行 `python3 -B examples/check_stability.py`。也可以从任意目录传入脚本的完整路径。脚本从 TSV 开始走完整流水线，验证原始结果后分别改动均值、复算表计数及图像预览链接。各次扰动只在临时目录内进行。

## 1. Repository Layout

```text
.
├── SKILL.md                                   # 调用入口、操作顺序与验收条件
├── README.md                                  # 依赖、参数、输出和本地测试
├── SUBMISSION.md                              # 任务背景、方法、效果及局限
├── GITHUB_URL.txt                             # 本题的公开目录链接
├── scripts/
│   ├── consistency_verifier.py                # 重读结果，复算误差并核对跨步骤证据
│   ├── contract_guard.py                      # 输出字段、证据与最终状态检查
│   ├── dag_stages.py                          # 多步骤处理及中间结果
│   ├── package_audit.py                       # 本地包结构、文件类型与大小检查
│   ├── pipeline_toolkit.py                    # 多步骤分析命令行入口
│   ├── plot_engine.py                         # 图表和分析记录
│   ├── self_benchmark.py                      # 本地合成案例回归测试
│   └── stats_engine.py                        # 统计计算和分组验证
├── examples/
│   ├── check_v5.py                            # 近似配方分组与留出预测复算
│   ├── replicate_demo.py                      # 可直接运行的分析示例
│   └── synthetic_minimal_walkthrough.md
└── references/
    ├── analysis_plan_schema.md
    └── statistical_methodology_guide.md
```

---

## 2. Environment & Dependencies

- **Python**: `>= 3.10` (tested on Python `3.12`)
- **Preinstalled Scientific Stack**:
  - `numpy` (`>= 1.24`), `pandas` (`>= 2.0`), `scipy` (`>= 1.10`), `matplotlib` (`>= 3.7`), `pyyaml` (`>= 6.0`, optional stdlib fallback included)
  - Python standard library: `sqlite3`, `json`, `csv`, `hashlib`, `struct`, `zlib`, `xml.etree.ElementTree`, `tempfile`

Verify local dependencies in one command:

```bash
python3 scripts/pipeline_toolkit.py self-check
```

---

## 3. Quick Start & CLI Reference

### 3.1 Initial Checkpoint & Pre-Run Case Inspection (`zero matplotlib import`)

```bash
python3 scripts/pipeline_toolkit.py inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

Initializes an atomic stdlib checkpoint (`/app/output/result.json`) and writes `/app/work/case_inspection.json` containing full `task.md`, `plan_proposal` (sources, SQL joins, variable roles), and `required_answer_inventory`.

### 3.2 Run Full 5-Stage Checkpointed Pipeline

```bash
python3 scripts/pipeline_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

Optional flags:
- `--plan /app/work/analysis_plan.json`: Supply custom read-only SQL, `preferred_authority` (`sqlite` / `tabular`), role bindings, `decimal_locale`, unit conversions, post-hoc/correlation families, or cleaning policies.
- `--data-path <file.db|file.csv>`: Explicitly bind one or more data files.
- `--from-stage <1..5>`: Reuse verified upstream checkpoints `< N` and force re-execution from stage `N`.
- `--no-resume`: Ignore cached checkpoints and recompute all 5 stages from scratch.
- `--require-complete-answers`: Exit `4` if any required contract pointer remains unmapped.

### 3.3 Seal Stage 5 with Typed `agent_patch.json` & Verify Deliverables

```bash
# Re-seal Stage 5 (routes through unified Stage 5 DAG path without importing matplotlib)
python3 scripts/pipeline_toolkit.py run-stage --stage 5 \
  --case /input/case.json \
  --work /app/work \
  --output /app/output \
  --require-complete-answers

# Independently verify all cross-stage invariants, facet cohorts, SQL replay & contract validity
python3 scripts/pipeline_toolkit.py verify \
  --work /app/work \
  --output /app/output \
  --case /input/case.json \
  --require-complete-answers
```

*(Standalone `python3 scripts/contract_guard.py finalize --case /input/case.json --result /app/output/result.json --patch-if-present /app/work/agent_patch.json --output-root /app/output --work /app/work` routes through the identical Stage 5 resealing path so `result.json`, `verification_audit.json`, `pipeline_ledger.json`, and checkpoint SHA-256 never diverge.)*

### 3.4 Machine-Readable CLI Exit Codes

| Exit Code | Meaning | Action |
|---|---|---|
| `0` | All cross-stage checks passed, schema valid, patch accepted (and complete if `--require-complete-answers` set) | Ready for handoff |
| `1` | Execution or cross-stage evidence integrity failure | Inspect `verification_audit.json` |
| `2` | `output_contract` schema invalid or `agent_patch.json` **rejected** (never silently discarded) | Fix pointer/type in `agent_patch.json` (`patch_disposition.errors`) and re-run Stage 5 |
| `3` | Stale upstream checkpoint detected during `run-stage` | Run the exact `resume_command` printed in JSON stdout (e.g. `run --from-stage 2`) |
| `4` | Required contract pointers remain unmapped under `--require-complete-answers` | Populate `unresolved_required_pointers` in `agent_patch.json` |

### 3.5 Run 8-Suite Synthetic Self-Benchmark & Submission Package Audit

```bash
# Runs 8 synthetic P0/P1 acceptance suites in an OS temporary directory (zero binaries written to package)
python3 scripts/self_benchmark.py

# Audits UTF-8 purity, file count (<=50), file sizes (<=500KB / <=2MB), frontmatter, and zero secrets
python3 scripts/package_audit.py
```

---

## 4. Pipeline Artifacts & Cross-Stage Guarantees

| Stage | Work & Exported `/app/output/` Artifacts | Key Guarantees |
|---|---|---|
| **1. `ingest_align`** | `output/aligned_raw_snapshot.csv`, `output/sql_execution_log.json`, `output/source_reconciliation.json`, `output/reconciliation_discrepancies.json` | Strictly immutable Stage 1 manifest; executed-SQL double-cursor replay parity; stem-verified `<stem>_id` lookup `LEFT JOIN` with `ROW_NUMBER()` deduplication; dictionary-bound snapshot reconciliation; physical-line-preserving multiline CSV stream & locale-safe decimal parsing. |
| **2. `clean_audit`** | `output/cleaned_dataset.csv`, `output/duplicate_clusters_full.json`, `work/stage2/flagged_or_dropped_rows.csv`, `stage2_cleaning_ledger.json` | Stores `cleaned_dtype_overrides` without touching Stage 1; separates PK collisions, dependence clusters (`cluster_columns`), full-observation replicates, and predictor-only conflicts; logs both dropped and `flag_only` domain/IQR/MAD rows (`raw_n - dropped_n == cleaned_n`). |
| **3. `stats_infer`** | `output/canonical_metrics.json`, `work/stage3/stage3_stats_results.json` | Per-facet `cohort_descriptors`; raw-unit mean & Hodges–Lehmann contrasts + Tukey–Kramer / Games–Howell / Dunn post-hoc; pooled Z-profiles; seeded-bootstrap Spearman CIs & within-group Simpson's-paradox check; scaled-SVD OLS with HC3 & CR1 cluster SEs, Cook's $D$, and 5-fold composition-grouped CV model comparison. |
| **4. `visualize`** | `output/figures/*.png` (300 DPI), `*.svg` & `*.pdf`, `work/stage4/plot_manifest.json` | Okabe-Ito triple-format charts (`.png` + `.svg` + `.pdf` Type-42 fonts) with unconnected Z-intervals, 3-column paginated raw grids, equal-aspect Obs-vs-Fitted + studentized Q-Q, log10 progression strata, and verified per-facet `cohort_id` digests. |
| **5. `report_verify`** | `output/analysis_report.md`, `output/claim_manifest.json`, `output/pipeline_ledger.json`, `output/verification_audit.json`, `output/result.json` | Single-source `<!--m:metric_id-->` & typed `$metric`/`$evidence` bindings; parent-first closed-schema projection (`$ref`/`allOf`/`anyOf`/exclusive `oneOf`/`const`); PNG `IDAT` zlib + SVG XML + PDF `/Type /Page` verification; 4 orthogonal status dimensions. |

---

## 5. Limitations & Honest Failure Boundaries

- **Tabular & Relational Scope**: Built for structured tabular files and relational SQLite databases. Raw unstructured tensors, waveforms, or free-text corpora require upstream feature extraction.
- **Statistical Scope**: Covers univariate/grouped parametric & non-parametric inference, pairwise contrasts, rank/linear correlations, scaled-SVD multivariable OLS with HC3 & CR1 cluster-robust inference, and grouped-CV linear/log/interaction comparisons. Generalized linear mixed models (GLMM), survival models (Cox PH), or causal IV estimators require dedicated extensions.
- **Zero-Fabrication Degradation**: On corrupt databases, failed explicit SQL queries, missing inputs, empty tables, or aliased/collinear predictors, the engine logs explicit exception codes, emits `null` unidentifiable estimates rather than synthetic numbers, preserves partial artifacts, and sets `status` to `"partial"`.
