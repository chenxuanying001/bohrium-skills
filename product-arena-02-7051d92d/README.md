# 学术润色与逐句修改说明

修复语法和表达问题，同时保留论断强度、适用条件和证据。作者应能逐项接受或拒绝修改，并看出一次改写是否改变了原意。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/polish.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

原句 The sensor show a signal lag of 8 ms [2].

改句 The sensor shows a signal lag of 8 ms [2].

修改理由为单数主语使用第三人称单数动词，数据和引文保持原样。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`manuscript.md` 为可编辑清洁稿，`changes.csv` 列出原句、改句、分类和理由，`alignment.json` 存原文定位和字符级差异，`terms.csv` 供全文术语复核。

若编辑授权只包含语言，不动模型或数据解释。修改清单应让作者能在不采用其余修订的情况下单独回退这一句。跨句移动引文需附上下文依据。


## 只填写当前一批

从本题根目录运行。输入为本包的合成材料。使用真实材料时替换 `examples/input`，并依据 `SKILL.md` 明确处理范围。这里先建立主计划，在 `master.json` 中确定 `terms` 后执行第三条命令。短文可直接填好整份主计划。

```bash
python -B scripts/folio.py index examples/input run/work
python -B scripts/polish.py seed run/work run/master.json
python -B scripts/polish.py next run/work run/master.json run/batch1.json --limit 2 --chars 3600
```

只填写 `batch1.json` 各行的 `after`、`reason`、`kind`、`uncertainty` 或 `verbatim_reason`，保留其他字段。处理不了的行可暂留空。行数和字数按原文计，单行超过预算时只取这一行。预先核对句界后可用 `seed --sentences` 按句切分或用 `--no-sentences` 维持整段。新批次默认最多取 8 行、3,600 原文字符，不含上下文。先决定分句粒度再启动计划。

```bash
python -B scripts/polish.py merge run/work run/master.json run/batch1.json run/next.json
python -B scripts/polish.py next run/work run/next.json run/batch2.json
```

`merge` 只向原计划的空白行添加非空内容，使用新文件名保存。它核对原文索引和计划版本、术语表、行号、定位、原文与上下文。收到过期批次、错行或重复 ID 时回到最新主计划重取一批。每次以刚生成的新计划继续，重复至 `pending` 为 0。请勿把 `next` 生成的局部批次当成完整计划交付。切换稿件需重新建索引并生成计划。

## 异常定位

- `changed_units` 包括常见复合单位的分母和指数。`changed_comparisons` 对照比较符和右侧数值。保留公式内容，正文的 µ 与 μ、数值和百分号之间的空白、引文的中英文括号等可等价。未识别单位、倒置不等式、复杂宏和单位换算仍需人工检查。
- 在 `alignment.json` 中，`source.start` 和 `source.end` 相对索引单元。句界、`term_map` 与 `review_claim_assignment` 中的区间相对该条的 `before` 或 `after` 字符串，均从零计、右端不含。只在同一段或句内有多个术语、当前词及其目标只有一个对应位置时，提示词附近数值、引用和限定信号的变化。比较时使用简易分句，无法替代语义判断。
- 词表受控项只覆盖散文，公式和引文独立核对。重叠词取同一起点的最长匹配。同一目标写法须满足多个原词的合计需求。若短缺，`terms.csv` 报告各原词能确认的命中下限，`term_map` 留下候选位置。多义词、单复数与跨行断词需人工判读。
- `audit.json` 中的 `partial` 需要修复或标明缺口，`review` 要逐项判断，`checked` 仅表示已实现的规则未发现问题。调换目标短语顺序、本应保留的外文缩略语等仍可能要回查。保存新结果前先确认主计划、词表与原始文件版本一致。

## 按句撤回修改

先用完整计划和 `polish.py` 生成 `manuscript.md`、`changes.csv`、`alignment.json`、`choices.json`、`terms.csv` 与 `audit.json`。以下使用上方的最小演示，输入仍是 `demo-work`，计划仍是 `examples/plan.json`。

把 `demo-out/choices.json` 复制为 `demo-work/choices.review.json`。保留所有改动行，仅将需撤回行的 `decision` 改为 `revert`，在 `note` 说明理由。其余保持 `keep`。不要在决定单中直接重写正文。示例撤回只为演示机制，实际审校应先看原句是否有语法或事实问题。

```bash
python -B scripts/polish.py decide demo-work examples/plan.json demo-work/choices.review.json demo-work/reviewed.json
python -B scripts/polish.py demo-work demo-work/reviewed.json demo-reviewed
python -B examples/check_revision.py
```

复核时保留旧版与决定单。`decide` 核对原稿、计划、单元 ID 和对应文本。新计划中的 `reverted` 保存被撤回的建议和理由，旧计划不变。逐句重读已撤回处的上下文、术语及指代。若需替换为新的改法，请在计划副本中重写对应行，再生成清洁稿和新的决定单。

独立测试在临时目录用 3 句人造稿测试主谓一致与语气，撤回删掉 may 的一处改动，保留两处语法修订，并从字符差异恢复全部原句。范围仍限于编辑后的文本，特殊排版、复杂公式和期刊模板需要在原生格式中复核。

## 核实审阅依据

`choices.json` 每条修改都显示 `source` 定位和 `review_codes` 提示。按 ID 回看 `audit.json` 中的对应证据。只修改 `decision` 与 `note`，勿改顺序、定位、旧稿内容和提示。`decide` 检查决定单摘要以防编辑时误删或误改信息。这个检查用于排查误操作，不提供防伪保证。接受修改时可把依据写入 `note`，随后在新计划、对齐记录与改动记录的 `decision_note` 中复核。

用 `python -B examples/check_stability.py` 在独立目录复验。测试覆盖中英并列组、阈值方向、等价重排、审阅单删改和三次独立组稿。

## 数值与主张范围

`review_bound_direction` 指出数字附近的上下限改变。例如从 “at most 14” 改为 “at least 14” 时，数值相同，限制方向相反。严格小于和小于等于也分别处理。措辞与 ≥、≤ 等符号表示同一界限时，`review_bound_notation` 保留写法提示，仍需核实比较对象。数字、单位、公式或独立否定变化继续单独检查。

`review_parallel_binding` 针对分别、依次或 respectively 标明的并列组。把每个研究对象的确切名称放入 `terms`。当至少两个对象各出现一次且数值数量一致时，按各侧的列举顺序回查对象和数值。若两侧同步调整对象和数值的顺序，映射可以保持不变。对象重复、多个时间点、混合量纲、额外年份和嵌套列表可能无法唯一对应，需自行列出对象与数值的对应表。

## 保留结构

对 Markdown 和 TeX 等源码，保留同文件连续行之间的单换行，避免给表格行插入空段。若标题级别、链接地址、竖线数量、部分 TeX 标签或环境发生变化，`review_document_structure` 提示复核。自测把表格和 TeX 片段原样组回，并对调换的链接与标签发出提示。复杂宏、嵌套链接、排版命令和原文件空行数仍需结合源文件检查。

## 适用范围

英文缩写分句、模拟词与多义词需人工复查。自动检查可提示限定词变化，无法保证语义完全等价。含特殊排版的文稿还需在原生格式中套用修订并核对渲染。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
