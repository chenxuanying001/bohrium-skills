---
name: sci-figure-series-unifier
description: "Use the available image generation or editing model to unify related scientific figures. Preserve supplied assets, scientific labels, data layers and topology. Add or replace panels and deliver editable SVG, PNG previews, reusable asset mappings, style configuration and verified result.json."
---

# 系列图的素材与风格统一

先读 `/input/case.json`、`task.md` 和可用资源说明。按每幅图记录指定素材、数量、文字、数值、边的方向、图稿顺序和要求的交付路径。确认哪些对象必须原样复用，哪些需要模型统一画法。不得自行编造科学内容。科学曲线、照片、比例尺、公式和同一标签的重复实例都要保留。

## 1. 清点输入与证据

```bash
set -eu
for d in /skills/weekly-skill /app/submission .; do
  if test -f "$d/scripts/series_toolkit.py"; then ROOT=$(cd "$d" && pwd); break; fi
done
T="$ROOT/scripts/series_toolkit.py"
W=/app/work
O=/app/output
C=/input/case.json
python3 -B "$T" inspect --case "$C" --work "$W" --output "$O"
```

核对 `discovery_report.json` 与 `contact_sheet_inputs.png`。保留 `frozen_source_evidence.json` 供最终比较。`series_plan.json` 是可调整的方案。再次 inspect 保留修改，加 `--reset` 会重建。不要把未复核的发现结果作为成品。

## 2. 先定素材和拓扑，再调用模型

按案例编辑方案或用 `--patch /app/work/plan_patch.json` 传入修正。重点核对以下内容。

- `figures` 按最终交付顺序列出所有图。用 `operation` 表示 keep、replace 或 add，替换时复用原位置，分清旧图和新素材。`output_svg`、`output_png`、`preview_dpi` 按指定值填写。
- 原 SVG 优先用 `unify_existing` 保留可编辑结构。新增和重建图用 `synthesize_new` 或 `replace_figure`。对每个节点明确 id、label、sublabel、role、asset_id、asset_count，逐条录入有向边、可逆关系、边标签、实虚线。分组之间没有连线时写 `edges: []` 或 `auto_chain: false`，仅在确认是连续链时启用 `auto_chain: true`。未给关系时回查原图，勿按排列顺序猜测。节点编号、浓度、时间和标签中的 0 必须保留。每个箭头都要逐一核对起点、终点、方向、数量及反应条件。写明 `layout_orientation` 和 grid_cols。
- `required_assets` 的数量和 node_id 要与各节点一致，0 表示禁止放置。系列通用规则和阶段覆盖分别放到 `object_asset_bindings`、`stage_object_bindings`。给定的精确图标不可用近似图标代替。
- 栅格图用 `hybrid_image_edit` 与 `use_image_gen: true`。锁定 `protected_regions` 中的数据曲线、显微照片和标尺，按原图像素给出 x、y、width、height。用 `text_free_zones` 留出文字区域，`placement_slots` 留出素材位置，`overlay_labels` 用于可编辑原文标注。仅在允许纯位图时选择 `pure_png`。此时要求模型保留所有原文，为需要逐一放置的图标留白。每个精确图标各写一个 `placement_slots` 条目，列明 slot_id、asset_id、node_id、x、y、width、height。位置不得相互覆盖或压住数据、标尺、文字区。需由模型画入的普通对象另设 `require_model_ink: true`，人工核对其科学语义。交付前放大检查图标边界、背景色及数量。
- 可编辑矢量图需要模型生成新素材时，选取**真实需要且允许重绘**的一个可复用角色，将其 asset_id 写进方案顶层的 `regenerate_role_masters` 列表，并让对应的节点引用这个 ID。所有同类节点共享同一份经核验的母版。严禁生成原始实验数据或用整图栅格覆盖原 SVG。
- 题目要求实际使用模型时将顶层 `require_image_gen` 设为 true。若对指定图另有要求，也在对应图条目设为 true。

```bash
python3 -B "$T" validate-plan --plan "$W/series_plan.json" --output "$O"
python3 -B "$T" prepare-images --plan "$W/series_plan.json"
```

检查每条计划错误和 `compiled_image_jobs.json`。prepare-images 只生成参考附件与提示词。对每条需要的任务使用环境明确提供的图像模型，传入目标图、参考图、精确素材与遮罩。多张图使用统一色板、线宽、字体、图标和留白。禁止猜测服务地址或自行寻找凭证。

以清单实际返回的 `job_id` 为准，保留中文原名、化学符号大小写和节点编号。请勿自行缩写任务 ID。每个母版先看一张代表图，检查尺寸、边缘、底色、形状与科学含义，再将同一母版用于全部关联节点。位图中的框以原图像素计，右边界和下边界不包含在框内。保留原尺寸，保护区和精确图标占位不得交叉。文字若放不下会移至图下，核实对应关系，必要时重新规划留白。

- 原生工具可用时实际调用模型，逐一核对保护区、数量与文字。将结果路径记录在 `/app/work/native_image_candidates.json`，形式为 `{"candidates":[{"job_id":"实际任务ID","image_path":"真实图片路径","tool":"实际工具名"}]}`。构建时自动读取。
- 环境明确声明了可用的模型 CLI 或 HTTP 适配器时，在下方 build 命令后加 `--invoke-image-tool`。
- 若任务列表为空，检查是否应选取可复用角色母版或待编辑位图。工具确实不可用时，保留可交付的矢量和素材，标明未完成的步骤，不能把原图或模拟结果声称为模型输出。

## 3. 生成和审查最终文件

```bash
python3 -B "$T" build --plan "$W/series_plan.json" --case "$C" --output "$O" --work "$W" --strict
```

核对 `image_gen_summary`、`image_gen_consumed` 和实际产物，检查 `contact_sheet.png` 与各图原尺寸预览。逐一比较素材种类与数量、文字和单位、箭头、科学图层、风格、增补图顺序和长标签边界。用 `audit_report.json` 定位偏差，修正方案后再次构建，不能用改报告掩盖问题。

若有模型任务未通过，请读取 `image_gen_results.json` 对应任务的 `attempts` 与 `rejection_reasons`，仅重做出错的图，保留其他已核对的候选条目。若母版需要跨目录复用，请携带交付的完整 `asset_stage_mapping` 和样式文件。母版的图像字节嵌入映射内，不需依赖原工作目录。

构建后按 `panel_review.json` 的顺序核对每张图的对象编号、标签、素材数、SVG 和 PNG。核查文字、单位、图标与边的方向时，先看全系列缩略图，再放大被替换或新增的局部。若 `build_pair_check.errors` 提示预览来自另一张图，重新构建该系列并确认映射。`--contract-only` 会重新验证文件，不能修正已发生变化的图稿。

逐项检查 `style_config`、`asset_stage_mapping` 中的素材定义、图稿相对路径、节点与槽位能否复用于新增图。只交付该案例要求的文件。按原始 `output_contract` 核对 `result.json` 的 case_id、字段类型、路径和未完成项。若仅需补充自定义字段，以已核实的真实数据写 `contract_patch.json` 并运行

```bash
python3 -B "$T" build --plan "$W/series_plan.json" --case "$C" --output "$O" --work "$W" --contract-only --patch "$W/contract_patch.json" --strict
```

最终检查命令输出中的 `blocker_codes`、`validation_errors`、`unmapped_required_pointers` 和每个实际文件。存在未解决问题时如实标明部分完成及限制。示例格式与说明见 `examples/` 和 `references/`。
