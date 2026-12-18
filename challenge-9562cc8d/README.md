# 科研数据可视化

先看 `SKILL.md` 的最短流程。已有输入时按题目选择参数。独立验收可在作品根目录执行 `python3 -B examples/check_v5.py`，该测试使用合成材料，不依赖网络。

图表分析中常见的错误是图里已经筛选了人群，摘要、导出表和图注仍在引用原总体。另一类错误是多指标概览把组总数直接当成每个点的有效样本数。两种错误都可能通过普通格式检查。

第一项绘图任务定义主分析总体。只要该项单独指定 SQL 或重复规则，就重新生成统计决策、摘要和用于复核的 CSV，同时保留筛选前的记录。其他图仍依照各自设置，逐图给出查询、数据文件和文件摘要。原始分布用均值区间、分布和观测点共同展示。标准化概览按每个特征和分组保存分母、原始均值、标准化均值、有效行和组内缺失行，与画图时记录的标记逐项对照。横轴的标准化区间固定样本中心和尺度，只作逐点描述。

审查图件时从图注回到清单和数据行，先查主分析口径，再核对多重检验范围、图例、字号与矢量输出。统计量、回归系数和原图所用方法分开记录，补充分布图按任务显式安排。

另见 `examples/test_sqlite.py` 和 `references/statistical_annotation_guide.md`。

下文列出主要模块、依赖和命令参数。示例中的文件名与字段仅用于说明，实际取值由输入决定。

本提交包实现了一个面向科研数据分析与投稿级图表交付的 Agent Skill，将原始 **SQLite 数据库**或 **CSV / TSV / JSON / Parquet 数据表**确定性地转化为**固定期刊栏宽矢量与高清图件（`PDF` + `SVG` + `350 DPI PNG`）**、**零外部 Skill 依赖的独立复现脚本（`plot_reproduce.py`）**、**逐面板独立核验的统计图注（`figure_caption.md`）**、**选型理由与反模式拒绝清单（`chart_decision.json`）**以及**七门禁 SVG 图元级与版式无重叠审计报告（`figure_audit.json`）**。

---

## 从热图回到源记录

`statistical_summary.json` 的 `panel_row_index` 按面板给出清洗表文件、列名、`complete_records` 和 `excluded_records`。记录从表头后的第一条数据算起，区间包含两端。`pairs` 列出变量对、方法、共同样本数、系数和 Holm 校正后的概率。先核对该面板的完整子集，再判断相关性。

当共同样本少于 3 个或某列在该子集内是常量，相关系数用 JSON null 和图中 NA 表示。只有可估计的非对角变量对参与 Holm 校正，每对只算一次。图注解释缺测。核验器从源表重新计算，并检查 SVG 标注与显著性符号。完整行分析仍可能有选择偏差，相关性不能证明因果关系。

在作品根目录执行 `python3 -B examples/check_stability.py`，也可从任意目录传入脚本完整路径。测试在临时目录创建 SQLite 数据库，依次检查计划、出图、独立重绘、图注与行号，再分别改动相关系数和校正概率。

## 1. 目录结构

```text
.
├── SKILL.md                                   # 调用入口、操作顺序与验收条件
├── README.md                                  # 依赖、参数、输出和本地测试
├── SUBMISSION.md                              # 任务背景、方法、效果及局限
├── GITHUB_URL.txt                             # 本题的公开目录链接
├── scripts/
│   ├── chart_recommender.py                   # 根据数据角色与问题选图
│   ├── contract_guard.py                      # 输出字段、证据与最终状态检查
│   ├── data_profiler.py                       # 来源表、字段与缺失情况
│   ├── figure_auditor.py                      # 导出图件、标注与质检结果
│   ├── package_audit.py                       # 本地包结构、文件类型与大小检查
│   ├── pub_plotter.py                         # 绘制面板，记录分组与逐点统计信息
│   ├── self_benchmark.py                      # 本地合成案例回归测试
│   └── viz_toolkit.py                         # 可视化命令行入口与逐图数据选择
├── examples/
│   ├── check_v5.py                            # 筛选后的主表、图和摘要行数
│   ├── example_walkthrough.md
│   ├── minimal_case.json
│   └── test_sqlite.py                         # 使用本地 SQLite 的运行示例
└── references/
    ├── chart_selection_matrix.md
    ├── journal_export_specs.md
    └── statistical_annotation_guide.md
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


## Additional standalone example

Run `python -B examples/test_sqlite.py` to reproduce grouping and regression examples with panel-level sample verification. The cache test replaces a PNG only inside a fresh temporary example directory and checks that a rerun restores a valid export.
