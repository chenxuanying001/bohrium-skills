# `sci-figure-bilingual-typesetter` — 科研绘图文字修正与中英双语排版 Skill

面向 **G04｜文字修正与中英双语排版** 的可复用 Skill 工具包，支持 `.svg`、`.png`、`.jpg`、`.jpeg`、`.webp` 与单页 `.pdf` 科研图稿的错字/量纲符号勘误、单语/中英双语精准排版、外部生图模型提示词蓝图生成与区域像素防漂移校验。

## 目录结构

```text
sci-figure-bilingual-typesetter/
├── SKILL.md                                          # Agent 标准四步执行入口（含 YAML frontmatter）
├── SUBMISSION.md                                     # 参赛说明（好任务 / 好作品 / 好效果）
├── README.md                                         # 调用指南、输入输出契约与能力边界说明
├── scripts/
│   ├── figure_typesetter.py                          # 主 CLI（run / standalone / composite-guard）
│   ├── text_rules.py                                 # 语言模式锁（防中文提问陷阱）+ 科学原子分词折行
│   ├── font_engine.py                                # 跨平台 CJK+Latin+Math 逐字形 cmap 回退与上下标合成
│   ├── layout_solver.py                              # 同组字号均衡 + 障碍物排斥防碰撞布局 + SVG/光栅无损渲染
│   ├── contract_guard.py                             # Harbor 原子检查点与闭合 JSON Schema 契约守卫
│   ├── self_benchmark.py                             # 4 案例自动化合成基准测试（临时目录运行，零二进制残留）
│   └── package_audit.py                              # UTF-8 纯文本、文件大小与零密钥合规自检脚本
├── references/
│   ├── typography_and_image_gen_playbook.md          # 科学符号核对、折行字号规则与生图模型控制手册
│   └── runtime_contract_and_fallbacks.md             # Harbor 运行契约变体与异常降级矩阵
└── examples/
    ├── minimal_case_example.json                     # 最小合成输入案例示意
    └── minimal_output_walkthrough.md                 # 对应输出产物与核对报告结构说明
```

## 快速调用

### 1. Harbor 标准评测模式

```bash
python3 scripts/figure_typesetter.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

自动生成：
- `/app/output/<updated_figure>`：严格对应目标语言版本（`en` / `zh` / `bilingual`）的更新后图稿（绝不生成多余语言版本）。
- `/app/output/label_check_report.json` 与 `/app/output/label_check_report.md`：逐项标签核对明细表。
- `/app/output/result.json`：满足案例 `output_contract` 的结构化结果元数据。
- `/app/work/image_gen_prompt.txt` 与 `/app/work/layout_plan.json`：供生图模型调用的精确区域与逐字文本蓝图。

### 2. 独立命令行复用模式（无 `case.json`）

```bash
python3 scripts/figure_typesetter.py standalone \
  --image ./my_figure.png \
  --spec ./bilingual_glossary.csv \
  --lang bilingual \
  --output ./output_dir
```

### 3. 外部生图模型非目标像素无损恢复护栏

```bash
python3 scripts/figure_typesetter.py composite-guard \
  --source ./my_figure.png \
  --candidate ./raw_model_edit.png \
  --plan /app/work/layout_plan.json \
  --out ./guarded_figure.png
```

### 4. 本地自检与合规审计

```bash
python3 -B scripts/self_benchmark.py
python3 -B scripts/package_audit.py
```

## 适用边界与限制

- **输入前提**：需要替换的准确文本或已确认的中英术语对照表由输入给定；本工具不臆造未给定的专业术语翻译，也不删减任何科学限定语。
- **背景复杂度**：纯色、渐变或带框流程图/曲线图可通过内置连通域擦除与调和扩散无损重建；压在复杂电镜照片纹理上的无框文字建议配合外部生图局部重绘与 `composite-guard` 使用。

## Quick offline verification

From this directory run `python scripts/self_benchmark.py --keep-dir ../typesetting-check` in a fresh destination. Review both the image and the JSON. The example with an unmatched target must remain partial. In the English-only graphic the language of the prompt must not change the artwork. Check that bilingual labels avoid collisions, that table-provided replacements match verbatim, and that pixels outside the authorized edit area remain unchanged. These generated fixtures are for local validation only.
