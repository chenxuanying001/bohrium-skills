# 可复现的 LaTeX 修改与构建记录

本目录为独立 Skill。Python 3.10 以上即可运行静态检查和内置演示。样例用 article 模板、独立 detail.tex、数学公式、表格和文末引用，所有数字与名称均为合成示例。

## 复跑

```bash
python -B scripts/exercise.py
python -B scripts/exercise.py tectonic
```

第一条检查原稿、修订稿和日志分类。第二条在装有 Tectonic 且具备本地资源缓存时进行真实构建。也可以指定 xelatex、pdflatex 或 lualatex。若要保留中间文件与 PDF，可在引擎后补一个新目录名。

```bash
python -B scripts/texcheck.py examples/revised/main.tex demo-build --before examples/original --checks examples/checks.json --engine tectonic
```

预期合成结果为单页 compiled.pdf，公式显示 `y_i = x_i - b`，表格的 High 行由 18 mm 校正到 16 mm。引用 [1] 与公式和表格的编号可以定位。原件包含两处未定义引用以及两处字面约束错误。修订过程由 changes.diff 复核。

## 用于其他项目

先复制项目，保持入口在工作副本根层。对本次任务编辑源码和核对清单后执行上述命令，替换源路径、引擎、比较目录与输出目录。每轮使用新的空目录。检查脚本通过独立临时目录构建，留存清洁源码、相对路径、SHA-256、命令顺序、引擎版本、标准输出、末轮诊断与实际生成的 PDF。标准引擎会识别常见的 Biber 或 BibTeX 任务再复跑交叉引用。禁止 shell escape。Tectonic 使用离线缓存及受限模式。可选安装 PyMuPDF 生成首屏 PNG 和抽取文本。

| 观察结果 | 接下来检查 |
| --- | --- |
| 找不到文件 | 主文件所在目录、路径大小写、扩展名、模板版本和图形搜索路径 |
| 未定义命令 | 报错第一行的宏、模板冲突、缺包、引擎与字体 |
| 数学或表格错误 | 前一行的括号、数学环境、列数、换行、对齐符、负号和指数 |
| 引用未收敛 | label 重复、正文 cite 键、文献后端、辅助文件是否生成 |
| 无报错却排版错误 | 逐页检查溢出、断行、表头、缺字、脚注与浮动体位置 |

退出码 2 表示硬检查失败或请求的构建未完成。compiled_needs_review 要逐条查看日志。静态扫描针对通常的明文命令，宏展开、动态路径、复杂的索引、外部转换或目录布局可能需要额外处理。只复制常见文本和资产类型，文件清单见 `scripts/texcheck.py`。不要把静态扫描当作执行任意源码的安全保证。只在隔离环境使用已核对项目。发布前复查参考文献来源与源码授权，避免把判题原文或私有附件加入作品包。
