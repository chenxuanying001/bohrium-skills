# Bohrium Skills · 科研阅读、写作和数据工具

每个题目目录都可以独立使用。进入目标目录，先读 `SKILL.md`，再按 `README.md` 用合成材料复跑。请把自己的材料与输出目录分开保存。

## 第一期 · 阅读与写作

| 任务 | 本地检查入口 | 重点复核 |
| --- | --- | --- |
| [阅读 01 · 科研 PDF 文档解析](product-arena-08-3027d350/) | `python -B scripts/self_benchmark.py` | 阅读顺序、章节、表格归属、上下标和裁剪图 |
| [阅读 03 · 文献翻译](product-arena-01-5a9928c1/) | `python -B scripts/exercise.py` | 段落完整、术语、否定、单位、公式、图号与引文 |
| [阅读 10 · 文献总结与结构化笔记](product-arena-06-6d8cf72b/) | `python -B scripts/exercise.py` | 原文标题层级、6 类笔记、条件和证据 |
| [阅读 14 · 微型出版物](product-arena-09-0e8befd4/) | `python -B scripts/exercise.py` | 最小证据、关系方向、极性和四图 TriG |
| [阅读 15 · 文献知识图谱构建](product-arena-10-760d1a0b/) | `python -B scripts/exercise.py` | 别名与类型、证据冲突和查询路径 |
| [写作 02 · 学术语言润色](product-arena-02-7051d92d/) | `python -B scripts/exercise.py` | 逐句清洁稿、编辑差异和限定强度 |
| [写作 04 · 参考文献与引用管理](product-arena-03-429cc14d/) | `python -B scripts/exercise.py` | 正文编号、文献版本、支持证据与 BibTeX |
| [写作 08 · 引言与相关工作写作](product-arena-04-4b82ad21/) | `python -B scripts/exercise.py` | 按路线比较、研究空白推导和贡献依据 |
| [写作 09 · 方法与实验章节写作](product-arena-05-64faa4a2/) | `python -B scripts/exercise.py` | 参数取舍、实际运行、对照与数据划分 |
| [写作 13 · LaTeX 写作与编译](product-arena-07-865de7e4/) | `python -B scripts/exercise.py` | 模板、引用、数学含义和实际构建日志 |

PDF 的合成自测使用 PyMuPDF。LaTeX 的默认检查只读源码，可按目录说明指定已安装的引擎进行真实编译。微型出版物可用 RDFLib 7.x 独立回读。

## 第二期 · 科研工具

九个可以独立使用的科研 Skill。按任务打开对应目录，先读 `SKILL.md` 和 `README.md`。每个目录包含独立脚本、示例和 `SUBMISSION.md`，可以单独下载和复跑。

| 任务 | 从哪里开始 | 重点复核 |
| --- | --- | --- |
| [科研数据清洗与处理](challenge-a0e888fa/) | 数据字典、原始表格、单位规则 | 指标、单位、缺失值、清洗前后行数 |
| [统计分析与结果解读](challenge-c0e1e220/) | 明确比较目标与分析单位 | 假设、效应量、区间及局限 |
| [科研数据可视化](challenge-9562cc8d/) | 数据表、图形要求 | 图表与数值依据是否一致 |
| [多步骤数据分析 Agent](agent-6aefb2fd/) | 运行 `python examples/replicate_demo.py` | 核对保留行数和实际检验样本量 |
| [系列图的素材与风格统一](challenge-c6011c12/) | 图稿、样式和对象映射 | 对象数量、文字位置、图稿尺寸 |
| [文字修正与中英双语排版](challenge-f2630d48/) | 原图和授权替换表 | 语言要求、标签碰撞、未编辑区域 |
| [学术 PPT 生成与编辑](ppt-6ad93034/) | 研究材料或初始演示文稿 | 数据、单位、源文定位 |
| [学术 PPT 模板与格式适配](ppt-710fbc72/) | 目标模板和原始内容 | 母版、可编辑性、逐页证据 |
| [论文转学术 PPT](ppt-c7b80f0d/) | 论文正文、图表、听众和时长 | 图文对应、引文、讲者备注 |

## 第二期工具的本地使用

1. 下载仓库，进入所需题目的目录。在独立 Python 环境中按该目录的使用说明准备依赖。
2. 使用示例或有权使用的材料，先在空白输出目录试运行。运行 `python scripts/package_audit.py .` 可检查文件结构。
3. 按任务检查生成的图表、数值、文本和来源。自测数据用于复现边界情形，不代表正式评测结果。遇到缺失文件或证据不足时，保留部分结果及说明。

仓库只包含作品和复跑说明。正式评测的案例数据由平台提供。
