# 按原文结构制作可检索笔记

在回顾论文时同时找回研究问题、取值、实验条件与限制。摘要里的平均效应常常无法直接用于复现实验，笔记中的关键句必须能回到具体段落。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/notes.py outline demo-work
python -B scripts/notes.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

在 Results 下，卡片 C4 记录偏差减少 2 ms，并保留仅在台架成立的条件。卡片 C6 说明未测现场环境。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`notes.md` 按文章结构组织，`cards.json` 包含来源原句、章节、标签和覆盖情况，`comparison.csv` 支持跨文献比较。引用笔记时给出实际原文页段及短引文。

样例跑完后可用 `python -B scripts/notes.py query demo-out/cards.json 偏差` 按别名查找 offset。新增学科字段放入 extra_fields。只读特定章节时显式指定 fields，避免扩大范围。

## 适用范围

标题识别不能完全覆盖没有编号的专业标题。数值在证据中出现不等于指标对应正确，跨论文的比较需要人工核对分母与实验条件。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
