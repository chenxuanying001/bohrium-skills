# 论文转学术 PPT

先看 `SKILL.md` 的最短流程。已有输入时按题目选择参数。独立验收可在作品根目录执行 `python3 -B examples/check_v5.py`，该测试使用合成材料，不依赖网络。

双栏论文的公式、图注、结果与局限可能散落在不同位置。逐段截取会留下半句话，把公式移到下一页，或把引用的基线误作作者的实验。跨语言改稿时，重写全量计划还可能破坏图号和来源。

先整理原文段落、图表和条件。一个章节已能回答问题时，不用其他章节的内容凑满固定条数。方法引导句与相邻公式共享页面，但分别保存原文定位。没有定位时保留待核实项，避免默认写成第一页。讲解按每页的角色组织，区分示意、实测和引自其他工作的比较。

短改稿入口只接受针对当前草稿的文字修改，保留图表对象、来源和讲解时间。可检查新增数字、百分号变化和草稿版本。方向颠倒、单位偷换、原文自相矛盾仍需人工核验。遇到派生结果应给出完整公式和新证据，不能直接当成原文数字。

新增 `scripts/review_text.py`。编辑前先用 `--draft` 查看提纲，修改方式见 `SKILL.md`。

下文列出主要模块、依赖和命令参数。示例中的文件名与字段仅用于说明，实际取值由输入决定。

面向科研汇报场景的结构化“论文 → 可编辑学术 PPT + 页级证据追溯 + 独立渲染审计” Agent Skill。支持从 PDF / LaTeX / Markdown / DOCX 研究材料按机构母版从零构建汇报，也支持对既有起始幻灯片（Starting Deck）进行单包原位修订或跨母版（如 4:3 起始稿迁移至多母版 16:9 模板）保真迁移，保留原生 PowerPoint `Chart` 及内嵌 `.xlsx` 数据簿、`<p:grpSp>` 组合图（无拉伸畸变）、不等宽合并单元格表格与内部页间超链接。

---

## 1. 目录结构

```text
.
├── SKILL.md                                   # 调用入口、操作顺序与验收条件
├── README.md                                  # 依赖、参数、输出和本地测试
├── SUBMISSION.md                              # 任务背景、方法、效果及局限
├── GITHUB_URL.txt                             # 本题的公开目录链接
├── scripts/
│   ├── contract_guard.py                      # 输出字段、证据与最终状态检查
│   ├── package_audit.py                       # 本地包结构、文件类型与大小检查
│   ├── page_review.py                         # 页面预览和复核记录
│   ├── paper_extractor.py                     # 提取正文、公式、图表和原文位置
│   ├── ppt_toolkit.py                         # 幻灯片命令行入口
│   ├── render_and_audit.py                    # 渲染检查和页面审查结果
│   ├── review_text.py                         # 按草稿校对正文、标题、备注和数字
│   ├── self_benchmark.py                      # 本地合成案例回归测试
│   └── template_and_deck_builder.py           # 在目标版式上编排内容和讲稿
├── examples/
│   ├── check_v5.py                            # 公式归属、讲稿与改稿前后数字
│   ├── example_deck_spec_and_output.md
│   └── minimal_case_example.json
└── references/
    ├── audience_and_pacing_guide.md
    ├── deck_spec_schema.json                  # 演示稿规划的字段约束
    └── exception_and_audit_playbook.md
```

---

## 2. 运行环境与兼容性说明

- **Python 版本**：严格兼容 **Python `3.10` / `3.11` / `3.12+`**（`self-check` 内置 `ast` + `tokenize` 扫描器，强制校验全包 `.py` 文件零 PEP 701 f-string 反斜杠与零 Python 3.12 专属语法，并全量导入所有运行时模块）。
- **核心 Python 依赖**：
  - `python-pptx >= 0.6.21`（已验证 `1.0.2`）
  - `PyMuPDF >= 1.23`（`import pymupdf`）
  - `Pillow >= 10.0`
  - `lxml >= 4.9`
  - `PyYAML >= 6.0` / `jsonschema >= 4.0`（可选；缺失时自动使用内置纯 Python `$ref`/`allOf`/`oneOf`/`patternProperties` 校验器）
- **外部渲染与 OCR 工具**（按 `environment/resources.yaml` 声明接口解析，记录真实版本号与执行 `argv`）：
  - `soffice` / `libreoffice`（`office-renderer`）：无头导出 `<stem>.pdf` 并在发布前核验页数与画布宽高比；若环境未安装或转换失败，仅生成物理隔离的 `geometry_preview_<stem>.pdf`（绝不填入原生 PDF 专属字段，且 `status` 如实置为 `partial`）。
  - `pdftoppm` / `mutool`（`pdf-render-tool`）：按接口分派 PDF 转 PNG（缺失时回退 `PyMuPDF`）。
  - `tesseract`（`ocr-tool`）：受全局墙钟预算（默认 `<= 24s`）约束的 TSV 行级坐标与置信度提取。

环境与语法兼容性自检：

```bash
python3 -B scripts/ppt_toolkit.py self-check
```

---

## 3. 标准 4 步调用流程

```bash
# 1. Inspect once：写初始检查点 + 四级输入/约束解析 + 论文提取 + 生成精简 task_summary.json（draft_deck_spec.json 仅首次创建）
python3 -B scripts/ppt_toolkit.py extract-and-inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output

# 按需检索特定图表或页面的出现级定量证据
python3 -B scripts/ppt_toolkit.py query-evidence --work /app/work --visual-id "Fig. 2"

# 2. Author plan：编写 /app/work/deck_spec.json 后执行分代编译、重开校验、预览渲染与 12 项审计
python3 -B scripts/ppt_toolkit.py build-deck \
  --case /input/case.json \
  --spec /app/work/deck_spec.json \
  --work /app/work \
  --output /app/output

# 3. Local patch（可选）：向持久化文本补丁写入契约自定义总结字段（保留管道受保护事实字段）
python3 -B scripts/ppt_toolkit.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output \
  --work /app/work
```

---

## 4. 适用边界与诚实降级策略

1. **输入歧义与声明缺失拦截**：当 `case.json` 显式声明的模板文件缺失时，绝不静默用目录中其他 `.pptx` 顶替；存在未标注双 `.pptx` 角色冲突时可通过 `/app/work/discovery_override.json` 显式指定。
2. **分代原子发布（Staged Generations）**：计划预检失败或 PPTX 二次打开完整性校验未通过时，保留 `/app/output/` 中上一版一致产物不被破坏。
3. **加密或无可用文本扫描 PDF**：立即记录 `encrypted_pdf_unreadable` 或 `unreadable_scanned_no_ocr`，将状态置为 `unverifiable`，零编造内容。

---

## 5. 本地回归与合规自检命令

```bash
# 运行端到端测试与异常情况回归
python3 -B scripts/self_benchmark.py

# 验证提交包纯 UTF-8 文本、Unix LF、0 二进制、0 __pycache__ 与体积约束
python3 -B scripts/package_audit.py .
```

## 复核每次修改

```bash
python3 -B scripts/page_review.py --out /app/output --work /app/work
```

目录中有多份演示稿时加 `--pptx 文件路径`。有本轮原生导出的 PDF 时加 `--pdf 文件路径`。文件均须来自同一轮构建。脚本重开可编辑演示稿，对照讲稿、来源和导出文字层，在工作目录保存 page_review.json。再次运行时按页序比较 XML、讲稿、媒体和引用的摘要值。遇到页码重排、数字转为轮廓、隐藏幻灯片或图表标签时，应回到原始页面人工复核。

## 验证表格错位与中文讲解

在技能根目录运行 `python -B examples/check_stability.py`。也可指定 `--keep demo-new` 将输入、提纲、用于扰动测试的计划和实测输出保存在不存在的新目录。测试用本地生成的双栏 PDF，交换表中两个延迟值，另构造两份同编号的表格索引。程序重开输出并逐格核对，验证图注引用、页码、封面时长和原文保留。输出里 `true` 表示该项检查成功。

正式任务请先将 `review_text.py --draft` 列出的 source_caption 与原图核对，在 edits 里给相应页增加 display_caption。图号和页码由程序填写。若图表原始提取已经错误，先更正来源，避免按错行生成整份汇报。
