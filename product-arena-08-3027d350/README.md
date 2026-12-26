# 科研 PDF 文档解析

在给定科研 PDF 上恢复章节、阅读顺序、正文、表格归属和公式，并把结构记录链接到物理页和区域。优先使用 Python 3.10 以上版本与 PyMuPDF。可选 pdfplumber、pypdf、Poppler、pypdfium2、Pillow 和 NumPy 提供后备提取或图像辅助。扫描页若有本地 Tesseract 和对应语言包，或已配置的 RapidOCR，可尝试识别。无需联网模型。不同引擎的坐标精度与覆盖不同。

## 运行环境

在 Linux 上优先使用 `python3`。以下命令中的 `python` 指向同一个 Python 3.10 或更新的解释器。文件路径含空格时用双引号括起来。在精简 Linux 容器中，推荐先运行 `export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1`。直接执行主脚本或字段校验脚本时，若系统采用 ASCII 文件名编码，程序会使用相同的解释器和参数切换至 UTF-8 模式。允许将 Skill 目录和输入目录设为只读。请使用不同的可写工作目录和交付目录，在新环境先运行 `python3 -B scripts/pdf_toolkit.py self-check`。若运行环境已固定，优先使用预装库，按预检结果选择可用能力。

开发者在自己的隔离环境中可按需从 PyPI 安装依赖。优先使用 PyMuPDF，表格后备方案使用 pdfplumber。纯文本路径可使用 pypdf。下面的版本范围用于本地复现，评测时不需要联网或改变已有环境。

```bash
python3 -m pip install "PyMuPDF>=1.24" "pdfplumber>=0.11" "pypdf>=5"
python3 -m pip install "reportlab>=4" "pypdfium2>=4" "Pillow>=10"
```

第二行用于生成测试文档和补充图像渲染。Poppler 或 Tesseract 可由操作系统包管理器提供。缺少识别引擎时保留待核区域。检查字段受限的输出时，先读运行摘要里的 `validation_errors`，再用 `structured_parse.json` 回查完整表格。字段和预览的测试覆盖重复引用同一张图片、嵌套对象的字段限制和必填项缺失。

## 最小复跑

```bash
python -B scripts/self_benchmark.py
```

安装 PyMuPDF 后，脚本在临时目录生成双栏论文及合并单元格与公式两份合成材料，同时检查读取顺序、单元格归属、指数、闭合输出格式和两次异常补写。无 PyMuPDF 会标明跳过，不计作通过。输出示意见 [演示记录](examples/minimal_example_output.md)。

## 使用自己的文档

```bash
python -B scripts/pdf_toolkit.py preflight --pdf paper.pdf
python -B scripts/pdf_toolkit.py run --case case.json --pdf paper.pdf --work workdir --output deliverable
```

`case.json` 按实际任务建立。可参考 [合成输入格式](examples/minimal_example_input.json)，不要沿用其中假设的内容。多个文件重复传入 --pdf。请将材料、工作目录和输出目录分开。

- document_index.json 组织署名候选、章节层级、表格单元归属、参考文献和异常。cell_id 中 r 和 c 从 1 起算，原始 row、col 以及矩阵下标从 0 起算。
- structured_parse.json 保留结构化块、原行、规范化公式、续表成员和裁剪位置。parsed_document.md 用于按顺序快速阅读。每个关键块在 evidence.jsonl 有单独记录。
- result.json 是按照实际任务完善的主结果。初始解析不会替阅读者判断论文的实际含义。请按 [字段与证据](references/runtime_contract_playbook.md) 补充内容，再按 [异常处理](references/edge_cases_and_fallbacks.md) 复查。

扩展版式规则时，建议先保存能复现问题的匿名合成页，在同一份文件上对照原始提取与新规则。合并单元格须同时断言矩阵和原页，避免仅凭总行数判断正确性。

## 离线验证

在包根目录运行。主程序使用 Python 3.10 或更高版本。预检会尝试实际导入解析库，逐份记录后端选择。只有 pypdf 时可以保留页级文本，无法提供精确单元格坐标。没有可用引擎时会报告原因。可用的预览路径包括 PyMuPDF、Poppler 的 pdftoppm 和配合 Pillow 的 pypdfium2。

```bash
python -B scripts/package_audit.py
python -B examples/check_delivery.py
python -B examples/check_contract.py
python -B examples/check_backends.py
python -B examples/check_fallback.py
python -B examples/check_layout.py
python -B examples/check_portability.py
```

前三项仅使用标准库。后端检查列出实测及跳过的引擎，并用模拟返回值测试 Poppler 文本接口。后三项在临时目录内用 ReportLab 生成材料。复现备用表格解析与版式测试需要 pdfplumber。完整覆盖还需 PyMuPDF、pypdf、pypdfium2、Pillow 与可用的页面渲染工具。环境缺少某一引擎时，按实际输出判断覆盖范围。测试脚本不安装依赖。

兼容性测试逐项核对表格合并关系、跨页来源、变更的单位、中文路径、纯文本定位和无解析器时的状态。故障测试会模拟加载异常、渲染超时及部分步骤失败。测试通过只说明这些合成材料符合预期，扫描页识别和复杂公式仍需查看原图。
