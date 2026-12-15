# 从文献比较到引言与相关工作

一篇能进入论文的引言需要说明已有方案在哪些条件下成立，仍留下什么问题，以及本文实际回答了哪一部分。用可追溯的比较表支持成稿，并把推断限制在所读材料内。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/argument.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

两项研究分别在室内以 10 Hz、在室外以 5 Hz 采样。只根据这两项资料无法分离场地和采样率的影响。本文在两种环境下固定采样率，未提前断言性能提升。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`manuscript.md` 或 `manuscript.tex` 为可编辑成稿，`sources.md` 列来源，`comparison.csv` 按统一轴比较，`claim_map.json` 保存推导、证据及排除记录。

style 支持 numeric、author-year 和 latex。must_cite 只放任务明确要求的文献键，required_routes 放应覆盖的研究路线。修稿时对照旧版本另存逐段差异和删改依据。

## 适用范围

本工具只使用实际提供或经允许取得的材料。断言、研究空白和贡献由作者或 Agent 阅读后判断。无法从有限资料证明全球首创或穷尽某一领域。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。
