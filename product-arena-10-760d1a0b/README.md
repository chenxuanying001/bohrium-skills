# 可回查的跨论文知识图谱

让读者从跨篇检索结果回到原句。共现、同名实体或不同条件下的反向结果如果被无依据合并，图谱会对后续提问给出错误路径。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/graph.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
python -B examples/check_revision.py
```

`exercise.py` 在临时目录重跑基本示例、扰动与格式检查。给它追加一个空目录可以保留这些文件。最后一条命令另测 同名实例、证据归属和查询过滤，用断言核对真正写出的文件，失败时返回非零退出码。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

Trial A 使用 Laser Scan，另一份记录说明该方法测量 depth。用缩写 LS 能反查使用它的研究，也能得到从 Trial A 到 depth 的两跳路径。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`graph.json` 保留别名、类型、边的方向和冲突，`graph.graphml` 可导入图库，节点和边另有 CSV。`queries.json` 保存可复核的路径、原句和位置。

## 两篇论文如何独立入图

1. 执行 `python -B scripts/graph.py catalog demo-work`。汇总 JSON 的正文候选列在 `paragraphs.jsonl`。示例为两份纯文本，该文件为空是预期行为。每条 JSON 引文从最近的原记录读取论文与段落 ID。无匹配时回到 `map.tsv` 检查字段，不能把内部 S 编号当成组织方段落号。
2. 当任务要求独立追溯原论文时，在计划中列出 `"required_sources":["A","B"]`，将示例 A、B 换成正文的真实标识。再读 `paper_coverage`。任一论文缺节点或边、原始段落号缺失、引用对象与论文不符时，审计会列出缺口。多份文件重复同一观测时，先核对版本和实验条件，再决定是否引用。
3. 确认实体是否代表概念、仪器、物理样本或实验实例。`scope` 可填 concept 或 instance。跨篇合并需 merge_basis 和两篇正文引文，同名样品仍保持不同稳定 ID。可将分开理由写入 `"separations":[{"nodes":["west","east"],"reason":"两地的独立样品"}]`。核对 `alignment_decisions` 后再解释查询。
4. 直接关系的引文应在同一篇内，端点也须在该篇出现。区分原始陈述、转述、推测和推断。`graph.json` 保留节点、边和引文。`evidence.csv` 每个选择器单独一行。物理单位、条件、不同分母和数值均需回原文复核。

### 查询模板

用 `python -B scripts/graph.py query demo-out/graph.json query.json` 执行一条查询。把下列三个对象依次写入 query.json，或在计划的 queries 列表中实际执行。脚本不会把重复的问题当作三个独立查询。

| 问题 | query.json 对象 |
|---|---|
| 从研究到指标经哪些边 | `{"start":"Trial A","end":"depth","depth":2}` |
| 哪些节点指向该方法 | `{"start":"LS","incoming":true}` |
| 找出方法到指标的直接关系 | `{"relation":"measures","support":"direct"}` |

还可按 source_id、paragraph_id、file、relation、condition、polarity、support、metric、unit、population、time 精确筛选。论文和段落过滤要同时命中同一条引文。遇到同名实体可加论文 ID 缩小范围。`ambiguous_or_unknown` 要先复核候选节点，`no_supported_path` 只表示该过滤条件下无支持路径，`truncated` 表示查询未穷尽。

## 适用范围

多跳连接仅表明存在路径，不能推出因果或传递关系。深度最多 5 跳，查询设有遍历上限，大图需按主题拆分。对同义改写、跨句指代和版本差异仍需人工判定。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。

## 重新索引与消歧

```bash
python -B scripts/locators.py demo-work
python -B examples/check_stability.py
```

第一条命令生成 `locators.jsonl`。从 locator 复制需要的键，并加入未改写的原句。例如 `{"source_id":"A","paragraph_id":"p1","quote":"原句"}`。也可用 file 配合 line、page 或 pointer。文件中同一段落出现多个副本时再指定 file 或 pointer。候选不唯一时停止该条绑定。短引在单元内多次出现必须补 start。若同时提供 id，也要与这些条件全部一致。重新索引后，用来源位置和原句重新绑定，不能凭文本相似改绑。

第二条命令用临时目录测试顺序变化、同句干扰和异常证据。所有示例为合成数据，运行中不调用远程服务。

### 核对实际执行的查询

`queries` 中原有问题保持顺序，独立筛选少于三条时，脚本基于已入图关系选择可复跑的问题，检查研究对象的出边、汇入目标的关系、证据类别或指定篇目。补充项目的 purpose 为 supplementary_graph_check，审计同时挂出 review。三条辅助命中不能证明已回答案例的指定问题。若必须只执行原问题，设置 `"suggest_queries":false`。

用 `query_review.csv` 查看问题、条件、方向、返回状态、证据和未决候选，把 query_json 单元格保存为查询文件即可重放。完整路径留在 queries.json。无支持关系不代表原文证明不存在。指定论文需同时核对两篇各自的命名和独立标识，避免把同一文件的不同表示误当独立结果。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
