# `academic-ppt-template-adapter` — 学术 PPT 模板与格式适配 Skill (v3)

围绕“学术 PPT 模板与格式适配”科研汇报场景构建的可复用 Agent Skill 与确定性 OpenXML 排版核验工具链。支持将**既有幻灯片初稿（`.pptx`，含原生 XY/组合图表与内嵌 `.xlsx`、嵌套组合框图与连接线、SmartArt、合并单元格表格、裁切/旋转/`svgBlip` 矢量图及上下标/超链接富文本）**无损迁移至目标多母版/深浅色机构 `.pptx` 模板，或将**科研论文（双栏 `.pdf` / `.md` / `.tex` / `.txt` + 图表）**转化为母版继承合规的 `.pptx` 汇报，同步交付导出 `.pdf`、逐页 `.png` 预览、`contact_sheet.png` 总览图、页级证据映射及 7 门禁整册一致性核验报告。

---

## 1. 目录结构

```text
academic-ppt-template-adapter/
├── SKILL.md                                  # Agent 加载主规约（4 步紧凑编审工作流、硬约束与异常处理）
├── SUBMISSION.md                             # 作品说明（好任务 / 好作品 / 好效果，含实测 v3 四场景基准）
├── README.md                                 # 安装依赖、CLI 参数、模板规范与独立复用指南
├── scripts/
│   ├── ppt_toolkit.py                        # 统一 CLI 入口（inspect / build / audit / finalize / run）与原子暂存晋升
│   ├── contract_guard.py                     # 早期契约检查点、完整 Draft-7 JSON Schema 校验器与状态上限保护
│   ├── template_inspector.py                 # 多母版 layout_partname/2D 障碍版心剖析、初稿对象盘点与双栏 PDF 图表提取
│   ├── slide_planner.py                      # 紧凑 edits.json 编译器、初稿×论文数值矛盾检测、零重零漏拆并页与加权计时
│   ├── template_adapter.py                   # 传递式 OPC 部件图无损移植、富文本/副标题保留、多母版继承与字号正拟合
│   ├── conformance_auditor.py                # office-renderer 真实 PDF 文本/裁切核验、contact_sheet 总览图与 7 门禁审计
│   ├── self_benchmark.py                     # 零二进制残留的 v3 4 场景 + 5 项对抗单元测试自动基准套件
│   └── package_audit.py                      # 提交包纯文本 UTF-8、大小、文件数与零密钥合规检查器
├── references/
│   ├── layout_typography_spec.md             # 2D 障碍安全版心、字号阶梯、中英字体配对、OPC 克隆与 WCAG 对比度规范
│   └── evidence_and_audit_rubric.md          # 页级证据索引标准、讲稿非冗余准则与 v3 7 门禁判定细则
└── examples/
    ├── compact_edits_example.json            # 【示意输入】v3 推荐紧凑 edits.json 双模式（初稿微调 + 论文证据 ID）示例
    ├── minimal_slide_plan.json               # 【示意输入】编译后完整 slide_plan.json 结构示意
    └── example_walkthrough.md                # 【示意流程】完整 CLI 调用步骤与结构化输出说明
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

### 3.3 本地一键复跑 v3 四场景基准套件与提交包合规检查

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
