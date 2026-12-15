#!/usr/bin/env python3
"""Unified Academic PPT Prepare / Run / Build / Edit / Rollback Orchestrator (v4.0).

Key v4.0 upgrades (closing Codex v3 P0.2, P0.3 & P1.1 findings):
1. Streamlined 3-Action Harbor Lifecycle (`prepare` -> `run` -> `finalize`):
   - `prepare`: Resolves frozen case context (`context.json`), initializes contract checkpoint (`result.json`),
     ingests ALL discovered assets (papers, `.xlsx`/CSV tables, standalone images, PPTX templates & starting decks),
     and writes one token-lean `compact_inventory.json`. Exits non-zero immediately on invalid `case.json`,
     role declaration conflicts, or source extraction failures.
   - `run`: Accepts ONE unified author file (`deck_spec` or `edit_plan`) + optional `claim_ledger.json`.
     Never mutates the author's file; binds all frozen constraints (`case_id`, `slide_count`, `duration_minutes`,
     `audience`, `language`, `template_pptx`, `rebind_template_required`) across BOTH build and edit routes.
2. Unified Figure Provenance Normalization & Referenced-Only Blockers:
   - Resolves both top-level `figures: [...]` manifests AND inline `slide.figure` / `op.figure` (`crop_pdf`,
     `replot_chart`, `existing_image`) into complete provenance records (`page`, `bbox_pt`, `sha256`,
     `crop_verified`, `cell_provenance`). Only failed figures actually referenced by the active plan block completion.
3. Per-Revision Staging, Pre-Render Editable Checkpointing & Coherent Promotion:
   - Saves verified editable `.pptx` + `slide_evidence_map.json` + `run_manifest.json` BEFORE PDF/PNG rendering
     so late render timeouts never lose the editable deck.
   - Stages each revision under `<work_dir>/revisions/<rev_id>/` and promotes artifacts + `result.json` atomically
     via `contract_guard.finalize_result` (eliminating legacy shallow-merge patches and preventing mismatched
     new-deck / stale-JSON states when schema validation fails).
4. Synchronized Full Rollback:
   - Restores `.pptx`, synchronizes/removes stale `slide_evidence_map.json` and `slide_diff_report.*` (e.g. rolling
     back through `v0` without an evidence map), re-renders clean previews, re-audits with frozen constraints and
     `source_bundle.json` from `/app/work`, and reconciles `run_manifest.json` + `result.json`.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from contract_guard import (
    atomic_write_json,
    dump_frozen_context,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    sha256_file,
)
from deck_auditor import audit_deck
from deck_builder import build_deck
from deck_diff import rollback_to_version
from deck_editor import apply_edit_plan
from deck_planner import export_evidence_map, validate_deck_spec, validate_edit_plan_pacing
from figure_pipeline import run_figure_manifest
from render_preview import render_deck_previews
from source_ingestor import ingest_bundle, inspect_pptx


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _choose_work_dir(out_dir: Path, explicit_work_dir: Path | None) -> Path:
    if explicit_work_dir is not None:
        explicit_work_dir.mkdir(parents=True, exist_ok=True)
        return explicit_work_dir.resolve()
    harbor_work = Path("/app/work")
    if harbor_work.is_dir():
        wd = (harbor_work / "ppt_pipeline").resolve()
        wd.mkdir(parents=True, exist_ok=True)
        return wd
    wd = (out_dir.resolve().parent / f".{out_dir.resolve().name}_work").resolve()
    wd.mkdir(parents=True, exist_ok=True)
    return wd


def _next_revision_dir(work_dir: Path) -> tuple[str, Path]:
    revs_root = work_dir / "revisions"
    revs_root.mkdir(parents=True, exist_ok=True)
    existing = sorted(d.name for d in revs_root.iterdir() if d.is_dir() and d.name.startswith("rev_"))
    next_n = 1
    if existing:
        tail = existing[-1].split("_")[1]
        if tail.isdigit():
            next_n = int(tail) + 1
    rev_id = f"rev_{next_n:03d}"
    rev_dir = revs_root / rev_id
    rev_dir.mkdir(parents=True, exist_ok=True)
    return rev_id, rev_dir


def _collect_all_discovered_inputs(rctx: dict[str, Any]) -> list[Path]:
    da = rctx.get("discovered_assets", {})
    ordered_strs: list[str] = []
    for bucket in ("papers", "tables", "images", "pptx_templates", "starting_decks", "unassigned_pptx"):
        for p in da.get(bucket, []):
            if p and p not in ordered_strs:
                ordered_strs.append(p)
    return [Path(p) for p in ordered_strs if Path(p).is_file()]


def _known_source_ids_from_bundle(source_bundle_path: Path | None) -> set[str]:
    out: set[str] = set()
    if source_bundle_path and source_bundle_path.is_file():
        try:
            b = json.loads(source_bundle_path.read_text(encoding="utf-8"))
            for inv in b.get("source_inventory", []):
                if inv.get("status") in {"ingested", "inspected"}:
                    if inv.get("source_id"):
                        out.add(str(inv["source_id"]))
                        out.add(Path(str(inv["source_id"])).name)
                    if inv.get("path"):
                        out.add(Path(str(inv["path"])).name)
        except Exception:
            pass
    return out


def _normalize_and_resolve_all_figures(
    doc_spec: dict[str, Any],
    spec_dir: Path,
    work_dir: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Normalize BOTH top-level `figures` AND inline `slide.figure` / `op.figure` modes, returning referenced failures."""
    compiled = copy.deepcopy(doc_spec)
    top_figs = list(compiled.get("figures") or []) if isinstance(compiled.get("figures"), list) else []
    by_id: dict[str, dict[str, Any]] = {}
    for idx_f, f_item in enumerate(top_figs, start=1):
        if isinstance(f_item, dict):
            fid = str(f_item.get("figure_id") or f"fig_top_{idx_f}")
            f_copy = copy.deepcopy(f_item)
            f_copy["figure_id"] = fid
            by_id[fid] = f_copy

    referenced_fids: set[str] = set()

    def _collect_inline_fig(fig_obj: Any, auto_prefix: str) -> None:
        if not isinstance(fig_obj, dict):
            return
        fid = str(fig_obj.get("figure_id") or auto_prefix)
        fig_obj["figure_id"] = fid
        referenced_fids.add(fid)
        has_generative_mode = str(fig_obj.get("mode") or "").lower() in {"replot_chart", "crop_pdf", "existing_image"} or any(
            k in fig_obj for k in ("pdf_path", "data_file", "data_rows")
        )
        if fid not in by_id and has_generative_mode:
            f_entry = copy.deepcopy(fig_obj)
            if not f_entry.get("mode"):
                if f_entry.get("pdf_path"):
                    f_entry["mode"] = "crop_pdf"
                elif f_entry.get("data_file") or f_entry.get("data_rows"):
                    f_entry["mode"] = "replot_chart"
                elif f_entry.get("image_path"):
                    f_entry["mode"] = "existing_image"
            by_id[fid] = f_entry

    for s_i, s in enumerate(compiled.get("slides") or [], start=1):
        if isinstance(s, dict) and isinstance(s.get("figure"), dict):
            _collect_inline_fig(s["figure"], f"slide_{s_i}_fig")

    for op_i, op in enumerate(compiled.get("operations") or [], start=1):
        if not isinstance(op, dict):
            continue
        if isinstance(op.get("figure"), dict):
            _collect_inline_fig(op["figure"], f"op_{op_i}_fig")
        if isinstance(op.get("slide"), dict) and isinstance(op["slide"].get("figure"), dict):
            _collect_inline_fig(op["slide"]["figure"], f"op_{op_i}_insert_fig")

    if not by_id:
        return compiled, [], []

    figures_work_dir = work_dir / "figures"
    figures_work_dir.mkdir(parents=True, exist_ok=True)
    manifest_entries: list[dict[str, Any]] = []
    for fid, f_copy in by_id.items():
        for p_key in ("data_file", "pdf_path", "image_path"):
            if f_copy.get(p_key):
                p_obj = Path(str(f_copy[p_key]))
                if not p_obj.is_absolute():
                    cand_spec = (spec_dir / p_obj).resolve()
                    cand_input = (Path("/input") / p_obj.name)
                    f_copy[p_key] = str(cand_spec if cand_spec.exists() else (cand_input if cand_input.exists() else cand_spec))
        manifest_entries.append(f_copy)

    tmp_manifest = work_dir / "compiled_figures_manifest.json"
    atomic_write_json(tmp_manifest, {"figures": manifest_entries})
    res = run_figure_manifest(tmp_manifest, figures_work_dir)
    resolved_map = res["figures"]

    def _enrich_target_fig(fig_obj: dict[str, Any]) -> None:
        fid = str(fig_obj.get("figure_id") or "")
        if fid not in resolved_map:
            return
        r_info = resolved_map[fid]
        if r_info.get("output_path"):
            fig_obj["image_path"] = r_info["output_path"]
        for prov_k in (
            "provenance_mode",
            "sha256",
            "source_file",
            "source_sha256",
            "page",
            "bbox_pt",
            "coordinate_space",
            "page_rotation_deg",
            "crop_verified",
            "crop_strategy",
            "included_panel_count",
            "crop_context_png",
            "data_sha256",
            "cell_provenance",
            "native_px",
        ):
            if r_info.get(prov_k) is not None and fig_obj.get(prov_k) is None:
                fig_obj[prov_k] = r_info[prov_k]
        if r_info.get("caption") and not fig_obj.get("caption"):
            fig_obj["caption"] = r_info["caption"]
        if r_info.get("source_citation") and not fig_obj.get("source_citation"):
            fig_obj["source_citation"] = r_info["source_citation"]

    for s in compiled.get("slides") or []:
        if isinstance(s, dict) and isinstance(s.get("figure"), dict):
            _enrich_target_fig(s["figure"])
    for op in compiled.get("operations") or []:
        if not isinstance(op, dict):
            continue
        if isinstance(op.get("figure"), dict):
            _enrich_target_fig(op["figure"])
        if isinstance(op.get("slide"), dict) and isinstance(op["slide"].get("figure"), dict):
            _enrich_target_fig(op["slide"]["figure"])

    # Only failed figures that are actually referenced by an active slide/operation become blockers!
    referenced_failures: list[str] = []
    for fid in sorted(referenced_fids):
        r_info = resolved_map.get(fid)
        if isinstance(r_info, dict) and r_info.get("error"):
            referenced_failures.append(f"Figure '{fid}' generation failed: {r_info['error']}")

    return compiled, res["uncertainties"], referenced_failures


def _extract_slides_outline(pptx_path: Path, ev_slides: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    info = inspect_pptx(pptx_path)
    ev_by_num = {int(e["slide_number"]): e for e in (ev_slides or []) if isinstance(e, dict) and isinstance(e.get("slide_number"), int)}
    out: list[dict[str, Any]] = []
    for s in info["slides"]:
        sn = int(s["slide_number"])
        ev_e = ev_by_num.get(sn, {})
        out.append({
            "slide_number": sn,
            "slide_id": s["slide_id"],
            "role": ev_e.get("narrative_role") or ("title" if sn == 1 else "content"),
            "narrative_role": ev_e.get("narrative_role") or ("title" if sn == 1 else "content"),
            "layout_name": s["layout_name"],
            "title": s["title"],
            "claim": ev_e.get("claim") or s["title"],
            "bullets": s["bullets"],
            "bullet_count": len(s["bullets"]),
            "has_visual": bool(s["images"] or s["tables"] or s["charts"]),
            "image_count": len(s["images"]),
            "table_count": len(s["tables"]),
            "chart_count": len(s["charts"]),
            "speaking_seconds": ev_e.get("speaking_seconds"),
            "speaker_notes": s["speaker_notes"],
            "has_speaker_notes": bool(s["speaker_notes"]),
            "evidence_links": ev_e.get("evidence_links", []),
        })
    return out


def _remap_canonical_paths_to_out_dir(canonical: dict[str, Any], rev_dir: Path, out_dir: Path) -> dict[str, Any]:
    mapped = copy.deepcopy(canonical)
    rev_str = str(rev_dir.resolve())
    out_str = str(out_dir.resolve())

    def _swap(v: Any) -> Any:
        if isinstance(v, str) and v.startswith(rev_str):
            return out_str + v[len(rev_str) :]
        if isinstance(v, list):
            return [_swap(x) for x in v]
        if isinstance(v, dict):
            return {k: _swap(val) for k, val in v.items()}
        return v

    return _swap(mapped)


def _promote_revision_artifacts(rev_dir: Path, out_dir: Path) -> None:
    """Atomically promote staged revision files and clean previews into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for fname in (
        "presentation.pptx",
        "presentation.pdf",
        "diagnostic_preview.pdf",
        "slide_evidence_map.json",
        "render_manifest.json",
        "audit_report.json",
        "slide_diff_report.json",
        "slide_diff_report.md",
        "claim_ledger.json",
    ):
        src = rev_dir / fname
        dst = out_dir / fname
        if src.is_file():
            shutil.copy2(src, dst)

    rev_prev = rev_dir / "previews"
    out_prev = out_dir / "previews"
    if rev_prev.is_dir():
        out_prev.mkdir(parents=True, exist_ok=True)
        for old_png in list(out_prev.glob("slide_*.png")):
            old_png.unlink()
        for item in rev_prev.iterdir():
            if item.is_file():
                shutil.copy2(item, out_prev / item.name)
        # Rewrite `out_dir/render_manifest.json` paths from `rev_dir` to `out_dir`
        rm_out = out_dir / "render_manifest.json"
        if rm_out.is_file():
            rm_data = json.loads(rm_out.read_text(encoding="utf-8"))
            rm_mapped = _remap_canonical_paths_to_out_dir(rm_data, rev_dir, out_dir)
            atomic_write_json(rm_out, rm_mapped)


def _persist_run_manifest(work_dir: Path, out_dir: Path, manifest_payload: dict[str, Any]) -> Path:
    w_man = work_dir / "run_manifest.json"
    o_man = out_dir / ".run_manifest.json"
    atomic_write_json(w_man, manifest_payload)
    atomic_write_json(o_man, manifest_payload)
    return w_man


def run_prepare_workflow(
    case_json: Path | None,
    out_dir: Path,
    work_dir_override: Path | None = None,
    result_json: Path | None = None,
) -> dict[str, Any]:
    """Step 1 of 3-Action Workflow: freeze case context, init checkpoint, ingest all sources, emit `compact_inventory.json`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = _choose_work_dir(out_dir, work_dir_override)
    res_path = result_json or (out_dir / "result.json")

    spec = inspect_case_contract(case_json)
    init_checkpoint(spec, res_path)
    ctx_path = work_dir / "context.json"
    ctx_payload = dump_frozen_context(spec, ctx_path)

    rctx = spec["resolved_context"]
    all_inputs = _collect_all_discovered_inputs(rctx)
    bundle_path = work_dir / "source_bundle.json"
    compact_path = work_dir / "compact_inventory.json"
    fig_extract_dir = work_dir / "extracted_pdf_figures"

    if all_inputs:
        bundle = ingest_bundle(
            all_inputs,
            output_json=bundle_path,
            extract_figures_dir=fig_extract_dir,
            compact_inventory_out=compact_path,
        )
    else:
        bundle = {
            "status": "ok",
            "failed_input_count": 0,
            "source_inventory": [],
            "document_count": 0,
            "table_count": 0,
            "image_count": 0,
            "pptx_count": 0,
            "verbatim_fact_count": 0,
            "uncertainties": [],
        }
        atomic_write_json(bundle_path, bundle)
        atomic_write_json(compact_path, bundle)

    blockers: list[str] = []
    if spec["case_parse_error"]:
        blockers.append(f"case_parse_error: {spec['case_parse_error']}")
    for ce in spec["contract_schema_errors"]:
        blockers.append(f"contract_schema_error: {ce}")
    for rc in ctx_payload["role_conflicts"]:
        blockers.append(f"role_conflict: {rc}")
    if bundle.get("failed_input_count", 0) > 0:
        blockers.append(f"source_ingestion_failed: {bundle['failed_input_count']} file(s) failed extraction")

    prep_manifest = {
        "phase": "prepared",
        "updated_at": utc_now_iso(),
        "case_id": spec["case_id"],
        "case_json": str(case_json.resolve()) if (case_json and case_json.is_file()) else None,
        "work_dir": str(work_dir),
        "out_dir": str(out_dir.resolve()),
        "context_json": str(ctx_path),
        "source_bundle_json": str(bundle_path),
        "compact_inventory_json": str(compact_path),
        "mode": ctx_payload["mode"],
        "rebind_template_required": ctx_payload["rebind_template_required"],
        "template_pptx": ctx_payload["template_pptx"],
        "starting_deck_pptx": ctx_payload["starting_deck_pptx"],
        "frozen_constraints": ctx_payload["frozen_constraints"],
        "prepare_blockers": blockers,
    }
    _persist_run_manifest(work_dir, out_dir, prep_manifest)

    return {
        "status": "error" if blockers else "prepared",
        "case_id": spec["case_id"],
        "mode": ctx_payload["mode"],
        "rebind_template_required": ctx_payload["rebind_template_required"],
        "template_pptx": ctx_payload["template_pptx"],
        "starting_deck_pptx": ctx_payload["starting_deck_pptx"],
        "frozen_constraints": ctx_payload["frozen_constraints"],
        "context_json": str(ctx_path),
        "compact_inventory_json": str(compact_path),
        "source_bundle_json": str(bundle_path),
        "ingested_counts": {
            "documents": bundle.get("document_count", 0),
            "tables": bundle.get("table_count", 0),
            "images": bundle.get("image_count", 0),
            "pptx": bundle.get("pptx_count", 0),
            "verbatim_facts": bundle.get("verbatim_fact_count", 0),
        },
        "tools": ctx_payload["tools"],
        "blockers": blockers,
        "warnings": ctx_payload["warnings"],
    }


def _load_or_build_source_bundle(
    work_dir: Path,
    out_dir: Path,
    sources: list[Path] | None,
    source_bundle_override: Path | None,
    rctx: dict[str, Any] | None,
) -> tuple[Path | None, list[dict[str, Any]]]:
    if source_bundle_override and source_bundle_override.is_file():
        b = json.loads(source_bundle_override.read_text(encoding="utf-8"))
        return source_bundle_override.resolve(), list(b.get("uncertainties", []))
    if (work_dir / "source_bundle.json").is_file() and not sources:
        p = (work_dir / "source_bundle.json").resolve()
        b = json.loads(p.read_text(encoding="utf-8"))
        return p, list(b.get("uncertainties", []))
    if not sources and rctx is not None:
        auto_srcs = _collect_all_discovered_inputs(rctx)
        if auto_srcs:
            sources = auto_srcs
    if sources:
        sb_path = work_dir / "source_bundle.json"
        b_res = ingest_bundle(
            sources,
            sb_path,
            extract_figures_dir=work_dir / "extracted_pdf_figures",
            compact_inventory_out=work_dir / "compact_inventory.json",
        )
        return sb_path.resolve(), list(b_res.get("uncertainties", []))
    if (out_dir / "source_bundle.json").is_file():
        p = (out_dir / "source_bundle.json").resolve()
        b = json.loads(p.read_text(encoding="utf-8"))
        return p, list(b.get("uncertainties", []))
    return None, []


def run_build_workflow(
    spec_path: Path,
    out_dir: Path,
    sources: list[Path] | None = None,
    source_bundle_override: Path | None = None,
    template_pptx: Path | None = None,
    case_json: Path | None = None,
    result_json: Path | None = None,
    work_dir_override: Path | None = None,
    require_native_render: bool = False,
    claim_ledger_path: Path | None = None,
    skip_render: bool = False,
) -> dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = _choose_work_dir(out_dir, work_dir_override)
    orig_base_dir = spec_path.resolve().parent
    rev_id, rev_dir = _next_revision_dir(work_dir)

    prior_manifest: dict[str, Any] = {}
    if (work_dir / "run_manifest.json").is_file():
        try:
            prior_manifest = json.loads((work_dir / "run_manifest.json").read_text(encoding="utf-8"))
        except Exception:
            prior_manifest = {}
    last_coherent_rev = prior_manifest.get("last_coherent_revision")

    c_spec: dict[str, Any] | None = None
    rctx: dict[str, Any] | None = None
    fc: dict[str, Any] = {}
    search_roots: list[Path] = [orig_base_dir]
    if case_json is not None and (case_json.is_file() or str(case_json) not in {"/input/case.json", "\\input\\case.json"}):
        if case_json.is_file():
            search_roots.insert(0, case_json.parent)
        c_spec = inspect_case_contract(case_json)
        rctx = c_spec["resolved_context"]
        fc = rctx["frozen_constraints"]
        if template_pptx is None and rctx.get("template_pptx"):
            template_pptx = Path(str(rctx["template_pptx"]))

    source_bundle_path, bundle_uncertainties = _load_or_build_source_bundle(
        work_dir, out_dir, sources, source_bundle_override, rctx
    )
    known_sids = _known_source_ids_from_bundle(source_bundle_path)

    # Load author spec WITHOUT mutating it; bind ALL frozen constraints into derived `compiled_spec`
    author_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    compiled_spec = copy.deepcopy(author_spec)
    meta = compiled_spec.setdefault("meta", {})
    if c_spec is not None:
        compiled_spec["case_id"] = c_spec["case_id"]
    if fc.get("slide_count") is not None:
        meta["target_slide_count"] = int(fc["slide_count"])
    if fc.get("duration_minutes") is not None:
        meta["duration_minutes"] = float(fc["duration_minutes"])
    if fc.get("audience"):
        meta["audience"] = str(fc["audience"])
    if fc.get("language"):
        meta["language"] = str(fc["language"])

    # Load optional external `claim_ledger.json`
    active_claim_ledger: dict[str, Any] | None = None
    resolved_cl_path: Path | None = None
    for cl_cand in [claim_ledger_path, work_dir / "claim_ledger.json", orig_base_dir / "claim_ledger.json"]:
        if cl_cand and cl_cand.is_file():
            resolved_cl_path = cl_cand.resolve()
            active_claim_ledger = json.loads(resolved_cl_path.read_text(encoding="utf-8"))
            shutil.copy2(resolved_cl_path, rev_dir / "claim_ledger.json")
            break

    spec_val = validate_deck_spec(compiled_spec, enforce_exact_duration=(fc.get("duration_minutes") is not None))
    compiled_spec, fig_uncertainties, referenced_fig_failures = _normalize_and_resolve_all_figures(
        compiled_spec, orig_base_dir, rev_dir
    )
    resolved_spec_path = rev_dir / "resolved_deck_spec.json"
    atomic_write_json(resolved_spec_path, compiled_spec)

    staged_pptx = rev_dir / "presentation.pptx"
    staged_pdf = rev_dir / "presentation.pdf"
    staged_previews = rev_dir / "previews"
    staged_ev = rev_dir / "slide_evidence_map.json"
    staged_rman = rev_dir / "render_manifest.json"
    staged_audit = rev_dir / "audit_report.json"

    # Build verified editable PPTX in `rev_dir` FIRST (explicit `meta.template_pptx` honored inside `build_deck`)
    build_res = build_deck(
        resolved_spec_path,
        staged_pptx,
        template_pptx=template_pptx,
        evidence_map_out=staged_ev,
        base_dir_override=orig_base_dir,
        known_source_ids=known_sids or None,
    )
    if active_claim_ledger is not None:
        export_evidence_map(
            compiled_spec,
            staged_ev,
            slide_ids=[int(r["slide_id"]) for r in build_res["slides"]],
            pptx_sha256=build_res["pptx_sha256"],
            known_source_ids=known_sids or None,
            claim_ledger=active_claim_ledger,
        )

    ev_doc = json.loads(staged_ev.read_text(encoding="utf-8"))
    ev_slides = ev_doc.get("slides", [])
    slides_outline = _extract_slides_outline(staged_pptx, ev_slides)
    deck_title = slides_outline[0]["title"] if slides_outline else ""

    # Persist editable checkpoint BEFORE rendering so killing rendering mid-flight NEVER loses the editable deck!
    checkpoint_manifest = {
        "phase": "editable_checkpoint_saved",
        "updated_at": utc_now_iso(),
        "revision_id": rev_id,
        "last_coherent_revision": last_coherent_rev,
        "latest_editable_checkpoint_pptx": str(staged_pptx),
        "latest_editable_pptx_sha256": build_res["pptx_sha256"],
        "latest_evidence_map": str(staged_ev),
        "mode": "fresh_build",
        "frozen_constraints": fc,
    }
    if not last_coherent_rev:
        shutil.copy2(staged_pptx, out_dir / "presentation.pptx")
        shutil.copy2(staged_ev, out_dir / "slide_evidence_map.json")
        checkpoint_manifest["promoted_editable_pptx"] = str((out_dir / "presentation.pptx").resolve())
        if result_json is not None:
            early_can = {
                "revision_id": f"{rev_id}_editable_ckpt",
                "mode": "fresh_build",
                "status": "partial",
                "blockers": ["render_and_audit_pending"],
                "presentation_pptx": str((out_dir / "presentation.pptx").resolve()),
                "pptx_sha256": build_res["pptx_sha256"],
                "slide_evidence_map": str((out_dir / "slide_evidence_map.json").resolve()),
                "evidence_slides": ev_slides,
                "evidence_coverage_ratio": ev_doc.get("coverage_ratio", 0.0),
                "slide_count": build_res["slide_count"],
                "slides_outline": slides_outline,
                "deck_title": deck_title,
                "audience": meta.get("audience"),
                "duration_minutes": meta.get("duration_minutes"),
                "language": meta.get("language"),
                "summary_text": f"Saved verified {build_res['slide_count']}-slide editable PPTX checkpoint prior to preview export.",
            }
            checkpoint_manifest["canonical_run"] = early_can
            _persist_run_manifest(work_dir, out_dir, checkpoint_manifest)
            finalize_result(case_json, result_json, output_root=out_dir, canonical_run=early_can)
        else:
            _persist_run_manifest(work_dir, out_dir, checkpoint_manifest)
    else:
        _persist_run_manifest(work_dir, out_dir, checkpoint_manifest)

    if skip_render:
        return {
            "mode": "fresh_build",
            "status": "partial",
            "revision_id": rev_id,
            "editable_checkpoint_pptx": str(staged_pptx),
            "presentation_pptx": str((out_dir / "presentation.pptx").resolve() if not last_coherent_rev else staged_pptx),
            "slide_count": build_res["slide_count"],
        }

    # Stage 2: Render & Audit inside `rev_dir`
    render_res = render_deck_previews(
        staged_pptx, staged_pdf, staged_previews, manifest_out=staged_rman, search_roots=search_roots
    )
    target_n = meta.get("target_slide_count")
    exp_tpl = Path(build_res["template_used"]) if build_res["using_custom_template"] else None
    audit_res = audit_deck(
        pptx_path=staged_pptx,
        source_bundle_path=source_bundle_path,
        evidence_map_path=staged_ev,
        render_manifest_path=staged_rman,
        target_slide_count=int(target_n) if target_n is not None else None,
        expected_template_pptx=exp_tpl,
        claim_ledger_path=rev_dir / "claim_ledger.json" if (rev_dir / "claim_ledger.json").is_file() else None,
    )
    atomic_write_json(staged_audit, audit_res)

    # Compute authoritative blockers & uncertainties
    blockers: list[str] = []
    uncertainties = list(bundle_uncertainties) + list(fig_uncertainties)

    if c_spec and c_spec.get("case_parse_error"):
        blockers.append(f"case_parse_error: {c_spec['case_parse_error']}")
    for rf_err in referenced_fig_failures:
        blockers.append(rf_err)
        uncertainties.append({"issue_type": "referenced_figure_failed", "detail": rf_err})
    for m_err in build_res.get("missing_figures", []):
        blockers.append(f"missing_figure: {m_err}")
        uncertainties.append({"issue_type": "missing_figure_asset", "detail": m_err})
    for fit_e in build_res.get("fit_errors", []):
        blockers.append(f"fit_error(slide={fit_e.get('slide')}): {fit_e.get('detail')}")
        uncertainties.append({"issue_type": "template_fit_overflow", "detail": fit_e["detail"]})
    for v_iss in spec_val.get("issues", []):
        if v_iss["severity"] == "error":
            blockers.append(f"spec_{v_iss['check']}: {v_iss['detail']}")
            uncertainties.append({"issue_type": f"spec_{v_iss['check']}", "detail": v_iss["detail"]})
    if render_res.get("fallback_reason"):
        uncertainties.append({"issue_type": "preview_renderer_fallback", "detail": render_res["fallback_reason"]})
    for a_err in audit_res["errors"]:
        blockers.append(f"audit_{a_err['gate']}: {a_err['detail']}")
        uncertainties.append({"issue_type": f"audit_{a_err['gate']}", "detail": a_err["detail"]})

    soffice_crashed = bool(render_res.get("soffice_available")) and not bool(render_res.get("native_office_rendered"))
    if require_native_render and not bool(render_res.get("native_office_rendered")):
        blockers.append("native_office_render_required_but_unavailable")
    elif soffice_crashed:
        blockers.append(f"office_renderer_crashed: {render_res.get('fallback_reason')}")

    overall_ok = len(blockers) == 0
    src_list = [inv["path"] for inv in (json.loads(source_bundle_path.read_text(encoding="utf-8")).get("source_inventory", []) if source_bundle_path and source_bundle_path.is_file() else []) if inv.get("path")]

    staged_canonical = {
        "revision_id": rev_id,
        "mode": "fresh_build",
        "status": "success" if overall_ok else "partial",
        "blockers": blockers,
        "presentation_pptx": str(staged_pptx),
        "pptx_sha256": build_res["pptx_sha256"],
        "presentation_pdf": str(staged_pdf),
        "pdf_page_count": render_res["page_count"],
        "contact_sheet_png": render_res.get("contact_sheet_png"),
        "preview_pngs": render_res.get("png_paths", []),
        "slide_evidence_map": str(staged_ev),
        "evidence_slides": ev_slides,
        "evidence_coverage_ratio": audit_res["metrics"]["evidence_coverage_ratio"],
        "render_manifest": str(staged_rman),
        "audit_report_path": str(staged_audit),
        "audit_report": audit_res,
        "slide_count": build_res["slide_count"],
        "deck_title": deck_title,
        "audience": meta.get("audience"),
        "duration_minutes": meta.get("duration_minutes"),
        "language": meta.get("language"),
        "template_used": build_res["template_used"],
        "renderer_used": render_res["renderer_tier"],
        "renderer_tier": render_res["renderer_tier"],
        "render_fidelity": render_res["render_fidelity"],
        "native_office_render_verified": audit_res["native_office_render_verified"],
        "slides_outline": slides_outline,
        "sources": src_list,
        "uncertainty": uncertainties,
        "summary_text": f"Generated {build_res['slide_count']}-slide academic presentation ({render_res['render_fidelity']}).",
    }

    # Test projection & validation in `rev_dir` BEFORE overwriting `out_dir`!
    fin_res: dict[str, Any] | None = None
    promoted = True
    if result_json is not None:
        staged_fin = finalize_result(
            case_json,
            rev_dir / "result.json",
            output_root=rev_dir,
            canonical_run=staged_canonical,
            recovery_checkpoint_path=work_dir / "recovery_checkpoint.json",
        )
        if staged_fin["schema_errors"] and last_coherent_rev:
            # Keep `out_dir` artifacts AND `result.json` synchronized on `last_coherent_rev`!
            promoted = False
            fin_res = staged_fin
        else:
            _promote_revision_artifacts(rev_dir, out_dir)
            out_canonical = _remap_canonical_paths_to_out_dir(staged_canonical, rev_dir, out_dir)
            new_coherent_rev = rev_id if not staged_fin["schema_errors"] else last_coherent_rev
            final_manifest = {
                "phase": "completed",
                "updated_at": utc_now_iso(),
                "revision_id": rev_id,
                "last_coherent_revision": new_coherent_rev,
                "latest_editable_checkpoint_pptx": out_canonical["presentation_pptx"],
                "canonical_run": out_canonical,
            }
            _persist_run_manifest(work_dir, out_dir, final_manifest)
            fin_res = finalize_result(
                case_json,
                result_json,
                output_root=out_dir,
                canonical_run=out_canonical,
                recovery_checkpoint_path=work_dir / "recovery_checkpoint.json",
            )
    else:
        _promote_revision_artifacts(rev_dir, out_dir)
        out_canonical = _remap_canonical_paths_to_out_dir(staged_canonical, rev_dir, out_dir)
        _persist_run_manifest(
            work_dir,
            out_dir,
            {
                "phase": "completed",
                "updated_at": utc_now_iso(),
                "revision_id": rev_id,
                "last_coherent_revision": rev_id,
                "latest_editable_checkpoint_pptx": out_canonical["presentation_pptx"],
                "canonical_run": out_canonical,
            },
        )

    effective_can = _remap_canonical_paths_to_out_dir(staged_canonical, rev_dir, out_dir) if promoted else staged_canonical
    published_ok = overall_ok and (fin_res is None or (fin_res["status"] == "finalized" and not fin_res["schema_errors"]))

    return {
        "mode": "fresh_build",
        "revision_id": rev_id,
        "promoted_to_output": promoted,
        "status": "success" if published_ok else "partial",
        "finalize_status": fin_res["status"] if fin_res else "not_requested",
        "published_result_status": fin_res.get("published_status") if fin_res else None,
        "presentation_pptx": effective_can["presentation_pptx"],
        "presentation_pdf": effective_can["presentation_pdf"],
        "contact_sheet_png": effective_can["contact_sheet_png"],
        "preview_pngs": effective_can["preview_pngs"],
        "slide_evidence_map": effective_can["slide_evidence_map"],
        "render_manifest": effective_can["render_manifest"],
        "audit_report": effective_can["audit_report_path"],
        "slide_count": build_res["slide_count"],
        "template_used": build_res["template_used"],
        "renderer_tier": render_res["renderer_tier"],
        "render_fidelity": render_res["render_fidelity"],
        "native_office_rendered": render_res["native_office_rendered"],
        "native_office_render_verified": audit_res["native_office_render_verified"],
        "audit_passed": audit_res["passed"] and not build_res.get("missing_figures") and not build_res.get("fit_errors"),
        "audit_metrics": audit_res["metrics"],
        "active_blockers": fin_res["active_blockers"] if fin_res else blockers,
        "unresolved_required_fields": fin_res["unresolved_required_fields"] if fin_res else [],
        "schema_errors": fin_res["schema_errors"] if fin_res else [],
        "uncertainty_count": len(uncertainties),
        "uncertainty_sample": uncertainties[:8],
    }


def run_edit_workflow(
    input_pptx: Path,
    plan_path: Path,
    out_dir: Path,
    sources: list[Path] | None = None,
    source_bundle_override: Path | None = None,
    template_pptx: Path | None = None,
    output_pptx_override: Path | None = None,
    case_json: Path | None = None,
    result_json: Path | None = None,
    work_dir_override: Path | None = None,
    require_native_render: bool = False,
    claim_ledger_path: Path | None = None,
    skip_render: bool = False,
) -> dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = _choose_work_dir(out_dir, work_dir_override)
    orig_base_dir = plan_path.resolve().parent
    rev_id, rev_dir = _next_revision_dir(work_dir)

    prior_manifest: dict[str, Any] = {}
    if (work_dir / "run_manifest.json").is_file():
        try:
            prior_manifest = json.loads((work_dir / "run_manifest.json").read_text(encoding="utf-8"))
        except Exception:
            prior_manifest = {}
    last_coherent_rev = prior_manifest.get("last_coherent_revision")

    c_spec: dict[str, Any] | None = None
    rctx: dict[str, Any] | None = None
    fc: dict[str, Any] = {}
    search_roots: list[Path] = [orig_base_dir, input_pptx.resolve().parent]
    if case_json is not None and (case_json.is_file() or str(case_json) not in {"/input/case.json", "\\input\\case.json"}):
        if case_json.is_file():
            search_roots.insert(0, case_json.parent)
        c_spec = inspect_case_contract(case_json)
        rctx = c_spec["resolved_context"]
        fc = rctx["frozen_constraints"]
        if template_pptx is None and rctx.get("rebind_template_required") and rctx.get("template_pptx"):
            template_pptx = Path(str(rctx["template_pptx"]))

    source_bundle_path, bundle_uncertainties = _load_or_build_source_bundle(
        work_dir, out_dir, sources, source_bundle_override, rctx
    )

    # Guard against accidentally re-running an author plan on top of an already edited `/app/output/presentation.pptx`!
    effective_input_pptx = input_pptx.resolve()
    ledger_path = out_dir / "version_ledger.json"
    author_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if (
        effective_input_pptx == (out_dir / "presentation.pptx").resolve()
        and not author_plan.get("incremental_on_active")
        and ledger_path.is_file()
    ):
        l_data = json.loads(ledger_path.read_text(encoding="utf-8"))
        v0_rec = next((v for v in l_data.get("versions", []) if v.get("version") == "v0"), None)
        if v0_rec and Path(str(v0_rec["snapshot_pptx"])).is_file():
            effective_input_pptx = Path(str(v0_rec["snapshot_pptx"])).resolve()

    compiled_plan = copy.deepcopy(author_plan)
    if c_spec is not None:
        compiled_plan["case_id"] = c_spec["case_id"]
    if fc.get("slide_count") is not None:
        compiled_plan["target_slide_count"] = int(fc["slide_count"])
    if fc.get("duration_minutes") is not None:
        compiled_plan["duration_minutes"] = float(fc["duration_minutes"])
    if fc.get("audience"):
        compiled_plan["audience"] = str(fc["audience"])
    if fc.get("language"):
        compiled_plan["language"] = str(fc["language"])

    active_claim_ledger: dict[str, Any] | None = None
    for cl_cand in [claim_ledger_path, work_dir / "claim_ledger.json", orig_base_dir / "claim_ledger.json"]:
        if cl_cand and cl_cand.is_file():
            active_claim_ledger = json.loads(cl_cand.read_text(encoding="utf-8"))
            shutil.copy2(cl_cand, rev_dir / "claim_ledger.json")
            break

    compiled_plan, fig_uncertainties, referenced_fig_failures = _normalize_and_resolve_all_figures(
        compiled_plan, orig_base_dir, rev_dir
    )
    resolved_plan_path = rev_dir / "resolved_edit_plan.json"
    atomic_write_json(resolved_plan_path, compiled_plan)

    staged_pptx = rev_dir / "presentation.pptx"
    staged_pdf = rev_dir / "presentation.pdf"
    staged_previews = rev_dir / "previews"
    staged_ev = rev_dir / "slide_evidence_map.json"
    staged_rman = rev_dir / "render_manifest.json"
    staged_audit = rev_dir / "audit_report.json"

    edit_res = apply_edit_plan(
        input_pptx=effective_input_pptx,
        plan_path=resolved_plan_path,
        output_pptx=staged_pptx,
        ledger_path=ledger_path,
        diff_dir=rev_dir,
        base_dir_override=orig_base_dir,
        source_bundle_path=source_bundle_path,
        template_pptx=template_pptx,
        claim_ledger=active_claim_ledger,
    )

    ev_doc = json.loads(staged_ev.read_text(encoding="utf-8"))
    ev_slides = ev_doc.get("slides", [])
    slides_outline = _extract_slides_outline(staged_pptx, ev_slides)
    deck_title = slides_outline[0]["title"] if slides_outline else ""

    # Persist editable checkpoint BEFORE rendering!
    target_pptx_final = (output_pptx_override or (out_dir / "presentation.pptx")).resolve()
    checkpoint_manifest = {
        "phase": "editable_checkpoint_saved",
        "updated_at": utc_now_iso(),
        "revision_id": rev_id,
        "version": edit_res["version"],
        "last_coherent_revision": last_coherent_rev,
        "latest_editable_checkpoint_pptx": str(staged_pptx),
        "latest_editable_pptx_sha256": edit_res["pptx_sha256"],
        "latest_evidence_map": str(staged_ev),
        "mode": "surgical_edit",
        "frozen_constraints": fc,
    }
    if not last_coherent_rev:
        shutil.copy2(staged_pptx, target_pptx_final)
        shutil.copy2(staged_ev, out_dir / "slide_evidence_map.json")
        shutil.copy2(rev_dir / "slide_diff_report.json", out_dir / "slide_diff_report.json")
        shutil.copy2(rev_dir / "slide_diff_report.md", out_dir / "slide_diff_report.md")
        if result_json is not None:
            early_can = {
                "revision_id": f"{rev_id}_editable_ckpt",
                "mode": "surgical_edit",
                "active_version": edit_res["version"],
                "status": "partial",
                "blockers": ["render_and_audit_pending"],
                "presentation_pptx": str(target_pptx_final),
                "pptx_sha256": edit_res["pptx_sha256"],
                "slide_evidence_map": str((out_dir / "slide_evidence_map.json").resolve()),
                "evidence_slides": ev_slides,
                "evidence_coverage_ratio": edit_res["evidence_coverage_ratio"],
                "slide_diff_report_json": str((out_dir / "slide_diff_report.json").resolve()),
                "slide_diff_report_md": str((out_dir / "slide_diff_report.md").resolve()),
                "diff_summary": edit_res["diff_summary"],
                "version_ledger_json": edit_res["version_ledger_json"],
                "slide_count": edit_res["slide_count_after"],
                "slides_outline": slides_outline,
                "deck_title": deck_title,
                "audience": compiled_plan.get("audience"),
                "duration_minutes": compiled_plan.get("duration_minutes"),
                "language": compiled_plan.get("language"),
                "summary_text": f"Saved verified edited PPTX checkpoint ({edit_res['version']}, {edit_res['slide_count_after']} slides).",
            }
            checkpoint_manifest["canonical_run"] = early_can
            _persist_run_manifest(work_dir, out_dir, checkpoint_manifest)
            finalize_result(case_json, result_json, output_root=out_dir, canonical_run=early_can)
        else:
            _persist_run_manifest(work_dir, out_dir, checkpoint_manifest)
    else:
        _persist_run_manifest(work_dir, out_dir, checkpoint_manifest)

    if skip_render:
        return {
            "mode": "surgical_edit",
            "status": "partial",
            "revision_id": rev_id,
            "version": edit_res["version"],
            "editable_checkpoint_pptx": str(staged_pptx),
            "slide_count_after": edit_res["slide_count_after"],
        }

    render_res = render_deck_previews(
        staged_pptx, staged_pdf, staged_previews, manifest_out=staged_rman, search_roots=search_roots
    )

    diff_data = json.loads((rev_dir / "slide_diff_report.json").read_text(encoding="utf-8"))
    modified_or_added_sids = {int(m["slide_id"]) for m in diff_data.get("slides_modified", [])} | {
        int(a["slide_id"]) for a in diff_data.get("slides_added", [])
    }

    target_n = compiled_plan.get("target_slide_count")
    exp_tpl = (
        Path(edit_res["rebound_to_template"])
        if edit_res.get("rebound_to_template")
        else (None if edit_res.get("incomplete_rebinding_error") else effective_input_pptx)
    )
    audit_res = audit_deck(
        pptx_path=staged_pptx,
        source_bundle_path=source_bundle_path,
        evidence_map_path=staged_ev,
        render_manifest_path=staged_rman,
        target_slide_count=int(target_n) if target_n is not None else None,
        expected_template_pptx=exp_tpl,
        claim_ledger_path=rev_dir / "claim_ledger.json" if (rev_dir / "claim_ledger.json").is_file() else None,
        modified_slide_ids=modified_or_added_sids,
    )
    atomic_write_json(staged_audit, audit_res)

    pacing_issues = validate_edit_plan_pacing(compiled_plan, edit_res["slide_count_after"])
    blockers: list[str] = []
    uncertainties = list(bundle_uncertainties) + list(fig_uncertainties)

    if c_spec and c_spec.get("case_parse_error"):
        blockers.append(f"case_parse_error: {c_spec['case_parse_error']}")
    if edit_res.get("incomplete_rebinding_error"):
        blockers.append(f"incomplete_template_rebinding: {edit_res['incomplete_rebinding_error']}")
        uncertainties.append({"issue_type": "incomplete_template_rebinding", "detail": edit_res["incomplete_rebinding_error"]})
    for rf_err in referenced_fig_failures:
        blockers.append(rf_err)
        uncertainties.append({"issue_type": "referenced_figure_failed", "detail": rf_err})
    for m_err in edit_res.get("missing_figures", []):
        blockers.append(f"missing_figure: {m_err}")
        uncertainties.append({"issue_type": "missing_figure_asset", "detail": m_err})
    for fit_e in edit_res.get("fit_errors", []):
        blockers.append(f"fit_error(slide={fit_e.get('slide')}): {fit_e.get('detail')}")
        uncertainties.append({"issue_type": "template_fit_overflow", "detail": fit_e["detail"]})
    for p_iss in pacing_issues:
        blockers.append(f"edit_pacing_{p_iss['check']}: {p_iss['detail']}")
        uncertainties.append({"issue_type": f"edit_pacing_{p_iss['check']}", "detail": p_iss["detail"]})
    if render_res.get("fallback_reason"):
        uncertainties.append({"issue_type": "preview_renderer_fallback", "detail": render_res["fallback_reason"]})
    for a_err in audit_res["errors"]:
        blockers.append(f"audit_{a_err['gate']}: {a_err['detail']}")
        uncertainties.append({"issue_type": f"audit_{a_err['gate']}", "detail": a_err["detail"]})

    soffice_crashed = bool(render_res.get("soffice_available")) and not bool(render_res.get("native_office_rendered"))
    if require_native_render and not bool(render_res.get("native_office_rendered")):
        blockers.append("native_office_render_required_but_unavailable")
    elif soffice_crashed:
        blockers.append(f"office_renderer_crashed: {render_res.get('fallback_reason')}")

    overall_ok = len(blockers) == 0
    src_list = [str(effective_input_pptx)] + [
        inv["path"]
        for inv in (json.loads(source_bundle_path.read_text(encoding="utf-8")).get("source_inventory", []) if source_bundle_path and source_bundle_path.is_file() else [])
        if inv.get("path") and inv["path"] != str(effective_input_pptx)
    ]

    staged_canonical = {
        "revision_id": rev_id,
        "mode": "surgical_edit",
        "active_version": edit_res["version"],
        "status": "success" if overall_ok else "partial",
        "blockers": blockers,
        "presentation_pptx": str(staged_pptx),
        "pptx_sha256": edit_res["pptx_sha256"],
        "presentation_pdf": str(staged_pdf),
        "pdf_page_count": render_res["page_count"],
        "contact_sheet_png": render_res.get("contact_sheet_png"),
        "preview_pngs": render_res.get("png_paths", []),
        "slide_evidence_map": str(staged_ev),
        "evidence_slides": ev_slides,
        "evidence_coverage_ratio": audit_res["metrics"]["evidence_coverage_ratio"],
        "slide_diff_report_json": str((rev_dir / "slide_diff_report.json").resolve()),
        "slide_diff_report_md": str((rev_dir / "slide_diff_report.md").resolve()),
        "diff_summary": edit_res["diff_summary"],
        "version_ledger_json": edit_res["version_ledger_json"],
        "render_manifest": str(staged_rman),
        "audit_report_path": str(staged_audit),
        "audit_report": audit_res,
        "slide_count": edit_res["slide_count_after"],
        "deck_title": deck_title,
        "audience": compiled_plan.get("audience"),
        "duration_minutes": compiled_plan.get("duration_minutes"),
        "language": compiled_plan.get("language"),
        "template_used": edit_res.get("rebound_to_template") or str(effective_input_pptx),
        "renderer_used": render_res["renderer_tier"],
        "renderer_tier": render_res["renderer_tier"],
        "render_fidelity": render_res["render_fidelity"],
        "native_office_render_verified": audit_res["native_office_render_verified"],
        "slides_outline": slides_outline,
        "sources": src_list,
        "uncertainty": uncertainties,
        "summary_text": f"Edited academic presentation to {edit_res['slide_count_after']} slides (version {edit_res['version']}).",
    }

    fin_res: dict[str, Any] | None = None
    promoted = True
    if result_json is not None:
        staged_fin = finalize_result(
            case_json,
            rev_dir / "result.json",
            output_root=rev_dir,
            canonical_run=staged_canonical,
            recovery_checkpoint_path=work_dir / "recovery_checkpoint.json",
        )
        if staged_fin["schema_errors"] and last_coherent_rev:
            promoted = False
            fin_res = staged_fin
        else:
            _promote_revision_artifacts(rev_dir, out_dir)
            if output_pptx_override is not None and output_pptx_override.resolve() != (out_dir / "presentation.pptx").resolve():
                shutil.copy2(staged_pptx, output_pptx_override)
            out_canonical = _remap_canonical_paths_to_out_dir(staged_canonical, rev_dir, out_dir)
            if output_pptx_override is not None:
                out_canonical["presentation_pptx"] = str(output_pptx_override.resolve())
            new_coherent_rev = rev_id if not staged_fin["schema_errors"] else last_coherent_rev
            final_manifest = {
                "phase": "completed",
                "updated_at": utc_now_iso(),
                "revision_id": rev_id,
                "version": edit_res["version"],
                "last_coherent_revision": new_coherent_rev,
                "latest_editable_checkpoint_pptx": out_canonical["presentation_pptx"],
                "canonical_run": out_canonical,
            }
            _persist_run_manifest(work_dir, out_dir, final_manifest)
            fin_res = finalize_result(
                case_json,
                result_json,
                output_root=out_dir,
                canonical_run=out_canonical,
                recovery_checkpoint_path=work_dir / "recovery_checkpoint.json",
            )
    else:
        _promote_revision_artifacts(rev_dir, out_dir)
        if output_pptx_override is not None and output_pptx_override.resolve() != (out_dir / "presentation.pptx").resolve():
            shutil.copy2(staged_pptx, output_pptx_override)
        out_canonical = _remap_canonical_paths_to_out_dir(staged_canonical, rev_dir, out_dir)
        if output_pptx_override is not None:
            out_canonical["presentation_pptx"] = str(output_pptx_override.resolve())
        _persist_run_manifest(
            work_dir,
            out_dir,
            {
                "phase": "completed",
                "updated_at": utc_now_iso(),
                "revision_id": rev_id,
                "version": edit_res["version"],
                "last_coherent_revision": rev_id,
                "latest_editable_checkpoint_pptx": out_canonical["presentation_pptx"],
                "canonical_run": out_canonical,
            },
        )

    effective_can = _remap_canonical_paths_to_out_dir(staged_canonical, rev_dir, out_dir) if promoted else staged_canonical
    published_ok = overall_ok and (fin_res is None or (fin_res["status"] == "finalized" and not fin_res["schema_errors"]))

    return {
        "mode": "surgical_edit",
        "revision_id": rev_id,
        "promoted_to_output": promoted,
        "status": "success" if published_ok else "partial",
        "finalize_status": fin_res["status"] if fin_res else "not_requested",
        "published_result_status": fin_res.get("published_status") if fin_res else None,
        "version": edit_res["version"],
        "parent_version": edit_res["parent_version"],
        "rebound_to_template": edit_res.get("rebound_to_template"),
        "presentation_pptx": effective_can["presentation_pptx"],
        "presentation_pdf": effective_can["presentation_pdf"],
        "contact_sheet_png": effective_can["contact_sheet_png"],
        "preview_pngs": effective_can["preview_pngs"],
        "slide_evidence_map": effective_can["slide_evidence_map"],
        "slide_diff_report_json": effective_can["slide_diff_report_json"],
        "slide_diff_report_md": effective_can["slide_diff_report_md"],
        "version_ledger_json": edit_res["version_ledger_json"],
        "audit_report": effective_can["audit_report_path"],
        "slide_count_before": edit_res["slide_count_before"],
        "slide_count_after": edit_res["slide_count_after"],
        "master_integrity": edit_res["master_integrity"],
        "target_template_conformance": edit_res["target_template_conformance"],
        "diff_summary": edit_res["diff_summary"],
        "renderer_tier": render_res["renderer_tier"],
        "render_fidelity": render_res["render_fidelity"],
        "native_office_rendered": render_res["native_office_rendered"],
        "native_office_render_verified": audit_res["native_office_render_verified"],
        "audit_passed": audit_res["passed"] and not edit_res.get("missing_figures") and not edit_res.get("fit_errors"),
        "audit_metrics": audit_res["metrics"],
        "active_blockers": fin_res["active_blockers"] if fin_res else blockers,
        "unresolved_required_fields": fin_res["unresolved_required_fields"] if fin_res else [],
        "schema_errors": fin_res["schema_errors"] if fin_res else [],
        "uncertainty_count": len(uncertainties),
        "uncertainty_sample": uncertainties[:8],
    }


def run_unified_workflow(
    plan_or_spec_path: Path,
    out_dir: Path,
    case_json: Path | None = None,
    result_json: Path | None = None,
    work_dir_override: Path | None = None,
    input_pptx_override: Path | None = None,
    template_override: Path | None = None,
    claim_ledger_path: Path | None = None,
    require_native_render: bool = False,
    skip_render: bool = False,
) -> dict[str, Any]:
    """Step 2 of 3-Action Workflow: execute one unified author file (`build` or `edit`) automatically from frozen context."""
    out_dir = out_dir.resolve()
    work_dir = _choose_work_dir(out_dir, work_dir_override)
    res_path = result_json or (out_dir / "result.json")

    author_doc = json.loads(plan_or_spec_path.read_text(encoding="utf-8"))
    c_spec = inspect_case_contract(case_json) if case_json is not None else None
    rctx = c_spec["resolved_context"] if c_spec is not None else {}

    is_edit = (
        isinstance(author_doc.get("operations"), list)
        or str(author_doc.get("mode", "")).lower() in {"edit", "surgical_edit"}
        or (
            not isinstance(author_doc.get("slides"), list)
            and bool(input_pptx_override or rctx.get("starting_deck_pptx"))
        )
    )

    if is_edit:
        start_pptx = input_pptx_override
        if start_pptx is None and author_doc.get("starting_deck_pptx"):
            p = Path(str(author_doc["starting_deck_pptx"]))
            start_pptx = p if p.is_absolute() else (plan_or_spec_path.parent / p).resolve()
        if start_pptx is None and rctx.get("starting_deck_pptx"):
            start_pptx = Path(str(rctx["starting_deck_pptx"]))
        if start_pptx is None or not start_pptx.is_file():
            raise FileNotFoundError("Edit plan requires a valid starting_deck_pptx (from case.json, context.json, or --input-pptx).")
        return run_edit_workflow(
            input_pptx=start_pptx,
            plan_path=plan_or_spec_path,
            out_dir=out_dir,
            template_pptx=template_override,
            case_json=case_json,
            result_json=res_path,
            work_dir_override=work_dir,
            require_native_render=require_native_render,
            claim_ledger_path=claim_ledger_path,
            skip_render=skip_render,
        )

    return run_build_workflow(
        spec_path=plan_or_spec_path,
        out_dir=out_dir,
        template_pptx=template_override,
        case_json=case_json,
        result_json=res_path,
        work_dir_override=work_dir,
        require_native_render=require_native_render,
        claim_ledger_path=claim_ledger_path,
        skip_render=skip_render,
    )


def run_rollback_workflow(
    ledger_path: Path,
    target_version: str,
    output_pptx: Path,
    case_json: Path | None = None,
    result_json: Path | None = None,
    work_dir_override: Path | None = None,
    require_native_render: bool = False,
) -> dict[str, Any]:
    """Synchronized rollback restoring `.pptx`, evidence/diff (removing stale artifacts), previews, audit & `result.json`."""
    out_dir = output_pptx.resolve().parent
    work_dir = _choose_work_dir(out_dir, work_dir_override)

    rb = rollback_to_version(ledger_path, target_version, output_pptx, sync_diff_dir=out_dir)

    frozen_target_slides: int | None = rb.get("target_slide_count")
    exp_tpl: Path | None = Path(str(rb["expected_template_pptx"])) if rb.get("expected_template_pptx") else None
    search_roots: list[Path] = [out_dir]
    if case_json and case_json.is_file():
        search_roots.insert(0, case_json.parent)
        c_spec = inspect_case_contract(case_json)
        fc = c_spec["resolved_context"]["frozen_constraints"]
        if fc.get("slide_count") is not None:
            frozen_target_slides = int(fc["slide_count"])
        if exp_tpl is None and c_spec["resolved_context"].get("rebind_template_required") and c_spec["resolved_context"].get("template_pptx"):
            exp_tpl = Path(str(c_spec["resolved_context"]["template_pptx"]))

    # Locate `source_bundle.json` across version entry, `/app/work`, and `out_dir`
    sb_path: Path | None = None
    for sb_cand in [
        Path(str(rb["source_bundle_json"])) if rb.get("source_bundle_json") else None,
        work_dir / "source_bundle.json",
        Path("/app/work/source_bundle.json"),
        Path("/app/work/ppt_pipeline/source_bundle.json"),
        out_dir / "source_bundle.json",
    ]:
        if sb_cand is not None and sb_cand.is_file():
            sb_path = sb_cand.resolve()
            break

    render_manifest_path = out_dir / "render_manifest.json"
    render_res = render_deck_previews(
        pptx_path=output_pptx,
        output_pdf=out_dir / "presentation.pdf",
        previews_dir=out_dir / "previews",
        manifest_out=render_manifest_path,
        search_roots=search_roots,
    )

    ev_path = out_dir / "slide_evidence_map.json"
    has_ev = ev_path.is_file()
    audit_res = audit_deck(
        pptx_path=output_pptx,
        source_bundle_path=sb_path,
        evidence_map_path=ev_path,  # Pass expected ev_path even if absent so rolled-back v0 without evidence map is audited honestly!
        render_manifest_path=render_manifest_path,
        target_slide_count=frozen_target_slides,
        expected_template_pptx=exp_tpl if (exp_tpl and exp_tpl.is_file()) else None,
    )
    audit_report_path = out_dir / "audit_report.json"
    atomic_write_json(audit_report_path, audit_res)

    blockers: list[str] = [f"audit_{e['gate']}: {e['detail']}" for e in audit_res["errors"]]
    if require_native_render and not render_res.get("native_office_rendered"):
        blockers.append("native_office_render_required_but_unavailable")

    ev_slides = json.loads(ev_path.read_text(encoding="utf-8")).get("slides", []) if has_ev else []
    diff_json_p = out_dir / "slide_diff_report.json"
    diff_md_p = out_dir / "slide_diff_report.md"

    rb_canonical = {
        "revision_id": f"rollback_{target_version}_{rb['verified_sha256'][:10]}",
        "mode": "surgical_edit",
        "active_version": target_version,
        "status": "success" if not blockers else "partial",
        "blockers": blockers,
        "presentation_pptx": str(output_pptx.resolve()),
        "pptx_sha256": rb["verified_sha256"],
        "presentation_pdf": render_res["pdf_path"],
        "pdf_page_count": render_res["page_count"],
        "preview_pngs": render_res["png_paths"],
        "contact_sheet_png": render_res["contact_sheet_png"],
        "slide_evidence_map": str(ev_path.resolve()) if has_ev else None,
        "evidence_slides": ev_slides,
        "evidence_coverage_ratio": audit_res["metrics"]["evidence_coverage_ratio"],
        "slide_diff_report_json": str(diff_json_p.resolve()) if diff_json_p.is_file() else None,
        "slide_diff_report_md": str(diff_md_p.resolve()) if diff_md_p.is_file() else None,
        "version_ledger_json": str(ledger_path.resolve()),
        "audit_report_path": str(audit_report_path.resolve()),
        "audit_report": audit_res,
        "slide_count": rb["slide_count"],
        "renderer_used": render_res["renderer_tier"],
        "native_office_render_verified": audit_res["native_office_render_verified"],
        "slides_outline": _extract_slides_outline(output_pptx, ev_slides),
        "uncertainty": [{"issue_type": "rollback_blocker", "detail": b} for b in blockers],
        "summary_text": f"Rolled back presentation to {target_version} ({rb['slide_count']} slides).",
    }
    _persist_run_manifest(
        work_dir,
        out_dir,
        {
            "phase": "rolled_back",
            "updated_at": utc_now_iso(),
            "revision_id": rb_canonical["revision_id"],
            "active_version": target_version,
            "last_coherent_revision": rb_canonical["revision_id"],
            "canonical_run": rb_canonical,
        },
    )

    rb["re_rendered_pdf"] = render_res["pdf_path"]
    rb["re_rendered_page_count"] = render_res["page_count"]
    rb["audit_passed"] = len(blockers) == 0
    rb["active_blockers"] = blockers
    if result_json is not None:
        fin_res = finalize_result(
            case_json,
            result_json,
            output_root=out_dir,
            canonical_run=rb_canonical,
            recovery_checkpoint_path=work_dir / "recovery_checkpoint.json",
        )
        rb["finalize_status"] = fin_res["status"]
        rb["published_result_status"] = fin_res.get("published_status")
    return rb


def main() -> int:
    ap = argparse.ArgumentParser(description="End-to-End Academic PPT Pipeline Orchestrator v4.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_prep.add_argument("--out-dir", type=Path, required=True)
    p_prep.add_argument("--work-dir", type=Path, default=None)
    p_prep.add_argument("--result", type=Path, default=None)

    p_run = sub.add_parser("run")
    p_run.add_argument("--plan", "--spec", dest="plan", type=Path, required=True)
    p_run.add_argument("--out-dir", type=Path, required=True)
    p_run.add_argument("--work-dir", type=Path, default=None)
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--result", type=Path, default=None)
    p_run.add_argument("--input-pptx", type=Path, default=None)
    p_run.add_argument("--template", type=Path, default=None)
    p_run.add_argument("--claim-ledger", type=Path, default=None)
    p_run.add_argument("--require-native-render", action="store_true")
    p_run.add_argument("--skip-render", action="store_true")

    p_b = sub.add_parser("build")
    p_b.add_argument("--spec", type=Path, required=True)
    p_b.add_argument("--out-dir", type=Path, required=True)
    p_b.add_argument("--work-dir", type=Path, default=None)
    p_b.add_argument("--sources", type=Path, nargs="*", default=None)
    p_b.add_argument("--source-bundle", type=Path, default=None)
    p_b.add_argument("--template", type=Path, default=None)
    p_b.add_argument("--claim-ledger", type=Path, default=None)
    p_b.add_argument("--case", type=Path, default=None)
    p_b.add_argument("--result", type=Path, default=None)
    p_b.add_argument("--require-native-render", action="store_true")
    p_b.add_argument("--skip-render", action="store_true")

    p_e = sub.add_parser("edit")
    p_e.add_argument("--input-pptx", type=Path, required=True)
    p_e.add_argument("--plan", type=Path, required=True)
    p_e.add_argument("--out-dir", type=Path, required=True)
    p_e.add_argument("--work-dir", type=Path, default=None)
    p_e.add_argument("--sources", type=Path, nargs="*", default=None)
    p_e.add_argument("--source-bundle", type=Path, default=None)
    p_e.add_argument("--template", type=Path, default=None, help="Optional target template .pptx to rebind onto")
    p_e.add_argument("--claim-ledger", type=Path, default=None)
    p_e.add_argument("--case", type=Path, default=None)
    p_e.add_argument("--result", type=Path, default=None)
    p_e.add_argument("--require-native-render", action="store_true")
    p_e.add_argument("--skip-render", action="store_true")

    p_r = sub.add_parser("rollback")
    p_r.add_argument("--ledger", type=Path, required=True)
    p_r.add_argument("--to-version", required=True)
    p_r.add_argument("--output-pptx", type=Path, required=True)
    p_r.add_argument("--work-dir", type=Path, default=None)
    p_r.add_argument("--case", type=Path, default=None)
    p_r.add_argument("--result", type=Path, default=None)
    p_r.add_argument("--require-native-render", action="store_true")

    args = ap.parse_args()
    if args.cmd == "prepare":
        res = run_prepare_workflow(args.case, args.out_dir, args.work_dir, args.result)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] == "prepared" else 1

    if args.cmd == "run":
        res = run_unified_workflow(
            plan_or_spec_path=args.plan,
            out_dir=args.out_dir,
            case_json=args.case,
            result_json=args.result,
            work_dir_override=args.work_dir,
            input_pptx_override=args.input_pptx,
            template_override=args.template,
            claim_ledger_path=args.claim_ledger,
            require_native_render=args.require_native_render,
            skip_render=args.skip_render,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] == "success" else 1

    if args.cmd == "build":
        res = run_build_workflow(
            args.spec,
            args.out_dir,
            args.sources,
            args.source_bundle,
            args.template,
            args.case,
            args.result,
            args.work_dir,
            args.require_native_render,
            claim_ledger_path=args.claim_ledger,
            skip_render=args.skip_render,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] == "success" else 1

    if args.cmd == "edit":
        res = run_edit_workflow(
            args.input_pptx,
            args.plan,
            args.out_dir,
            args.sources,
            args.source_bundle,
            args.template,
            None,
            args.case,
            args.result,
            args.work_dir,
            args.require_native_render,
            claim_ledger_path=args.claim_ledger,
            skip_render=args.skip_render,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] == "success" else 1

    if args.cmd == "rollback":
        res = run_rollback_workflow(
            args.ledger,
            args.to_version,
            args.output_pptx,
            args.case,
            args.result,
            work_dir_override=args.work_dir,
            require_native_render=args.require_native_render,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("audit_passed", False) else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
