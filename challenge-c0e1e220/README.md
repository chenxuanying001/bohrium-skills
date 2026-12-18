# 统计分析与结果解读

先看 `SKILL.md` 的最短流程。已有输入时按题目选择参数。独立验收可在作品根目录执行 `python3 -B examples/check_v5.py`，该测试使用合成材料，不依赖网络。

同一个质量字段在两张表里可能分别以 g 和 mg 记录。模型拟合正确也可能把斜率解释错三个数量级。另一类错误是仅凭数据行数、列名和部分样本相符就写成已经确认原始版本。

把结构化字段字典与真实文件、表和字段绑定，识别列表式、映射式与嵌套字段声明。没有唯一匹配时不把某张表的单位分发到其他表，明确冲突的字段保留未决。将字段档案、回归系数、报告中的增量与置信区间按同一单位解释。结构检查用于了解观测粒度，不能代替来源文件校验。

先确定分组、响应与比较目标，再核对缺失、前提和异常。两两对比保留效应、方向、区间与不同校正族。回归同时给出边际关联、调整后斜率与适当的误差估计。根据设计报告异方差稳健或聚类区间，避免把观察性关联解释为干预效果。

另见 `examples/test_sqlite.py` 和 `references/harbor_contract_and_hygiene.md`。

下文列出主要模块、依赖和命令参数。示例中的文件名与字段仅用于说明，实际取值由输入决定。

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
├── SKILL.md                                   # 调用入口、操作顺序与验收条件
├── README.md                                  # 依赖、参数、输出和本地测试
├── SUBMISSION.md                              # 任务背景、方法、效果及局限
├── GITHUB_URL.txt                             # 本题的公开目录链接
├── scripts/
│   ├── assumption_and_stats.py                # 统计假设、估计值和区间
│   ├── contract_guard.py                      # 输出字段、证据与最终状态检查
│   ├── data_loader.py                         # 数据读取及按文件和表匹配字段字典
│   ├── package_audit.py                       # 本地包结构、文件类型与大小检查
│   ├── self_benchmark.py                      # 本地合成案例回归测试
│   └── stats_toolkit.py                       # 统计命令行入口和报告
├── examples/
│   ├── check_v5.py                            # 同名字段的单位隔离和冲突
│   ├── minimal_synthetic_example.md
│   └── test_sqlite.py                         # 使用本地 SQLite 的运行示例
└── references/
    ├── harbor_contract_and_hygiene.md
    └── statistical_decision_rules.md
```

## 3. Quickstart Usage & Status / Replay Semantics

### A. 1-Command Harbor Pipeline (`stats_toolkit.py run`)

```bash
# Optional schema/header preflight (zero bulk table loading) when candidate bindings are ambiguous:
python3 scripts/stats_toolkit.py preflight --case /input/case.json

# Single invocation: checkpoint -> exact mirror verification -> stats -> pre-plot commit -> PNG+SVG figures -> finalize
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


## Additional standalone example

Run `python -B examples/test_sqlite.py` to check two generated SQLite fixtures against independent one-way ANOVA, least-squares coefficients, interval scaling and held-out cluster accounting.

## 核对分组分母和检验范围

`statistical_results.json` 中每个数据集的 `group_comparisons` 按响应列列出 `group_accounting`。先确认 `n_input` 等于 `n_group_missing` 加各组 `n_total`。再核对每组 `n_total = n_valid + n_missing`。空白或空值组名归入未分组，已分组的缺失、非数值及无穷响应才记入组内缺失。`analysis_report.md` 的 `Group denominators before testing` 表可按指标独立复算这些数字。

若 `groups_without_finite_response` 非空，保留该组及其他组的描述统计，三组总体检验不能自行缩减为两组。`planned_family_size_m` 与 `testable_family_size_m` 分开核对。必做检验不可估时，命令返回 2 表示本轮未全部完成，需检查日志和结果状态。保留有依据的其他指标及其区间，向读者说明缺失集中在哪组。若工单明确只比较某两组，应按预先指定的人群重新定义分析范围并写明筛选依据。程序无法从表中发现完全没有记录的设计组，需对照研究方案。缺失机制和独立性均需额外证据。

`python3 -B examples/check_stability.py` 用隔离目录执行完整分组分析，检查两个指标的分母、检验族、报告和部分完成状态，再检查颠倒行序、非有限值、空白组名和单条记录等情形。
