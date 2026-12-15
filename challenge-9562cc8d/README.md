# `sci-dataviz-publication-skill` — 科研数据可视化、图元级对账与契约闭环工具包

本提交包实现了一个面向科研数据分析与投稿级图表交付的 Agent Skill，将原始 **SQLite 数据库**或 **CSV / TSV / JSON / Parquet 数据表**确定性地转化为**固定期刊栏宽矢量与高清图件（`PDF` + `SVG` + `350 DPI PNG`）**、**零外部 Skill 依赖的独立复现脚本（`plot_reproduce.py`）**、**逐面板独立核验的统计图注（`figure_caption.md`）**、**选型理由与反模式拒绝清单（`chart_decision.json`）**以及**七门禁 SVG 图元级与版式无重叠审计报告（`figure_audit.json`）**。

---

## 1. 目录结构

```text
sci-dataviz-publication-skill/
├── SKILL.md                                  # Agent 运行主规约与单计划 4 步工作流（含 YAML Frontmatter）
├── SUBMISSION.md                             # 参赛作品说明（好任务 / 好作品 / 好效果 及合成基准与导出变异证据）
├── README.md                                 # 完整依赖、命令行接口、方法说明、限制与自检手册
├── scripts/
│   ├── contract_guard.py                     # Harbor 契约守卫：JSON Pointer 归属追踪、递归闭合投影、统一完成门禁
│   ├── data_profiler.py                      # SQLite 外键/粒度解析、高精度 Decimal 快照多重集对账、清洗前原始重复簇审计
│   ├── chart_recommender.py                  # 任务计划生成（analysis_plan.json）、统一命名检验与列缩放 SVD+HC3 推断
│   ├── pub_plotter.py                        # 发表级 Matplotlib 渲染引擎、OBB 防重叠版式、三栏视觉样张与独立复现脚本生成
│   ├── figure_auditor.py                     # 七门禁自动化成图核验（PDF字体流、DPI、OBB版式、色盲/SVG符号、SVG图元对账、逐面板图注、隔离复跑）
│   ├── viz_toolkit.py                        # 统一单计划多图编排 CLI（inspect / run / recommend / plot / audit / self-check）
│   ├── self_benchmark.py                     # 纯文本合成 SQLite 回归、契约生命周期与 10 项真实导出文件变异检出基准
│   └── package_audit.py                      # 提交包合规审计（纯 UTF-8 文本、零二进制、文件数/大小与零密钥扫描）
├── references/
│   ├── chart_selection_matrix.md             # 图表选型矩阵（含无连线横截面分层、水平多指标轮廓、HC3 系数图）与反模式黑名单
│   ├── journal_export_specs.md               # 期刊栏宽预设、Type 42 字体流核验、OBB 版式与改编高亮度差色盲调色板规范
│   └── statistical_annotation_guide.md       # 误差线严格定义、统一命名双轨检验、列缩放 SVD+HC3 回归与逐面板图注规范
└── examples/
    ├── minimal_case.json                     # 合成最小输入契约示例（显式标注为示意示例）
    └── example_walkthrough.md                # 完整单计划命令行调用步骤与七门禁示意输出说明
```

---

## 2. 运行环境与独立复现脚本依赖要求

- **Python 版本**：Python `>= 3.10`（已在 Python `3.12` 实测验证）
- **核心工具链科学计算栈**（对应 Harbor `scientific-python` 与 `SQLite` 标准资源）：
  - 标准库：`sqlite3`, `json`, `csv`, `decimal`, `ast`, `hashlib`, `subprocess`, `tempfile`, `xml.etree.ElementTree`
  - 必选第三方库：`numpy >= 1.24`, `pandas >= 2.0`, `scipy >= 1.10`, `matplotlib >= 3.7`, `Pillow >= 10.0`（用于光栅尺寸/边缘像素核验与三栏无障碍视觉联系表生成）
  - 可选增强库（`self-check` 自动预检并支持无损回退）：`jsonschema`（若未安装，`contract_guard.py` 自动启用内置完整递归 JSON Schema 校验器）、`PyYAML`（解析 `environment/resources.yaml`，未安装时启用内置键值解析器）、`pyarrow` / `fastparquet`（仅当输入为 `.parquet` 时需要）
- **生成的独立复现脚本（`plot_reproduce.py` / `<stem>_reproduce.py`）依赖**：
  - 仅依赖 Python 标准库 + `numpy`, `pandas`, `scipy`, `matplotlib`（**零本 Skill 目录依赖、无需 `Pillow` 或 `PyYAML`**，支持在任意隔离工作目录通过 `python plot_reproduce.py --data <PATH> --out-dir <DIR>` 校验源数据 SHA-256 并动态重算重绘 `.pdf` / `.svg` / `350 DPI .png`）。

快速预检当前运行环境、JSON Schema 校验后端与字体字形状态：

```bash
python scripts/viz_toolkit.py self-check
```

---

## 3. 核心脚本调用手册

### 3.1 标准单计划全链路执行（Harbor 推荐工作流）

```bash
# 1. 建立初始检查点、探测 SQLite/快照资产并生成可编辑的 /app/work/analysis_plan.json
python scripts/viz_toolkit.py inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output

# 2. 按计划一次性执行全部 SQL、统计汇总、多图渲染、三栏视觉联系表与七门禁图元审计
python scripts/viz_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output \
  --plan /app/work/analysis_plan.json

# 3. 合并定制结论补丁并通过统一完成门禁（指针归属 + 图件审计 + 路径语义包含 + 最终 Schema 校验）
python scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output \
  --work /app/work
```

`viz_toolkit.py run` 亦支持直接命令行参数覆盖：`--data`, `--table`, `--sql`, `--intent`, `--chart-type`, `--x`, `--y`, `--group`, `--facets`, `--figure-stem`, `--title`, `--journal-preset {single_col,one_half_col,double_col}`, `--dedup-policy {preserve_and_flag,drop_exact,drop_feature_duplicates}`。

### 3.2 模块化独立调用

1. **契约初始化与数据源发现**：
   ```bash
   python scripts/contract_guard.py init --case /input/case.json --result /app/output/result.json --work /app/work
   python scripts/contract_guard.py discover --case /input/case.json --out /app/work/discovered_assets.json
   ```
2. **数据质量、精确多重集对账与原始/清洗后重复簇剖析**：
   ```bash
   python scripts/data_profiler.py --data /path/to/dataset.db --out-clean-csv /app/output/cleaned_data.csv --out-report /app/output/data_audit_report.json
   ```
3. **图表选型与反模式拒绝推演**：
   ```bash
   python scripts/chart_recommender.py --data /path/to/dataset.db --intent auto --out /app/output/chart_decision.json
   ```
4. **单图定制出图并写入工作区交付注册表（注意 `--out-dir` 参数）**：
   ```bash
   python scripts/viz_toolkit.py plot \
     --data /path/to/dataset.db \
     --decision /app/output/chart_decision.json \
     --figure-stem figure_custom \
     --out-dir /app/output \
     --work /app/work \
     --case /input/case.json
   ```
   （注：若显式传入 `--decision` 但文件不存在，`plot` 将明确报错退出，绝不静默回退至自动猜图。）
5. **七门禁 SVG 图元级与版式核验**：
   ```bash
   python scripts/figure_auditor.py --manifest /app/output/plot_manifest.json --out /app/output/figure_audit.json
   ```

---

## 4. 关键方法与异常处置边界

| 常见问题场景 | 工具链自动识别与处置机制 |
| :--- | :--- |
| **契约默认值假完成与二次覆盖丢失** | 在 `/app/work/generation_state.json` 持久化每个 JSON Pointer 的归属（`contract_constant` / `computed` / `authored`）；未绑定证据的骨架默认值（`0`/`false`/`""`/`[]`）永不视为完成，真实实测 `0` 与 `false` 凭归属放行；二阶段自动刷新 `computed` 面板列表同时保护 `authored` 人工补丁。 |
| **单题多图诉求（如品种对比 + 相关矩阵）** | `inspect` 自动从题面拆解全部图件作业写入 `analysis_plan.json`（不会被通用评分说明或单一相关矩阵词条吞掉分组对比），`run --plan` 在同一清洗源上一次生成并注册全部图件。 |
| **横截面分层误连折线/伪造丝带** | 对龄期等横截面分层（`cross_sectional_stratum_points`）采用无连线独立分层位置、原始散点、中位数短横与独立 Mean ± 95% CI（单样本 $n=1$ 节点省略区间棒并以空心符号单列），绝不跨独立样本队列插值连线。 |
| **高维多量纲特征拥挤（如 13 维标志物）** | 采用**水平 13 行无连线品种点-区间标准化轮廓图**（合并样本标准差 $s_{\text{pooled}}$ + 逐点 95% $t$-CI、零参考线、顶部外置共享图例）+ 原单位独立纵轴雨云子图；`13×13` 热力图严格按 `PuOr` 单元格实际相对亮度选择 `#000000` / `#FFFFFF`（WCAG 对比度 $\ge 4.58:1$）。 |
| **SQLite 快照精度丢失与自定义 SQL 粒度** | 采用精确 `Decimal` 规范化与一对一列映射对账，严格区分“全列多重集一致”与“子集投影一致”；显式记录自定义 SQL 输出粒度，且 `drop_exact` 仅剔除清洗前原始字节/令牌完全相同的记录。 |
| **图面内部文字重叠与图例错位** | 渲染阶段与 SVG 审计阶段双重测量全部轴刻度、标题、批注、图例的二维有向包围盒（2D OBB / SAT 分离轴定理），并生成 `Original / CIE L* Grayscale / Deuteranopia` 三栏视觉检查表。 |

### 适用边界与限制说明
- 本工具聚焦二维静态发表级科研统计与多变量诊断图（单栏至双栏多面板组合）；不包含三维体渲染（3D VTK/WebGL）或 GIS 地理底图。
- 源数据未提供物理单位且无配套数据字典时，忠实标注 `unit unspecified` 并在异常清单记录 `unspecified_units_in_source`；样本量不足（$N < 3$）或零方差导致正态 Q-Q 不可用时，显式渲染 `Normal Q-Q Diagnostic Unavailable` 面板并在图注同步声明，绝不把样本序号伪造为理论正态分位数。

---

## 5. 本地自检与提交合规验证

```bash
# 1. 运行纯文本合成 SQLite 回归、契约生命周期与 10 项真实导出变异检出基准（自动清理临时二进制）
python scripts/self_benchmark.py

# 2. 校验提交目录纯 UTF-8 文本、文件大小、零二进制与零密钥合规性
python scripts/package_audit.py .
```


## Revision 4 · offline verification

Run `python -B examples/test_sqlite.py` to reproduce grouping and regression examples with panel-level sample verification. The cache test replaces a PNG only inside a fresh temporary example directory and checks that a rerun restores a valid export.
