# 文献翻译与逐段核对

交付指定范围内可直接阅读的译文与逐段双语对照。长文最容易遗漏跨栏段落，重复译名会使读者误以为同一变量指代不同对象。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/translate.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

原文 At 25 °C, signal drift may decrease by 3% [8].

译文 在 25 °C 时，信号漂移可能减少 3% [8]。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`bilingual.md` 为带定位的可编辑对照稿，`alignment.json` 逐段保留原句、译句、依据与偏移，`terms.csv` 列示术语覆盖。若要求纯译文，另按 ID 顺序拼接 after，保留标题层级、图注和表格。

在批次合并前后分别比较段落 ID 集合与顺序。逐项记录术语首次定义、目标译名、语境例外和最后一次修改。审读时可先遮住原文复述条件和结果，再打开原文核对。

## 适用范围

同义转写、单位换算和跨语言词序可能触发复核。正则无法判断代词所指、研究设计或术语多义性。术语命中数按原词出现次数截断，不能代替逐句核查。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。
