#!/usr/bin/env python3
"""Streamlined 3-Step Unified CLI Toolkit for G01 Scientific Series Figure Unification (`sci-figure-series-unifier` v3).

Normal 3-Step DeepSeek Harness Workflow:
1. `inspect`: Immediate (<30ms) `result.json` checkpoint, pre-mutation source evidence freeze, input
   contact sheet (`/app/work/contact_sheet_inputs.png`), lean `series_plan.json` (no base64 bloat),
   and compact discovery report with ordered stages, actionable JSON-pointer issues, and selected image route.
   Preserves reviewed plan edits on re-run unless `--reset` is passed.
2. `validate-plan`: Applies small ID-keyed or JSON-pointer patches (`--patch`), enforces explicit edges
   or `auto_chain: true`, checks per-node/figure asset bindings and path collisions with JSON pointers,
   and optionally imports Harness-native image tool candidates (`--import-image-candidates`).
3. `build`: Single-invocation production pipeline performing declared image-gen/edit jobs (shared wall-clock
   budget, attempt cap, SHA-256 cache, fresh-byte & protected-region verification), SVG/raster composition,
   capable-backend-first PNG rendering, staged atomic publication, publication contact sheet, independent
   source-vs-output 4D audit, and recursive typed contract projection onto `result.json` (plus fast
   `--contract-only` repair without re-rendering!).
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

from contract_guard import (
    atomic_write_json,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    project_deliverables_to_contract,
)
from series_consistency_auditor import audit_series
from style_and_asset_extractor import discover_and_extract, validate_and_patch_plan
from svg_series_unifier import execute_series_build, render_series_contact_sheet, render_svg_to_png


def _auto_populate_contract_patch(
    spec: dict[str, Any],
    build_summary: dict[str, Any],
    audit_report: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_map: dict[str, Any],
    output_dir: Path,
) -> dict[str, Any]:
    """Backward-compatible wrapper returning projected contract patch with `_populated_pointers` embedded."""
    patch, populated, _ = project_deliverables_to_contract(
        spec, build_summary, audit_report, style_cfg, asset_map, output_dir
    )
    patch["_populated_pointers"] = sorted(populated)
    return patch


def _collect_blocker_codes(audit_report: dict[str, Any], fin_status: dict[str, Any] | None) -> list[str]:
    codes: list[str] = []
    dims = audit_report.get("dimensions") or {}
    aa = dims.get("asset_accuracy") or {}
    if not aa.get("passed", True):
        if aa.get("symbol_hash_mismatches"):
            codes.append("CANONICAL_ARTWORK_CHANGED")
        if aa.get("asset_count_mismatches"):
            codes.append("ASSET_COUNT_MISMATCH")
        if aa.get("per_node_asset_mismatches"):
            codes.append("PER_NODE_ASSET_SWAP_OR_MISMATCH")
        if aa.get("hidden_or_off_canvas_instances"):
            codes.append("HIDDEN_OR_OFF_CANVAS_ICON")
        if aa.get("prohibited_asset_violations"):
            codes.append("PROHIBITED_ZERO_COUNT_VIOLATION")
        if aa.get("unbound_required_assets"):
            codes.append("UNBOUND_OR_UNKNOWN_ASSET")
        if aa.get("dangling_symbol_refs"):
            codes.append("DANGLING_SVG_REF")
    su = dims.get("style_uniformity") or {}
    if not su.get("passed", True):
        if su.get("font_drift"):
            codes.append("FONT_DRIFT")
        if su.get("palette_drift"):
            codes.append("PALETTE_OR_TEXT_STROKE_DRIFT")
        if su.get("stroke_drift"):
            codes.append("STROKE_WIDTH_DRIFT")
    cp = dims.get("content_preservation") or {}
    if not cp.get("passed", True):
        if cp.get("missing_labels"):
            codes.append("MISSING_LABEL_OR_MULTIPLICITY_DEFICIT")
        if cp.get("orientation_mismatches"):
            codes.append("LAYOUT_ORIENTATION_MISMATCH")
        if cp.get("node_count_mismatches"):
            codes.append("NODE_COUNT_MISMATCH")
        if cp.get("unresolved_edges") or cp.get("edge_direction_mismatches"):
            codes.append("EDGE_CONNECTIVITY_OR_DIRECTION_MISMATCH")
        if cp.get("protected_layer_violations"):
            codes.append("PROTECTED_SCIENTIFIC_LAYER_MUTATED")
    dc = dims.get("deliverable_completeness") or {}
    if not dc.get("passed", True):
        codes.append("DELIVERABLE_OR_PREVIEW_INCOMPLETE")
    if fin_status and fin_status.get("validation_errors"):
        if fin_status.get("unresolved_required_fields"):
            codes.append("CONTRACT_UNRESOLVED_REQUIRED_FIELDS")
        if fin_status.get("missing_artifacts"):
            codes.append("CONTRACT_MISSING_REFERENCED_ARTIFACTS")
        if fin_status.get("status") == "patch_rejected":
            codes.append("CONTRACT_MALFORMED_PATCH_REJECTED")
        elif "CONTRACT_UNRESOLVED_REQUIRED_FIELDS" not in codes and "CONTRACT_MISSING_REFERENCED_ARTIFACTS" not in codes:
            codes.append("CONTRACT_SCHEMA_VALIDATION_ERROR")
    return codes


def cmd_inspect(args: argparse.Namespace) -> int:
    result_path = args.output / "result.json"
    if args.case and args.case.is_file() and (not result_path.is_file() or getattr(args, "reset", False)):
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, result_path, note="Immediate partial checkpoint during series inspect.")
    res = discover_and_extract(
        args.case,
        args.work,
        args.output,
        args.input_dir,
        publish_configs_to_output=False,
        reset=bool(getattr(args, "reset", False)),
    )
    rep = dict(res["discovery_report"])
    # Render compact input contact sheet for multimodal visual overview
    cs = render_series_contact_sheet(
        [
            {
                "figure_id": f["figure_id"],
                "action": f["action"],
                "source_svg": f.get("source_svg"),
                "source_raster": f.get("source_raster"),
            }
            for f in res["series_plan"].get("figures", [])
            if f.get("source_svg") or f.get("source_raster")
        ],
        args.work / "contact_sheet_inputs.png",
    )
    rep["input_contact_sheet"] = cs["path"] if cs else None
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


def cmd_validate_plan(args: argparse.Namespace) -> int:
    work_dir = args.plan.parent
    if args.import_image_candidates and args.import_image_candidates.is_file():
        raw_cands = json.loads(args.import_image_candidates.read_text(encoding="utf-8-sig"))
        if not isinstance(raw_cands, dict) or not isinstance(raw_cands.get("candidates"), list):
            print(json.dumps({"valid": False, "errors": [{"pointer": "/candidates", "code": "invalid_candidates_manifest", "detail": "Expected {'candidates': [...]}"}]}, ensure_ascii=False, indent=2))
            return 2
        dest_nc = work_dir / "native_image_candidates.json"
        if args.import_image_candidates.resolve() != dest_nc.resolve():
            shutil.copy2(args.import_image_candidates, dest_nc)

    vres = validate_and_patch_plan(
        args.plan,
        patch_path=args.patch,
        output_dir=args.output,
        strict_explicit_edges=not bool(getattr(args, "allow_implicit_chain", False)),
    )
    if args.import_image_candidates and args.import_image_candidates.is_file():
        vres["imported_native_candidates"] = str(work_dir / "native_image_candidates.json")
    print(json.dumps(vres, ensure_ascii=False, indent=2))
    return 0 if vres["valid"] else 2


def _project_and_finalize_contract(
    case_path: Path,
    work_dir: Path,
    output_dir: Path,
    build_summary: dict[str, Any],
    audit_report: dict[str, Any],
    user_patch_path: Path | None,
    strict: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    spec = inspect_case_contract(case_path)
    final_style = json.loads((work_dir / "style_config.json").read_text(encoding="utf-8"))
    final_map = json.loads((work_dir / "asset_stage_mapping.json").read_text(encoding="utf-8"))

    auto_patch, populated_ptrs, unmapped_req = project_deliverables_to_contract(
        spec, build_summary, audit_report, final_style, final_map, output_dir
    )
    registered_arts: set[str] = set()
    for f in build_summary.get("figures", []):
        for pk in ("output_svg", "output_png", "output_svg_rel", "output_png_rel"):
            if f.get(pk):
                registered_arts.add(str(f[pk]))
    for ck in ("style_config_path", "asset_stage_mapping_path"):
        if build_summary.get(ck):
            registered_arts.add(str(build_summary[ck]))

    auto_patch_path = work_dir / "auto_patch.json"
    atomic_write_json(auto_patch_path, auto_patch)

    # First apply automatic deliverable projection
    fin_status = finalize_result(
        case_path,
        output_dir / "result.json",
        auto_patch_path,
        output_dir,
        strict=strict if not (user_patch_path and user_patch_path.is_file()) else False,
        explicit_populated_pointers=populated_ptrs,
        audit_passed=bool(audit_report.get("passed", False)),
        registered_artifacts=registered_arts,
    )

    # Layer optional Agent custom contract patch cleanly on top (candidate-validated so malformed patch preserves auto-projected result!)
    if user_patch_path and user_patch_path.is_file():
        fin_status = finalize_result(
            case_path,
            output_dir / "result.json",
            user_patch_path,
            output_dir,
            strict=strict,
            explicit_populated_pointers=populated_ptrs,
            audit_passed=bool(audit_report.get("passed", False)),
            registered_artifacts=registered_arts,
        )
    return fin_status, unmapped_req


def cmd_build(args: argparse.Namespace) -> int:
    work_dir = args.work or args.plan.parent
    work_dir.mkdir(parents=True, exist_ok=True)
    strict = bool(getattr(args, "strict", False))

    # Fast `--contract-only` repair path: re-projects & finalizes `result.json` from audited artifacts WITHOUT re-rendering!
    if getattr(args, "contract_only", False):
        bs_path = work_dir / "build_summary.json"
        aud_path = work_dir / "audit_report.json"
        if not bs_path.is_file() or not aud_path.is_file():
            print(json.dumps({"error": "Cannot run --contract-only before an initial build has generated build_summary.json and audit_report.json."}, ensure_ascii=False))
            return 2
        if not args.case or not args.case.is_file():
            print(json.dumps({"error": "--contract-only requires --case /input/case.json."}, ensure_ascii=False))
            return 2
        build_summary = json.loads(bs_path.read_text(encoding="utf-8"))
        if not build_summary.get("delivery_pairs"):
            print(json.dumps({"error":"Rebuild before reusing artifacts without matching panel records."}))
            return 2
        audit_report = audit_series(args.plan,bs_path,args.output)
        atomic_write_json(aud_path,audit_report)
        if not audit_report["passed"]:
            print(json.dumps({"error":"Outputs changed or require review. Check audit_report.json before finalizing."}))
            return 2
        fin_status, unmapped_req = _project_and_finalize_contract(
            args.case, work_dir, args.output, build_summary, audit_report, args.patch, strict=strict
        )
        blockers = _collect_blocker_codes(audit_report, fin_status)
        print(
            json.dumps(
                {
                    "mode": "contract_only_repair",
                    "audit_passed": audit_report["passed"],
                    "contract_status": fin_status,
                    "unmapped_required_pointers": unmapped_req,
                    "blocker_codes": blockers,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if (audit_report["passed"] and (not strict or not fin_status.get("validation_errors"))) else 2

    # Normal full build: preflight -> image jobs -> composition -> rendering -> staged atomic publish -> audit -> contract finalize
    build_summary = execute_series_build(
        args.plan,
        args.output,
        work_dir,
        invoke_image_tool=bool(getattr(args, "invoke_image_tool", False)),
        native_candidates_path=getattr(args, "native_candidates", None),
        image_wall_budget_sec=float(getattr(args, "image_budget_sec", 90.0)),
    )
    audit_report = audit_series(args.plan, work_dir / "build_summary.json", args.output)
    atomic_write_json(work_dir / "audit_report.json", audit_report)

    fin_status: dict[str, Any] | None = None
    unmapped_req: list[dict[str, Any]] = []
    if args.case and args.case.is_file():
        fin_status, unmapped_req = _project_and_finalize_contract(
            args.case, work_dir, args.output, build_summary, audit_report, getattr(args, "patch", None), strict=strict
        )

    blockers = _collect_blocker_codes(audit_report, fin_status)
    ig_rep = build_summary.get("image_gen_report") or {}
    print(
        json.dumps(
            {
                "figures_built": build_summary["figure_count"],
                "series_orientation": build_summary.get("series_layout_orientation"),
                "contact_sheet_path": (build_summary.get("contact_sheet") or {}).get("path"),
                "audit_passed": audit_report["passed"],
                "audit_dimensions": {k: v["passed"] for k, v in audit_report["dimensions"].items()},
                "image_gen_summary": {
                    "jobs_total": ig_rep.get("jobs_total", 0),
                    "jobs_accepted": ig_rep.get("jobs_accepted", 0),
                    "approved_role_masters": list((ig_rep.get("approved_role_masters") or {}).keys()),
                    "approved_panel_candidates": list((ig_rep.get("approved_panel_candidates") or {}).keys()),
                },
                "contract_status": fin_status,
                "unmapped_required_pointers": unmapped_req,
                "blocker_codes": blockers,
                "figures": [
                    {
                        "figure_id": f["figure_id"],
                        "operation": f.get("operation", "keep"),
                        "action": f["action"],
                        "svg": f.get("output_svg"),
                        "png": f.get("output_png"),
                        "orientation": f["layout_orientation"],
                        "node_count": f["unified_node_count"],
                        "assets": f["placed_asset_counts"],
                        "image_gen_consumed": bool(f.get("image_gen_consumed", False)),
                    }
                    for f in build_summary["figures"]
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if not audit_report["passed"]:
        return 2
    if strict and fin_status and fin_status.get("validation_errors"):
        return 2
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    work_dir: Path = args.work
    output_dir: Path = args.output
    result_path = output_dir / "result.json"

    spec = inspect_case_contract(args.case)
    init_checkpoint(spec, result_path, note="Immediate series toolkit partial checkpoint.")
    discover_and_extract(args.case, work_dir, output_dir, args.input_dir, publish_configs_to_output=False, reset=True)

    build_ns = argparse.Namespace(
        plan=work_dir / "series_plan.json",
        output=output_dir,
        work=work_dir,
        case=args.case,
        invoke_image_tool=bool(getattr(args, "invoke_image_tool", False)),
        native_candidates=None,
        image_budget_sec=90.0,
        contract_only=False,
        patch=None,
        strict=bool(getattr(args, "strict", False)),
    )
    return cmd_build(build_ns)


def main() -> int:
    ap = argparse.ArgumentParser(description="G01 Scientific Series Figure Unification Toolkit (v3)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="Step 1: Checkpoint result.json, freeze evidence, build contact sheet & lean series_plan.json")
    p_ins.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_ins.add_argument("--work", type=Path, default=Path("/app/work"))
    p_ins.add_argument("--output", type=Path, default=Path("/app/output"))
    p_ins.add_argument("--input-dir", type=Path, default=None)
    p_ins.add_argument("--reset", action="store_true", help="Overwrite previously reviewed series_plan.json")

    p_val = sub.add_parser("validate-plan", help="Step 2: Apply small ID-keyed patches, validate JSON pointers & import native image candidates")
    p_val.add_argument("--plan", type=Path, default=Path("/app/work/series_plan.json"))
    p_val.add_argument("--patch", type=Path, default=None)
    p_val.add_argument("--output", type=Path, default=Path("/app/output"))
    p_val.add_argument("--import-image-candidates", type=Path, default=None)
    p_val.add_argument("--allow-implicit-chain", action="store_true")

    p_jobs = sub.add_parser("prepare-images",help="Materialize references and prompts before native image editing. Does not submit any requests.")
    p_jobs.add_argument("--plan",type=Path,default=Path("/app/work/series_plan.json"))
    p_bld = sub.add_parser("build", help="Step 3: Execute image jobs, compose SVGs/PNGs, audit, and finalize result.json")
    p_bld.add_argument("--plan", type=Path, default=Path("/app/work/series_plan.json"))
    p_bld.add_argument("--output", type=Path, default=Path("/app/output"))
    p_bld.add_argument("--work", type=Path, default=None)
    p_bld.add_argument("--case", type=Path, default=None)
    p_bld.add_argument("--patch", type=Path, default=None, help="Optional custom output_contract patch for result.json")
    p_bld.add_argument("--invoke-image-tool", action="store_true")
    p_bld.add_argument("--native-candidates", type=Path, default=None)
    p_bld.add_argument("--image-budget-sec", type=float, default=90.0)
    p_bld.add_argument("--contract-only", action="store_true", help="Fast contract repair from audited outputs without re-rendering")
    p_bld.add_argument("--strict", action="store_true")

    p_run = sub.add_parser("run", help="Single-command convenience pipeline: inspect -> build -> audit -> finalize")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))
    p_run.add_argument("--input-dir", type=Path, default=None)
    p_run.add_argument("--invoke-image-tool", action="store_true")
    p_run.add_argument("--strict", action="store_true")

    p_aud = sub.add_parser("audit", help="Run independent 4-dimension source-vs-output consistency audit")
    p_aud.add_argument("--plan", type=Path, required=True)
    p_aud.add_argument("--output", type=Path, required=True)
    p_aud.add_argument("--report-out", type=Path, default=None)
    p_aud.add_argument("--strict", action="store_true")

    p_png = sub.add_parser("render-png", help="Render an SVG file to high-DPI PNG preview")
    p_png.add_argument("--svg", type=Path, required=True)
    p_png.add_argument("--png", type=Path, required=True)
    p_png.add_argument("--dpi", type=int, default=300)

    args = ap.parse_args()
    if args.cmd == "inspect":
        return cmd_inspect(args)
    if args.cmd == "validate-plan":
        return cmd_validate_plan(args)
    if args.cmd == "prepare-images":
        from image_gen_orchestrator import compile_validated_image_jobs
        from contract_guard import load_resources_manifest
        from style_and_asset_extractor import load_full_asset_catalog_for_plan
        work_dir = args.plan.parent
        plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        ev = work_dir / (plan.get("frozen_evidence_ref") or "frozen_source_evidence.json")
        evidence = json.loads(ev.read_text(encoding="utf-8")) if ev.is_file() else {}
        manifest=compile_validated_image_jobs(plan,load_full_asset_catalog_for_plan(plan,work_dir),
            evidence,load_resources_manifest([work_dir]),work_dir,
            render_svg_fn=lambda xml,dest,d: render_svg_to_png(xml,dest,dpi=d),
            invoke_requested=False,native_candidates_present=True)
        print(json.dumps({"jobs":[{"job_id":job["job_id"],"prompt":job["prompt"],
            "attachments":[{"role":x["role"],"path":x["path"]} for x in job["attachments"]]}
            for job in manifest["jobs"]],"manifest":str(work_dir/"compiled_image_jobs.json")},ensure_ascii=False,indent=2))
        return 0
    if args.cmd == "build":
        return cmd_build(args)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "audit":
        rep = audit_series(args.plan, args.plan.parent / "build_summary.json", args.output)
        if args.report_out:
            atomic_write_json(args.report_out, rep)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep["passed"] else 2
    if args.cmd == "render-png":
        info = render_svg_to_png(args.svg.read_text(encoding="utf-8"), args.png, dpi=args.dpi)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if Path(info["path"]).is_file() else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
