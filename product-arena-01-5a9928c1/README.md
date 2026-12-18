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

`bilingual.md` 为带定位的可编辑对照稿，`alignment.json` 逐段保留原句、译句、依据与偏移，`terms.csv` 列示术语覆盖。`translation.md` 为按原顺序拼接的纯译文，标题、图注与表格须对照原稿复读。

在批次合并前后分别比较段落 ID 集合与顺序。逐项记录术语首次定义、目标译名、语境例外和最后一次修改。审读时可先遮住原文复述条件和结果，再打开原文核对。


## 只填写当前一批

从本题根目录运行。输入为本包的合成材料。使用真实材料时替换 `examples/input`，并依据 `SKILL.md` 明确处理范围。这里先建立主计划，在 `master.json` 中确定 `terms` 后执行第三条命令。短文可直接填好整份主计划。

```bash
python -B scripts/folio.py index examples/input run/work
python -B scripts/translate.py seed run/work run/master.json
python -B scripts/translate.py next run/work run/master.json run/batch1.json --limit 2 --chars 3600
```

只填写 `batch1.json` 各行的 `after`、`reason`、`kind`、`uncertainty` 或 `verbatim_reason`，保留其他字段。处理不了的行可暂留空。行数和字数按原文计，单行超过预算时只取这一行。预先核对句界后可用 `seed --sentences` 按句切分或用 `--no-sentences` 维持整段。新批次默认最多取 8 行、3,600 原文字符，不含上下文。先决定分句粒度再启动计划。

```bash
python -B scripts/translate.py merge run/work run/master.json run/batch1.json run/next.json
python -B scripts/translate.py next run/work run/next.json run/batch2.json
```

`merge` 只更新未完成的行，在新文件中保存译文或待核原因。它核对原文索引和计划版本、术语表、行号、定位、原文与上下文。收到过期批次、错行或重复 ID 时回到最新主计划重取一批。每次以刚生成的新计划继续，重复至 `pending` 为 0。请勿把 `next` 生成的局部批次当成完整计划交付。切换稿件需重新建索引并生成计划。

## 遇到页图模糊时继续处理

1. 在批次中将该行 `after` 留空，在 `uncertainty` 写入位置、看不清的部分与所需原件。只空着且没有理由的行会继续排在未译队列。照常运行 `merge`，核对 `deferred_now` 和 `pending`。
2. 后续 `next` 优先取尚未处理的行。`context` 按 ID 给出原文文件和位置。紧邻的上一行已译且在同一文件时，会给出该行 ID 和译文最后 240 个字符。跨文档或前行未译时不提供。
3. 假设最新计划名为 `run/progress.json`。原图已核实后，用以下首条命令取回待核行。在 `run/retry.json` 填实际译文和理由，再执行第二条。若仍无法辨认，保留该项并据实交付部分结果。所有输出使用新文件名。

```bash
python -B scripts/translate.py next run/work run/progress.json run/retry.json --retry-deferred
python -B scripts/translate.py merge run/work run/progress.json run/retry.json run/recovered.json
```

`pending` 包含等待回补的行。普通批次空了且 `deferred_ids` 非空时，应改用回补命令。未处理的占位符如 `[待核原文]` 不计入完成数。`review_repeated_rendering` 仅提示归一化空白后相同的原句出现了不同译法，检查语境后再决定是否统一。若题面要求保留占位符原文，应人工比对后在交付说明单列处理。

用 `python -B examples/check_stability.py` 在隔离目录复验。示例含两个文档的 52 行合成材料，比较每批 2、7、13 行及中途回补方式的成稿。另检查误删批次行、重复句异译、占位符与比较符号变化。

## 数值与主张范围

`review_bound_direction` 指出数字附近的上下限改变。例如从 “at most 14” 改为 “at least 14” 时，数值相同，限制方向相反。严格小于和小于等于也分别处理。措辞与 ≥、≤ 等符号表示同一界限时，`review_bound_notation` 保留写法提示，仍需核实比较对象。数字、单位、公式或独立否定变化继续单独检查。

`review_parallel_binding` 针对分别、依次或 respectively 标明的并列组。把每个研究对象的确切名称放入 `terms`。当至少两个对象各出现一次且数值数量一致时，按各侧的列举顺序回查对象和数值。若两侧同步调整对象和数值的顺序，映射可以保持不变。对象重复、多个时间点、混合量纲、额外年份和嵌套列表可能无法唯一对应，需自行列出对象与数值的对应表。

## 异常定位

- `changed_units` 包括常见复合单位的分母和指数。`changed_comparisons` 对照比较符和右侧数值。保留公式内容，正文的 µ 与 μ、数值和百分号之间的空白、引文的中英文括号等可等价。未识别单位、倒置不等式、复杂宏和单位换算仍需人工检查。
- 在 `alignment.json` 中，`source.start` 和 `source.end` 相对索引单元。句界、`term_map` 与 `review_claim_assignment` 中的区间相对该条的 `before` 或 `after` 字符串，均从零计、右端不含。只在同一段或句内有多个术语、当前词及其目标只有一个对应位置时，提示词附近数值、引用和限定信号的变化。比较时使用简易分句，无法替代语义判断。
- 词表受控项只覆盖散文，公式和引文独立核对。重叠词取同一起点的最长匹配。同一目标写法须满足多个原词的合计需求。若短缺，`terms.csv` 报告各原词能确认的命中下限，`term_map` 留下候选位置。多义词、单复数与跨行断词需人工判读。
- `audit.json` 中的 `partial` 需要修复或标明缺口，`review` 要逐项判断，`checked` 仅表示已实现的规则未发现问题。调换目标短语顺序、本应保留的外文缩略语等仍可能要回查。保存新结果前先确认主计划、词表与原始文件版本一致。

## 按段续译与核对

完整计划命名为 `run/finished.json` 时，执行下列命令。第一条生成 `translation.md`、`bilingual.md`、`alignment.json`、`terms.csv` 和 `audit.json`。第二条在另一个临时目录测试术语、关系与续译。不需要网络或第三方库。

```bash
python -B scripts/translate.py run/work run/finished.json run/out
python -B examples/check_revision.py
```

每个段落保留原译两侧的句子候选区间，句数不同时会提示回看。需要逐句严格对照时按句建计划。纯译文保留连续来源行，便于复核 Markdown 表格和标题。PDF 栏序、图内文字、合并表格与版面重建仍需结合原件核对。漏译时 `missing_ids` 列出空行，正文出现占位标记。分批任务不要据此宣称完成。

## 适用范围

同义转写、单位换算和跨语言词序可能触发复核。正则无法判断代词所指、研究设计或术语多义性。术语命中数按原词出现次数截断，不能代替逐句核查。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
