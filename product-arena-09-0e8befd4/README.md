# 带原文证据的微型出版物

把一段论文结论拆成可单独判断的断言。比较对象、适用条件或证据方向一旦丢失，数据库就可能把无显著差异当成正向关系。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/nanopub.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
python -B examples/check_revision.py
```

`exercise.py` 在临时目录重跑基本示例、扰动与格式检查。给它追加一个空目录可以保留这些文件。最后一条命令另测 跨篇身份、方向、条件和单位，用断言核对真正写出的文件，失败时返回非零退出码。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

室内比较保留 4 points 的差值。室外记录使用 null 标注未观察到差异，不继承室内差值。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`claims.json` 可直接读入，`claims.trig` 为头图、断言、溯源与发布信息，`review.md` 供逐条回核。限定断言用 rdf:Statement 表示，避免把负面或不确定陈述写成无条件 RDF 事实。

## 如何核实一条微型出版物

1. 运行 `python -B scripts/nanopub.py candidates demo-work`。`selectors.jsonl` 每一项的 `ref` 可放入计划的 `refs` 数组。切片按标点给出，缩写、公式、指代或分号可能造成误切，先回到完整原段判断。必要时改用多个独立 refs。
2. 每篇以独立的 papers 键收录。含多篇论文的 JSON 需保留各自 source_id。跨文件的元数据和正文必须有共同原标识或可核实的 DOI。仅有相似题名不支持合并。不要用第一篇元数据补第二篇。
3. `claims.json` 的 uid 取决于来源、限定关系及断言文本。相同文件、相同句子且属于不同论文时分别导出。一个实体的 IRI 限制在本篇，不暗示跨篇同名对象等价。
4. `selectors.csv` 用 role 区分元数据和证据。按文件 SHA-256、位置、切片和原文校对。claim_scope.py 识别简单主客比较的明确反向，同时提醒核对推测、否定、比较组和过宽引文。使用 `condition_mention` 和 `comparator_mention` 指明原文措辞。
5. 在安装 RDFLib 7.x 的环境运行 `python -B scripts/readback.py demo-out`。逐条比对四图结构、论文、断言三元组、限定词、元数据原文和证据选择器。自动回读检查的是导出一致性。缺少依据的断言应回到文献重新审核。

`examples/check_revision.py` 的 `make_case()` 和 `exercise()` 演示如何在两篇合成记录中生成 20 项独立的限定比较。修改比较方向、亚组和证据片段，可自行增加负例。

## 适用范围

本地 urn 仅用于复跑标识。未向公共网络注册、签名或分配 DOI。脚本检查引文存在及结构，证据能否推出命题须由阅读者判断。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。

## 重新索引与消歧

```bash
python -B scripts/locators.py demo-work
python -B examples/check_stability.py
```

第一条命令生成 `locators.jsonl`。从 locator 复制需要的键，并加入未改写的原句。例如 `{"source_id":"A","paragraph_id":"p1","quote":"原句"}`。也可用 file 配合 line、page 或 pointer。文件中同一段落出现多个副本时再指定 file 或 pointer。候选不唯一时停止该条绑定。短引在单元内多次出现必须补 start。若同时提供 id，也要与这些条件全部一致。重新索引后，用来源位置和原句重新绑定，不能凭文本相似改绑。

第二条命令用临时目录测试顺序变化、同句干扰和异常证据。所有示例为合成数据，运行中不调用远程服务。

### 复核比较条件与单位

对于同一引文内的多组直接比较，工作流只在同一对对象分别有可识别的比较句、条件原词只命中其中一句时缩短引用。保留定位偏移与修改前后的范围。`condition_mention` 应是原文中的短语，而不是自行补写的组别。核对 `audit.json` 的 bind_comparison_to_condition 记录。真值来自支持该条件的原句，其他组出现过相同数字不构成支持。

自动检查覆盖简单 higher_than、lower_than。若是交叉表、转指、文字省略、多重否定、引文跨段或多种条件共同成立，显式选择所需最小片段，人工检查上下文。精确引文存在不表示结论必然成立。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
