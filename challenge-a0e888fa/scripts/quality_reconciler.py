#!/usr/bin/env python3
"""Mathematical Quality Report Generator, Full-Disk Artifact Reconciler & Stratum Plotter (v3.0).

Guarantees 100% numerical, structural, and per-record identity across ALL released disk files:
- `cleaned_data.csv` (or custom `output_csv_name`) & `cleaned_data_annotated.csv`
- `raw_snapshot.jsonl`, `cell_provenance_ledger.jsonl`, `conversion_ledger.json`,
  `duplicate_resolution.json`, `qc_findings.json`, `table_coverage.json`, `input_manifest.json`,
  `applied_cleaning_spec.json`
- `quality_report.json` and `quality_report.md` (full Row Accounting & 14-column Field Inventory parity)
- Raw input SHA-256 immutability (`inputs_unmodified == True`)
- Optional compact stratum evidence plot (`stratum_evidence_plot.svg` / `.png`) with published points,
  explicitly labeled `± dispersion`, direction-aware censor markers (`<LOD`, `>ULOQ`), and row denominators.
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import re
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

from cleaning_engine import WORKING_DECIMAL_PREC
from contract_guard import atomic_write_json, serialize_strict_json, utc_now_iso
from ingest_profiler import extract_markdown_tables, parse_bool_token, sha256_file, verify_input_immutability


def _esc_md(val: Any) -> str:
    return str(val).replace("|", "\\|")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _format_companion_censor_cell(rb: dict[str, Any], base_col: str) -> str:
    cl = rb["censor_limits"].get(base_col)
    op = rb["censor_ops"].get(base_col) or ""
    if cl is not None:
        return f"{op}{cl}"
    cmeta = rb.get("censor_meta", {}).get(base_col)
    if isinstance(cmeta, dict) and cmeta.get("token"):
        return str(cmeta["token"])
    return ""


def _write_optional_contract_exports(
    cleaning_result: dict[str, Any],
    output_dir: Path,
    contract_exports: dict[str, Any],
    reconciliation_payload: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Export contract-requested `cleaning_log`, `quarantined_rows`, or `reconciliation_report` files."""
    exported: dict[str, str] = {}
    if not isinstance(contract_exports, dict):
        return exported

    def _safe_rel_export(rel_name: str) -> Path:
        clean_n = str(rel_name).strip()
        p = Path(clean_n)
        if not clean_n or p.is_absolute() or ".." in p.parts:
            raise ValueError(f"Unsafe contract_exports path '{rel_name}'")
        out_res = output_dir.resolve()
        tgt = (out_res / p).resolve()
        if out_res not in tgt.parents and tgt.parent != out_res:
            raise ValueError(f"contract_exports path '{rel_name}' escapes output_dir")
        tgt.parent.mkdir(parents=True, exist_ok=True)
        return tgt

    if contract_exports.get("cleaning_log"):
        cl_path = _safe_rel_export(str(contract_exports["cleaning_log"]))
        ledger_items = cleaning_result["cell_provenance_ledger"]
        if cl_path.suffix.lower() == ".jsonl":
            with cl_path.open("w", encoding="utf-8", newline="\n") as fh:
                for item in ledger_items:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        elif cl_path.suffix.lower() in {".csv", ".tsv"}:
            delim = "\t" if cl_path.suffix.lower() == ".tsv" else ","
            cols_cl = ["record_id", "table_id", "source_row", "primary_key", "column", "fault_category", "action", "raw_value", "cleaned_value", "rule_id"]
            with cl_path.open("w", encoding="utf-8", newline="\n") as fh:
                w = csv.DictWriter(fh, fieldnames=cols_cl, delimiter=delim, lineterminator="\n", extrasaction="ignore")
                w.writeheader()
                for item in ledger_items:
                    row_d = {k: ("" if item.get(k) is None else str(item.get(k))) for k in cols_cl}
                    w.writerow(row_d)
        else:
            atomic_write_json(cl_path, {"generated_at": utc_now_iso(), "total_entries": len(ledger_items), "entries": ledger_items})
        exported["cleaning_log_export"] = str(cl_path)

    if contract_exports.get("quarantined_rows"):
        qr_path = _safe_rel_export(str(contract_exports["quarantined_rows"]))
        q_items = cleaning_result.get("quarantined_rows", [])
        if qr_path.suffix.lower() == ".jsonl":
            with qr_path.open("w", encoding="utf-8", newline="\n") as fh:
                for item in q_items:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        elif qr_path.suffix.lower() in {".csv", ".tsv"}:
            delim = "\t" if qr_path.suffix.lower() == ".tsv" else ","
            cols_q = ["table_id", "source_file", "source_row", "reason", "expected_columns", "actual_columns", "raw_excerpt"]
            with qr_path.open("w", encoding="utf-8", newline="\n") as fh:
                w = csv.DictWriter(fh, fieldnames=cols_q, delimiter=delim, lineterminator="\n", extrasaction="ignore")
                w.writeheader()
                for item in q_items:
                    w.writerow({k: ("" if item.get(k) is None else str(item.get(k))) for k in cols_q})
        else:
            atomic_write_json(qr_path, {"generated_at": utc_now_iso(), "total_quarantined": len(q_items), "quarantined_rows": q_items})
        exported["quarantined_rows_export"] = str(qr_path)

    if contract_exports.get("reconciliation_report") and reconciliation_payload is not None:
        rr_path = _safe_rel_export(str(contract_exports["reconciliation_report"]))
        atomic_write_json(rr_path, reconciliation_payload)
        exported["reconciliation_report_export"] = str(rr_path)

    return exported


def write_cleaned_tables_and_ledgers(
    cleaning_result: dict[str, Any],
    output_dir: Path,
    main_csv_name: str = "cleaned_data.csv",
    emit_flags_in_main_csv: bool = False,
    raw_tables: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """Write canonical cleaned CSV, annotated CSV, raw snapshot, table coverage, and all ledgers."""
    output_dir.mkdir(parents=True, exist_ok=True)
    canon_cols: list[str] = cleaning_result["canonical_columns"]
    comp_meta: list[dict[str, str]] = cleaning_result["companion_columns"]
    rows: list[dict[str, Any]] = cleaning_result["cleaned_rows"]
    summary_rows: list[dict[str, Any]] = cleaning_result["separated_summary_rows"]
    excluded_rows: list[dict[str, Any]] = cleaning_result["excluded_qc_rows"]
    spec_applied: dict[str, Any] = cleaning_result["spec_applied"]

    main_headers = list(canon_cols)
    if emit_flags_in_main_csv:
        main_headers.extend([m["col_name"] for m in comp_meta])

    main_csv_path = output_dir / main_csv_name
    main_csv_path.parent.mkdir(parents=True, exist_ok=True)
    main_delim = "\t" if main_csv_name.lower().endswith(".tsv") else ","
    with main_csv_path.open("w", encoding="utf-8", newline="\n") as fh:
        writer = csv.DictWriter(fh, fieldnames=main_headers, delimiter=main_delim, lineterminator="\n")
        writer.writeheader()
        for rb in rows:
            out_r: dict[str, Any] = {}
            for c in canon_cols:
                v = rb["values"].get(c)
                out_r[c] = "" if v is None else str(v)
            if emit_flags_in_main_csv:
                for m in comp_meta:
                    bc, cn, knd = m["base_col"], m["col_name"], m["kind"]
                    if knd == "status":
                        out_r[cn] = rb["statuses"].get(bc, "valid")
                    elif knd == "censor_limit":
                        out_r[cn] = _format_companion_censor_cell(rb, bc)
                    elif knd == "dispersion":
                        dp = rb["dispersions"].get(bc)
                        out_r[cn] = "" if dp is None else str(dp)
            writer.writerow(out_r)

    all_status_cols = [f"{c}__status" for c in canon_cols]
    extra_comp_cols = [m["col_name"] for m in comp_meta if m["kind"] != "status"]
    annotated_headers = (
        ["__record_id__"]
        + list(canon_cols)
        + all_status_cols
        + extra_comp_cols
        + [
            "__is_summary_row__",
            "__rounded_to_zero_cols__",
            "__exact_affine_zero_cols__",
            "__shifted_from_zero_cols__",
            "__censor_meta_json__",
            "__dispersions_json__",
            "__qc_flags__",
            "__source_locator__",
        ]
    )
    annotated_csv_path = output_dir / "cleaned_data_annotated.csv"
    with annotated_csv_path.open("w", encoding="utf-8", newline="\n") as fh:
        writer = csv.DictWriter(fh, fieldnames=annotated_headers, lineterminator="\n")
        writer.writeheader()
        for rb in rows:
            out_r = {"__record_id__": rb["record_id"]}
            for c in canon_cols:
                out_r[c] = "" if rb["values"].get(c) is None else str(rb["values"].get(c))
                out_r[f"{c}__status"] = rb["statuses"].get(c, "valid")
            for m in comp_meta:
                if m["kind"] == "status":
                    continue
                bc, cn, knd = m["base_col"], m["col_name"], m["kind"]
                if knd == "censor_limit":
                    out_r[cn] = _format_companion_censor_cell(rb, bc)
                elif knd == "dispersion":
                    dp = rb["dispersions"].get(bc)
                    out_r[cn] = "" if dp is None else str(dp)
            r_zeros = [c for c in canon_cols if rb.get("rounded_to_zero", {}).get(c, False)]
            a_zeros = [c for c in canon_cols if rb.get("exact_affine_zero", {}).get(c, False)]
            s_zeros = [c for c in canon_cols if rb.get("shifted_from_source_zero", {}).get(c, False)]
            active_cmeta = {c: rb["censor_meta"][c] for c in canon_cols if c in rb.get("censor_meta", {})}
            active_disps = {c: rb["dispersions"][c] for c in canon_cols if rb["dispersions"].get(c) is not None}
            out_r["__is_summary_row__"] = "true" if rb.get("is_summary_row", False) else "false"
            out_r["__rounded_to_zero_cols__"] = ";".join(r_zeros)
            out_r["__exact_affine_zero_cols__"] = ";".join(a_zeros)
            out_r["__shifted_from_zero_cols__"] = ";".join(s_zeros)
            out_r["__censor_meta_json__"] = json.dumps(active_cmeta, ensure_ascii=False, sort_keys=True) if active_cmeta else "{}"
            out_r["__dispersions_json__"] = json.dumps(active_disps, ensure_ascii=False, sort_keys=True) if active_disps else "{}"
            out_r["__qc_flags__"] = ";".join(rb.get("qc_flags", []))
            out_r["__source_locator__"] = f"{rb['table_id']}#row{rb['source_row']}"
            writer.writerow(out_r)

    paths_written: dict[str, str] = {
        "cleaned_csv": str(main_csv_path),
        "cleaned_annotated_csv": str(annotated_csv_path),
    }

    raw_snap_path = output_dir / "raw_snapshot.jsonl"
    snap_recs = cleaning_result.get("raw_snapshot_records")
    with raw_snap_path.open("w", encoding="utf-8", newline="\n") as fh:
        if isinstance(snap_recs, list) and snap_recs:
            for sr in snap_recs:
                fh.write(json.dumps(sr, ensure_ascii=False) + "\n")
        elif raw_tables is not None:
            all_ingested_bundles = {rb["record_id"]: rb for coll in (rows, summary_rows, excluded_rows) for rb in coll}
            seq = 0
            for tbl in raw_tables:
                for r_obj in tbl.get("rows", []):
                    seq += 1
                    rid = f"rec_{seq:05d}"
                    b_ref = all_ingested_bundles.get(rid)
                    fh.write(
                        json.dumps(
                            {
                                "record_id": rid,
                                "table_id": tbl["table_id"],
                                "source_file": tbl["source_path"],
                                "source_row": r_obj["__source_row__"],
                                "raw_cells": r_obj["cells"],
                                "canonical_raw_snapshot": b_ref["raw_snapshot"] if b_ref else r_obj["cells"],
                                "sql_null_cols": r_obj.get("__sql_null_cols__", []),
                                "missing_key_cols": r_obj.get("__missing_key_cols__", []),
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
    paths_written["raw_snapshot_jsonl"] = str(raw_snap_path)

    if summary_rows:
        sum_csv_path = output_dir / "separated_summary_rows.csv"
        with sum_csv_path.open("w", encoding="utf-8", newline="\n") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=["__record_id__"] + canon_cols + ["__summary_label__", "__source_locator__"],
                lineterminator="\n",
            )
            writer.writeheader()
            for rb in summary_rows:
                out_r = {"__record_id__": rb["record_id"]}
                out_r.update({c: ("" if rb["values"].get(c) is None else str(rb["values"].get(c))) for c in canon_cols})
                out_r["__summary_label__"] = rb.get("summary_label", "")
                out_r["__source_locator__"] = f"{rb['table_id']}#row{rb['source_row']}"
                writer.writerow(out_r)
        paths_written["separated_summary_csv"] = str(sum_csv_path)

    if excluded_rows:
        exc_csv_path = output_dir / "excluded_qc_rows.csv"
        with exc_csv_path.open("w", encoding="utf-8", newline="\n") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=["__record_id__"] + canon_cols + ["__qc_flags__", "__source_locator__"],
                lineterminator="\n",
            )
            writer.writeheader()
            for rb in excluded_rows:
                out_r = {"__record_id__": rb["record_id"]}
                out_r.update({c: ("" if rb["values"].get(c) is None else str(rb["values"].get(c))) for c in canon_cols})
                out_r["__qc_flags__"] = ";".join(rb.get("qc_flags", []))
                out_r["__source_locator__"] = f"{rb['table_id']}#row{rb['source_row']}"
                writer.writerow(out_r)
        paths_written["excluded_qc_csv"] = str(exc_csv_path)

    if cleaning_result.get("quarantined_rows"):
        quar_path = output_dir / "quarantined_rows.json"
        atomic_write_json(
            quar_path,
            {
                "generated_at": utc_now_iso(),
                "total_quarantined_rows": len(cleaning_result["quarantined_rows"]),
                "quarantined_rows": cleaning_result["quarantined_rows"],
            },
        )
        paths_written["quarantined_rows_json"] = str(quar_path)

    tcov_path = output_dir / "table_coverage.json"
    atomic_write_json(
        tcov_path,
        {
            "generated_at": utc_now_iso(),
            "total_discovered_tables": len(cleaning_result.get("table_coverage", [])),
            "tables": cleaning_result.get("table_coverage", []),
        },
    )
    paths_written["table_coverage_json"] = str(tcov_path)

    ledger_jsonl_path = output_dir / "cell_provenance_ledger.jsonl"
    with ledger_jsonl_path.open("w", encoding="utf-8", newline="\n") as fh:
        for item in cleaning_result["cell_provenance_ledger"]:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    paths_written["cell_provenance_ledger"] = str(ledger_jsonl_path)

    conv_path = output_dir / "conversion_ledger.json"
    atomic_write_json(
        conv_path,
        {
            "generated_at": utc_now_iso(),
            "total_conversions": len(cleaning_result["conversion_ledger"]),
            "conversions": cleaning_result["conversion_ledger"],
        },
    )
    paths_written["conversion_ledger"] = str(conv_path)

    dup_path = output_dir / "duplicate_resolution.json"
    atomic_write_json(
        dup_path,
        {
            "generated_at": utc_now_iso(),
            "primary_key": cleaning_result["primary_key"],
            "total_duplicate_groups": len(cleaning_result["duplicate_resolution"]),
            "dropped_exact_duplicates": cleaning_result["row_accounting"]["dropped_exact_duplicates"],
            "dropped_near_duplicates": cleaning_result["row_accounting"]["dropped_near_duplicates"],
            "groups": cleaning_result["duplicate_resolution"],
        },
    )
    paths_written["duplicate_resolution"] = str(dup_path)

    qc_path = output_dir / "qc_findings.json"
    atomic_write_json(
        qc_path,
        {
            "generated_at": utc_now_iso(),
            "total_qc_findings": len(cleaning_result["qc_findings"]),
            "qc_findings": cleaning_result["qc_findings"],
            "aggregate_checks": cleaning_result["aggregate_checks"],
            "uncertainty": cleaning_result["uncertainty"],
        },
    )
    paths_written["qc_findings_json"] = str(qc_path)

    rules_path = output_dir / "applied_cleaning_spec.json"
    atomic_write_json(rules_path, spec_applied)
    paths_written["applied_cleaning_spec"] = str(rules_path)

    opt_exports = _write_optional_contract_exports(
        cleaning_result,
        output_dir,
        spec_applied.get("contract_exports", {}),
    )
    paths_written.update(opt_exports)
    return paths_written


def _build_downstream_guidance(
    columns_report: dict[str, Any],
    spec: dict[str, Any],
    aggregate_checks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build aggregate-table-safe statistical assumption & chart selection notes (zero population inference!)."""
    censored_cols = [
        c
        for c, info in columns_report.items()
        if (
            info["status_breakdown"]["not_detected"]
            + info["status_breakdown"]["below_detection_limit"]
            + info["status_breakdown"]["above_quantification_limit"]
        )
        > 0
    ]
    missing_cols = [
        c
        for c, info in columns_report.items()
        if (info["status_breakdown"]["missing_entry"] + info["status_breakdown"]["invalid_fault"]) > 0
    ]
    dispersion_cols = [c for c, info in columns_report.items() if info["rows_with_reported_dispersion"] > 0]

    assumptions: list[dict[str, str]] = [
        {
            "assumption_id": "non_iid_published_aggregate_strata",
            "scope": "table_wide",
            "guidance": (
                "Rows represent published aggregate strata/groups rather than raw IID experimental replicates. "
                "Do NOT compute unweighted column means/SDs to infer population parameters or impute missing strata."
            ),
        }
    ]
    if censored_cols:
        assumptions.append(
            {
                "assumption_id": "censored_detection_limits",
                "scope": ",".join(censored_cols),
                "guidance": (
                    f"Columns {censored_cols} contain ND or <LOD/>ULOQ censored entries. "
                    "Use `detail_only_quantitative_count` (or `quantitative_numeric_count`) as the uncensored numeric denominator, "
                    "and never substitute 0 for ND/<LOD."
                ),
            }
        )
    if missing_cols:
        assumptions.append(
            {
                "assumption_id": "unimputed_missingness",
                "scope": ",".join(missing_cols),
                "guidance": (
                    f"Columns {missing_cols} have missing or invalid-fault entries preserved as null without imputation. "
                    "Report exact quantitative complete-case denominators per metric."
                ),
            }
        )
    if aggregate_checks:
        assumptions.append(
            {
                "assumption_id": "summary_row_double_counting_prevention",
                "scope": "aggregate_totals",
                "guidance": (
                    f"Summary/Total rows were audited ({len(aggregate_checks)} checks) and handled via "
                    f"policy='{spec.get('summary_row_policy')}' (`analytical_detail_rows` separated from `published_output_rows`)."
                ),
            }
        )

    chart_recommendations: list[dict[str, str]] = [
        {
            "target": "data_quality_and_censoring_overview",
            "recommended_chart": "7-State Completeness & Censoring Horizontal Bar Chart (`qc_audit_summary.png` / `.svg`)",
            "rationale": "Displays valid values, true zeros, <LOD/<=LOQ, >ULOQ, ND, missing entries, and invalid faults.",
        }
    ]
    if dispersion_cols:
        chart_recommendations.append(
            {
                "target": ",".join(dispersion_cols),
                "recommended_chart": "Stratum Point + Published ± Dispersion & Directional Censor Plot (`stratum_evidence_plot.png`)",
                "rationale": "Plots published aggregate points ± reported dispersion with directional <LOD/>ULOQ markers without assuming IID replicates.",
            }
        )
    else:
        num_cols = [c for c, info in columns_report.items() if info["field_role"] == "quantitative_metric"]
        if num_cols:
            chart_recommendations.append(
                {
                    "target": ",".join(num_cols[:5]),
                    "recommended_chart": "Ordered Cleveland Stratum Dot Plot with Directional Censor Markers (`stratum_evidence_plot.png`)",
                    "rationale": "Compares published stratum magnitudes directly in harmonized target units without parametric assumptions.",
                }
            )

    return {
        "statistical_assumptions": assumptions,
        "chart_recommendations": chart_recommendations,
    }


def render_qc_audit_charts(quality_report: dict[str, Any], output_dir: Path) -> dict[str, Any]:
    """Render 7-state SVG + PNG audit overview, ensuring stale PNGs never survive a failed render."""
    cols_dict: dict[str, Any] = quality_report.get("columns", {})
    col_names = list(cols_dict.keys())
    svg_path = output_dir / "qc_audit_summary.svg"
    png_path = output_dir / "qc_audit_summary.png"

    if png_path.is_file():
        png_path.unlink()

    categories = [
        ("valid", "Valid", "#2563eb"),
        ("true_zero", "True Zero (0)", "#0d9488"),
        ("below_detection_limit", "<LOD / <=LOQ", "#d97706"),
        ("above_quantification_limit", ">ULOQ", "#ea580c"),
        ("not_detected", "Not Detected (ND)", "#7c3aed"),
        ("missing_entry", "Missing (-999/NA)", "#94a3b8"),
        ("invalid_fault", "Invalid / QC Null", "#dc2626"),
    ]

    width = 920
    row_h = 34
    top_pad = 96
    bottom_pad = 45
    left_pad = 225
    bar_w = 560
    height = max(220, top_pad + len(col_names) * row_h + bottom_pad)
    pub_rows_n = int(quality_report["row_accounting"]["published_output_rows"])
    det_rows_n = int(quality_report["row_accounting"]["analytical_detail_rows"])
    total_rows = max(1, pub_rows_n)

    svg_lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="24" y="32" font-family="Arial, sans-serif" font-size="16" font-weight="bold" fill="#0f172a">'
        f'Scientific Data Cleaning Audit — 7-State Cell Taxonomy (published={pub_rows_n}, detail={det_rows_n})</text>',
    ]
    lx = 24
    for _, label, color in categories:
        svg_lines.append(f'<rect x="{lx}" y="48" width="11" height="11" rx="2" fill="{color}"/>')
        svg_lines.append(
            f'<text x="{lx + 14}" y="58" font-family="Arial, sans-serif" font-size="10" fill="#334155">{html.escape(label)}</text>'
        )
        lx += 126

    for idx, cname in enumerate(col_names):
        y = top_pad + idx * row_h
        sb = cols_dict[cname]["status_breakdown"]
        disp_label = cname if len(cname) <= 28 else (cname[:25] + "...")
        svg_lines.append(
            f'<text x="{left_pad - 12}" y="{y + 16}" text-anchor="end" font-family="Arial, sans-serif" font-size="12" fill="#1e293b">{html.escape(disp_label)}</text>'
        )
        cur_x = float(left_pad)
        for key, _, color in categories:
            cnt = int(sb[key])
            if cnt <= 0:
                continue
            seg_w = (cnt / total_rows) * bar_w
            svg_lines.append(
                f'<rect x="{cur_x:.2f}" y="{y + 3}" width="{max(1.0, seg_w):.2f}" height="18" fill="{color}"/>'
            )
            cur_x += seg_w
        svg_lines.append(
            f'<text x="{left_pad + bar_w + 10}" y="{y + 16}" font-family="Arial, sans-serif" font-size="11" fill="#475569">'
            f'non-empty: {cols_dict[cname]["final_non_null_count"]}/{pub_rows_n}</text>'
        )

    svg_lines.append("</svg>\n")
    svg_path.write_text("\n".join(svg_lines), encoding="utf-8")
    out: dict[str, Any] = {"audit_svg": str(svg_path), "png_preview_rendered": False, "png_render_error": None}

    try:
        import matplotlib  # type: ignore

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore

        fig_h = max(3.2, 1.5 + 0.42 * max(1, len(col_names)))
        fig, ax = plt.subplots(figsize=(9.8, fig_h), dpi=180)
        y_pos = list(range(len(col_names)))
        left_acc = [0] * len(col_names)

        for key, label, color in categories:
            vals = [int(cols_dict[cname]["status_breakdown"][key]) for cname in col_names]
            ax.barh(y_pos, vals, left=left_acc, height=0.62, label=label, color=color)
            left_acc = [a + b for a, b in zip(left_acc, vals)]

        ax.set_yticks(y_pos)
        ax.set_yticklabels(col_names, fontsize=9)
        ax.invert_yaxis()
        ax.set_xlabel("Published Record Count", fontsize=9, labelpad=6)
        ax.set_title(
            f"Scientific Data Cleaning Audit — 7-State Cell Breakdown (published={pub_rows_n}, detail={det_rows_n})",
            fontsize=11,
            fontweight="bold",
        )
        legend_y = -0.26 if len(col_names) <= 4 else -0.18
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, legend_y), ncol=4, fontsize=8, frameon=False)
        plt.tight_layout()
        fig.savefig(png_path, dpi=180, bbox_inches="tight")
        plt.close(fig)
        out["audit_png"] = str(png_path)
        out["png_preview_rendered"] = True
    except Exception as exc:
        if png_path.is_file():
            png_path.unlink(missing_ok=True)
        out["png_render_error"] = str(exc)

    return out


def render_stratum_evidence_plot(
    cleaning_result: dict[str, Any],
    columns_report: dict[str, Any],
    output_dir: Path,
) -> dict[str, Any] | None:
    """Opt-in compact stratum evidence plot in requested target unit with published ± dispersion & censor arrows."""
    spec = cleaning_result["spec_applied"]
    if not parse_bool_token(spec.get("render_stratum_plot"), False) and not spec.get("plot_spec"):
        return None

    plot_spec = spec.get("plot_spec") if isinstance(spec.get("plot_spec"), dict) else {}
    req_col = plot_spec.get("column")
    metric_candidates = [
        c for c, ci in columns_report.items() if ci.get("field_role") == "quantitative_metric"
    ]
    target_col = str(req_col) if (req_col and str(req_col) in columns_report) else (metric_candidates[0] if metric_candidates else None)
    if not target_col:
        return {"rendered": False, "reason": "no_quantitative_metric_column_available"}

    out_base = str(plot_spec.get("filename") or "stratum_evidence_plot").strip()
    out_stem = Path(out_base).stem
    if ".." in Path(out_base).parts or Path(out_base).is_absolute():
        out_stem = "stratum_evidence_plot"
    svg_path = output_dir / f"{out_stem}.svg"
    png_path = output_dir / f"{out_stem}.png"
    if png_path.is_file():
        png_path.unlink(missing_ok=True)

    detail_rows = [r for r in cleaning_result["cleaned_rows"] if not r.get("is_summary_row", False)]
    pk_cols = cleaning_result["primary_key"]
    explicit_lbl_col = plot_spec.get("label_column")
    label_col = str(explicit_lbl_col or (pk_cols[0] if pk_cols else cleaning_result["canonical_columns"][0]))
    target_unit = columns_report[target_col].get("target_unit") or "dimensionless"
    disp_label = str(plot_spec.get("dispersion_label") or "Published ± Dispersion")

    def _row_stratum_label(r_obj: dict[str, Any]) -> str:
        if explicit_lbl_col:
            return str(r_obj["values"].get(str(explicit_lbl_col)) or r_obj["primary_key"] or r_obj["record_id"])
        if len(pk_cols) > 1 and r_obj.get("primary_key"):
            return str(r_obj["primary_key"])
        return str(r_obj["values"].get(label_col) or r_obj["primary_key"] or r_obj["record_id"])

    quant_pts: list[dict[str, Any]] = []
    bdl_pts: list[dict[str, Any]] = []
    aql_pts: list[dict[str, Any]] = []
    non_plotted_strata: list[dict[str, Any]] = []

    for idx_r, r in enumerate(detail_rows):
        s_lbl = _row_stratum_label(r)
        st = r["statuses"].get(target_col, "missing_entry")
        unr = r["unrounded_decimals"].get(target_col)
        unr_d = r["unrounded_dispersions"].get(target_col)
        unr_lim = r["unrounded_censor_limits"].get(target_col)
        if st in ("valid", "true_zero") and unr is not None:
            quant_pts.append(
                {
                    "y_idx": idx_r,
                    "record_id": r["record_id"],
                    "label": s_lbl,
                    "val": float(unr),
                    "disp": float(unr_d) if unr_d is not None else None,
                    "status": st,
                }
            )
        elif st == "below_detection_limit" and unr_lim is not None:
            bdl_pts.append(
                {
                    "y_idx": idx_r,
                    "record_id": r["record_id"],
                    "label": s_lbl,
                    "bound": float(unr_lim),
                    "op": r["censor_ops"].get(target_col) or "<",
                }
            )
        elif st == "above_quantification_limit" and unr_lim is not None:
            aql_pts.append(
                {
                    "y_idx": idx_r,
                    "record_id": r["record_id"],
                    "label": s_lbl,
                    "bound": float(unr_lim),
                    "op": r["censor_ops"].get(target_col) or ">",
                }
            )
        else:
            cmeta = r.get("censor_meta", {}).get(target_col, {})
            non_plotted_strata.append(
                {
                    "y_idx": idx_r,
                    "record_id": r["record_id"],
                    "label": s_lbl,
                    "status": st,
                    "token": cmeta.get("token") if isinstance(cmeta, dict) else None,
                }
            )

    all_x = (
        [p["val"] for p in quant_pts]
        + [p["val"] - p["disp"] for p in quant_pts if p["disp"] is not None]
        + [p["val"] + p["disp"] for p in quant_pts if p["disp"] is not None]
        + [p["bound"] for p in bdl_pts]
        + [p["bound"] for p in aql_pts]
    )
    x_min = min(all_x) if all_x else 0.0
    x_max = max(all_x) if all_x else 1.0
    if x_max <= x_min:
        x_max = x_min + 1.0
    pad_x = 0.08 * (x_max - x_min)
    dom_lo, dom_hi = x_min - pad_x, x_max + pad_x

    width = 880
    row_h = 30
    top_pad = 92
    bottom_pad = 58
    left_pad = 190
    plot_w = 560
    n_strata = len(detail_rows)
    height = max(240, top_pad + max(1, n_strata) * row_h + bottom_pad)

    def _sx(xv: float) -> float:
        return left_pad + ((xv - dom_lo) / (dom_hi - dom_lo)) * plot_w

    denom_sub = (
        f"Metric: {target_col} [{target_unit}] | Detail strata N={n_strata} "
        f"(quantitative={len(quant_pts)}, numeric-bound censored={len(bdl_pts) + len(aql_pts)}, ND/unresolved/missing={len(non_plotted_strata)})"
    )
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="24" y="30" font-family="Arial, sans-serif" font-size="15" font-weight="bold" fill="#0f172a">'
        f'Published Stratum Evidence Plot — {html.escape(target_col)} ({html.escape(str(target_unit))})</text>',
        f'<text x="24" y="50" font-family="Arial, sans-serif" font-size="11" fill="#475569">{html.escape(denom_sub)}</text>',
        f'<line x1="{left_pad}" y1="{top_pad - 8}" x2="{left_pad}" y2="{top_pad + max(1, n_strata) * row_h}" stroke="#cbd5e1" stroke-width="1"/>',
    ]

    row_lookup_q = {p["y_idx"]: p for p in quant_pts}
    row_lookup_b = {p["y_idx"]: p for p in bdl_pts}
    row_lookup_a = {p["y_idx"]: p for p in aql_pts}
    row_lookup_np = {p["y_idx"]: p for p in non_plotted_strata}

    for idx_r, r in enumerate(detail_rows):
        cy = top_pad + idx_r * row_h + 14
        s_lbl = _row_stratum_label(r)
        lbl_trim = s_lbl if len(s_lbl) <= 24 else (s_lbl[:21] + "...")
        svg.append(
            f'<text x="{left_pad - 10}" y="{cy + 4}" text-anchor="end" font-family="Arial, sans-serif" font-size="11" fill="#1e293b">{html.escape(lbl_trim)}</text>'
        )
        svg.append(
            f'<line x1="{left_pad}" y1="{cy}" x2="{left_pad + plot_w}" y2="{cy}" stroke="#f1f5f9" stroke-width="1"/>'
        )
        if idx_r in row_lookup_q:
            qp = row_lookup_q[idx_r]
            cx = _sx(qp["val"])
            if qp["disp"] is not None:
                x1, x2 = _sx(qp["val"] - qp["disp"]), _sx(qp["val"] + qp["disp"])
                svg.append(f'<line x1="{x1:.2f}" y1="{cy}" x2="{x2:.2f}" y2="{cy}" stroke="#1d4ed8" stroke-width="2"/>')
                svg.append(f'<line x1="{x1:.2f}" y1="{cy - 4}" x2="{x1:.2f}" y2="{cy + 4}" stroke="#1d4ed8" stroke-width="1.5"/>')
                svg.append(f'<line x1="{x2:.2f}" y1="{cy - 4}" x2="{x2:.2f}" y2="{cy + 4}" stroke="#1d4ed8" stroke-width="1.5"/>')
            svg.append(f'<circle cx="{cx:.2f}" cy="{cy}" r="4.5" fill="#1d4ed8"/>')
        elif idx_r in row_lookup_b:
            bp = row_lookup_b[idx_r]
            bx = _sx(bp["bound"])
            svg.append(
                f'<polygon points="{bx - 7:.2f},{cy:.2f} {bx + 3:.2f},{cy - 5:.2f} {bx + 3:.2f},{cy + 5:.2f}" fill="none" stroke="#d97706" stroke-width="2"/>'
            )
            svg.append(
                f'<text x="{bx + 7:.2f}" y="{cy + 4}" font-family="Arial, sans-serif" font-size="10" fill="#b45309">{html.escape(bp["op"])}{bp["bound"]:g}</text>'
            )
        elif idx_r in row_lookup_a:
            ap = row_lookup_a[idx_r]
            ax_x = _sx(ap["bound"])
            svg.append(
                f'<polygon points="{ax_x + 7:.2f},{cy:.2f} {ax_x - 3:.2f},{cy - 5:.2f} {ax_x - 3:.2f},{cy + 5:.2f}" fill="none" stroke="#ea580c" stroke-width="2"/>'
            )
            svg.append(
                f'<text x="{ax_x + 10:.2f}" y="{cy + 4}" font-family="Arial, sans-serif" font-size="10" fill="#c2410c">{html.escape(ap["op"])}{ap["bound"]:g}</text>'
            )
        elif idx_r in row_lookup_np:
            np_rec = row_lookup_np[idx_r]
            tag_np = np_rec["token"] or np_rec["status"]
            svg.append(
                f'<text x="{left_pad + 10}" y="{cy + 4}" font-family="Arial, sans-serif" font-size="10" font-style="italic" fill="#64748b">[{html.escape(str(tag_np))} — not plotted quantitatively]</text>'
            )

    svg.append("</svg>\n")
    svg_path.write_text("\n".join(svg), encoding="utf-8")

    png_ok = False
    png_err: str | None = None
    try:
        import matplotlib  # type: ignore

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore

        fig_h = max(3.6, 1.85 + 0.40 * max(1, n_strata))
        fig, ax = plt.subplots(figsize=(9.4, fig_h), dpi=180)
        y_all = list(range(max(1, n_strata)))
        y_labels = [_row_stratum_label(r) for r in detail_rows] or ["(no detail strata)"]

        if quant_pts:
            with_d = [p for p in quant_pts if p["disp"] is not None]
            no_d = [p for p in quant_pts if p["disp"] is None]
            if with_d:
                ax.errorbar(
                    [p["val"] for p in with_d],
                    [p["y_idx"] for p in with_d],
                    xerr=[p["disp"] for p in with_d],
                    fmt="o",
                    color="#1d4ed8",
                    ecolor="#1d4ed8",
                    elinewidth=1.5,
                    capsize=3.5,
                    markersize=5.5,
                    label=f"Published Point ({disp_label})",
                )
            if no_d:
                ax.scatter(
                    [p["val"] for p in no_d],
                    [p["y_idx"] for p in no_d],
                    color="#1d4ed8",
                    s=34,
                    zorder=3,
                    label="Published Point (no dispersion reported)" if with_d else "Published Point",
                )
        if bdl_pts:
            ax.scatter(
                [p["bound"] for p in bdl_pts],
                [p["y_idx"] for p in bdl_pts],
                marker="<",
                facecolors="none",
                edgecolors="#d97706",
                linewidths=1.8,
                s=58,
                zorder=4,
                label="<LOD / <=LOQ Bound (directional)",
            )
            for bp in bdl_pts:
                ax.annotate(
                    f"{bp['op']}{bp['bound']:g}",
                    (bp["bound"], bp["y_idx"]),
                    xytext=(7, 0),
                    textcoords="offset points",
                    va="center",
                    fontsize=8,
                    color="#b45309",
                )
        if aql_pts:
            ax.scatter(
                [p["bound"] for p in aql_pts],
                [p["y_idx"] for p in aql_pts],
                marker=">",
                facecolors="none",
                edgecolors="#ea580c",
                linewidths=1.8,
                s=58,
                zorder=4,
                label=">ULOQ Bound (directional)",
            )
            for ap in aql_pts:
                ax.annotate(
                    f"{ap['op']}{ap['bound']:g}",
                    (ap["bound"], ap["y_idx"]),
                    xytext=(7, 0),
                    textcoords="offset points",
                    va="center",
                    fontsize=8,
                    color="#c2410c",
                )

        ax.set_xlim(dom_lo, dom_hi)
        for np_rec in non_plotted_strata:
            tag_np = np_rec["token"] or np_rec["status"]
            ax.text(
                dom_lo + 0.02 * (dom_hi - dom_lo),
                np_rec["y_idx"],
                f"[{tag_np} — non-quantitative]",
                fontsize=8,
                color="#64748b",
                va="center",
            )

        ax.set_yticks(y_all)
        ax.set_yticklabels(y_labels, fontsize=8.5)
        ax.set_ylim(-0.65, max(1, n_strata) - 0.35)
        ax.invert_yaxis()
        ax.grid(axis="x", linestyle="--", alpha=0.35)
        ax.set_xlabel(f"{target_col} ({target_unit})", fontsize=9.5, labelpad=6)
        ax.set_title(
            f"Published Stratum Evidence — {target_col} [{target_unit}]\n"
            f"Detail Strata N={n_strata} (Quant={len(quant_pts)}, Censored-Bound={len(bdl_pts)+len(aql_pts)}, ND/Missing={len(non_plotted_strata)})",
            fontsize=10,
            fontweight="bold",
        )
        handles, labels_leg = ax.get_legend_handles_labels()
        if handles:
            ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.18), ncol=2, fontsize=8, frameon=False)
        plt.tight_layout()
        fig.savefig(png_path, dpi=180, bbox_inches="tight")
        plt.close(fig)
        png_ok = True
    except Exception as exc:
        if png_path.is_file():
            png_path.unlink(missing_ok=True)
        png_err = str(exc)

    return {
        "rendered": True,
        "column": target_col,
        "target_unit": target_unit,
        "dispersion_label": disp_label,
        "detail_strata_denominator": n_strata,
        "plotted_quantitative_count": len(quant_pts),
        "plotted_censored_bound_count": len(bdl_pts) + len(aql_pts),
        "non_quantitative_unplotted_count": len(non_plotted_strata),
        "plotted_quantitative_record_ids": [p["record_id"] for p in quant_pts],
        "plotted_censored_record_ids": [p["record_id"] for p in bdl_pts + aql_pts],
        "non_quantitative_record_ids": [p["record_id"] for p in non_plotted_strata],
        "stratum_svg": str(svg_path),
        "stratum_png": str(png_path) if png_ok else None,
        "png_rendered": png_ok,
        "png_render_error": png_err,
    }


def _compute_annotated_records_digest(ann_rows: list[dict[str, str]], canon_cols: list[str]) -> str:
    """Compute canonical SHA-256 digest over per-record values, statuses, censor bounds/meta, dispersions & QC flags."""
    records_norm = []
    for ar in ann_rows:
        rec_item = {
            "id": ar.get("__record_id__", ""),
            "loc": ar.get("__source_locator__", ""),
            "sum": ar.get("__is_summary_row__", "false"),
            "vals": {c: ar.get(c, "") for c in canon_cols},
            "sts": {c: ar.get(f"{c}__status", "") for c in canon_cols},
            "rz": ar.get("__rounded_to_zero_cols__", ""),
            "az": ar.get("__exact_affine_zero_cols__", ""),
            "sz": ar.get("__shifted_from_zero_cols__", ""),
            "cm": ar.get("__censor_meta_json__", "{}"),
            "dp": ar.get("__dispersions_json__", "{}"),
            "qc": ar.get("__qc_flags__", ""),
        }
        records_norm.append(rec_item)
    raw = json.dumps(records_norm, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(raw)


def verify_published_artifacts_on_disk(
    cleaned_csv_path: Path,
    report_json_path: Path,
) -> dict[str, Any]:
    """Unified, strict disk-level verifier checking cell values, statuses, bounds, dispersions, ledgers & digests."""
    assertions: list[dict[str, Any]] = []
    errors: list[str] = []

    def _check(name: str, ok: bool, detail: str) -> None:
        assertions.append({"assertion": name, "passed": ok, "detail": detail})
        if not ok:
            errors.append(f"{name}: {detail}")

    with localcontext() as ctx:
        ctx.prec = WORKING_DECIMAL_PREC
        report = json.loads(report_json_path.read_text(encoding="utf-8-sig"))
        out_dir = report_json_path.parent
        row_acc = report["row_accounting"]
        cols_rep: dict[str, Any] = report["columns"]
        canon_cols = list(cols_rep.keys())

        pub_rows_expected = int(row_acc.get("published_output_rows", row_acc["cleaned_detail_rows"]))
        det_rows_expected = int(row_acc.get("analytical_detail_rows", pub_rows_expected - int(row_acc.get("retained_flagged_summary_rows", 0))))
        ret_sum_expected = int(row_acc.get("retained_flagged_summary_rows", 0))

        # 1. Row accounting mathematical identities
        lhs_rows = int(row_acc["raw_data_rows_total"])
        rhs_rows = (
            pub_rows_expected
            + int(row_acc["dropped_exact_duplicates"])
            + int(row_acc["dropped_near_duplicates"])
            + int(row_acc["separated_summary_rows"])
            + int(row_acc["excluded_qc_rows"])
        )
        _check("row_accounting_identity", lhs_rows == rhs_rows, f"raw={lhs_rows} vs sum={rhs_rows}")
        _check(
            "published_vs_analytical_detail_identity",
            pub_rows_expected == det_rows_expected + ret_sum_expected,
            f"published={pub_rows_expected} vs detail={det_rows_expected} + retained_summary={ret_sum_expected}",
        )

        # 2. Re-read main CSV/TSV AND annotated CSV from disk
        main_delim = "\t" if cleaned_csv_path.suffix.lower() == ".tsv" else ","
        with cleaned_csv_path.open("r", encoding="utf-8") as fh:
            main_reader = csv.DictReader(fh, delimiter=main_delim)
            main_headers = list(main_reader.fieldnames or [])
            main_rows = list(main_reader)

        expected_main_headers = report.get("expected_main_csv_headers") or canon_cols
        _check(
            "disk_main_csv_row_count",
            len(main_rows) == pub_rows_expected,
            f"main_csv_rows={len(main_rows)} vs report={pub_rows_expected}",
        )
        _check(
            "disk_main_csv_canonical_schema",
            main_headers == expected_main_headers,
            f"main_headers={main_headers} vs expected={expected_main_headers}",
        )

        ann_path = out_dir / "cleaned_data_annotated.csv"
        ann_rows: list[dict[str, str]] = []
        ann_ids: list[str] = []
        if ann_path.is_file():
            with ann_path.open("r", encoding="utf-8") as fh:
                ann_rows = list(csv.DictReader(fh))
            _check(
                "disk_annotated_csv_row_parity",
                len(ann_rows) == len(main_rows),
                f"annotated_rows={len(ann_rows)} vs main_rows={len(main_rows)}",
            )
            cell_match_all = True
            mismatch_detail = ""
            for r_i, (mr, ar) in enumerate(zip(main_rows, ann_rows)):
                for c in canon_cols:
                    if mr.get(c, "") != ar.get(c, ""):
                        cell_match_all = False
                        mismatch_detail = f"row {r_i + 1} col '{c}': main={mr.get(c)!r} != annotated={ar.get(c)!r}"
                        break
                if not cell_match_all:
                    break
            _check("disk_main_vs_annotated_cell_identity", cell_match_all, mismatch_detail or "All canonical cells match 100%.")
            ann_ids = [ar.get("__record_id__", "") for ar in ann_rows]
            _check(
                "disk_annotated_unique_record_ids",
                len(set(ann_ids)) == len(ann_ids) and all(bool(x) for x in ann_ids),
                f"unique_ids={len(set(ann_ids))} vs rows={len(ann_ids)}",
            )
            disk_det_cnt = sum(1 for ar in ann_rows if ar.get("__is_summary_row__", "false") != "true")
            _check(
                "disk_annotated_detail_row_count",
                disk_det_cnt == det_rows_expected,
                f"disk_detail_rows={disk_det_cnt} vs report={det_rows_expected}",
            )
            exp_ann_digest = report.get("evidence_digests", {}).get("annotated_records_sha256")
            if exp_ann_digest:
                act_ann_digest = _compute_annotated_records_digest(ann_rows, canon_cols)
                _check(
                    "disk_annotated_per_record_evidence_digest",
                    act_ann_digest == exp_ann_digest,
                    f"actual={act_ann_digest[:16]} vs expected={str(exp_ann_digest)[:16]}",
                )
        else:
            _check("disk_annotated_csv_exists", False, f"Missing {ann_path}")

        # 3. Verify optional separated_summary_rows.csv, excluded_qc_rows.csv, duplicate_resolution.json, conversion_ledger.json, qc_findings.json
        sep_ids: list[str] = []
        if int(row_acc.get("separated_summary_rows", 0)) > 0:
            sep_p = out_dir / "separated_summary_rows.csv"
            if sep_p.is_file():
                with sep_p.open("r", encoding="utf-8") as sfh:
                    sep_rows_disk = list(csv.DictReader(sfh))
                sep_ids = [r.get("__record_id__", "") for r in sep_rows_disk]
                sep_cnt = len(sep_rows_disk)
            else:
                sep_cnt = -1
            _check(
                "disk_separated_summary_csv_parity",
                sep_cnt == int(row_acc["separated_summary_rows"]),
                f"disk={sep_cnt} vs report={row_acc['separated_summary_rows']}",
            )

        exc_ids: list[str] = []
        if int(row_acc.get("excluded_qc_rows", 0)) > 0:
            exc_p = out_dir / "excluded_qc_rows.csv"
            if exc_p.is_file():
                with exc_p.open("r", encoding="utf-8") as efh:
                    exc_rows_disk = list(csv.DictReader(efh))
                exc_ids = [r.get("__record_id__", "") for r in exc_rows_disk]
                exc_cnt = len(exc_rows_disk)
            else:
                exc_cnt = -1
            _check(
                "disk_excluded_qc_csv_parity",
                exc_cnt == int(row_acc["excluded_qc_rows"]),
                f"disk={exc_cnt} vs report={row_acc['excluded_qc_rows']}",
            )

        dup_dropped_ids: list[str] = []
        dup_disk_path = out_dir / "duplicate_resolution.json"
        if dup_disk_path.is_file():
            dup_bytes = dup_disk_path.read_bytes()
            dup_doc = json.loads(dup_bytes.decode("utf-8"))
            dup_dropped_ids = [str(did) for g in dup_doc.get("groups", []) for did in g.get("dropped_record_ids", [])]
            exp_dropped = int(row_acc["dropped_exact_duplicates"]) + int(row_acc["dropped_near_duplicates"])
            _check(
                "disk_duplicate_ledger_identity",
                len(dup_dropped_ids) == exp_dropped,
                f"disk_dropped={len(dup_dropped_ids)} vs report_dropped={exp_dropped}",
            )
            exp_dup_sha = report.get("evidence_digests", {}).get("duplicate_resolution_sha256")
            if exp_dup_sha:
                _check(
                    "disk_duplicate_resolution_sha256",
                    _sha256_bytes(dup_bytes) == exp_dup_sha,
                    "Verified duplicate_resolution.json exact bytes match report digest.",
                )
        else:
            _check("disk_duplicate_ledger_exists", False, f"Missing {dup_disk_path}")

        # 4. Deep verification of raw_snapshot.jsonl, 1-to-1 record fate partition, and cell_provenance_ledger.jsonl!
        raw_snap_path = out_dir / "raw_snapshot.jsonl"
        ledger_path = out_dir / "cell_provenance_ledger.jsonl"
        if not raw_snap_path.is_file() or not ledger_path.is_file():
            _check("disk_snapshot_and_provenance_exist", False, f"Missing {raw_snap_path} or {ledger_path}")
        else:
            raw_by_id: dict[str, dict[str, Any]] = {}
            for ln in raw_snap_path.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    obj = json.loads(ln)
                    raw_by_id[obj["record_id"]] = obj
            _check(
                "disk_raw_snapshot_row_count",
                len(raw_by_id) == lhs_rows,
                f"raw_snapshot_rows={len(raw_by_id)} vs raw_data_rows_total={lhs_rows}",
            )

            # 1-to-1 record_id fate partition across ALL ingested rows!
            all_fate_ids = ann_ids + sep_ids + exc_ids + dup_dropped_ids
            fate_partition_ok = (len(all_fate_ids) == len(set(all_fate_ids))) and (set(all_fate_ids) == set(raw_by_id.keys()))
            _check(
                "disk_record_fate_1to1_partition",
                fate_partition_ok,
                f"fate_total={len(all_fate_ids)}, unique_fate={len(set(all_fate_ids))}, raw_snapshot={len(raw_by_id)}",
            )

            ledger_latest_val: dict[tuple[str, str], str] = {}
            ledger_latest_entry: dict[tuple[str, str], dict[str, Any]] = {}
            ledger_raw_tamper_msg = ""
            canon_col_set = set(canon_cols)
            for ln in ledger_path.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                le = json.loads(ln)
                rid_l = str(le.get("record_id") or "")
                col_l = str(le.get("column") or "")
                act_l = str(le.get("action") or "")
                cv = le.get("cleaned_value")
                ledger_latest_val[(rid_l, col_l)] = "" if cv is None else str(cv)
                ledger_latest_entry[(rid_l, col_l)] = le

                # Verify ledger `raw_value` matches raw_snapshot.jsonl (catches ledger raw-value tampering!)
                if not ledger_raw_tamper_msg and col_l in canon_col_set and act_l not in (
                    "enrich_from_keyed_join",
                    "backfill_from_authorized_same_pk_duplicate",
                ):
                    snap_l = raw_by_id.get(rid_l)
                    if not snap_l:
                        ledger_raw_tamper_msg = f"Ledger references unknown record_id '{rid_l}'"
                    else:
                        exp_raw_l = "" if (
                            col_l in snap_l.get("sql_null_cols", []) or col_l in snap_l.get("missing_key_cols", [])
                        ) else str(snap_l.get("canonical_raw_snapshot", {}).get(col_l, ""))
                        act_raw_l = "" if le.get("raw_value") is None else str(le.get("raw_value"))
                        if act_raw_l != exp_raw_l:
                            ledger_raw_tamper_msg = (
                                f"Ledger raw_value tampered on ({rid_l}, {col_l}): ledger={act_raw_l!r} != raw_snapshot={exp_raw_l!r}"
                            )

            _check(
                "disk_ledger_raw_value_vs_snapshot_integrity",
                not ledger_raw_tamper_msg,
                ledger_raw_tamper_msg or "Every ledger entry raw_value matches raw_snapshot.jsonl.",
            )

            provenance_tamper_ok = True
            tamper_msg = ""
            for r_i, (mr, ar) in enumerate(zip(main_rows, ann_rows)):
                rid = ar.get("__record_id__", "")
                snap = raw_by_id.get(rid)
                if not snap:
                    provenance_tamper_ok = False
                    tamper_msg = f"Output row {r_i + 1} record_id '{rid}' not found in raw_snapshot.jsonl"
                    break
                raw_map = snap.get("canonical_raw_snapshot", {})
                cmeta_row = json.loads(ar.get("__censor_meta_json__") or "{}")
                disp_row = json.loads(ar.get("__dispersions_json__") or "{}")

                for c in canon_cols:
                    cur_cell = mr.get(c, "")
                    cur_st = ar.get(f"{c}__status", "valid")
                    if (rid, c) in ledger_latest_val:
                        if cur_cell != ledger_latest_val[(rid, c)]:
                            provenance_tamper_ok = False
                            tamper_msg = f"Tampered cell ({rid}, {c}): CSV={cur_cell!r} != ledger={ledger_latest_val[(rid, c)]!r}"
                            break
                        le_c = ledger_latest_entry[(rid, c)]
                        # Verify censor operator & bound parity between annotated CSV and provenance ledger!
                        if cur_st in ("below_detection_limit", "above_quantification_limit"):
                            cm_c = cmeta_row.get(c, {})
                            if le_c.get("censor_operator") and cm_c.get("operator") != le_c.get("censor_operator"):
                                provenance_tamper_ok = False
                                tamper_msg = f"Tampered censor operator ({rid}, {c}): annotated={cm_c.get('operator')!r} != ledger={le_c.get('censor_operator')!r}"
                                break
                            if le_c.get("action") != "backfill_from_authorized_same_pk_duplicate" and le_c.get("action") != "enrich_from_keyed_join":
                                if cm_c.get("bound") != le_c.get("censor_bound_in_target_unit"):
                                    provenance_tamper_ok = False
                                    tamper_msg = f"Tampered censor bound ({rid}, {c}): annotated={cm_c.get('bound')!r} != ledger={le_c.get('censor_bound_in_target_unit')!r}"
                                    break
                            comp_censor_col = f"{c}__censor_limit"
                            if comp_censor_col in ar:
                                exp_cc = f"{cm_c.get('operator', '')}{cm_c['bound']}" if cm_c.get("bound") is not None else str(cm_c.get("token") or "")
                                if ar.get(comp_censor_col, "") != exp_cc:
                                    provenance_tamper_ok = False
                                    tamper_msg = f"Tampered companion censor column ({rid}, {comp_censor_col}): {ar.get(comp_censor_col)!r} != {exp_cc!r}"
                                    break
                    else:
                        orig_cell = "" if (
                            c in snap.get("sql_null_cols", []) or c in snap.get("missing_key_cols", [])
                        ) else str(raw_map.get(c, ""))
                        if cur_cell != orig_cell:
                            provenance_tamper_ok = False
                            tamper_msg = f"Unlogged modification ({rid}, {c}): CSV={cur_cell!r} != raw={orig_cell!r}"
                            break
                        if cur_st in ("not_detected", "below_detection_limit", "above_quantification_limit"):
                            provenance_tamper_ok = False
                            tamper_msg = f"Unlogged censor status ({rid}, {c}): status={cur_st!r} without provenance ledger entry"
                            break

                    comp_censor_col = f"{c}__censor_limit"
                    if comp_censor_col in ar:
                        cm_cell = cmeta_row.get(c)
                        if isinstance(cm_cell, dict):
                            exp_censor = (
                                f"{cm_cell.get('operator') or ''}{cm_cell['bound']}"
                                if cm_cell.get("bound") is not None
                                else str(cm_cell.get("token") or "")
                            )
                        else:
                            exp_censor = ""
                        if ar.get(comp_censor_col, "") != exp_censor:
                            provenance_tamper_ok = False
                            tamper_msg = f"Tampered companion censor_limit ({rid}, {comp_censor_col}): {ar.get(comp_censor_col)!r} != {exp_censor!r}"
                            break

                    comp_disp_col = f"{c}__dispersion"
                    if comp_disp_col in ar:
                        exp_dp = str(disp_row.get(c) or "")
                        if ar.get(comp_disp_col, "") != exp_dp:
                            provenance_tamper_ok = False
                            tamper_msg = f"Tampered companion dispersion ({rid}, {comp_disp_col}): {ar.get(comp_disp_col)!r} != {exp_dp!r}"
                            break
                    if (rid, comp_disp_col) in ledger_latest_val:
                        if str(disp_row.get(c) or "") != ledger_latest_val[(rid, comp_disp_col)]:
                            provenance_tamper_ok = False
                            tamper_msg = f"Tampered consolidated dispersion ({rid}, {c})"
                            break
                if not provenance_tamper_ok:
                    break
            _check(
                "disk_cell_censor_and_dispersion_provenance_integrity",
                provenance_tamper_ok,
                tamper_msg or "Every CSV cell, censor bound, and dispersion matches raw snapshot + provenance ledger.",
            )

        # 5. Per-column 7-state status partition, null/non-null, quantitative count (excluding helper columns!), and zero parity!
        pk_set = set(report.get("duplicate_summary", {}).get("primary_key", []))
        for cname in canon_cols:
            ci = cols_rep[cname]
            sb = ci["status_breakdown"]
            part_sum = sum(int(v) for v in sb.values())
            _check(
                f"col_7state_partition:{cname}",
                part_sum == pub_rows_expected,
                f"partition_sum={part_sum} vs published_rows={pub_rows_expected}",
            )

            if ann_rows:
                disk_st_counts: dict[str, int] = {k: 0 for k in sb}
                unknown_statuses: list[str] = []
                disk_rz_cnt = 0
                disk_az_cnt = 0
                disk_sz_cnt = 0
                for ar in ann_rows:
                    st_key = f"{cname}__status"
                    if st_key not in ar or ar[st_key] not in sb:
                        unknown_statuses.append(str(ar.get(st_key)))
                    else:
                        disk_st_counts[ar[st_key]] += 1
                    rz_cols = [x for x in (ar.get("__rounded_to_zero_cols__") or "").split(";") if x]
                    az_cols = [x for x in (ar.get("__exact_affine_zero_cols__") or "").split(";") if x]
                    sz_cols = [x for x in (ar.get("__shifted_from_zero_cols__") or "").split(";") if x]
                    if cname in rz_cols:
                        disk_rz_cnt += 1
                    if cname in az_cols:
                        disk_az_cnt += 1
                    if cname in sz_cols:
                        disk_sz_cnt += 1
                _check(
                    f"disk_annotated_status_parity:{cname}",
                    (not unknown_statuses)
                    and disk_st_counts == sb
                    and disk_rz_cnt == int(ci.get("rounded_to_zero_count", 0))
                    and disk_az_cnt == int(ci.get("exact_affine_zero_count", 0))
                    and disk_sz_cnt == int(ci.get("source_zero_shifted_nonzero_count", 0)),
                    f"disk_statuses={disk_st_counts}, rz={disk_rz_cnt}, az={disk_az_cnt}, sz={disk_sz_cnt} vs report={sb}",
                )

            disk_nulls = sum(1 for dr in main_rows if dr.get(cname, "") == "")
            disk_non_nulls = len(main_rows) - disk_nulls
            _check(
                f"disk_csv_null_parity:{cname}",
                disk_nulls == ci["final_null_count"] and disk_non_nulls == ci["final_non_null_count"],
                f"disk(non_empty={disk_non_nulls}, empty={disk_nulls}) vs report(non_empty={ci['final_non_null_count']}, empty={ci['final_null_count']})",
            )

            declared_t_low = str(ci.get("declared_type") or "string").strip().lower()
            is_pk_col = bool(ci.get("is_primary_key", cname in pk_set))
            is_unit_helper = str(ci.get("field_role") or "") == "companion_unit_column"
            if declared_t_low in ("numeric", "float", "decimal", "number", "integer", "int") and (not is_pk_col) and (not is_unit_helper):
                disk_quant_nums = 0
                disk_zeros = 0
                for dr in main_rows:
                    cell_s = dr.get(cname, "")
                    if cell_s == "":
                        continue
                    try:
                        dval = Decimal(cell_s)
                        disk_quant_nums += 1
                        if dval == 0:
                            disk_zeros += 1
                    except InvalidOperation:
                        pass
                expected_quant = int(sb["valid"]) + int(sb["true_zero"])
                _check(
                    f"disk_csv_quantitative_count_parity:{cname}",
                    disk_quant_nums == ci["quantitative_numeric_count"] == expected_quant,
                    f"disk_numeric={disk_quant_nums} vs report_quant={ci['quantitative_numeric_count']}",
                )
                expected_zeros = (
                    int(sb["true_zero"])
                    + int(ci.get("exact_affine_zero_count", 0))
                    + int(ci.get("rounded_to_zero_count", 0))
                )
                _check(
                    f"disk_csv_zero_parity:{cname}",
                    disk_zeros == expected_zeros,
                    f"disk_zeros={disk_zeros} vs (true_zero={sb['true_zero']} + exact_affine_zero={ci.get('exact_affine_zero_count', 0)} + rounded_to_zero={ci.get('rounded_to_zero_count', 0)})",
                )
            elif is_pk_col:
                _check(
                    f"disk_pk_identifier_parity:{cname}",
                    ci["quantitative_numeric_count"] == 0 and disk_non_nulls == int(sb["valid"]),
                    f"pk_non_empty={disk_non_nulls} vs valid_pk={sb['valid']}",
                )
            elif is_unit_helper:
                _check(
                    f"disk_helper_unit_column_parity:{cname}",
                    ci["quantitative_numeric_count"] == 0,
                    "Companion unit helper column excluded from quantitative metric count.",
                )

        # 6. Verify conversion_ledger.json, qc_findings.json, table_coverage.json, and applied_cleaning_spec.json digests!
        conv_disk_path = out_dir / "conversion_ledger.json"
        if conv_disk_path.is_file():
            conv_bytes = conv_disk_path.read_bytes()
            conv_doc = json.loads(conv_bytes.decode("utf-8"))
            conv_list = conv_doc.get("conversions", [])
            conv_part_sum = sum(int(v) for v in report["conversion_summary"]["partition_by_row_fate"].values())
            col_conv_sum = sum(int(ci["unit_conversions_all_staged_rows"]) for ci in cols_rep.values())
            _check(
                "disk_conversion_ledger_identity",
                len(conv_list) == conv_doc.get("total_conversions") == conv_part_sum == col_conv_sum,
                f"disk_len={len(conv_list)}, partition_sum={conv_part_sum}, col_sum={col_conv_sum}",
            )
            exp_conv_sha = report.get("evidence_digests", {}).get("conversion_ledger_sha256")
            if exp_conv_sha:
                _check(
                    "disk_conversion_ledger_sha256",
                    _sha256_bytes(conv_bytes) == exp_conv_sha,
                    "Verified conversion_ledger.json exact bytes match report digest.",
                )
        else:
            _check("disk_conversion_ledger_exists", False, f"Missing {conv_disk_path}")

        qc_disk_path = out_dir / "qc_findings.json"
        if qc_disk_path.is_file():
            qc_bytes = qc_disk_path.read_bytes()
            qc_doc = json.loads(qc_bytes.decode("utf-8"))
            qc_list = qc_doc.get("qc_findings", [])
            sum_by_rule = sum(int(v) for v in report["qc_summary"]["by_rule_type"].values())
            _check(
                "disk_qc_findings_identity",
                len(qc_list) == int(report["qc_summary"]["total_qc_findings"]) == sum_by_rule,
                f"disk_qc={len(qc_list)} vs report={report['qc_summary']['total_qc_findings']}",
            )
            exp_qc_sha = report.get("evidence_digests", {}).get("qc_findings_sha256")
            if exp_qc_sha:
                _check(
                    "disk_qc_findings_sha256",
                    _sha256_bytes(qc_bytes) == exp_qc_sha,
                    "Verified qc_findings.json exact bytes match report digest.",
                )
        else:
            _check("disk_qc_findings_exists", False, f"Missing {qc_disk_path}")

        tcov_disk_path = out_dir / "table_coverage.json"
        if tcov_disk_path.is_file():
            tcov_bytes = tcov_disk_path.read_bytes()
            tcov_doc = json.loads(tcov_bytes.decode("utf-8"))
            t_list = tcov_doc.get("tables", [])
            sum_pub_tcov = sum(int(t.get("published_output_rows", 0)) for t in t_list)
            sum_det_tcov = sum(int(t.get("analytical_detail_rows", 0)) for t in t_list)
            _check(
                "disk_table_coverage_row_identity",
                len(t_list) == int(tcov_doc.get("total_discovered_tables", -1))
                and sum_pub_tcov == pub_rows_expected
                and sum_det_tcov == det_rows_expected,
                f"tables={len(t_list)}, sum_pub={sum_pub_tcov}/{pub_rows_expected}, sum_detail={sum_det_tcov}/{det_rows_expected}",
            )
            exp_tc_sha = report.get("evidence_digests", {}).get("table_coverage_sha256")
            if exp_tc_sha:
                _check(
                    "disk_table_coverage_sha256",
                    _sha256_bytes(tcov_bytes) == exp_tc_sha,
                    "Verified table_coverage.json exact bytes match report digest.",
                )
        else:
            _check("disk_table_coverage_exists", False, f"Missing {tcov_disk_path}")

        app_spec_path = out_dir / "applied_cleaning_spec.json"
        if app_spec_path.is_file():
            spec_disk_sha = sha256_file(app_spec_path)
            exp_spec_sha = report.get("applied_spec_sha256")
            _check(
                "disk_applied_spec_sha256_identity",
                (not exp_spec_sha) or (spec_disk_sha == exp_spec_sha),
                f"disk_sha={spec_disk_sha[:16]} vs report_sha={str(exp_spec_sha)[:16]}",
            )
        else:
            _check("disk_applied_spec_exists", False, f"Missing {app_spec_path}")

        # 7. Fail-closed raw input SHA-256 immutability from disk input_manifest.json
        im_path = out_dir / "input_manifest.json"
        if im_path.is_file():
            im_doc = json.loads(im_path.read_text(encoding="utf-8"))
            imm_res = verify_input_immutability(im_doc)
            _check(
                "disk_raw_input_sha256_immutability",
                imm_res["inputs_unmodified"],
                f"checked={imm_res['files_checked']}, violations={imm_res['violations']}",
            )
        else:
            _check("disk_input_manifest_exists", False, f"Missing {im_path}")

        # 8. Disk quality_report.md full Markdown table parity (ALL row labels/counts AND ALL 14 Field Inventory columns!)
        md_path = out_dir / "quality_report.md"
        if md_path.is_file():
            md_tables = extract_markdown_tables(md_path.read_text(encoding="utf-8"))
            row_tbl = next((t for t in md_tables if t["headers"] == ["Accounting Metric", "Count"]), None)
            expected_col_hdrs = [
                "Column", "Type", "Target Unit", "CSV Non-Empty", "CSV Empty", "Quant Numeric",
                "Valid", "True Zero (0)", "ND", "<LOD/>ULOQ", "Missing (-999/NA)", "Invalid Fault", "Conversions", "QC Flags",
            ]
            col_tbl = next((t for t in md_tables if t["headers"] == expected_col_hdrs), None)

            expected_row_pairs = [
                ("Raw Data Rows Ingested", int(row_acc["raw_data_rows_total"])),
                ("Published Output Rows (`cleaned_data.csv`)", pub_rows_expected),
                ("Analytical Detail Rows (Excluding Retained Summaries)", det_rows_expected),
                ("Retained Flagged Summary Rows", ret_sum_expected),
                ("Dropped Exact Duplicates", int(row_acc["dropped_exact_duplicates"])),
                ("Dropped Harmonized Near-Duplicates", int(row_acc["dropped_near_duplicates"])),
                ("Separated Aggregate Summary Rows (`Total`/`Subtotal`)", int(row_acc["separated_summary_rows"])),
                ("Excluded Rows per Explicit QC Rule", int(row_acc["excluded_qc_rows"])),
                ("Dropped Blank / Repeated-Header Grid Lines", int(row_acc["dropped_empty_or_repeated_header_rows"])),
                ("Rejected Malformed Records", int(row_acc.get("rejected_malformed_rows", 0))),
            ]
            row_md_ok = False
            if row_tbl and len(row_tbl["rows"]) == len(expected_row_pairs):
                row_md_ok = all(
                    len(actual_r) == 2 and actual_r[0] == exp_lbl and actual_r[1].isdigit() and int(actual_r[1]) == exp_cnt
                    for actual_r, (exp_lbl, exp_cnt) in zip(row_tbl["rows"], expected_row_pairs)
                )
            _check("disk_markdown_row_accounting_parity", row_md_ok, "Verified exact Row Accounting labels and counts in Markdown.")

            col_md_ok = col_tbl is not None and len(col_tbl["rows"]) == len(canon_cols)
            if col_tbl and col_md_ok:
                for r_cells, cname in zip(col_tbl["rows"], canon_cols):
                    ci = cols_rep[cname]
                    sb = ci["status_breakdown"]
                    exp_unit_lbl = str(ci["target_unit"] or "-")
                    if (
                        len(r_cells) != 14
                        or r_cells[0] != str(cname)
                        or r_cells[1] != str(ci["declared_type"])
                        or r_cells[2] != exp_unit_lbl
                        or int(r_cells[3]) != ci["final_non_null_count"]
                        or int(r_cells[4]) != ci["final_null_count"]
                        or int(r_cells[5]) != ci["quantitative_numeric_count"]
                        or int(r_cells[6]) != sb["valid"]
                        or int(r_cells[7]) != sb["true_zero"]
                        or int(r_cells[8]) != sb["not_detected"]
                        or int(r_cells[9]) != (sb["below_detection_limit"] + sb["above_quantification_limit"])
                        or int(r_cells[10]) != sb["missing_entry"]
                        or int(r_cells[11]) != sb["invalid_fault"]
                        or int(r_cells[12]) != ci["unit_conversions_all_staged_rows"]
                        or int(r_cells[13]) != ci["qc_findings_count"]
                    ):
                        col_md_ok = False
                        break
            _check("disk_markdown_field_inventory_parity", col_md_ok, "Verified all 14 columns of Markdown Field Inventory table.")
        else:
            _check("disk_markdown_report_exists", False, f"Missing {md_path}")

    return {
        "reconciliation_passed": len(errors) == 0,
        "assertions_checked": len(assertions),
        "errors": errors,
        "assertions": assertions,
    }


def generate_and_reconcile_quality_report(
    ingest_bundle: dict[str, Any],
    cleaning_result: dict[str, Any],
    written_paths: dict[str, str],
    output_dir: Path,
    generation_id: str | None = None,
) -> dict[str, Any]:
    """Generate quality_report.json + quality_report.md, render charts, and verify all disk files."""
    with localcontext() as ctx:
        ctx.prec = WORKING_DECIMAL_PREC
        atomic_write_json(output_dir / "input_manifest.json", ingest_bundle["input_manifest"])
        written_paths["input_manifest_json"] = str(output_dir / "input_manifest.json")

        rows = cleaning_result["cleaned_rows"]
        canon_cols = cleaning_result["canonical_columns"]
        spec = cleaning_result["spec_applied"]
        row_acc = cleaning_result["row_accounting"]
        conv_ledger = cleaning_result["conversion_ledger"]
        cell_ledger = cleaning_result["cell_provenance_ledger"]
        dup_groups = cleaning_result["duplicate_resolution"]
        qc_findings = cleaning_result["qc_findings"]
        agg_checks = cleaning_result["aggregate_checks"]

        cleaned_rec_ids = {r["record_id"] for r in rows}
        summary_rec_ids = {r["record_id"] for r in cleaning_result["separated_summary_rows"]}
        excluded_qc_ids = {r["record_id"] for r in cleaning_result["excluded_qc_rows"]}
        dropped_dup_ids = {did for g in dup_groups for did in g.get("dropped_record_ids", [])}

        conv_by_col_cleaned: dict[str, int] = {c: 0 for c in canon_cols}
        conv_by_col_all: dict[str, int] = {c: 0 for c in canon_cols}
        conv_by_event_type: dict[str, int] = {}
        conv_partition = {
            "in_final_cleaned_rows": 0,
            "in_dropped_duplicate_rows": 0,
            "in_separated_summary_rows": 0,
            "in_excluded_qc_rows": 0,
        }
        for cv in conv_ledger:
            col = cv["column"]
            conv_by_col_all[col] = conv_by_col_all.get(col, 0) + 1
            ev_t = str(cv.get("event_type") or "dimensional_unit_conversion")
            conv_by_event_type[ev_t] = conv_by_event_type.get(ev_t, 0) + 1
            rid = cv["record_id"]
            if rid in cleaned_rec_ids:
                conv_partition["in_final_cleaned_rows"] += 1
                conv_by_col_cleaned[col] = conv_by_col_cleaned.get(col, 0) + 1
            elif rid in dropped_dup_ids:
                conv_partition["in_dropped_duplicate_rows"] += 1
            elif rid in summary_rec_ids:
                conv_partition["in_separated_summary_rows"] += 1
            elif rid in excluded_qc_ids:
                conv_partition["in_excluded_qc_rows"] += 1

        cell_changes_by_col: dict[str, int] = {c: 0 for c in canon_cols}
        for cl in cell_ledger:
            col = cl["column"]
            base_c = col.split("__", 1)[0] if "__" in col and col not in canon_cols else col
            if base_c in cell_changes_by_col:
                cell_changes_by_col[base_c] = cell_changes_by_col.get(base_c, 0) + 1

        qc_by_col: dict[str, int] = {c: 0 for c in canon_cols}
        qc_by_rule: dict[str, int] = {}
        for qf in qc_findings:
            rt = qf["rule_type"]
            qc_by_rule[rt] = qc_by_rule.get(rt, 0) + 1
            for col_part in re.split(r"[,+]", str(qf.get("column", ""))):
                cp = col_part.strip()
                if cp in qc_by_col:
                    qc_by_col[cp] += 1

        columns_report: dict[str, Any] = {}
        n_clean = len(rows)
        n_detail = int(row_acc["analytical_detail_rows"])
        pk_set_gen = set(cleaning_result["primary_key"])
        for cname in canon_cols:
            cspec = spec.get("columns", {}).get(cname, {})
            ctype = str(cspec.get("type") or "string").strip().lower()
            is_pk_col = bool(cspec.get("is_primary_key", cname in pk_set_gen))
            is_unit_helper = bool(cspec.get("is_unit_helper", False))
            # Helper columns are NEVER treated as quantitative metrics even if their values look numeric!
            is_num_col = (ctype in ("numeric", "float", "decimal", "number", "integer", "int")) and (not is_pk_col) and (not is_unit_helper)
            field_role = (
                "primary_key_identifier"
                if is_pk_col
                else ("companion_unit_column" if is_unit_helper else ("quantitative_metric" if is_num_col else "categorical_or_date"))
            )
            sb = {
                "valid": 0,
                "true_zero": 0,
                "not_detected": 0,
                "below_detection_limit": 0,
                "above_quantification_limit": 0,
                "missing_entry": 0,
                "invalid_fault": 0,
            }
            non_null_cnt = 0
            null_cnt = 0
            rounded_zero_cnt = 0
            exact_affine_zero_cnt = 0
            shifted_from_zero_cnt = 0
            detail_only_quant_cnt = 0
            disp_cnt = 0
            num_vals: list[Decimal] = []

            for r in rows:
                st = r["statuses"].get(cname, "valid")
                val = r["values"].get(cname)
                if val is None or val == "":
                    null_cnt += 1
                else:
                    non_null_cnt += 1
                sb[st if st in sb else "valid"] += 1
                if r.get("rounded_to_zero", {}).get(cname, False):
                    rounded_zero_cnt += 1
                if r.get("exact_affine_zero", {}).get(cname, False):
                    exact_affine_zero_cnt += 1
                if r.get("shifted_from_source_zero", {}).get(cname, False):
                    shifted_from_zero_cnt += 1
                if r["dispersions"].get(cname) is not None:
                    disp_cnt += 1
                if is_num_col and not r.get("is_summary_row", False):
                    if st in ("valid", "true_zero"):
                        detail_only_quant_cnt += 1
                    if r["unrounded_decimals"].get(cname) is not None:
                        num_vals.append(r["unrounded_decimals"][cname])

            quant_cnt = (sb["valid"] + sb["true_zero"]) if is_num_col else 0
            desc_bounds: dict[str, str | None] = {"observed_min": None, "observed_max": None}
            if num_vals and not cspec.get("metric_by"):
                desc_bounds["observed_min"] = f"{min(num_vals):f}"
                desc_bounds["observed_max"] = f"{max(num_vals):f}"

            columns_report[cname] = {
                "declared_type": ctype,
                "is_primary_key": is_pk_col,
                "field_role": field_role,
                "target_unit": cspec.get("target_unit"),
                "physical_bounds": {
                    "min_value": cspec.get("min_value"),
                    "max_value": cspec.get("max_value"),
                    "min_inclusive": cspec.get("min_inclusive", True),
                    "max_inclusive": cspec.get("max_inclusive", True),
                },
                "total_cleaned_rows": n_clean,
                "published_output_rows": n_clean,
                "analytical_detail_rows": n_detail,
                "final_non_null_count": non_null_cnt,
                "final_null_count": null_cnt,
                "quantitative_numeric_count": quant_cnt,
                "detail_only_quantitative_count": detail_only_quant_cnt,
                "exact_affine_zero_count": exact_affine_zero_cnt,
                "rounded_to_zero_count": rounded_zero_cnt,
                "source_zero_shifted_nonzero_count": shifted_from_zero_cnt,
                "final_null_rate": round(null_cnt / n_clean, 6) if n_clean > 0 else 0.0,
                "missing_entry_rate": round(sb["missing_entry"] / n_clean, 6) if n_clean > 0 else 0.0,
                "censored_rate": round(
                    (sb["not_detected"] + sb["below_detection_limit"] + sb["above_quantification_limit"]) / n_clean, 6
                )
                if n_clean > 0
                else 0.0,
                "status_breakdown": sb,
                "rows_with_reported_dispersion": disp_cnt,
                "unit_conversions_in_cleaned_rows": conv_by_col_cleaned.get(cname, 0),
                "unit_conversions_all_staged_rows": conv_by_col_all.get(cname, 0),
                "cell_modifications_logged": cell_changes_by_col.get(cname, 0),
                "qc_findings_count": qc_by_col.get(cname, 0),
                "observed_range_unimputed": desc_bounds,
            }

            if cspec.get("metric_by"):
                selector = cspec["metric_by"]
                by_metric = {}
                for row in rows:
                    if row.get("is_summary_row"):
                        continue
                    key = str(row["raw_snapshot"].get(selector) or "").strip()
                    rule = cspec["metric_rules"].get(key, {})
                    info = by_metric.setdefault(key, dict(rule=rule, detail_rows=0, status_counts={},
                        observed_min=None, observed_max=None, review_locations=[]))
                    info["detail_rows"] += 1
                    state = row["statuses"].get(cname, "missing_entry")
                    info["status_counts"][state] = info["status_counts"].get(state,0) + 1
                    # A numeric zero in the cleaned table can have three different origins.
                    zs=info.setdefault("zero_audit", {"input_zero":0, "exact_after_affine":0, "display_rounding":0})
                    zs["input_zero"] += int(state=="true_zero")
                    zs["exact_after_affine"] += int(bool((row.get("exact_affine_zero") or {}).get(cname)))
                    zs["display_rounding"] += int(bool((row.get("rounded_to_zero") or {}).get(cname)))
                    info["nonblank"] = info.get("nonblank",0) + int(row["values"].get(cname) not in (None,""))
                    val = row["unrounded_decimals"].get(cname)
                    if val is not None:
                        for k,op in (("observed_min",min), ("observed_max",max)):
                            old = info[k]
                            info[k] = format(val if old is None else op(val,Decimal(old)), "f")
                    if state not in ("valid","true_zero") or row.get("qc_flags"):
                        info["review_locations"].append([row["table_id"], row["source_row"], state])
                columns_report[cname]["detail_by_metric"] = by_metric
                columns_report[cname]["metric_selector"] = selector
                if sum(b["detail_rows"] for b in by_metric.values()) != n_detail:
                    raise ValueError("Per-metric row reconciliation failed")
        immutability = verify_input_immutability(ingest_bundle["input_manifest"])
        downstream = _build_downstream_guidance(columns_report, spec, agg_checks)
        # CRITICAL: Always parse via `parse_bool_token`, NEVER `bool(...)`!
        emit_in_main = parse_bool_token(spec.get("emit_companion_status_columns_in_main_csv"), False)
        expected_main_headers = list(canon_cols) + (
            [m["col_name"] for m in cleaning_result["companion_columns"]] if emit_in_main else []
        )

        # Compute exact serialized applied_cleaning_spec.json SHA-256 and per-artifact evidence digests!
        app_spec_file = Path(written_paths["applied_cleaning_spec"])
        applied_spec_sha256 = sha256_file(app_spec_file) if app_spec_file.is_file() else _sha256_bytes(
            serialize_strict_json(spec).encode("utf-8")
        )
        with (output_dir / "cleaned_data_annotated.csv").open("r", encoding="utf-8") as afh:
            ann_disk_rows = list(csv.DictReader(afh))
        evidence_digests = {
            "annotated_records_sha256": _compute_annotated_records_digest(ann_disk_rows, canon_cols),
            "conversion_ledger_sha256": sha256_file(output_dir / "conversion_ledger.json"),
            "duplicate_resolution_sha256": sha256_file(output_dir / "duplicate_resolution.json"),
            "qc_findings_sha256": sha256_file(output_dir / "qc_findings.json"),
            "table_coverage_sha256": sha256_file(output_dir / "table_coverage.json"),
            "raw_snapshot_sha256": sha256_file(output_dir / "raw_snapshot.jsonl"),
            "cell_provenance_ledger_sha256": sha256_file(output_dir / "cell_provenance_ledger.jsonl"),
        }

        report_payload: dict[str, Any] = {
            "generated_at": utc_now_iso(),
            "generation_id": generation_id or f"gen_{_sha256_bytes(utc_now_iso().encode('utf-8'))[:10]}",
            "applied_spec_sha256": applied_spec_sha256,
            "evidence_digests": evidence_digests,
            "expected_main_csv_headers": expected_main_headers,
            "organizer_compliance": {
                "mode": "published_aggregate_table_no_imputation",
                "unauthorized_imputation_performed": False,
                "population_statistics_inferred": False,
                "inputs_unmodified": immutability["inputs_unmodified"],
            },
            "input_immutability_check": immutability,
            "row_accounting": row_acc,
            "table_coverage_summary": {
                "total_discovered_tables": len(cleaning_result.get("table_coverage", [])),
                "tables": cleaning_result.get("table_coverage", []),
            },
            "conversion_summary": {
                "total_conversions_logged": len(conv_ledger),
                "by_event_type": conv_by_event_type,
                "partition_by_row_fate": conv_partition,
            },
            "duplicate_summary": {
                "primary_key": cleaning_result["primary_key"],
                "duplicate_groups_found": len(dup_groups),
                "dropped_exact_duplicates": row_acc["dropped_exact_duplicates"],
                "dropped_near_duplicates": row_acc["dropped_near_duplicates"],
            },
            "qc_summary": {
                "total_qc_findings": len(qc_findings),
                "by_rule_type": qc_by_rule,
                "aggregate_subtotal_checks": agg_checks,
            },
            "columns": columns_report,
            "downstream_guidance": downstream,
            "uncertainty_count": len(cleaning_result["uncertainty"]),
            "artifacts": dict(written_paths),
        }

        md_lines = [
            "# Scientific Data Quality & Provenance Audit Report",
            "",
            "## 1. Compliance & Reproducibility Summary",
            "",
            f"- **Cleaning Mode**: `{report_payload['organizer_compliance']['mode']}` (Zero unauthorized imputation; zero inferred population statistics)",
            f"- **Generation ID**: `{report_payload['generation_id']}` (Applied Spec SHA-256: `{applied_spec_sha256[:16]}...`)",
            f"- **Source Input Immutability Verified (SHA-256)**: `{immutability['inputs_unmodified']}` (`{immutability['files_checked']}` raw files checked)",
            f"- **Composite Primary Key**: `{', '.join(cleaning_result['primary_key']) if cleaning_result['primary_key'] else '(no primary key declared)'}`",
            "",
            "## 2. Strict Row Accounting Ledger",
            "",
            "| Accounting Metric | Count |",
            "| --- | --- |",
            f"| Raw Data Rows Ingested | {row_acc['raw_data_rows_total']} |",
            f"| Published Output Rows (`cleaned_data.csv`) | {row_acc['published_output_rows']} |",
            f"| Analytical Detail Rows (Excluding Retained Summaries) | {row_acc['analytical_detail_rows']} |",
            f"| Retained Flagged Summary Rows | {row_acc['retained_flagged_summary_rows']} |",
            f"| Dropped Exact Duplicates | {row_acc['dropped_exact_duplicates']} |",
            f"| Dropped Harmonized Near-Duplicates | {row_acc['dropped_near_duplicates']} |",
            f"| Separated Aggregate Summary Rows (`Total`/`Subtotal`) | {row_acc['separated_summary_rows']} |",
            f"| Excluded Rows per Explicit QC Rule | {row_acc['excluded_qc_rows']} |",
            f"| Dropped Blank / Repeated-Header Grid Lines | {row_acc['dropped_empty_or_repeated_header_rows']} |",
            f"| Rejected Malformed Records | {row_acc.get('rejected_malformed_rows', 0)} |",
            "",
            "## 3. Field-Level 7-State Completeness, Censoring & Conversion Inventory",
            "",
            "| Column | Type | Target Unit | CSV Non-Empty | CSV Empty | Quant Numeric | Valid | True Zero (0) | ND | <LOD/>ULOQ | Missing (-999/NA) | Invalid Fault | Conversions | QC Flags |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]

        for cname in canon_cols:
            ci = columns_report[cname]
            sb = ci["status_breakdown"]
            censor_lu = sb["below_detection_limit"] + sb["above_quantification_limit"]
            md_lines.append(
                f"| {_esc_md(cname)} | {_esc_md(ci['declared_type'])} | {_esc_md(ci['target_unit'] or '-')} | "
                f"{ci['final_non_null_count']} | {ci['final_null_count']} | {ci['quantitative_numeric_count']} | "
                f"{sb['valid']} | {sb['true_zero']} | {sb['not_detected']} | "
                f"{censor_lu} | {sb['missing_entry']} | {sb['invalid_fault']} | "
                f"{ci['unit_conversions_all_staged_rows']} | {ci['qc_findings_count']} |"
            )

        for col, details in columns_report.items():
            split = details.get("detail_by_metric") or {}
            if not split:
                continue
            md_lines.extend(["",f"### Detail rows for `{_esc_md(col)}` by `{_esc_md(details['metric_selector'])}`", "",
                "| Metric | Target unit | Rows | Nonblank | Valid | Source zero | ND | Censored | Missing | Invalid | Review (table / row) |",
                "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"])
            for label, unit_block in split.items():
                counts=unit_block["status_counts"]
                if sum(counts.values()) != unit_block["detail_rows"]:
                    raise ValueError("Detail status partition did not reconcile")
                places=unit_block["review_locations"]
                locs=", ".join(f"{_esc_md(a)} / {b}" for a,b,_ in places[:4]) or "—"
                if len(places)>4:
                    locs+=f" (+{len(places)-4})"
                cens=counts.get("below_detection_limit",0)+counts.get("above_quantification_limit",0)
                md_lines.append(
                    f"| {_esc_md(label or '(missing)')} | {_esc_md(unit_block['rule'].get('target_unit') or 'unresolved')} | "
                    f"{unit_block['detail_rows']} | {unit_block['nonblank']} | {counts.get('valid',0)} | "
                    f"{counts.get('true_zero',0)} | {counts.get('not_detected',0)} | {cens} | "
                    f"{counts.get('missing_entry',0)} | {counts.get('invalid_fault',0)} | {locs} |")
            md_lines.extend(["","Review locations include flagged rows. See `quality_report.json` for the complete list, "
                            "unrounded ranges and zero audit. Nonblank is a separate CSV check. "
                            "Do not pool different quantities or treat these aggregate rows as subjects."])
        md_lines.extend(
            [
                "",
                "## 4. Duplicate Groups, Unit Conversions & QC Findings",
                "",
                f"- **Total Unit Conversions Recorded (`conversion_ledger.json`)**: `{len(conv_ledger)}` "
                f"(by event: `{json.dumps(conv_by_event_type, ensure_ascii=False)}`; "
                f"in final rows: `{conv_partition['in_final_cleaned_rows']}`, in consolidated duplicates: `{conv_partition['in_dropped_duplicate_rows']}`, "
                f"in summary rows: `{conv_partition['in_separated_summary_rows']}`, in excluded QC rows: `{conv_partition['in_excluded_qc_rows']}`)",
                f"- **Duplicate Primary-Key Groups (`duplicate_resolution.json`)**: `{len(dup_groups)}`",
                f"- **Total Cell Modifications Logged (`cell_provenance_ledger.jsonl`)**: `{len(cell_ledger)}`",
                f"- **Total QC & Aggregate Consistency Findings (`qc_findings.json`)**: `{len(qc_findings)}`",
            ]
        )

        if agg_checks:
            md_lines.extend(
                [
                    "",
                    "### Aggregate Table Subtotal / Total Consistency Checks",
                    "",
                    "| Table | Summary Label | Column | Published Total | Computed Value | Abs Diff | Tolerance | Status | Consistent |",
                    "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
                ]
            )
            for ac in agg_checks:
                md_lines.append(
                    f"| {_esc_md(ac['table_id'])} | {_esc_md(ac['summary_label'])} | {_esc_md(ac['column'])} | "
                    f"{_esc_md(ac.get('published_total') or '-')} | {_esc_md(ac.get('computed_value') or '-')} | "
                    f"{_esc_md(ac.get('abs_difference') or '-')} | {_esc_md(ac.get('tolerance_used') or '-')} | "
                    f"{_esc_md(ac.get('evaluation_status', 'checked'))} | {ac['consistent_within_rounding']} |"
                )

        md_lines.extend(
            [
                "",
                "## 5. Downstream Statistical Assumptions & Visualization Selection Guidance",
                "",
            ]
        )
        for item in downstream["statistical_assumptions"]:
            md_lines.append(f"- **`{item['assumption_id']}` ({item['scope']})**: {item['guidance']}")
        for ch in downstream["chart_recommendations"]:
            md_lines.append(f"- **Chart Recommendation (`{ch['target']}`)**: {ch['recommended_chart']} — {ch['rationale']}")
        md_lines.append("")

        md_path = output_dir / "quality_report.md"
        md_path.write_text("\n".join(md_lines), encoding="utf-8", newline="\n")
        report_payload["artifacts"]["quality_report_md"] = str(md_path)

        chart_info = render_qc_audit_charts(report_payload, output_dir)
        report_payload["artifacts"]["audit_svg"] = chart_info["audit_svg"]
        if chart_info.get("audit_png"):
            report_payload["artifacts"]["audit_png"] = chart_info["audit_png"]
        report_payload["chart_render_status"] = {
            "png_preview_rendered": chart_info["png_preview_rendered"],
            "png_render_error": chart_info["png_render_error"],
        }

        stratum_info = render_stratum_evidence_plot(cleaning_result, columns_report, output_dir)
        if stratum_info is not None:
            report_payload["stratum_plot_evidence"] = stratum_info
            if stratum_info.get("stratum_svg"):
                report_payload["artifacts"]["stratum_plot_svg"] = stratum_info["stratum_svg"]
            if stratum_info.get("stratum_png"):
                report_payload["artifacts"]["stratum_plot_png"] = stratum_info["stratum_png"]

        report_json_path = output_dir / "quality_report.json"
        report_payload["artifacts"]["quality_report_json"] = str(report_json_path)
        atomic_write_json(report_json_path, report_payload)

        reconcile_res = verify_published_artifacts_on_disk(Path(written_paths["cleaned_csv"]), report_json_path)
        report_payload["reconciliation"] = reconcile_res

        # If `reconciliation_report` contract export was requested, write it from verified reconciliation result
        rec_exports = _write_optional_contract_exports(
            cleaning_result,
            output_dir,
            spec.get("contract_exports", {}),
            reconciliation_payload=reconcile_res,
        )
        if "reconciliation_report_export" in rec_exports:
            report_payload["artifacts"]["reconciliation_report_export"] = rec_exports["reconciliation_report_export"]

        atomic_write_json(report_json_path, report_payload)

        if not reconcile_res["reconciliation_passed"]:
            raise RuntimeError(f"Quality report disk reconciliation failed: {reconcile_res['errors']}")

        return report_payload
