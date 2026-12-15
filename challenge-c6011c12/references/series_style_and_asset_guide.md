# Series Style Token, Asset Placement Ledger, Continuation & Image-Edit Playbook

## 1. Per-Token Style Precedence & Non-Destructive Partial Overrides (`style_config.json`)

`scripts/style_and_asset_extractor.py` resolves every visual knob (`palette`, `semantic_roles`, `typography` including `edge_label_size` and `annotation_size`, `geometry` including `container_stroke_width`, `connectors`, and `layout_rules`) in strict per-token priority order, recording provenance in `token_sources`:

1. **Explicit Case Rules** (`case.json` keys `style_rules`, `style_config`, `style`, `visual_style`, `theme`, plus explicit hex/font/stroke directives in `task.md`). Partial overrides on a semantic role (e.g. overriding only `catalyst.fill`) preserve confirmed sibling tokens (`stroke`, `text_color`, `badge_color`) rather than re-synthesizing or erasing them.
2. **Pre-Existing Reusable Configurations** (`existing_style_config`, or automatically followed via `asset_stage_mapping.reuse_protocol.style_config_ref` resolved relative to the declaring mapping file's directory when extending a moved continuation tree).
3. **Reference Figure Mining**:
   - **Reference SVG**: Evaluates standards-aware CSS cascade (`(id, class+attr, tag)` specificity, stylesheet order, inline `style`, `!important`) outside `<defs>/<symbol>/<marker>` to mine chromatic anchor colors (`24 <= lum <= 208`), `font-family`, median `node_label_size`, `title_size`, `stroke-width`, and `rx` corner radius.
   - **Reference Raster (`PNG`/`JPG`)**: Quantizes opaque border pixels for `canvas_bg` and clusters chromatic foreground pixels to extract `primary`, `secondary`, `accent`, and `success` hex tokens.
4. **Scientific Publication Default**: High-contrast colorblind-safe palette (`#1F4E79` navy, `#2E75B6` steel blue, `#D97706` amber, `#0D9488` teal), `Arial, Helvetica, 'Noto Sans SC', 'PingFang SC', sans-serif`, `2.0px` rounded strokes, `rx=8.0`.

All color tokens normalize to 6-digit uppercase hex (`#RRGGBB`). Standalone internal/axis annotations receive `.sci-annotation-label` (separate from `.sci-edge-label`) so scientific color encodings on plot labels and chemical states remain intact.

---

## 2. Canonical `<symbol>` Compilation & Exact Per-Node Placement Ledger (`asset_stage_mapping.json`)

### Supported Asset Sources
- **External SVG Icons (`assets/*.svg`)**: Cascaded CSS rules are materialized onto primitives; transitive `<defs>` dependencies (chained `href="#base_grad"`, `url( '#Clip-A' )`, nested `<symbol>`/`<g>`) are collected in full closure; internal IDs are collision-free namespaced (`asset-<slug>__<id>`, disambiguating case/punctuation collisions with `_2`); and both `viewBox` and `preserveAspectRatio` (`xMidYMid meet` default) are preserved so non-square icons never stretch.
- **External Raster Icons (`assets/*.png`, `*.jpg`) & Approved Generated Role Masters**: Encoded as self-contained PNG data URIs inside `<symbol id="asset-<slug>" viewBox="0 0 W H" preserveAspectRatio="xMidYMid meet">`.
- **Reference `<symbol>` Definitions**: Harvested with full transitive `<defs>` closure from reference SVGs, with DOM-canonicalized `definition_sha256` hashes invariant to XML namespace prefixing.
- **Built-in Parametric Scientific Primitives**: Vector fallbacks (`catalyst`, `substrate`, `intermediate`, `product`, `cell`, `receptor`, `electrode`, `ion`, `reactor`, `sensor`, `module`) used only when an abstract object type has no supplied file.

### Strict `(figure_id, node_id, object_type, asset_id, slot_id)` Ledger Rules
1. **Explicit Per-Node Counts First**: Per-node `asset_count` (or `required_assets` entries carrying `"node_id"`) are allocated **before** unallocated figure-level totals, so an asymmetric split such as `3` on `Node A` and `1` on `Node B` stays `3 / 1` and is never flattened to `2 / 2`.
2. **Zero-Count Prohibitions**: `"required_count": 0` (or `"asset_count": 0`) registers an explicit prohibition audited in `prohibited_asset_violations`.
3. **No Silent Misbinding or Corner-Tray Dumping**: Remaining figure-level totals bind **only** to semantically matching nodes (`object_type` / `asset_id` / alias match). If no semantic node matches (`M == 0`), the requirement is recorded in `unbound_required_assets` and fails strict audit rather than silently landing on `node[0]` or in an unrequested corner tray. Unrelated `<use>` elements and bare scientific primitives (`<circle>`, plot markers) outside managed `sci-asset-instance` slots are preserved untouched.
4. **Multi-Row Bounded Icon Grids & World-Transform Safety**: When `K > 4` icons belong to one node, slots wrap into a centered multi-row grid (`<= 4` columns) scaled to fit cleanly above the measured label block, and world slot coordinates are mapped through `invert_affine(container_world_matrix)` before emission.

---

## 3. Cross-Directory Continuation Scopes & 3-Pass In-Place Replacement

- **Three Separate Binding Scopes**:
  1. `object_asset_bindings` — series-wide default `object_type -> asset_id`;
  2. `stage_object_bindings` — stage-local overrides (`"scope": "stage_override"`), kept local to that `figure_id` so newly added sibling stages still inherit the series default;
  3. `node_bindings` — exact per-node/per-slot instance ledger (`figure_id`, `node_id`, `slot_id`, `object_type`, `asset_id`).
- **Moved Continuation Trees & Paired Preview Deduplication**: Relative paths inside `asset_stage_mapping` and `reuse_protocol.style_config_ref` resolve relative to the declaring config directory within the current case's input tree, automatically deduplicating paired `stage_01.svg` + `stage_01.png` exports so previews never become duplicate stages.
- **3-Pass Replacement Target Resolution**: `operation: "replace"` matches outgoing panels strictly by **(1)** exact `replaces` / `figure_id`, **(2)** exact normalized `old_source` / `output_svg` / `output_png` path, and **(3)** unique filename stem fallback (reporting `ambiguous_replacement_target` if multiple stages share a stem), merging `output_svg` and `output_png` independently.

---

## 4. Verified Image-Generation/Editing Gates & Recursive Contract Projection

- **Pre-Composition Verification (`scripts/image_gen_orchestrator.py`)**: When `environment/resources.yaml` declares a CLI/HTTP image tool (`--invoke-image-tool`) or native Harness candidates are imported (`validate-plan --import-image-candidates`), `.svg` references and `#symbol:` definitions are rasterized into real PNG attachments (`target_panel`, `style_reference`, `canonical_asset`, `edit_mask`). Candidates enter scored deliverables (`role_master_artwork` `<symbol>` or `hybrid_image_edit` / `pure_png` panel artwork) **only** if they pass non-blankness, aspect-ratio lock, `protected_regions` pixel RMSE, `empty_guard_zones` foreground ink cap, and `text_free_zones` checks.
- **Recursive Contract Projection (`scripts/contract_guard.py`)**: `project_deliverables_to_contract` and `finalize_result` normalize `json_schema`, `field_descriptor_list`, and `field_map` contracts through one recursive engine supporting `$ref`, `allOf`/`anyOf`/`oneOf`, nullable types (`["null", "string"]`), count-first `*_count` binding, closed nested object stripping, candidate-copy patch safety, and a separate `_populated.json` ledger distinguishing legitimate `0`/`false`/`[]` values from unpopulated checkpoint defaults.
