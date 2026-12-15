# 引用重排与文献库核对

一处插入或调序会改变后续编号。先让每个引用点稳定指向文献键，再一次性按照稿件最终顺序编号，便于追查错引、漏引和重复条目。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/citations.py catalog demo-work
python -B scripts/citations.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

Drift rose [1].

Both meters were stable [2].

文末列表先列 Demo 再列 Example。示例中的 DOI 字符串只用于检验格式和同一性。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`manuscript.md` 或 `body.tex` 给出更新稿，`references.md`、`references.bib` 为同步文献表，`crosswalk.json` 保存原始键、合并去向、正文跨度、依据和未用条目。

先用 `python -B scripts/citations.py catalog demo-work` 查看候选。跨段引用按各自论断补证据，避免单个引文让整段无关陈述看似有依据。原生 Word 域应在副本中修改并检查域刷新。

## 适用范围

导入器支持常用导出子集。复杂宏、字符串拼接、跨记录继承、文献管理器域代码和专用期刊格式需另核。不会自行联网核实 DOI 或补造出版信息。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。
