# 学术期刊发表级导出、OBB 版式与无障碍可读性规范 (Journal Export, Layout & Accessibility Specs)

本规范定义了 `pub_plotter.py` 与 `figure_auditor.py` 七门禁共同执行的物理栏宽、字号下限、真实矢量字体流嵌入、二维有向包围盒（2D OBB）防重叠及色度对比硬性标准。

## 1. 目标期刊栏宽预设 (`JOURNAL_PRESETS`)

参考 *Nature*, *Science*, *Cell*, *IEEE* 与中文核心期刊（《科学通报》《自动化学报》等）通用版心标准：

| 预设名称 (`journal_preset`) | 物理宽度 (`mm` / `in`) | 适用图型与布局 | 基准字号 (`base_pt`) | 最小字号红线 (`min_pt`) | 默认光栅导出分辨率 |
| :--- | :--- | :--- | :---: | :---: | :---: |
| `single_col`（单栏） | `85.0 mm` (`3.346 in`) | 单面板雨云对比、单变量紧凑比较 | `7.8 pt` | `>= 7.0 pt` | `350 DPI`（约 `1171 px` 宽） |
| `one_half_col`（1.5 栏） | `120.0 mm` (`4.724 in`) | 中等类别 Cleveland 点图、双面板分布诊断、HC3 回归系数图 | `8.0 pt` | `>= 7.0 pt` | `350 DPI`（约 `1653 px` 宽） |
| `double_col`（通栏/双栏） | `175.0 mm` (`6.890 in`) | `2×2` 多面板分面/回归诊断、水平 13 维轮廓 + 原单位联图、`13×13` 相关矩阵热力图 | `8.3 pt` | `>= 7.0 pt` | `350 DPI`（约 `2411 px` 宽） |

## 2. 矢量与位图三格式同步交付与七门禁核验

每次出图同步交付三种格式并由 `figure_auditor.py` 执行 **7 项独立门禁（7-Gate Verification）**：

1. **矢量与真实字体流门禁 (`vector_and_font_embedding`)**
   - `PDF`：强制 `pdf.fonttype = 42` 与 `ps.fonttype = 42`；扫描 PDF 二进制对象树确认不含 `/Subtype /Type3`，不含操作系统缺字回退字体 `LastResort`，且**真实存在 `/FontFile` / `/FontFile2` / `/FontFile3` 嵌入字体程序流**（单独出现 `/CIDFontType2` 而无嵌入字体流一律判定失败），同时核验 `/MediaBox` 物理宽度误差 `<= 1.5 mm`。
   - `SVG`：强制 `svg.fonttype = "none"`，保留可编辑 `<text>` 节点与语义 `id` 分组标签，且根节点必须具备可解析的物理毫米/英寸/磅 `width` 属性（如缺失或为百分比宽度一律判定失败）。
2. **高清位图与边缘留白门禁 (`raster_dpi_and_margins`)**
   - 固定物理画布导出 `350 DPI` `PNG`（禁用会改变物理栏宽的 `bbox_inches="tight"`，实测 `175.0 mm` 物理宽度为 `174.96 mm`，误差仅 `0.04 mm`）；外围 `2 px` 边界带非白像素占比必须 `<= 2%`。
3. **字号下限与二维有向包围盒版式门禁 (`typography_and_layout_integrity`)**
   - 渲染器实测与导出 SVG `<text>` 节点实测字号均须 `>= 7.0 pt`。
   - 基于二维分离轴定理（2D OBB / SAT）核验全部可见轴刻度、坐标轴标题、子图统计头、批注与外置/内置图例框在画布内零越界裁切且零内部重叠。
4. **色觉无障碍、SVG 图例符号与热力图反差门禁 (`colorblind_and_grayscale_contrast`)**
   - 采用经 CIE $L^*a^*b^*$ 亮度阶梯重校准的 **Okabe-Ito 启发式改编调色板（`ADAPTED_LUMINANCE_PALETTE`）**：
     - `#0A2642`（深海蓝，$L^* = 14.65$，形状 `o`，实线 `-`）
     - `#B34700`（铁锈朱橙，$L^* = 44.37$，形状 `s`，虚线 `--`）
     - `#47B0E0`（天青蓝，$L^* = 67.85$，形状 `^`，点划线 `-.`）
     - `#EDD050`（暖金黄，$L^* = 83.81$，配 `#1E293B` 深色描边，形状 `D`，点线 `:`）
   - 3 组比较最小灰度亮度差 $\min \Delta L^* = 23.48 \ge 15.0$，4 组 $\min \Delta L^* = 15.96 \ge 15.0$，Protanopia / Deuteranopia 模拟色差 $\min \Delta E_{ab}^* \ge 28.0$。
   - 直接解析导出 SVG 的 `<defs><path>` 尺度不变几何形状签名（`circle` / `square` / `triangle_up` / `diamond`），核验每个分组实际绘制散点/估计点的形状及颜色与图例符号严格一致；热力图逐格核验导出 `<text>` 颜色对 `PuOr` 底色的 WCAG 相对亮度对比度（`#000000` / `#FFFFFF` 自动择优保证 $\ge 4.58:1$）。
   - 自动在 `/app/work/visual_contact_sheet.png` 生成 **`Original | CIE L* Grayscale | Deuteranopia` 三栏并排视觉检查样张**。
5. **源数据↔SVG 图元级保真对账门禁 (`source_data_to_figure_fidelity`)**
   - 从源 SQLite/CSV 按计划独立重算，并直接解析导出 SVG 中的置信区间线段双端点坐标、估计点坐标、热力图逐格文本数字及 100% 必选特征覆盖率（即使 `plot_manifest.json` 未变而 SVG 图形被篡改也能直接检出）。
6. **逐面板独立图注门禁 (`self_contained_caption`)**
   - 逐个校验每个 `### Panel (...)` 章节独立具备样本量 $N/n$、物理单位、图形与误差线定义、统计检验与多重校正范围以及精确对应的 `manifest` 文件名。
7. **隔离环境独立复现门禁 (`standalone_reproducibility`)**
   - 在清空 `PYTHONPATH` 的独立临时工作目录中实跑 `plot_reproduce.py`，校验源数据 SHA-256、AST 零私有依赖、重算面板统计量及重绘像素一致性。

## 3. 科学 Unicode 与中文字体双优路由策略

`pub_plotter.py` 通过 `FT2Font.get_charmap()` 逐字实测系统字体字符表：
- **纯西文/科学符号数据集**：优先激活 `DejaVu Sans` 为主字体，原生完整覆盖全部希腊字母（`α β ε η μ ρ σ`）、数学运算符（`± ≤ ≥ × −`）及上下标（如 `MPa⁻¹`、`kg/m³`），杜绝 PDF 混入 `LastResort` 缺字回退流。
- **含中文标签或中文标题数据集**：自动切换实测通过的 CJK 无衬线字体（`Noto Sans SC` / `Noto Sans CJK SC` / `Source Han Sans SC` / `Microsoft YaHei` 等）为主字体，并对个别 CJK 字体未收录的上标负号自动规范化；若精简容器完全无 CJK 字体，自动生成无碰撞英文别名并在图注附完整映射表，确保零豆腐块（`□`）。
