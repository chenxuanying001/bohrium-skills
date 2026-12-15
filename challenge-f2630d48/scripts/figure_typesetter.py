#!/usr/bin/env python3
"""Unified CLI Pipeline for G04 Scientific Figure Text Correction & Bilingual Typesetting.

Subcommands:
1. `run`: Harbor end-to-end execution (<30ms atomic checkpoint -> resource/input resolution ->
   strict language lock -> obstacle-aware layout solver -> surgical SVG/Raster typesetting ->
   image-gen blueprint & visual guide -> `label_check_report.{json,md}` -> `result.json` finalization).
2. `standalone`: Reusable CLI without `case.json` (`--image`, `--spec`, `--lang`, `--output`).
3. `composite-guard`: Non-target pixel restoration guardrail for post-processing candidate images
   returned by external image-generation / image-editing models.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
from typing import Any

from contract_guard import (
    atomic_write_json,
    can_write_key,
    choose_language_value,
    choose_status,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    load_resources_manifest,
    sanitize_against_schema,
    utc_now_iso,
)
from text_rules import (
    classify_table_column,
    extract_glossary_map,
    extract_raw_label_entries,
    resolve_language_mode,
)

SUPPORTED_FIG_EXTS = (".svg", ".png", ".jpg", ".jpeg", ".webp", ".pdf")


def _resolve_candidate_path(raw_val: Any, search_dirs: list[Path], manifest_map: dict[str, str]) -> Path | None:
    if not raw_val or not isinstance(raw_val, str):
        return None
    s = raw_val.strip()
    if s in manifest_map and Path(manifest_map[s]).is_file():
        return Path(manifest_map[s])
    p = Path(s)
    if p.is_absolute() and p.is_file():
        return p
    for d in search_dirs:
        cand = d / s
        if cand.is_file():
            return cand
        cand_name = d / p.name
        if cand_name.is_file():
            return cand_name
    return None


def discover_source_figure(
    case_data: dict[str, Any],
    search_dirs: list[Path],
    manifest: dict[str, Any],
) -> tuple[Path | None, str | None]:
    mmap = manifest.get("resolved_paths", {})
    fig_keys = (
        "input_image", "source_image", "image_path", "figure_path", "svg_path",
        "source_figure", "input_figure", "file_path", "image", "figure", "input_file",
    )
    explicit_ref: str | None = None
    for container in (case_data, case_data.get("input", {}), case_data.get("inputs", {}), case_data.get("materials", {})):
        if isinstance(container, dict):
            for fk in fig_keys:
                raw_v = container.get(fk)
                if isinstance(raw_v, str) and raw_v.strip():
                    explicit_ref = raw_v.strip()
                    found = _resolve_candidate_path(explicit_ref, search_dirs, mmap)
                    if found and found.suffix.lower() in SUPPORTED_FIG_EXTS:
                        return found, None
    if explicit_ref:
        return None, f"Explicitly referenced source figure not found: {explicit_ref}"

    for p_str in mmap.values():
        mp = Path(p_str)
        if mp.is_file() and mp.suffix.lower() in SUPPORTED_FIG_EXTS:
            return mp, None

    for d in search_dirs:
        if d.is_dir():
            cands = sorted(
                f for f in d.iterdir()
                if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in SUPPORTED_FIG_EXTS
            )
            if cands:
                return cands[0], None
    return None, "No input figure (.svg/.png/.jpg/.webp/.pdf) found in /input or manifest."


def load_auxiliary_spec_files(
    case_data: dict[str, Any],
    search_dirs: list[Path],
    manifest: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load external JSON / CSV / TSV / YAML label or glossary tables if referenced or placed in `/input`."""
    mmap = manifest.get("resolved_paths", {})
    extra_labels: list[dict[str, Any]] = []
    extra_glossary: list[dict[str, Any]] = []

    file_keys = (
        "labels_file", "labels_path", "annotations_file", "annotations_path",
        "replacements_file", "corrections_file", "glossary_file", "glossary_path",
        "bilingual_table_file", "bilingual_table_path", "table_path", "csv_path",
    )
    cand_files: list[tuple[str, Path]] = []
    for fk in file_keys:
        fp = _resolve_candidate_path(case_data.get(fk), search_dirs, mmap)
        if fp:
            cand_files.append((fk, fp))

    # Also auto-check /input/*.csv or glossary*.json / labels*.json if inline lists are empty
    if not cand_files:
        for d in search_dirs[:2]:
            if d.is_dir():
                for fn in sorted(d.iterdir()):
                    if not fn.is_file():
                        continue
                    nl = fn.name.lower()
                    if nl in ("case.json", "result.json", "resources.yaml"):
                        continue
                    if fn.suffix.lower() in (".csv", ".tsv") or (
                        fn.suffix.lower() in (".json", ".yaml", ".yml")
                        and any(k in nl for k in ("label", "gloss", "term", "replace", "correct", "bilingual"))
                    ):
                        cand_files.append((nl, fn))

    seen_files: set[str] = set()
    dedup_cands: list[tuple[str, Path]] = []
    for rh, fp in cand_files:
        norm_fp = os.path.normcase(os.path.abspath(str(fp)))
        if norm_fp not in seen_files:
            seen_files.add(norm_fp)
            dedup_cands.append((rh, fp))

    for role_hint, fp in dedup_cands:
        ext = fp.suffix.lower()
        rows: list[dict[str, Any]] = []
        try:
            if ext == ".json":
                obj = json.loads(fp.read_text(encoding="utf-8"))
                if isinstance(obj, list):
                    rows = [x for x in obj if isinstance(x, dict)]
                elif isinstance(obj, dict):
                    rows = extract_raw_label_entries(obj) or extract_glossary_map(obj)
            elif ext in (".yaml", ".yml"):
                import yaml  # type: ignore
                obj = yaml.safe_load(fp.read_text(encoding="utf-8"))
                if isinstance(obj, list):
                    rows = [x for x in obj if isinstance(x, dict)]
                elif isinstance(obj, dict):
                    rows = extract_raw_label_entries(obj) or extract_glossary_map(obj)
            elif ext in (".csv", ".tsv"):
                delim = "\t" if ext == ".tsv" else ","
                with fp.open("r", encoding="utf-8-sig", newline="") as fh:
                    reader = csv.DictReader(fh, delimiter=delim)
                    for r in reader:
                        norm_r: dict[str, Any] = {}
                        for k, v in r.items():
                            if not k:
                                continue
                            val = (v or "").strip()
                            role = classify_table_column(k)
                            if role in ("x0", "y0", "x1", "y1"):
                                try:
                                    norm_r[role] = float(val)
                                except ValueError:
                                    pass
                            elif role:
                                norm_r[role] = val
                            else:
                                norm_r[k.strip().lower()] = val
                        if all(c in norm_r for c in ("x0", "y0", "x1", "y1")):
                            norm_r["bbox"] = [norm_r["x0"], norm_r["y0"], norm_r["x1"], norm_r["y1"]]
                        if norm_r:
                            rows.append(norm_r)
        except Exception:
            continue

        if "gloss" in role_hint or "term" in role_hint or "bilingual_table" in role_hint:
            extra_glossary.extend(rows)
        else:
            has_pos = any(("bbox" in r or "position" in r or "svg_id" in r or "id" in r) for r in rows)
            if has_pos:
                extra_labels.extend(rows)
            else:
                extra_glossary.extend(rows)

    return extra_labels, extra_glossary


def resolve_output_figure_targets(
    case_data: dict[str, Any],
    spec: dict[str, Any],
    source_fig: Path,
    lang_mode: str,
    output_dir: Path,
    work_dir: Path,
) -> tuple[Path | None, Path | None, Path]:
    """Determine exact output paths in `/app/output` (strictly single target language version only!).

    Returns `(out_svg_path, out_png_or_raster_path, primary_deliverable_path)`.
    """
    src_ext = source_fig.suffix.lower()
    explicit_out: str | None = None
    for k in ("output_image", "output_figure", "expected_output", "output_filename", "target_output_path"):
        v = case_data.get(k)
        if isinstance(v, str) and v.strip() and Path(v.strip()).suffix.lower() in SUPPORTED_FIG_EXTS:
            explicit_out = v.strip()
            break

    if not explicit_out:
        for k, p_schema in spec.get("prop_schemas", {}).items():
            if any(w in k.lower() for w in ("image", "figure")) and isinstance(p_schema.get("default"), str):
                dv = p_schema["default"].strip()
                if Path(dv).suffix.lower() in SUPPORTED_FIG_EXTS:
                    explicit_out = dv
                    break

    out_root_resolved = output_dir.resolve()
    # Clean stale unrequested language-edition outputs from prior runs in the same output_dir
    stem = source_fig.stem
    for other_lang in ("en", "zh", "bilingual"):
        if other_lang != lang_mode:
            for ext_c in SUPPORTED_FIG_EXTS:
                stale = output_dir / f"{stem}_{other_lang}{ext_c}"
                if stale.is_file():
                    try:
                        stale.unlink()
                    except OSError:
                        pass

    if explicit_out:
        ep = Path(explicit_out)
        if ep.is_absolute():
            # Keep inside output_dir unless it already resolves under output_dir
            try:
                ep.resolve().relative_to(out_root_resolved)
                target_path = ep
            except ValueError:
                target_path = output_dir / ep.name
        else:
            clean_parts = [pt for pt in ep.parts if pt not in ("..", ".", "/", "\\")]
            target_path = output_dir.joinpath(*clean_parts) if clean_parts else (output_dir / ep.name)
        req_ext = target_path.suffix.lower()
        if src_ext == ".svg":
            if req_ext == ".svg":
                return target_path, work_dir / "preview_updated.png", target_path
            return work_dir / "working_updated.svg", target_path, target_path
        if req_ext == ".svg":
            # Raster cannot losslessly become vector SVG; emit PNG safely
            target_path = target_path.with_suffix(".png")
        return None, target_path, target_path
    if src_ext == ".svg":
        svg_out = output_dir / f"{stem}_{lang_mode}.svg"
        png_out = output_dir / f"{stem}_{lang_mode}.png"
        return svg_out, png_out, png_out
    out_ext = ".png" if src_ext == ".pdf" else src_ext
    ras_out = output_dir / f"{stem}_{lang_mode}{out_ext}"
    return None, ras_out, ras_out


def format_label_check_markdown(report: dict[str, Any], primary_output: Path) -> str:
    lines = [
        "# G04 科研图稿文字修正与排版核对报告 (`label_check_report`)",
        "",
        f"- **输出图稿路径**: `{primary_output.as_posix()}`",
        f"- **目标语言版本 (`language_mode`)**: `{report['language_mode']}` (解析依据: `{report.get('language_resolution_source', '')}`)",
        f"- **请求修改标签数 / 成功匹配渲染数**: `{report.get('requested_target_labels', report['total_target_labels'])}` / `{report['total_target_labels']}`",
        f"- **文字、数字与科学符号 100% 准确**: `{report['all_text_and_symbols_accurate']}`",
        f"- **语言版本严格合规**: `{report['language_version_compliant']}`",
        f"- **零标签重叠 (`max_pairwise_iou == 0`)**: `{report['all_labels_overlap_free']}` (`max_iou = {report['max_pairwise_label_iou']}`, `obstacle_overlap_px = {report.get('total_obstacle_overlap_px', 0)}`)",
        f"- **非目标图形保持不变**: `{report['non_target_graphics_preserved']}` (`outside_unchanged = {report['outside_mask_unchanged_ratio'] * 100:.2f}%`)",
        "",
        "## 逐项标签核对明细",
        "",
        "| ID | 原标签 (`original_text`) | 期望准确文本 (`expected_text`) | 实际排版行 (`actual_rendered_text`) | 字号(px) | 坐标 `bbox` | 无重叠/遮挡 | 图形保持 |",
        "|---|---|---|---|---:|---|---|---|",
    ]
    for it in report.get("items", []):
        orig_s = str(it["original_text"]).replace("\n", " / ").replace("|", "\\|")
        exp_s = str(it["expected_text"]).replace("\n", " ⏎ ").replace("|", "\\|")
        act_s = str(it["actual_rendered_text"]).replace("\n", " ⏎ ").replace("|", "\\|")
        ov_ok = it["overlap_check_pass"] and int(it.get("obstacle_overlap_px", 0)) == 0
        lines.append(
            f"| `{it['label_id']}` | {orig_s} | {exp_s} | {act_s} | "
            f"{it['font_size']} | `{it['bbox']}` | "
            f"{'PASS' if ov_ok else 'WARN'} | "
            f"{'PASS' if it['non_target_graphic_preserved'] else 'WARN'} |"
        )
    if report.get("unmatched_items"):
        lines.extend(["", "## 未匹配或缺失定位的目标项 (`unmatched_items`)", ""])
        for um in report["unmatched_items"]:
            lines.append(f"- `{um.get('label_id')}` (`{um.get('original_text')}`): `{um.get('reason')}`")
    lines.append("")
    return "\n".join(lines)


def build_image_gen_prompt(report: dict[str, Any], source_fig: Path) -> str:
    """Build a strict region-locked prompt for guiding external image-generation / editing models."""
    mode = report["language_mode"]
    mode_desc = {
        "en": "ENGLISH-ONLY (`en`). CRITICAL: Keep ALL figure text strictly in English. Do NOT translate any label into Chinese even if user instructions are written in Chinese.",
        "zh": "CHINESE-ONLY (`zh`). Render target labels strictly in accurate Simplified Chinese while preserving exact SI units, chemical formulas, numbers, and Greek symbols.",
        "bilingual": "CHINESE-ENGLISH BILINGUAL (`bilingual`). Render exact dual-line Chinese + English labels without dropping any scientific modifiers.",
    }[mode]

    buf = [
        f"Task: Scientific Figure Precision Text Correction & Layout Typesetting (Source: {source_fig.name})",
        f"Target Language Version: {mode_desc}",
        "",
        "NON-NEGOTIABLE SCIENTIFIC & VISUAL CONSTRAINTS:",
        "1. Verbatim Accuracy: Render EVERY character, number, +/- tolerance, Greek symbol (μ, Δ, α, Ω), subscript/superscript (Fe₂O₃, CO₂, 10⁻⁶), and unit spacing EXACTLY as specified below. NEVER drop scientific modifiers to shorten text.",
        "2. Non-Target Graphic Invariance: Preserve 100% of original curves, arrows, flowchart shapes, data markers, colors, axes, and pointer relationships untouched.",
        "3. Clean Anti-Collision Layout: Follow the pre-computed line breaks (`⏎`), balanced font sizes, and non-overlapping bounding boxes below (`IoU = 0`).",
        "",
        "TARGET LABEL EDITS:",
    ]
    for it in report.get("items", []):
        lines_joined = " \\n ".join(it.get("rendered_lines", []))
        buf.append(
            f"- [{it['label_id']}] Region {it['original_bbox']} -> Target Box {it['bbox']} (Font ~{it['font_size']}px): "
            f"Replace \"{it['original_text']}\" WITH EXACT: \"{lines_joined}\""
        )
    buf.append("")
    return "\n".join(buf)


def save_annotated_visual_guide(source_fig: Path, report: dict[str, Any], guide_path: Path) -> None:
    """Save an annotated visual overlay in `/app/work/` for multimodal QA inspection."""
    try:
        from PIL import Image, ImageDraw
        if source_fig.suffix.lower() in (".svg", ".pdf"):
            try:
                import pymupdf as fitz  # type: ignore
            except ImportError:
                import fitz  # type: ignore
            doc = fitz.open(str(source_fig))
            pix = doc[0].get_pixmap(alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            doc.close()
        else:
            img = Image.open(str(source_fig)).convert("RGB")
        draw = ImageDraw.Draw(img)
        for it in report.get("items", []):
            ob = it["original_bbox"]
            nb = it["bbox"]
            draw.rectangle([ob[0], ob[1], ob[2], ob[3]], outline=(220, 50, 47), width=2)
            draw.rectangle([nb[0], nb[1], nb[2], nb[3]], outline=(38, 139, 210), width=2)
        guide_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(str(guide_path), format="PNG")
    except Exception:
        pass


def auto_build_contract_patch(
    spec: dict[str, Any],
    report: dict[str, Any],
    primary_output: Path,
    all_output_images: list[Path],
    report_json_path: Path,
    report_md_path: Path,
    source_fig: Path,
) -> dict[str, Any]:
    """Map deterministic deliverables & verification metrics onto flexible `output_contract` schemas."""
    prop_schemas = spec.get("prop_schemas", {})
    initial_fields = spec.get("initial_fields", {})
    declared_keys = list(dict.fromkeys(list(initial_fields.keys()) + list(spec.get("required_keys", []))))

    artifact_exists = primary_output.is_file() and primary_output.stat().st_size > 0
    all_matched = bool(report.get("all_requested_labels_matched", report["total_target_labels"] > 0))
    all_ok = (
        artifact_exists
        and all_matched
        and report["all_text_and_symbols_accurate"]
        and report["language_version_compliant"]
        and report["all_labels_overlap_free"]
        and report["non_target_graphics_preserved"]
    )
    desired_status = "success" if all_ok else "partial"

    uncertainty_entries: list[dict[str, Any]] = []
    if not artifact_exists:
        uncertainty_entries.append({"issue_type": "missing_output_artifact", "detail": f"Deliverable missing: {primary_output}"})
    for um in report.get("unmatched_items", []):
        uncertainty_entries.append({"issue_type": um.get("reason", "unmatched_label"), "label_id": um.get("label_id"), "detail": str(um)})
    for it in report.get("items", []):
        if not it.get("resolution_ok", True):
            uncertainty_entries.append({
                "issue_type": it.get("resolution_issue") or "unresolved_target_text",
                "label_id": it.get("label_id"),
                "detail": f"Unresolved text for {it.get('original_text')}",
            })

    summary_text = (
        f"Updated {report['total_target_labels']} target labels on {source_fig.name} in strict '{report['language_mode']}' mode; "
        f"text/symbol accuracy={report['all_text_and_symbols_accurate']}, max_label_IoU={report['max_pairwise_label_iou']}, "
        f"non_target_unchanged={report['outside_mask_unchanged_ratio'] * 100:.2f}%."
    )

    def _populate_field(key: str, p_schema: dict[str, Any] | None) -> Any:
        kl = key.lower()
        st = (p_schema or {}).get("type")
        if isinstance(st, list):
            st = [x for x in st if x != "null"][0] if any(x != "null" for x in st) else "string"

        if kl == "status":
            return choose_status(desired_status, spec.get("status_enum"))
        if any(w in kl for w in ("lang", "language", "version_mode")):
            return choose_language_value(report["language_mode"], p_schema)

        # Output figure path(s)
        if any(w in kl for w in ("image", "figure", "diagram", "plot", "picture")) and "source" not in kl and "input" not in kl:
            if st == "array" or kl.endswith("s"):
                return [p.as_posix() for p in all_output_images]
            if st == "object":
                return {"path": primary_output.as_posix(), "language_mode": report["language_mode"], "format": primary_output.suffix.lstrip(".")}
            return primary_output.as_posix()

        # Artifacts / files list
        if kl in ("output_files", "generated_files", "artifacts", "deliverables", "files"):
            files_list = [p.as_posix() for p in all_output_images] + [report_json_path.as_posix(), report_md_path.as_posix()]
            if st == "array":
                item_s = (p_schema or {}).get("items", {})
                if isinstance(item_s, dict) and item_s.get("type") == "object":
                    return [{"path": fp, "role": "updated_figure" if idx < len(all_output_images) else "label_check_report"} for idx, fp in enumerate(files_list)]
                return files_list
            return primary_output.as_posix()

        # Label check / verification report fields
        if any(w in kl for w in ("label_check", "verification", "check_report", "checks", "replacements", "labels", "items", "annotations")):
            if st == "string" or kl.endswith("_path") or kl.endswith("_file"):
                return report_md_path.as_posix() if "md" in kl or "markdown" in kl else report_json_path.as_posix()
            if st == "array":
                return report["items"]
            return report

        if kl in ("report_path", "check_report_path"):
            return report_json_path.as_posix()

        # Booleans & counts
        if st == "boolean" or kl.startswith(("is_", "all_", "has_")) or kl.endswith(("_pass", "_passed", "_ok", "_preserved", "_accurate", "_compliant")):
            if "overlap" in kl and "free" not in kl and "pass" not in kl and "no_" not in kl:
                return not report["all_labels_overlap_free"]
            return all_ok
        if st in ("integer", "number") or kl.endswith(("_count", "_num", "_total")):
            if "iou" in kl:
                return report["max_pairwise_label_iou"]
            if "ratio" in kl:
                return report["outside_mask_unchanged_ratio"]
            return report["total_target_labels"]

        if kl in ("summary", "message", "notes", "description", "conclusion"):
            return summary_text
        if kl == "sources":
            return [{"file": source_fig.as_posix(), "role": "source_figure"}]
        if kl == "uncertainty":
            return uncertainty_entries
        if kl == "result" and (st == "object" or "properties" in (p_schema or {})):
            sub_props = (p_schema or {}).get("properties", {})
            if isinstance(sub_props, dict) and sub_props:
                return {sk: _populate_field(sk, sv if isinstance(sv, dict) else None) for sk, sv in sub_props.items()}
            return {
                "updated_image": primary_output.as_posix(),
                "language_mode": report["language_mode"],
                "label_check_report_path": report_json_path.as_posix(),
                "label_check_summary": report,
            }
        if st == "string":
            return summary_text
        if st == "object":
            return report
        return None

    patch: dict[str, Any] = {"status": choose_status(desired_status, spec.get("status_enum"))}

    for k in declared_keys:
        if k in ("case_id", "change_records"):
            continue
        val = _populate_field(k, prop_schemas.get(k))
        if val is not None:
            patch[k] = sanitize_against_schema(val, prop_schemas.get(k))

    # If open / unspecified schema, include canonical rich G04 result fields cleanly
    if spec.get("allows_extra_top_keys", True):
        patch.setdefault("updated_image", primary_output.as_posix())
        patch.setdefault("output_images", [p.as_posix() for p in all_output_images])
        patch.setdefault("language_mode", report["language_mode"])
        patch.setdefault("label_check_report_path", report_json_path.as_posix())
        patch.setdefault("label_check_markdown_path", report_md_path.as_posix())
        patch.setdefault("label_check_report", report)
        patch.setdefault("summary", summary_text)
        if can_write_key("sources", spec):
            patch.setdefault("sources", [{"file": source_fig.as_posix(), "role": "source_figure"}])
        if can_write_key("uncertainty", spec):
            patch.setdefault("uncertainty", uncertainty_entries)

    return patch


def _dedupe_dirs(raw_dirs: list[Path | None]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for d in raw_dirs:
        if d is None:
            continue
        key = os.path.normcase(os.path.abspath(str(d)))
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def run_pipeline(case_path: Path, work_dir: Path, output_dir: Path, explicit_lang: str | None = None) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / "result.json"

    # 1. Immediate (<5ms, pure stdlib) atomic partial checkpoint BEFORE heavy third-party imports
    spec = inspect_case_contract(case_path if case_path.is_file() else None)
    init_checkpoint(spec, result_path, note="G04 immediate partial checkpoint initialized.")

    from font_engine import FontStack
    from layout_solver import process_raster_or_pdf_figure, process_svg_figure

    case_data = spec["case_data"]
    task_md = spec["task_md"]
    search_dirs = _dedupe_dirs([
        case_path.parent if case_path.is_file() else None,
        Path("/input"),
        work_dir,
        Path("."),
    ])
    manifest = load_resources_manifest(search_dirs)

    # 2. Discover source figure, external glossary/label tables, and fonts
    source_fig, fig_err = discover_source_figure(case_data, search_dirs, manifest)
    if source_fig is None:
        err_patch = {
            "status": choose_status("unverifiable", spec.get("status_enum")),
            "uncertainty": [{"issue_type": "missing_source_figure", "detail": fig_err or "No input figure found."}],
        }
        err_patch_path = work_dir / "auto_patch.json"
        atomic_write_json(err_patch_path, err_patch)
        return finalize_result(case_path, result_path, err_patch_path, output_dir)

    label_entries = extract_raw_label_entries(case_data)
    glossary = extract_glossary_map(case_data, task_md)
    aux_labels, aux_glossary = load_auxiliary_spec_files(case_data, search_dirs, manifest)
    if not label_entries and aux_labels:
        label_entries = aux_labels
    if aux_glossary:
        glossary.extend(aux_glossary)

    # 3. Strict language mode lock (immune to Chinese-prompt trap!)
    if explicit_lang:
        case_with_lang = dict(case_data)
        case_with_lang["language_mode"] = explicit_lang
        lang_cfg = resolve_language_mode(case_with_lang, task_md)
    else:
        lang_cfg = resolve_language_mode(case_data, task_md)

    # 4. Discover fonts (including any bundled fonts in environment/resources.yaml)
    extra_fonts: list[str] = list(manifest.get("fonts", []))
    for fk in ("font_path", "cjk_font_path", "latin_font_path"):
        fp = _resolve_candidate_path(case_data.get(fk), search_dirs, manifest.get("resolved_paths", {}))
        if fp:
            extra_fonts.append(str(fp))
    font_stack = FontStack(extra_fonts)

    typography_cfg = {}
    for tk in ("typography", "font_requirements", "style", "layout"):
        if isinstance(case_data.get(tk), dict):
            typography_cfg.update(case_data[tk])

    # 5. Resolve single-language output paths & execute surgical layout + rendering
    out_svg, out_ras, primary_out = resolve_output_figure_targets(
        case_data, spec, source_fig, lang_cfg["language_mode"], output_dir, work_dir
    )

    if source_fig.suffix.lower() == ".svg":
        report = process_svg_figure(
            svg_path=source_fig,
            label_entries=label_entries,
            glossary=glossary,
            lang_cfg=lang_cfg,
            font_stack=font_stack,
            output_svg_path=out_svg,
            output_png_path=out_ras,
            typography_cfg=typography_cfg,
        )
    else:
        assert out_ras is not None
        report = process_raster_or_pdf_figure(
            input_path=source_fig,
            label_entries=label_entries,
            glossary=glossary,
            lang_cfg=lang_cfg,
            font_stack=font_stack,
            output_path=out_ras,
            typography_cfg=typography_cfg,
        )

    output_images = [
        p for p in (out_svg, out_ras)
        if p is not None and p.is_file() and p.parent.resolve() == output_dir.resolve()
    ]
    if not output_images and primary_out.is_file():
        output_images = [primary_out]

    # 6. Write verification reports (`label_check_report.json` + `.md`) and Image-Gen Blueprint
    report["source_figure"] = source_fig.as_posix()
    report["updated_figure"] = primary_out.as_posix()
    report["generated_at"] = utc_now_iso()

    rep_json_out = output_dir / "label_check_report.json"
    rep_md_out = output_dir / "label_check_report.md"
    atomic_write_json(rep_json_out, report)
    md_text = format_label_check_markdown(report, primary_out)
    rep_md_out.write_text(md_text, encoding="utf-8", newline="\n")

    # Mirror blueprints & visual QA guide in /app/work
    atomic_write_json(work_dir / "label_check_report.json", report)
    (work_dir / "label_check_report.md").write_text(md_text, encoding="utf-8", newline="\n")
    (work_dir / "image_gen_prompt.txt").write_text(build_image_gen_prompt(report, source_fig), encoding="utf-8", newline="\n")

    edit_bboxes: list[list[float]] = []
    for it in report.get("items", []):
        edit_bboxes.append(it["original_bbox"])
        edit_bboxes.append(it["bbox"])
    atomic_write_json(work_dir / "layout_plan.json", {
        "source_figure": source_fig.as_posix(),
        "primary_output": primary_out.as_posix(),
        "language_mode": report["language_mode"],
        "image_tools_detected": manifest.get("image_tools", []),
        "edit_bboxes": edit_bboxes,
        "items": report["items"],
    })
    save_annotated_visual_guide(source_fig, report, work_dir / "annotated_source_guide.png")

    # 7. Populate & atomically finalize /app/output/result.json
    auto_patch = auto_build_contract_patch(
        spec=spec,
        report=report,
        primary_output=primary_out,
        all_output_images=output_images,
        report_json_path=rep_json_out,
        report_md_path=rep_md_out,
        source_fig=source_fig,
    )
    auto_patch_path = work_dir / "auto_patch.json"
    atomic_write_json(auto_patch_path, auto_patch)
    fin = finalize_result(case_path if case_path.is_file() else None, result_path, auto_patch_path, output_dir)
    fin["language_mode"] = report["language_mode"]
    fin["updated_figure"] = primary_out.as_posix()
    fin["total_target_labels"] = report["total_target_labels"]
    fin["all_checks_passed"] = (
        report["all_text_and_symbols_accurate"]
        and report["language_version_compliant"]
        and report["all_labels_overlap_free"]
        and report["non_target_graphics_preserved"]
    )
    return fin


def main() -> int:
    ap = argparse.ArgumentParser(description="G04 Scientific Figure Text Correction & Bilingual Typesetter")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Execute full Harbor case pipeline")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))
    p_run.add_argument("--lang", type=str, default=None, help="Optional explicit override: en | zh | bilingual")

    p_sa = sub.add_parser("standalone", help="Run standalone without Harbor case.json")
    p_sa.add_argument("--image", type=Path, required=True)
    p_sa.add_argument("--spec", type=Path, required=True, help="JSON or CSV file with target label edits / glossary")
    p_sa.add_argument("--lang", type=str, default=None)
    p_sa.add_argument("--output", type=Path, required=True)

    p_cg = sub.add_parser("composite-guard", help="Restore 100%% non-target pixels on external image-gen candidates")
    p_cg.add_argument("--source", type=Path, required=True)
    p_cg.add_argument("--candidate", type=Path, required=True)
    p_cg.add_argument("--plan", type=Path, required=True)
    p_cg.add_argument("--out", type=Path, required=True)

    args = ap.parse_args()
    if args.cmd == "run":
        res = run_pipeline(args.case, args.work, args.output, explicit_lang=args.lang)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "standalone":
        out_dir: Path = args.output
        work_dir = out_dir / "_work"
        work_dir.mkdir(parents=True, exist_ok=True)
        temp_case = work_dir / "standalone_case.json"
        atomic_write_json(temp_case, {
            "case_id": "standalone",
            "input_image": str(args.image.resolve()),
            "labels_file": str(args.spec.resolve()),
            **({"language_mode": args.lang} if args.lang else {}),
        })
        res = run_pipeline(temp_case, work_dir, out_dir, explicit_lang=args.lang)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "composite-guard":
        from layout_solver import composite_image_gen_candidate
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        res = composite_image_gen_candidate(
            source_image_path=args.source,
            candidate_image_path=args.candidate,
            edit_bboxes=plan.get("edit_bboxes", []),
            output_image_path=args.out,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
