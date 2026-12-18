#!/usr/bin/env python3
"""Strict Cross-Stage Consistency, Facet Cohort, SQL Replay & Claim Manifest Verifier (v5.0).

v5.0 upgrades addressing Codex v3 P0/P1 audit:
1. `row_accounting_exact`: Verifies step-by-step waterfall continuity and SHA-256 byte parity of BOTH
   `cleaned_dataset.csv` and `aligned_raw_snapshot.csv` under `/app/output/`.
2. `metric_backfill_identity`: Verifies `<!--m:id-->` framing/values, `output/canonical_metrics.json`
   byte parity, `output/claim_manifest.json` (`metric_id` + `evidence_pointer` against
   `pipeline_ledger.json`), and scans prose for unanchored numeric fabrication.
3. `figure_file_verified`: Decodes PNG `IHDR`/`IDAT` zlib stream/`IEND`, parses SVG XML, validates PDF
   `%PDF-` + `/Page` objects + `xref` + `%%EOF`, checks `expected_figure_ids` completeness, verifies
   every `cited_metric_id`, and validates EVERY facet in `fg["facets"]` against its own Stage 3
   `cohort_descriptors` (`n`, `group_counts`, `row_digest`, and `cohort_metric_id`).
4. `sql_query_reproducible`: Verifies `output/sql_execution_log.json` byte parity, read-only SQL, and
   `sql_replay_verified == True` + replay digest parity for ingested SQLite databases.
5. `checkpoint_chain_integrity`: Verifies Stage 1..5 artifact SHA-256s, `upstream_sha256` lineage, and
   active `case_id` match across checkpoints.
6. `exception_boundaries_logged` + 4-dimension outcome report: Separates `execution_status`,
   `contract_validity` (failing on rejected patches, schema errors, case_id mismatch, or enum conflict),
   `required_answer_coverage`, and `evidence_integrity`.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import struct
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from contract_guard import inspect_case_contract, resolve_json_pointer, validate_json_schema

METRIC_SPAN_RE = re.compile(r"<!--m:([^>]+?)-->(.*?)<!--/m-->", re.DOTALL)
UNRESOLVED_TOKEN_RE = re.compile(r"\{\{\s*[A-Za-z0-9_.\-$:]+\s*\}\}")
PNG_IEND_TRAILER = b"IEND\xaeB`\x82"
FLOAT_IN_PROSE_RE = re.compile(r"(?<![A-Za-z0-9_/.#\-])([+-]?\d+\.\d{2,}(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_/.])")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def inspect_png_file(path: Path) -> dict[str, Any]:
    """Verify PNG magic header, IHDR dimensions, valid compressed IDAT stream, and IEND trailer."""
    if not path.is_file():
        return {"valid": False, "reason": "file_missing"}
    raw = path.read_bytes()
    if len(raw) < 45:
        return {"valid": False, "reason": "file_too_small", "bytes": len(raw)}
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return {"valid": False, "reason": "invalid_png_magic"}
    if raw[12:16] != b"IHDR":
        return {"valid": False, "reason": "missing_ihdr_chunk"}
    if not raw.endswith(PNG_IEND_TRAILER):
        return {"valid": False, "reason": "truncated_png_missing_iend"}
    width, height = struct.unpack(">II", raw[16:24])

    # Walk PNG chunks and decompress IDAT stream to verify real raster payload integrity
    pos = 8
    idat_parts: list[bytes] = []
    saw_iend = False
    try:
        while pos + 8 <= len(raw):
            c_len = struct.unpack(">I", raw[pos : pos + 4])[0]
            c_type = raw[pos + 4 : pos + 8]
            c_data_end = pos + 8 + c_len
            if c_data_end + 4 > len(raw):
                return {"valid": False, "reason": "corrupt_chunk_length"}
            if c_type == b"IDAT":
                idat_parts.append(raw[pos + 8 : c_data_end])
            elif c_type == b"IEND":
                saw_iend = True
                break
            pos = c_data_end + 4
        if not saw_iend or not idat_parts:
            return {"valid": False, "reason": "missing_idat_or_iend"}
        decompressed = zlib.decompress(b"".join(idat_parts))
        if len(decompressed) < height:
            return {"valid": False, "reason": "decompressed_idat_too_small"}
    except Exception as exc:
        return {"valid": False, "reason": f"png_decode_error:{exc}"}

    return {"valid": True, "width": int(width), "height": int(height), "bytes": len(raw)}


def inspect_svg_file(path: Path) -> tuple[bool, str | None]:
    """Parse SVG as complete well-formed XML and verify non-empty root svg element."""
    if not path.is_file():
        return False, "file_missing"
    try:
        raw_txt = path.read_text(encoding="utf-8")
        root = ET.fromstring(raw_txt)
        tag = root.tag.lower()
        if not (tag == "svg" or tag.endswith("}svg")):
            return False, f"unexpected_root_tag:{root.tag}"
        if len(list(root)) == 0:
            return False, "empty_svg_dom"
        return True, None
    except Exception as exc:
        return False, f"svg_xml_parse_error:{exc}"


def inspect_pdf_file(path: Path) -> tuple[bool, str | None]:
    """Verify PDF header, `/Type /Page` object structure, `startxref`, and `%%EOF` trailer."""
    if not path.is_file():
        return False, "file_missing"
    raw = path.read_bytes()
    if len(raw) < 250:
        return False, f"pdf_too_small:{len(raw)}"
    if not raw[:16].startswith(b"%PDF-"):
        return False, "invalid_pdf_header"
    if b"%%EOF" not in raw[-512:]:
        return False, "missing_pdf_eof_trailer"
    if b"startxref" not in raw[-1024:]:
        return False, "missing_pdf_startxref"
    if (b"/Type /Page" not in raw) and (b"/Type/Page" not in raw):
        return False, "missing_pdf_page_object"
    return True, None


def count_csv_data_rows(csv_path: Path) -> int:
    if not csv_path.is_file():
        return -1
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        try:
            next(reader)
        except StopIteration:
            return 0
        return sum(1 for _ in reader)


def _load_json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, f"Missing file: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, f"JSON root is not object in {path}"
        return data, None
    except Exception as exc:
        return None, f"Invalid JSON in {path}: {exc}"


def _scan_unanchored_report_numbers(rtext: str, metrics_store: dict[str, Any]) -> list[str]:
    """Detect unanchored multi-decimal summary numbers in narrative prose that drift from canonical_metrics.json."""
    known_vals: list[float] = []
    for ent in metrics_store.values():
        if isinstance(ent, dict) and isinstance(ent.get("value"), (int, float)) and not isinstance(ent.get("value"), bool):
            fv = float(ent["value"])
            if math.isfinite(fv):
                known_vals.append(fv)
    if not known_vals:
        return []

    # Remove fenced code blocks (JSON sensitivity dumps), anchored spans, and inline code literals
    stripped = re.sub(r"```.*?```", " ", rtext, flags=re.DOTALL)
    stripped = METRIC_SPAN_RE.sub(" ", stripped)
    stripped = re.sub(r"`[^`\n]*`", " ", stripped)

    exempt = {0.05, 0.01, 0.001, 0.95, 1.50, 3.50, 95.0, 100.0}
    drift: list[str] = []
    for line in stripped.splitlines():
        ls = line.strip()
        # Focus on narrative sentences (skip markdown table rows where raw formatting like p-val or bounds may appear)
        if not ls or ls.startswith("|") or ls.startswith("#"):
            continue
        for m in FLOAT_IN_PROSE_RE.finditer(ls):
            try:
                fv = float(m.group(1))
            except ValueError:
                continue
            if fv in exempt:
                continue
            matched = any(
                (abs(fv - kv) <= max(1e-3, abs(kv) * 2e-3))
                for kv in known_vals
            )
            if not matched:
                drift.append(f"Unanchored prose number {m.group(1)!r} not backed by canonical_metrics.json in: {ls[:90]}")
    return drift


def _verify_cv_replay(ols, clean_csv):
    """Read the published rows independently, check group splits, recompute pooled loss."""
    mc=(ols or {}).get("model_comparison") or {}
    if not mc:
        return {"passed":True,"applicable":False}
    idx=mc.get("held_out_index") or {}
    keys=idx.get("source_index",[])
    folds=idx.get("fold",[])
    if not keys or len(keys)!=len(set(keys)) or len(folds)!=len(keys) or keys!=ols["fitted_orig_row_indices"]:
        raise ValueError("invalid or duplicate prediction locators")
    if set(folds)!=set(range(1,mc["cv_folds"]+1)) or not idx.get("feature_columns"):
        raise ValueError("incomplete fold partition")
    with clean_csv.open(encoding="utf-8-sig", newline="") as fh:
        rows={int(r["_orig_row_index"]):r for r in csv.DictReader(fh)}
    seen={}
    for i,f in zip(keys,folds):
        group=tuple(float(rows[i][c]) for c in idx["feature_columns"])
        if seen.setdefault(group,f)!=f:
            raise ValueError("composition occurs in multiple folds")
    truth=[float(rows[i][ols["target"]]) for i in keys]
    checked=[]
    for model in mc["models"]:
        pred=model.get("held_out_predictions",[])
        if len(pred)!=len(truth):
            raise ValueError("prediction vector length mismatch")
        if model.get("held_out_cv_rmse") is None:
            if mc["selected_best_cv_model"]==model["model_id"]:
                raise ValueError("unsupported model selected")
            continue
        loss=[abs(y-float(x)) for x,y in zip(pred,truth)]
        rmse=math.sqrt(math.fsum(q*q for q in loss)/len(loss))
        mae=math.fsum(loss)/len(loss)
        if not all(math.isclose(a,b,rel_tol=1e-8,abs_tol=1e-8) for a,b in
                   [(rmse,model["held_out_cv_rmse"]),(mae,model["held_out_cv_mae"])]):
            raise ValueError("loss replay failed for "+model["model_id"])
        for rec in model["folds"]:
            vals=[z for z,f in zip(loss,folds) if f==rec["fold"]]
            if len(vals)!=rec["n_test"] or rec["train_rank"]!=rec["parameters"] or rec["group_overlap"]:
                raise ValueError("inconsistent fold diagnostics")
            if not math.isclose(math.sqrt(math.fsum(v*v for v in vals)/len(vals)),rec["rmse"],rel_tol=1e-8,abs_tol=1e-8):
                raise ValueError("fold loss mismatch")
        checked.append(model["model_id"])
    return {"passed":True,"applicable":True,"held_out_n":len(keys),"distinct_groups":len(seen),"models_replayed":checked}


def verify_pipeline_consistency(
    work_dir: Path,
    output_dir: Path,
    require_stage5_checkpoint: bool = False,
    case_path: Path | None = None,
) -> dict[str, Any]:
    checks: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    warnings: list[str] = []

    spec = inspect_case_contract(case_path) if (case_path and case_path.is_file()) else None
    expected_case_id = spec["case_id"] if spec else None

    s1, e1 = _load_json(work_dir / "stage1" / "stage1_field_alignment.json")
    s1_sql, e1_sql = _load_json(work_dir / "stage1" / "sql_execution_log.json")
    s2, e2 = _load_json(work_dir / "stage2" / "stage2_cleaning_ledger.json")
    s3, e3 = _load_json(work_dir / "stage3" / "stage3_stats_results.json")
    cm, e_cm = _load_json(work_dir / "stage3" / "canonical_metrics.json")
    s4, e4 = _load_json(work_dir / "stage4" / "plot_manifest.json")

    for err in (e1, e1_sql, e2, e3, e_cm, e4):
        if err:
            errors.append(err)

    if expected_case_id is not None and cm and cm.get("case_id") != expected_case_id:
        errors.append(f"Stale work_dir detected: canonical_metrics case_id={cm.get('case_id')!r} != active case_id={expected_case_id!r}")

    try:
        checks["cv_prediction_replay"]=_verify_cv_replay((s3 or {}).get("ols_regression"),output_dir/"cleaned_dataset.csv")
    except (OSError,ValueError,KeyError,TypeError,IndexError,ZeroDivisionError,OverflowError) as error:
        checks["cv_prediction_replay"]={"passed":False, "reason":str(error)}
        errors.append("Grouped-CV verification failed: "+str(error))

    # 1. Row accounting exactness, step-by-step transition continuity, and work/output CSV byte parity
    row_check: dict[str, Any] = {"passed": False}
    if s1 and s2 and s3:
        s1_raw = int(s1.get("raw_row_count", -1))
        s2_raw = int(s2.get("raw_row_count", -2))
        s2_dropped = int(s2.get("total_dropped_n", 0))
        s2_cleaned = int(s2.get("cleaned_row_count", -3))
        s3_analyzed = int(s3.get("analyzed_row_count", -4))

        work_raw_csv = work_dir / "stage1" / "aligned_raw_snapshot.csv"
        out_raw_csv = output_dir / "aligned_raw_snapshot.csv"
        raw_csv_hash_match = bool(work_raw_csv.is_file() and out_raw_csv.is_file() and sha256_file(work_raw_csv) == sha256_file(out_raw_csv))

        work_csv = work_dir / "stage2" / "cleaned_data.csv"
        out_csv = output_dir / "cleaned_dataset.csv"
        work_csv_rows = count_csv_data_rows(work_csv)
        out_csv_exists = out_csv.is_file()
        out_csv_rows = count_csv_data_rows(out_csv) if out_csv_exists else -1
        csv_hash_match = bool(work_csv.is_file() and out_csv_exists and sha256_file(work_csv) == sha256_file(out_csv))

        steps = [st for st in s2.get("steps", []) if isinstance(st, dict)]
        step_delta_sum = sum(int(st.get("dropped_n", 0)) for st in steps)
        transitions_ok = len(steps) > 0
        prev_after = s2_raw
        for st in steps:
            b_n = int(st.get("before_n", -1))
            d_n = int(st.get("dropped_n", -1))
            a_n = int(st.get("after_n", -1))
            if b_n != prev_after or (b_n - d_n) != a_n or d_n < 0:
                transitions_ok = False
                break
            prev_after = a_n
        if steps and prev_after != s2_cleaned:
            transitions_ok = False

        eq_ok = (
            s1_raw == s2_raw
            and (s2_raw - s2_dropped) == s2_cleaned
            and step_delta_sum == s2_dropped
            and transitions_ok
            and s2_cleaned == s3_analyzed
            and out_csv_exists
            and csv_hash_match
            and raw_csv_hash_match
            and (s2_cleaned == work_csv_rows or (s2_cleaned == 0 and work_csv_rows == 0))
            and (s2_cleaned == out_csv_rows or (s2_cleaned == 0 and out_csv_rows == 0))
        )
        row_check = {
            "passed": eq_ok,
            "raw_n": s1_raw,
            "dropped_n": s2_dropped,
            "step_delta_sum": step_delta_sum,
            "transitions_continuous": transitions_ok,
            "cleaned_n": s2_cleaned,
            "analyzed_n": s3_analyzed,
            "work_csv_rows": work_csv_rows,
            "output_csv_rows": out_csv_rows,
            "csv_sha256_identical": csv_hash_match,
            "raw_snapshot_sha256_identical": raw_csv_hash_match,
        }
        if not eq_ok:
            errors.append(f"Row accounting or output CSV byte parity failed: {row_check}")
    checks["row_accounting_exact"] = row_check

    from csv_replay import verify_table
    try:
        checks["descriptive_csv_replay"] = verify_table(output_dir, s3 or {}, s4 or {})
    except (ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        checks["descriptive_csv_replay"] = {"passed": False, "reason": str(exc)}
        errors.append("Descriptive replay failed: " + str(exc))

    # 2. Metric backfill identity, claim_manifest.json verification & unanchored prose drift audit
    report_path = output_dir / "analysis_report.md"
    out_cm_path = output_dir / "canonical_metrics.json"
    claim_manifest_path = output_dir / "claim_manifest.json"
    ledger_path = output_dir / "pipeline_ledger.json"
    backfill_check: dict[str, Any] = {"passed": False, "tokens_checked": 0, "mismatches": []}
    if not report_path.is_file():
        errors.append(f"Missing report artifact: {report_path}")
    elif cm:
        out_cm_identical = bool(
            out_cm_path.is_file()
            and sha256_file(out_cm_path) == sha256_file(work_dir / "stage3" / "canonical_metrics.json")
        )
        if not out_cm_identical:
            errors.append("output/canonical_metrics.json missing or differs from stage3/canonical_metrics.json")
        rtext = report_path.read_text(encoding="utf-8")
        unresolved = UNRESOLVED_TOKEN_RE.findall(rtext)
        if unresolved:
            errors.append(f"Unresolved template tokens in analysis_report.md: {unresolved[:5]}")

        open_tag_count = rtext.count("<!--m:")
        close_tag_count = rtext.count("<!--/m-->")
        spans = METRIC_SPAN_RE.findall(rtext)
        tag_framing_ok = open_tag_count == len(spans) == close_tag_count
        if not tag_framing_ok:
            errors.append(
                f"Malformed metric anchor tags in report: open={open_tag_count}, matched={len(spans)}, close={close_tag_count}"
            )

        metrics_store = cm.get("metrics", {})
        mismatches: list[dict[str, Any]] = []
        anchored_ids_in_report: set[str] = set()
        for mid, rendered_val in spans:
            anchored_ids_in_report.add(mid)
            rendered_clean = rendered_val.strip()
            entry = metrics_store.get(mid)
            if not isinstance(entry, dict):
                mismatches.append({"metric_id": mid, "issue": "unknown_metric_id", "rendered": rendered_clean})
                continue
            expected_fmt = str(entry.get("formatted", "")).strip()
            if rendered_clean != expected_fmt:
                mismatches.append({"metric_id": mid, "expected": expected_fmt, "rendered": rendered_clean})

        prose_drift = _scan_unanchored_report_numbers(rtext, metrics_store)
        if prose_drift:
            errors.append(f"Unanchored prose numbers detected in analysis_report.md: {prose_drift[:3]}")

        # Verify claim_manifest.json against canonical_metrics.json, report anchors, and pipeline_ledger.json
        claim_doc, claim_err = _load_json(claim_manifest_path)
        ledger_doc, _ = _load_json(ledger_path) if ledger_path.is_file() else (None, None)
        claim_errors: list[str] = []
        claims_verified_n = 0
        if claim_err or not claim_doc:
            claim_errors.append(f"Missing or invalid output/claim_manifest.json: {claim_err}")
        else:
            if expected_case_id is not None and claim_doc.get("case_id") != expected_case_id:
                claim_errors.append(f"claim_manifest case_id {claim_doc.get('case_id')!r} != {expected_case_id!r}")
            claims_list = claim_doc.get("claims", [])
            if not isinstance(claims_list, list) or len(claims_list) < 3:
                claim_errors.append("claim_manifest.json must contain >= 3 structured claims.")
            else:
                for cl in claims_list:
                    if not isinstance(cl, dict):
                        continue
                    cid_m = str(cl.get("metric_id", ""))
                    eptr = str(cl.get("evidence_pointer", ""))
                    m_ent = metrics_store.get(cid_m)
                    if not isinstance(m_ent, dict):
                        claim_errors.append(f"Claim '{cl.get('claim_id')}' references missing metric_id '{cid_m}'")
                        continue
                    if cl.get("require_in_report", True) and cid_m not in anchored_ids_in_report:
                        claim_errors.append(f"Required headline claim metric '{cid_m}' missing from analysis_report.md anchors")
                    if ledger_doc is not None and eptr:
                        ptr_ok, _ = resolve_json_pointer(ledger_doc, eptr)
                        if not ptr_ok:
                            claim_errors.append(f"Claim '{cl.get('claim_id')}' evidence_pointer '{eptr}' missing in pipeline_ledger.json")
                            continue
                    claims_verified_n += 1
        if claim_errors:
            errors.extend(claim_errors[:5])

        ok_bf = (
            out_cm_identical
            and tag_framing_ok
            and len(unresolved) == 0
            and len(mismatches) == 0
            and len(prose_drift) == 0
            and len(claim_errors) == 0
            and len(spans) >= 3
        )
        if len(spans) < 3:
            errors.append(f"Report contains too few canonical metric anchors ({len(spans)} found).")
        if mismatches:
            errors.append(f"Metric backfill mismatches detected: {mismatches[:5]}")
        backfill_check = {
            "passed": ok_bf,
            "tokens_checked": len(spans),
            "claims_verified": claims_verified_n,
            "tag_framing_exact": tag_framing_ok,
            "exported_store_identical": out_cm_identical,
            "unresolved_placeholders": len(unresolved),
            "unanchored_prose_drift": prose_drift,
            "claim_errors": claim_errors,
            "mismatches": mismatches,
        }
    checks["metric_backfill_identity"] = backfill_check

    # 3. Figure file integrity (PNG IDAT decode, SVG XML, PDF /Page + xref + EOF) & Per-Facet Cohort Alignment
    fig_check: dict[str, Any] = {"passed": False, "figures_verified": 0, "facets_verified": 0, "details": []}
    if s4 and cm and s3:
        metrics_store = cm.get("metrics", {})
        cohorts_store = s3.get("cohort_descriptors", {})
        figs = s4.get("figures", [])
        expected_fig_ids = s4.get("expected_figure_ids", [])
        skipped_reason = s4.get("skipped_reason")
        cleaned_n_val = int(s2.get("cleaned_row_count", 0)) if s2 else 0
        num_feats_n = len(s3.get("roles", {}).get("numeric_features", []))

        # Verify expected figures based on Stage 3 analytical topology (even if manifest was tampered!)
        topo_expected_min = 0
        if cleaned_n_val >= 2 and num_feats_n >= 1:
            if s3.get("group_comparisons"):
                topo_expected_min = 3  # Z-profile + raw distributions + quality audit
            elif s3.get("ols_regression"):
                topo_expected_min = 3 if (s3.get("correlations") or s3.get("age_strata_summary")) else 2
            else:
                topo_expected_min = 2

        if not figs and skipped_reason and (cleaned_n_val < 2 or num_feats_n == 0):
            fig_check = {"passed": True, "figures_verified": 0, "facets_verified": 0, "skipped_reason": skipped_reason, "details": []}
        else:
            present_ids = [str(fg.get("figure_id", "")) for fg in figs if isinstance(fg, dict)]
            missing_expected_figs = [fid for fid in expected_fig_ids if fid not in present_ids]
            all_figs_ok = len(figs) >= max(1, topo_expected_min) and len(missing_expected_figs) == 0
            if missing_expected_figs or len(figs) < max(1, topo_expected_min):
                errors.append(
                    f"Expected figure set incomplete: present={present_ids}, expected={expected_fig_ids}, min_for_topology={topo_expected_min}"
                )

            fig_details: list[dict[str, Any]] = []
            total_facets_verified = 0
            for fg in figs:
                if not isinstance(fg, dict):
                    continue
                png_p = Path(str(fg.get("png_path", "")))
                svg_p = Path(str(fg.get("svg_path", "")))
                pdf_str = str(fg.get("pdf_path", "")).strip()
                png_info = inspect_png_file(png_p)
                svg_ok, svg_err = inspect_svg_file(svg_p)
                pdf_ok, pdf_err = inspect_pdf_file(Path(pdf_str)) if pdf_str else (False, "pdf_path_missing_in_manifest")
                plotted_n = int(fg.get("plotted_n", -1))
                expected_n = int(fg.get("expected_valid_n", -2))

                cohort_mid = str(fg.get("cohort_metric_id", ""))
                canonical_cohort_n = (
                    int(metrics_store[cohort_mid]["value"])
                    if cohort_mid and isinstance(metrics_store.get(cohort_mid), dict)
                    else None
                )
                canonical_match = canonical_cohort_n is not None and plotted_n == canonical_cohort_n

                # Verify all cited_metric_ids exist in canonical_metrics.json!
                cited_ids = fg.get("cited_metric_ids", [])
                missing_cited = [mid for mid in cited_ids if not isinstance(metrics_store.get(str(mid)), dict)]

                gcounts = fg.get("group_counts", {})
                group_sum_ok = True
                if isinstance(gcounts, dict) and gcounts:
                    group_sum_ok = sum(int(v) for v in gcounts.values()) == plotted_n

                # Per-facet cohort descriptor verification!
                facets = fg.get("facets", [])
                facet_errors: list[str] = []
                if not isinstance(facets, list) or len(facets) == 0:
                    facet_errors.append("missing_facets_manifest")
                else:
                    for fc_item in facets:
                        if not isinstance(fc_item, dict):
                            continue
                        fc_id = str(fc_item.get("facet_id", ""))
                        c_id = str(fc_item.get("cohort_id", ""))
                        c_mid = str(fc_item.get("cohort_metric_id", ""))
                        f_pn = int(fc_item.get("plotted_n", -1))
                        f_en = int(fc_item.get("expected_n", -2))
                        desc_obj = cohorts_store.get(c_id)
                        if not isinstance(desc_obj, dict):
                            facet_errors.append(f"{fc_id}:unknown_cohort_id:{c_id}")
                            continue
                        if f_pn != int(desc_obj.get("n", -3)) or f_pn != f_en:
                            facet_errors.append(f"{fc_id}:n_mismatch(plotted={f_pn},cohort={desc_obj.get('n')},expected={f_en})")
                        if not isinstance(metrics_store.get(c_mid), dict) or int(metrics_store[c_mid]["value"]) != f_pn:
                            facet_errors.append(f"{fc_id}:metric_mismatch({c_mid})")
                        f_dig = str(fc_item.get("plotted_row_digest", ""))
                        d_dig = str(desc_obj.get("row_digest", ""))
                        if f_dig and d_dig and f_dig != d_dig:
                            facet_errors.append(f"{fc_id}:row_digest_mismatch({f_dig}!={d_dig})")
                        fg_cnts = fc_item.get("group_counts", {})
                        if isinstance(fg_cnts, dict) and fg_cnts:
                            if sum(int(v) for v in fg_cnts.values()) != f_pn:
                                facet_errors.append(f"{fc_id}:facet_group_sum_mismatch")
                            exp_gcnts = desc_obj.get("group_counts")
                            if isinstance(exp_gcnts, dict) and exp_gcnts and fg_cnts != exp_gcnts:
                                facet_errors.append(f"{fc_id}:facet_group_counts_differ_from_stage3")
                        total_facets_verified += 1

                dims_ok = bool(
                    png_info.get("valid")
                    and int(png_info.get("width", 0)) >= 900
                    and int(png_info.get("height", 0)) >= 500
                )
                this_ok = (
                    dims_ok
                    and svg_ok
                    and pdf_ok
                    and plotted_n == expected_n
                    and canonical_match
                    and group_sum_ok
                    and len(missing_cited) == 0
                    and len(facet_errors) == 0
                )
                if not this_ok:
                    all_figs_ok = False
                    errors.append(
                        f"Figure verification failed for {fg.get('figure_id')}: "
                        f"png={png_info}, svg_ok={svg_ok} ({svg_err}), pdf_ok={pdf_ok} ({pdf_err}), "
                        f"plotted_n={plotted_n}, expected_n={expected_n}, "
                        f"canonical_cohort=({cohort_mid}:{canonical_cohort_n}), group_sum_ok={group_sum_ok}, "
                        f"missing_cited={missing_cited}, facet_errors={facet_errors[:4]}"
                    )
                fig_details.append(
                    {
                        "figure_id": fg.get("figure_id"),
                        "passed": this_ok,
                        "png": png_info,
                        "svg_valid": svg_ok,
                        "pdf_valid": pdf_ok,
                        "plotted_n": plotted_n,
                        "cohort_metric_id": cohort_mid,
                        "canonical_cohort_n": canonical_cohort_n,
                        "group_sum_ok": group_sum_ok,
                        "facets_count": len(facets) if isinstance(facets, list) else 0,
                        "missing_cited_metrics": missing_cited,
                        "facet_errors": facet_errors,
                    }
                )
            fig_check = {
                "passed": all_figs_ok,
                "figures_verified": len(fig_details),
                "facets_verified": total_facets_verified,
                "details": fig_details,
            }
    checks["figure_file_verified"] = fig_check

    # 4. SQL query reproducibility & exact replay parity audit
    sql_check: dict[str, Any] = {"passed": False, "sqlite_sources": 0, "queries_logged": 0}
    if s1 and s1_sql:
        out_sql_path = output_dir / "sql_execution_log.json"
        work_sql_path = work_dir / "stage1" / "sql_execution_log.json"
        sql_exported_match = bool(out_sql_path.is_file() and work_sql_path.is_file() and sha256_file(out_sql_path) == sha256_file(work_sql_path))
        if not sql_exported_match:
            errors.append("output/sql_execution_log.json missing or differs from work/stage1/sql_execution_log.json")

        sqlite_primary = [
            src for src in s1.get("sources_loaded", []) if isinstance(src, dict) and src.get("kind") == "sqlite"
        ]
        dbs = s1_sql.get("databases", [])
        queries = s1_sql.get("executed_queries", [])
        attempted = s1_sql.get("attempted_queries", queries)
        sql_ok = sql_exported_match
        if sqlite_primary and not dbs:
            sql_ok = False
            errors.append("SQLite source was ingested as primary authority but sql_execution_log.json has 0 database records.")
        if sqlite_primary and int(s1.get("raw_row_count", 0)) > 0:
            db0 = dbs[0] if (isinstance(dbs, list) and dbs) else {}
            if not db0.get("sql_replay_verified"):
                sql_ok = False
                errors.append("Primary SQLite ingestion lacks sql_replay_verified=True parity proof.")
            if int(db0.get("replay_row_count", -1)) != int(s1.get("raw_row_count", -2)):
                sql_ok = False
                errors.append(
                    f"SQLite replay row count ({db0.get('replay_row_count')}) != Stage 1 raw_row_count ({s1.get('raw_row_count')})."
                )
        for q in list(queries) + list(attempted):
            if isinstance(q, dict):
                sql_txt = str(q.get("sql", "")).strip().upper()
                if q.get("blocked"):
                    continue
                if sql_txt and not (sql_txt.startswith("SELECT") or sql_txt.startswith("WITH") or sql_txt.startswith("PRAGMA")):
                    sql_ok = False
                    errors.append(f"Non-read-only SQL detected in execution log: {sql_txt[:60]}")
        sql_check = {
            "passed": sql_ok,
            "exported_log_identical": sql_exported_match,
            "sqlite_sources": len(dbs) if isinstance(dbs, list) else 0,
            "queries_logged": len(queries) if isinstance(queries, list) else 0,
            "sql_replay_verified": bool(dbs[0].get("sql_replay_verified")) if (isinstance(dbs, list) and dbs) else None,
        }
    checks["sql_query_reproducible"] = sql_check

    # 5. Checkpoint chain SHA-256 & upstream->output lineage verification
    ckpt_dir = work_dir / "checkpoints"
    expected_stages = [
        "stage_1_ingest_align.json",
        "stage_2_clean_audit.json",
        "stage_3_stats_infer.json",
        "stage_4_visualize.json",
    ]
    if require_stage5_checkpoint:
        expected_stages.append("stage_5_report_verify.json")
    ckpt_ok = True
    verified_stages: list[str] = []
    prev_output_sha: str | None = None
    for idx_st, fn in enumerate(expected_stages, start=1):
        cp, cerr = _load_json(ckpt_dir / fn)
        if cerr or not cp:
            ckpt_ok = False
            errors.append(f"Checkpoint missing or unreadable: {fn} ({cerr})")
            prev_output_sha = None
            continue
        if expected_case_id is not None and cp.get("case_id") is not None and cp.get("case_id") != expected_case_id:
            ckpt_ok = False
            errors.append(f"Checkpoint {fn} belongs to case_id={cp.get('case_id')!r}, expected {expected_case_id!r}")
        if cp.get("status") not in ("completed", "completed_with_warnings"):
            ckpt_ok = False
            errors.append(f"Checkpoint {fn} status is {cp.get('status')}")
            prev_output_sha = None
            continue
        hashes = cp.get("artifact_hashes", {})
        if not isinstance(hashes, dict) or len(hashes) == 0:
            ckpt_ok = False
            errors.append(f"Checkpoint {fn} has empty artifact_hashes.")
            prev_output_sha = None
            continue
        if idx_st > 1 and prev_output_sha is not None:
            if cp.get("upstream_sha256") != prev_output_sha:
                ckpt_ok = False
                errors.append(
                    f"Checkpoint chain link broken at {fn}: upstream_sha256={cp.get('upstream_sha256')} != prev={prev_output_sha}"
                )
        for apath_str, expected_hash in hashes.items():
            ap = Path(apath_str)
            if not ap.is_file():
                ckpt_ok = False
                errors.append(f"Checkpoint artifact missing on disk: {ap}")
            else:
                actual_hash = sha256_file(ap)
                if actual_hash != expected_hash:
                    ckpt_ok = False
                    errors.append(f"SHA-256 mismatch for {ap.name} in {fn}")
        raw_h = json.dumps(hashes, sort_keys=True, ensure_ascii=False).encode("utf-8")
        recomputed_out_sha = hashlib.sha256(raw_h).hexdigest()
        if cp.get("output_sha256") != recomputed_out_sha:
            ckpt_ok = False
            errors.append(f"Checkpoint {fn} output_sha256 disagrees with its artifact_hashes digest.")
        prev_output_sha = str(cp.get("output_sha256"))
        verified_stages.append(fn)

    checks["checkpoint_chain_integrity"] = {
        "passed": ckpt_ok,
        "verified_checkpoints": verified_stages,
    }

    # 6. Exception disclosure, patch disposition & 4-dimension Harbor result.json contract validation
    all_exceptions: list[dict[str, Any]] = []
    for st_doc in (s1, s2, s3, s4):
        if isinstance(st_doc, dict) and isinstance(st_doc.get("exceptions"), list):
            for ex in st_doc["exceptions"]:
                if isinstance(ex, dict):
                    all_exceptions.append(ex)

    has_error_exception = any(str(ex.get("severity", "")).lower() == "error" for ex in all_exceptions)
    cleaned_n_final = int(s2.get("cleaned_row_count", 0)) if s2 else 0
    num_feats_final = len(s3.get("descriptives", {})) if s3 else 0
    execution_status = "partial" if (has_error_exception or cleaned_n_final == 0 or num_feats_final == 0) else "success"

    disclosure_ok = True
    if all_exceptions and report_path.is_file():
        rtext = report_path.read_text(encoding="utf-8")
        for ex in all_exceptions:
            code = str(ex.get("code", ""))
            if code and code not in rtext:
                disclosure_ok = False
                errors.append(f"Exception code '{code}' missing from analysis_report.md disclosure.")

    result_path = output_dir / "result.json"
    seal_rep, _ = _load_json(work_dir / "stage5_seal_report.json")
    result_schema_errors: list[str] = []
    patch_rejected = False
    patch_rejected_reason: str | None = None
    status_enum_conflict = False
    required_answer_coverage = True
    unresolved_required_fields: list[str] = []

    if seal_rep:
        pdisp = seal_rep.get("patch_disposition", {})
        if isinstance(pdisp, dict) and pdisp.get("rejected"):
            patch_rejected = True
            patch_rejected_reason = str(pdisp.get("reason", "patch_rejected"))
            disclosure_ok = False
            errors.append(f"agent_patch.json was REJECTED and cannot pass verification: {patch_rejected_reason}")
        if seal_rep.get("status_enum_conflict"):
            status_enum_conflict = True
            disclosure_ok = False
            errors.append("Contract status enum conflicted with honest non-success execution status (SCHEMA_STATUS_ENUM_CONFLICT).")
        required_answer_coverage = bool(seal_rep.get("required_answer_coverage", True))
        unresolved_required_fields = list(seal_rep.get("unresolved_required_fields", []))

    if require_stage5_checkpoint or result_path.is_file():
        res_doc, res_err = _load_json(result_path)
        if res_err or not res_doc:
            if require_stage5_checkpoint:
                disclosure_ok = False
                errors.append(f"Missing or invalid output/result.json: {res_err}")
        else:
            if expected_case_id is not None and "case_id" in res_doc and res_doc.get("case_id") != expected_case_id:
                disclosure_ok = False
                errors.append(f"result.json case_id={res_doc.get('case_id')!r} != active case_id={expected_case_id!r}")
            if spec and spec.get("json_schema"):
                result_schema_errors = validate_json_schema(res_doc, spec["json_schema"], "$", spec["json_schema"])
                if result_schema_errors:
                    disclosure_ok = False
                    errors.append(f"result.json violated case output_contract schema: {result_schema_errors[:5]}")
            if all_exceptions and "uncertainty" in res_doc:
                u_val = res_doc.get("uncertainty")
                if isinstance(u_val, list) and len(u_val) == 0:
                    disclosure_ok = False
                    errors.append("Exceptions occurred during execution, but result.json['uncertainty'] is empty.")

    contract_validity = (len(result_schema_errors) == 0) and (not patch_rejected) and (not status_enum_conflict) and disclosure_ok

    checks["exception_boundaries_logged"] = {
        "passed": disclosure_ok,
        "total_exceptions_logged": len(all_exceptions),
        "result_schema_errors": result_schema_errors,
        "patch_rejected": patch_rejected,
        "patch_rejected_reason": patch_rejected_reason,
        "status_enum_conflict": status_enum_conflict,
    }

    evidence_integrity = all(c.get("passed", False) for c in checks.values()) and len(errors) == 0
    complete_and_verified = (
        execution_status == "success"
        and contract_validity
        and required_answer_coverage
        and evidence_integrity
    )

    return {
        "passed": evidence_integrity and contract_validity,
        "complete_and_verified": complete_and_verified,
        "dimensions": {
            "execution_status": execution_status,
            "contract_validity": contract_validity,
            "required_answer_coverage": required_answer_coverage,
            "evidence_integrity": evidence_integrity,
        },
        "unresolved_required_fields": unresolved_required_fields,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify cross-stage scientific pipeline consistency (v5)")
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--case", type=Path, default=None)
    ap.add_argument("--require-stage5-checkpoint", action="store_true")
    ap.add_argument("--require-complete-answers", action="store_true")
    args = ap.parse_args()
    case_p = args.case if args.case and args.case.is_file() else (Path("/input/case.json") if Path("/input/case.json").is_file() else None)
    res = verify_pipeline_consistency(
        args.work,
        args.output,
        require_stage5_checkpoint=args.require_stage5_checkpoint,
        case_path=case_p,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    dims = res.get("dimensions", {})
    if not dims.get("contract_validity", False):
        return 2
    if not res["passed"]:
        return 1
    if args.require_complete_answers and not dims.get("required_answer_coverage", False):
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
