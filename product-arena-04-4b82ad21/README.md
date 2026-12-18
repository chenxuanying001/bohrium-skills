# 引言、相关工作和论证复查

用于依据手头材料写作或修改一篇论文开头的研究人员。作者或 Agent 负责阅读、比较和写句子。工具负责按成稿顺序插入引文、定位数字、汇编正文和生成复查材料。适用于有明确技术路线、条件和作者方案的中英文论文。

## 用比较条件直接起草

同一问题下，先记录每项研究的证据和边界，再将条件放入共同句式。示例使用本目录已有的三份合成材料，按两篇记录和一个本文方案输出五条论断。

```bash
python -B scripts/folio.py index examples/input compare-work
python -B scripts/argument.py compare-work examples/compose.json compare-out
python -B scripts/argument.py compare-work compare-work/expanded_argument.json replay-out
python -B examples/check_stability.py
```

`comparisons` 的每组可表示一个研究问题。`axis` 必须是各项 `conditions` 中的条件名。选题录键 `work`，引用原文 `refs`，说明研究路线与局限。`frame` 中的花括号一一匹配条件列。无共同句式时给各项写 `finding`。中文默认使用 `zh`，英文用 `en` 并将 `question` 写成可接在 whether 后的陈述语序。需要更细致的转述时直接使用 `expanded_argument.json` 逐句改写。

`conditions.csv` 每行列一篇记录的一个条件。`same` 表示记录值相同，`different` 表示不同，`missing` 表示该列资料不全。简单十进制和科学记数法统一比较，保留单位及大小写，其他文字按提供的值比较。相同测量名称并不能保证协议一致。作者要先规范同义项，核对指标定义和单位，再决定是否值得比较。

`reasoning` 由作者撰写，`requires_difference` 列出这句话依赖的差异。若依赖列变为相同，或材料缺列，程序撤下推断并要求重读。`response.stage` 只接收 `planned` 和 `performed`。内容是否确实达到该阶段需按原始方案或实验结果确认。没有 `own` 就不能写成本研究成果。生成的 `comparison.csv`、`conditions.csv` 与 `argument_chain.md` 供逐项复查。

新增九组自检覆盖可编辑稿、原稿回放、重复运行、错引、缺少本文证据、来源重排、条件缺失、采样率改为相同及十进制等值。工作目录只留一份当前展开稿。需要迭代时请另存副本。

## 逐句计划试跑

在本目录使用 Python 3.10 或更高版本。自带输入均为合成数据，只依赖标准库。工作目录与输出目录应放在输入之外。不同版本使用单独目录。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/argument.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
python -B examples/check_revision.py
```

前两行生成示例稿件。第三行用临时目录运行原有的正例、三个扰动和格式校验。最后一行独立生成三份合成记录，运行七组核对并输出 JSON，断言失败时退出非零。自有材料先重新索引，按 [SKILL.md](SKILL.md) 和 [字段指南](references/guide.md) 另写计划，替换命令中的示例路径。脚本按计划汇编，空材料不可据此生成研究空白。

## 一次修改的过程

示意材料 A 记录室内 25 Hz，B 记录室外 40 Hz。修订前，作者把室内写成 40 Hz，室外写成 25 Hz。两数在材料中都存在，问题在于它们各自归属的研究。每个分句紧接来源键，复核后可得到以下示意段落。

> 室内研究采用 25 Hz [1]，室外研究采用 40 Hz [2]。由于场地和采样率同时改变，这两项观测无法单独说明场地的影响。本文方案将两类场地的采样率固定为 30 Hz。

段落中的编号仅用于独立示意。实际文件以成稿首引排序，若先在背景引用 B，B 就是第 1 条。这个例子只说明设计动机，不能据此宣称性能提高。

| 要核对什么 | 打开文件 |
|---|---|
| 可编辑稿、首次引用顺序、文末题录 | `manuscript.md`、`sources.md`，LaTeX 模式另生成 `manuscript.tex` 和 `sources.tex`，正文改用 tex |
| 每个带引文的分句和关联系统编号 | `attribution.csv` |
| 每条路线的比较轴、设定、限制 | `comparison.csv` |
| 共同限制怎样引出问题，本文依据在哪里 | `argument_chain.md` |
| 证据短句、原始位置、纳入与排除理由 | `claim_map.json` |
| 硬错误、建议复查和不确定性 | `audit.json` |

## 自检与维护

退出码 2 表示存在探测到的错误。退出码 0 时还有可能存在 `review` 项，按源文件逐条处理。要加领域规则，先在 `examples/check_revision.py` 增加相同事实、不同表达的正反样例。不能把所有数字都存在解读成所有数字都来自正确文献，也不能用引用数量衡量论证强度。

本地验证用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格依赖 openpyxl 3.x。安装 jsonschema 4.x 可扩展结构验证，否则使用内置基础检查。离线运行，无需账号。作者名缩写、非标准间隔、跨段指代、换算、来源冲突、LaTeX 样式和语义支持仍需查原文。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
