# 带原文证据的微型出版物

把一段论文结论拆成可单独判断的断言。比较对象、适用条件或证据方向一旦丢失，数据库就可能把无显著差异当成正向关系。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/nanopub.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

室内比较保留 4 points 的差值。室外记录使用 null 标注未观察到差异，不继承室内差值。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`claims.json` 可直接读入，`claims.trig` 为头图、断言、溯源与发布信息，`review.md` 供逐条回核。限定断言用 rdf:Statement 表示，避免把负面或不确定陈述写成无条件 RDF 事实。

可选安装 RDFLib 7.x 后运行 `python -B scripts/readback.py demo-out` 复核图的连接与引用。每次修改后再次比较原文切片、断言边界、版本、条件和发布元数据。

## 适用范围

本地 urn 仅用于复跑标识。未向公共网络注册、签名或分配 DOI。脚本检查引文存在及结构，证据能否推出命题须由阅读者判断。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。
