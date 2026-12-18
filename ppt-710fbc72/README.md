# 学术 PPT 模板与格式适配

先看 `SKILL.md` 的最短流程。已有输入时按题目选择参数。独立验收可在作品根目录执行 `python3 -B examples/check_v5.py`，该测试使用合成材料，不依赖网络。

幻灯片迁移时，图形上的文字可能全部存在，但原来可以拖动的流程节点和连线已经变成项目符号。只检查文字数量无法发现这个问题。模板适配还要求保留真实版式、原生数据表和图表。

直接读取目标母版和版式，保留原稿的编辑对象。针对正文区多个带文字的独立形状，识别节点和内部连接线，保持原来的次序与子坐标，把可编辑对象作为一组迁移。统一重映射形状编号及其连接引用，横向流程优先占用整行。随后重新打开成品，核对成员、端点与来源页。图号、误差和条件不因压缩而省略。

识别范围限于常见正文节点和内部连线。跨组连接、旋转、复杂自由形状和特殊嵌入对象仍需对照源稿检查。模板文件决定主题，程序无法补造真实母版。无原生渲染时返回部分结果。

另见 `examples/compact_edits_example.json` 和 `references/layout_typography_spec.md`。

下文列出主要模块、依赖和命令参数。示例中的文件名与字段仅用于说明，实际取值由输入决定。

围绕“学术 PPT 模板与格式适配”科研汇报场景构建的可复用 Agent Skill 与确定性 OpenXML 排版核验工具链。支持将**既有幻灯片初稿（`.pptx`，含原生 XY/组合图表与内嵌 `.xlsx`、嵌套组合框图与连接线、SmartArt、合并单元格表格、裁切/旋转/`svgBlip` 矢量图及上下标/超链接富文本）**无损迁移至目标多母版/深浅色机构 `.pptx` 模板，或将**科研论文（双栏 `.pdf` / `.md` / `.tex` / `.txt` + 图表）**转化为母版继承合规的 `.pptx` 汇报，同步交付导出 `.pdf`、逐页 `.png` 预览、`contact_sheet.png` 总览图、页级证据映射及 7 门禁整册一致性核验报告。

---

## 1. 目录结构

```text
.
├── SKILL.md                                   # 调用入口、操作顺序与验收条件
├── README.md                                  # 依赖、参数、输出和本地测试
├── SUBMISSION.md                              # 任务背景、方法、效果及局限
├── GITHUB_URL.txt                             # 本题的公开目录链接
├── scripts/
│   ├── conformance_auditor.py                 # 重开后核对母版、内容与版面
│   ├── contract_guard.py                      # 输出字段、证据与最终状态检查
│   ├── package_audit.py                       # 本地包结构、文件类型与大小检查
│   ├── page_review.py                         # 页面预览和复核记录
│   ├── ppt_toolkit.py                         # 幻灯片命令行入口
│   ├── self_benchmark.py                      # 本地合成案例回归测试
│   ├── slide_planner.py                       # 页面规划、内容提取和对象分配
│   ├── template_adapter.py                    # 适配目标版面并迁移可编辑对象
│   └── template_inspector.py                  # 检查模板、初稿与可用版式
├── examples/
│   ├── check_v5.py                            # 可编辑节点与连线的端点
│   ├── compact_edits_example.json
│   ├── example_walkthrough.md
│   └── minimal_slide_plan.json
└── references/
    ├── evidence_and_audit_rubric.md
    └── layout_typography_spec.md
```

---

## 2. 运行环境与依赖说明

- **Python 版本**：Python `>= 3.10`（推荐 `3.11` / `3.12`）
- **必需 Python 库**：
  - `python-pptx >= 0.6.21`（OpenXML `.pptx` 母版/版式读写与 OPC 包关系操作）
  - `lxml >= 4.9`（随 `python-pptx` 安装，用于严格 DrawingML 元素顺序与 OPC XML 部件重映射）
  - `PyMuPDF >= 1.23`（`import pymupdf` 或 `fitz`，用于双栏 PDF 解包、`find_tables()` 表格提取、图注围栏 `300 DPI` 裁切及导出 PDF 核验）
  - `Pillow >= 10.0`（图像几何测量、`contact_sheet.png` 合成及诊断级回退预览绘制）
  - `PyYAML >= 6.0`（可选，用于解析 `environment/resources.yaml`，缺失时自动降级为纯文本解析）
- **外部渲染与字体工具**（Harbor 容器已预装；本地缺失时诚实披露降级状态）：
  - `LibreOffice`（`soffice --headless` / `environment/resources.yaml` 中的 `office-renderer`）：产出真实 Office 渲染 PDF（`real_office_render_verified: true`）；缺失时自动切换至内置 OpenXML+Pillow 诊断预览（标记 `diagnostic_preview_only: true` 并记入 `uncertainty`）。
  - `fontconfig`（`fc-list`）：探测已安装中英文字体并自动完成回退映射。

---

## 3. 标准四步调用流程与 CLI 命令参考

> **核心规范**：采用“`inspect` 建立检查点与分页证据索引 → 编写紧凑 `/app/work/edits.json`（标记 `"reviewed_by_agent": true`）→ `build --edits` 隔离暂存构建、Office 渲染与 7 门禁核验 → 检视 `contact_sheet.png` 视觉复核与 `finalize` 封板”四步闭环。重复调用 `inspect` 或 `build` 绝不覆盖 `edits.json`。

### 3.1 标准生产工作流（`inspect` → `edits.json` → `build` → `finalize`）

```bash
# 第一步：建立 result.json 早期检查点，锁定输入角色（可通过 --template / --starting-deck 显式指定并持久化），生成 source_index.json 与 inspection_bundle.json
python scripts/ppt_toolkit.py inspect \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output

# 第二步：研读源材料与 source_index.json，编写紧凑 /app/work/edits.json（置 "reviewed_by_agent": true），执行原子暂存构建与 7 门禁渲染核验
python scripts/ppt_toolkit.py build \
  --case /input/case.json \
  --work-dir /app/work \
  --out-dir /app/output \
  --edits /app/work/edits.json \
  --pptx-name presentation_adapted.pptx

# 第三步：检视 /app/output/previews/contact_sheet.png、flagged_crops/ 与 conformance_report.json；如有自定义契约补丁字段则安全合并（受审计状态上限保护）
python scripts/ppt_toolkit.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output
```

### 3.2 独立核验任意已生成的 `.pptx`（`audit`）

```bash
python scripts/ppt_toolkit.py audit \
  --pptx /app/output/presentation_adapted.pptx \
  --template /input/template.pptx \
  --plan /app/output/slide_plan.json \
  --out-dir /app/output
```

### 3.3 本地四场景回归和包结构检查

```bash
PYTHONDONTWRITEBYTECODE=1 python -B scripts/self_benchmark.py
PYTHONDONTWRITEBYTECODE=1 python -B scripts/package_audit.py .
```

---

## 4. 模板适配边界与诚实披露原则

1. **多母版与复杂对象无损支持**：通过 `layout_partname` 精确区分多母版同名深浅色版式，自动解析 `<p:clrMapOvr>` 校验 WCAG 对比度，自动避让顶底横幅与左右侧栏校徽，清理母版继承样板文本框，并通过传递式 OPC 部件图克隆保留原生 XY/双轴组合图表、内嵌 `.xlsx`、嵌套组合框图与连接线、SmartArt 及富文本上下标/超链接。
2. **适用边界**：不支持旧版二进制 `.ppt`（97-2003 格式）、加密受保护文档或音视频流媒体宏动画（VBA）。无 `soffice` 环境下不伪造真实 Office 渲染认证，而是在报告与 `uncertainty` 中明确标注 `diagnostic_preview_only: true`。

## 复核每次修改

```bash
python3 -B scripts/page_review.py --out /app/output --work /app/work
```

目录中有多份演示稿时加 `--pptx 文件路径`。有本轮原生导出的 PDF 时加 `--pdf 文件路径`。文件均须来自同一轮构建。脚本重开可编辑演示稿，对照讲稿、来源和导出文字层，在工作目录保存 page_review.json。再次运行时按页序比较 XML、讲稿、媒体和引用的摘要值。遇到页码重排、数字转为轮廓、隐藏幻灯片或图表标签时，应回到原始页面人工复核。

## 复测科研表格的可编辑性

运行 `python -B examples/check_stability.py`，或加 `--keep demo-new` 保存到尚未存在的新目录。测试创建带合并表头、上下标、斜体、链接和多段文字的演示稿及目标模板，通过实际迁移命令生成 PPTX 后重开。核对表格字符位置、图表序列、嵌入工作簿和四页备注。另改动一个单元格，检查新内容保留且该格进入人工复核清单。只检查链接目标，不访问链接。
