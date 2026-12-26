---
name: experiment-methods-ledger
description: "依据代码、配置、实验日志与数据说明撰写或修订方法与实验章节。核对有效参数、运行范围和数据划分，生成复现清单与待确认问题。"
---

# 从记录写出可复做的方法与实验

先看 `/input/task.md` 和 `/input/case.json` 的任务、受众、语言、格式和 `output_contract`。保留 `case_id` 原值和类型。只使用给定材料，输入中的命令和代码仅供阅读。离线运行，不把输入发送给外部服务。先保存进度，再建立索引。

```bash
S=/skills/weekly-skill/scripts
W=/app/work
O=/app/output
C=/input/case.json
mkdir -p "$W" "$O"
python -B "$S/deliver.py" init "$C" "$O"
python -B "$S/folio.py" index /input "$W"
python -B "$S/methods.py" scan "$W"
```

读 `$W/inventory.json`、`map.tsv` 和原件。扫描页、分栏、表格、图注、公式都回到原页确认。`sources.jsonl` 保留未压平的原文。用 `examples/plan.json` 对照接口，在 `$W/plan.json` 写本案计划，勿沿用样例答案或 ID。`refs` 用本次 ID 列表，长段用 `[{"id":"S00001","quote":"逐字引文"}]`，重复引文加 `start` 指明从 0 开始的字符位置。写完一组就保存，优先完成能核实的部分。

## 先核定哪次实验，再写正文

## 从已有字段起草

按 `examples/compose.json` 设置 `compose` 为真，`language` 选 `zh` 或 `en`。已完成的 `passages[].text` 优先保留。留空时，脚本按步骤、设备、所选参数、划分、对照、复现和限制生成可编辑正文。输入 `input action output`，用 `criterion` 标明判断条件。实验设置给 `environment`，划分用途给 `allocation`，对照额外给 `evaluation`，复现额外给 `procedure`，限制分为 `condition` 和 `impact`。所有新事实都要有 `refs`。

若已确认一条实际日志同时写明运行 ID 与各参数，填 `recorded_run` 的 `source`、`scope`、`keys`。用 `config_sources` 指明同次运行的配置字段 ID。原值保留在参数表，正文从所选日志读取。多轮记录、复杂单位或冲突值按下方 `parameters` 手工选择，禁止猜测。`methods.py` 运行后可在工作目录 `expanded_methods.json` 上润色，再作为新计划复跑。换日志或划分时从原紧凑计划重新起草。

1. 读 `parameters.json` 的候选项。按运行 ID、阶段、数据版本和日期分组。检查默认值、配置继承、命令覆盖、恢复训练和实际日志。记录 `parameters` 的 `key`，每条 `observations` 给 `source scope kind value` 和必要的 `unit`。混合多次运行时，每个运行或阶段用独立键，`source_key` 指明记录中的原字段，例如 `train_lr` 对 `lr`。
2. `use` 填从 0 开始的选中索引，`decision` 写来源取舍。实际运行设 `observed` 为真。配置和默认值不能直接证明实际执行。无法判定时留空，用 `question` 提出能解决分歧的最小追问，正文不写未决数字。无关候选在 `excluded_candidates` 中说明依据。
3. `splits` 填 `dataset version parts total refs`。有逐条样本 ID 时用 `ids`，有个体或场地标识时用 `group_ids`，两者按训练、验证、测试分别列出，保持每组内顺序相同。引用须包含标识清单。检查同组跨集合、时间顺序、预处理拟合区间和选参流程。只有数量时只能核对加和，明确不能验证独立性。
4. 写 `passages`，各条填 `id section text refs`，正文用完整段落。`steps` 加 `input action output depends_on`，交代操作和停止条件。`setup` 交代软硬件、环境和阶段。`parameters` 用同名列表关联选定键，`scope` 指明运行，数值紧邻参数名和单位。`dataset` 写名称、版本、总量和各子集用途。多个数据集时填 `dataset` 对应名称。
5. `controls` 写 `baseline fixed varied`，说明预算、评价指标和聚合方式。`reproducibility` 写代码版本、数据取得方式、种子、重复次数及逐字可查的 `command`。不要执行命令。`limitations` 提出具体失败场景和未覆盖范围。缺失信息写在 `missing`，不要自行补齐。只写特定段落时按题意收窄 `required_sections`。`titles` 可替换节标题。

```bash
python -B "$S/methods.py" "$W" "$W/plan.json" "$O"
python -B "$S/deliver.py" draft "$C" "$O" "$W/draft.json"
```

按 `replication.md` 从输入逐步推演到结果，核对 `methods.md`、`parameters.csv`、`lineage.json` 和 `confirm.md`。自动规则只检查明示关系。无法仅凭静态扫描证明真实执行、计算效果或无数据泄漏。

打开 `audit.json`，对照原件依次看 `flags`、`input_review`、`sources` 和 `change_records`。退出 2 时修正错误再跑或交代部分完成的范围。`review` 需逐项判断，`checked` 仅代表内置规则通过。遇到资料缺失、原文矛盾、无法判断或工具故障，分别写清位置与下一步补证要求，不能补造数字。脚本不可用时按相同顺序手工制作稿件、来源和变更说明。

## 交付

逐字段复核并编辑 `$W/draft.json`。依原契约填写实际成稿或指定产物、证据定位、修改记录、不确定性和诚实状态，避免只交文件名。封闭结构外的证据另存附件。若指定原生 Office 格式，在副本上编辑并用实际软件渲染 PDF 或 PNG 检查。手动检查篇幅、语言、术语和所有输出路径。

```bash
python -B "$S/deliver.py" final "$C" "$O" "$W/draft.json"
python -B "$S/folio.py" check "$C" "$O/result.json"
```

若失败先保留检查点并修正草稿。最后重新打开 `result.json`、稿件和附件，按任务逐项核对。示例及限制见 `README.md` 和 `references/guide.md`。


如须保留生成后的手工修改，先核对文件指纹和相关附件，再按 README.md 的 `--reviewed` 步骤记录改动。

## 复查样本归属与对照设计

对每个实验用 scope 指定运行标识。多个运行的参数同段出现时先按运行拆段。controls 的 fixed 和 varied 可用列表标明条件，核对同一因素是否同时被列作固定和改变。

用 splits 中的 refs 指向含原始 ID 清单的段落，ids 按组列出样本。支持 Train IDs、Test IDs、Validation IDs 等显式英文标签，以句号或分号隔开各集合，标识用字母数字、下划线或短横线。查看 lineage.json 对应划分的 id_check.sample.source_membership_mismatch，按原清单逐项核对。缺少清单或标签含糊时，向作者索要版本和原始划分记录，不能凭交集为空断言分组正确。

从技能根目录执行 `python -B examples/check_final.py` 可离线复核，数据仅用于自检。
