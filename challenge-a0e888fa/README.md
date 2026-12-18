# 科研数据清洗与处理

先看 `SKILL.md` 的最短流程。独立验收可在作品根目录执行 `python3 -B examples/check_dictionary.py`，该测试使用合成材料，不依赖网络。

## 从字典行到长表规则

一张表可能只有地点、指标、数值和单位四列。若字典为每种指标各写一行，指标名就应选择不同的换算和检查规则。操作时先查看 `run` 返回的 `draft_metric_binding`，其中 `sources` 记录字典位置，`source_rows_by_metric` 在去重前按原表计数，`unresolved` 是有记录但无规则的标签，`unused` 是在本批数据中没有出现的字典项。工作目录中的 `cleaning_spec.draft.json` 含完整规则和匹配明细。下列为示意字典。

```csv
metric,target_unit,max_value,decimal_places,qc_violation_policy,invalid_tokens
T,°C,100,2,nullify_invalid,
C,mg/L,2000 µg/L,3,nullify_invalid,-888
```

示例中 C 的上限换算为 2 mg/L。2000 µg/L 写为 2.000，2000.1 µg/L 在舍入前已超限，按字典置空并记录原因。若误把上限单位写成 kg，预检会中止。长表上下界仅支持内置的正比例或正斜率仿射换算。自定义标定请先按工单换到目标单位并记录依据。

仅在所有待追加表共用唯一一组指标、值、单位列，且至少一个标签精确命中字典时自动编译。支持 `metric`、`metric_id`、`metric_code` 或 `指标` 等字典表头，以及结构化的 `metrics` 映射。字段重名、别名、多个值列或多表异构时应检查草案并显式配置。缺少目标单位或同一指标存在不同规则时须先核对原文。若标签仍无法匹配，保留原始记录并在报告中列为异常。检查 `review` 之后按工单确认复合键。汇总条目切勿当作个体记录。

汇总表常同时出现全角字符、兼容单位字形和多种量纲。若把两种指标共用的地点当成完整键，合并时会丢行。若把 0 当成统一的状态，温度换算、原始零与显示舍入就无法区分。

只在显式单位字段和测量后缀中替换有限的单位兼容字符，不对整张表应用会改变上标、正负号和编码的宽泛转换。指标切换时使用各自规则，在显示舍入前检验阈值。内嵌单位和辅助列不同且未声明优先级时保留原值并隔离冲突。跨指标共用去重键时停止该次合并，保留前一版可用表供复核。质量报告把不同指标的行数、状态和原表位置拆开，逐格日志保留原文字形。

主键和单位必须来自字典和工单，未知的替换或真实缺测不自动插值。汇总行仅用于授权的核对，不参与个体层面的推断。

另见 `examples/test_long.py`。合并前先按实际记录粒度审定主键。

下文列出主要模块、依赖和命令参数。示例中的文件名与字段仅用于说明，实际取值由输入决定。

Rule-driven, 50-digit `Decimal`-backed scientific table cleaning, unified table-role & keyed-join coverage accounting, immutable source-unit harmonization, composite primary-key deduplication, component-scoped subtotal/QC auditing, and full-disk SHA-256 & snapshot-reconciled quality reporting Skill for AI Agents and scientific data engineering pipelines.

---

## 1. Directory Structure

```text
.
├── SKILL.md                                   # 调用入口、操作顺序与验收条件
├── README.md                                  # 依赖、参数、输出和本地测试
├── SUBMISSION.md                              # 任务背景、方法、效果及局限
├── GITHUB_URL.txt                             # 本题的公开目录链接
├── scripts/
│   ├── cleaning_engine.py                     # 单位转换、数值解析、去重和状态记录
│   ├── contract_guard.py                      # 输出字段、证据与最终状态检查
│   ├── data_toolkit.py                        # 清洗命令行入口
│   ├── ingest_profiler.py                     # 检查原表、字段与初始清洗配置
│   ├── package_audit.py                       # 本地包结构、文件类型与大小检查
│   ├── quality_reconciler.py                  # 核对交付行数、状态和质量统计
│   └── self_benchmark.py                      # 本地合成案例回归测试
├── examples/
│   ├── check_dictionary.py                    # 指标字典、跨单位阈值和无法匹配的标签
│   ├── check_stability.py                     # 负数代码、真负值和舍入边界
│   ├── check_v5.py                            # 单位转换、零值状态和异常键
│   ├── minimal_example_input.json
│   ├── minimal_example_output.md
│   └── test_long.py                           # 多指标长表运行示例
└── references/
    ├── cleaning_spec_reference.md
    ├── edge_cases_and_harbor_playbook.md
    └── scientific_cleaning_rules.md
```

---

## 2. Environment & Dependencies

- **Python**: `>= 3.10` (compatible with Python `3.10`, `3.11`, and `3.12`)
- **Zero-external-dependency core**: `ingest_profiler.py`, `cleaning_engine.py`, `quality_reconciler.py`, and `contract_guard.py` run on Python's standard library (`csv`, `decimal`, `sqlite3`, `hashlib`, `html.parser`, `datetime`, `zoneinfo`, `json`, `re`), supporting CSV/TSV/semicolon/pipe/whitespace tables, Markdown pipe tables, HTML tables, JSON/JSONL, read-only SQLite, and SVG audit/stratum charts out of the box.
- **Optional preinstalled scientific libraries (auto-detected)**:
  - `pyyaml` (`yaml`): Parses `.yaml`/`.yml` dictionaries, workorders, overlays, and `environment/resources.yaml`.
  - `openpyxl`: Reads `.xlsx`/`.xlsm` workbooks (inspecting both formulas/number formats and cached values).
  - `matplotlib`: Renders 180-DPI `qc_audit_summary.png` and optional `stratum_evidence_plot.png` alongside their `.svg` files.
  - `pymupdf` or `pdfplumber`: Extracts text and tables from optional reference `.pdf` files.

Check runtime health:

```bash
python3 -B scripts/data_toolkit.py self-check
```

---

## 3. Standard CLI Reference

### A. Harbor Container 4-Step Workflow (`run` -> `preflight` -> `clean` -> `finalize`)

```bash
# Step 1: Non-destructive result.json checkpoint + unified table inventory + draft & overlay in /app/work
python3 -B scripts/data_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output

# Step 2: Confirm /app/work/cleaning_overlay.json against task.md & workorder, then validate all rules in one response
python3 -B scripts/data_toolkit.py preflight \
  --case /input/case.json \
  --spec /app/work/cleaning_spec.json \
  --overlay /app/work/cleaning_overlay.json \
  --work /app/work

# Step 3: Stage in unique temp dir, verify full-disk parity, and atomically commit generation + evidence_index.json
python3 -B scripts/data_toolkit.py clean \
  --case /input/case.json \
  --spec /app/work/cleaning_spec.json \
  --overlay /app/work/cleaning_overlay.json \
  --work /app/work \
  --output /app/output

# Step 4: Bind pointers/scopes via /app/work/agent_patch.json and validate exact final serialized result.json bytes
python3 -B scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --provenance /app/output/input_manifest.json \
  --evidence-index /app/work/evidence_index.json \
  --output-root /app/output \
  --strict
```

### B. Standalone Mode (Without a Harbor `case.json`)

```bash
python3 -B scripts/data_toolkit.py profile --input ./raw_data_dir --out ./work_dir
python3 -B scripts/data_toolkit.py clean --standalone --spec ./work_dir/cleaning_spec.json --inputs ./raw_data_dir --work ./work_dir --output ./cleaned_out
python3 -B scripts/data_toolkit.py reconcile --cleaned ./cleaned_out/cleaned_data.csv --report ./cleaned_out/quality_report.json
```

### C. Streaming Read-Only SQLite Extraction (`query-sqlite`)

```bash
python3 -B scripts/data_toolkit.py query-sqlite \
  --db ./raw_data_dir/archive.sqlite \
  --sql "SELECT sample_id, batch_id, value, unit FROM measurements ORDER BY sample_id" \
  --out ./cleaned_out/query_result.csv \
  --work ./work_dir
```

*(Streams results over a `mode=ro` URI, disambiguates duplicate column aliases against the full output namespace, verifies unchanged DB SHA-256 before publishing CSV or `.provenance.json`, records `output_csv_sha256` and `sql_null_counts` vs `empty_string_counts`, and invalidates stale success metadata on any failure class.)*

---

## 4. Published Output Artifacts Under `--output`

| Artifact | Content & Verification Scope |
| --- | --- |
| `cleaned_data.csv` (or custom `output_csv_name`) | Canonical cleaned table matching Data Dictionary schema; path preflighted against traversal and input collisions. |
| `cleaned_data_annotated.csv` | Full 7-state audit table adding `__record_id__`, `<col>__status`, `<col>__censor_limit`, `<col>__dispersion`, `__is_summary_row__`, `__rounded_to_zero_cols__`, `__exact_affine_zero_cols__`, `__shifted_from_zero_cols__`, `__censor_meta_json__`, `__dispersions_json__`, `__qc_flags__`, and `__source_locator__`. |
| `table_coverage.json` & `quarantined_rows.json` | Per-table suggested role, confirmed operation, selection rationale, and row-fate accounting; malformed ragged or non-list records quarantined with raw excerpt and physical line span. |
| `raw_snapshot.jsonl` & `cell_provenance_ledger.jsonl` | Pre-clean canonical record snapshot (distinguishing explicit `null` vs missing JSON key) and per-cell modification ledger cross-checked cell-by-cell against disk CSVs. |
| `conversion_ledger.json` | Immutable `raw_unit -> target_unit` ledger distinguishing `unit_normalization_1to1`, `dimensional_unit_conversion`, and `custom_same_unit_calibration`, with rational affine coefficients and 50-digit `unrounded_cleaned_value`. |
| `duplicate_resolution.json` & `qc_findings.json` | Duplicate-group resolution trail (including complementary dispersion donor provenance) and QC / component-scoped subtotal / uncertainty findings. |
| `quality_report.json` & `quality_report.md` | Field-level 7-state and 4-zero counts, `published_output_rows` vs `analytical_detail_rows`, SHA-256 `evidence_digests`, and Markdown tables verified cell-by-cell against JSON. |
| `generation_commit.json`, `applied_cleaning_spec.json`, `input_manifest.json`, `run_provenance.json` | Atomic generation commit marker with per-file SHA-256 inventory, exact serialized effective spec, and raw input immutability manifest. |
| `qc_audit_summary.svg`/`.png` & optional `stratum_evidence_plot.svg`/`.png` | 7-state breakdown chart plus opt-in stratum evidence plot (`render_stratum_plot: true`) showing published `± dispersion` and directional censor bounds. |

---

## 5. Known Boundaries & Self-Tests

- **Boundaries**: Does not impute missing/invalid values or infer population parameters on aggregate tables; requires explicit `mw_g_per_mol` (with optional `mw_unit`) for molar-to-mass conversions and explicit `ppm_basis` (`"aqueous"` or `"mass"`) for dimensionless `ppm`/`%` cross-basis bridges; custom JSON Schema validator covers Draft-07/2020-12 core keywords (`$ref`, `allOf`/`anyOf`/`oneOf`, `if`/`then`/`else`, `dependentRequired`, `prefixItems`/`items`, `const`/`enum`, numeric/string/array/object bounds) and reports unsupported keywords explicitly; `package_audit.py` performs heuristic secret-pattern scanning.
- **Run Self-Tests** (the complete suite additionally checks PNG rendering and needs matplotlib):
  ```bash
  python3 -B scripts/self_benchmark.py
  python3 -B scripts/package_audit.py
  ```


## Additional standalone example

Run `python -B examples/test_long.py` for an isolated mixed-metric check. The inline overlay is a reusable schema example. All input and output files are temporary.

## 如何区分负值与缺失码

按工单对数值列或 `metric_rules` 中的单个指标声明 `missing_tokens`、`invalid_tokens` 和 `not_detected_tokens`。以字符串数组提供原码，避免十进制精度丢失。先确认 `-999`、`-9999`、`-99999` 是否允许作缺失标记。有真实测量值可能恰好等于这些数时设置 `"disable_negative_sentinels": true`。不同状态不应声明相同的数值代码。

精确词表匹配优先。对剩余的无歧义单值，按解析后的十进制数与代码比较，再做单位换算、范围检查和显示舍入。数值等价判断不套用到标识符、字符串列、删失区间或均值带误差的组合表达式。逗号含义不明时先查 `number_locale`。将日志中 `faults_detected` 含 `numeric_code_equivalence:` 的行按原文件、行号、列名与注释表联查。遇到显示值与缺失码相同的情形，以状态列和原值为准。复跑时始终读取原表。

用 `python3 -B examples/check_stability.py` 重跑 16 条长表记录与 5 个边界检查。测试会创建隔离目录，依次执行 `run`、`clean` 并回读主表、注释表和逐格日志。
