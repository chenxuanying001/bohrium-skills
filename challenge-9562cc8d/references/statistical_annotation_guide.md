# 科研统计标注、统一命名检验、列缩放 SVD-HC3 与逐面板图注指南

科研图表最常见的返修原因包括“误差线与标准化口径含糊”、“不可用检验返回虚假的 `stat=0, p=1`”、“秩亏矩阵回归仍按满秩自由度推断”以及“图注全局套话无法对应具体面板”。本指南规定了 `sci-dataviz-publication-skill` v3 的统计计算与逐面板图注契约。

## 1. 中心趋势、标准化与误差线的严格数学定义

| 指标组合 | 数学定义与适用边界 | 本工具图面与图注约定 |
| :--- | :--- | :--- |
| **Mean $\pm$ SD** | $\bar{x} \pm s$，$s = \sqrt{\frac{1}{n-1}\sum (x_i - \bar{x})^2}$ | 描述**样本个体离散度**（不随 $n$ 增大而缩窄），在图注与统计长表中完整披露 |
| **Mean $\pm$ 双侧 95% $t$-CI** | $\bar{x} \pm t_{0.975, n-1}\cdot \frac{s}{\sqrt{n}}$（**仅当 $n \ge 2$ 且 $s > 0$ 时绘制区间棒**；$n < 2$ 单样本或零方差节点显式置 `null` 并以空心符号单列，绝不绘制零宽伪误差棒） | 雨云图白色菱形 `◆`、横截面无连线分层点区间、Cleveland 水平点图误差棒 |
| **合并样本 SD 标准化 $Z$-score 与逐点 95% $t$-CI** | $Z_{i} = \frac{x_i - \mu_{\text{pooled}}}{s_{\text{pooled}}}$（$\mu_{\text{pooled}}, s_{\text{pooled}}$ 取全体有效观测合并均值与样本标准差）；第 $g$ 组水平点区间为 $\bar{Z}_g \pm t_{0.975, n_g-1}\cdot \frac{s_{Z,g}}{\sqrt{n_g}}$ | 高维水平品种轮廓图（`standardized_zscore_profile`），无连线对齐展示并配 $Z=0$ 参考线 |
| **Median & IQR** | 中位数 $Q_2$，四分位距箱体 $[Q_1, Q_3]$，$1.5\times\text{IQR}$ 须线 | 雨云图箱体与横截面分层中位数短横线，对偏态与离群点稳健 |

*独立性条件声明*：所有基于行观测的置信区间与标准误均以观测独立性假设为条件；当数据存在跨代理主键的测量重复簇时，工具同步输出保留重复行 vs 去重后的敏感性对照。

## 2. 统一命名统计检验记录与多重比较校正族

1. **组内正态性与方差齐性前置诊断**：
   - 分组比较逐个检查所有非空“组 × 特征”单元的 Shapiro-Wilk 正态性（$3 \le n \le 5000$ 且非零方差）及每项特征的 Levene 方差齐性。
   - **严禁将未受检单元（如 $n < 3$ 或常数列）当作正态放行**：仅当 **100% 非空单元均完成实测且 $p_{\text{Shapiro}} \ge 0.05$、100% 特征完成 Levene 实测且 $p_{\text{Levene}} \ge 0.05$** 时，才将参数检验作为主展示家族；否则统一由稳健秩次非参数检验领衔，图面子标题与图注首句严格同步。
2. **统一命名检验结构（杜绝 `stat=0, p=1` 与统计量错位）**：
   - 每次比较输出包含 `available`、`family`、`method`、`statistic_name`、`statistic`、`p_raw`、`effect_size_name`、`effect_size`、`limitations` 的统一记录；常数列或单样本组诚实标记 `available: false, statistic: null`（不计入多重校正分母 $M$）。
   - **两组比较 ($k = 2$)**：精确命名 Mann-Whitney `U`（秩双列相关 `rank_biserial_r`）与 Welch 不等方差 `t`（`cohens_d`），`kw_H` 与 `anova_F` 字段保持 `null`，绝不张冠李戴。
   - **多组比较 ($k \ge 3$)**：Kruskal-Wallis `H`（$\epsilon^2$）与单因素 ANOVA `F`（$\eta^2$）；显式区分**跨全特征总体 Holm 族**、**特征内两两 Holm 族**与**跨全特征全局两两 Holm 族**。

## 3. 列缩放奇异值分解（Column-Scaled SVD）多变量 OLS 与 HC3 稳健推断

- 对设计矩阵 $X$ 按列范数缩放 $\tilde{X} = X D^{-1} = U \Sigma V^T$，由单一有效秩阈值确定有效秩 $r$ 与广义逆因子 $G = D^{-1} V_r \Sigma_r^{-1}$，使 $X G = U_r$ 严格正交。
- **尺度不变杠杆值与精确秩协方差**：杠杆值 $h_i = \sum_{m=1}^r U_{i,m}^2$ 对 $10^{12}$ 量级特征缩放完全不变；HC3 异方差稳健协方差 $\text{Cov}_{\text{HC3}} = G \left(U_r^T \operatorname{diag}\left(\frac{e_i^2}{(1-h_i)^2}\right) U_r\right) G^T$ 与回归系数严格共享同一有效秩与残差自由度 $n - r$。
- **秩亏、近似单位杠杆与高精度尾概率**：当存在共线列（$r < k$）时，对不可识别参数诚实置 `identifiable: false, coef_beta: null`；当 $\max h_i \ge 0.99$ 导致 HC3 分母不稳定时自动告警并给出 HC1 回退参考；所有 $F$ 与 $t$ 检验 $p$ 值一律通过生存函数 `scipy.stats.f.sf` / `t.sf` 计算以避免 `1 - cdf` 极端小概率下溢为 `0`。
- **清洗前总体去重敏感性**：即使主流程选用 `drop_feature_duplicates`，工具仍从去重前完整总体 `pre_dedup_df` 同步计算保留 vs 去重的 $R^2$ 与首选标准化因子对照。

## 4. 逐面板独立核验图注（Per-Panel Validated Caption）

`pub_plotter.py` 先为每个子图生成结构化 `panel_caption_records` 再渲染 `figure_caption.md`，并由 `figure_auditor.py` **按 `### Panel (...)` 逐节拆分独立核验**：
1. 该面板独立有效样本量 $N$（或各预测因子配对 $n$）与源数据表定位符；
2. 该面板坐标轴物理单位（含概率密度逆单位如 `MPa⁻¹`，无单位时声明 `unit unspecified`）；
3. 视觉图元、颜色/形状映射（含分类散点图例映射）与误差线/零基线定义；
4. 与主推断家族一致的检验方法、统计量、效应量与多重校正族大小 $M$；
5. 该图实际对应的清单文件名（`plot_manifest.json` 或 `<stem>_manifest.json`）。
