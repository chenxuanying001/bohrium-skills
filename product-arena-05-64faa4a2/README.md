# 从配置和日志到方法与实验章节

把散落的配置、脚本和日志整理成别人能复做的方法与实验章节。关键是区分默认值、计划值与实际运行值，并防止把不同轮次的设置拼成一次不存在的实验。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/methods.py scan demo-work
python -B scripts/methods.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

在运行 X 中采用学习率 0.02 和随机种子 42。参数表同时保留配置文件的 0.01，并注明实际运行记录支持所选值。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`methods.md` 为可编辑章节，`parameters.csv` 并列记录默认值、配置值和运行值，`lineage.json` 回查每段证据与选择，`confirm.md` 汇集待确认项。

新增参数别名时优先核对单位与语境。例如代码中的 eta 可能表示其他量。对同名但无关的记录在 excluded_candidates 中保留排除依据。整章复读时按输入、操作、输出、依赖、参数和失败条件逐项复核。

## 适用范围

静态扫描覆盖常用参数写法。动态生成的值、运行中覆盖、隐含随机状态和无日志的实际执行不能凭代码可靠推断。数值检查不验证实验效果或因果结论。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。
