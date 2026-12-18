# 引用重排与文献库核对

一处插入或调序会改变后续编号。先让每个引用点稳定指向文献键，再一次性按照稿件最终顺序编号，便于追查错引、漏引和重复条目。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/citations.py catalog demo-work
python -B scripts/citations.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

Drift rose [1].

Both meters were stable [2].

文末列表先列 Demo 再列 Example。示例中的 DOI 字符串只用于检验格式和同一性。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`manuscript.md` 或 `body.tex` 给出更新稿，`references.md`、`references.bib` 为同步文献表，`crosswalk.json` 保存原始键、合并去向、正文跨度、依据和未用条目。

先用 `python -B scripts/citations.py catalog demo-work` 查看候选。跨段引用按各自论断补证据，避免单个引文让整段无关陈述看似有依据。原生 Word 域应在副本中修改并检查域刷新。

## 适用范围

导入器支持常用导出子集。复杂宏、字符串拼接、跨记录继承、文献管理器域代码和专用期刊格式需另核。不会自行联网核实 DOI 或补造出版信息。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。

## 按记录核对引用

阅读文库时，`catalog.json` 中的 refs 对应一条记录的原始行。校对条目边界和跨行字段。对 DOI 比较完整标识，禁止用共同前缀或同年同刊作身份依据。`citation_index` 按每个文献键反查引用点，`range` 是修改前来源单元内的零基字符区间，尾端不含。删除、插入或调序后从新正文重新生成。不能用稿件本身支持稿件。仅有文库元数据时，标为待核，找原文核实论断。

`python -B examples/check_revision.py` 用同年、同刊、同姓的 BibTeX 记录和同年 RIS 记录，检查引用定位、同年消歧、顺序和支持原文。两组记录过去误共享 6 行和 2 行来源，按记录边界定位后均为 0。另检出被截短的 DOI、正文自证、跨记录拼接。只有题录证据时将直接支持降为待复核。用人工标注的短引与原文再确认，离线语法匹配不能证明论文真实或支持该结论。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。

## 正文移位后核查旧编号

原稿有编号表时，在 plan 根部写 `"old_numbers":{"2":"workA","3":"workB","4":"workC"}`，仅对确认是引用的标记加 `"resolve_old":true`。如 `{"sid":"S00001","match":"［２–４］","resolve_old":true}` 将按旧表展开，再去重、重排。用 support 逐键补充论据。范围缺键或非法时保留原标记并报错，不能只改一部分。刻意更改集合须给 keys 与 change_reason，整处删除用空 keys 和 delete_reason。检查 crosswalk.json 的 points、old_numbers、old_keys、canonical 和 citation_index。数组下标、区间数据与纯脚注须区分，绝不整稿无差别替换。

执行 `python -B examples/check_stability.py`。同一合成稿把四个旧号合成三条身份，颠倒文献库时旧逻辑更换 DOI 主键，新版保留 aa。对调段落后 Beta 从 [1] 更新到 [3]，全角范围中的共享条目也同步。缺少旧号 3、擅自删键、重叠编辑均被标出。样稿只有题录，会保留论据复核提醒。此检查衡量编号一致性，论断是否确获来源支持还需回读原文。
