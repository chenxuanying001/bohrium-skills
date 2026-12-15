# 提交说明：科研多步骤数据分析编排与同源数字核验 Skill (`sci-multistep-analysis-orchestrator`)

---

## 一、好任务：这道题解决什么真实问题，为什么值得做

在真实科研工作流中，研究人员交付给 AI Agent 的通常不是单一的算法函数题，而是一套跨越 **“多表/多格式数据导入 $\rightarrow$ 字段字典与量纲对齐 $\rightarrow$ 缺失/重复/异常清洗 $\rightarrow$ 统计前提检验、对比度与回归建模 $\rightarrow$ 出版级图表绘制 $\rightarrow$ 组会/论文报告撰写与契约交付”** 的有状态多步骤链条。

基础大模型或临时手写单次脚本（Ad-hoc Script）在这一链条上存在五类高频且致命的失真风险：

1. **SQL 执行与来源脱节、多表连接静默丢行或错连**：对 SQLite 多表盲目执行 `INNER JOIN` 导致外键孤儿记录静默丢失，或在无显式外键约束时误按同名代理主键 `id=id` 错位连接；伴随 CSV/`.data` 快照存在跨版本勘误、列重排或类别标签互换时漏做逐列字典对账。
2. **多粒度重复混淆、流式文本与区域小数点静默篡改**：盲目调用 `df.drop_duplicates()` 把不同样本编号的合法实验复孔或纵向重复受试者（`subject_id`）误删，或反过来让 SQLite 自增代理主键掩盖全特征重复观测簇；行内稀疏混合单位（如 `<10%` 行含 `g/L`）漏换算，欧洲逗号小数 `"1,5"` 被盲目去逗号拼接成 `15`。
3. **检验估计量不匹配、辛普森悖论失察与病态矩阵伪显著**：未经正态性与方差齐性检验直接套用等方差检验，缺少原始量纲两两对比度置信区间与匹配事后检验（Tukey–Kramer / Games–Howell / Dunn）；对跨品种合并相关与组内相关方向反转（Simpson's Paradox）无预警；多元回归遇到非线性龄期效应或完全共线性时缺乏分组交叉验证（Grouped CV）与奇异值秩诊断。
4. **图表分面样本量错配与连线误导**：用不相关特征间的折线连接标准化均值，或把全局样本量套用到含局部缺失值、空组（`n=0`）、单样本组（`n=1`）的子图分面上，掩盖真实入图队列。
5. **正文、表格与契约“数字不同源”及上游脏检查点静默复用**：手写报告和补丁易出现四舍五入漂移或越界写入 `additionalProperties: false` 封闭契约；上游清洗/计划变更后单跑下游阶段若不校验全链路血缘，会导致新旧产物混杂。

因此，将科研多步骤分析固化为 **“实际执行 SQL 双游标重放对齐、Stage 1 严格不可变与全链路血缘检查点可断点恢复、分面级队列摘要逐一核验、报告与契约通过类型化指标绑定从单一真值库回填”** 的可复用 Skill，具有显著的科研工程价值。

---

## 二、好作品：方案与 Skill 架构、关键流程、输入输出及适用条件

### 1. 模块化五阶段有状态 DAG 与四维正交核验架构

本作品实现了纯 Python 模块化确定性多步骤分析引擎（`scripts/pipeline_toolkit.py`、`dag_stages.py`、`stats_engine.py`、`plot_engine.py`、`consistency_verifier.py`、`contract_guard.py`），将完整科研分析拆解为 5 个带全链路 SHA-256 血缘校验的独立阶段：

- **Stage 1 — 实际执行 SQL 重放等价、字典绑定双源对账与物理行号流式导入 (`ingest_align`)**：
  - 完整读取 `/input/case.json`、**全文 `/input/task.md`（零截断）** 及 `environment/resources.yaml`，支持 `preferred_authority`（`"sqlite"` / `"tabular"`）；显式输入缺失或用户指定只读 SQL 失败时诚实报错降级，绝不静默滑落到其他无关表。
  - SQLite 多表支持显式复合 `FOREIGN KEY` 与词干校验逻辑维表连接（`<stem>_id -> lookup.id`，自动以 `ROW_NUMBER()` 子查询消解维表重复键并按主键/`rowid`/全列确定性 `ORDER BY`），直接执行写入 `/app/output/sql_execution_log.json` 的 `effective_analytical_sql` 并完成双游标重放字节级一致性校验。
  - 伴随 CSV/`.data`+`.names` 快照按数据字典逐列绑定对账，同步核查列覆盖、列顺序、精确容差（`1e-12`）与宽松容差（`1e-4`）数值差异及分类标签一致性，全量差异行号无截断导出至 `/app/output/reconciliation_discrepancies.json`；流式 `_PhysicalLineStream` 保留跨行引号字段、空白行物理行号、短行/超长行告警、区域小数点守卫（`"dot"` 模式下隔离 `"1,5"` 严禁误拼为 `15`）及逐单元格行内单位换算。
- **Stage 2 — Stage 1 严格不可变与四粒度（主键/聚类簇/观测复孔/预测变量）清洗账本 (`clean_audit`)**：
  - **Stage 1 产物 100% 不可变**：清洗后类型覆盖仅写入 `stage2_cleaning_ledger.json`（`cleaned_dtype_overrides`），由共享读取器 `read_cleaned_analytical_table` 统一消费，彻底杜绝数值编码分组（`1, 2, 3`）触发上游 SHA 失效。
  - 四粒度键分离：严格区分唯一代理主键（`id_columns`）、纵向受试者/批次依赖簇（`cluster_columns`，完整保留不误删）、全观测复孔签名（`replicate_signature_columns`，全量簇导出至 `/app/output/duplicate_clusters_full.json`）与同配方跨批次结果分歧（`predictor_signature_columns`）；`flagged_or_dropped_rows.csv` 同步记录剔除行与 `flag_only` 定义域/IQR/`MAD > 3.5` 标记行（`raw_n - dropped_n == cleaned_n`）。
- **Stage 3 — 估计量匹配对比度、分组交叉验证模型比较与分面级队列摘要 (`stats_infer`)**：
  - **分组推断与匹配事后族**：逐组 Shapiro-Wilk + 中位数中心化 Levene 自动路由至 Student/Welch $t$、Mann-Whitney $U$、One-way ANOVA（配对 **Tukey–Kramer**）、Welch 异方差 ANOVA（配对 **Games–Howell**）或 Kruskal-Wallis $H$（配对 **结校正 Dunn + Holm**）；同步输出原始量纲均值差 95% CI、**Hodges–Lehmann 中位数位移与秩 CI**、有符号 Hedges' $g$、有符号秩双列相关 $r_{rb}$、优越概率 $P(A>B)+0.5P(=)$、全特征合并 Z-score 谱、组内相关与 **辛普森悖论符号反转检测**，以及严格锁定相同检验组与相同检验方法的敏感性复算。
  - **列均衡缩放 SVD 多元回归与分组交叉验证模型对比**：采用缩放 SVD 统一判定设计矩阵秩、零空间可识别性与杠杆值 $h_{ii}$（共线性项、零残差精确拟合或 $h_{ii}=1$ 诚实输出 `null`，绝不伪造 $F=10^{12}$ 或 $p=0$）；同步报告 **HC3** 与 **CR1 配方簇稳健标准误**、**Cook's 距离**（`D > 4/N` 强影响点 1-based 行号）、内部学生化残差、Koenker–BP LM 检验，并在 **零配方跨折泄漏的 5 折分组交叉验证** 上客观对比线性龄期基准 OLS、`log(age)` OLS 与 `log(age) × 水胶比`（`water / total_binder` vs `water / cement` 分母审计）模型的样本外 `held_out_cv_rmse` / `mae`。
  - 为每个统计表与图形分面注册精确的 `cohort_descriptors`（`n`、各组计数、单样本组、空组与行号 SHA-256 摘要）及 `/app/output/canonical_metrics.json`。
- **Stage 4 — 分面队列核验三格式（300 DPI `.png` + `.svg` + `.pdf`）出版级可视化 (`visualize`)**：
  - 采用 **Okabe-Ito** 色盲安全配色与 Type-42 矢量字体：分组拓扑绘制 **非连线标准化区间图**（空组留白、单样本组绘无误差棒空心圆）+ `-log10(BH-FDR p)` 排序柱状图与独立效应量标注列，以及 **3 列宽幅自动分页原始量纲小多图矩阵**；回归拓扑绘制 **等比例尺观测-拟合图（含样本内与分组 CV RMSE）+ 标准化 $\beta$ 森林图 + Cook's $D$ 强影响点标注残差图 + 学生化残差正态 Q-Q 图**，以及 **有符号边际相关点区间图（Pearson Fisher-$z$ + Spearman 种子自助法 CI）+ `log10` 数值轴横断面分层图**。
- **Stage 5 — 父对象优先封闭契约投影、类型化补丁绑定与四维正交核验 (`report_verify`)**：
  - 完整实现 JSON Schema 本地 `$ref`、`allOf`、`anyOf`、严格互斥 `oneOf`（同时校验同级约束）、`const` 与精确类型校验（拒绝 `"false" -> True` 与 `1.7 -> 2`，对非法补丁显式返回退出码 `2` 绝不静默丢弃）；支持 `{"$metric": id}`、`{"$evidence": ptr}` 与 `{{metric:id}}` 类型化真值绑定；独立校验 PNG `IDAT` zlib 数据流、SVG XML 树、PDF `/Type /Page` 结构及四维状态（`execution_status`、`contract_validity`、`required_answer_coverage`、`evidence_integrity`）。

### 2. 残差工作流调用方式与适用边界

- **极简 4 步残差闭环**（详见 `SKILL.md`，`inspect` 与 `run-stage 5` 零 `matplotlib` 加载，`<15ms` 落盘初始检查点）：
  1. `pipeline_toolkit.py inspect`：导出 `plan_proposal` 与 `required_answer_inventory`，对照全文 `task.md` 按需锁定 `analysis_plan.json`
  2. `pipeline_toolkit.py run`：执行 5 阶段 DAG，仅输出尚未自动映射的 `unresolved_required_pointers`
  3. 编写类型化绑定的 `/app/work/agent_patch.json`（用 `$metric` / `$evidence` 消除手抄数字误差）
  4. `pipeline_toolkit.py run-stage --stage 5 --require-complete-answers` + `verify --require-complete-answers`（退出码 `0/1/2/3/4` 语义清晰，脏上游自动提示精确 `--from-stage` 恢复命令）
- **适用边界与诚实降级**：面向结构化科研表格与多表 SQLite 数据库；遇到损坏数据库、显式 SQL 失败、空表、全空/常数列或完全共线性预测变量时，保留局部产物、记录异常码、输出 `null` 不可识别估计并将状态置为 `partial`，绝不编造数据。

---

## 三、好效果：8 组可复现合成基准与全链路回归门禁实测

> **说明**：以下量化结果全部来自提交包内置的纯文本合成基准脚本 `python3 scripts/self_benchmark.py`（在操作系统临时目录动态生成合成测试集并实测，**不冒充平台正式隐藏测试案例得分**，一键复跑 `all_suites_passed: true`）。

| 评估套件（合成基准实测） | 基础单脚本对照 (`naive_adhoc_baseline`) / 典型缺陷 | 本作品 (`sci_multistep_orchestrator` v5.0) 实测指标 | 核心增益机制 |
|---|---|---|---|
| **Suite 1：多表 SQLite 连接、混合单位与同源锚点** | 清洗后 `155` 行（**失真**：`INNER JOIN` 丢 2 条孤儿外键、误删 1 条复孔、漏放 2 条越界与 1 条主键冲突）；混合 `g/L` 未换算致 Control 均值偏离为 **`172.481`** | **`154` 行（与理论真值 `163 - 9 = 154` 100% 吻合）**，Control 均值精准还原为 **`197.795 mg/L`**，报告 **`197` 处数字锚点 + `6` 项结构化声明 0 误差** | `LEFT JOIN` 孤儿键保护 + 行内单位换算 + `claim_manifest` 真值核验 |
| **Suite 2：13 维跨 `1000x` 量纲化学谱、Stage 1 不可变与血缘检测** | 整数列 `target={1,2,3}` 易误作连续变量或改写上游元数据致检查点失效；计划改动后单跑下游静默混用旧结果 | **全覆盖 `13` 项特征 + `78` 对相关 + `13` 项合并 Z-score 谱**；整数 `target` 下 **Stage 1 SHA 100% 不可变**，`run-stage 5` 无缝复用 Stage 1–4；修改计划/输出目录/`task.md` 精确识别最早脏阶段 **`{2, 4, 1}`** | `cleaned_dtype_overrides` 解耦 + `can_resume` 全链路血缘哈希 |
| **Suite 3：150 行形态学双源字典对账与辛普森悖论** | 唯一代理 `sample_id` 掩盖复孔；漏查无表头快照列重排/标签互换；失败 SQL 静默回退读错表 | **唯一主键下精准捕获复孔行 `[102, 143]` 与伴随快照勘误行 `[35, 38]`**，自动检出 **`1` 对跨组/组内辛普森符号反转**，100% 拦截列置换与类别标签互换，失败显式 SQL 零静默回退 | 字典绑定多维快照对账 + 组内相关分解 + 显式 SQL 非滑落守卫 |
| **Suite 4：1,030 行回归分组 CV 模型对比、缩放 SVD 与 Cook's $D$** | 线性龄期模型残差偏态；同配方跨折泄漏虚高 CV；共线性/零残差伪造极端 $F$ 值 | **`N=1030` 检出 `25` 行冗余复孔，`365d (n=1)` 分层 `CI=null`**；零配方泄漏 5 折分组 CV 自动优选 `log_age_x_water_total_binder_ols`（**样本外 RMSE 较线性基准下降 `-3.366 MPa`**）；精准定位 `#70` 强影响点；共线性/零残差诚实输出 `None` | 配方分组 5 折 CV + 列均衡缩放 SVD + CR1 簇稳健推断 + Cook's $D$ |
| **Suite 5：父对象封闭契约投影、互斥 `oneOf`/`$ref` 与坏补丁拦截** | 嵌套 `analyzed_n` 被全局行数覆盖；`oneOf` 重叠分支漏判；非法补丁被静默丢弃仍返回退出码 `0` | 嵌套 OLS `analyzed_n` 精准保持 **`1029`**（不混同全局 `1030`）；严格执行互斥 `oneOf` + 同级约束 + `$ref` + `const`；`"$metric"`/`"$evidence"` 绑定零漂移；**`5/5` 类非法补丁（`"false"`、`1.7`、未知封闭键、负下标等）100% 非静默拦截（退出码 `2`）** | 父证据优先投影 + `_UNMAPPED` 哨兵 + 写入前严格 JSON Schema 校验 |
| **Suite 6：分面级队列摘要（缺失/空组/单样本/`strata>OLS`）与断点恢复** | 局部缺失或 `strata.total_n > reg.n` 触发假阴性；篡改分面摘要或 PDF 漏检 | 含局部缺失、空组 `G_Gamma (n=0)`、单样本组 `G_Gamma (n=1)` 及 `strata (1030) > OLS (1029)` 的 **`13` 个图形分面 100% 核验通过**；分面摘要篡改、缺图与 PDF 截断 **100% 拦截**；断点恢复命中 **`[true, true, true, false, false]`** | Stage 3 `cohort_descriptors` + PNG `IDAT` / SVG XML / PDF 页树校验 |
| **Suite 7：复合外键/无主键表 SQL 重放与物理行号流式 CSV 审计** | 同值域维表歧义错连；跨行引号与空行致行号错位；`"1,5"` 误变 `15`；`<10%` 行内单位漏换算；重复 `subject_id` 被误去重 | 复合外键+冲突维表 **`24` 行 SQL 双游标重放 100% 等价**（无关同值域维表零误连）；稀疏 **`0.130 g/L` 精准换算为 `130.0 mg/L`**；`"1,5"` 安全隔离；纵向重复 `subject_id` 完整保留；`flag_only` 越界与 `MAD > 3.5` 全量入账 | 词干维表解析 + `ROW_NUMBER()` 维表去重 + `_PhysicalLineStream` 流式解析 |
| **Suite 8：31 维高维相关、`GB18030` 中文编码与损坏库降级** | `>12` 维相关矩阵被静默截断；组剔除后缩水静默换检验方法；前导零 `"0001"` 丢失；损坏 SQLite 崩溃 | **31 维特征全量 `465` 对相关无截断覆盖**；敏感性剔除致组样本不足诚实标记 `comparison_available: false`；`GB18030` 中文列 **`73` 处锚点零误差** 且 `"0001"` 完整保留；损坏 SQLite 安全返回 `status="partial"` | 可配置相关预算披露 + 同方法敏感性门禁 + 零伪造异常隔离 |

### 第四版独立验证与复跑

运行 `python3 examples/replicate_demo.py` 可生成一份合成 TSV。11 行中，去除一行重复和一行超出物理下限的值，保留 9 行。反应速率缺失的一行可用于其他分析。组间检验使用每组 4 行，双侧精确秩检验的 p 值与人工枚举的 2/70 一致。加入速率必填规则后，清洗结果变为 8 行，第一阶段复用，后续阶段重算。两次均通过严格校验。

本次更正了旧示例中清洗行数和检验样本量混用的问题。新版预览会按字段别名和分隔符推断角色。字段字典中只对速率定义的 -999 不会误删参考电压中同值的真实观测。另运行原有合成回归套件，全部通过。未访问正式案例。字段角色仍需结合题面核实，重复测量不能直接套用独立组检验。
