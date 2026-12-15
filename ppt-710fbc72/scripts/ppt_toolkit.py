#!/usr/bin/env python3
"""Recoverable Unified CLI Entrypoint for `academic-ppt-template-adapter` (`ppt_toolkit.py` v3.0).

Key v3 Architecture:
- `inspect`: Quick atomic `result.json` checkpoint (if absent), upfront validation of explicit
  `--template` / `--starting-deck` overrides (persisted in `/app/work/role_overrides.json`),
  per-stage readable progress in `/app/work/stage_progress.json`, immutable `inspection_bundle.json`,
  paged `source_index.json`, and `draft_slide_plan.json` — **NEVER overwriting `/app/work/edits.json`**
  or an Agent-authored plan!
- `build`: Compiles compact `/app/work/edits.json` (or `--edits` / `--plan`) with JSON-pointer
  diagnostics, stages generation artifacts in `/app/work/staging_gen_{N}/`, checkpoints the editable
  `.pptx` immediately before rendering, runs `soffice` (60s cap) + 7-gate target-ancestry audit +
  numbered `contact_sheet.png`, and atomically promotes coherent generation artifacts to `/app/output/`.
- `audit`: Standalone 7-gate target-ancestry + PDF/contact-sheet audit.
- `finalize`: Protected contract finalization (never allowing a patch to promote an audited `partial`
  or `failed` build to `success`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from contract_guard import (
    atomic_write_json,
    discover_case_assets,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    utc_now_iso,
)


def _file_sha256_16(path_str: str | None) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    if not p.is_file():
        return ""
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def _compute_bundle_fingerprint(case_path: Path, assets: dict[str, Any]) -> str:
    h = hashlib.sha256()
    h.update(_file_sha256_16(str(case_path)).encode("utf-8"))
    for p in (
        [assets.get("target_template_pptx"), assets.get("starting_deck_pptx")]
        + assets.get("paper_pdfs", [])
        + assets.get("paper_texts", [])
    ):
        h.update(_file_sha256_16(p).encode("utf-8"))
    return h.hexdigest()[:16]


def _write_stage_progress(work_dir: Path, stage: str, status: str, detail: str = "", extras: dict[str, Any] | None = None) -> None:
    prog_p = work_dir / "stage_progress.json"
    doc: dict[str, Any] = {"events": []}
    if prog_p.is_file():
        try:
            loaded = json.loads(prog_p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("events"), list):
                doc = loaded
        except Exception:
            pass
    ev = {"timestamp": utc_now_iso(), "stage": stage, "status": status, "detail": detail}
    if extras:
        ev.update(extras)
    doc["current_stage"] = stage
    doc["current_status"] = status
    doc["events"].append(ev)
    atomic_write_json(prog_p, doc)


def _load_or_persist_role_overrides(
    work_dir: Path,
    template_override: Path | None,
    starting_deck_override: Path | None,
) -> tuple[Path | None, Path | None]:
    ovr_file = work_dir / "role_overrides.json"
    saved: dict[str, str] = {}
    if ovr_file.is_file():
        try:
            loaded = json.loads(ovr_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                saved = loaded
        except Exception:
            pass

    if template_override is not None:
        saved["template"] = str(template_override)
    if starting_deck_override is not None:
        saved["starting_deck"] = str(starting_deck_override)

    if saved:
        atomic_write_json(ovr_file, saved)

    eff_tpl = template_override if template_override is not None else (Path(saved["template"]) if saved.get("template") else None)
    eff_dck = starting_deck_override if starting_deck_override is not None else (Path(saved["starting_deck"]) if saved.get("starting_deck") else None)
    return eff_tpl, eff_dck


def _create_fallback_minimal_template(out_tpl: Path) -> Path:
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    out_tpl.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_tpl))
    return out_tpl


def run_inspect(
    case_path: Path,
    work_dir: Path,
    out_dir: Path,
    template_override: Path | None = None,
    starting_deck_override: Path | None = None,
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    result_json = out_dir / "result.json"

    # 1. Early atomic checkpoint BEFORE heavy imports (never clobbering an already built result.json)
    spec = inspect_case_contract(case_path)
    if not result_json.is_file():
        init_checkpoint(spec, result_json, note="Initialized early checkpoint via ppt_toolkit inspect.")
    _write_stage_progress(work_dir, "checkpoint_initialized", "ok", f"case_id={spec['case_id']}")

    eff_tpl, eff_dck = _load_or_persist_role_overrides(work_dir, template_override, starting_deck_override)
    assets = discover_case_assets(
        case_path,
        template_override=eff_tpl,
        starting_deck_override=eff_dck,
    )

    if assets.get("override_errors"):
        _write_stage_progress(work_dir, "role_override_validation", "failed", str(assets["override_errors"]))
        finalize_result(
            case_path=case_path,
            result_path=result_json,
            output_root=out_dir,
            canonical_deliverables={
                "uncertainty": [
                    {"issue_type": "invalid_cli_override", "detail": f"{e['role']}: {e['error']} ({e['path']})"}
                    for e in assets["override_errors"]
                ]
            },
            desired_status="failed",
            protected_max_status="failed",
        )
        raise FileNotFoundError(f"Explicit CLI override error: {assets['override_errors']}")

    from slide_planner import generate_slide_plan
    from template_inspector import (
        discover_installed_fonts,
        inspect_paper_sources,
        inspect_starting_deck,
        inspect_template_pptx,
    )

    font_env = discover_installed_fonts()
    synthesized_tpl = False
    tpl_inspection_error = None
    tpl_path_str = assets.get("target_template_pptx")
    if tpl_path_str and Path(tpl_path_str).is_file():
        tpl_path = Path(tpl_path_str)
        try:
            tpl_profile = inspect_template_pptx(tpl_path, font_env)
        except Exception as exc:
            tpl_inspection_error = f"Target template '{tpl_path.name}' unreadable: {exc}"
            tpl_path = _create_fallback_minimal_template(work_dir / "fallback_16x9_template.pptx")
            tpl_profile = inspect_template_pptx(tpl_path, font_env)
            synthesized_tpl = True
    else:
        tpl_path = _create_fallback_minimal_template(work_dir / "fallback_16x9_template.pptx")
        assets["target_template_pptx"] = str(tpl_path)
        tpl_profile = inspect_template_pptx(tpl_path, font_env)
        synthesized_tpl = True

    tpl_profile["synthesized_fallback_template"] = synthesized_tpl
    if tpl_inspection_error:
        tpl_profile["template_inspection_error"] = tpl_inspection_error
    atomic_write_json(work_dir / "template_profile.json", tpl_profile)
    _write_stage_progress(work_dir, "template_inspected", "ok", tpl_profile["template_path"])

    deck_profile = None
    deck_inspection_error = None
    if assets.get("starting_deck_pptx") and Path(assets["starting_deck_pptx"]).is_file():
        try:
            deck_profile = inspect_starting_deck(Path(assets["starting_deck_pptx"]), work_dir / "extracted_deck_media")
            atomic_write_json(work_dir / "starting_deck_profile.json", deck_profile)
            _write_stage_progress(work_dir, "starting_deck_inspected", "ok", f"slides={deck_profile['slide_count']}")
        except Exception as exc:
            deck_inspection_error = f"Starting deck unreadable: {exc}"
            _write_stage_progress(work_dir, "starting_deck_inspected", "error", deck_inspection_error)

    paper_profile = inspect_paper_sources(
        pdf_paths=[Path(p) for p in assets.get("paper_pdfs", [])],
        text_paths=[Path(p) for p in assets.get("paper_texts", [])],
        figure_paths=[Path(p) for p in assets.get("figure_files", [])],
        work_dir=work_dir,
    )
    atomic_write_json(work_dir / "paper_profile.json", paper_profile)

    # Emit standalone paged `source_index.json` combining paper IDs and starting-deck object IDs!
    combined_source_index = {
        "case_id": spec["case_id"],
        "paper_paragraphs": paper_profile.get("source_index", {}).get("paragraphs", []),
        "paper_figures": [
            {
                "evidence_id": f.get("evidence_id"),
                "source_figure_id": f.get("source_figure_id"),
                "page": f.get("page"),
                "bbox_pt": f.get("bbox_pt"),
                "caption": f.get("caption_hint", ""),
                "locator": f.get("locator", ""),
                "embed_path": f.get("embed_path"),
                "verified_status": f.get("verified_status"),
            }
            for f in paper_profile.get("figures", [])
        ],
        "paper_tables": [
            {
                "evidence_id": t.get("evidence_id"),
                "source_table_id": t.get("source_table_id"),
                "page": t.get("page"),
                "headers": t.get("headers", []),
                "row_count": len(t.get("rows", [])),
                "locator": t.get("locator", ""),
                "verified_status": t.get("verified_status"),
            }
            for t in paper_profile.get("tables", [])
        ],
        "starting_deck_objects": deck_profile.get("object_catalog", {}) if deck_profile else {},
    }
    atomic_write_json(work_dir / "source_index.json", combined_source_index)

    draft_plan = generate_slide_plan(assets, tpl_profile, deck_profile, paper_profile)
    # Save generated draft strictly to `draft_slide_plan.json` (and only seed `slide_plan.json` if absent!)
    # NEVER touch `edits.json` or overwrite an existing Agent-edited `slide_plan.json`!
    atomic_write_json(work_dir / "draft_slide_plan.json", draft_plan)
    if not (work_dir / "slide_plan.json").is_file():
        atomic_write_json(work_dir / "slide_plan.json", draft_plan)

    # Check if an existing `edits.json` has any stale IDs after re-inspection (keeping edits.json intact on disk!)
    stale_edit_diagnostics: list[str] = []
    edits_p = work_dir / "edits.json"
    if edits_p.is_file():
        try:
            from slide_planner import apply_compact_edits
            ed_doc = json.loads(edits_p.read_text(encoding="utf-8"))
            _, stale_edit_diagnostics = apply_compact_edits(draft_plan, ed_doc, tpl_profile, deck_profile, paper_profile)
        except Exception as exc:
            stale_edit_diagnostics.append(f"edits.json parse error: {exc}")

    bundle_fp = _compute_bundle_fingerprint(case_path, assets)
    bundle = {
        "case_id": spec["case_id"],
        "bundle_fingerprint": bundle_fp,
        "case_sha256_16": _file_sha256_16(str(case_path)),
        "template_sha256_16": tpl_profile.get("template_sha256_16", ""),
        "contract_kind": spec["contract_kind"],
        "required_contract_keys": spec["required_keys"],
        "assets": assets,
        "inspection_errors": [
            e for e in ([tpl_inspection_error, deck_inspection_error] + [str(x) for x in paper_profile.get("extraction_errors", [])]) if e
        ],
        "template_summary": {
            "template_path": tpl_profile["template_path"],
            "aspect_ratio": tpl_profile["aspect_ratio"],
            "master_count": len(tpl_profile["masters"]),
            "layouts": [
                {
                    "global_idx": li["global_layout_idx"],
                    "master_idx": li["master_idx"],
                    "layout_partname": li["layout_partname"],
                    "name": li["name"],
                    "role": li["role"],
                    "is_dark_layout": li["is_dark_layout"],
                }
                for li in tpl_profile["layouts"]
            ],
            "existing_sample_slides": tpl_profile["existing_sample_slide_count"],
            "resolved_fonts": tpl_profile["masters"][0]["resolved_fonts"],
        },
        "starting_deck_summary": (
            {
                "slide_count": deck_profile["slide_count"],
                "aspect_ratio": deck_profile["aspect_ratio"],
                "native_objects_count": len(deck_profile.get("object_catalog", {})),
                "baseline_defects": deck_profile["baseline_defects"],
            }
            if deck_profile else None
        ),
        "paper_summary": {
            "paper_title": paper_profile["paper_title"],
            "pages_parsed": len(paper_profile["pages"]),
            "paragraphs_indexed": len(combined_source_index["paper_paragraphs"]),
            "figures_indexed": len(combined_source_index["paper_figures"]),
            "tables_indexed": len(combined_source_index["paper_tables"]),
        },
        "hybrid_discrepancies": draft_plan.get("hybrid_discrepancies", []),
        "source_index_path": str((work_dir / "source_index.json").resolve()),
        "draft_slide_plan_path": str((work_dir / "draft_slide_plan.json").resolve()),
        "edits_json_path": str(edits_p.resolve()),
        "edits_json_present": edits_p.is_file(),
        "edits_validation_diagnostics": stale_edit_diagnostics,
        "draft_slide_count": draft_plan["slide_count"],
    }
    atomic_write_json(work_dir / "inspection_bundle.json", bundle)
    _write_stage_progress(work_dir, "inspect_completed", "ok", f"bundle_fp={bundle_fp}")
    return bundle


def _assemble_canonical_deliverables(
    assets: dict[str, Any],
    tpl_profile: dict[str, Any],
    slide_plan: dict[str, Any],
    adapt_manifest: dict[str, Any],
    render_info: dict[str, Any],
    audit_report: dict[str, Any],
    edit_diagnostics: list[str],
    out_dir: Path,
) -> dict[str, Any]:
    evidence_mapping = []
    slides_summary = []
    for s_plan, s_rec in zip(slide_plan["slides"], adapt_manifest["slides"]):
        ev = s_plan.get("evidence", {})
        fig_labels = [f.get("label", "") for f in s_plan.get("figures", [])]
        fig_src_ids = [f.get("source_figure_id", "") for f in s_plan.get("figures", [])]
        tbl_labels = [t.get("label", "") for t in s_plan.get("tables", [])]
        evidence_mapping.append({
            "slide_number": s_plan["slide_number"],
            "source_slide_numbers": s_rec.get("source_slide_numbers", []),
            "section_role": s_plan["section_role"],
            "applied_layout_partname": s_rec["applied_layout_partname"],
            "allocated_seconds": s_plan.get("allocated_duration_sec"),
            "claim": s_plan.get("claim", s_plan["title"]),
            "source_file": ev.get("source_file", ""),
            "source_files": ev.get("source_files", [ev["source_file"]] if ev.get("source_file") else []),
            "locator": ev.get("locator", ""),
            "evidence_ids": ev.get("evidence_ids", []),
            "figures_cited": fig_labels,
            "source_figure_ids": fig_src_ids,
            "tables_cited": tbl_labels,
            "quantitative_anchors": ev.get("quantitative_anchors", []),
            "confidence": ev.get("confidence", "high"),
        })
        slides_summary.append({
            "slide_number": s_plan["slide_number"],
            "section_role": s_plan["section_role"],
            "title": s_plan["title"],
            "subtitle": s_plan.get("subtitle", ""),
            "claim": s_plan.get("claim", s_plan["title"]),
            "applied_layout": s_rec["applied_layout_name"],
            "applied_layout_partname": s_rec["applied_layout_partname"],
            "bullet_count": len(s_plan.get("bullets", [])),
            "bullets": [x["text"] if isinstance(x, dict) and "text" in x else str(x) for x in s_plan.get("bullets", [])],
            "allocated_seconds": s_plan.get("allocated_duration_sec"),
            "figures": fig_labels,
            "tables": tbl_labels,
            "charts_count": len(s_rec.get("embedded_charts", [])),
            "allocated_duration_sec": s_plan.get("allocated_duration_sec"),
            "speaker_notes": s_plan.get("speaker_notes", ""),
            "source_locator": ev.get("locator", ""),
        })

    sources_list = []
    for p in (
        [assets.get("target_template_pptx"), assets.get("starting_deck_pptx")]
        + assets.get("paper_pdfs", [])
        + assets.get("paper_texts", [])
        + assets.get("figure_files", [])
    ):
        if p and p not in sources_list:
            sources_list.append(p)

    uncertainties: list[dict[str, Any]] = []
    for ur in assets.get("unresolved_declared_paths", []):
        uncertainties.append({
            "issue_type": "unresolved_declared_input_path",
            "detail": f"Declared input '{ur['key']}' -> '{ur['declared']}' was not found on disk.",
        })
    if tpl_profile.get("template_inspection_error"):
        uncertainties.append({
            "issue_type": "corrupt_input_template",
            "detail": str(tpl_profile["template_inspection_error"]),
        })
    if tpl_profile.get("synthesized_fallback_template"):
        uncertainties.append({
            "issue_type": "missing_input_template",
            "detail": "No readable target .pptx template in inputs; used clean 16:9 OpenXML fallback template.",
        })
    for hd in slide_plan.get("hybrid_discrepancies", []):
        uncertainties.append({
            "issue_type": "hybrid_draft_vs_paper_discrepancy",
            "slide": hd.get("slide_number"),
            "detail": hd.get("detail", ""),
        })
    for ed_err in edit_diagnostics:
        uncertainties.append({
            "issue_type": "edits_validation_diagnostic",
            "detail": ed_err,
        })
    if not render_info.get("soffice_used"):
        uncertainties.append({
            "issue_type": "diagnostic_preview_renderer_only",
            "detail": render_info.get("fallback_reason", "LibreOffice unavailable; previews are diagnostic reconstructions."),
        })
    for sub in adapt_manifest["resolved_fonts"].get("substitutions", []):
        uncertainties.append({
            "issue_type": "font_fallback_substitution",
            "detail": f"Master {sub.get('master_idx', 0)} {sub['role']}: '{sub['template_declared']}' -> '{sub['resolved_installed']}' ({sub['reason']}).",
        })
    for s_rec in adapt_manifest["slides"]:
        for uo in s_rec.get("unsupported_objects", []):
            uncertainties.append({
                "issue_type": "partially_converted_source_shape",
                "slide": s_rec["slide_number"],
                "detail": f"Shape '{uo.get('name')}' ({uo.get('kind')}): {uo.get('detail')}",
            })
    if not slide_plan.get("reviewed_by_agent", False):
        uncertainties.append({
            "issue_type": "unreviewed_auto_draft_plan",
            "detail": "Built without reviewed_by_agent=true in edits.json/slide_plan.json.",
        })
    for s_ev in evidence_mapping:
        if s_ev["confidence"] != "high":
            uncertainties.append({
                "issue_type": "inferred_section_boundary",
                "slide": s_ev["slide_number"],
                "detail": f"Slide {s_ev['slide_number']} ({s_ev['section_role']}) confidence='{s_ev['confidence']}'.",
            })

    import pptx as _pptx_pkg
    input_hashes = {Path(sp).name: _file_sha256_16(sp) for sp in sources_list if Path(sp).is_file()}
    source_to_output_map = [
        {
            "output_slide": sr["slide_number"],
            "source_slides": sr.get("source_slide_numbers", []),
            "migration_status": sr.get("migration_status", "authored"),
            "applied_layout": sr["applied_layout_name"],
            "applied_layout_partname": sr["applied_layout_partname"],
            "bound_placeholders": sr.get("bound_placeholders", []),
        }
        for sr in adapt_manifest["slides"]
    ]

    render_and_version_record = {
        "timestamp_utc": utc_now_iso(),
        "runtime_versions": {
            "python": sys.version.split()[0],
            "python_pptx": getattr(_pptx_pkg, "__version__", "unknown"),
        },
        "input_sha256_16": input_hashes,
        "role_assignment_basis": assets.get("role_assignment_basis", {}),
        "source_mode": assets.get("mode"),
        "reviewed_by_agent": bool(slide_plan.get("reviewed_by_agent", False)),
        "source_to_output_map": source_to_output_map,
        "source_object_accounting": slide_plan.get("source_object_accounting", {}),
        "template_pptx": adapt_manifest["template_used"],
        "editable_pptx": str((out_dir / Path(adapt_manifest["output_pptx"]).name).resolve()),
        "rendered_pdf": str((out_dir / Path(render_info["rendered_pdf"]).name).resolve()),
        "preview_pngs": [str((out_dir / "previews" / Path(p).name).resolve()) for p in render_info["preview_pngs"]],
        "contact_sheet_png": str((out_dir / "previews" / "contact_sheet.png").resolve()) if audit_report.get("contact_sheet_png") else None,
        "renderer_backend": render_info["renderer_backend"],
        "real_office_render_verified": bool(render_info.get("soffice_used")),
        "canvas_aspect_ratio": adapt_manifest["canvas_aspect_ratio"],
        "masters_used": adapt_manifest.get("masters_used", []),
        "resolved_fonts": adapt_manifest["resolved_fonts"],
        "planning_changes": slide_plan.get("planning_changes", []),
        "layout_deviations_and_fallbacks": adapt_manifest["deviations_and_fallbacks"],
    }

    mapped_count = sum(1 for item in evidence_mapping if item.get("source_file") and item.get("locator"))
    final_pptx_str = render_and_version_record["editable_pptx"]
    final_pdf_str = render_and_version_record["rendered_pdf"]
    final_pngs_list = render_and_version_record["preview_pngs"]

    exec_summary = (
        f"Adapted {adapt_manifest['slide_count']}-slide editable academic presentation onto target "
        f"{adapt_manifest['canvas_aspect_ratio']} master template with {mapped_count}/{adapt_manifest['slide_count']} "
        f"page-level source evidence mappings and {audit_report['gates_passed']}/{audit_report['gates_total']} conformance gates passed."
    )

    return {
        "editable_pptx": final_pptx_str,
        "rendered_pdf": final_pdf_str,
        "preview_pngs": final_pngs_list,
        "contact_sheet_png": render_and_version_record["contact_sheet_png"],
        "storyline": slide_plan.get("storyline", {}),
        "summary": exec_summary,
        "editable_presentation": {
            "pptx_path": final_pptx_str,
            "slide_count": adapt_manifest["slide_count"],
            "aspect_ratio": adapt_manifest["canvas_aspect_ratio"],
            "total_allocated_seconds": slide_plan.get("total_allocated_seconds"),
            "storyline": slide_plan.get("storyline", {}),
            "slides": slides_summary,
        },
        "slides": slides_summary,
        "evidence_mapping": evidence_mapping,
        "render_and_version_record": render_and_version_record,
        "conformance_summary": audit_report,
        "artifacts": {
            "editable_pptx": final_pptx_str,
            "rendered_pdf": final_pdf_str,
            "preview_pngs_dir": str((out_dir / "previews").resolve()),
            "contact_sheet_png": render_and_version_record["contact_sheet_png"],
            "evidence_map_json": str((out_dir / "evidence_map.json").resolve()),
            "conformance_report_json": str((out_dir / "conformance_report.json").resolve()),
            "slide_plan_json": str((out_dir / "slide_plan.json").resolve()),
        },
        "sources": sources_list,
        "uncertainty": uncertainties,
    }


def _next_staging_dir(work_dir: Path) -> Path:
    gen = 1
    while (work_dir / f"staging_gen_{gen:03d}").exists():
        gen += 1
    st = work_dir / f"staging_gen_{gen:03d}"
    st.mkdir(parents=True, exist_ok=True)
    return st


def _remap_staged_paths(obj: Any, stage_dir: Path, out_dir: Path) -> Any:
    st_prefix = str(stage_dir.resolve())
    out_prefix = str(out_dir.resolve())
    if isinstance(obj, str):
        return obj.replace(st_prefix, out_prefix) if st_prefix in obj else obj
    if isinstance(obj, list):
        return [_remap_staged_paths(x, stage_dir, out_dir) for x in obj]
    if isinstance(obj, dict):
        return {k: _remap_staged_paths(v, stage_dir, out_dir) for k, v in obj.items()}
    return obj


def _promote_staged_artifacts(stage_dir: Path, out_dir: Path, pptx_name: str) -> None:
    """Promote a coherent staged build generation into `out_dir` atomically per file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_name = f"{Path(pptx_name).stem}.pdf"
    for fname in (pptx_name, pdf_name, "adaptation_manifest.json", "slide_plan.json", "evidence_map.json", "conformance_report.json"):
        src_f = stage_dir / fname
        if src_f.is_file():
            dst_f = out_dir / fname
            tmp_dst = out_dir / f".tmp_{fname}"
            shutil.copy2(src_f, tmp_dst)
            tmp_dst.replace(dst_f)

    st_prev = stage_dir / "previews"
    out_prev = out_dir / "previews"
    if st_prev.is_dir():
        out_prev.mkdir(parents=True, exist_ok=True)
        for old_p in out_prev.glob("slide_*.png"):
            try:
                old_p.unlink()
            except OSError:
                pass
        for item in st_prev.iterdir():
            if item.is_file():
                shutil.copy2(item, out_prev / item.name)
            elif item.is_dir():
                dst_sub = out_prev / item.name
                if dst_sub.exists():
                    shutil.rmtree(dst_sub, ignore_errors=True)
                shutil.copytree(item, dst_sub)


def run_build(
    case_path: Path,
    work_dir: Path,
    out_dir: Path,
    plan_path: Path | None = None,
    edits_path: Path | None = None,
    pptx_name: str = "presentation_adapted.pptx",
    template_override: Path | None = None,
    starting_deck_override: Path | None = None,
) -> dict[str, Any]:
    from conformance_auditor import audit_adapted_presentation, render_pptx_to_pdf_and_pngs
    from slide_planner import apply_compact_edits, normalize_existing_plan
    from template_adapter import adapt_presentation_to_template

    eff_tpl, eff_dck = _load_or_persist_role_overrides(work_dir, template_override, starting_deck_override)
    probe_assets = discover_case_assets(case_path, template_override=eff_tpl, starting_deck_override=eff_dck)
    if probe_assets.get("override_errors"):
        raise FileNotFoundError(f"Explicit CLI override error: {probe_assets['override_errors']}")

    expected_fp = _compute_bundle_fingerprint(case_path, probe_assets)
    need_reinspect = not (work_dir / "template_profile.json").is_file() or not (work_dir / "inspection_bundle.json").is_file()
    if not need_reinspect:
        cached_b = json.loads((work_dir / "inspection_bundle.json").read_text(encoding="utf-8"))
        if cached_b.get("bundle_fingerprint") != expected_fp:
            need_reinspect = True

    # Note: run_inspect updates `draft_slide_plan.json` ONLY — NEVER touching `edits.json` or custom `--plan`!
    if need_reinspect:
        run_inspect(case_path, work_dir, out_dir, eff_tpl, eff_dck)

    tpl_profile = json.loads((work_dir / "template_profile.json").read_text(encoding="utf-8"))
    bundle = json.loads((work_dir / "inspection_bundle.json").read_text(encoding="utf-8"))
    paper_profile = json.loads((work_dir / "paper_profile.json").read_text(encoding="utf-8")) if (work_dir / "paper_profile.json").is_file() else {}
    deck_profile = json.loads((work_dir / "starting_deck_profile.json").read_text(encoding="utf-8")) if (work_dir / "starting_deck_profile.json").is_file() else None
    assets = bundle["assets"]

    edit_diagnostics: list[str] = []
    cand_edits = edits_path if edits_path is not None else ((work_dir / "edits.json") if (work_dir / "edits.json").is_file() else None)

    if cand_edits is not None and cand_edits.is_file() and plan_path is None:
        draft_file = (work_dir / "draft_slide_plan.json") if (work_dir / "draft_slide_plan.json").is_file() else (work_dir / "slide_plan.json")
        base_draft = json.loads(draft_file.read_text(encoding="utf-8"))
        edits_doc = json.loads(cand_edits.read_text(encoding="utf-8"))
        slide_plan, edit_diagnostics = apply_compact_edits(base_draft, edits_doc, tpl_profile, deck_profile, paper_profile)
    else:
        p_file = plan_path or (work_dir / "slide_plan.json")
        raw_plan = json.loads(p_file.read_text(encoding="utf-8"))
        if assets.get("constraints", {}).get("slide_count_explicit"):
            raw_plan.setdefault("constraints", {})
            for ck in ("exact_slides", "min_slides", "max_slides", "slide_count_explicit"):
                if assets["constraints"].get(ck) is not None:
                    raw_plan["constraints"][ck] = assets["constraints"][ck]
        slide_plan = normalize_existing_plan(raw_plan, tpl_profile)
        if cand_edits is not None and cand_edits.is_file():
            edits_doc = json.loads(cand_edits.read_text(encoding="utf-8"))
            slide_plan, edit_diagnostics = apply_compact_edits(slide_plan, edits_doc, tpl_profile, deck_profile, paper_profile)

    # Stage entire generation in its own isolated directory first!
    stage_dir = _next_staging_dir(work_dir)
    st_pptx = stage_dir / pptx_name
    st_pdf = stage_dir / f"{Path(pptx_name).stem}.pdf"
    st_previews = stage_dir / "previews"

    start_deck_p = Path(assets["starting_deck_pptx"]) if assets.get("starting_deck_pptx") else None
    adapt_manifest = adapt_presentation_to_template(slide_plan, tpl_profile, st_pptx, starting_deck_pptx=start_deck_p)
    atomic_write_json(stage_dir / "adaptation_manifest.json", adapt_manifest)
    atomic_write_json(stage_dir / "slide_plan.json", slide_plan)
    _write_stage_progress(work_dir, "pptx_staged", "ok", str(st_pptx))

    # If output_dir has NO editable .pptx yet, publish early editable .pptx checkpoint right before render
    if not (out_dir / pptx_name).is_file():
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(st_pptx, out_dir / pptx_name)

    render_info = render_pptx_to_pdf_and_pngs(
        st_pptx,
        st_pdf,
        st_previews,
        tpl_profile,
        resolved_tools=assets.get("resolved_tools"),
    )
    audit_report = audit_adapted_presentation(
        st_pptx, Path(tpl_profile["template_path"]), slide_plan, render_info, adapt_manifest=adapt_manifest,
    )

    has_unresolved_inputs = bool(assets.get("unresolved_declared_paths"))
    has_edit_errors = len(edit_diagnostics) > 0
    desired_st = (
        "success"
        if (
            audit_report["overall_passed"]
            and render_info.get("soffice_used")
            and not tpl_profile.get("synthesized_fallback_template")
            and not has_unresolved_inputs
            and not has_edit_errors
        )
        else "partial"
    )
    audit_report["audited_status"] = desired_st
    render_info = _remap_staged_paths(render_info, stage_dir, out_dir)
    audit_report = _remap_staged_paths(audit_report, stage_dir, out_dir)
    atomic_write_json(stage_dir / "conformance_report.json", audit_report)
    atomic_write_json(work_dir / "build_state.json", {"audited_status": desired_st, "overall_passed": audit_report["overall_passed"]})

    canonical = _assemble_canonical_deliverables(
        assets, tpl_profile, slide_plan, adapt_manifest, render_info, audit_report, edit_diagnostics, out_dir,
    )
    atomic_write_json(stage_dir / "evidence_map.json", {"slides": canonical["evidence_mapping"]})

    # Atomically promote coherent generation into out_dir, THEN finalize result.json!
    _promote_staged_artifacts(stage_dir, out_dir, pptx_name)

    fin = finalize_result(
        case_path=case_path,
        result_path=out_dir / "result.json",
        output_root=out_dir,
        canonical_deliverables=canonical,
        desired_status=desired_st,
        protected_max_status=desired_st,
    )
    _write_stage_progress(work_dir, "build_promoted", fin.get("final_payload_status", desired_st), f"gates={audit_report['gates_passed']}/{audit_report['gates_total']}")

    return {
        "status": fin.get("final_payload_status", desired_st),
        "editable_pptx": canonical["editable_pptx"],
        "rendered_pdf": canonical["rendered_pdf"],
        "contact_sheet_png": canonical["contact_sheet_png"],
        "flagged_crops": audit_report.get("flagged_crops", []),
        "preview_count": len(canonical["preview_pngs"]),
        "renderer_backend": render_info["renderer_backend"],
        "real_office_render_verified": bool(render_info.get("soffice_used")),
        "edits_diagnostics": edit_diagnostics,
        "conformance": {
            "overall_passed": audit_report["overall_passed"],
            "gates_passed": f"{audit_report['gates_passed']}/{audit_report['gates_total']}",
        },
        "finalized_contract": fin,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Academic PPT Template & Format Adaptation Toolkit v3")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for cmd_name in ("inspect", "run"):
        p = sub.add_parser(cmd_name)
        p.add_argument("--case", type=Path, default=Path("/input/case.json"))
        p.add_argument("--work-dir", type=Path, default=Path("/app/work"))
        p.add_argument("--out-dir", type=Path, default=Path("/app/output"))
        p.add_argument("--template", type=Path, default=None, help="Explicit target template .pptx override")
        p.add_argument("--starting-deck", type=Path, default=None, help="Explicit starting draft .pptx override")
        p.add_argument("--pptx-name", type=str, default="presentation_adapted.pptx")

    pb = sub.add_parser("build")
    pb.add_argument("--case", type=Path, default=Path("/input/case.json"))
    pb.add_argument("--work-dir", type=Path, default=Path("/app/work"))
    pb.add_argument("--out-dir", type=Path, default=Path("/app/output"))
    pb.add_argument("--edits", type=Path, default=None, help="Compact edits.json path (preferred)")
    pb.add_argument("--plan", type=Path, default=None, help="Full slide_plan.json path (optional)")
    pb.add_argument("--template", type=Path, default=None, help="Explicit target template .pptx override")
    pb.add_argument("--starting-deck", type=Path, default=None, help="Explicit starting draft .pptx override")
    pb.add_argument("--pptx-name", type=str, default="presentation_adapted.pptx")

    pa = sub.add_parser("audit")
    pa.add_argument("--pptx", type=Path, required=True)
    pa.add_argument("--template", type=Path, required=True)
    pa.add_argument("--plan", type=Path, default=None)
    pa.add_argument("--out-dir", type=Path, required=True)

    pf = sub.add_parser("finalize")
    pf.add_argument("--case", type=Path, default=Path("/input/case.json"))
    pf.add_argument("--result", type=Path, default=Path("/app/output/result.json"))
    pf.add_argument("--patch-if-present", type=Path, default=None)
    pf.add_argument("--output-root", type=Path, default=Path("/app/output"))

    args = ap.parse_args()
    if args.cmd == "inspect":
        res = run_inspect(args.case, args.work_dir, args.out_dir, args.template, args.starting_deck)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "run":
        run_inspect(args.case, args.work_dir, args.out_dir, args.template, args.starting_deck)
        res = run_build(args.case, args.work_dir, args.out_dir, None, None, args.pptx_name, args.template, args.starting_deck)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "build":
        res = run_build(args.case, args.work_dir, args.out_dir, args.plan, args.edits, args.pptx_name, args.template, args.starting_deck)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "audit":
        from conformance_auditor import audit_adapted_presentation, render_pptx_to_pdf_and_pngs
        from template_inspector import inspect_template_pptx
        tpl_prof = inspect_template_pptx(args.template)
        plan_obj = json.loads(args.plan.read_text(encoding="utf-8")) if (args.plan and args.plan.is_file()) else None
        r_info = render_pptx_to_pdf_and_pngs(
            args.pptx, args.out_dir / f"{args.pptx.stem}.pdf", args.out_dir / "previews", tpl_prof,
        )
        rep = audit_adapted_presentation(args.pptx, args.template, plan_obj, r_info)
        atomic_write_json(args.out_dir / "conformance_report.json", rep)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["overall_passed"] else 1
    if args.cmd == "finalize":
        res = finalize_result(args.case, args.result, args.patch_if_present, args.output_root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
