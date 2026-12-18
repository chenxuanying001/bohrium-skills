# 按原文结构制作可检索笔记

在回顾论文时同时找回研究问题、取值、实验条件与限制。摘要里的平均效应常常无法直接用于复现实验，笔记中的关键句必须能回到具体段落。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/notes.py outline demo-work
python -B scripts/notes.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
python -B examples/check_revision.py
```

`exercise.py` 在临时目录重跑基本示例、扰动与格式检查。给它追加一个空目录可以保留这些文件。最后一条命令另测 多篇笔记、章节、单位和出处，用断言核对真正写出的文件，失败时返回非零退出码。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

在 Results 下，卡片 C4 记录偏差减少 2 ms，并保留仅在台架成立的条件。卡片 C6 说明未测现场环境。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`notes.md` 按文章结构组织，`cards.json` 包含来源原句、章节、标签和覆盖情况，`comparison.csv` 支持跨文献比较。引用笔记时给出实际原文页段及短引文。

## 如何判断笔记可复用

先看 `examples/plan.json` 的六类卡片。`section` 指向第一处引文的标题来源 ID。一次引文包含多个来源时，`cards.json` 的每个 anchors 都保留独立的 path、headings、file、loc、quote、start 和 end。偏移以来源单元的 Unicode 字符从 0 起算，end 不包含在切片中。标题识别不准确时，先修正 headings，重建并逐条检查。

| 需要核实的内容 | 操作 |
|---|---|
| 同一篇中的独立章节 | 在计划中设 `"required_sections":["S00001","S00003"]`，检查有来源的卡片是否覆盖。 |
| 条件与边界 | 在结果卡片填 `"links":["C3","C6"]` 即可回查方法与限制。关联必须指向同一篇内的有效卡片。 |
| 多篇汇总在一个 JSON 中 | 用 `"group_by_source_id":true`，以正文原有 source_id 指定 papers 和 paper。若正文只有文件路径，按篇分开建索引。 |
| 只摘录一部分 | 使用 fields 限制本次要求的字段。需要新增字段时再写 extra_fields。 |
| 没有报告 | 给出 status、paper、reason，列出查过的章节和资料缺口。coverage 表示填写过，field_status 给出证据状态。 |
| 被拒条目 | 按 withheld 与 audit.json 回原文核实。修正后再运行，错误卡片不混入对比表。 |

`python -B scripts/notes.py query demo-out/cards.json 偏差` 按别名查找 offset。检索涵盖正文、引文、标签和题录描述，排除 JSON 键和校验值。同形缩写对应多组词时保留歧义。比较前还要确认总体、单位、统计口径和实验条件。

## 适用范围

标题识别不能完全覆盖没有编号的专业标题。数值在证据中出现不等于指标对应正确，跨论文的比较需要人工核对分母与实验条件。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。

## 重新索引与消歧

```bash
python -B scripts/locators.py demo-work
python -B examples/check_stability.py
```

第一条命令生成 `locators.jsonl`。从 locator 复制需要的键，并加入未改写的原句。例如 `{"source_id":"A","paragraph_id":"p1","quote":"原句"}`。也可用 file 配合 line、page 或 pointer。文件中同一段落出现多个副本时再指定 file 或 pointer。候选不唯一时停止该条绑定。短引在单元内多次出现必须补 start。若同时提供 id，也要与这些条件全部一致。重新索引后，用来源位置和原句重新绑定，不能凭文本相似改绑。

第二条命令用临时目录测试顺序变化、同句干扰和异常证据。所有示例为合成数据，运行中不调用远程服务。

### 复核笔记的稳定性

无 id 的卡片由论文、字段、内容、条件和原始证据位置生成短键。调整 cards 顺序不改变这个键。改写文本或挪动原文位置可能改变键，跨版本长期引用请手动分配稳定 ID。显式 ID 重复时不按顺序保留第一条，全部同名项进入 withheld。修复引用后再生成。

`field_status.csv` 每篇每个要求的字段一行。evidenced 表示有已定位笔记，unresolved 只含待定或缺失说明，mixed 同时有上述两类，missing 没有对应条目。比较表里的“未报告”不能作数值 0。查看 `notes.md` 和 `evidence.csv`，确认每个标题、分母和条件实际有据。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
