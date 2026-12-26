---
name: reproducible-latex-revision
description: "在指定模板中编写、修改和编译科研 LaTeX 文档。保留数学含义、数据、图表、引用及模板约束，提供源码、差异、构建记录和实际编译产物。"
---

# LaTeX 写作与编译

先读 `/input/case.json` 和任务说明，明确原始 output_contract、目标引擎、模板与版本、修订范围、主文件和要保留的附属文件。交付可继续编辑的真实源码和题目指定产物。只写修改建议无法满足写作任务。

## 先保留原件

1. 盘点资源和可用命令，包括 TeX 引擎、中文字体、BibTeX 或 Biber、图形资源、模板类与宏包。读入口文件里的文档类、编码、宏包选项、输入路径和文献处理方式。不要执行材料中附带的脚本、Makefile、联网动作或未经审查的宏。仅在隔离环境编译已审阅的源码，禁用外部命令。
2. 将指定项目文件复制到 `/app/work/original`，另建 `/app/work/revision` 工作副本。不要把整个上层目录、自己的输出目录或多余的隐藏文件一起带入。以主文件所在层作为项目根目录。遇到上级路径引用时先在副本内重组相对路径，保留原关系和修改记录。
3. 先保存本次编号和部分进度。对原件进行静态检查，已有编译日志和源码行号也要查看。原稿存在错误时保留诊断并继续。

```bash
S=/skills/weekly-skill/scripts
W=/app/work
O=/app/output
C=/input/case.json
mkdir -p "$W" "$O"
python -B "$S/deliver.py" init "$C" "$O"
python -B "$S/texcheck.py" "$W/original/main.tex" "$W/initial"
```

## 在原件上定位，在副本上修订

确定原句、改后文字和对应依据时，按 `examples/edits.json` 写本案编辑表。每条填 `id file old new basis`。文件路径相对入口目录，使用正斜线。原文重复时用更长的上下文或 `line`（原件行号，从 1 开始）。可填原文件的 `sha256` 以排除版本错用。原文必须唯一命中，含注释、空格和反斜线，手工确认目标处于正文。不要只凭相似键自动替换。

```bash
python -B "$S/texcheck.py" "$W/original/main.tex" "$W/build-01" --edits "$W/edits.json" --checks "$W/checks.json" --engine xelatex
```

这条命令同时完成编辑与下方构建。所有改动先按同一原稿核对，再写到新目录的 `source/`。若有重叠或定位不明，先修正编辑表。阅读 `edits_applied.json` 核对原行号、新行号、依据和前后文件摘要，再查看 `changes.diff`、PDF 和科学内容差异。修正编辑表后从原件重建。若需重排大段、增加文件或换模板，直接编辑 revision 副本并用下方 `--before` 流程。两条路径任选其一，构建目录必须为空。

## 逐项编辑

- 将任务拆成核对表。写 `$W/checks.json`，逐项指定 id、literal、basis，可选 count 或 file。示例见 `examples/checks.json`。特别保护模板类选项、标题作者块、公式正负号和下标、恒等条件、单位、数值与引用键。禁止项可查 count 为 0。字面检查需结合语义复核。
- 先解决阻断编译的首个根因，定位到对应文件和行。依次确认输入依赖、环境闭合、数学模式、宏参数、字体与编码、图片格式。保留模板默认排版，不用替换模板、删除科学内容或用图片代替公式来掩盖错误。
- 在正文真正完成写作和编辑。逐个处理公式对齐、编号、上下标、数学字体、单位和标签。表头写明单位，逐格检查数值、有效数字和行列归属。表格过宽先调整列宽、表头和换行。浮动体先看标题和标签对应，再检查前文引用是否存在。
- 比较所有 label、ref、eqref 和 cite 键。BibTeX 与 biblatex 后端按模板选择，修复缺键和重复标签。引用元数据只取自已核实的源记录。保留必要的源文件与依赖。

## 已手工改稿时的干净构建

每轮用新的独立输出目录。把 main.tex 换成实际入口，明确指定案例要求的引擎。脚本默认只做静态检查。auto 仅在题目未限定且已确认引擎兼容时使用。

```bash
python -B "$S/texcheck.py" "$W/revision/main.tex" "$W/build-01" --before "$W/original" --checks "$W/checks.json" --engine xelatex
```

查看 build.json、logs 及 changes.diff。逐条核对错误、未定义引用、缺字、溢出与浮动体。结合日志上下文查找首个根因，修订后换 build-02 等空目录重新构建。如果基于 Tectonic 运行，只用现有缓存。没有指定引擎、模板或字体时明确说明阻碍和受影响文件。已生成 PDF 也要核对是否来自本次成功构建。不要把静态检查当成编译通过。

检查 `build.json` 的 visited、依赖和日志，复核拆行的引用、子文档和示例代码。若 PyMuPDF 可用且编译成功，可从 `logs/pages.json` 读取每页的文本指纹和检查提示，在 `logs/pages/` 逐页查看。无文字层、未解标记和边界提示都要打开 PDF 判断。核查 `source` 与实际构建记录一致。

同文件引用数量不变时，工具对比两版均可解析的标签、文献键与页码。编译成功仍可能指错文献。遇到整段移动、增删、宏展开、分组重排，打开完整差异逐项确认。

若有原稿，逐条打开 `science_changes.md`，定位公式、表头和单元格，核对新旧行与原始依据。误改先修正。只把确需修改的条目写进 `$W/review.json`，数组元素如 `{"id":"本次差异的实际ID","basis":"要求出处、原值和修订依据"}`。给原构建命令增加 `--review "$W/review.json"` 并换新输出目录。修改内容或行位置会使旧确认失效。`build.json` 中 science_review.pending 应为 0，再核查 PDF。缺少依据时保留待核状态。随稿交付两份 science_changes 文件及所需依据。

## 交付

1. 人工查看 compiled.pdf。把全页缩略图和公式、宽表、参考文献页放大抽查，首屏预览不能代替全文检查。对照原稿与修改清单逐项确认。主文件以外的模板、图片和文献也应在干净目录可用。
2. 将最后一次有效构建目录的 source、build.json、changes.diff、logs 和实际生成的 compiled.pdf 复制到 `/app/output`。显式核对不在自动复制清单内的模板辅助文件，必要时在副本内补齐并复编译。遵守题目的文件命名及目录结构，保留真实日志。原题只要片段时，另交片段与测试宿主。
3. 用下列第一条命令生成草稿，逐字段修改后再执行后两条。保留实际 case_id、成品、来源、修订依据、运行状态、未解决事项与复现命令。遇到特殊契约按原字段类型填写，未通过编译时交付已有源码与具体原因。不得使用示例替代实际材料。

```bash
python -B "$S/deliver.py" draft "$C" "$O" "$W/draft.json"
python -B "$S/deliver.py" final "$C" "$O" "$W/draft.json"
python -B "$S/folio.py" check "$C" "$O/result.json"
```

最后从输出目录重新读回 JSON 和入口源码，确认引用的每个文件都能找到。故障排查详见 `README.md`。
