# Template Slot Constraints, Dual-Path Figures & Export Verification Rules

## 1. Typography Hierarchy & Slot Capacity Budgets

| Slide Element | Preferred Size (16:9) | Strict Floor (`deck_auditor.py`) | Recommended Capacity Budget |
| :--- | :--- | :--- | :--- |
| **Cover Title** | `32–36 pt` Bold | `>= 20 pt` | `<= 2` wrapped lines (`<= 38` CJK chars / `<= 16` EN words) |
| **Content Claim Title** | `22–24 pt` Bold | `>= 20 pt` | `<= 2` wrapped lines (`<= 46` CJK chars / `<= 20` EN words) |
| **Full-Width Body Bullets** | `17–18 pt` | `>= 14 pt` | `3–4` bullets (`<= 240` CJK chars / `<= 85` EN words total) |
| **Split-Column Body Bullets** | `15.5–16.5 pt` | `>= 14 pt` | `2–3` bullets (`<= 165` CJK chars / `<= 60` EN words total) |
| **Sub-bullet (`level >= 1`)** | `14–15 pt` | `>= 13 pt` | `1` concise supporting line per parent bullet |
| **Figure / Table Caption & Footer** | `10.5–11.5 pt` | `>= 10 pt` | `1` line including explicit source locator (`[paper.pdf#p3]`) |

---

## 2. Dual-Path Figure Decision Rule (Replot vs. Verbatim Crop)

| Source Material Available | Allowed `figure_pipeline.py` Mode | Provenance Tag Recorded | Prohibited Action |
| :--- | :--- | :--- | :--- |
| `.csv` / `.tsv` / `.json` or complete numeric table in paper text | `"mode": "replot_from_data"` (`grouped_bar`, `horizontal_bar`, `line_trend`) | `"replotted_from_verified_data"` | Altering units, dropping error bars, or smoothing/inventing extra data points |
| Architecture diagram, flowchart, qualitative photo, microscopy image in `paper.pdf` | `"mode": "crop_pdf_figure"` (`pdf_path`, `page`, `bbox_pt` / `bbox_norm` / `caption_anchor`) | `"verbatim_cropped_pdf_figure"` | Redrawing approximate toy boxes that omit structural arrows/modules from Fig. X |
| Standalone raster `.png`/`.jpg` curve plot **without** raw numeric table | `"mode": "copy_existing_raster"` (set `"requested_replot_without_raw_data": true` if user asked to replot) | `"verbatim_existing_raster"` + honest `bitmap_not_digitizable` uncertainty | Guessing data coordinates by eye to synthesize fake matplotlib curves |

---

## 3. Aspect-Ratio & Zero-Overlap Placement Rules

1. **Uniform Scaling Only**: `place_aspect_locked_figure` scales images by `min(avail_w / native_w, avail_h / native_h)` and centers them above a dedicated `28pt` caption box. `deck_auditor.py` fails Gate 5 if `|placed_ar - native_ar| / native_ar > 2.5%`.
2. **Automatic Single-Body Partitioning**: When a template layout provides only one wide `BODY` placeholder (`width > 60%` of slide width) and the slide specifies both `bullets` and a `figure`/`table`, `deck_builder.py` and `deck_editor.py` resize the text placeholder to `46%` width and allocate the right `50%` width (`4%` gutter) to the visual slot.

---

## 4. Export Rendering & Visual Preview Verification

`render_preview.py` produces `/app/output/presentation.pdf`, `/app/output/previews/slide_01..NN.png`, and `/app/output/previews/contact_sheet.png`:
- **Tier 1 (`libreoffice_headless`)**: Runs `soffice --headless --norestore --nolockcheck -env:UserInstallation=file:///tmp/... --convert-to pdf` and rasterizes pages via `PyMuPDF`, extracting embedded PDF font names (`embedded_pdf_fonts`).
- **Tier 2 (`pymupdf_pillow_geometry_fallback`)**: Used automatically when `soffice` is unavailable on the host; renders exact EMU coordinates, native tables, aspect-locked images, and OS CJK/Latin TrueType fonts into multi-page PDF + PNGs, recording `"renderer_tier": "pymupdf_pillow_geometry_fallback"` in `render_manifest.json` and `uncertainty`.
