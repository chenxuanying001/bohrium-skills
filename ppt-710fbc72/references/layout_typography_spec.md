# 版式约束、字号阶梯、传递式 OPC 克隆与 WCAG 对比度技术规范 (v3)

本文档定义 `academic-ppt-template-adapter` 在 `template_inspector.py`、`slide_planner.py` 与 `template_adapter.py` 中强制执行的排版数学规则与 OpenXML 写入约定。

---

## 1. 二维障碍感知安全版心（`safe_content_box`）与多母版版式寻址

1. **多母版唯一寻址（`layout_partname`）**：所有母版与版式均按 OPC 包内唯一 URI（如 `/ppt/slideMasters/slideMaster1.xml`、`/ppt/slideLayouts/slideLayout4.xml`）建档并计算主题 SHA-256 指纹，彻底消除多母版或深浅色双套版式下同名版式（如两个 `"Title and Content"`）的绑定歧义。
2. **二维装饰障碍避让（顶底横幅 + 左右侧栏校徽）**：
   - 继承链解析：若版式占位符省略本地 `<a:xfrm>`，自动向所属 `slide_master` 同类型/同 `idx` 占位符回溯真实几何坐标（`resolve_placeholder_bbox`）。
   - 扫描母版与版式上的非占位符装饰形状：除避让顶部校徽顶栏与底部页脚底栏外，自动检测左右侧栏徽标（宽度 `<= 25% * slide_width`），收缩 `safe_content_box` 的 `left_emu` / `width_emu`，并在页脚与居中页码重叠时自动重排页脚水平区间。
   - 自动清理母版/版式上残留的样板提示文本框（如 `"Click to edit..."` / `"样板文字"`），防止泄漏至成品页面。
3. **传递式 OPC 部件图无损移植（Transitive OPC Part-Graph Cloning）**：
   - 从 `starting_deck.pptx` 跨画幅（如 `4:3 → 16:9`）迁移复杂对象时，对原生图表（含非均匀 X 轴 XY 散点图、双轴柱线组合图、空值 vs 显式 `0.0`、`<c:errBars>` 误差棒及内嵌 `.xlsx` 工作簿）、嵌套 `<p:grpSp>` 组合图形与 `<p:cxnSp>` 连接线、SmartArt（`dgm:relIds`）及带裁切/旋转/`asvg:svgBlip` 矢量层的图片，执行递归 OPC 部件克隆与全新 `PackURI` + `rId` 重映射；组合框图仅更新外层 `<a:off>`/`<a:ext>` 并保持内层 `<a:chOff>`/`<a:chExt>` 坐标系不变。

---

## 2. 显式字号阶梯、正向拟合检测与防 `8pt` 硬塞规则

| 页面元素层级 | 字号阶梯候选（`pt`） | 硬性可读底线（`pt`） | 行距与段间距 | 正向拟合与超载处置策略 |
| :--- | :--- | :---: | :--- | :--- |
| 封面主标题（Cover Title） | `34 → 30 → 27 → 24` | `24.0 pt` | `1.20×` | 最多 3 行，加粗，自动避让侧栏徽标 |
| 封面/内容页副标题（Subtitle） | `16.5 / 15.0` | `14.5 pt` | `1.20×` | 非封面副标题独立保留，正文级 `>= 4.5:1` 对比度 |
| 内容页标题（Assertion Title） | `26 → 24 → 22 → 20` | `20.0 pt` | `1.20×` | 最多 2 行，同版式角色左上锚点严格对齐 |
| 正文一级要点（Body L1） | `19 → 17.5 → 16 → 15 → 14` | **`14.0 pt`** | `1.20×`，段前 `4.5 pt` | 禁用 `TEXT_TO_FIT_SHAPE`；正拟合失败时优先升级高容量版式或零重拆页 |
| 正文二级要点（Body L2） | `17 → 15.5 → 14 → 13` | **`13.0 pt`** | `1.20×`，段前 `4.5 pt` | 缩进层级 `level = 1`；完整保留上下标 `baseline` 与外部超链接 |
| 原生数据表格单元格 | `13.5 → 12.0` | `12.0 pt` | 逐行折行测高 | 按合并跨度计算每行真实折行高度，严禁末行挤压截断 |
| 图注与来源标签（Caption） | `11.5 / 11.0` | `10.5 pt` | 单行或双行居中 | 紧贴图框下方，带精确页码/图号定位 |
| 页脚与动态页码（Footer / `#`） | `10.5` | `10.0 pt` | 左/中/右自适应 | 非封面页 `2..N` 100% 覆盖，保留 `<a:fld type="slidenum">` |

---

## 3. 中英文字体配对、DrawingML 元素顺序与逐页 WCAG 2.1 对比度

1. **双通道字体解析**：同时解析 `<a:latin>`、`<a:ea>` 与 `<a:font script="Hans">`，对照 `fc-list` / 本机字体文件核验可用性并在 `substitutions` 中记录回退。
2. **严格 ISO/IEC 29500 `<a:rPr>` 子元素顺序**：严格按 `<a:ln>` → Fill（`<a:solidFill>`）→ Effects → `<a:highlight>` → `<a:latin>` → `<a:ea>` → `<a:cs>` → `<a:sym>` → `<a:hlinkClick>` 顺序写入，确保外部超链接、上下标 `baseline` 与主题色同时生效且零 OpenXML Schema 报错。
3. **逐版式 `<p:clrMapOvr>` 与 WCAG 2.1 对比度门限**：逐页解析母版+版式 `<p:clrMapOvr>` 有效背景色，强制普通文本及副标题（`< 18 pt`）对比度 `>= 4.5:1`、大号加粗标题及表头填充对比度 `>= 3.0:1`。
