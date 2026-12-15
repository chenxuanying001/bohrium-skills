# 可回查的跨论文知识图谱

让读者从跨篇检索结果回到原句。共现、同名实体或不同条件下的反向结果如果被无依据合并，图谱会对后续提问给出错误路径。

## 一次本地试跑

进入本目录，使用 Python 3.10 或更高版本。内置合成样例只需要标准库。以下命令从示例原料建立索引，再使用已填写的示例计划生成可检查的成品。请把工作和输出目录放在原始材料以外。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/graph.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
```

最后一条命令在临时目录独立重跑正例、扰动样例与格式检查。若要保留全过程，传入一个空目录作为最后一个参数。预期会输出 positive、faults_detected 和 contract_pair。所有示例均为合成演示，不能用作论文证据或正式案例答案。

## 示例输出节选

Trial A 使用 Laser Scan，另一份记录说明该方法测量 depth。用缩写 LS 能反查使用它的研究，也能得到从 Trial A 到 depth 的两跳路径。

## 使用自己的材料

先把第一条命令的输入换成新的材料目录，按 `SKILL.md` 组织本次计划，以新计划替代第二阶段的 `examples/plan.json`。运行脚本前把变量 S、W、O 分别指向脚本、工作与输出目录。脚本会重写同名分析文件，请按版本分目录保存。

`graph.json` 保留别名、类型、边的方向和冲突，`graph.graphml` 可导入图库，节点和边另有 CSV。`queries.json` 保存可复核的路径、原句和位置。

可用 `python -B scripts/graph.py query demo-out/graph.json query.json` 复跑一条查询。query.json 示例为 `{"start":"Trial A","end":"depth","depth":2}`。测试三类问题时分别核对直接边、入边与多跳路径。

## 适用范围

多跳连接仅表明存在路径，不能推出因果或传递关系。深度最多 5 跳，查询设有遍历上限，大图需按主题拆分。对同义改写、跨句指代和版本差异仍需人工判定。

详细输入约定和降级路径见 [使用与复核说明](references/guide.md)。本地自测用 Python 3.12。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格需要 openpyxl 3.x。JSON Schema 深层检查可选用 jsonschema 4.x，缺省执行基础类型和必填检查。没有外部服务依赖。扩展规则时请在 `examples/checks.json` 添加能失败的扰动，并重跑示例。
