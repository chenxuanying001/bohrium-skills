# `paper-to-academic-slides` — 论文转学术 PPT Skill (v3.0)

面向科研汇报场景的结构化“论文 → 可编辑学术 PPT + 页级证据追溯 + 独立渲染审计” Agent Skill。支持从 PDF / LaTeX / Markdown / DOCX 研究材料按机构母版从零构建汇报，也支持对既有起始幻灯片（Starting Deck）进行单包原位修订或跨母版（如 4:3 起始稿迁移至多母版 16:9 模板）保真迁移，保留原生 PowerPoint `Chart` 及内嵌 `.xlsx` 数据簿、`<p:grpSp>` 组合图（无拉伸畸变）、不等宽合并单元格表格与内部页间超链接。

---

## 1. 目录结构

```text
paper-to-academic-slides/
├── SKILL.md                                   # Agent 加载入口：精简 4 步工作流（Inspect -> Plan -> Build & Review -> Patch）
├── SUBMISSION.md                              # 参赛作品说明（好任务 / 好作品 / 好效果，区分历史 Harbor 得分与本地基准实测）
├── README.md                                  # 工程依赖、命令手册、适用边界与自检方法
├── scripts/
│   ├── ppt_toolkit.py                         # 统一 CLI 入口（extract-and-inspect / query-evidence / build-deck / run / finalize / self-check）
│   ├── contract_guard.py                      # stdlib 快速检查点、四级确定性输入发现、冻结/建议约束分离与 JSON Schema 严格校验
│   ├── paper_extractor.py                     # 动态栏缝检测、图/表全局最优空间匹配、无框/跨页表提取、全局限时 OCR 与出现级数值索引
│   ├── template_and_deck_builder.py           # 统一计划预检、多母版占位符绑定、等比跨包 OPC 迁移（含 target ID 映射）与前置容量拟合
│   ├── render_and_audit.py                    # 限时无头 LibreOffice 导出、原生 PDF 文本跨度独立审计、带编号缩略图拼版与出现级证据核验
│   ├── self_benchmark.py                      # v3.0 端到端合成基准与 P0/P1 全矩阵回归测试（自动清理临时二进制产物）
│   └── package_audit.py                       # 提交包合规性审计（纯 UTF-8 文本、Unix LF、无二进制、体积与密钥检查）
├── references/
│   ├── deck_spec_schema.json                  # 页级声明式计划 JSON Schema（支持推导页号/总页数/整数秒配速与显式 target 映射）
│   ├── audience_and_pacing_guide.md           # 受众适配、短时长（含 4 页报告）核心结果槽位保留与主张—证据规范
│   └── exception_and_audit_playbook.md        # 多母版继承、等比 OPC 迁移、前置容量拟合与 12 项审计细则
└── examples/
    ├── minimal_case_example.json              # 最小输入契约示意（合成示例）
    └── example_deck_spec_and_output.md        # 最小调用步骤与输出目录示意（严格区分原生 PDF 与诊断几何预览 PDF）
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
# 运行端到端基准与 v3.0 P0/P1 全量回归矩阵
python3 -B scripts/self_benchmark.py

# 验证提交包纯 UTF-8 文本、Unix LF、0 二进制、0 __pycache__ 与体积约束
python3 -B scripts/package_audit.py .
```

## 复核每次修改

```bash
python3 -B scripts/page_review.py --out /app/output --work /app/work
```

目录中有多份演示稿时加 `--pptx 文件路径`。有本轮原生导出的 PDF 时加 `--pdf 文件路径`。文件均须来自同一轮构建。脚本重开可编辑演示稿，对照讲稿、来源和导出文字层，在工作目录保存 page_review.json。再次运行时按页序比较 XML、讲稿、媒体和引用的摘要值。遇到页码重排、数字转为轮廓、隐藏幻灯片或图表标签时，应回到原始页面人工复核。
