#!/usr/bin/env python3
"""Unified CLI Entrypoint for sci-data-cleaning-auditor (v3.0).

Case-First 4-Step Workflow Subcommands:
1. `run`: Immediate Harbor checkpoint + read-only multi-format ingest + unified table inventory +
   `workorder_compilation.json` + `cleaning_spec.draft.json` (preserving any existing reviewed
   `cleaning_spec.json` / `cleaning_overlay.json` across retries unless `--overwrite-spec` is passed).
2. `preflight`: Validate `cleaning_spec.json` + optional `cleaning_overlay.json` against the unified
   table inventory and return all unresolved workorder rules and spec errors in one response.
3. `clean`: Stage 50-digit Decimal cleaning, keyed joins, table coverage, and full-disk reconciliation
   in an isolated staging directory; publish atomically with a single `generation_commit.json` marker
   and `evidence_index.json` (preserving last good generation on any error).
4. `query-sqlite`: Strictly read-only (`mode=ro`) streaming SQLite query executor with full-namespace
   alias disambiguation, CSV SHA-256 + null-mask evidence, pre-publish source hash verification, and
   unified failure recording that invalidates prior success metadata on every failure class.
- `profile` / `reconcile` / `self-check`: Standalone profiling, full-disk verification, and environment checks.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cleaning_engine import (  # noqa: E402
    build_auto_cleaning_spec,
    compile_and_validate_cleaning_spec,
    execute_cleaning,
)
from contract_guard import (  # noqa: E402
    atomic_write_json,
    can_write_key,
    init_checkpoint,
    inspect_case_contract,
    load_resources_manifest,
    strict_loads_json,
    utc_now_iso,
)
from ingest_profiler import (  # noqa: E402
    discover_and_profile_inputs,
    parse_bool_token,
    sha256_file,
    verify_input_immutability,
)
from quality_reconciler import (  # noqa: E402
    generate_and_reconcile_quality_report,
    verify_published_artifacts_on_disk,
    write_cleaned_tables_and_ledgers,
)

TOOLKIT_VERSION = "3.0.0"
RESERVED_OUTPUT_FILENAMES = {
    "result.json",
    "quality_report.json",
    "quality_report.md",
    "cleaned_data_annotated.csv",
    "raw_snapshot.jsonl",
    "cell_provenance_ledger.jsonl",
    "conversion_ledger.json",
    "duplicate_resolution.json",
    "qc_findings.json",
    "table_coverage.json",
    "quarantined_rows.json",
    "applied_cleaning_spec.json",
    "input_manifest.json",
    "run_provenance.json",
    "generation_commit.json",
    "separated_summary_rows.csv",
    "excluded_qc_rows.csv",
    "qc_audit_summary.svg",
    "qc_audit_summary.png",
    "stratum_evidence_plot.svg",
    "stratum_evidence_plot.png",
}


def _collect_environment_versions() -> dict[str, Any]:
    pkgs: dict[str, str] = {}
    for mod_name in ("pandas", "numpy", "scipy", "matplotlib", "openpyxl", "yaml", "pymupdf"):
        try:
            mod = __import__(mod_name)
            pkgs[mod_name] = str(getattr(mod, "__version__", getattr(mod, "VersionBind", "installed")))
        except Exception:
            pkgs[mod_name] = "not_installed"
    return {
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "packages": pkgs,
    }


def _load_spec_or_overlay_file(spec_path: Path) -> dict[str, Any]:
    raw = spec_path.read_text(encoding="utf-8-sig")
    if spec_path.suffix.lower() in {".yaml", ".yml"}:
        import yaml  # type: ignore

        loaded = yaml.safe_load(raw)
    else:
        loaded = strict_loads_json(raw)
    if not isinstance(loaded, dict):
        raise ValueError(f"Spec/overlay file '{spec_path.name}' root must be a JSON/YAML object, got {type(loaded).__name__}")
    return loaded


def _resolve_required_case_path(case_arg: Path | None, standalone: bool) -> Path | None:
    """Require a valid readable JSON object `--case` file in Harbor mode unless `--standalone` is explicitly passed."""
    if standalone:
        return case_arg if (case_arg and case_arg.is_file()) else None
    if case_arg is None or not case_arg.is_file():
        raise FileNotFoundError(
            f"Harbor case contract file not found at '{case_arg}'. Pass a valid `--case /input/case.json` or explicit `--standalone`."
        )
    loaded = strict_loads_json(case_arg.read_text(encoding="utf-8-sig"))
    if not isinstance(loaded, dict):
        raise ValueError(f"Case contract '{case_arg}' root must be a JSON object, got {type(loaded).__name__}")
    return case_arg


def _merge_runtime_file_overrides(
    spec: dict[str, Any] | None,
    overlay: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for src in (spec, overlay, (overlay.get("settings") if isinstance(overlay, dict) else None)):
        if isinstance(src, dict) and isinstance(src.get("file_overrides"), dict):
            for fk, fv in src["file_overrides"].items():
                if isinstance(fv, dict):
                    merged.setdefault(str(fk), {}).update(fv)
    return merged


def _snapshot_case_dir_files(case_path: Path | None) -> list[str]:
    if case_path is None or not case_path.parent.is_dir():
        return []
    return sorted(
        str(p.resolve())
        for p in case_path.parent.rglob("*")
        if p.is_file() and not any(part.startswith(".") or part == "__pycache__" for part in p.parts)
    )


def _load_or_reuse_ingest_bundle(
    work_dir: Path,
    case_path: Path | None,
    explicit_inputs: list[Path],
    resolved_resources: dict[str, str],
    runtime_file_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Reuse validated cached ingest bundle when directory file set, SHA-256s, and `file_overrides` match."""
    cache_path = work_dir / ".ingest_cache.json"
    norm_rt_ov = runtime_file_overrides or {}
    cur_dir_snap = _snapshot_case_dir_files(case_path)
    if cache_path.is_file() and not explicit_inputs:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("case_path") == (str(case_path.resolve()) if case_path else None)
                and cached.get("dir_files_snapshot") == cur_dir_snap
            ):
                cached_rt_ov = cached.get("requested_runtime_file_overrides") or {}
                if cached_rt_ov == norm_rt_ov:
                    imm = verify_input_immutability(cached.get("bundle", {}).get("input_manifest", {}))
                    if imm["inputs_unmodified"] and imm["files_checked"] > 0:
                        return cached["bundle"]
        except Exception:
            pass

    bundle = discover_and_profile_inputs(
        case_path=case_path,
        explicit_inputs=explicit_inputs,
        resolved_resources=resolved_resources,
        runtime_file_overrides=norm_rt_ov,
    )
    try:
        atomic_write_json(
            cache_path,
            {
                "case_path": str(case_path.resolve()) if case_path else None,
                "dir_files_snapshot": cur_dir_snap,
                "requested_runtime_file_overrides": norm_rt_ov,
                "bundle": bundle,
            },
        )
    except Exception:
        pass
    return bundle


def _partition_ingest_errors(ingest_errors: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Separate fatal rule errors, fatal input errors, and optional reference warnings."""
    fatal_rule_errors: list[dict[str, Any]] = []
    fatal_data_errors: list[dict[str, Any]] = []
    optional_warnings: list[dict[str, Any]] = []
    for err in ingest_errors:
        sev = str(err.get("severity", "fatal")).lower()
        if sev == "warning":
            optional_warnings.append(err)
            continue
        p_str = str(err.get("path") or "").lower()
        e_str = str(err.get("error") or "").lower()
        is_rule_err = (
            any(k in p_str for k in ("workorder", "dict", "rule", "schema", "codebook", "case.json", "task.md"))
            or any(k in e_str for k in ("imputation", "boolean", "fenced_", "malformed_json", "malformed_yaml", "conflicting target_unit", "conflicting type", "decimal_places"))
        )
        if is_rule_err:
            fatal_rule_errors.append(err)
        else:
            fatal_data_errors.append(err)
    return fatal_rule_errors, fatal_data_errors, optional_warnings


def _validate_safe_output_csv_name(
    csv_name: str,
    output_dir: Path,
    input_manifest: dict[str, Any],
) -> str:
    """Reject path traversal, absolute paths, reserved filenames, or raw input collisions."""
    clean_name = csv_name.strip()
    if not clean_name:
        raise ValueError("output_csv_name cannot be empty")
    cand_p = Path(clean_name)
    if cand_p.is_absolute() or ".." in cand_p.parts:
        raise ValueError(f"output_csv_name '{clean_name}' must be a relative path inside output_dir without '..'")
    if cand_p.name.lower() in {r.lower() for r in RESERVED_OUTPUT_FILENAMES}:
        raise ValueError(f"output_csv_name '{clean_name}' collides with reserved audit artifact '{cand_p.name}'")
    if cand_p.suffix.lower() not in {".csv", ".tsv"}:
        raise ValueError(f"output_csv_name '{clean_name}' must end with .csv or .tsv")

    out_root_res = output_dir.resolve()
    target_res = (out_root_res / cand_p).resolve()
    if out_root_res not in target_res.parents and target_res != out_root_res:
        raise ValueError(f"Resolved output path '{target_res}' escapes output_dir '{out_root_res}'")

    input_paths = {str(Path(item["path"]).resolve()) for item in input_manifest.get("inputs", []) if item.get("path")}
    if str(target_res) in input_paths:
        raise ValueError(f"Destination '{target_res}' collides with a raw input file; overwriting inputs is forbidden!")
    for res_name in RESERVED_OUTPUT_FILENAMES:
        if str((out_root_res / res_name).resolve()) in input_paths:
            raise ValueError(f"Output directory '{out_root_res}' collides with raw input file '{res_name}'!")
    return clean_name


def _update_evidence_index(
    work_dir: Path,
    dest_dir: Path,
    report: dict[str, Any] | None = None,
    sqlite_query_meta: dict[str, Any] | None = None,
) -> Path:
    """Maintain `/app/work/evidence_index.json` mapping verified generation artifacts & scopes."""
    ev_path = work_dir / "evidence_index.json"
    existing: dict[str, Any] = {}
    if ev_path.is_file():
        try:
            loaded = strict_loads_json(ev_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}

    artifacts_idx: dict[str, Any] = dict(existing.get("artifacts") or {})
    scopes_idx: dict[str, Any] = dict(existing.get("scopes") or {})

    if report is not None:
        existing["generation_id"] = report.get("generation_id")
        existing["applied_spec_sha256"] = report.get("applied_spec_sha256")
        existing["updated_at"] = utc_now_iso()
        for _, art_path_s in (report.get("artifacts") or {}).items():
            ap = Path(str(art_path_s))
            if ap.is_file():
                rel_key = ap.relative_to(dest_dir).as_posix() if (dest_dir.resolve() in ap.resolve().parents or ap.resolve().parent == dest_dir.resolve()) else ap.name
                sha = sha256_file(ap)
                artifacts_idx[rel_key] = {"path": str(ap), "sha256": sha}
                artifacts_idx[ap.name] = {"path": str(ap), "sha256": sha}

        ra = report.get("row_accounting", {})
        scopes_idx["global"] = {
            "raw_data_rows_total": ra.get("raw_data_rows_total"),
            "published_output_rows": ra.get("published_output_rows"),
            "analytical_detail_rows": ra.get("analytical_detail_rows"),
            "cleaned_detail_rows": ra.get("cleaned_detail_rows"),
            "retained_flagged_summary_rows": ra.get("retained_flagged_summary_rows"),
            "dropped_exact_duplicates": ra.get("dropped_exact_duplicates"),
            "dropped_near_duplicates": ra.get("dropped_near_duplicates"),
            "separated_summary_rows": ra.get("separated_summary_rows"),
            "excluded_qc_rows": ra.get("excluded_qc_rows"),
            "rejected_malformed_rows": ra.get("rejected_malformed_rows"),
            "evidence_file": str(dest_dir / "quality_report.json"),
        }
        for t_rec in report.get("table_coverage_summary", {}).get("tables", []):
            if isinstance(t_rec, dict) and t_rec.get("table_id"):
                tid = str(t_rec["table_id"])
                scopes_idx[f"table:{tid}"] = {
                    "table_id": tid,
                    "confirmed_operation": t_rec.get("confirmed_operation"),
                    "raw_rows": t_rec.get("raw_rows"),
                    "ingested_rows": t_rec.get("ingested_rows"),
                    "published_output_rows": t_rec.get("published_output_rows"),
                    "analytical_detail_rows": t_rec.get("analytical_detail_rows"),
                    "matched_right_rows": t_rec.get("matched_right_rows"),
                    "evidence_file": str(dest_dir / "table_coverage.json"),
                }

    if sqlite_query_meta is not None:
        out_csv_p = Path(str(sqlite_query_meta.get("output_csv") or "query.csv"))
        q_key = f"sqlite_query:{out_csv_p.name}"
        if sqlite_query_meta.get("latest_query_succeeded") is True:
            scopes_idx[q_key] = {
                "row_count": sqlite_query_meta.get("row_count"),
                "csv_sha256": sqlite_query_meta.get("output_csv_sha256"),
                "db_sha256": sqlite_query_meta.get("db_sha256"),
                "output_csv": str(out_csv_p),
            }
            if out_csv_p.is_file():
                artifacts_idx[out_csv_p.name] = {"path": str(out_csv_p), "sha256": sqlite_query_meta.get("output_csv_sha256")}
        else:
            scopes_idx.pop(q_key, None)
            artifacts_idx.pop(out_csv_p.name, None)

    existing["artifacts"] = artifacts_idx
    existing["scopes"] = scopes_idx
    atomic_write_json(ev_path, existing)
    return ev_path


def _stage_and_publish_cleaning(
    ingest_bundle: dict[str, Any],
    spec: dict[str, Any],
    overlay: dict[str, Any] | None,
    work_dir: Path,
    dest_dir: Path,
    main_csv_name: str,
) -> dict[str, Any]:
    """Stage cleaning & full-disk verification in unique dir; commit atomically with digest inventory."""
    compiled_spec, spec_errors = compile_and_validate_cleaning_spec(spec, ingest_bundle, overlay=overlay)
    if spec_errors:
        raise ValueError("Preflight cleaning spec validation failed:\n- " + "\n- ".join(spec_errors))

    safe_csv_name = _validate_safe_output_csv_name(main_csv_name, dest_dir, ingest_bundle["input_manifest"])
    gen_hash_seed = f"{time.time_ns()}:{ingest_bundle.get('ingest_fingerprint', '')}".encode("utf-8")
    generation_id = f"gen_{hashlib.sha256(gen_hash_seed).hexdigest()[:12]}"

    stage_root = Path(tempfile.mkdtemp(prefix=f".stage_{generation_id}_", dir=str(work_dir))).resolve()
    created_tmp_targets: list[Path] = []
    try:
        cleaning_res = execute_cleaning(ingest_bundle, compiled_spec)
        # CRITICAL: Always parse via `parse_bool_token`, NEVER `bool(...)`!
        emit_in_main = parse_bool_token(cleaning_res["spec_applied"].get("emit_companion_status_columns_in_main_csv"), False)
        written_stage = write_cleaned_tables_and_ledgers(
            cleaning_res,
            output_dir=stage_root,
            main_csv_name=safe_csv_name,
            emit_flags_in_main_csv=emit_in_main,
            raw_tables=cleaning_res.get("selected_append_tables"),
        )
        staged_report = generate_and_reconcile_quality_report(
            ingest_bundle,
            cleaning_res,
            written_stage,
            stage_root,
            generation_id=generation_id,
        )

        dest_dir.mkdir(parents=True, exist_ok=True)
        published_paths: dict[str, str] = {}
        for k, sp in staged_report.get("artifacts", {}).items():
            rel_p = Path(sp).resolve().relative_to(stage_root)
            published_paths[k] = str(dest_dir / rel_p)

        staged_report["artifacts"] = dict(published_paths)
        atomic_write_json(stage_root / "quality_report.json", staged_report)

        # Build complete SHA-256 artifact digest inventory across all staged files before committing
        staged_files = [item for item in sorted(stage_root.rglob("*")) if item.is_file()]
        artifact_digests: dict[str, str] = {}
        for sf in staged_files:
            rel_posix = sf.relative_to(stage_root).as_posix()
            artifact_digests[rel_posix] = sha256_file(sf)

        commit_marker = {
            "generation_id": generation_id,
            "committed_at": utc_now_iso(),
            "toolkit_version": TOOLKIT_VERSION,
            "main_output_csv": safe_csv_name,
            "applied_spec_sha256": staged_report["applied_spec_sha256"],
            "artifact_digests": artifact_digests,
        }
        atomic_write_json(stage_root / "generation_commit.json", commit_marker)
        staged_files_non_commit = [
            sf for sf in sorted(stage_root.rglob("*"))
            if sf.is_file() and sf.name not in ("quality_report.json", "generation_commit.json")
        ]

        # Stage unique temp copies in dest_dir for all artifacts BEFORE swapping commit markers!
        staged_swaps: list[tuple[Path, Path]] = []
        for sf in staged_files_non_commit + [stage_root / "quality_report.json", stage_root / "generation_commit.json"]:
            rel = sf.relative_to(stage_root)
            target = dest_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_str = tempfile.mkstemp(prefix=f".pub_{generation_id}_", suffix=".tmp", dir=str(target.parent))
            os.close(fd)
            tmp_p = Path(tmp_str)
            created_tmp_targets.append(tmp_p)
            shutil.copy2(sf, tmp_p)
            staged_swaps.append((tmp_p, target))

        for tmp_p, target in staged_swaps:
            os.replace(tmp_p, target)

        # Remove stale optional files (including stale PNGs when PNG render failed or optional plot was disabled!)
        for opt_stale in (
            "separated_summary_rows.csv",
            "excluded_qc_rows.csv",
            "quarantined_rows.json",
            "qc_audit_summary.png",
            "stratum_evidence_plot.svg",
            "stratum_evidence_plot.png",
        ):
            if not (stage_root / opt_stale).exists() and (dest_dir / opt_stale).is_file():
                (dest_dir / opt_stale).unlink(missing_ok=True)

        dest_check = verify_published_artifacts_on_disk(
            dest_dir / safe_csv_name,
            dest_dir / "quality_report.json",
        )
        if not dest_check["reconciliation_passed"]:
            raise RuntimeError(f"Post-publication disk verification failed: {dest_check['errors']}")

        staged_report["reconciliation"] = dest_check
        atomic_write_json(dest_dir / "quality_report.json", staged_report)
        commit_marker["artifact_digests"]["quality_report.json"] = sha256_file(dest_dir / "quality_report.json")
        atomic_write_json(dest_dir / "generation_commit.json", commit_marker)

        ev_idx_path = _update_evidence_index(work_dir, dest_dir, report=staged_report)
        return {
            "generation_id": generation_id,
            "cleaning_res": cleaning_res,
            "report": staged_report,
            "evidence_index_path": str(ev_idx_path),
        }
    finally:
        for tp in created_tmp_targets:
            if tp.exists():
                tp.unlink(missing_ok=True)
        shutil.rmtree(stage_root, ignore_errors=True)


def _write_run_provenance(
    dest_dir: Path,
    work_dir: Path,
    ingest_bundle: dict[str, Any],
    effective_spec: dict[str, Any],
    report: dict[str, Any] | None,
    elapsed_ms: float,
) -> Path:
    """Record provenance hashing the exact serialized `applied_cleaning_spec.json` bytes when published."""
    app_spec_disk = dest_dir / "applied_cleaning_spec.json"
    if report and report.get("applied_spec_sha256"):
        spec_sha256 = str(report["applied_spec_sha256"])
    elif app_spec_disk.is_file():
        spec_sha256 = sha256_file(app_spec_disk)
    else:
        spec_canonical_bytes = (json.dumps(effective_spec, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        spec_sha256 = hashlib.sha256(spec_canonical_bytes).hexdigest()

    prov = {
        "toolkit": "sci-data-cleaning-auditor",
        "version": TOOLKIT_VERSION,
        "timestamp": utc_now_iso(),
        "generation_id": report.get("generation_id") if report else None,
        "elapsed_ms": round(elapsed_ms, 2),
        "applied_spec_sha256": spec_sha256,
        "ingest_fingerprint": ingest_bundle.get("ingest_fingerprint"),
        "environment": _collect_environment_versions(),
        "input_manifest": ingest_bundle["input_manifest"],
        "ingest_errors": ingest_bundle.get("ingest_errors", []),
        "reconciliation": report.get("reconciliation") if report else None,
        "artifacts": report.get("artifacts") if report else {},
    }
    work_prov = work_dir / "run_provenance.json"
    atomic_write_json(work_prov, prov)
    if dest_dir.resolve() != work_dir.resolve():
        out_prov = dest_dir / "run_provenance.json"
        atomic_write_json(out_prov, prov)
        return out_prov
    return work_prov


def _write_workorder_compilation_artifact(
    work_dir: Path,
    contract_spec: dict[str, Any],
    ingest_bundle: dict[str, Any],
    draft_spec: dict[str, Any],
) -> dict[str, Any]:
    dw = ingest_bundle.get("dictionary_and_workorder", {})
    resolutions = dw.get("instruction_resolutions", [])
    pending_resolutions = [r for r in resolutions if r.get("disposition") in ("needs_mapping", "blocked")]
    fatal_rule_errs, fatal_data_errs, opt_warns = _partition_ingest_errors(ingest_bundle.get("ingest_errors", []))

    supporting_files = [
        item["path"]
        for item in ingest_bundle.get("input_manifest", {}).get("inputs", [])
        if item.get("role") in ("data_dictionary", "cleaning_workorder_or_rules", "task_instruction", "spreadsheet_workbook")
    ]
    comp_doc = {
        "generated_at": utc_now_iso(),
        "case_id": contract_spec["case_id"],
        "contract_kind": contract_spec["contract_kind"],
        "required_contract_pointers": contract_spec["required_leaf_pointers"],
        "table_inventory": ingest_bundle.get("table_inventory", []),
        "ambiguous_table_id_aliases": ingest_bundle.get("ambiguous_table_id_aliases", {}),
        "supporting_rule_files": supporting_files,
        "instruction_resolutions": resolutions,
        "pending_decisions": pending_resolutions,
        "fatal_rule_errors": fatal_rule_errs,
        "fatal_data_errors": fatal_data_errs,
        "optional_reference_warnings": opt_warns,
        "draft_spec_path": str(work_dir / "cleaning_spec.draft.json"),
    }
    atomic_write_json(work_dir / "workorder_compilation.json", comp_doc)
    return comp_doc


def cmd_run(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    case_path = _resolve_required_case_path(args.case, standalone=args.standalone)
    work_dir: Path = args.work
    output_dir: Path = args.output
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / "result.json"

    # 1. Immediate non-destructive checkpoint (materializing ONLY required contract fields!)
    contract_spec = inspect_case_contract(case_path)
    checkpoint_payload = init_checkpoint(
        contract_spec,
        result_path,
        note="Pre-ingest contract checkpoint created by data_toolkit.py run.",
        overwrite_existing=False,
    )
    checkpoint_ms = (time.perf_counter() - t0) * 1000.0

    # 2. Load any existing spec/overlay overrides BEFORE ingest so file_overrides apply on retries!
    spec_out_path = work_dir / "cleaning_spec.json"
    draft_spec_path = work_dir / "cleaning_spec.draft.json"
    overlay_path = work_dir / "cleaning_overlay.json"

    existing_spec = _load_spec_or_overlay_file(spec_out_path) if spec_out_path.is_file() else None
    existing_overlay = _load_spec_or_overlay_file(overlay_path) if overlay_path.is_file() else None
    explicit_spec = _load_spec_or_overlay_file(args.spec) if (args.spec and args.spec.is_file()) else None
    rt_overrides = _merge_runtime_file_overrides(explicit_spec or existing_spec, existing_overlay)

    search_roots = [case_path.parent] if case_path else []
    res_manifest = load_resources_manifest(search_roots)
    explicit_inputs = [Path(p) for p in (args.inputs or [])]
    ingest_bundle = _load_or_reuse_ingest_bundle(
        work_dir=work_dir,
        case_path=case_path,
        explicit_inputs=explicit_inputs,
        resolved_resources=res_manifest.get("resolved_paths", {}),
        runtime_file_overrides=rt_overrides,
    )

    atomic_write_json(work_dir / "input_manifest.json", ingest_bundle["input_manifest"])
    atomic_write_json(
        work_dir / "ingest_profile.json",
        {
            "case_id": contract_spec["case_id"],
            "contract_kind": contract_spec["contract_kind"],
            "required_output_keys": contract_spec["required_keys"],
            "required_leaf_pointers": contract_spec["required_leaf_pointers"],
            "allows_extra_top_keys": contract_spec["allows_extra_top_keys"],
            "resources_manifest": res_manifest,
            "table_inventory": ingest_bundle["table_inventory"],
            "dictionary_and_workorder": ingest_bundle["dictionary_and_workorder"],
            "table_profiles": ingest_bundle["table_profiles"],
            "pdf_overviews": ingest_bundle["pdf_overviews"],
            "ingest_errors": ingest_bundle["ingest_errors"],
        },
    )

    draft_spec = build_auto_cleaning_spec(ingest_bundle)
    atomic_write_json(draft_spec_path, draft_spec)
    comp_doc = _write_workorder_compilation_artifact(work_dir, contract_spec, ingest_bundle, draft_spec)

    if not overlay_path.is_file():
        atomic_write_json(
            overlay_path,
            {
                "_note": "Compact reviewed workorder overlay (preserved across `run` retries).",
                "table_operations": {},
                "joins": [],
                "settings": {},
                "columns": {},
            },
        )

    existing_spec_preserved = False
    if explicit_spec is not None:
        active_spec = explicit_spec
        atomic_write_json(spec_out_path, active_spec)
    elif spec_out_path.is_file() and not args.overwrite_spec:
        active_spec = existing_spec or draft_spec
        existing_spec_preserved = True
    else:
        active_spec = draft_spec
        atomic_write_json(spec_out_path, active_spec)

    fatal_rule_errs = comp_doc["fatal_rule_errors"]
    fatal_data_errs = comp_doc["fatal_data_errors"]
    report: dict[str, Any] | None = None
    run_status = "profiled_ready_for_overlay_review"

    if not ingest_bundle["loaded_tables"]:
        run_status = "no_data_tables_discovered"
        if can_write_key("uncertainty", contract_spec) and isinstance(checkpoint_payload.get("uncertainty"), list):
            msg = f"No tabular datasets discovered; ingest_errors={ingest_bundle['ingest_errors']}"
            checkpoint_payload["uncertainty"].append(msg)
            atomic_write_json(result_path, checkpoint_payload)
    elif args.publish_auto:
        if fatal_rule_errs or fatal_data_errs:
            raise RuntimeError(f"Cannot --publish-auto with fatal ingest/rule errors: {fatal_rule_errs + fatal_data_errs}")
        active_ov = _load_spec_or_overlay_file(overlay_path) if overlay_path.is_file() else None
        main_csv_name = str(active_spec.get("output_csv_name") or "cleaned_data.csv")
        pub_res = _stage_and_publish_cleaning(
            ingest_bundle=ingest_bundle,
            spec=active_spec,
            overlay=active_ov,
            work_dir=work_dir,
            dest_dir=output_dir,
            main_csv_name=main_csv_name,
        )
        report = pub_res["report"]
        run_status = "published_auto"

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    prov_dest = output_dir if args.publish_auto else work_dir
    prov_path = _write_run_provenance(prov_dest, work_dir, ingest_bundle, active_spec, report, elapsed_ms)

    # Compact Step-1 console summary (full profiles remain on disk)
    compact_tables = [
        {
            "table_id": t["table_id"],
            "suggested_role": t["suggested_role"],
            "row_count": t["row_count"],
            "rejected_malformed_rows": t["rejected_malformed_rows"],
        }
        for t in ingest_bundle["table_inventory"]
    ]
    summary = {
        "status": run_status,
        "case_id": contract_spec["case_id"],
        "contract_kind": contract_spec["contract_kind"],
        "required_contract_pointers": contract_spec["required_leaf_pointers"],
        "initial_checkpoint_ms": round(checkpoint_ms, 2),
        "total_elapsed_ms": round(elapsed_ms, 2),
        "table_inventory": compact_tables,
        "pending_workorder_decisions_count": len(comp_doc["pending_decisions"]),
        "draft_metric_binding": draft_spec.get("draft_metric_binding"),
        "supporting_rule_files": comp_doc["supporting_rule_files"],
        "fatal_rule_errors": fatal_rule_errs,
        "fatal_data_errors": fatal_data_errs,
        "optional_reference_warnings": comp_doc["optional_reference_warnings"],
        "existing_spec_preserved": existing_spec_preserved,
        "draft_spec_path": str(draft_spec_path),
        "cleaning_spec_path": str(spec_out_path),
        "cleaning_overlay_path": str(overlay_path),
        "workorder_compilation_path": str(work_dir / "workorder_compilation.json"),
        "ingest_profile_path": str(work_dir / "ingest_profile.json"),
        "reconciliation_passed": report["reconciliation"]["reconciliation_passed"] if report else None,
        "quality_report_json": report["artifacts"]["quality_report_json"] if report else None,
        "run_provenance_json": str(prov_path),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_preflight(args: argparse.Namespace) -> int:
    case_path = _resolve_required_case_path(args.case, standalone=args.standalone)
    work_dir: Path = args.work
    work_dir.mkdir(parents=True, exist_ok=True)
    spec = _load_spec_or_overlay_file(args.spec)
    overlay_p = args.overlay or ((work_dir / "cleaning_overlay.json") if (work_dir / "cleaning_overlay.json").is_file() else None)
    overlay = _load_spec_or_overlay_file(overlay_p) if (overlay_p and overlay_p.is_file()) else None

    rt_overrides = _merge_runtime_file_overrides(spec, overlay)
    explicit_inputs = [Path(p) for p in (args.inputs or spec.get("input_paths") or [])]
    res_manifest = load_resources_manifest([case_path.parent] if case_path else None)
    ingest_bundle = _load_or_reuse_ingest_bundle(
        work_dir=work_dir,
        case_path=case_path,
        explicit_inputs=explicit_inputs,
        resolved_resources=res_manifest.get("resolved_paths", {}),
        runtime_file_overrides=rt_overrides,
    )
    fatal_rule_errs, fatal_data_errs, opt_warns = _partition_ingest_errors(ingest_bundle["ingest_errors"])
    compiled_spec, spec_errors = compile_and_validate_cleaning_spec(spec, ingest_bundle, overlay=overlay)
    dw = ingest_bundle.get("dictionary_and_workorder", {})
    unresolved_rules = [
        r for r in dw.get("instruction_resolutions", []) if r.get("disposition") in ("needs_mapping", "blocked")
    ]

    ok = (len(fatal_rule_errs) == 0) and (len(fatal_data_errs) == 0) and (len(spec_errors) == 0)
    out = {
        "preflight_passed": ok,
        "spec_errors": spec_errors,
        "fatal_rule_errors": fatal_rule_errs,
        "fatal_data_errors": fatal_data_errs,
        "optional_reference_warnings": opt_warns,
        "unresolved_workorder_instructions": unresolved_rules,
        "table_inventory": [
            {"table_id": t["table_id"], "suggested_role": t["suggested_role"], "row_count": t["row_count"]}
            for t in ingest_bundle.get("table_inventory", [])
        ],
        "effective_primary_key": compiled_spec.get("primary_key"),
        "effective_table_operations": compiled_spec.get("table_operations"),
        "effective_joins_count": len(compiled_spec.get("joins") or []),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_profile(args: argparse.Namespace) -> int:
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    explicit = [Path(p) for p in args.input]
    bundle = discover_and_profile_inputs(case_path=None, explicit_inputs=explicit)
    spec = build_auto_cleaning_spec(bundle)
    atomic_write_json(out_dir / "input_manifest.json", bundle["input_manifest"])
    atomic_write_json(
        out_dir / "ingest_profile.json",
        {
            "table_inventory": bundle["table_inventory"],
            "dictionary_and_workorder": bundle["dictionary_and_workorder"],
            "table_profiles": bundle["table_profiles"],
            "pdf_overviews": bundle["pdf_overviews"],
            "ingest_errors": bundle["ingest_errors"],
        },
    )
    atomic_write_json(out_dir / "cleaning_spec.draft.json", spec)
    atomic_write_json(out_dir / "cleaning_spec.json", spec)
    fatal_rule_errs, fatal_data_errs, opt_warns = _partition_ingest_errors(bundle["ingest_errors"])
    print(
        json.dumps(
            {
                "status": "profiled" if bundle["loaded_tables"] else "no_tables_loaded",
                "tables_loaded": len(bundle["loaded_tables"]),
                "table_inventory_count": len(bundle["table_inventory"]),
                "fatal_errors": fatal_rule_errs + fatal_data_errs,
                "optional_warnings": opt_warns,
                "ingest_profile": str(out_dir / "ingest_profile.json"),
                "cleaning_spec": str(out_dir / "cleaning_spec.json"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if not (fatal_rule_errs or fatal_data_errs) else 1


def cmd_clean(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    case_path = _resolve_required_case_path(args.case, standalone=args.standalone)
    spec = _load_spec_or_overlay_file(args.spec)
    work_dir: Path = args.work
    output_dir: Path = args.output
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    overlay_p = args.overlay
    if overlay_p is None and (work_dir / "cleaning_overlay.json").is_file():
        overlay_p = work_dir / "cleaning_overlay.json"
    overlay = _load_spec_or_overlay_file(overlay_p) if (overlay_p and overlay_p.is_file()) else None

    # Apply `file_overrides` from spec & overlay BEFORE loading/profiling tables!
    rt_overrides = _merge_runtime_file_overrides(spec, overlay)
    explicit_inputs = [Path(p) for p in (args.inputs or spec.get("input_paths") or [])]
    res_manifest = load_resources_manifest([case_path.parent] if case_path else None)
    ingest_bundle = _load_or_reuse_ingest_bundle(
        work_dir=work_dir,
        case_path=case_path,
        explicit_inputs=explicit_inputs,
        resolved_resources=res_manifest.get("resolved_paths", {}),
        runtime_file_overrides=rt_overrides,
    )

    fatal_rule_errs, fatal_data_errs, opt_warns = _partition_ingest_errors(ingest_bundle["ingest_errors"])
    if fatal_rule_errs:
        raise RuntimeError(f"Aborting publication due to malformed/corrupted required rule diagnostics: {fatal_rule_errs}")
    if fatal_data_errs and not args.allow_ingest_errors:
        raise RuntimeError(f"Aborting publication due to required input ingest errors: {fatal_data_errs}")
    if not ingest_bundle["loaded_tables"]:
        raise RuntimeError("No tabular datasets discovered to clean.")

    ov_settings = overlay.get("settings", {}) if isinstance(overlay, dict) and isinstance(overlay.get("settings"), dict) else {}
    ov_csv_name = (overlay.get("output_csv_name") if isinstance(overlay, dict) else None) or ov_settings.get("output_csv_name")
    main_csv_name = str(args.cleaned_name or ov_csv_name or spec.get("output_csv_name") or "cleaned_data.csv")

    pub_res = _stage_and_publish_cleaning(
        ingest_bundle=ingest_bundle,
        spec=spec,
        overlay=overlay,
        work_dir=work_dir,
        dest_dir=output_dir,
        main_csv_name=main_csv_name,
    )
    report = pub_res["report"]
    effective_spec = pub_res["cleaning_res"]["spec_applied"]
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _write_run_provenance(output_dir, work_dir, ingest_bundle, effective_spec, report, elapsed_ms)

    print(
        json.dumps(
            {
                "status": "cleaned_and_reconciled",
                "generation_id": pub_res["generation_id"],
                "elapsed_ms": round(elapsed_ms, 2),
                "optional_reference_warnings": opt_warns,
                "row_accounting": report["row_accounting"],
                "reconciliation_passed": report["reconciliation"]["reconciliation_passed"],
                "assertions_checked": report["reconciliation"]["assertions_checked"],
                "evidence_index": pub_res["evidence_index_path"],
                "artifacts": report["artifacts"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_reconcile(args: argparse.Namespace) -> int:
    """Standalone full-disk verifier using the exact same checks as generation."""
    res = verify_published_artifacts_on_disk(args.cleaned, args.report)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["reconciliation_passed"] else 1


def _derive_unique_sql_column_names(raw_cols: list[str]) -> tuple[list[str], list[str]]:
    """Disambiguate SQL column aliases against the FULL output namespace (collision-free even with `x__col2`)."""
    used_names: set[str] = set()
    final_cols: list[str] = []
    renamed_duplicates: list[str] = []
    seen_counts: dict[str, int] = {}

    for idx, rc in enumerate(raw_cols):
        base = rc if rc != "" else f"column_{idx + 1}"
        future_raw = set(raw_cols[idx + 1 :])
        if base not in seen_counts and base not in used_names:
            seen_counts[base] = 1
            used_names.add(base)
            final_cols.append(base)
        else:
            seen_counts[base] = seen_counts.get(base, 1) + 1
            renamed_duplicates.append(base)
            suffix_k = seen_counts[base]
            cand = f"{base}__col{suffix_k}"
            while cand in used_names or cand in future_raw:
                suffix_k += 1
                cand = f"{base}__col{suffix_k}"
            used_names.add(cand)
            final_cols.append(cand)
    return final_cols, renamed_duplicates


def _validate_readonly_result_sql(sql_clean: str) -> str | None:
    if not sql_clean:
        return "Empty SQL query string."
    # Strip trailing semicolon, then reject multi-statement queries containing unquoted semicolons
    trimmed = re.sub(r";\s*$", "", sql_clean)
    no_strings = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", "''", trimmed)
    no_comments = re.sub(r"--[^\n]*|/\*.*?\*/", " ", no_strings, flags=re.DOTALL)
    if ";" in no_comments:
        return "Multi-statement SQL queries are forbidden; execute one read-only result query per invocation."
    if re.search(
        r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|VACUUM|REINDEX|ANALYZE)\b|PRAGMA\s+\w+\s*=",
        no_comments,
        re.IGNORECASE,
    ):
        return "Mutating or administrative SQL statements are strictly forbidden; query-sqlite is read-only."
    if not re.match(r"^\s*(?:SELECT|WITH|VALUES|EXPLAIN)\b", no_comments, re.IGNORECASE):
        return "SQL statement must be a result-producing SELECT / WITH / VALUES query."
    return None


def cmd_query_sqlite(args: argparse.Namespace) -> int:
    """Stream a read-only SQLite query to CSV with full-result SHA-256, null evidence & unified failure invalidation."""
    sql_clean = (args.sql or "").strip()
    db_path: Path = args.db
    out_path: Path = args.out
    work_dir: Path | None = args.work

    if out_path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
        raise ValueError(f"Output path '{out_path}' must be a CSV/text file, not a SQLite database extension.")
    if db_path.exists() and out_path.resolve() == db_path.resolve():
        raise ValueError(f"Output path '{out_path}' must not point to the source SQLite database '{db_path}'!")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prov_file = out_path.with_suffix(out_path.suffix + ".provenance.json") if out_path.suffix else Path(f"{out_path}.provenance.json")
    legacy_prov_file = out_path.with_suffix(".provenance.json")
    err_file = out_path.with_suffix(".error.json")
    db_hash_before = sha256_file(db_path) if db_path.is_file() else None

    def _record_query_failure(failure_class: str, reason: str) -> int:
        for pf in {prov_file, legacy_prov_file}:
            if pf.is_file():
                pf.unlink(missing_ok=True)
        err_meta = {
            "status": "query_failed",
            "failure_class": failure_class,
            "latest_query_succeeded": False,
            "timestamp": utc_now_iso(),
            "database": str(db_path),
            "db_sha256": db_hash_before,
            "sql": sql_clean,
            "output_csv": str(out_path),
            "error": reason,
        }
        atomic_write_json(err_file, err_meta)
        if work_dir and work_dir.is_dir():
            _update_evidence_index(work_dir, out_path.parent, sqlite_query_meta=err_meta)
        print(json.dumps(err_meta, ensure_ascii=False, indent=2))
        return 1

    if not db_path.is_file():
        return _record_query_failure("database_not_found", f"SQLite database not found: {db_path}")

    preval_err = _validate_readonly_result_sql(sql_clean)
    if preval_err:
        return _record_query_failure("sql_prevalidation_error", preval_err)

    escaped_posix = urllib.parse.quote(db_path.resolve().as_posix(), safe="/:")
    uri = f"file:{escaped_posix}?mode=ro"

    class _HashingTextSink:
        def __init__(self, fh_raw: Any) -> None:
            self._fh = fh_raw
            self.hasher = hashlib.sha256()
            self.bytes_written = 0

        def write(self, s: str) -> int:
            b = s.encode("utf-8")
            self.hasher.update(b)
            self.bytes_written += len(b)
            self._fh.write(b)
            return len(s)

    fd, tmp_csv_str = tempfile.mkstemp(prefix=".tmp_sql_", suffix=".csv", dir=str(out_path.parent))
    tmp_csv = Path(tmp_csv_str)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        cur = conn.cursor()
        cur.execute(sql_clean)
        if cur.description is None:
            os.close(fd)
            tmp_csv.unlink(missing_ok=True)
            return _record_query_failure("non_result_statement", "SQL statement did not produce a result set (cur.description is None).")

        raw_cols = [str(d[0]) for d in cur.description]
        cols, duplicate_aliases = _derive_unique_sql_column_names(raw_cols)
        pos_null_counts = [0] * len(cols)
        empty_string_counts = [0] * len(cols)
        null_row_samples: dict[str, list[int]] = {c: [] for c in cols}
        null_mask_hasher = hashlib.sha256()
        typed_preview: list[dict[str, Any]] = []
        row_count = 0

        with os.fdopen(fd, "wb") as raw_fh:
            sink = _HashingTextSink(raw_fh)
            writer = csv.writer(sink, lineterminator="\n")
            writer.writerow(cols)
            for r in cur:
                row_count += 1
                row_fmt: list[Any] = []
                typed_rec: dict[str, Any] = {}
                row_null_positions: list[int] = []
                for c_i, (c_name, v) in enumerate(zip(cols, r)):
                    if v is None:
                        pos_null_counts[c_i] += 1
                        row_null_positions.append(c_i)
                        if len(null_row_samples[c_name]) < 200:
                            null_row_samples[c_name].append(row_count)
                        row_fmt.append("")
                        typed_rec[c_name] = None
                    else:
                        if v == "":
                            empty_string_counts[c_i] += 1
                        if isinstance(v, bytes):
                            v_out: Any = v.decode("utf-8", errors="replace")
                        elif isinstance(v, float) and not (v == v and abs(v) != float("inf")):
                            raise ValueError(f"Non-finite float {v!r} returned at row {row_count}, column '{c_name}'")
                        else:
                            v_out = v
                        row_fmt.append(v_out)
                        typed_rec[c_name] = v_out
                null_mask_hasher.update(f"{row_count}:{','.join(str(x) for x in row_null_positions)};".encode("utf-8"))
                if row_count <= 50:
                    typed_preview.append(typed_rec)
                writer.writerow(row_fmt)
            raw_fh.flush()
            os.fsync(raw_fh.fileno())
            csv_sha256 = sink.hasher.hexdigest()
            csv_bytes = sink.bytes_written

        conn.close()
        conn = None

        # Verify unchanged DB snapshot BEFORE publishing CSV or success provenance!
        db_hash_after = sha256_file(db_path)
        if db_hash_after != db_hash_before:
            tmp_csv.unlink(missing_ok=True)
            return _record_query_failure(
                "database_mutated_during_query",
                f"Source SQLite SHA-256 changed during query ({db_hash_before} -> {db_hash_after}); aborted publication.",
            )

        os.replace(tmp_csv, out_path)
    except sqlite3.Error as exc:
        try:
            os.close(fd)
        except OSError:
            pass
        tmp_csv.unlink(missing_ok=True)
        return _record_query_failure("sqlite_execution_error", str(exc))
    except Exception as exc:
        try:
            os.close(fd)
        except OSError:
            pass
        tmp_csv.unlink(missing_ok=True)
        return _record_query_failure("serialization_or_io_error", str(exc))
    finally:
        if conn is not None:
            conn.close()

    if err_file.is_file():
        err_file.unlink(missing_ok=True)

    null_counts_per_col = {c: pos_null_counts[i] for i, c in enumerate(cols)}
    empty_str_per_col = {c: empty_string_counts[i] for i, c in enumerate(cols)}
    meta = {
        "status": "ok",
        "latest_query_succeeded": True,
        "timestamp": utc_now_iso(),
        "database": str(db_path.resolve()),
        "db_sha256_verified_unchanged": True,
        "db_sha256": db_hash_after,
        "sql": sql_clean,
        "raw_columns": raw_cols,
        "columns": cols,
        "duplicate_column_aliases_renamed": duplicate_aliases,
        "row_count": row_count,
        "is_empty_result": row_count == 0,
        "sql_null_counts": null_counts_per_col,
        "empty_string_counts": empty_str_per_col,
        "null_row_ordinals_sample": {k: v for k, v in null_row_samples.items() if v},
        "null_positions_sha256": null_mask_hasher.hexdigest(),
        "typed_rows_preview": typed_preview,
        "output_csv": str(out_path),
        "output_csv_bytes": csv_bytes,
        "output_csv_sha256": csv_sha256,
    }
    atomic_write_json(legacy_prov_file, meta)
    if prov_file != legacy_prov_file:
        atomic_write_json(prov_file, meta)
    if work_dir and work_dir.is_dir():
        _update_evidence_index(work_dir, out_path.parent, sqlite_query_meta=meta)
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Scientific Data Cleaning & Provenance Auditor Toolkit v3.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Checkpoint + unified table inventory + workorder compilation & draft spec")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, required=True)
    p_run.add_argument("--output", type=Path, required=True)
    p_run.add_argument("--spec", type=Path, default=None)
    p_run.add_argument("--inputs", nargs="*", default=None)
    p_run.add_argument("--overwrite-spec", action="store_true", help="Overwrite existing cleaning_spec.json on rerun")
    p_run.add_argument("--publish-auto", action="store_true", help="Publish auto-pass directly to --output")
    p_run.add_argument("--standalone", action="store_true", help="Allow running without a Harbor case.json contract")

    p_pre = sub.add_parser("preflight", help="Validate spec & overlay and report all unresolved rules in one response")
    p_pre.add_argument("--spec", type=Path, required=True)
    p_pre.add_argument("--overlay", type=Path, default=None)
    p_pre.add_argument("--work", type=Path, required=True)
    p_pre.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_pre.add_argument("--inputs", nargs="*", default=None)
    p_pre.add_argument("--standalone", action="store_true")

    p_prof = sub.add_parser("profile", help="Read-only multi-format profile & draft spec synthesis")
    p_prof.add_argument("--input", nargs="+", required=True)
    p_prof.add_argument("--out", type=Path, required=True)

    p_clean = sub.add_parser("clean", help="Stage, verify & atomically publish cleaned generation + evidence index")
    p_clean.add_argument("--spec", type=Path, required=True)
    p_clean.add_argument("--overlay", type=Path, default=None)
    p_clean.add_argument("--work", type=Path, required=True)
    p_clean.add_argument("--output", type=Path, required=True)
    p_clean.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_clean.add_argument("--inputs", nargs="*", default=None)
    p_clean.add_argument("--cleaned-name", type=str, default=None)
    p_clean.add_argument("--allow-ingest-errors", action="store_true")
    p_clean.add_argument("--standalone", action="store_true")

    p_rec = sub.add_parser("reconcile", help="Full-disk verification of CSV, ledgers, digests & quality reports")
    p_rec.add_argument("--cleaned", type=Path, required=True)
    p_rec.add_argument("--report", type=Path, required=True)

    p_sql = sub.add_parser("query-sqlite", help="Streaming read-only SQLite query extractor with provenance")
    p_sql.add_argument("--db", type=Path, required=True)
    p_sql.add_argument("--sql", type=str, required=True)
    p_sql.add_argument("--out", type=Path, required=True)
    p_sql.add_argument("--work", type=Path, default=None)

    sub.add_parser("self-check", help="Check Python runtime & scientific libraries")

    args = ap.parse_args(argv)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "preflight":
        return cmd_preflight(args)
    if args.cmd == "profile":
        return cmd_profile(args)
    if args.cmd == "clean":
        return cmd_clean(args)
    if args.cmd == "reconcile":
        return cmd_reconcile(args)
    if args.cmd == "query-sqlite":
        return cmd_query_sqlite(args)
    if args.cmd == "self-check":
        print(
            json.dumps(
                {"status": "ok", "version": TOOLKIT_VERSION, "environment": _collect_environment_versions()},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
