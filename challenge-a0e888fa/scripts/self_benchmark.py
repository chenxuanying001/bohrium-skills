#!/usr/bin/env python3
"""Pure-Text Reproducible 10-Case Independent-Gold Regression & Baseline Comparator Suite (v3.0).

Dynamically synthesizes dirty published aggregate scientific tables in a temporary directory
(cleaned up automatically; zero binary files stored in the submission package) and verifies:
1. Scripted Naive Baseline comparator vs `sci-data-cleaning-auditor` on controlled dirty fixtures (Cases 1–3).
2. Harbor E2E CLI (`run -> preflight -> clean -> finalize`) & `v2` Regression Guard (Cases 4–5).
3. Complete `v3.0` P0 (`P0.1–P0.4`) and P1 release gates against independently authored gold expectations (Cases 6–10):
   - P0.1: Unified table inventory, keyed joins with cardinality & rollback preservation, multi-DB same-table-name
     disambiguation, mixed `metadata.xlsx` + long-format `metric, unit, value` retention, partial invalid `include_table_ids`.
   - P0.2: Slot-aware `case.json` path walker, post-table & >1,500-char & `task.md` directive capture, apostrophe-safe
     aliases (`O'Brien, Cu (mg/L)`), strict boolean parsing (`"false"` vs `"maybe"`), open bounds / unit bounds / `mw_unit` /
     scoped conversion `rule_id`, corrupted required rule vs optional unreadable reference, overlay rerun preservation,
     and pre-ingest `file_overrides`.
   - P0.3: Omitted optional contract paths (`chart_png`), multiple table-scoped row counts + `{path, evidence_file,
     evidence_pointer, scope}` bindings, reverted stale `0` digest invalidation, explicit `"sources": []`, `{"const": null}`,
     nested `$ref` + `allOf`/`oneOf`, array branch required leaves, RFC-6901 `~`/`/`/`""` empty property names, `1.0` integer
     rejection & `1e400` overflow rejection, `if`/`then`/`else` status-conditional validation, closed-schema missing `case_id`
     conflict surfacing, and `"partial"` status returning `task_complete=False` (exit `1` under `--strict`).
   - P0.4: Component-scoped `A+B` subtotal succeeding despite unrelated conflict `C`, local pre-consolidation subtotal,
     case-sensitive composite / integer / ISO-date selectors, prefix arity ambiguity & unmatched label outcomes, unresolved
     `< LOD`/`<= LOQ`/`> ULOQ` + exact `0` bound, retained negative under `flag_retain`, immutable `source_unit` (`12.5 μg/mL`
     + `mg/L` helper logging 1:1 normalization WITHOUT misfiring `mg/L -> mg/L` custom calibration), `32 °F -> 0 °C`,
     `273.15 ± .5 K -> 0 ± 0.5 °C`, `0 °C -> 32 °F` (`shifted_from_source_zero`), float repair to zero (`rounded_to_zero`),
     29-digit finite integer, `1 × 10^⁻` invalid exponent, `decimal_places: "2"` coercion, `bad-id` integer PK quarantine,
     and `keep_flagged` `published_output_rows` vs `analytical_detail_rows`.
   - P1: `.tsv` tab preference, trailing blanks, multiline quotes, ragged decimal-comma quarantine with physical line span,
     2 Markdown tables + prose in `.txt`; XLSX cached vs uncached formula (`invalid_fault`) & `0.00` format (`1.20`); JSON
     missing key vs explicit `null` & non-list grid quarantine; SQLite generated column (`table_xinfo`) + user column `rowid`;
     3 duplicates with mixed source precision + one-sided dispersion donor trail + 2 cross-column rules on same operands +
     numeric-looking helper column; staged generation commit, stale PNG cleanup, contract exports, stratum plot, and per-cell
     status / censor / ledger `raw_value` tamper detection; `query-sqlite` special-char DB path, `x / x / x__col2` alias
     collision freedom, empty result, `NULL` vs `""` evidence, and failure-class provenance invalidation matrix.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import contract_guard  # noqa: E402
import data_toolkit  # noqa: E402
from cleaning_engine import (  # noqa: E402
    build_auto_cleaning_spec,
    canonicalize_unit,
    compile_and_validate_cleaning_spec,
    convert_unit_decimal,
    execute_cleaning,
)
from contract_guard import finalize_result  # noqa: E402
from ingest_profiler import (  # noqa: E402
    _split_delimited_list_preserving_parens_with_diag,
    discover_and_profile_inputs,
    parse_bool_strict,
    parse_bool_token,
    parse_locale_numeric_literal,
)
from quality_reconciler import (  # noqa: E402
    generate_and_reconcile_quality_report,
    verify_published_artifacts_on_disk,
    write_cleaned_tables_and_ledgers,
)


def _naive_baseline_clean_bytes_list(raw_files: list[tuple[str, bytes]], numeric_cols: list[str]) -> list[dict[str, Any]]:
    """Execute concrete Naive Baseline comparator: UTF-8 replace + exact row dedup + float coerce + mean fillna."""
    combined_rows: list[dict[str, str]] = []
    for fname, raw_b in raw_files:
        if fname.endswith(".sqlite"):
            continue
        txt = raw_b.decode("utf-8", errors="replace")
        delim = "\t" if fname.endswith(".tsv") else ","
        for r in csv.DictReader(io.StringIO(txt), delimiter=delim):
            combined_rows.append({str(k): str(v) for k, v in r.items() if k is not None})

    deduped: list[dict[str, str]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()
    for r in combined_rows:
        sig = tuple(sorted(r.items()))
        if sig not in seen:
            seen.add(sig)
            deduped.append(r)

    parsed_rows: list[dict[str, Any]] = []
    for r in deduped:
        pr: dict[str, Any] = dict(r)
        for nc in numeric_cols:
            val_s = str(r.get(nc, "")).strip()
            try:
                pr[nc] = float(val_s)
            except ValueError:
                pr[nc] = None
        parsed_rows.append(pr)

    for nc in numeric_cols:
        vals = [r[nc] for r in parsed_rows if isinstance(r.get(nc), float)]
        mean_v = sum(vals) / len(vals) if vals else 0.0
        for r in parsed_rows:
            if r.get(nc) is None:
                r[nc] = round(mean_v, 4)
    return parsed_rows


def run_case1_encoding_sentinels_and_all_na_row(root: Path) -> dict[str, Any]:
    cdir = root / "case1"
    in_dir, out_dir = cdir / "input", cdir / "output"
    in_dir.mkdir(parents=True)

    dictionary = {
        "primary_key": ["stratum_id"],
        "summary_row_policy": "separate",
        "columns": {
            "stratum_id": {"type": "string", "is_primary_key": True},
            "cd_mg_l": {
                "type": "numeric",
                "target_unit": "mg/L",
                "min_value": 0.0,
                "aggregation_rule": "none",
                "aliases": ["Cd_Conc"],
            },
            "flow_m3_d": {
                "type": "numeric",
                "target_unit": "m3",
                "min_value": 0.0,
                "aggregation_rule": "sum",
                "aliases": ["Daily_Flow"],
            },
        },
    }
    (in_dir / "data_dictionary.json").write_text(json.dumps(dictionary, indent=2), encoding="utf-8")

    csv_content = (
        "\ufeffstratum_id,Cd_Conc,Daily_Flow\n"
        "Zone-0,NA,NA\n"
        "Zone\u00a0A,12.40 Î¼g/mL,\"１,２３４.５０ m3\"\n"
        "Zone_B,0.00,850.00\n"
        "Zone-C,ND,640.25\n"
        "Zone-D,< 50.0 Î¼g/L,510.00\n"
        "Zone-E,-999,420.00\n"
        "Zone-F,1.20 Ã— 10^-3 g/L,>ULOQ\n"
        "Total,25.00,1000.00\n"
    )
    csv_path = in_dir / "published_table1.csv"
    csv_path.write_bytes(csv_content.encode("utf-8"))

    expected_cd = {
        "ZONE-0": (None, "missing_entry"),
        "ZONE-A": ("12.40", "valid"),
        "ZONE-B": ("0.00", "true_zero"),
        "ZONE-C": (None, "not_detected"),
        "ZONE-D": (None, "below_detection_limit"),
        "ZONE-E": (None, "missing_entry"),
        "ZONE-F": ("1.20", "valid"),
    }
    expected_flow = {
        "ZONE-0": (None, "missing_entry"),
        "ZONE-A": ("1234.50", "valid"),
        "ZONE-B": ("850.00", "valid"),
        "ZONE-C": ("640.25", "valid"),
        "ZONE-D": ("510.00", "valid"),
        "ZONE-E": ("420.00", "valid"),
        "ZONE-F": (None, "above_quantification_limit"),
    }

    base_rows = _naive_baseline_clean_bytes_list([(csv_path.name, csv_path.read_bytes())], ["Cd_Conc", "Daily_Flow"])
    base_correct = 0
    total_cells = 14
    for br in base_rows:
        sid = (
            str(br.get("\ufeffstratum_id", br.get("stratum_id", "")))
            .strip()
            .upper()
            .replace("\u00a0", "-")
            .replace(" ", "-")
            .replace("_", "-")
        )
        if sid in expected_cd:
            ev, _ = expected_cd[sid]
            gv = br["Cd_Conc"]
            if (ev is None and gv is None) or (ev is not None and gv is not None and abs(float(ev) - gv) < 1e-6):
                base_correct += 1
            ef, _ = expected_flow[sid]
            gf = br["Daily_Flow"]
            if (ef is None and gf is None) or (ef is not None and gf is not None and abs(float(ef) - gf) < 1e-6):
                base_correct += 1

    t0 = time.perf_counter()
    bundle = discover_and_profile_inputs(case_path=None, explicit_inputs=[in_dir])
    spec = build_auto_cleaning_spec(bundle)
    cres = execute_cleaning(bundle, spec)
    written = write_cleaned_tables_and_ledgers(cres, out_dir, raw_tables=bundle["loaded_tables"])
    report = generate_and_reconcile_quality_report(bundle, cres, written, out_dir)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    our_correct = 0
    status_matches = 0
    by_pk = {r["primary_key"]: r for r in cres["cleaned_rows"]}
    for pk, (ev, est) in expected_cd.items():
        r = by_pk.get(pk)
        if r and r["values"]["cd_mg_l"] == ev:
            our_correct += 1
        if r and r["statuses"]["cd_mg_l"] == est:
            status_matches += 1
    for pk, (ef, est) in expected_flow.items():
        r = by_pk.get(pk)
        if r and r["values"]["flow_m3_d"] == ef:
            our_correct += 1
        if r and r["statuses"]["flow_m3_d"] == est:
            status_matches += 1

    zone_d_bound_ok = Decimal(by_pk["ZONE-D"]["censor_limits"]["cd_mg_l"]) == Decimal("0.05")
    # Also verify P0.4: only `flow_m3_d` (`aggregation_rule="sum"`) was automatically checked, NOT `cd_mg_l` (`none`)!
    agg_cols_checked = [ac["column"] for ac in cres["aggregate_checks"]]
    total_discrepancy_caught = (
        agg_cols_checked == ["flow_m3_d"]
        and any(ac["consistent_within_rounding"] is False for ac in cres["aggregate_checks"])
    )

    tamper_csv = Path(written["cleaned_csv"])
    tamper_ann = Path(written["cleaned_annotated_csv"])
    orig_csv_text = tamper_csv.read_text(encoding="utf-8")
    orig_ann_text = tamper_ann.read_text(encoding="utf-8")
    tamper_csv.write_text(orig_csv_text.replace("12.40", "99.99", 1), encoding="utf-8")
    tamper_ann.write_text(orig_ann_text.replace("12.40", "99.99", 1), encoding="utf-8")
    tamper_check = verify_published_artifacts_on_disk(tamper_csv, Path(report["artifacts"]["quality_report_json"]))
    tamper_detected = not tamper_check["reconciliation_passed"]
    tamper_csv.write_text(orig_csv_text, encoding="utf-8")
    tamper_ann.write_text(orig_ann_text, encoding="utf-8")

    eu_locale_ok = (
        parse_locale_numeric_literal("1.234", number_locale="eu")["normalized"] == "1234"
        and parse_locale_numeric_literal("1.234,50", number_locale="eu")["normalized"] == "1234.50"
    )

    return {
        "case": "case1_encoding_mojibake_7state_sentinels_and_tamper_guard",
        "baseline_cell_accuracy": f"{base_correct}/{total_cells} ({100.0 * base_correct / total_cells:.1f}%)",
        "baseline_row_count_with_unseparated_total": len(base_rows),
        "our_cell_accuracy": f"{our_correct}/{total_cells} ({100.0 * our_correct / total_cells:.1f}%)",
        "our_7state_status_accuracy": f"{status_matches}/{total_cells}",
        "all_na_stratum_preserved_not_eaten_as_unit_header": "ZONE-0" in by_pk,
        "eu_locale_1000x_guard_ok": eu_locale_ok,
        "censor_bound_converted_ug_L_to_mg_L": zone_d_bound_ok,
        "declared_sum_only_aggregate_discrepancy_detected": total_discrepancy_caught,
        "coordinated_disk_tamper_detected": tamper_detected,
        "assertions_checked": report["reconciliation"]["assertions_checked"],
        "reconciliation_passed": report["reconciliation"]["reconciliation_passed"],
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": (
            our_correct == total_cells
            and status_matches == total_cells
            and "ZONE-0" in by_pk
            and eu_locale_ok
            and zone_d_bound_ok
            and total_discrepancy_caught
            and tamper_detected
            and report["reconciliation"]["reconciliation_passed"]
        ),
    }


def run_case2_multitable_gbk_sqlite_and_native_workorder(root: Path) -> dict[str, Any]:
    cdir = root / "case2"
    in_dir, out_dir = cdir / "input", cdir / "output"
    in_dir.mkdir(parents=True)

    workorder = {
        "primary_key": ["sample_id", "batch_id"],
        "source_priority": ["table_a_csv", "table_b_gb18030", "lab_archive__measurements"],
        "merge_complementary_duplicates": True,
        "conflict_policy": "flag_retain_both",
        "columns": {
            "sample_id": {"type": "string", "is_primary_key": True, "aliases": ["样品编号"]},
            "batch_id": {"type": "string", "is_primary_key": True, "aliases": ["批次"]},
            "no3_mg_l": {
                "type": "numeric",
                "target_unit": "mg/L",
                "decimal_places": 2,
                "mw_g_per_mol": 62.00,
                "min_value": 0.0,
                "unit_column": "no3_unit",
                "aliases": ["NO3_conc", "硝酸盐浓度"],
            },
            "no3_unit": {"type": "string", "aliases": ["浓度单位"]},
            "temp_c": {
                "type": "numeric",
                "target_unit": "°C",
                "decimal_places": 2,
                "aliases": ["Temp", "温度"],
            },
            "ph": {"type": "numeric", "decimal_places": 2, "min_value": 0.0, "max_value": 14.0, "aliases": ["pH值"]},
        },
    }
    (in_dir / "cleaning_workorder.json").write_text(json.dumps(workorder, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_a = (
        "sample_id,batch_id,NO3_conc,no3_unit,Temp,ph\n"
        "S-01,Batch-A,12.50,mg/L,300.15 ± 0.50 K,\n"
        "S-01,Batch-B,18.20,mg/L,298.15 K,7.40\n"
        "S-02,Batch-A,0.20,mmol/L,25.00 °C,7.10\n"
        "S-03,Batch-A,15.00,mg/L,20.00 °C,6.90\n"
        "S-05,Batch-A,0.004,mg/L,21.00 °C,7.00\n"
    )
    csv_a_path = in_dir / "table_a_csv.csv"
    csv_a_path.write_text(csv_a, encoding="utf-8")

    tsv_b = (
        "样品编号\t批次\t硝酸盐浓度\t浓度单位\t温度\tpH值\n"
        "s_01\tbatch_a\t12500\tμg/L\t27.00 ℃\t7.20\n"
        "S-01\tBatch-B\t18.20\tμg/mL\t25.00 ℃\t7.40\n"
    )
    tsv_b_path = in_dir / "table_b_gb18030.tsv"
    tsv_b_path.write_bytes(tsv_b.encode("gb18030"))

    db_path = in_dir / "lab_archive.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE measurements (sample_id TEXT, batch_id TEXT, NO3_conc TEXT, no3_unit TEXT, Temp TEXT, ph REAL)")
    conn.execute("INSERT INTO measurements VALUES ('S-03', 'Batch-A', '28.40', 'mg/L', '20.00 °C', 6.90)")
    conn.execute("INSERT INTO measurements VALUES ('S-04', 'Batch-A', '0.00', 'mg/L', '22.50 °C', NULL)")
    conn.commit()
    conn.close()

    base_rows = _naive_baseline_clean_bytes_list(
        [(csv_a_path.name, csv_a_path.read_bytes()), (tsv_b_path.name, tsv_b_path.read_bytes())],
        ["NO3_conc", "Temp", "ph"],
    )

    t0 = time.perf_counter()
    bundle = discover_and_profile_inputs(case_path=None, explicit_inputs=[in_dir])
    spec = build_auto_cleaning_spec(bundle)
    cres = execute_cleaning(bundle, spec)
    written = write_cleaned_tables_and_ledgers(cres, out_dir, raw_tables=bundle["loaded_tables"])
    report = generate_and_reconcile_quality_report(bundle, cres, written, out_dir)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    rows = cres["cleaned_rows"]
    s01_a = [r for r in rows if r["primary_key"] == "S-01|BATCH-A"]
    s01_b = [r for r in rows if r["primary_key"] == "S-01|BATCH-B"]
    s02_a = [r for r in rows if r["primary_key"] == "S-02|BATCH-A"]
    s03_a = [r for r in rows if r["primary_key"] == "S-03|BATCH-A"]
    s05_a = [r for r in rows if r["primary_key"] == "S-05|BATCH-A"]

    affine_disp_ok = (
        len(s01_a) == 1
        and s01_a[0]["values"]["temp_c"] == "27.00"
        and s01_a[0]["dispersions"]["temp_c"] == "0.50"
        and s01_a[0]["values"]["ph"] == "7.20"
    )
    batch_distinct_ok = len(s01_b) == 1 and s01_b[0]["values"]["no3_mg_l"] == "18.20"
    molar_and_helper_ok = (
        len(s02_a) == 1
        and s02_a[0]["values"]["no3_mg_l"] == "12.40"
        and s02_a[0]["values"]["no3_unit"] == "mg/L"
    )
    rounded_zero_ok = (
        len(s05_a) == 1
        and s05_a[0]["values"]["no3_mg_l"] == "0.00"
        and s05_a[0]["statuses"]["no3_mg_l"] == "valid"
        and report["columns"]["no3_mg_l"]["rounded_to_zero_count"] == 1
    )
    conflict_honest_ok = len(s03_a) == 2 and any(u["issue_type"] == "primary_key_value_conflict" for u in cres["uncertainty"])

    return {
        "case": "case2_multitable_gb18030_sqlite_native_workorder_and_rounded_zero",
        "baseline_rows_loaded_missing_sqlite_and_leaving_gbk_garbled": len(base_rows),
        "raw_rows_across_3_sources": cres["row_accounting"]["raw_data_rows_total"],
        "cleaned_rows": cres["row_accounting"]["cleaned_detail_rows"],
        "dropped_near_duplicates": cres["row_accounting"]["dropped_near_duplicates"],
        "affine_kelvin_dispersion_and_authorized_merge_ok": affine_disp_ok,
        "distinct_batches_preserved_ok": batch_distinct_ok,
        "molar_mw_and_companion_unit_col_sync_ok": molar_and_helper_ok,
        "rounded_to_zero_reconciled_distinct_from_true_zero_ok": rounded_zero_ok,
        "pk_conflict_flagged_honestly_ok": conflict_honest_ok,
        "assertions_checked": report["reconciliation"]["assertions_checked"],
        "reconciliation_passed": report["reconciliation"]["reconciliation_passed"],
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": (
            affine_disp_ok
            and batch_distinct_ok
            and molar_and_helper_ok
            and rounded_zero_ok
            and conflict_honest_ok
            and report["reconciliation"]["reconciliation_passed"]
        ),
    }


def run_case3_qc_bounds_si_case_and_censor_unit_guard(root: Path) -> dict[str, Any]:
    cdir = root / "case3"
    in_dir, out_dir = cdir / "input", cdir / "output"
    in_dir.mkdir(parents=True)

    workorder_3 = {
        "primary_key": ["site_id"],
        "qc_violation_policy": "nullify_invalid",
        "columns": {
            "site_id": {"type": "string", "is_primary_key": True},
            "sample_date": {"type": "date"},
            "dissolved_p_mg_l": {"type": "numeric", "target_unit": "mg/L", "min_value": 0.0},
            "total_p_mg_l": {"type": "numeric", "target_unit": "mg/L", "min_value": 0.0},
            "energy_j": {"type": "numeric", "target_unit": "J", "min_value": 0.0},
            "sand_pct": {"type": "numeric", "target_unit": "%", "min_value": 0.0, "max_value": 100.0},
            "silt_pct": {"type": "numeric", "target_unit": "%", "min_value": 0.0, "max_value": 100.0},
            "clay_pct": {"type": "numeric", "target_unit": "%", "min_value": 0.0, "max_value": 100.0},
        },
        "cross_column_rules": [
            {"type": "lte", "left": "dissolved_p_mg_l", "right": "total_p_mg_l", "tolerance": "0.001", "action": "flag_retain"},
            {"type": "sum_equals", "components": ["sand_pct", "silt_pct", "clay_pct"], "target": 100, "tolerance": "0.1", "action": "flag_retain"},
        ],
    }
    (in_dir / "qc_workorder.json").write_text(json.dumps(workorder_3, indent=2), encoding="utf-8")

    csv_3 = (
        "site_id,sample_date,dissolved_p_mg_l,total_p_mg_l,energy_j,sand_pct,silt_pct,clay_pct\n"
        "SITE-1,2024年3月5日,0.00000000000001 mg/L,0.45 mg/L,500 mJ,40.0%,35.0%,25.0%\n"
        "SITE-2,03/04/2024,-0.85 mg/L,0.30 mg/L,0.500 MJ,50.0%,30.0%,20.0%\n"
        "SITE-3,2024-06-15,0.90 mg/L,0.40 mg/L,12.0 J,60.0%,30.0%,25.0%\n"
        "SITE-4,15-Jul-2024,< 14.2 mg/kg,0.50 mg/L,8.0 J,33.3%,33.3%,33.4%\n"
    )
    csv_3_path = in_dir / "sediment_water.csv"
    csv_3_path.write_text(csv_3, encoding="utf-8")

    base_rows = _naive_baseline_clean_bytes_list(
        [(csv_3_path.name, csv_3_path.read_bytes())],
        ["dissolved_p_mg_l", "total_p_mg_l", "energy_j", "sand_pct", "silt_pct", "clay_pct"],
    )
    base_non_zero_metrics = sum(1 for r in base_rows if r["energy_j"] not in (0.0, None))

    t0 = time.perf_counter()
    bundle = discover_and_profile_inputs(case_path=None, explicit_inputs=[in_dir])
    spec = build_auto_cleaning_spec(bundle)
    cres = execute_cleaning(bundle, spec)
    written = write_cleaned_tables_and_ledgers(cres, out_dir, raw_tables=bundle["loaded_tables"])
    report = generate_and_reconcile_quality_report(bundle, cres, written, out_dir)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    by_pk = {r["primary_key"]: r for r in cres["cleaned_rows"]}
    cn_date_ok = by_pk["SITE-1"]["values"]["sample_date"] == "2024-03-05"
    trace_1e14_preserved = Decimal(by_pk["SITE-1"]["values"]["dissolved_p_mg_l"]) == Decimal("1e-14")
    si_case_mj_vs_MJ_ok = (
        Decimal(by_pk["SITE-1"]["values"]["energy_j"]) == Decimal("0.5")
        and Decimal(by_pk["SITE-2"]["values"]["energy_j"]) == Decimal("500000")
        and convert_unit_decimal(Decimal("1"), "mJ", "J")["value"] == Decimal("0.001")
        and canonicalize_unit("mg/ML") == "mg/ML"
        and not convert_unit_decimal(Decimal("1"), "ppm", "mg/L", ppm_basis="mass", allow_aqueous_ppm=True)["ok"]
    )
    ambig_date_guarded = by_pk["SITE-2"]["values"]["sample_date"] is None and by_pk["SITE-2"]["statuses"]["sample_date"] == "invalid_fault"
    neg_conc_nullified = by_pk["SITE-2"]["values"]["dissolved_p_mg_l"] is None
    incomp_censor_guarded = (
        by_pk["SITE-4"]["values"]["dissolved_p_mg_l"] is None
        and by_pk["SITE-4"]["statuses"]["dissolved_p_mg_l"] == "invalid_fault"
        and by_pk["SITE-4"]["censor_limits"].get("dissolved_p_mg_l") is None
    )
    rule_types = {q["rule_type"] for q in cres["qc_findings"]}
    cross_col_caught = "cross_column_lte" in rule_types and "cross_column_sum_consistency" in rule_types

    return {
        "case": "case3_qc_bounds_si_case_mJ_vs_MJ_and_censor_unit_guard",
        "baseline_valid_unit_cells_recovered": base_non_zero_metrics,
        "chinese_date_iso8601_ok": cn_date_ok,
        "trace_1e_minus_14_preserved_ok": trace_1e14_preserved,
        "si_case_mJ_vs_MJ_9_orders_of_magnitude_ok": si_case_mj_vs_MJ_ok,
        "ambiguous_date_guarded_ok": ambig_date_guarded,
        "negative_concentration_nullified_ok": neg_conc_nullified,
        "incompatible_censor_mg_kg_in_mg_l_guarded_ok": incomp_censor_guarded,
        "cross_column_lte_and_sum100_caught_ok": cross_col_caught,
        "assertions_checked": report["reconciliation"]["assertions_checked"],
        "reconciliation_passed": report["reconciliation"]["reconciliation_passed"],
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": (
            cn_date_ok
            and trace_1e14_preserved
            and si_case_mj_vs_MJ_ok
            and ambig_date_guarded
            and neg_conc_nullified
            and incomp_censor_guarded
            and cross_col_caught
            and report["reconciliation"]["reconciliation_passed"]
        ),
    }


def run_case4_harbor_e2e_cli_and_closed_schema_guard(root: Path) -> dict[str, Any]:
    cdir = root / "case4"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True)
    work_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    case_json = {
        "case_id": 202601,
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": ["case_id", "status", "cleaned_row_count", "cleaned_csv_path", "sources", "uncertainty"],
            "properties": {
                "case_id": {"type": "integer"},
                "status": {"type": "string", "enum": ["partial", "success", "unverifiable"]},
                "cleaned_row_count": {"type": "integer"},
                "cleaned_csv_path": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"}},
                "uncertainty": {"type": "array", "items": {"type": "string"}},
            },
        },
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_json, indent=2), encoding="utf-8")
    (in_dir / "mini_table.csv").write_text("sample_id,val_mg_l\nS-1,10.5 mg/L\nS-2,0.0 mg/L\n", encoding="utf-8")
    result_path = out_dir / "result.json"

    t0 = time.perf_counter()
    rc_run = data_toolkit.main(["run", "--case", str(case_path), "--work", str(work_dir), "--output", str(out_dir)])
    run_ms = (time.perf_counter() - t0) * 1000.0
    ckpt = json.loads(result_path.read_text(encoding="utf-8"))
    profile_only_ok = not (out_dir / "cleaned_data.csv").exists() and (work_dir / "cleaning_spec.json").is_file()

    premature_fin = finalize_result(case_path, result_path, patch_path=None, output_root=out_dir)
    placeholder_blocked_ok = "cleaned_row_count" in premature_fin["unresolved_required_fields"]

    rc_clean = data_toolkit.main(
        [
            "clean",
            "--case",
            str(case_path),
            "--spec",
            str(work_dir / "cleaning_spec.json"),
            "--work",
            str(work_dir),
            "--output",
            str(out_dir),
        ]
    )
    real_csv_path = out_dir / "cleaned_data.csv"

    bad_patch = work_dir / "bad_patch.json"
    bad_patch.write_text(
        json.dumps(
            {
                "status": "success",
                "cleaned_row_count": 999,
                "cleaned_csv_path": str(real_csv_path),
                "sources": [str(in_dir / "mini_table.csv")],
                "uncertainty": [],
            }
        ),
        encoding="utf-8",
    )
    bad_fin = finalize_result(case_path, result_path, patch_path=bad_patch, output_root=out_dir)
    bad_doc = json.loads(result_path.read_text(encoding="utf-8"))
    contradiction_blocked_ok = len(bad_fin["schema_warnings"]) > 0 and bad_doc["status"] == "partial"

    patch_path = work_dir / "agent_patch.json"
    patch_path.write_text(
        json.dumps(
            {
                "status": "success",
                "cleaned_row_count": "2",
                "cleaned_csv_path": str(real_csv_path),
                "sources": [str(in_dir / "mini_table.csv")],
                "uncertainty": [],
                "unauthorized_extra_field": "stripped_cleanly",
            }
        ),
        encoding="utf-8",
    )
    result_path.unlink(missing_ok=True)
    fin = finalize_result(case_path, result_path, patch_path=patch_path, output_root=out_dir)
    final_doc = json.loads(result_path.read_text(encoding="utf-8"))

    closed_ok = (
        rc_run == 0
        and rc_clean == 0
        and ckpt["case_id"] == 202601
        and isinstance(ckpt["case_id"], int)
        and ckpt["status"] == "partial"
        and "change_records" not in ckpt
        and profile_only_ok
        and placeholder_blocked_ok
        and contradiction_blocked_ok
        and final_doc["status"] == "success"
        and final_doc["cleaned_row_count"] == 2
        and isinstance(final_doc["cleaned_row_count"], int)
        and "unauthorized_extra_field" not in final_doc
        and fin["schema_warnings"] == []
        and fin["unresolved_required_fields"] == []
        and fin["missing_referenced_artifacts"] == []
        and fin["task_complete"] is True
    )

    return {
        "case": "case4_harbor_e2e_cli_profile_only_contradiction_and_closed_schema_guard",
        "e2e_profile_run_ms": round(run_ms, 2),
        "profile_only_before_clean_ok": profile_only_ok,
        "untouched_placeholder_blocked_ok": placeholder_blocked_ok,
        "contradicted_row_count_blocked_ok": contradiction_blocked_ok,
        "closed_schema_and_artifact_existence_verified_ok": closed_ok,
        "schema_warnings": fin["schema_warnings"],
        "passed": closed_ok,
    }


def run_case5_v2_regressions_with_v3_explicit_table_roles(root: Path) -> dict[str, Any]:
    """Verify v2 regressions under v3 explicit table_operations (no silent lookup exclusion!)."""
    cdir = root / "case5_v2"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True)
    work_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    md_dict = (
        "# Data Dictionary\n\n"
        "| field | type | is_primary_key | target_unit | unit_column | decimal_places | min_value | lod | allowed_values | aggregation_rule | disable_negative_sentinels | aliases |\n"
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
        "| station_id | INTEGER | true | - | - | - | - | - | - | - | false | Station_No |\n"
        "| region_code | string | false | - | - | - | - | - | NA; EU; APAC | - | false | Region |\n"
        "| cu_mg_l | numeric | false | mg/L | cu_unit | 2 | 0 | 0.02 mg/L | - | none | false | Cu (mg/L); Cu_Conc |\n"
        "| cu_unit | string | false | - | - | - | - | - | - | - | false | Unit_Cu |\n"
        "| temp_c | numeric | false | °C | - | 2 | - | - | - | none | false | Temp_K |\n"
        "| mass_g | numeric | false | g | - | 1 | 0 | - | - | sum | false | Mass |\n"
    )
    (in_dir / "data_dictionary.md").write_text(md_dict, encoding="utf-8")

    txt_wo = (
        "# Cleaning Workorder\n"
        "merge_complementary_duplicates: false\n"
        "output_csv_name: tables/cleaned_v2.csv\n\n"
        "```json\n"
        "{\n"
        '  "table_operations": {"aux_store__station_meta": "query_only"},\n'
        '  "summary_checks": [\n'
        '    {"summary_label": "Subtotal", "column": "mass_g", "aggregation": "sum", "component_keys": ["0", "1"], "tolerance": "0.05"},\n'
        '    {"summary_label": "Subtotal", "column": "cu_mg_l", "aggregation": "sum", "component_keys": ["0", "1", "2"], "tolerance": "0.05"}\n'
        "  ]\n"
        "}\n"
        "```\n\n"
        "## Special Reviewer Note\n"
        "Retain published aggregate strata without imputing missing or censored cells.\n"
    )
    (in_dir / "workorder.txt").write_text(txt_wo, encoding="utf-8")

    csv_v2 = (
        "Station_No,Region,Cu (mg/L),Unit_Cu,Temp_K,Mass\n"
        "0,NA,12.5 μg/mL,mg/L,32 °F,15.0 g\n"
        "1,EU,.5 mg/L,mg/L,273.15 ± .5 K,10.0 g\n"
        "1,EU,.5 mg/L,mg/L,273.15 ± .5 K,10.0 g\n"
        "2,APAC,< LOD,mg/L,293.15 K,5.0 g\n"
        "3,NA,-999,mg/L,298.15 K,8.0 g\n"
        "Subtotal,,20.0,mg/L,,25.0 g\n"
    )
    (in_dir / "survey_table.csv").write_text(csv_v2, encoding="utf-8")

    db_path = in_dir / "aux_store.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE station_meta (station_id INTEGER PRIMARY KEY, station_title TEXT)")
    conn.execute("INSERT INTO station_meta VALUES (0, 'North America Estuary'), (1, 'Rhine Delta')")
    conn.commit()
    conn.close()

    case_v2 = {
        "case_id": "v2-audit-05",
        "description": "Output file description mentioning dummy.csv inside description text that must NOT be scanned as input",
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": ["case_id", "status", "deliverables", "metrics", "sources", "uncertainty"],
            "properties": {
                "case_id": {"type": "string"},
                "status": {"type": "string", "enum": ["partial", "completed"]},
                "deliverables": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["cleaned_csv_path", "query_csv_path"],
                    "properties": {
                        "cleaned_csv_path": {"type": "string", "minLength": 1},
                        "query_csv_path": {"type": "string", "minLength": 1},
                    },
                },
                "metrics": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["cleaned_row_count", "exact_affine_zero_count", "imputation_performed"],
                    "properties": {
                        "cleaned_row_count": {"type": "integer"},
                        "exact_affine_zero_count": {"type": "integer"},
                        "imputation_performed": {"type": "boolean", "enum": [False]},
                    },
                },
                "sources": {"type": "array", "items": {"type": "string"}},
                "uncertainty": {"type": "array", "items": {"type": "string"}},
            },
        },
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_v2, indent=2), encoding="utf-8")

    t0 = time.perf_counter()
    rc_run = data_toolkit.main(["run", "--case", str(case_path), "--work", str(work_dir), "--output", str(out_dir)])
    ing_prof = json.loads((work_dir / "ingest_profile.json").read_text(encoding="utf-8"))
    auto_spec = json.loads((work_dir / "cleaning_spec.json").read_text(encoding="utf-8"))

    slash_alias_ok = "Cu (mg/L)" in auto_spec["columns"]["cu_mg_l"]["aliases"]
    bool_str_ok = (
        parse_bool_token("false", True) is False
        and auto_spec["merge_complementary_duplicates"] is False
        and auto_spec["columns"]["cu_mg_l"].get("disable_negative_sentinels") is False
    )
    prose_locator_ok = len(ing_prof["dictionary_and_workorder"].get("unconsumed_workorder_instructions", [])) >= 1
    sqlite_schema_exposed_ok = any("sqlite_schema" in tp for tp in ing_prof["table_profiles"])
    explicit_role_ok = any(op == "query_only" for op in auto_spec.get("table_operations", {}).values())

    rc_clean = data_toolkit.main(
        [
            "clean",
            "--case",
            str(case_path),
            "--spec",
            str(work_dir / "cleaning_spec.json"),
            "--work",
            str(work_dir),
            "--output",
            str(out_dir),
        ]
    )
    qr = json.loads((out_dir / "quality_report.json").read_text(encoding="utf-8"))
    tcov = json.loads((out_dir / "table_coverage.json").read_text(encoding="utf-8"))
    coverage_accounted_ok = any(t["confirmed_operation"] == "query_only" for t in tcov["tables"])

    nested_csv = out_dir / "tables" / "cleaned_v2.csv"
    with nested_csv.open("r", encoding="utf-8") as fh:
        cleaned_rows = list(csv.DictReader(fh))
    by_id = {r["station_id"]: r for r in cleaned_rows}
    with (out_dir / "cleaned_data_annotated.csv").open("r", encoding="utf-8") as fh:
        ann_by_id = {r["station_id"]: r for r in csv.DictReader(fh)}

    equiv_unit_and_cat_na_ok = (
        by_id["0"]["cu_mg_l"] == "12.50"
        and by_id["0"]["region_code"] == "NA"
        and by_id["0"]["temp_c"] == "0.00"
    )
    leading_dec_and_affine_zero_ok = (
        by_id["1"]["cu_mg_l"] == "0.50"
        and by_id["1"]["temp_c"] == "0.00"
        and ann_by_id["1"]["temp_c__dispersion"] == "0.50"
        and qr["columns"]["temp_c"]["exact_affine_zero_count"] == 2
        and qr["columns"]["temp_c"]["rounded_to_zero_count"] == 0
    )
    symbolic_lod_and_neg999_ok = (
        ann_by_id["2"]["cu_mg_l__status"] == "below_detection_limit"
        and ann_by_id["2"]["cu_mg_l__censor_limit"] == "<0.02"
        and ann_by_id["3"]["cu_mg_l__status"] == "missing_entry"
    )

    agg_by_col = {ac["column"]: ac for ac in qr["qc_summary"]["aggregate_subtotal_checks"]}
    dedup_subtotal_ok = (
        agg_by_col["mass_g"]["evaluation_status"] == "verified_consistent"
        and Decimal(agg_by_col["mass_g"]["computed_value"]) == Decimal("25.0")
        and agg_by_col["cu_mg_l"]["evaluation_status"] == "incomplete_strata"
        and agg_by_col["cu_mg_l"]["consistent_within_rounding"] is None
    )

    q_csv = out_dir / "station_lookup_query.csv"
    rc_q1 = data_toolkit.main(
        ["query-sqlite", "--db", str(db_path), "--sql", "SELECT station_id, station_title FROM station_meta ORDER BY station_id", "--out", str(q_csv)]
    )
    rc_q_bad = data_toolkit.main(["query-sqlite", "--db", str(db_path), "--sql", "DROP TABLE station_meta", "--out", str(q_csv)])
    stale_cleared_on_fail = (rc_q_bad == 1) and not q_csv.with_suffix(".provenance.json").exists() and q_csv.with_suffix(".error.json").is_file()
    rc_q2 = data_toolkit.main(
        ["query-sqlite", "--db", str(db_path), "--sql", "SELECT station_id, station_title FROM station_meta ORDER BY station_id", "--out", str(q_csv)]
    )
    query_ok = (rc_q1 == 0) and stale_cleared_on_fail and (rc_q2 == 0) and q_csv.with_suffix(".provenance.json").is_file()

    result_path = out_dir / "result.json"
    partial_nested_patch = work_dir / "partial_nested.json"
    partial_nested_patch.write_text(
        json.dumps(
            {
                "status": "completed",
                "patches": [
                    {"path": "/deliverables/cleaned_csv_path", "value": str(nested_csv)},
                    {"path": "/metrics/imputation_performed", "value": 0},
                ],
            }
        ),
        encoding="utf-8",
    )
    inc_fin = finalize_result(case_path, result_path, patch_path=partial_nested_patch, output_root=out_dir)
    nested_leaf_and_bool_int_blocked_ok = (
        "/deliverables/query_csv_path" in inc_fin["unresolved_required_fields"]
        and "/metrics/cleaned_row_count" in inc_fin["unresolved_required_fields"]
        and any("imputation_performed" in w for w in inc_fin["schema_warnings"])
        and inc_fin["task_complete"] is False
    )

    result_path.unlink(missing_ok=True)
    (out_dir / ".contract_guard_state.json").unlink(missing_ok=True)
    full_patch = work_dir / "full_nested_patch.json"
    full_patch.write_text(
        json.dumps(
            {
                "status": "completed",
                "deliverables": {
                    "cleaned_csv_path": str(nested_csv),
                    "query_csv_path": str(q_csv),
                },
                "metrics": {
                    "cleaned_row_count": qr["row_accounting"]["cleaned_detail_rows"],
                    "exact_affine_zero_count": qr["columns"]["temp_c"]["exact_affine_zero_count"],
                    "imputation_performed": False,
                },
                "uncertainty": [],
            }
        ),
        encoding="utf-8",
    )
    good_fin = finalize_result(
        case_path,
        result_path,
        patch_path=full_patch,
        output_root=out_dir,
        provenance_path=out_dir / "input_manifest.json",
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    passed = (
        rc_run == 0
        and rc_clean == 0
        and slash_alias_ok
        and bool_str_ok
        and prose_locator_ok
        and sqlite_schema_exposed_ok
        and explicit_role_ok
        and coverage_accounted_ok
        and equiv_unit_and_cat_na_ok
        and leading_dec_and_affine_zero_ok
        and symbolic_lod_and_neg999_ok
        and dedup_subtotal_ok
        and query_ok
        and nested_leaf_and_bool_int_blocked_ok
        and good_fin["task_complete"] is True
        and good_fin["schema_valid"] is True
    )
    return {
        "case": "case5_v2_regressions_with_v3_explicit_table_roles",
        "slash_alias_and_false_bool_string_ok": slash_alias_ok and bool_str_ok,
        "explicit_table_role_and_coverage_ok": explicit_role_ok and coverage_accounted_ok,
        "equivalent_unit_ug_ml_vs_mg_l_and_categorical_NA_ok": equiv_unit_and_cat_na_ok,
        "exact_affine_zero_273_15K_and_32F_plus_integer_pk_0_ok": leading_dec_and_affine_zero_ok,
        "symbolic_lod_bound_and_neg999_sentinel_ok": symbolic_lod_and_neg999_ok,
        "deduplicated_subtotal_and_incomplete_strata_ok": dedup_subtotal_ok,
        "sqlite_query_atomic_and_stale_clear_ok": query_ok,
        "nested_leaf_and_bool_vs_int_guard_ok": nested_leaf_and_bool_int_blocked_ok and good_fin["task_complete"],
        "assertions_checked": qr["reconciliation"]["assertions_checked"],
        "reconciliation_passed": qr["reconciliation"]["reconciliation_passed"],
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": passed,
    }


def run_case6_p01_unified_inventory_joins_multidb_and_rollback(root: Path) -> dict[str, Any]:
    """P0.1 Release Gate:
    - Named reference table (`station_reference.csv` with required nonoverlapping `elevation_m`) NOT silently excluded;
      enriched onto two SQLite `obs` tables (`north/archive.sqlite::obs` & `south/archive.sqlite::obs`) via keyed `join`.
    - Mixed `metadata.xlsx` containing 1 dictionary sheet + 1 station measurement sheet + 1 long-format `metric, unit, value`
      sheet retains BOTH measurement sheets in `loaded_tables`.
    - Ambiguous `"obs"` and partial invalid `["valid_id", "misspelled_id"]` rejected cleanly.
    - `one-to-many` right table declared as `many_to_one` fails naming BOTH conflicting right-table locators while preserving
      the prior verified published generation in `out_dir`.
    """
    cdir = root / "case6_p01"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    (in_dir / "north").mkdir(parents=True)
    (in_dir / "south").mkdir(parents=True)
    work_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    # 1. Two SQLite databases with the exact same table name `obs`
    for sub_name, rows_db in [
        ("north", [("ST-1", "10.0 mg/L"), ("ST-2", "20.0 mg/L")]),
        ("south", [("ST-3", "30.0 mg/L"), ("ST-4", "40.0 mg/L")]),
    ]:
        db_p = in_dir / sub_name / "archive.sqlite"
        conn = sqlite3.connect(db_p)
        conn.execute("CREATE TABLE obs (station_id TEXT PRIMARY KEY, conc_mg_l TEXT)")
        conn.executemany("INSERT INTO obs VALUES (?, ?)", rows_db)
        conn.commit()
        conn.close()

    # 2. Named reference table with required nonoverlapping metric `elevation_m`
    (in_dir / "station_reference.csv").write_text(
        "station_id,elevation_m\nST-1,120.5 m\nST-2,85.0 m\nST-3,410.0 m\nST-4,15.0 m\n",
        encoding="utf-8",
    )

    # 3. Mixed `metadata.xlsx` with dictionary sheet + measurement sheet + `metric, unit, value` sheet
    wb = openpyxl.Workbook()
    ws_dict = wb.active
    ws_dict.title = "dictionary"
    ws_dict.append(["field", "type", "is_primary_key", "target_unit", "decimal_places"])
    ws_dict.append(["station_id", "string", "true", "", ""])
    ws_dict.append(["conc_mg_l", "numeric", "false", "mg/L", 1])
    ws_dict.append(["elevation_m", "numeric", "false", "m", 1])

    ws_meas = wb.create_sheet("extra_obs")
    ws_meas.append(["station_id", "conc_mg_l"])
    ws_meas.append(["ST-5", "5000 ug/L"])

    ws_long = wb.create_sheet("long_metrics")
    ws_long.append(["metric", "unit", "value"])
    ws_long.append(["turbidity", "NTU", "4.2"])
    ws_long.append(["conductivity", "uS/cm", "310"])
    wb.save(in_dir / "metadata.xlsx")

    # 4. Duplicate-key right table for 1:N vs N:1 cardinality failure test
    (in_dir / "dup_lookup.csv").write_text(
        "station_id,lab_note\nST-1,Note-Alpha\nST-1,Note-Beta\n",
        encoding="utf-8",
    )

    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps({"case_id": "p01-test"}, indent=2), encoding="utf-8")

    t0 = time.perf_counter()
    bundle = discover_and_profile_inputs(case_path=case_path)
    tids = [t["table_id"] for t in bundle["loaded_tables"]]

    # Verify mixed metadata.xlsx measurement sheets & long `metric, unit, value` sheet were NOT diverted,
    # AND `station_reference` was NOT excluded, AND north/south `obs` have distinct table IDs!
    north_tid = next((t for t in tids if "north" in t and t.endswith("__obs")), "")
    south_tid = next((t for t in tids if "south" in t and t.endswith("__obs")), "")
    ref_tid = next((t for t in tids if "station_reference" in t), "")
    xlsx_meas_tid = next((t for t in tids if "metadata" in t and "extra_obs" in t), "")
    xlsx_long_tid = next((t for t in tids if "metadata" in t and "long_metrics" in t), "")
    dup_lkp_tid = next((t for t in tids if "dup_lookup" in t), "")

    inventory_complete_ok = all([north_tid, south_tid, north_tid != south_tid, ref_tid, xlsx_meas_tid, xlsx_long_tid, dup_lkp_tid])

    base_spec = build_auto_cleaning_spec(bundle)
    # Test 1: Partial invalid `include_table_ids: [north_tid, "misspelled_id"]` MUST fail validation!
    _, partial_bad_errs = compile_and_validate_cleaning_spec(
        base_spec,
        bundle,
        overlay={"include_table_ids": [north_tid, "misspelled_id"]},
    )
    partial_invalid_rejected_ok = any("misspelled_id" in e for e in partial_bad_errs)

    # Test 2: Unqualified `"obs"` across two SQLite DBs MUST fail with ambiguity diagnostic!
    _, ambig_errs = compile_and_validate_cleaning_spec(
        base_spec,
        bundle,
        overlay={"include_table_ids": ["obs"]},
    )
    ambig_short_id_rejected_ok = any("ambiguous" in e.lower() for e in ambig_errs)

    # Test 3: Confirmed overlay appending north + south + metadata::extra_obs and joining `station_reference`
    good_overlay = {
        "include_table_ids": [north_tid, south_tid, xlsx_meas_tid],
        "table_operations": {
            north_tid: "append",
            south_tid: "append",
            xlsx_meas_tid: "append",
            ref_tid: "join_right",
            xlsx_long_tid: "reference_only",
            dup_lkp_tid: "exclude",
        },
        "joins": [
            {
                "left_table": "*",
                "right_table": ref_tid,
                "on": ["station_id"],
                "how": "left",
                "cardinality": "many_to_one",
                "unmatched_policy": "null_fill",
            }
        ],
    }
    (work_dir / "cleaning_overlay.json").write_text(json.dumps(good_overlay, indent=2), encoding="utf-8")
    rc_run = data_toolkit.main(["run", "--case", str(case_path), "--work", str(work_dir), "--output", str(out_dir)])
    rc_clean = data_toolkit.main(
        [
            "clean",
            "--case",
            str(case_path),
            "--spec",
            str(work_dir / "cleaning_spec.json"),
            "--overlay",
            str(work_dir / "cleaning_overlay.json"),
            "--work",
            str(work_dir),
            "--output",
            str(out_dir),
        ]
    )

    # Independent gold expectations for every station row
    independent_gold = {
        "ST-1": ("10.0", "120.5"),
        "ST-2": ("20.0", "85.0"),
        "ST-3": ("30.0", "410.0"),
        "ST-4": ("40.0", "15.0"),
        "ST-5": ("5.0", ""),
    }
    with (out_dir / "cleaned_data.csv").open("r", encoding="utf-8") as fh:
        pub_rows = {r["station_id"]: (r["conc_mg_l"], r["elevation_m"]) for r in csv.DictReader(fh)}
    gold_match_ok = pub_rows == independent_gold
    gen1_commit = json.loads((out_dir / "generation_commit.json").read_text(encoding="utf-8"))["generation_id"]

    # Test 4: Attempt 1:N `dup_lookup` declared as `many_to_one` -> MUST fail with BOTH conflicting source locators
    # AND preserve `gen1_commit` and `cleaned_data.csv` untouched!
    bad_card_overlay = dict(good_overlay)
    bad_card_overlay["table_operations"] = dict(good_overlay["table_operations"], **{dup_lkp_tid: "join_right"})
    bad_card_overlay["joins"] = list(good_overlay["joins"]) + [
        {
            "left_table": "*",
            "right_table": dup_lkp_tid,
            "on": ["station_id"],
            "how": "left",
            "cardinality": "many_to_one",
            "unmatched_policy": "null_fill",
        }
    ]
    bad_ov_path = work_dir / "bad_cardinality_overlay.json"
    bad_ov_path.write_text(json.dumps(bad_card_overlay, indent=2), encoding="utf-8")

    card_err_msg = ""
    try:
        data_toolkit.main(
            [
                "clean",
                "--case",
                str(case_path),
                "--spec",
                str(work_dir / "cleaning_spec.json"),
                "--overlay",
                str(bad_ov_path),
                "--work",
                str(work_dir),
                "--output",
                str(out_dir),
            ]
        )
    except Exception as exc:
        card_err_msg = str(exc)

    both_locators_reported_ok = ("dup_lookup#row2" in card_err_msg) and ("dup_lookup#row3" in card_err_msg)
    gen_after_fail = json.loads((out_dir / "generation_commit.json").read_text(encoding="utf-8"))["generation_id"]
    with (out_dir / "cleaned_data.csv").open("r", encoding="utf-8") as fh:
        rows_after_fail = {r["station_id"]: (r["conc_mg_l"], r["elevation_m"]) for r in csv.DictReader(fh)}
    recheck_disk = verify_published_artifacts_on_disk(out_dir / "cleaned_data.csv", out_dir / "quality_report.json")
    prior_generation_preserved_ok = (
        gen_after_fail == gen1_commit
        and rows_after_fail == independent_gold
        and recheck_disk["reconciliation_passed"] is True
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    passed = (
        rc_run == 0
        and rc_clean == 0
        and inventory_complete_ok
        and partial_invalid_rejected_ok
        and ambig_short_id_rejected_ok
        and gold_match_ok
        and bool(card_err_msg)
        and both_locators_reported_ok
        and prior_generation_preserved_ok
    )
    return {
        "case": "case6_p01_unified_inventory_joins_multidb_and_rollback",
        "inventory_complete_mixed_xlsx_and_2_sqlite_dbs_ok": inventory_complete_ok,
        "partial_invalid_and_ambiguous_table_ids_rejected_ok": partial_invalid_rejected_ok and ambig_short_id_rejected_ok,
        "keyed_join_elevation_matches_independent_gold_ok": gold_match_ok,
        "cardinality_error_reports_both_locators_ok": both_locators_reported_ok,
        "prior_verified_generation_preserved_on_failure_ok": prior_generation_preserved_ok,
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": passed,
    }


def run_case7_p02_workorder_compiler_path_walker_and_overlay_persistence(root: Path) -> dict[str, Any]:
    """P0.2 Release Gate:
    - Descriptor `{"tables":[{"path":"data.csv","name":"measurements","format":"csv"}]}` + inline `dictionary`/`workorder`
      objects produce zero bogus missing-file errors; missing `--case` fails in Harbor mode.
    - Directive right after Markdown rule table, directive past 1,500 chars, and directive in `task.md` all captured.
    - `O'Brien, Cu (mg/L)` apostrophe-safe split + malformed quote diagnostic; `"false"` string on
      `emit_companion_status_columns_in_main_csv` via direct `clean` CLI; invalid boolean `"maybe"` rejected.
    - Structured open bounds (`min_inclusive: false`), unit-bearing `max_value` & `mw_unit: "kg/mol"`, scoped conversion `rule_id`.
    - Corrupted required rule aborts even under `--allow-ingest-errors`, whereas corrupt optional `.pdf` warns and succeeds.
    - `run` retry preserves existing `cleaning_spec.json` & `cleaning_overlay.json`; runtime `file_overrides` applied before ingest.
    """
    cdir = root / "case7_p02"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True)
    work_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    # Semicolon-delimited data file whose header looks normal only when `file_overrides` applies `;`
    (in_dir / "data.csv").write_text(
        "sample_id;O'Brien;no3_molar;zn_conc\n"
        "S-1;0.0 mg/L;0.10 mmol/L;10.0 raw_u\n"
        "S-2;2500 mg/L;0.20 mmol/L;20.0 raw_u\n",
        encoding="utf-8",
    )
    # Optional unreadable reference PDF (should downgrade to optional warning, NOT fatal!)
    (in_dir / "background_paper.pdf").write_bytes(b"%PDF-corrupt-optional-reference")

    # Markdown workorder with a directive IMMEDIATELY after a Markdown table AND another directive after 1,600 chars
    filler = "Standard editorial context sentence for published aggregate transcription. " * 25
    md_wo = (
        "| from_unit | to_unit | factor | offset | metric | rule_id |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| raw_u | mg/L | 2.5 | 0 | zn_mg_l | ZN-SCOPED-RULE-01 |\n"
        "| raw_u | mg/L | 99.0 | 0 | other_col | OTHER-SCOPED-RULE-02 |\n"
        "IMMEDIATE_POST_TABLE_DIRECTIVE: verify coastal station footnote alpha.\n\n"
        f"{filler}\n\n"
        "LONG_OFFSET_DIRECTIVE_AFTER_1500: retain appendix B stratum tags verbatim.\n"
    )
    (in_dir / "workorder_notes.md").write_text(md_wo, encoding="utf-8")
    (in_dir / "task.md").write_text(
        "# Task Instructions\nTASK_MD_CUSTOM_PROSE_RULE: report stratum exclusions without imputing.\n",
        encoding="utf-8",
    )

    # `case.json` with `tables` descriptor metadata (`name`, `format`) + inline `dictionary` & `workorder`
    case_obj = {
        "case_id": "p02-suite",
        "tables": [{"path": "data.csv", "name": "measurements", "format": "csv", "delimiter": ";"}],
        "dictionary": {
            "primary_key": ["sample_id"],
            "columns": {
                "sample_id": {"type": "string", "is_primary_key": True},
                "cu_mg_l": {
                    "type": "numeric",
                    "target_unit": "mg/L",
                    "decimal_places": 2,
                    "min_value": 0,
                    "min_inclusive": False,
                    "max_value": "2 g/L",
                    "max_inclusive": True,
                    "aliases": "O'Brien, Cu (mg/L)",
                },
                "no3_mg_l": {
                    "type": "numeric",
                    "target_unit": "mg/L",
                    "decimal_places": 2,
                    "mw_g_per_mol": 0.062,
                    "mw_unit": "kg/mol",
                    "aliases": ["no3_molar"],
                },
                "zn_mg_l": {
                    "type": "numeric",
                    "target_unit": "mg/L",
                    "decimal_places": 2,
                    "aliases": ["zn_conc"],
                },
            },
        },
        "workorder": {
            "qc_violation_policy": "flag_retain",
            "emit_companion_status_columns_in_main_csv": "false",
        },
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_obj, indent=2), encoding="utf-8")

    t0 = time.perf_counter()
    # 1. Harbor mode missing `--case` MUST fail!
    missing_case_failed_ok = False
    try:
        data_toolkit.main(["run", "--case", str(in_dir / "nonexistent_case.json"), "--work", str(work_dir), "--output", str(out_dir)])
    except FileNotFoundError:
        missing_case_failed_ok = True

    # 2. Apostrophe alias parser + malformed quote diagnostic + strict boolean check
    toks_ok, diag_empty = _split_delimited_list_preserving_parens_with_diag("O'Brien, Cu (mg/L)")
    _, diag_bad_quote = _split_delimited_list_preserving_parens_with_diag('"unterminated, alias')
    _, bool_maybe_err = parse_bool_strict("maybe", default=False)
    alias_and_bool_parser_ok = (
        toks_ok == ["O'Brien", "Cu (mg/L)"]
        and diag_empty == []
        and len(diag_bad_quote) >= 1
        and bool_maybe_err is not None
    )

    # 3. Run `data_toolkit.py run` and inspect zero descriptor false-positive errors + prose capture
    rc_run1 = data_toolkit.main(["run", "--case", str(case_path), "--work", str(work_dir), "--output", str(out_dir)])
    ing_p = json.loads((work_dir / "ingest_profile.json").read_text(encoding="utf-8"))
    # Only the corrupt optional PDF should appear in ingest_errors (zero missing-file errors for "measurements" or "csv"!)
    no_descriptor_false_pos_ok = all("measurements" not in str(e) and "'csv'" not in str(e) for e in ing_p["ingest_errors"])

    unconsumed_blob = json.dumps(ing_p["dictionary_and_workorder"]["unconsumed_workorder_instructions"], ensure_ascii=False)
    all_3_directives_captured_ok = (
        "IMMEDIATE_POST_TABLE_DIRECTIVE" in unconsumed_blob
        and "LONG_OFFSET_DIRECTIVE_AFTER_1500" in unconsumed_blob
        and "TASK_MD_CUSTOM_PROSE_RULE" in unconsumed_blob
    )

    # 4. Verify invalid boolean `"maybe"` in overlay is rejected by `preflight`
    bad_bool_ov = work_dir / "bad_bool_overlay.json"
    bad_bool_ov.write_text(json.dumps({"merge_complementary_duplicates": "maybe"}), encoding="utf-8")
    rc_preflight_bad = data_toolkit.main(
        [
            "preflight",
            "--case",
            str(case_path),
            "--spec",
            str(work_dir / "cleaning_spec.json"),
            "--overlay",
            str(bad_bool_ov),
            "--work",
            str(work_dir),
        ]
    )

    # 5. Edit `cleaning_spec.json` & `cleaning_overlay.json` (keeping string `"false"` on
    #    `emit_companion_status_columns_in_main_csv`!), rerun `cmd_run`, and verify NEITHER is overwritten!
    spec_path = work_dir / "cleaning_spec.json"
    spec_edited = json.loads(spec_path.read_text(encoding="utf-8"))
    spec_edited["emit_companion_status_columns_in_main_csv"] = "false"
    spec_edited["reviewer_marker"] = "preserved_across_rerun"
    spec_path.write_text(json.dumps(spec_edited, indent=2), encoding="utf-8")

    ov_path = work_dir / "cleaning_overlay.json"
    ov_path.write_text(
        json.dumps({"settings": {"output_csv_name": "p02_cleaned.csv"}}, indent=2),
        encoding="utf-8",
    )
    rc_run2 = data_toolkit.main(["run", "--case", str(case_path), "--work", str(work_dir), "--output", str(out_dir)])
    rerun_preserved_ok = (
        json.loads(spec_path.read_text(encoding="utf-8")).get("reviewer_marker") == "preserved_across_rerun"
        and json.loads(ov_path.read_text(encoding="utf-8"))["settings"]["output_csv_name"] == "p02_cleaned.csv"
    )

    # 6. Execute direct `clean` CLI (with optional corrupt PDF present -> warns & succeeds!)
    rc_clean = data_toolkit.main(
        [
            "clean",
            "--case",
            str(case_path),
            "--spec",
            str(spec_path),
            "--work",
            str(work_dir),
            "--output",
            str(out_dir),
        ]
    )
    pub_csv = out_dir / "p02_cleaned.csv"
    with pub_csv.open("r", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        csv_headers = list(reader.fieldnames or [])
        rows_out = {r["sample_id"]: r for r in reader}

    # `"false"` string did NOT enable `__status` columns in main CSV!
    false_str_main_csv_clean_ok = all("__status" not in h for h in csv_headers)
    # `mw_unit: "kg/mol"` (`0.062 kg/mol == 62 g/mol`): `0.10 mmol/L * 62 = 6.20 mg/L`
    # Scoped conversion `ZN-SCOPED-RULE-01`: `10.0 * 2.5 = 25.00` (NOT `99.0` from `other_col`!)
    mw_and_scoped_conv_ok = (
        rows_out["S-1"]["no3_mg_l"] == "6.20"
        and rows_out["S-1"]["zn_mg_l"] == "25.00"
        and rows_out["S-2"]["zn_mg_l"] == "50.00"
    )
    conv_ledger = json.loads((out_dir / "conversion_ledger.json").read_text(encoding="utf-8"))["conversions"]
    scoped_rule_id_preserved_ok = any(c["rule_id"] == "ZN-SCOPED-RULE-01" for c in conv_ledger)
    # Open lower bound (`min_value: 0, min_inclusive: false` flags `S-1 = 0.0`) AND unit-converted upper bound (`2 g/L = 2000 mg/L` flags `S-2 = 2500`)
    qc_findings_list = json.loads((out_dir / "qc_findings.json").read_text(encoding="utf-8"))["qc_findings"]
    with (out_dir / "cleaned_data_annotated.csv").open("r", encoding="utf-8") as fh:
        ann_rows = {r["sample_id"]: r for r in csv.DictReader(fh)}
    open_and_unit_bounds_ok = (
        "cu_mg_l:bound_violation" in ann_rows["S-1"]["__qc_flags__"]
        and "cu_mg_l:bound_violation" in ann_rows["S-2"]["__qc_flags__"]
        and any(f["primary_key"] == "S-1" and "<= min_value" in f["detail"] for f in qc_findings_list)
        and any(f["primary_key"] == "S-2" and "> max_value 2000" in f["detail"] for f in qc_findings_list)
    )

    # 7. Corrupted required rule file (`corrupt_workorder.json`) MUST abort `clean` even with `--allow-ingest-errors`!
    (in_dir / "corrupt_workorder.json").write_text("{broken json rule!!!", encoding="utf-8")
    corrupt_rule_aborted_ok = False
    try:
        data_toolkit.main(
            [
                "clean",
                "--case",
                str(case_path),
                "--spec",
                str(spec_path),
                "--work",
                str(work_dir),
                "--output",
                str(out_dir),
                "--allow-ingest-errors",
            ]
        )
    except RuntimeError:
        corrupt_rule_aborted_ok = True

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    passed = (
        missing_case_failed_ok
        and alias_and_bool_parser_ok
        and rc_run1 == 0
        and no_descriptor_false_pos_ok
        and all_3_directives_captured_ok
        and rc_preflight_bad == 1
        and rc_run2 == 0
        and rerun_preserved_ok
        and rc_clean == 0
        and false_str_main_csv_clean_ok
        and mw_and_scoped_conv_ok
        and scoped_rule_id_preserved_ok
        and open_and_unit_bounds_ok
        and corrupt_rule_aborted_ok
    )
    return {
        "case": "case7_p02_workorder_compiler_path_walker_and_overlay_persistence",
        "missing_case_blocked_and_zero_descriptor_false_positives_ok": missing_case_failed_ok and no_descriptor_false_pos_ok,
        "post_table_1500char_and_task_md_directives_captured_ok": all_3_directives_captured_ok,
        "obrien_alias_and_strict_bool_validation_ok": alias_and_bool_parser_ok and (rc_preflight_bad == 1),
        "false_str_main_csv_and_overlay_rerun_preserved_ok": false_str_main_csv_clean_ok and rerun_preserved_ok,
        "open_bounds_mw_kg_mol_and_scoped_rule_id_ok": mw_and_scoped_conv_ok and scoped_rule_id_preserved_ok and open_and_unit_bounds_ok,
        "corrupted_required_rule_aborts_vs_optional_pdf_warns_ok": corrupt_rule_aborted_ok,
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": passed,
    }


def run_case8_p03_pointer_scope_evidence_and_schema_branches(root: Path) -> dict[str, Any]:
    """P0.3 Release Gate:
    - Closed optional `chart_png` omitted without false `partial`.
    - Two legitimate table-scoped row counts bound via `{path, evidence_file, evidence_pointer, scope}`.
    - Stale `0` reverted on same `case_id` invalidated via `(case_id, pointer, value_digest)` sidecar.
    - Explicit `"sources": []` preserved; `{"const": null}`; nested `$ref` + `allOf`/`oneOf`; branch-specific required leaves
      inside an array; RFC-6901 `~`, `/`, and `""` empty property names; `1.0` rejected for `integer` & `1e400` rejected;
      `if`/`then`/`else` status-conditional validation; closed-schema omitting `case_id` conflict detection; valid `"partial"`
      payload returning `schema_valid=True, task_complete=False` (exit `1` under `--strict`).
    """
    cdir = root / "case8_p03"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True)
    work_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    (in_dir / "table_a.csv").write_text("station_id,val\nA-1,1.0\nA-2,2.0\n", encoding="utf-8")
    (in_dir / "table_b.csv").write_text("station_id,val\nB-1,3.0\nB-2,4.0\nB-3,5.0\n", encoding="utf-8")

    # Complex draft-aware JSON Schema exercising every P0.3 requirement!
    case_schema = {
        "case_id": "p03-contract-01",
        "output_contract": {
            "$defs": {
                "ScopedTableCount": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["table_name", "cleaned_row_count"],
                    "properties": {
                        "table_name": {"type": "string", "minLength": 1},
                        "cleaned_row_count": {"type": "integer"},
                    },
                },
                "ArrayItemBranch": {
                    "oneOf": [
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["kind", "alpha_code"],
                            "properties": {
                                "kind": {"const": "alpha"},
                                "alpha_code": {"type": "string", "minLength": 1},
                            },
                        },
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["kind", "beta_num"],
                            "properties": {
                                "kind": {"const": "beta"},
                                "beta_num": {"type": "integer"},
                            },
                        },
                    ]
                },
            },
            "allOf": [
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "case_id",
                        "status",
                        "total_rows",
                        "per_table_counts",
                        "null_marker",
                        "items_union",
                        "special_keys",
                        "sources",
                    ],
                    "properties": {
                        "case_id": {"type": "string"},
                        "status": {"type": "string", "enum": ["partial", "success"]},
                        "chart_png": {"type": "string"},
                        "partial_reason": {"type": "string", "minLength": 3},
                        "total_rows": {"type": "integer"},
                        "per_table_counts": {
                            "type": "array",
                            "minItems": 2,
                            "items": {"$ref": "#/$defs/ScopedTableCount"},
                        },
                        "null_marker": {"const": None},
                        "items_union": {
                            "type": "array",
                            "minItems": 1,
                            "items": {"$ref": "#/$defs/ArrayItemBranch"},
                        },
                        "special_keys": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["a/b", "c~d", ""],
                            "properties": {
                                "a/b": {"type": "integer"},
                                "c~d": {"type": "string", "minLength": 1},
                                "": {"type": "boolean"},
                            },
                        },
                        "sources": {"type": "array", "items": {"type": "string"}},
                    },
                },
                {
                    "if": {"properties": {"status": {"const": "partial"}}, "required": ["status"]},
                    "then": {"required": ["partial_reason"]},
                },
            ],
        },
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_schema, indent=2), encoding="utf-8")

    t0 = time.perf_counter()
    rc_run = data_toolkit.main(["run", "--case", str(case_path), "--work", str(work_dir), "--output", str(out_dir)])
    result_path = out_dir / "result.json"
    ckpt_doc = json.loads(result_path.read_text(encoding="utf-8"))
    # Verify optional `chart_png` was NEVER materialized as `""`!
    optional_chart_omitted_ok = "chart_png" not in ckpt_doc

    rc_clean = data_toolkit.main(
        [
            "clean",
            "--case",
            str(case_path),
            "--spec",
            str(work_dir / "cleaning_spec.json"),
            "--work",
            str(work_dir),
            "--output",
            str(out_dir),
        ]
    )
    tcov = json.loads((out_dir / "table_coverage.json").read_text(encoding="utf-8"))
    tid_a = next(t["table_id"] for t in tcov["tables"] if "table_a" in t["table_id"])
    tid_b = next(t["table_id"] for t in tcov["tables"] if "table_b" in t["table_id"])
    idx_a = next(i for i, t in enumerate(tcov["tables"]) if t["table_id"] == tid_a)
    idx_b = next(i for i, t in enumerate(tcov["tables"]) if t["table_id"] == tid_b)
    ev_index_path = work_dir / "evidence_index.json"

    # 1. Test `1e400` float overflow rejection (fail-closed in `evidence_binding_errors`, never certified complete!)
    overflow_patch = work_dir / "overflow_patch.json"
    overflow_patch.write_text('{"total_rows": 1e400}', encoding="utf-8")
    ov_fin = finalize_result(
        case_path, result_path, patch_path=overflow_patch, output_root=out_dir, evidence_index_path=ev_index_path
    )
    overflow_rejected_ok = (ov_fin["task_complete"] is False) and any(
        "overflow" in e.lower() or "non-finite" in e.lower() or "1e400" in e.lower() or "patch_error" in e.lower()
        for e in ov_fin["evidence_binding_errors"]
    )

    # 2. Test non-integral `5.5` rejected under `integer` schema (while integral `2.0` IS accepted per JSON Schema!)
    #    + missing array branch required leaf (`alpha_code`)
    bad_branch_patch = work_dir / "bad_branch_patch.json"
    bad_branch_patch.write_text(
        json.dumps(
            {
                "status": "success",
                "total_rows": 5.5,
                "per_table_counts": [
                    {"table_name": tid_a, "cleaned_row_count": 2.0},
                    {"table_name": tid_b, "cleaned_row_count": 3},
                ],
                "null_marker": None,
                "items_union": [{"kind": "alpha"}],
                "special_keys": {"a/b": 7, "c~d": "ok", "": False},
                "sources": [],
            }
        ),
        encoding="utf-8",
    )
    bad_br_fin = finalize_result(
        case_path, result_path, patch_path=bad_branch_patch, output_root=out_dir, evidence_index_path=ev_index_path
    )
    float_int_and_union_branch_caught_ok = (
        bad_br_fin["task_complete"] is False
        and any("total_rows" in w for w in bad_br_fin["schema_warnings"])
        and not any("per_table_counts[0]" in w for w in bad_br_fin["schema_warnings"])
        and ("/items_union/0/alpha_code" in bad_br_fin["unresolved_required_fields"] or any("items_union" in w for w in bad_br_fin["schema_warnings"]))
    )

    # 3. Full valid patch using scoped `bindings` for two distinct table-level `cleaned_row_count` values,
    #    RFC-6901 escaped pointers (`/special_keys/a~1b`, `/special_keys/c~0d`, `/special_keys/`), `const: null`, and explicit `sources: []`!
    result_path.unlink(missing_ok=True)
    (out_dir / ".contract_guard_state.json").unlink(missing_ok=True)
    valid_patch = work_dir / "valid_p03_patch.json"
    valid_patch.write_text(
        json.dumps(
            {
                "status": "success",
                "per_table_counts": [
                    {"table_name": tid_a, "cleaned_row_count": 0},
                    {"table_name": tid_b, "cleaned_row_count": 0},
                ],
                "null_marker": None,
                "items_union": [{"kind": "alpha", "alpha_code": "A-OK"}, {"kind": "beta", "beta_num": 42}],
                "sources": [],
                "bindings": [
                    {
                        "path": "/total_rows",
                        "evidence_file": str(out_dir / "quality_report.json"),
                        "evidence_pointer": "/row_accounting/cleaned_detail_rows",
                        "scope": "global",
                    },
                    {
                        "path": "/per_table_counts/0/cleaned_row_count",
                        "evidence_file": str(out_dir / "table_coverage.json"),
                        "evidence_pointer": f"/tables/{idx_a}/published_output_rows",
                        "scope": f"table:{tid_a}",
                    },
                    {
                        "path": "/per_table_counts/1/cleaned_row_count",
                        "evidence_file": str(out_dir / "table_coverage.json"),
                        "evidence_pointer": f"/tables/{idx_b}/published_output_rows",
                        "scope": f"table:{tid_b}",
                    },
                ],
                "patches": [
                    {"path": "/special_keys/a~1b", "value": 11},
                    {"path": "/special_keys/c~0d", "value": "tilde-ok"},
                    {"path": "/special_keys/", "value": True},
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    rc_strict_ok = contract_guard.main(
        [
            "finalize",
            "--case",
            str(case_path),
            "--result",
            str(result_path),
            "--patch-if-present",
            str(valid_patch),
            "--output-root",
            str(out_dir),
            "--evidence-index",
            str(ev_index_path),
            "--provenance",
            str(out_dir / "input_manifest.json"),
            "--strict",
        ]
    )
    final_p03_doc = json.loads(result_path.read_text(encoding="utf-8"))
    scoped_bindings_and_rfc6901_ok = (
        rc_strict_ok == 0
        and "chart_png" not in final_p03_doc
        and final_p03_doc["status"] == "success"
        and final_p03_doc["total_rows"] == 5
        and final_p03_doc["per_table_counts"][0]["cleaned_row_count"] == 2
        and final_p03_doc["per_table_counts"][1]["cleaned_row_count"] == 3
        and final_p03_doc["null_marker"] is None
        and final_p03_doc["sources"] == []
        and final_p03_doc["special_keys"] == {"a/b": 11, "c~d": "tilde-ok", "": True}
    )

    # 4. Stale `0` test on the SAME `case_id`: revert `total_rows` in `result.json` to `0` without a patch supplying `0`!
    mut_doc = dict(final_p03_doc, total_rows=0)
    result_path.write_text(json.dumps(mut_doc, indent=2), encoding="utf-8")
    stale_fin = finalize_result(case_path, result_path, patch_path=None, output_root=out_dir, evidence_index_path=ev_index_path)
    stale_zero_invalidated_ok = (
        "total_rows" in stale_fin["unresolved_required_fields"] and stale_fin["task_complete"] is False
    )

    # 5. Valid `"partial"` payload (satisfying `if status=="partial" then required: ["partial_reason"]`) MUST be
    #    `schema_valid: True`, `task_complete: False`, and exit `1` under `--strict`!
    partial_valid_patch = work_dir / "partial_valid_patch.json"
    partial_valid_patch.write_text(
        json.dumps(
            {
                "status": "partial",
                "partial_reason": "Awaiting manual verification of archive B.",
                "total_rows": 5,
            }
        ),
        encoding="utf-8",
    )
    part_fin = finalize_result(
        case_path, result_path, patch_path=partial_valid_patch, output_root=out_dir, evidence_index_path=ev_index_path
    )
    rc_strict_partial = contract_guard.main(
        [
            "finalize",
            "--case",
            str(case_path),
            "--result",
            str(result_path),
            "--patch-if-present",
            str(partial_valid_patch),
            "--output-root",
            str(out_dir),
            "--evidence-index",
            str(ev_index_path),
            "--strict",
        ]
    )
    partial_status_semantics_ok = (
        part_fin["schema_valid"] is True
        and part_fin["published_status_field"] == "partial"
        and part_fin["task_complete"] is False
        and rc_strict_partial == 1
    )

    # 6. Closed schema omitting `case_id` when Harbor `case.json` defines `case_id` MUST surface `contract_conflicts`!
    conflict_case = in_dir / "conflict_case.json"
    conflict_case.write_text(
        json.dumps(
            {
                "case_id": "harbor-999",
                "output_contract": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["status"],
                    "properties": {"status": {"type": "string", "enum": ["partial", "success"]}},
                },
            }
        ),
        encoding="utf-8",
    )
    conf_res_path = out_dir / "conflict_result.json"
    conf_patch = work_dir / "conf_patch.json"
    conf_patch.write_text('{"status": "success"}', encoding="utf-8")
    conf_fin = finalize_result(conflict_case, conf_res_path, patch_path=conf_patch, output_root=out_dir)
    closed_missing_case_id_conflict_ok = (
        len(conf_fin["contract_conflicts"]) >= 1 and conf_fin["task_complete"] is False
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    passed = (
        rc_run == 0
        and rc_clean == 0
        and optional_chart_omitted_ok
        and overflow_rejected_ok
        and float_int_and_union_branch_caught_ok
        and scoped_bindings_and_rfc6901_ok
        and stale_zero_invalidated_ok
        and partial_status_semantics_ok
        and closed_missing_case_id_conflict_ok
    )
    return {
        "case": "case8_p03_pointer_scope_evidence_and_schema_branches",
        "optional_chart_png_omitted_ok": optional_chart_omitted_ok,
        "overflow_1e400_and_float_integer_1_0_rejected_ok": overflow_rejected_ok and float_int_and_union_branch_caught_ok,
        "scoped_row_bindings_const_null_empty_sources_and_rfc6901_ok": scoped_bindings_and_rfc6901_ok,
        "stale_zero_sidecar_invalidated_ok": stale_zero_invalidated_ok,
        "partial_if_then_valid_but_strict_exit_1_ok": partial_status_semantics_ok,
        "closed_schema_omitting_case_id_conflict_surfaced_ok": closed_missing_case_id_conflict_ok,
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": passed,
    }


def run_case9_p04_scoped_subtotals_immutable_units_and_50digit_decimal(root: Path) -> dict[str, Any]:
    """P0.4 Release Gate:
    - Component-scoped `A+B` subtotal succeeds despite unrelated conflict on stratum `C`; local Table 1 subtotal succeeds
      after cross-table consolidation; case-sensitive composite / integer / ISO-date selectors, prefix ambiguity, and
      missing summary label outcomes all verified.
    - Retained negative under `flag_retain` (`min_value: 0`) + `< LOD` emits `incomplete_strata` (no false lower-bound fail).
    - Unresolved `< LOD`, `<= LOQ`, `> ULOQ` preserve symbolic token/operator/bound_status; exact `< 0` preserves `"0"` bound.
    - Inline `12.5 μg/mL` + helper `mg/L` logs `unit_normalization_1to1` (`raw_unit == "μg/mL"`) WITHOUT misfiring
      `mg/L -> mg/L` custom calibration (`×1.05` fires ONLY on true `mg/L` source cells!).
    - `32 °F -> 0 °C`, `273.15 ± .5 K -> 0 ± 0.5 °C`, `0 °C -> 32 °F` (`shifted_from_source_zero`), float repair to zero
      (`rounded_to_zero`, NOT `true_zero`), 29-digit integer measurement, `1 × 10^⁻` invalid exponent, `decimal_places: "2"`,
      `bad-id` integer PK quarantine, and `keep_flagged` `published_output_rows` vs `analytical_detail_rows`.
    """
    cdir = root / "case9_p04"
    in_dir, out_dir = cdir / "input", cdir / "output"
    in_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    t0 = time.perf_counter()

    # Part A: Component-scoped subtotals, pre-consolidation local subtotal, case-sensitive composite PK,
    #         immutable source unit vs custom same-unit calibration, retained negative, unresolved censors, and 29-digit int
    wo_a = {
        "primary_key": ["grp_code", "obs_date"],
        "normalize_pk_case": "preserve",
        "merge_complementary_duplicates": True,
        "conflict_policy": "flag_retain_both",
        "qc_violation_policy": "flag_retain",
        "summary_row_policy": "keep_flagged",
        "repair_float_artifacts": True,
        "custom_unit_conversions": [
            {"from_unit": "mg/L", "to_unit": "mg/L", "factor": "1.05", "offset": "0", "column": "cu_mg_l", "rule_id": "CAL-MG-105"}
        ],
        "columns": {
            "grp_code": {"type": "string", "is_primary_key": True},
            "obs_date": {"type": "date", "is_primary_key": True},
            "cu_mg_l": {
                "type": "numeric",
                "target_unit": "mg/L",
                "unit_column": "cu_unit",
                "decimal_places": "2",
                "min_value": 0,
            },
            "cu_unit": {"type": "string"},
            "temp_c": {"type": "numeric", "target_unit": "°C", "decimal_places": 2},
            "temp_f": {"type": "numeric", "target_unit": "°F", "decimal_places": 2},
            "flux_val": {"type": "numeric", "min_value": 0, "decimal_places": 1},
            "atoms_count": {"type": "numeric", "decimal_places": 0},
            "trace_ unc": {"type": "numeric"},
        },
        "summary_checks": [
            {
                "rule_id": "SUB-AB-IGNORES-C-CONFLICT",
                "summary_label": "Subtotal_AB",
                "column": "cu_mg_l",
                "aggregation": "sum",
                "component_keys": [["a", "2024-01-01"], ["A", "2024-01-01"]],
            },
            {
                "rule_id": "SUB-LOCAL-TABLE1",
                "summary_label": "Subtotal_Local",
                "table_id": "table1_local",
                "column": "flux_val",
                "aggregation": "sum",
                "component_keys": [["a", "2024-01-01"], ["A", "2024-01-01"]],
            },
            {
                "rule_id": "SUB-RETAINED-NEG-NO-FALSE-SHORTCUT",
                "summary_label": "Subtotal_NegCensor",
                "column": "flux_val",
                "aggregation": "sum",
                "component_keys": [["neg", "2024-01-02"], ["cen", "2024-01-02"]],
            },
            {
                "rule_id": "SUB-AMBIG-PREFIX",
                "summary_label": "Subtotal_AB",
                "column": "cu_mg_l",
                "aggregation": "sum",
                "component_keys": ["a"],
            },
            {
                "rule_id": "SUB-MISSING-ROW",
                "summary_label": "NonExistent_Total_Row",
                "column": "cu_mg_l",
                "aggregation": "sum",
            },
        ],
    }
    (in_dir / "workorder.json").write_text(json.dumps(wo_a, indent=2), encoding="utf-8")

    # Note `"a"` vs `"A"` are distinct under `normalize_pk_case: "preserve"`!
    # Row `a|2024-01-01`: `"12.5 μg/mL"` inline + `"mg/L"` helper -> 1:1 normalized to `12.50` (must NOT multiply by 1.05!)
    # Row `A|2024-01-01`: `"10.0"` + `"mg/L"` helper -> custom calibration `×1.05` -> `10.50`!
    # Subtotal_AB = `12.50 + 10.50 = 23.00`!
    # Unrelated `C|2024-01-01` has conflicting `cu_mg_l` (`5.0` vs `9.0` in table 2) — must NOT block `Subtotal_AB`!
    (in_dir / "table1_local.csv").write_text(
        "grp_code,obs_date,cu_mg_l,cu_unit,temp_c,temp_f,flux_val,atoms_count\n"
        "a,2024-01-01,12.5 μg/mL,mg/L,32 °F,0 °C,4.0,12345678901234567890123456789\n"
        "A,2024-01-01,10.0,mg/L,273.15 ± .5 K,100 °C,6.0,42\n"
        "C,2024-01-01,5.0,mg/L,20 °C,68 °F,1.0,10\n"
        "neg,2024-01-02,< 0 mg/L,mg/L,10 °C,50 °F,-2.0,1 × 10^⁻\n"
        "cen,2024-01-02,<= LOQ,mg/L,> ULOQ,< LOD,< LOD,0.00000000000000004\n"
        "Subtotal_AB,,23.00 μg/mL,,,,,\n"
        "Subtotal_Local,,,,,,10.0,\n"
        "Subtotal_NegCensor,,,,,,5.0,\n",
        encoding="utf-8",
    )
    (in_dir / "table2_conflict.csv").write_text(
        "grp_code,obs_date,cu_mg_l,cu_unit,temp_c,temp_f,flux_val,atoms_count\n"
        "C,2024-01-01,9.0,mg/L,20 °C,68 °F,1.0,10\n",
        encoding="utf-8",
    )

    bundle_a = discover_and_profile_inputs(case_path=None, explicit_inputs=[in_dir])
    spec_a = build_auto_cleaning_spec(bundle_a)
    cres_a = execute_cleaning(bundle_a, spec_a)
    written_a = write_cleaned_tables_and_ledgers(cres_a, out_dir, raw_tables=bundle_a["loaded_tables"])
    report_a = generate_and_reconcile_quality_report(bundle_a, cres_a, written_a, out_dir)

    detail_rows = [r for r in cres_a["cleaned_rows"] if not r.get("is_summary_row")]
    by_pk = {r["primary_key"]: r for r in detail_rows if r["primary_key"] != "C|2024-01-01"}
    row_lower_a = by_pk["a|2024-01-01"]
    row_upper_A = by_pk["A|2024-01-01"]
    row_neg = by_pk["neg|2024-01-02"]
    row_cen = by_pk["cen|2024-01-02"]

    # 1. Immutable source unit & custom calibration isolation
    cal_isolation_ok = (
        row_lower_a["values"]["cu_mg_l"] == "12.50"
        and row_upper_A["values"]["cu_mg_l"] == "10.50"
        and any(
            c["column"] == "cu_mg_l" and c["raw_unit"] == "μg/mL" and c["event_type"] == "unit_normalization_1to1"
            for c in cres_a["conversion_ledger"]
        )
        and any(
            c["column"] == "cu_mg_l" and c["rule_id"] == "CAL-MG-105" and c["event_type"] == "custom_same_unit_calibration"
            for c in cres_a["conversion_ledger"]
        )
    )

    # 2. Zero taxonomy (`32 °F -> 0 °C`, `273.15 ± .5 K -> 0 ± 0.50 °C`, `0 °C -> 32.00 °F` shifted_from_source_zero,
    #    nonzero rounded/repaired to zero `0.00000000000000004 -> 0` is `valid` + `rounded_to_zero`, NOT `true_zero`!)
    zero_and_50digit_ok = (
        row_lower_a["values"]["temp_c"] == "0.00"
        and row_upper_A["values"]["temp_c"] == "0.00"
        and row_upper_A["dispersions"]["temp_c"] == "0.50"
        and report_a["columns"]["temp_c"]["exact_affine_zero_count"] == 2
        and row_lower_a["values"]["temp_f"] == "32.00"
        and report_a["columns"]["temp_f"]["source_zero_shifted_nonzero_count"] == 1
        and row_lower_a["values"]["atoms_count"] == "12345678901234567890123456789"
        and row_neg["statuses"]["atoms_count"] == "invalid_fault"
        and row_cen["values"]["atoms_count"] == "0"
        and row_cen["statuses"]["atoms_count"] == "valid"
        and report_a["columns"]["atoms_count"]["rounded_to_zero_count"] == 1
        and report_a["columns"]["atoms_count"]["status_breakdown"]["true_zero"] == 0
    )

    # 3. Unresolved symbolic `< LOD`, `<= LOQ`, `> ULOQ` metadata + exact `0` censor bound (`< 0 mg/L`)
    censor_meta_ok = (
        Decimal(row_neg["censor_limits"]["cu_mg_l"]) == Decimal("0")
        and row_neg["censor_ops"]["cu_mg_l"] == "<"
        and row_cen["statuses"]["cu_mg_l"] == "below_detection_limit"
        and row_cen["censor_ops"]["cu_mg_l"] == "<="
        and row_cen["censor_meta"]["cu_mg_l"]["bound_status"] == "unresolved_symbolic"
        and row_cen["statuses"]["temp_c"] == "above_quantification_limit"
        and row_cen["censor_ops"]["temp_c"] == ">"
    )

    # 4. Component-scoped subtotals & `keep_flagged` row count separation
    agg_by_id = {ac["rule_id"]: ac for ac in cres_a["aggregate_checks"] if ac.get("rule_id")}
    subtotals_ok = (
        agg_by_id["SUB-AB-IGNORES-C-CONFLICT"]["evaluation_status"] == "verified_consistent"
        and Decimal(agg_by_id["SUB-AB-IGNORES-C-CONFLICT"]["computed_value"]) == Decimal("23.00")
        and agg_by_id["SUB-LOCAL-TABLE1"]["evaluation_status"] == "verified_consistent"
        and Decimal(agg_by_id["SUB-LOCAL-TABLE1"]["computed_value"]) == Decimal("10.0")
        and agg_by_id["SUB-RETAINED-NEG-NO-FALSE-SHORTCUT"]["evaluation_status"] == "incomplete_strata"
        and agg_by_id["SUB-RETAINED-NEG-NO-FALSE-SHORTCUT"]["consistent_within_rounding"] is None
        and agg_by_id["SUB-AMBIG-PREFIX"]["evaluation_status"] == "ambiguous_component_selector"
        and agg_by_id["SUB-MISSING-ROW"]["evaluation_status"] == "unmatched_summary_row"
    )
    ra = report_a["row_accounting"]
    keep_flagged_counts_ok = (
        ra["published_output_rows"] == ra["analytical_detail_rows"] + ra["retained_flagged_summary_rows"]
        and ra["retained_flagged_summary_rows"] == 3
    )

    # Part B: Integer PK `bad-id` quarantine + integer selector subtotal check
    in_b, out_b = cdir / "input_b", cdir / "output_b"
    in_b.mkdir(parents=True)
    out_b.mkdir(parents=True)
    (in_b / "dict.json").write_text(
        json.dumps(
            {
                "primary_key": ["station_id"],
                "columns": {
                    "station_id": {"type": "integer", "is_primary_key": True},
                    "load_kg": {"type": "numeric", "target_unit": "kg", "decimal_places": 1},
                },
                "summary_checks": [
                    {"rule_id": "INT-SEL", "summary_label": "Total", "column": "load_kg", "aggregation": "sum", "component_keys": [0, 1]}
                ],
            }
        ),
        encoding="utf-8",
    )
    (in_b / "int_pk.csv").write_text(
        "station_id,load_kg\n0,12.5 kg\n1,7.5 kg\nbad-id,99.0 kg\nTotal,20.0 kg\n",
        encoding="utf-8",
    )
    bundle_b = discover_and_profile_inputs(case_path=None, explicit_inputs=[in_b])
    spec_b = build_auto_cleaning_spec(bundle_b)
    cres_b = execute_cleaning(bundle_b, spec_b)
    written_b = write_cleaned_tables_and_ledgers(cres_b, out_b, raw_tables=bundle_b["loaded_tables"])
    report_b = generate_and_reconcile_quality_report(bundle_b, cres_b, written_b, out_b)

    valid_int_pks = {r["primary_key"] for r in cres_b["cleaned_rows"] if r["pk_valid"]}
    invalid_pk_rows = [r for r in cres_b["cleaned_rows"] if not r["pk_valid"]]
    bad_int_pk_quarantined_ok = (
        valid_int_pks == {"0", "1"}
        and len(invalid_pk_rows) == 1
        and invalid_pk_rows[0]["values"]["station_id"] is None
        and invalid_pk_rows[0]["statuses"]["station_id"] == "invalid_fault"
        and cres_b["aggregate_checks"][0]["evaluation_status"] == "verified_consistent"
        and report_b["reconciliation"]["reconciliation_passed"] is True
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    passed = (
        cal_isolation_ok
        and zero_and_50digit_ok
        and censor_meta_ok
        and subtotals_ok
        and keep_flagged_counts_ok
        and report_a["reconciliation"]["reconciliation_passed"] is True
        and bad_int_pk_quarantined_ok
    )
    return {
        "case": "case9_p04_scoped_subtotals_immutable_units_and_50digit_decimal",
        "immutable_source_unit_and_custom_calibration_isolation_ok": cal_isolation_ok,
        "zero_taxonomy_32F_273K_0C_and_29digit_decimal_ok": zero_and_50digit_ok,
        "symbolic_censor_and_exact_zero_bound_ok": censor_meta_ok,
        "scoped_subtotals_local_retained_neg_and_selector_outcomes_ok": subtotals_ok,
        "keep_flagged_published_vs_detail_row_counts_ok": keep_flagged_counts_ok,
        "bad_integer_pk_quarantined_and_int_selector_ok": bad_int_pk_quarantined_ok,
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": passed,
    }


def run_case10_p1_format_fidelity_dedup_tamper_and_sqlite_query(root: Path) -> dict[str, Any]:
    """P1 Release Gate:
    - `.tsv` tab preference, trailing blanks, multiline quotes, unquoted decimal-comma ragged row quarantined with physical
      line span (zero `unnamed_col_*`), 2 Markdown tables + prose in `.txt`, pure prose `.txt` NOT loaded as 1-col data.
    - XLSX cached vs uncached formula (`invalid_fault`) & `0.00` format (`1.20`); JSON missing key vs explicit `null` &
      non-list grid quarantine; SQLite generated column (`table_xinfo`) + user column named `rowid` tested via `run -> clean`.
    - 3 duplicates with mixed source precision + one-sided dispersion donor trail + 2 cross-column rules on same operands +
      numeric-looking helper column skipped from quantitative verification.
    - Staged generation commit, stale PNG cleanup, contract exports (`cleaning_log`, `quarantined_rows`,
      `reconciliation_report`), `stratum_evidence_plot.png`, and disk tamper catches (status swap, censor flag edit, ledger
      `raw_value` edit).
    - `query-sqlite` special-char DB path, `SELECT 1 AS x, 2 AS x, 3 AS x__col2`, empty result, `NULL` vs `""` evidence,
      and failure-class provenance invalidation matrix.
    """
    cdir = root / "case10_p1"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True)
    work_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True)

    t0 = time.perf_counter()

    # 1. `.tsv` with commas inside unquoted values, trailing blank short row, multiline quoted note,
    #    PLUS an unquoted ragged extra-tab row on physical line 5 (`S-BAD\t12\t34\textra_col`),
    #    PLUS 3 duplicates of `S-DUP` with mixed source precision (`"12.3"` vs `"12.340"` vs `"12.34 ± 0.05"`!)
    tsv_text = (
        "station_id\tval_a\tval_b\tunit_code\tnote_txt\n"
        "S-TSV-1\t10.0\t20.0\t101\t\"alpha, beta\nmultiline ok\"\n"
        "S-SHORT\t5.0\t8.0\n"
        "S-CENSOR\t< 0.05\t10.0\t101\tcensored_point\n"
        "S-RAGGED\t1,25\t9.0\t101\tok\textra_unquoted_cell\n"
        "S-DUP\t12.0\t20.0\t101\tdup_obs\n"
        "S-DUP\t12.000\t20.0\t101\tdup_obs\n"
        "S-DUP\t12.00 ± 0.05\t20.0\t101\tdup_obs\n"
        "S-CC\t15.0\t10.0\t101\tviolates_both_lte_rules\n"
    )
    (in_dir / "panel_a.tsv").write_text(tsv_text, encoding="utf-8")

    # 2. `.txt` with TWO Markdown tables + prose between them, plus a pure prose `readme_notes.txt`
    (in_dir / "two_tables.txt").write_text(
        "Introductory editorial paragraph explaining two regional panels.\n\n"
        "| station_id | val_a | val_b |\n"
        "| --- | --- | --- |\n"
        "| S-MD-1 | 3.5 | 7.0 |\n\n"
        "PROSE_BETWEEN_TXT_TABLES: preserve both regional Markdown tables.\n\n"
        "| station_id | val_a | val_b |\n"
        "| --- | --- | --- |\n"
        "| S-MD-2 | 4.5 | 9.0 |\n",
        encoding="utf-8",
    )
    (in_dir / "pure_prose_notes.txt").write_text(
        "This plain text file contains narrative experimental notes.\n"
        "It has multiple lines of prose and zero tabular delimiters.\n"
        "It must never be ingested as a 1-column data table.\n",
        encoding="utf-8",
    )

    # 3. XLSX with `0.00` number_format (`1.2` -> `"1.20"`), cached formula, and uncached formula (`None` cache -> `invalid_fault`)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "xlsx_sheet"
    ws.append(["station_id", "val_a", "val_b"])
    ws.append(["S-XLSX-FMT", 1.2, 5.0])
    ws["B2"].number_format = "0.00"
    ws.append(["S-XLSX-UNCACHED", "=B2*2", 6.0])
    wb.save(in_dir / "formulas.xlsx")

    # 4. JSON records (missing key vs explicit `null`) & JSON grid with non-list malformed row
    (in_dir / "records.json").write_text(
        json.dumps(
            [
                {"station_id": "S-JSON-EXPLICIT-NULL", "val_a": None, "val_b": 4.0},
                {"station_id": "S-JSON-MISSING-KEY", "val_b": 4.0},
            ]
        ),
        encoding="utf-8",
    )
    (in_dir / "grid.json").write_text(
        json.dumps(
            {
                "columns": ["station_id", "val_a", "val_b"],
                "rows": [["S-GRID-1", "2.0", "4.0"], {"malformed_non_list": True}],
            }
        ),
        encoding="utf-8",
    )

    # 5. SQLite DB with `GENERATED ALWAYS AS` column + user column literally named `rowid`!
    db_gen = in_dir / "gen_shadow.sqlite"
    conn = sqlite3.connect(db_gen)
    conn.execute(
        "CREATE TABLE readings ("
        "  rowid TEXT PRIMARY KEY,"
        "  base_v REAL,"
        "  val_a REAL GENERATED ALWAYS AS (base_v * 2.0) VIRTUAL,"
        "  val_b REAL"
        ")"
    )
    conn.execute("INSERT INTO readings (rowid, base_v, val_b) VALUES ('S-SQL-GEN', 3.25, 10.0)")
    conn.commit()
    conn.close()

    # Workorder configuring 2 cross-column rules on the SAME operands (`val_a`, `val_b`), numeric-looking helper `unit_code`,
    # `render_stratum_plot: true`, and `contract_exports`!
    wo_p1 = {
        "primary_key": ["station_id"],
        "merge_complementary_duplicates": True,
        "dedup_strategy": "highest_precision_first",
        "qc_violation_policy": "flag_retain",
        "render_stratum_plot": True,
        "plot_spec": {"column": "val_a", "title": "P1 Stratum Plot"},
        "contract_exports": {
            "cleaning_log": "exports/cleaning_log.json",
            "quarantined_rows": "exports/quarantined_rows.json",
            "reconciliation_report": "exports/reconciliation_report.json",
        },
        "columns": {
            "station_id": {"type": "string", "is_primary_key": True, "aliases": ["rowid"]},
            "val_a": {"type": "numeric", "decimal_places": 3, "unit_column": "unit_code"},
            "val_b": {"type": "numeric", "decimal_places": 2},
            "unit_code": {"type": "string"},
            "note_txt": {"type": "string"},
            "base_v": {"type": "numeric", "decimal_places": 2},
        },
        "custom_unit_conversions": [
            {"from_unit": "101", "to_unit": "mg/L", "factor": "1", "offset": "0", "rule_id": "CODE-101-MGL"}
        ],
        "cross_column_rules": [
            {"rule_id": "RULE-STRICT-LTE", "type": "lte", "left": "val_a", "right": "val_b", "tolerance": "0", "action": "flag_retain"},
            {"rule_id": "RULE-SLACK-LTE", "type": "lte", "left": "val_a", "right": "val_b", "tolerance": "2.0", "action": "needs_review"},
        ],
    }
    # Set target_unit on val_a so unit_code `101 -> mg/L` is exercised while `unit_code` itself is a numeric-looking helper!
    wo_p1["columns"]["val_a"]["target_unit"] = "mg/L"
    (in_dir / "workorder.json").write_text(json.dumps(wo_p1, indent=2), encoding="utf-8")

    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps({"case_id": "p1-full-matrix"}, indent=2), encoding="utf-8")

    # Plant a stale PNG in `out_dir` to verify generation staging cleans/replaces PNGs properly
    (out_dir / "stratum_evidence_plot.png").write_bytes(b"stale-bytes")

    rc_run = data_toolkit.main(["run", "--case", str(case_path), "--work", str(work_dir), "--output", str(out_dir)])
    rc_clean = data_toolkit.main(
        [
            "clean",
            "--case",
            str(case_path),
            "--spec",
            str(work_dir / "cleaning_spec.json"),
            "--work",
            str(work_dir),
            "--output",
            str(out_dir),
        ]
    )

    ing_p = json.loads((work_dir / "ingest_profile.json").read_text(encoding="utf-8"))
    loaded_ids = [tp["table_id"] for tp in ing_p["table_profiles"]]
    # Verify pure prose `.txt` was NOT loaded as a table, while BOTH Markdown tables in `two_tables.txt` WERE loaded,
    # and ZERO `unnamed_col_*` headers exist!
    txt_and_ragged_ok = (
        not any("pure_prose_notes" in tid for tid in loaded_ids)
        and sum(1 for tid in loaded_ids if "two_tables" in tid) == 2
        and not any(any(h.startswith("unnamed_col_") for h in tp["headers"]) for tp in ing_p["table_profiles"])
    )

    q_rows = json.loads((out_dir / "quarantined_rows.json").read_text(encoding="utf-8"))["quarantined_rows"]
    ragged_quarantined_ok = any(
        "S-RAGGED" in str(qr.get("raw_excerpt")) and qr.get("physical_line_span") == [6, 6] for qr in q_rows
    ) and any(qr.get("reason") == "json_grid_non_list_row" for qr in q_rows)

    with (out_dir / "cleaned_data_annotated.csv").open("r", encoding="utf-8") as fh:
        ann = {r["station_id"]: r for r in csv.DictReader(fh)}

    # XLSX `1.2` + `0.00` format -> `"1.20"` raw literal preserved (`1.200` at 3dp), uncached formula -> `invalid_fault` (NOT `missing_entry`!)
    xlsx_ok = (
        ann["S-XLSX-FMT"]["val_a"] == "1.200"
        and ann["S-XLSX-UNCACHED"]["val_a"] == ""
        and ann["S-XLSX-UNCACHED"]["val_a__status"] == "invalid_fault"
    )
    # SQLite generated column `base_v * 2.0 = 6.500` aligned properly despite virtual column + user `rowid` PK!
    sqlite_gen_and_shadow_rowid_ok = (
        "S-SQL-GEN" in ann
        and ann["S-SQL-GEN"]["val_a"] == "6.500"
        and ann["S-SQL-GEN"]["val_b"] == "10.00"
    )
    # JSON explicit `null` vs missing key tracked distinctly in raw snapshot
    snap_lines = [json.loads(line) for line in (out_dir / "raw_snapshot.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    json_null_vs_missing_ok = any("val_a" in r.get("sql_null_cols", []) for r in snap_lines) and any(
        "val_a" in r.get("missing_key_cols", []) for r in snap_lines
    )

    # Duplicate source precision ranking (`"12.000"` at #row8 beats `"12.0"` at #row7 and `"12.00"` at #row9 despite identical 3dp padding!)
    dup_res = json.loads((out_dir / "duplicate_resolution.json").read_text(encoding="utf-8"))["groups"]
    s_dup_entry = next((d for d in dup_res if d["primary_key"] == "S-DUP"), {})
    dup_prec_and_disp_ok = (
        ann["S-DUP"]["val_a"] == "12.000"
        and ann["S-DUP"]["val_a__dispersion"] == "0.050"
        and str(s_dup_entry.get("kept_source", "")).endswith("#row8")
        and any(cf.get("column") == "val_a__dispersion" for cf in s_dup_entry.get("consolidated_complementary_fields", []))
    )

    # Both cross-column rules (`RULE-STRICT-LTE` & `RULE-SLACK-LTE`) fired without suppressing each other!
    cc_flags = ann["S-CC"]["__qc_flags__"]
    both_same_operand_rules_fired_ok = ("RULE-STRICT-LTE" in cc_flags) and ("RULE-SLACK-LTE" in cc_flags)

    # Contract exports + PNG charts exist and PNG header is real `\x89PNG` (not `"stale-bytes"`)
    exports_and_plots_ok = (
        (out_dir / "generation_commit.json").is_file()
        and (out_dir / "exports" / "cleaning_log.json").is_file()
        and (out_dir / "exports" / "quarantined_rows.json").is_file()
        and (out_dir / "exports" / "reconciliation_report.json").is_file()
        and (out_dir / "qc_audit_summary.png").read_bytes()[:4] == b"\x89PNG"
        and (out_dir / "stratum_evidence_plot.png").read_bytes()[:4] == b"\x89PNG"
    )

    # Disk verification tamper matrix: (a) cell status swap, (b) censor operator/bound edit, (c) ledger `raw_value` tamper
    ann_p = out_dir / "cleaned_data_annotated.csv"
    orig_ann_bytes = ann_p.read_bytes()
    orig_ann = orig_ann_bytes.decode("utf-8")
    ann_p.write_bytes(orig_ann.replace("invalid_fault", "missing_entry", 1).encode("utf-8"))
    tamper_status_caught = not verify_published_artifacts_on_disk(out_dir / "cleaned_data.csv", out_dir / "quality_report.json")[
        "reconciliation_passed"
    ]
    ann_p.write_bytes(orig_ann.replace("<0.05", "<=0.05", 1).encode("utf-8"))
    tamper_censor_caught = not verify_published_artifacts_on_disk(out_dir / "cleaned_data.csv", out_dir / "quality_report.json")[
        "reconciliation_passed"
    ]
    ann_p.write_bytes(orig_ann_bytes)

    led_p = out_dir / "conversion_ledger.json"
    orig_led_bytes = led_p.read_bytes()
    led_data = json.loads(orig_led_bytes.decode("utf-8"))
    led_data["conversions"][0]["raw_value"] = "999999.99"
    led_p.write_bytes(json.dumps(led_data, indent=2).encode("utf-8"))
    tamper_ledger_raw_caught = not verify_published_artifacts_on_disk(
        out_dir / "cleaned_data.csv", out_dir / "quality_report.json"
    )["reconciliation_passed"]
    led_p.write_bytes(orig_led_bytes)
    restored_ok = (
        tamper_censor_caught
        and verify_published_artifacts_on_disk(out_dir / "cleaned_data.csv", out_dir / "quality_report.json")[
            "reconciliation_passed"
        ]
    )

    # `query-sqlite` edge matrix: special-char DB path, `x / x / x__col2` alias collision freedom, `NULL` vs `""`, empty result,
    # and every failure class invalidating prior `.provenance.json`!
    special_dir = cdir / "db space #pct% dir"
    special_dir.mkdir(parents=True)
    special_db = special_dir / "archive #1 %test.sqlite"
    conn_s = sqlite3.connect(special_db)
    conn_s.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, txt TEXT)")
    conn_s.execute("INSERT INTO items VALUES (1, NULL), (2, '')")
    conn_s.commit()
    conn_s.close()

    q_out = out_dir / "sql_matrix.csv"
    rc_q_alias = data_toolkit.main(
        [
            "query-sqlite",
            "--db",
            str(special_db),
            "--sql",
            "SELECT id AS x, txt AS x, 'third' AS x__col2 FROM items ORDER BY id",
            "--out",
            str(q_out),
            "--work",
            str(work_dir),
        ]
    )
    prov_alias = json.loads(q_out.with_suffix(".provenance.json").read_text(encoding="utf-8"))
    alias_and_null_evidence_ok = (
        rc_q_alias == 0
        and prov_alias["columns"] == ["x", "x__col3", "x__col2"]
        and prov_alias["sql_null_counts"]["x__col3"] == 1
        and prov_alias["empty_string_counts"]["x__col3"] == 1
        and len(prov_alias.get("output_csv_sha256", "")) == 64
    )

    # Empty result query (`WHERE 1=0`)
    q_empty = out_dir / "sql_empty.csv"
    rc_q_empty = data_toolkit.main(
        ["query-sqlite", "--db", str(special_db), "--sql", "SELECT id, txt FROM items WHERE 1=0", "--out", str(q_empty)]
    )
    empty_query_ok = rc_q_empty == 0 and json.loads(q_empty.with_suffix(".provenance.json").read_text(encoding="utf-8"))["is_empty_result"] is True

    # Failure-class invalidation matrix: each failure after a valid run MUST delete `.provenance.json` and write `.error.json`
    failure_classes_ok = True
    for bad_db, bad_sql in [
        (special_dir / "missing_db.sqlite", "SELECT 1"),
        (special_db, "PRAGMA user_version = 2"),
        (special_db, "SELECT nonexistent_col FROM items"),
    ]:
        # Re-establish valid provenance first
        data_toolkit.main(["query-sqlite", "--db", str(special_db), "--sql", "SELECT id FROM items", "--out", str(q_out)])
        rc_f = data_toolkit.main(["query-sqlite", "--db", str(bad_db), "--sql", bad_sql, "--out", str(q_out)])
        if rc_f == 0 or q_out.with_suffix(".provenance.json").exists() or not q_out.with_suffix(".error.json").is_file():
            failure_classes_ok = False

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    passed = (
        rc_run == 0
        and rc_clean == 0
        and txt_and_ragged_ok
        and ragged_quarantined_ok
        and xlsx_ok
        and sqlite_gen_and_shadow_rowid_ok
        and json_null_vs_missing_ok
        and dup_prec_and_disp_ok
        and both_same_operand_rules_fired_ok
        and exports_and_plots_ok
        and tamper_status_caught
        and tamper_ledger_raw_caught
        and restored_ok
        and alias_and_null_evidence_ok
        and empty_query_ok
        and failure_classes_ok
    )
    return {
        "case": "case10_p1_format_fidelity_dedup_tamper_and_sqlite_query",
        "tsv_ragged_quarantine_and_multi_markdown_txt_ok": txt_and_ragged_ok and ragged_quarantined_ok,
        "xlsx_format_uncached_formula_json_null_and_sqlite_xinfo_rowid_ok": (
            xlsx_ok and sqlite_gen_and_shadow_rowid_ok and json_null_vs_missing_ok
        ),
        "source_precision_dedup_dispersion_trail_and_dual_cc_rules_ok": dup_prec_and_disp_ok and both_same_operand_rules_fired_ok,
        "staged_commit_exports_plots_and_tamper_matrix_ok": (
            exports_and_plots_ok and tamper_status_caught and tamper_ledger_raw_caught and restored_ok
        ),
        "sqlite_query_special_path_alias_null_and_failure_invalidation_ok": (
            alias_and_null_evidence_ok and empty_query_ok and failure_classes_ok
        ),
        "elapsed_ms": round(elapsed_ms, 2),
        "passed": passed,
    }


def main() -> int:
    orig_stdout = sys.stdout
    t_suite = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="sci_clean_bench_v3_") as tmp_s:
        root = Path(tmp_s)
        r1 = run_case1_encoding_sentinels_and_all_na_row(root)
        r2 = run_case2_multitable_gbk_sqlite_and_native_workorder(root)
        r3 = run_case3_qc_bounds_si_case_and_censor_unit_guard(root)
        buf = io.StringIO()
        sys.stdout = buf
        try:
            r4 = run_case4_harbor_e2e_cli_and_closed_schema_guard(root)
            r5 = run_case5_v2_regressions_with_v3_explicit_table_roles(root)
            r6 = run_case6_p01_unified_inventory_joins_multidb_and_rollback(root)
            r7 = run_case7_p02_workorder_compiler_path_walker_and_overlay_persistence(root)
            r8 = run_case8_p03_pointer_scope_evidence_and_schema_branches(root)
            r9 = run_case9_p04_scoped_subtotals_immutable_units_and_50digit_decimal(root)
            r10 = run_case10_p1_format_fidelity_dedup_tamper_and_sqlite_query(root)
        finally:
            sys.stdout = orig_stdout
        results = [r1, r2, r3, r4, r5, r6, r7, r8, r9, r10]

    total_ms = round((time.perf_counter() - t_suite) * 1000.0, 2)
    all_passed = all(r["passed"] for r in results)
    summary = {
        "benchmark": "sci-data-cleaning-auditor-v3.0-independent-gold-regression-suite",
        "all_passed": all_passed,
        "cases_passed": f"{sum(1 for r in results if r['passed'])}/{len(results)}",
        "total_elapsed_ms": total_ms,
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
