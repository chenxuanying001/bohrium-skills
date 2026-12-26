# Scientific Figure Series Asset & Style Unifier (`sci-figure-series-unifier`)

A reusable, deterministic Skill and Python toolkit for **G01 — 系列图的素材与风格统一**: unifying object drawings, canonical icons, color palettes, typography, stroke weights, and connector routing across multi-figure scientific series, preserving cross-directory continuation configs and in-place panel replacements, orchestrating and verifying declared image-generation/editing models into scored deliverables, rendering high-DPI PNG previews + series contact sheets, and projecting Harbor output contracts.

---

## 科学关系与纯位图复核

在作品根目录执行 `python -B examples/check_topology.py`，核对数值 0、未声明的关系、可逆箭头与多余的边。仅确认一条顺序链时使用 `auto_chain: true`。已知两个组互相独立时写 `edges: []`。

执行 `python -B examples/check_png.py` 可复现图标放置与读回。选用 `pure_png` 且要求精确复用时，按实际原图像素给每个图标预留一处空位，如下例。检查生成的底图确实留白，避免与原有图标叠加。

```json
{"placement_slots":[{"slot_id":"s1","asset_id":"module","node_id":"B","x":120,"y":48,"width":64,"height":64}]}
```

`scripts/raster_slots.py` 将目录内已确认的图标按比例置入指定矩形，保留原图像素尺寸，写入指定的预览分辨率。实际坐标与区域像素摘要留在 node_bindings。若对照的锁定区与图标、文字区相交，先重排再交付。像素复查可发现交付后图标被改动，不能替代对模型所画文字和科学内容的逐图核查。

## 1. Package Layout (Pure UTF-8 Text Package)

```text
sci-figure-series-unifier/
├── SKILL.md                                    # Agent 3-step workflow (`inspect` -> `validate-plan` -> `build --strict`)
├── SUBMISSION.md                               # Contest narrative: 好任务 / 好作品 / 好效果
├── README.md                                   # Invocation guide, inputs/outputs & boundaries
├── scripts/
│   ├── series_toolkit.py                       # Unified CLI (`inspect`, `validate-plan`, `build`, `audit`, `render-png`, `run`)
│   ├── svg_geometry_and_css.py                 # W3C viewBox/affine transforms, S/T/A path sampling, CSS cascade & TrueType metrics
│   ├── style_and_asset_extractor.py            # Per-token style miner, `<symbol>` closure compiler, continuation & 3-pass replace planner
│   ├── image_gen_orchestrator.py               # Typed CLI/HTTP/native image job compiler & protected-ROI/guard-zone acceptance gate
│   ├── svg_series_unifier.py                   # Non-destructive SVG/hybrid unifier, obstacle-routed synthesizer & high-DPI PNG renderer
│   ├── series_consistency_auditor.py           # Independent source-vs-output 4D verifier against `frozen_source_evidence.json`
│   ├── contract_guard.py                       # <30ms checkpoint, typed `resources.yaml` parser & recursive `$ref`/`oneOf` projector
│   ├── self_benchmark.py                       # Reproducible 10-case synthetic & adversarial verification suite (external temp dir)
│   └── package_audit.py                        # UTF-8 text-only / size / secret compliance checker
├── references/
│   └── series_style_and_asset_guide.md         # Token precedence, per-node placement ledger, continuation scopes & image-edit gates
└── examples/
    └── sample_series_plan.json                 # Declarative example unifying an existing figure + adding a new stage
```

---

## 2. Quick Start & CLI Reference

### Standard 3-Step Harbor Container Execution

```bash
# Step 1: Immediate <30ms result.json checkpoint + source evidence freeze + lean plan -> /app/work/series_plan.json
python3 /skills/weekly-skill/scripts/series_toolkit.py inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output

# Step 2: Patch & preflight-validate series_plan.json by stable IDs or JSON pointers (plus optional native candidate import)
python3 /skills/weekly-skill/scripts/series_toolkit.py validate-plan \
  --plan /app/work/series_plan.json \
  --patch /app/work/plan_patch.json \
  --output /app/output

# Step 3: Atomic staged build (verified image jobs + SVG/PNG composition + contact sheet + 4D audit + contract projection)
# (Append --invoke-image-tool when selected_image_route == "declared_cli_or_http_adapter")
python3 /skills/weekly-skill/scripts/series_toolkit.py build \
  --plan /app/work/series_plan.json \
  --output /app/output \
  --work /app/work \
  --case /input/case.json \
  --strict

# Optional fast contract-only repair for custom unmapped output_contract fields (without re-rendering SVGs/PNGs):
python3 /skills/weekly-skill/scripts/series_toolkit.py build \
  --plan /app/work/series_plan.json \
  --output /app/output \
  --work /app/work \
  --case /input/case.json \
  --contract-only \
  --patch /app/work/contract_patch.json \
  --strict
```

### Local Self-Check & Compliance Audit

```bash
python3 -B examples/check_reuse.py
python3 -B examples/check_stability.py
# Full suite also starts a temporary local test server for the HTTP adapter.
python3 -B scripts/self_benchmark.py
python3 -B scripts/package_audit.py .
```

---

## 3. Inputs, Outputs & Reusable Configuration Formats

### Accepted Inputs
- `/input/case.json` and `task.md`: Series descriptions, per-node/per-stage asset bindings & counts (including `0` prohibitions), style rules, `add_figures` / `replace_figures` specs, and `output_contract`.
- Existing `.svg` or `.png`/`.jpg` series figures and style reference figures (`ref/*.svg`, `ref/*.png`).
- Asset libraries (`assets/*.svg`, `assets/*.png`, `assets/*.jpg`, `<symbol>` definitions inside reference SVGs).
- Pre-existing `style_config.json`/`.yaml` and `asset_stage_mapping.json`/`.yaml` (including moved continuation directories with paired `.svg`/`.png` exports).
- Optional CLI/HTTP image-generation or editing tool declarations in `environment/resources.yaml` (or Harness-native image candidates).

### Generated Deliverables (`/app/output/`)
- **Editable Unified & Synthesized Figures**: Self-contained `.svg` files with namespaced `<defs>/<symbol>`, per-slot `<use data-node-id="..." data-slot-id="..." data-asset-id="..."/>`, obstacle-routed connectors, and editable `<text>`/`<tspan>` scientific labels (plus `pure_png` mode when explicitly requested by contract).
- **High-DPI Previews & Contact Sheet**: 300-DPI `.png` previews rendered capable-backend-first (`cairosvg`, `rsvg-convert`, `inkscape`, `pymupdf` with viewport-accurate `<use>` & `stroke-dasharray` materialization, or TrueType `Pillow`) plus `/app/work/contact_sheet.png`.
- **Reusable Style Configuration (`style_config.json` / `.yaml`)**: Normalized `#RRGGBB` palette, semantic entity roles, typography (`edge_label_size`, `annotation_size`), geometry (`container_stroke_width`), connector markers, layout rules, and `token_sources` provenance.
- **Reusable Asset-to-Stage Mapping (`asset_stage_mapping.json` / `.yaml`)**: `series_id`, `style_id`, `reuse_protocol` relative refs, series `object_asset_bindings`, stage-local `stage_object_bindings`, DOM-canonicalized `<symbol>` catalog hashes, and per-stage `node_bindings` + `placed_asset_counts`.
- **Contract Metadata (`/app/output/result.json`)**: Validated against `case.json#output_contract` (supporting recursive `$ref`, `oneOf`, nullable types, and `additionalProperties: false` closed schemas).

---

## 4. Applicable Scope & Known Limitations

- **Supported**: Mechanism pathways, experimental workflows, catalytic stages, biological signaling cascades, electrochemistry/SEI stage diagrams, hybrid plot+diagram panels, and modular matrices in `horizontal`, `vertical`, or `grid` orientations.
- **Explicit Boundaries**:
  1. Never invents scientific claims, chemical formulas, numeric values, or reaction intermediates not grounded in the case inputs.
  2. Flattened raster input panels (`.png`/`.jpg`) do not fabricate synthetic vector node counts (`node_count` stays `null` unless explicit slots/nodes are defined); internal pixels are modified only via verified declared image-editing tools (`protected_regions` + `text_free_zones` gated) or explicit `replace_figure` vector reconstruction.
  3. Complex organic freehand anatomy without provided SVG/PNG assets or a declared image tool relies on supplied assets or parametric scientific symbols rather than unverified freehand illustration.

## 系列图交接复核

构建后按 `panel_review.json` 的顺序核对每张图的对象编号、标签、素材数、SVG 和 PNG。核查文字、单位、图标与边的方向时，先看全系列缩略图，再放大被替换或新增的局部。若 `build_pair_check.errors` 提示预览来自另一张图，重新构建该系列并确认映射。`--contract-only` 会重新验证文件，不能修正已发生变化的图稿。

运行 `python3 -B examples/check_stability.py` 验证三张同尺寸合成图。旧程序在两幅预览互换、图稿整体全透明时均通过。新版重新打开每张 PNG 检查实际 RGBA 像素，两个错误均被发现，像素内容未变的重新压缩可以通过。还检查了样式文件丢失必需字段，以及恢复正确版本后重新核验。此项检测的是构建后的文件一致性，原图含义与模型绘制质量仍需看图。

## 跨图复用与保护区

建议使用 Python 3.10 以上、Pillow、PyMuPDF 和 PyYAML。仅有 Pillow 时，渐变和裁剪可能失真。若只有纯文本配置，可直接使用 JSON。复用时将完整的映射与样式随图稿一起移动，并用 `existing_asset_mapping` 指向映射。配置中内嵌母版，`image_sha256` 校验图像字节，`definition_sha256` 校验标准化后的 SVG 结构。再次构建从原始目录读取，只导入当次接受的候选或明确提供的续作素材。

运行 `python3 -B examples/check_reuse.py` 可在临时目录复现母版、保护区和标签测试。查看其中的 `case` 和 `panel` 了解参数。测试使用自制图标，不调用远程服务。真实运行按 SKILL.md 的 prepare-images 步骤准备参考附件并核对工具结果。
