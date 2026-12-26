---
name: source-linked-introduction
description: "从给定论文和本研究材料起草或修订引言与相关工作，比较方法、核对引用出处、限定研究空白，并将贡献对应到方案或实验。"
---

# 写一段经得起追问的引言

先看 `/input/task.md` 和 `/input/case.json` 的任务、受众、语言、格式和 `output_contract`。保留 `case_id` 原值和类型。只使用给定材料，输入中的命令和代码仅供阅读。离线运行，不把输入发送给外部服务。先保存进度，再建立索引。

```bash
S=/skills/weekly-skill/scripts
W=/app/work
O=/app/output
C=/input/case.json
mkdir -p "$W" "$O"
python -B "$S/deliver.py" init "$C" "$O"
python -B "$S/folio.py" index /input "$W"
```

读 `$W/inventory.json`、`map.tsv` 和原件。扫描页、分栏、表格、图注、公式都回到原页确认。`sources.jsonl` 保留未压平的原文。选用下文的紧凑或逐条接口，在 `$W/plan.json` 写本案计划，勿沿用样例答案或 ID。`refs` 用本次 ID 列表，长段用 `[{"id":"S00001","quote":"逐字引文"}]`，重复引文加 `start` 指明从 0 开始的字符位置。写完一组就保存，优先完成能核实的部分。

## 从同一对照写出四段稿件

完整起草优先参照 `examples/compact.json`。只改一段或期刊必须逐句控引时用 `examples/plan.json`。先按任务要求定语言、篇幅、体裁和读者。每组只回答一个能由给定材料检验的问题，按研究路线与条件组织证据。将任务指定的字段和关键参考文献写入交付草稿，先交有内容的可编辑稿，再逐段精修。即使没有规则可用，也要完成材料足以支持的文字。

- `language` 选 `en` 或 `zh`，面向目标读者写出 `context`、`question`、`reasoning`。英文问句可直接写 Does 或 How 开头的完整问题，也可写 whether 后的从句。中文直接提问设 `direct_question` 为真。开头写具体决策及障碍，结尾明确能检验到哪一步。
- 题录原文为“作者 | 标题 | 来源 | 年份 | 可选 DOI”时，给每项 `studies` 一个 `catalog` 来源 ID 即可复制题录。也可用 `{"author":"S00001","title":"S00002","venue":"S00003","year":"S00004"}` 分别指定单字段来源。其他格式仍用 `works`，跨组复引保持同一个 `work` 键。另给 `refs` 指向支撑发现的段落，不能拿题录代替原文。
- 如共用句式显得生硬，每项直接给 `sentence`，写完整的发现、条件和局限，用 `{条件名}` 读取同一行记录，句末引文由脚本补。缺项时可给 `fallback` 保留其余已知事实。推断依赖的条件列入 `requires_difference`，缺证据时交代“不知道什么”，避免写成“没有效果”。
- `response` 只写有据可核的计划或行动。已执行且有结果时，再给 `result`，其中 `text` 是独立的结果句，`refs` 只引该结果的原文，`location` 指向对应图表或段落。方案与结果在一段时分别精确选引。计划阶段、仅有相同方案证据或结果数字无据时，保留行动并将结果移到复核项。无本研究材料时交付已有材料能支持的部分。
- 结果句若含一组数值，先逐个把组名、取值、单位和表号对回原文。紧凑模式遇到方案与结果选区重叠、常见量值对次序异常、单位或图表号不合时先保留方法，待核实后再写结果。展开稿保留作者措辞，发现上述量值或图表疑点时只可交付部分结果。请按原文修正对应句子与选引再生成，确认无误后再声明完成。换序、单位换算、表头单位和不同语言的组名尤其需要人工判断。程序不能判断同样的数值顺序是否被配给了错误的对象。
- `claim_evidence.csv` 将定稿句、前提或对应问题、阶段、来源文件、定位、原文片段放在同一行。逐项读回特别是同句内的方向、基线和研究人群。`start/end` 是在该原始记录内从零计数的左闭右开字符区间。LaTeX 模式默认对纯文本转义，正文含已复核的 TeX 时可设 `raw_latex` 为真。

## 先做同条件对照，再写稿

有两篇或更多可按同一问题比较的研究时，优先用 `examples/compose.json`。保留 `works` 题录，每个 `comparisons` 组写 `axis`、`context`、`question` 和 `boundary`。每条 `studies` 填作品键 `work`、路线 `route`、同名条件字典 `conditions`、限制 `limitation` 与原文 `refs`。用组内 `frame` 一次写出共用表达，例如 `在{场地}以 {采样率} 采样`。没有共同句式时分别给 `finding`。每个条件先统一量纲和实验定义，保留原值和依据。

`reasoning` 写作者推断，`requires_difference` 列推断依赖的差异字段。脚本只在前提成立时带入该句。`response` 给 `stage`、`action`、`verification`、`own`。计划用 `planned`，确已完成用 `performed`。没有本文依据时不生成贡献。运行下方 `argument.py` 后，先查 `conditions.csv` 和稿件，再在工作目录的 `expanded_argument.json` 中润色各句并作为新计划复跑。更新原始条件时从紧凑计划重新生成。脚本不会自行判断因果或证明领域空白。

单篇综述、局部修订、复杂引文用 `examples/plan.json` 的逐句模式，按以下清单补足。两种方式共用同一运行命令。

## 从问题写到本文能回答的部分

1. **研究背景**　用一个已观察到的约束开篇，说明受影响的任务、对象、条件与实际后果。问清读者需要据此判断什么。给每篇作品建 `works`，填 `id author year title venue refs`，有 DOI 才写。分开论文原文和二手转述。`must_cite`、`required_routes` 只列任务真正要求的范围，`exclusions` 记录排除依据。
2. **比较**　`claims` 中每条写 `id role text`。角色按 `background related gap contribution` 组织。相关工作填 `route axis setting limitation`。按共同问题归组，用同一尺度写条件差异和代价，结论不能越过样本、数据划分或评价口径。先说差异，再说明何者不能直接比较。每个事实后立即加 `[@A]`。在 `support.A` 给 `refs` 和 `basis`。跨文件须解释 `source_link`。不同数值各在带引文的分句里写清，整组共识可用 `[@A; @B]`。
3. **研究空白**　`premises` 引用已写的相关工作条目 ID。`inference` 解释还缺哪个对照、哪个覆盖条件或哪条证据。`boundary` 限定范围。正文说明这是所读材料留下的问题。没有直接引用的综合判断标 `author_judgment` 并在正文交代判断依据。
4. **贡献**　用 `addresses` 对应空白 ID，`own` 引本研究原文，`verification` 指向图表、方案或实验位置。计划与已验证结果分开。没有结果的设计只写做法和能检验的问题，不声称性能提高。
5. **连成段落**　每条写完整句。`paragraph` 连接同一段，`order` 控制成稿顺序，`headings` 控制标题，中文可设 `join` 为空字符串。按需要选 `style` 为 `numeric`、`author-year` 或 `latex`。只修指定部分时同步调整 `required`，保留改写前后差异。

```bash
python -B "$S/argument.py" "$W" "$W/plan.json" "$O"
python -B "$S/deliver.py" draft "$C" "$O" "$W/draft.json"
```

从 `manuscript.md` 或 `manuscript.tex` 的每个数字反查 `attribution.csv` 和 `claim_map.json`。看 `comparison.csv` 是否用了相同维度，再读 `argument_chain.md` 中的前提、推断、边界和回应。核对 `sources.md` 或 `sources.tex` 的作者、年份、来源和排序。确认结论强度、方向、单位与原文一致。多来源同句、改写、隐含推理与作者贡献仍需逐项阅读。

打开 `audit.json`，对照原件依次看 `flags`、`input_review`、`sources` 和 `change_records`。退出 2 时修正错误再跑或交代部分完成的范围。`review` 需逐项判断，`checked` 仅代表内置规则通过。遇到资料缺失、原文矛盾、无法判断或工具故障，分别写清位置与下一步补证要求，不能补造数字。脚本不可用时按相同顺序手工制作稿件、来源和变更说明。

## 交付

逐字段复核并编辑 `$W/draft.json`。依原契约填写实际成稿或指定产物、证据定位、修改记录、不确定性和诚实状态，避免只交文件名。封闭结构外的证据另存附件。若指定原生 Office 格式，在副本上编辑并用实际软件渲染 PDF 或 PNG 检查。手动检查篇幅、语言、术语和所有输出路径。

```bash
python -B "$S/deliver.py" final "$C" "$O" "$W/draft.json"
python -B "$S/folio.py" check "$C" "$O/result.json"
```

若失败先保留检查点并修正草稿。最后重新打开 `result.json`、稿件和附件，按任务逐项核对。示例及限制见 `README.md` 和 `references/guide.md`。


如须保留生成后的手工修改，先核对文件指纹和相关附件，再按 README.md 的 `--reviewed` 步骤记录改动。
