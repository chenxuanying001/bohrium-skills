# 最小完整调用示例 (Minimal Single-Plan Invocation Walkthrough)

> **[示例声明 / SYNTHETIC EXAMPLE NOTICE]**  
> 本文档展示的所有输入、SQLite 表名与输出摘要均为**合成示意示例（Synthetic Illustrative Example）**，仅用于演示 `sci-dataviz-publication-skill` 的单计划多图命令行接口、输出结构与七门禁校验流程，**不代表、也不冒充任何正式评测案例的结果**。

---

## 1. 一键运行自包含合成基准与生成演示 SQLite 库

无需任何外部私有数据文件，直接运行 `scripts/self_benchmark.py` 即可在临时目录动态创建合成 SQLite 数据库，执行全链路规划 → 清洗与精确快照对账 → 单次多图出图 → 隔离目录独立脚本复跑 → 七门禁 SVG 图元/版式审计及 10 项对抗导出变异检测，并在退出时自动清理临时二进制产物：

```bash
python /skills/weekly-skill/scripts/self_benchmark.py
```

如需在本地外部草稿目录生成与 `examples/minimal_case.json` 对应的合成 `synth_catalyst_demo.db`（含 `kinetics_trials` 表）以逐条体验下方命令：

```bash
python /skills/weekly-skill/scripts/self_benchmark.py --generate-demo-fixture /tmp/catalyst_demo
```

---

## 2. Harbor 标准案例四步单计划确定性调用流程

假设案例输入位于 `/input/case.json` 与 `/input/task.md`，工作目录为 `/app/work`，正式交付目录为 `/app/output`：

### Step 1：初始化契约检查点、探测资产并生成 `/app/work/analysis_plan.json`

```bash
python /skills/weekly-skill/scripts/viz_toolkit.py inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

- **作用**：原子初始化 `/app/output/result.json` partial 检查点（严格保留原始 `case_id`，并在 `/app/work/generation_state.json` 建立指针归属追踪），扫描 SQLite 主外键、字典表与配套 CSV 快照，并输出可编辑的 `/app/work/analysis_plan.json`（含数据源、去重策略、SQL 作业及全部所需图件的 `figure_jobs` 列表）。

### Step 2：按计划一键执行统计、多图渲染、三栏视觉样张与七门禁图元审计

```bash
python /skills/weekly-skill/scripts/viz_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output \
  --plan /app/work/analysis_plan.json
```

如需在计划外单独追加一张定制命名图件并自动注册进交付清单（注意使用 `--out-dir` 与 `--work`）：

```bash
python /skills/weekly-skill/scripts/viz_toolkit.py plot \
  --data /tmp/catalyst_demo/synth_catalyst_demo.db \
  --chart-type raincloud_comparison \
  --group catalyst_group \
  --y reaction_rate_umol_min \
  --journal-preset single_col \
  --figure-stem figure_rate_single \
  --out-dir /app/output \
  --work /app/work \
  --case /input/case.json
```

### Step 3：查阅证据索引、三栏视觉联系表与七门禁审计报告 (`figure_audit.json`)

检查 `/app/work/evidence_index.json` 与 `/app/work/visual_contact_sheet.png`（`Original | CIE L* Grayscale | Deuteranopia`）。也可对任意清单独立运行七门禁核验：

```bash
python /skills/weekly-skill/scripts/viz_toolkit.py audit \
  --manifest /app/output/plot_manifest.json \
  --out /app/output/figure_audit.json
```

示意七门禁审计输出（`[SYNTHETIC EXAMPLE OUTPUT]`）：

```json
{
  "audit_version": "5.0",
  "gate_count": 7,
  "passed": true,
  "failed_gates": [],
  "actual_min_rendered_fontsize_pt": 7.3,
  "min_font_floor_pt_ok": true,
  "gates": {
    "vector_and_font_embedding": {
      "passed": true,
      "pdf_width_mm": 175.0,
      "svg_width_mm": 175.0,
      "pdf_embedded_font_streams_detected": true,
      "pdf_truetype_no_type3": true,
      "svg_xml_valid": true,
      "svg_zero_tofu_chars": true
    },
    "raster_dpi_and_margins": {
      "passed": true,
      "dpi_metadata": [350.0, 350.0],
      "rendered_physical_width_mm": 174.96
    },
    "typography_and_layout_integrity": {
      "passed": true,
      "actual_min_rendered_fontsize_pt": 7.3,
      "svg_min_text_fontsize_pt": 7.3,
      "issues": []
    },
    "colorblind_and_grayscale_contrast": {
      "passed": true,
      "min_grayscale_delta_L": 23.48,
      "verified_marker_redundancy": true
    },
    "source_data_to_figure_fidelity": {
      "passed": true,
      "source_sha256_verified": true,
      "svg_mark_level_verified": true,
      "mismatches": []
    },
    "self_contained_caption": {
      "passed": true,
      "panels_validated_separately": 2
    },
    "standalone_reproducibility": {
      "passed": true,
      "standalone_ast_verified": true,
      "subprocess_executed": true,
      "isolated_working_dir_verified": true,
      "sha256_verified_on_replay": true
    }
  }
}
```

### Step 4：合并定制答案补丁并通过统一完成门禁封板 `result.json`

当需要向 `/app/output/result.json` 写入案例定制问答结论（`/app/work/agent_patch.json`）时：

```bash
python /skills/weekly-skill/scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output \
  --work /app/work
```

---

## 3. 主要输出与工作区证据产物清单（示意）

| 路径 | 用途说明 |
| :--- | :--- |
| `/app/output/result.json` | 经统一完成门禁（指针归属 + 图件七门禁 + 路径包含 + 完整 JSON Schema）校验的主结果文件 |
| `/app/output/<stem>.pdf` / `.svg` / `.png` | 嵌入 TrueType 字体流矢量图、保留 `<text>` 与语义 `id` 的 SVG 及 `350 DPI` 固定栏宽位图 |
| `/app/output/plot_reproduce.py` | **零本 Skill 依赖**的独立 Python 复现脚本（依赖 `numpy`, `pandas`, `scipy`, `matplotlib`，校验源数据 SHA-256 并动态重算重绘） |
| `/app/output/figure_caption.md` | 按 `### Panel (...)` 逐面板独立核验的发表级统计图注 |
| `/app/output/statistical_summary.json` | 100% 全特征分组长表、列缩放 SVD+HC3 多变量回归诊断与全部渲染面板统计汇总 |
| `/app/output/data_audit_report.json` | 源文件 SHA-256、执行 SQL 与输出粒度、Decimal 快照对账、有序记录版本核验与重复簇报告 |
| `/app/output/figure_audit.json` | 七门禁 SVG 图元级保真度、OBB 版式与独立复跑审计报告 |
| `/app/work/analysis_plan.json` | 可编辑的单案例统一分析与多图渲染计划 |
| `/app/work/visual_contact_sheet.png` | `Original | CIE L* Grayscale | Deuteranopia` 三栏并排视觉自检样张 |
| `/app/work/evidence_index.json` | 面向 Agent 的紧凑产物定位、未决指针与原因码索引 |
