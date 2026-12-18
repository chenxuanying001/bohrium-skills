# 从配置、日志和数据说明到可复核的方法章节

适合手头有实验记录、配置、数据清单或实验说明的研究者。先区分计划、默认值和运行日志，再把选定的数值、实验条件、数据划分与正文逐段对照。工具不执行输入脚本或命令。

## 用配置和运行日志起草

以下命令使用原示例的同一组材料。在这份计划中，作者填写操作、对照、适用范围和证据位置，运行参数和段落从确认过的字段生成。

```bash
python -B scripts/folio.py index examples/input protocol-work
python -B scripts/methods.py scan protocol-work
python -B scripts/methods.py protocol-work examples/compose.json protocol-out
python -B scripts/methods.py protocol-work protocol-work/expanded_methods.json replay-out
python -B examples/check_stability.py
```

`compose` 为真时，保留作者已写的 `text`，其余段落按 `examples/compose.json` 组织字段。`language` 支持 `zh` 和 `en`，`labels` 调整各字段在正文中的显示名。每条 `passages` 都保留自己的 `id` 与 `section`。七类段落依次使用以下内容。

| 章节 | 需要确认的原始内容 |
|---|---|
| 步骤 | `input action output` 和可选 `criterion`，必要时用 `depends_on` 表示步骤顺序 |
| 设置 | `environment` 给环境或计算设备 |
| 参数 | 从 `recorded_run` 取值，或指定 `parameters` 和 `scope` |
| 划分 | 用 `dataset` 选定 `splits` 的记录，可用 `allocation` 写子集职责 |
| 对照 | `baseline fixed varied`，可补 `evaluation` 说明指标与统计方法 |
| 复现 | `procedure` 给代码版本、数据取得与重复策略，`command` 必须能回到原文 |
| 限制 | `condition impact` 说明具体限制和受影响的结论 |

`recorded_run.source` 只取一条日志的来源 ID。指定的 `scope` 要等于该行唯一的显式运行标识，例如 `run=X`。`keys` 只写需要提取的字段。`config_sources` 给同一轮配置记录 ID。若无法确认来源、同一运行内数值相互矛盾，或涉及带单位的复杂值，改用逐项 `observations` 并解释取舍。扫描结果仅是记录，无法证明程序实际执行。

`lineage.json` 中的 `generated_passages` 列出哪些段落从哪些字段起草。`expanded_methods.json` 可逐段改稿和复跑。若原记录修改，请从紧凑计划重新生成，避免润色稿继续引用旧值。新增九组自检覆盖正确起草、展开回放、重复运行、手工改稿保留、未核实命令、运行错配、对照缺项、日志更新和冲突记录。

## 逐句计划试跑

在本目录使用 Python 3.10 或更高版本。示例只需要标准库。工作、输出与原始输入使用不同目录。另存每一版稿件，程序会改写同名结果。

```bash
python -B scripts/folio.py index examples/input demo-work
python -B scripts/methods.py scan demo-work
python -B scripts/methods.py demo-work examples/plan.json demo-out
python -B scripts/exercise.py
python -B examples/check_revision.py
```

前两行建立索引、列出候选并标记可能冲突。第三行按示例计划汇编方法和实验章节，自动重新扫描当前索引。最后两行各自使用临时目录，验证原有三组扰动和新增十一组对照。例子全部使用自建资料。处理自己的材料时重新索引，按 [SKILL.md](SKILL.md) 和 [字段指南](references/guide.md) 建立本案计划，不能复用样例中的运行结论。

## 读取示例

合成配置记录学习率 0.01。日志 `record.log.txt` 逐字记录 `run=X lr=0.02 seed=42 CPU`。示意稿说明使用 CPU 的运行 X 将学习率设为 0.02，随机种子为 42。清洗步骤与未清洗基线使用相同划分和评价指标。材料只覆盖一次划分，因此没有宣称其他划分能获得同样结果。

记录中的 0.01 仍保留在 `parameters.csv` 里。`selected` 标明本次取值，`decision` 说明依据，`ids` 给出回到 `map.tsv` 的行索引。输入文件的 `.log` 和 `.log.txt` 后缀均识别为日志。识别后仍需核对记录究竟是参数回显、计划还是实际运行。

| 产物 | 用途 |
|---|---|
| `methods.md` | 可编辑的方法与实验章节 |
| `parameters.csv` | 同一参数的候选、作用范围、选中标记和取舍依据 |
| `lineage.json` | 段落来源、步骤关系、数据划分、冲突和清单核对 |
| `replication.md` | 按操作读回复现路径，核对输入、输出、对照和原始命令 |
| `confirm.md` | 可交给作者的补充问题 |
| `audit.json` | 待修正的错误、需复查项、来源和变更记录 |

## 适用边界与维护

退出码 2 表示探测到异常，退出码 0 时仍需看 `review` 项。拟加领域别名时，先为该领域补一组相同值和一组错配值，避免把上下文中的同名符号当同一变量。动态覆盖、无日志运行、未给出分组标识、时间分割与隐含预处理无法只靠自动规则验证。

本地使用 Python 3.12 验证。PDF 可用 PyMuPDF、pypdf 或系统 pdftotext，电子表格依赖 openpyxl 3.x。安装 jsonschema 4.x 可扩展结构校验，否则执行基础检查。工具可离线使用。

## 交付前核验

按题目要求对照 `case_id`、`output_contract` 和实际附件。`deliver.py draft` 可以区分同名 JSON 文件中的对象与数组，并识别常见的本地字段引用。它只准备草稿，顶层或嵌套正文均要按题意审校。不要把自动填入的整篇文本当成特定问题的摘要或短答案。自然语言说明、递归结构、复杂条件与远程引用请对照原始要求人工检查。附加字段不允许时将校验说明放在单独的附件里。

`python -B examples/check_delivery.py` 会在临时目录用合成材料测试嵌套字段、本地定义、案例编号的类型，以及改动来源索引或附件后的处理。脚本以状态为完成的草稿检验空答案，并检查被审计文件与生成记录的一致性。`scripts/package_audit.py .` 检查作品包，不用于校验运行产生的 PDF 或日志。

源索引变化后先从原始材料重新索引，更新证据位置再运行。若 `audit.json` 列出的交付物被手工修改，优先修正计划再生成。对必须保留的人工修改，请重新核对其他附件与正文并同步修改记录。可在 `deliver.py final` 命令末尾附加 `--reviewed "$W/edits.json"`。文件是按输出相对文件名索引的 JSON 对象，每项填入 `sha256`（修改后文件的实际 SHA-256）与 `reason`（复核说明）。确认后 `reviewed_changes.json` 会保留修改前后指纹。该选项不消除源证据错误。
