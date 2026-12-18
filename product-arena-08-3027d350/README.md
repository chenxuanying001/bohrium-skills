# 科研 PDF 文档解析

在给定科研 PDF 上恢复章节、阅读顺序、正文、表格归属和公式，并把结构记录链接到物理页和区域。优先使用 Python 3.10 以上版本与 PyMuPDF。可选 pdfplumber、pypdf、Poppler、Pillow 和 NumPy 提供后备提取或图像辅助。扫描页若有本地 Tesseract 和对应语言包，或已配置的 RapidOCR，可尝试识别。无需联网模型。不同引擎的坐标精度与覆盖不同。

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

## 分栏脚注测试

每条脚注保留列号、原始行和坐标。检查 `footnote_signals` 中的本栏短横线、起始符号和行数。单一信号要回到页图确认。特别核对另一栏同高度的正文、装饰线后正常字号的段落，及页尾小字的归属。

在作品根目录运行 `python -B examples/check_revision.py`（需要 PyMuPDF）。测试临时生成三页合成 PDF，两页分别在左栏和右栏放置两行脚注，第三页放短装饰线。旧版把对栏末尾 8 行正文和装饰线后的段落归入脚注。修订后 8 行各保留一次，两个脚注及续行分开，装饰线后仍为正文。该测试不涉及扫描页，通栏脚注、表内小字与罕见标记仍需复核。

## 跨页多层表头

跨页表格先核对表号、列序、单位与原页裁图。两层合并表头按 `column_paths` 读取，`skipped_header_rows` 记录每页省略的重复表头，`rows_with_provenance` 保留行所在页和原行号。出现表头或单位警告时先分表，绝不直接换算。无重复表头的续表仅在明确同号续标和数值列吻合时尝试拼接，仍需逐列复核。

运行 `python -B examples/check_stability.py`，PyMuPDF 临时生成三对矢量表格。相同单位、带续标时，旧候选将两层表头混入行计数，现保留四行数据，逐行核对数值与来源。第二页测试列由 ms 变为 s 时拆开并提示。小幅面页面在同号、边界和重复表头均匹配时也得到四行。仅覆盖该合成样例，三层或无框线表仍应查看原页。
