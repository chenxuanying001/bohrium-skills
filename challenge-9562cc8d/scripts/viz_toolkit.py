#!/usr/bin/env python3
"""Unified Scientific Data Visualization & Multi-Figure Plan Orchestrator (`viz_toolkit.py` v5.0).

v5.0 upgrades from Round-2 (v3) forensic audit:
1. One Plan & Multi-Figure Single-Invocation Pipeline:
   - `inspect` creates an editable `/app/work/analysis_plan.json` (source, relation, grain, roles,
     dictionary refs, SQL jobs, dedup policy, and ALL required figure jobs with custom stems).
   - `run` (and `run --plan`) executes ALL planned figure jobs on the shared cleaned dataset, audits
     each with the 7-gate SVG mark-level auditor, generates `/app/work/visual_contact_sheet.png`
     (Original / CIE L* Grayscale / Deuteranopia), and registers every deliverable in
     `/app/work/generation_state.json` with stage-level timings and digest caching.
2. Evidence-Backed Pointer Ownership & Two-Pass Fresh Rebuild:
   - Rebuilds `computed` fields fresh on every phase (fixing the v2 bug where `statistical_results`
     kept `panels: []` from the early checkpoint) while strictly preserving `authored` patch leaves.
   - Recursively projects candidate objects/arrays onto closed nested schemas (`project_value_to_schema`)
     and binds nested semantic children (`group_counts`, `duplicate_count`, measured `0`/`false`,
     `audit_passed: true`) with explicit `computed` provenance while leaving unknown custom leaves
     unowned so `evaluate_case_completion` flags them accurately.
3. Single Shared Completion Gate: delegates final completion to `contract_guard.finalize_result`
   (`evaluate_case_completion`) so `run` and `finalize` make identical completion decisions.
4. `plot` strictly rejects a missing `--decision` file instead of silently switching to `auto`.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_guard import (
    append_schema_safe_list_item,
    atomic_write_json,
    can_write_key,
    choose_status,
    clear_computed_ownership_under,
    connect_sqlite_readonly,
    current_revision_token,
    discover_case_assets,
    finalize_result,
    has_authored_descendant,
    init_checkpoint,
    inspect_case_contract,
    is_pointer_authored,
    join_pointer,
    load_generation_state,
    project_value_to_schema,
    record_pointer_ownership,
    save_generation_state,
    sanitize_for_strict_json,
    sha256_file,
    sha256_json,
    utc_now_iso,
    validate_against_json_schema,
)

ORIGIN_PRIORITY = {"case_json": 0, "resources_yaml": 1, "directory_scan": 2}


def _runtime_versions() -> dict[str, str]:
    import matplotlib
    import numpy as np
    import pandas as pd
    import PIL
    import scipy

    return {
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scipy": scipy.__version__,
        "matplotlib": matplotlib.__version__,
        "pillow": PIL.__version__,
    }


def _extract_case_prompt(case_data: dict[str, Any], task_md: str) -> str:
    """ALWAYS combine all relevant text fields in `case.json` AND the FULL `task.md` (zero truncation)."""
    parts: list[str] = []
    for k in (
        "title", "prompt", "task", "question", "questions", "instruction",
        "instructions", "description", "goal", "query", "requirements", "notes",
    ):
        val = case_data.get(k)
        if isinstance(val, str) and val.strip():
            parts.append(f"[case.json:{k}] {val.strip()}")
        elif isinstance(val, list):
            joined = "\n".join(str(x) for x in val if isinstance(x, (str, int, float)))
            if joined.strip():
                parts.append(f"[case.json:{k}]\n{joined}")
        elif isinstance(val, dict):
            parts.append(f"[case.json:{k}]\n{json.dumps(val, ensure_ascii=False)}")
    if task_md and task_md.strip():
        parts.append(f"[task.md]\n{task_md.strip()}")
    return "\n\n".join(parts)


def _select_primary_data_source(assets: dict[str, Any]) -> tuple[Path | None, list[Path], dict[str, Any]]:
    """Prefer valid SQLite databases (honoring case_json > resources_yaml > directory_scan within format)."""
    dict_files = [Path(d["path"]) for d in assets.get("documentation_and_dictionaries", [])]
    dbs = list(assets.get("sqlite_databases", []))
    tabs = list(assets.get("tabular_files", []))

    data_tabs = []
    for t in tabs:
        tp = Path(t["path"])
        if any(w in tp.name.lower() for w in ("dict", "schema", "meta", "unit", "column")):
            dict_files.append(tp)
        else:
            data_tabs.append(t)

    cross_note: dict[str, Any] = {
        "sqlite_count": len(dbs),
        "tabular_count": len(data_tabs),
        "dictionary_doc_count": len(dict_files),
        "corrupt_candidates_rejected": len(assets.get("corrupt_or_unreadable_files", [])),
    }

    valid_dbs = [
        db for db in dbs
        if sum(int(tb.get("row_count", 0)) for tb in db.get("tables", []) if isinstance(tb, dict)) > 0
    ]
    if valid_dbs:
        valid_dbs.sort(
            key=lambda db: (
                ORIGIN_PRIORITY.get(str(db.get("origin")), 3),
                -sum(int(tb.get("row_count", 0)) for tb in db.get("tables", []) if isinstance(tb, dict)),
            )
        )
        chosen_entry = valid_dbs[0]
        chosen_path = Path(chosen_entry["path"])
        cross_note["selected_kind"] = "sqlite"
        cross_note["selected_origin"] = chosen_entry.get("origin")
        cross_note["companion_snapshots"] = [t["path"] for t in data_tabs]
        return chosen_path, dict_files, cross_note

    if data_tabs:
        data_tabs.sort(
            key=lambda tb: (ORIGIN_PRIORITY.get(str(tb.get("origin")), 3), -int(tb.get("bytes", 0)))
        )
        chosen_entry = data_tabs[0]
        chosen_path = Path(chosen_entry["path"])
        cross_note["selected_kind"] = str(chosen_entry.get("format", "tabular"))
        cross_note["selected_origin"] = chosen_entry.get("origin")
        cross_note["companion_snapshots"] = [
            t["path"] for t in data_tabs[1:] if str(Path(t["path"]).resolve()) != str(chosen_path.resolve())
        ]
        return chosen_path, dict_files, cross_note

    return None, dict_files, cross_note


def _execute_sql_jobs(db_path: Path, sql_jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import pandas as pd

    results: list[dict[str, Any]] = []
    if not sql_jobs or not db_path.is_file():
        return results
    conn = connect_sqlite_readonly(db_path)
    try:
        for job in sql_jobs:
            q = str(job.get("sql") or "").strip()
            if not q:
                continue
            try:
                q_df = pd.read_sql_query(q, conn)
                results.append({
                    "job_id": job.get("job_id", "sql_job"),
                    "purpose": job.get("purpose", ""),
                    "sql": q,
                    "row_count": int(len(q_df)),
                    "columns": [str(c) for c in q_df.columns],
                    "preview_rows": sanitize_for_strict_json(q_df.head(15).to_dict(orient="records")),
                })
            except Exception as exc:
                results.append({
                    "job_id": job.get("job_id", "sql_job"),
                    "sql": q,
                    "error": str(exc),
                })
    finally:
        conn.close()
    return results


def _foreground_test(entry: dict[str,Any], preferred: str) -> tuple[dict[str,Any], str]:
    """Match the actual raincloud renderer, including unavailable-test fallback."""
    op = entry.get("omnibus_parametric") or {}
    onp = entry.get("omnibus_nonparametric") or {}
    use_param = op.get("available") and (preferred=="parametric_normal_theory" or not onp.get("available"))
    return (op, "parametric") if use_param else (onp, "nonparametric")


def _panel_index(df, manifest: dict[str,Any], cleaned_name: str) -> list[dict[str,Any]]:
    """Export row provenance for panels with an identifiable observation grain.
    Data record numbers start at 1, even when the CSV contains quoted newlines.
    """
    import pandas as pd
    import numpy as np
    def runs(mask):
        indices=np.flatnonzero(mask)+1
        if not len(indices):
            return []
        return [[int(chunk[0]),int(chunk[-1])] for chunk in np.split(indices,np.flatnonzero(np.diff(indices)!=1)+1)]
    def num(c):
        return pd.to_numeric(df[c],errors="coerce").to_numpy(dtype=float,na_value=np.nan)
    def index(mask,expected):
        count=int(np.count_nonzero(mask))
        ok=count==expected
        return {"complete_n":count,"reported_n":expected,"count_matches":ok,
                "complete_records":runs(mask) if ok else None,
                "excluded_records":runs(~mask) if ok else None}
    out=[]
    for p in manifest.get("panels",[]):
        rec={"figure":manifest["figure_stem"], "panel":p["panel_id"],"type":p["panel_type"],
             "table":cleaned_name,"row_reference":"1-based data records, inclusive ranges; header excluded"}
        x,y=p.get("x_col"),p.get("y_col")
        kind=p["panel_type"]
        if kind=="raincloud_grouped_comparison" and x in df and y in df:
            valid=df[x].notna().to_numpy() & np.isfinite(num(y))
            rec.update(index(valid,p.get("n_analyzed")))
            rec.update(group=x,response=y)
            ts=p.get("statistical_tests") or {}
            method,fam=_foreground_test(ts,ts.get("primary_inference_family","nonparametric_rank_based"))
            adj=ts.get("feature_wide_omnibus_holm") or {}
            rec["primary"]={"method":method.get("method"), "statistic":method.get("statistic"),
                     "effect":method.get("effect_size"), "effect_name":method.get("effect_size_name"),
                     "p_raw":method.get("p_raw"),"p_holm":adj.get(fam+"_p_holm_across_features")}
            rec["groups"]=[]
            for group in p.get("group_summaries",[]):
                gmask=valid & (df[x].astype(str).to_numpy()==str(group["group"]))
                gr=index(gmask,group["n"])
                gr["label"]=group["group"]
                if gr["count_matches"] and gr["complete_n"] and group.get("mean") is not None:
                    gr["mean_readback"]=float(num(y)[gmask].mean())
                    gr["mean_matches"]=bool(np.isclose(gr["mean_readback"],group["mean"],rtol=1e-8,atol=1e-10))
                rec["groups"].append(gr)
        elif kind in {"cross_sectional_stratum_points","bivariate_ols_scatter","target_distribution_diagnostic"} and x in df and y in df:
            rec.update(index(np.isfinite(num(x)) & np.isfinite(num(y)),p.get("n_analyzed")))
            rec.update(predictor=x,response=y)
        elif kind=="standardized_zscore_profile" and p.get("group_col") in df:
            gcol=p["group_col"]
            labels=df[gcol].astype(str).to_numpy()
            eligible=df[gcol].notna().to_numpy()
            rec.update(group=gcol,feature_cells=[], **index(eligible,p.get("n_analyzed")))
            # Missing values differ by feature. Never substitute cohort N for a point's denominator.
            for feat in p.get("features",[]):
                if feat not in df:
                    raise ValueError(f"Missing profile column in export: {feat}")
                values=num(feat)
                available=eligible & np.isfinite(values)
                valid=values[available]
                mu=float(valid.mean()) if valid.size else None
                sd=float(valid.std(ddof=1)) if valid.size>=2 else None
                for g in p.get("group_summaries",[]):
                    member=eligible & (labels==str(g["group"]))
                    mask=available & member
                    expected=g["feature_z_summaries"][feat]
                    entry=index(mask,expected["n"])
                    observed=values[mask]
                    entry.pop("excluded_records",None)
                    entry.update(feature=feat, label=g["group"], cohort_n=int(member.sum()),
                                 missing_in_group=runs(member & ~available),
                                 raw_mean=float(observed.mean()) if observed.size else None,
                                 standardized_mean=None)
                    if observed.size and sd is not None and sd>1e-12:
                        z=float((entry["raw_mean"]-mu)/sd)
                        entry.update(standardized_mean=z,
                            mean_matches=bool(np.isclose(z,expected["z_mean"],rtol=1e-8,atol=1e-8)))
                    if not entry["count_matches"] or entry.get("mean_matches") is False:
                        raise ValueError(f"Profile row replay failed: {feat} / {g['group']}")
                    rec["feature_cells"].append(entry)
        elif kind=="correlation_heatmap":
            cols=p["columns"]
            mask=np.logical_and.reduce([np.isfinite(num(c)) for c in cols])
            rec.update(index(mask,p["n_analyzed"]))
            if not rec["count_matches"]:
                raise ValueError("Correlation heatmap row mask disagrees with the figure")
            rec.update(columns=cols,scope="listwise across displayed columns",pairs=[])
            for i,first in enumerate(cols):
                for j in range(i+1,len(cols)):
                    value=p["corr_matrix"][i][j]
                    rec["pairs"].append({"x":first,"y":cols[j],"method":p["corr_method"],
                        "r":value,"p_holm":p["p_holm_matrix"][i][j],"n":rec["complete_n"],
                        "estimable":value is not None})
        elif kind=="predictor_association_forest" and p.get("target_col") in df:
            y=p["target_col"]
            rec.update(response=y,paired_samples=[])
            for pred in p.get("predictors",[]):
                xx=pred.get("feature")
                if xx in df:
                    pair=index(np.isfinite(num(xx))&np.isfinite(num(y)),pred.get("n"))
                    pair["feature"]=xx
                    rec["paired_samples"].append(pair)
        else:
            rec["scope"]="See panel-specific matrices or aggregate marks in the plot manifest; no single raw row mask."
        out.append(rec)
    return out


def _build_scientific_finding_summary(
    audit_report: dict[str, Any],
    primary_decision: dict[str, Any],
    rendered_records: list[dict[str, Any]],
) -> str:
    """Synthesize a complete, non-truncated evidence summary covering ALL features, variants, duplicates, and figures."""
    src_name = Path(audit_report["provenance"]["source_path"]).name
    tbl = audit_report["provenance"].get("selected_table")
    grain = audit_report["provenance"].get("row_grain", "rows")
    src_label = f"{src_name} (relation '{tbl}', grain '{grain}')" if tbl else src_name
    n_raw = audit_report["shape_raw"]["rows"]
    n_clean = audit_report["shape_cleaned"]["rows"]
    dups = audit_report.get("duplicates", {})
    dup_clause = (
        f"duplicates: {dups.get('excess_duplicate_rows_excluding_id', 0)} excess non-ID rows, "
        f"{dups.get('total_rows_in_duplicate_clusters_excluding_id', 0)} participating rows across "
        f"{dups.get('duplicate_cluster_count', 0)} clusters, raw full-row excess={dups.get('raw_full_row_duplicate_count', 0)}, "
        f"policy={audit_report['dedup_policy']}"
    )

    sections: list[str] = [f"Source {src_label}: N_raw={n_raw}, N_clean={n_clean} ({dup_clause})."]

    vv = audit_report.get("variant_verification")
    if isinstance(vv, dict):
        sections.append(
            f"Source-ordered variant check: {vv['detected_variant']} "
            f"(row 35 Bezdek match={vv['row_35_matches_bezdek_4_9_3_1_1_5_0_2']}, "
            f"row 38 Bezdek match={vv['row_38_matches_bezdek_4_9_3_6_1_4_0_1']})."
        )

    feat_ranks = primary_decision.get("feature_group_effect_ranking") or []
    long_tbl = primary_decision.get("grouped_feature_long_table") or []
    if feat_ranks:
        gcol = primary_decision["encoding_spec"].get("group")
        by_feat: dict[str, list[dict[str, Any]]] = {}
        for row in long_tbl:
            by_feat.setdefault(row["feature"], []).append(row)
        feat_clauses: list[str] = []
        for fr in feat_ranks:
            fn = fr["feature"]
            unit_s = f" [{fr['unit']}]" if fr.get("unit") and fr["unit"] != "unit_unspecified" else " [unit unspecified]"
            g_means = ", ".join(
                f"{r['group']}={r['mean']:.3g}±{r['sd']:.3g} (n={r['n']})"
                if (r.get("mean") is not None and r.get("sd") is not None)
                else f"{r['group']}: n={r['n']}"
                for r in by_feat.get(fn, [])
            )
            preferred=primary_decision.get("statistical_overlay_spec",{}).get("primary_inference_family","nonparametric_rank_based")
            fg, family = _foreground_test(fr,preferred)
            ph = fr.get(family+"_p_holm")
            if fg.get("available") and fg.get("statistic") is not None and fg.get("effect_size") is not None:
                p_label = f"p_holm={ph:.3g}" if ph is not None else f"raw p={fg.get('p_raw')}"
                feat_clauses.append(
                    f"{fn}{unit_s}: {fg['method']}, {fg['statistic_name']}={fg['statistic']:.3g}, "
                    f"{fg['effect_size_name']}={fg['effect_size']:.3g}, {p_label} (mean ± SD: {g_means})"
                )
            else:
                feat_clauses.append(f"{fn}{unit_s} (test unavailable; {g_means})")
        sections.append(
            f"Grouped comparison across '{gcol}' covering ALL {len(feat_ranks)} features "
            f"(omnibus Holm family={primary_decision.get('feature_group_effect_ranking', [{}])[0].get('omnibus_holm_family_size', len(feat_ranks))}): "
            + "; ".join(feat_clauses) + "."
        )

    pred_ranks = [pr for pr in (primary_decision.get("target_predictor_ranking") or []) if pr.get("available", True)]
    m_ols = primary_decision.get("multivariable_ols_diagnostics") or {}
    if pred_ranks:
        y_target = primary_decision["encoding_spec"].get("y")
        pred_clauses = [
            f"{pr['feature']} (n={pr['n']}, r={pr['pearson_r']:.3f}, ρ={pr['spearman_rho']:.3f}, p_holm={pr['spearman_p_holm']:.2e})"
            for pr in pred_ranks
        ]
        sections.append(
            f"Unadjusted marginal associations with '{y_target}' across ALL {len(pred_ranks)} predictors "
            f"(Holm family={len(pred_ranks)}; p_holm refers to Spearman): " + "; ".join(pred_clauses) + "."
        )
    if m_ols.get("available"):
        fit = m_ols["fit"]
        f_txt = f"F={fit['omnibus_F']:.2f}, p={fit['omnibus_p']:.2e}" if fit.get("omnibus_F") is not None else "rank-deficient"
        sections.append(
            f"Adjusted multivariable OLS (column-scaled SVD + HC3 robust SEs, N={fit['n_complete']}, rank={fit['rank']}): "
            f"R²={fit['r_squared']:.4f} (adj R²={fit['adj_r_squared']:.4f}, classical omnibus {f_txt}, "
            f"top standardized predictor='{fit['top_adjusted_predictor_by_abs_std_beta']}')."
        )
        if fit.get("hc3_stable") and not fit.get("rank_deficient"):
            slopes={c["term"]:c for c in fit.get("coefficients",[]) if c.get("identifiable") and c.get("standardized_beta") is not None}
            lead=slopes.get(fit.get("top_adjusted_predictor_by_abs_std_beta"))
            if lead:
                sections.append(f"Conditional standardized slope for {lead['term']}={lead['standardized_beta']:.4g} "
                                f"(pointwise HC3 95% CI {lead.get('standardized_ci95_hc3')}).")
            flips=[pr["feature"] for pr in pred_ranks if pr["feature"] in slopes and pr.get("pearson_r") is not None
                   and pr["pearson_r"]*slopes[pr["feature"]]["standardized_beta"]<0]
            if flips:
                sections.append("Opposite marginal Pearson and adjusted slope signs for "+", ".join(flips)+
                                ". Check sample masks and correlated covariates before interpreting this difference.")
        sections.append("Associations alone do not establish causation. HC3 does not correct within-cluster dependence.")
        if m_ols.get("dedup_sensitivity"):
            ds = m_ols["dedup_sensitivity"]
            sections.append(
                f"Deduplication sensitivity: R² retained={ds['r_squared_retained']:.4f} (N={ds['n_retained_complete']}) "
                f"vs deduplicated={ds['r_squared_deduplicated']:.4f} (N={ds['n_after_analysis_row_dedup']}, |ΔR²|={ds['r_squared_abs_diff']:.5f})."
            )

    if rendered_records:
        for rec in rendered_records:
            for matrix in rec["manifest"].get("panels",[]):
                if matrix.get("panel_type")=="correlation_heatmap":
                    sections.append(f"{rec['figure_stem']}: {matrix['n_analyzed']} complete observations, "
                        f"{matrix.get('excluded_incomplete_n',0)} excluded, "
                        f"{matrix.get('holm_family_size',0)} tested pairs. NA is not zero.")
        fig_descs = [
            f"{rec['figure_stem']} ({rec['manifest']['recommended_chart']}, {rec['manifest']['target_width_mm']:.0f} mm, "
            f"analysis rows={rec.get('population_n','see manifest')}, 7-gate audit passed={rec['audit']['passed']})"
            for rec in rendered_records
        ]
        sections.append("Rendered figures: " + "; ".join(fig_descs) + ".")
    return " ".join(sections)


def _bind_known_nested_object_fields(
    target_obj: dict[str, Any],
    prop_schema: dict[str, Any],
    parent_ptr: str,
    semantic_pool: dict[str, Any],
    state: dict[str, Any],
    stage: str,
    revision: str,
    overwrite_authored: bool,
) -> bool:
    """Bind known properties of a closed/typed nested object at leaf granularity, leaving unknown leaves unowned."""
    props = prop_schema.get("properties")
    if not isinstance(props, dict):
        return False
    any_bound = False
    for child_k, child_sch in props.items():
        c_ptr = join_pointer(parent_ptr, str(child_k))
        if not overwrite_authored and has_authored_descendant(state, c_ptr):
            any_bound = True
            continue
        ck_low = str(child_k).lower()
        if ck_low in semantic_pool:
            raw_val = semantic_pool[ck_low]
            proj_v, ok = project_value_to_schema(raw_val, child_sch)
            if ok and not validate_against_json_schema(proj_v, child_sch):
                clear_computed_ownership_under(state, c_ptr)
                target_obj[child_k] = proj_v
                record_pointer_ownership(state, c_ptr, proj_v, "computed", stage, revision=revision)
                any_bound = True
        elif isinstance(child_sch, dict) and child_sch.get("type") == "object" and isinstance(child_sch.get("properties"), dict):
            sub_dict = target_obj.get(child_k) if isinstance(target_obj.get(child_k), dict) else _default_sub_dict(child_sch)
            if _bind_known_nested_object_fields(sub_dict, child_sch, c_ptr, semantic_pool, state, stage, revision, overwrite_authored):
                target_obj[child_k] = sub_dict
                any_bound = True
    return any_bound


def _default_sub_dict(sch: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pk in (sch.get("properties") or {}):
        out[pk] = None
    return out


def _assign_computed_with_ownership(
    payload: dict[str, Any],
    key: str,
    spec: dict[str, Any],
    state: dict[str, Any],
    candidates: list[Any],
    semantic_pool: dict[str, Any],
    stage: str,
    revision: str,
    overwrite_authored: bool = False,
) -> bool:
    """Rebuild `computed` values fresh on each phase, project through schema, and preserve `authored` leaves."""
    if not can_write_key(key, spec):
        return False
    ptr = join_pointer("", key)
    if not overwrite_authored and is_pointer_authored(state, ptr):
        return True

    prop_sch = spec.get("property_schemas", {}).get(key)
    has_partial_authored = (not overwrite_authored) and has_authored_descendant(state, ptr)

    # If the schema declares an object with explicit `properties` (especially with unknown required custom children
    # or partially authored children), bind known children leaf-by-leaf!
    if isinstance(prop_sch, dict) and (prop_sch.get("type") == "object" or "properties" in prop_sch) and isinstance(prop_sch.get("properties"), dict):
        req_children = [str(r) for r in (prop_sch.get("required") or [])]
        # First check if a candidate satisfies ALL required children cleanly AND there are no partial authored leaves
        if not has_partial_authored:
            for cand in candidates:
                if isinstance(cand, dict):
                    # Ensure every required child actually came from candidate/synonyms (not missing!)
                    proj, ok = project_value_to_schema(cand, prop_sch)
                    if ok and isinstance(proj, dict) and all(rk in proj for rk in req_children):
                        if not validate_against_json_schema(proj, prop_sch):
                            clear_computed_ownership_under(state, ptr)
                            payload[key] = proj
                            record_pointer_ownership(state, ptr, proj, "computed", stage, revision=revision)
                            return True
        # Leaf-by-leaf binding so known fields (e.g. `row_count`) are populated while unknown siblings stay unresolved!
        cur_obj = copy.deepcopy(payload.get(key)) if isinstance(payload.get(key), dict) else _default_sub_dict(prop_sch)
        merged_pool = dict(semantic_pool)
        for cand in candidates:
            if isinstance(cand, dict):
                for ck, cv in cand.items():
                    merged_pool.setdefault(str(ck).lower(), cv)
        bound = _bind_known_nested_object_fields(
            cur_obj, prop_sch, ptr, merged_pool, state, stage, revision, overwrite_authored
        )
        if bound:
            if prop_sch.get("additionalProperties") is False:
                allowed_sub = set(prop_sch["properties"].keys())
                for k_ex in list(cur_obj.keys()):
                    if k_ex not in allowed_sub:
                        del cur_obj[k_ex]
            payload[key] = cur_obj
        return bound and all(join_pointer(ptr, rk) in state.get("ownership", {}) for rk in req_children)

    if has_partial_authored:
        return True

    default_v = spec["initial_fields"].get(key)
    for cand in candidates:
        clean_cand = sanitize_for_strict_json(cand)
        if isinstance(prop_sch, dict):
            proj_cand, ok = project_value_to_schema(clean_cand, prop_sch)
            if ok and not validate_against_json_schema(proj_cand, prop_sch):
                clear_computed_ownership_under(state, ptr)
                payload[key] = proj_cand
                record_pointer_ownership(state, ptr, proj_cand, "computed", stage, revision=revision)
                return True
        else:
            if default_v is None or type(clean_cand) is type(default_v):
                clear_computed_ownership_under(state, ptr)
                payload[key] = clean_cand
                record_pointer_ownership(state, ptr, clean_cand, "computed", stage, revision=revision)
                return True

    if not isinstance(prop_sch, dict) and candidates:
        val0 = sanitize_for_strict_json(candidates[0])
        clear_computed_ownership_under(state, ptr)
        payload[key] = val0
        record_pointer_ownership(state, ptr, val0, "computed", stage, revision=revision)
        return True
    return False


def _populate_contract_payload(
    spec: dict[str, Any],
    base_payload: dict[str, Any],
    state: dict[str, Any],
    output_dir: Path,
    clean_df_head: list[dict[str, Any]],
    sql_job_results: list[dict[str, Any]],
    audit_report: dict[str, Any],
    primary_decision: dict[str, Any],
    stat_summary: dict[str, Any],
    rendered_records: list[dict[str, Any]],
    overwrite_authored: bool = False,
) -> dict[str, Any]:
    """Rebuild all `computed` contract fields from fresh evidence while preserving `authored` leaves."""
    payload = copy.deepcopy(base_payload)
    prov = audit_report["provenance"]
    dups = audit_report["duplicates"]
    sql_str = prov.get("executed_sql") or f"Loaded file: {Path(prov['source_path']).name}"
    anomalies_list = audit_report.get("anomalies", [])
    anom_txt = "; ".join(f"{a['type']}: {a['handling_rule']}" for a in anomalies_list) or "No anomalies detected."
    finding_summary = _build_scientific_finding_summary(audit_report, primary_decision, rendered_records)
    underlying=stat_summary.get("source_population") or {}
    if underlying.get("table")=="source_cleaned_data.csv":
        finding_summary=(f"First figure uses {stat_summary['rows_cleaned']} analysis rows. "
                         f"The source relation has {underlying['rows_after_cleaning']} cleaned rows before the figure override. "
                         "Per-figure SQL and row locators: statistical_summary.json. " + finding_summary)

    stage_name = "viz_toolkit_figures_audited" if rendered_records else "viz_toolkit_stats_checkpoint"
    cur_rev = current_revision_token(state)

    group_counts_map: dict[str, int] = {}
    for cp in audit_report["columns"]:
        if cp["role"] == "categorical_group" and cp.get("category_counts"):
            group_counts_map = cp["category_counts"]
            break

    sources_obj = {
        "path": prov["source_path"],
        "sha256": prov["source_sha256"],
        "selected_table": prov.get("selected_table"),
        "referenced_tables": prov.get("referenced_tables", []),
        "row_grain": prov.get("row_grain"),
        "executed_sql": prov.get("executed_sql"),
        "rows_raw": audit_report["shape_raw"]["rows"],
        "rows_cleaned": audit_report["shape_cleaned"]["rows"],
    }
    query_results_obj = {
        "source_path": prov["source_path"],
        "selected_table": prov.get("selected_table"),
        "referenced_tables": prov.get("referenced_tables", []),
        "row_grain": prov.get("row_grain"),
        "executed_sql": sql_str,
        "sql_jobs": sql_job_results,
        "join_verification": prov.get("join_verification"),
        "companion_snapshot_verification": audit_report.get("companion_snapshot_verification", []),
        "variant_verification": audit_report.get("variant_verification"),
        "row_count": audit_report["shape_cleaned"]["rows"],
        "row_count_raw": audit_report["shape_raw"]["rows"],
        "row_count_cleaned": audit_report["shape_cleaned"]["rows"],
        "group_counts": group_counts_map,
        "duplicate_count": dups["excess_duplicate_rows_excluding_id"],
        "excess_duplicate_rows": dups["excess_duplicate_rows_excluding_id"],
        "participating_duplicate_rows": dups["total_rows_in_duplicate_clusters_excluding_id"],
        "duplicate_cluster_count": dups["duplicate_cluster_count"],
        "rows_dropped": dups["rows_dropped"],
        "fanout_detected": bool((prov.get("join_verification") or {}).get("fanout_detected", False)),
        "columns": [
            {"name": c["name"], "role": c["role"], "unit": c["unit"] or "unit_unspecified", "n_valid": c["n_valid"], "n_missing": c["n_missing"]}
            for c in audit_report["columns"]
        ],
        "sample_rows": clean_df_head,
    }
    cleaning_obj = {
        "dedup_policy": audit_report["dedup_policy"],
        "duplicates": dups,
        "cleaning_change_ledger": audit_report.get("cleaning_change_ledger"),
        "anomalies": anomalies_list,
        "cleaned_data_csv": str(output_dir / "cleaned_data.csv"),
    }

    fig_list: list[dict[str, Any]] = []
    fig_paths_flat: list[str] = []
    captions_combined: list[str] = []
    repro_code = ""
    repro_path = ""
    png_path = ""
    all_audits_passed: bool | None = None

    if rendered_records:
        all_audits_passed = all(bool(r["audit"]["passed"]) for r in rendered_records)
        first_exp = rendered_records[0]["manifest"]["exported_files"]
        repro_path = first_exp["reproduce_script"]
        png_path = first_exp["png"]
        repro_code = Path(repro_path).read_text(encoding="utf-8") if Path(repro_path).is_file() else ""
        for rec in rendered_records:
            man = rec["manifest"]
            exp = man["exported_files"]
            cap_p = Path(exp["caption_markdown"])
            if cap_p.is_file():
                captions_combined.append(cap_p.read_text(encoding="utf-8"))
            for fmt, key_f in (("pdf", "pdf"), ("svg", "svg"), ("png", "png")):
                fig_paths_flat.append(exp[key_f])
                item_meta: dict[str, Any] = {
                    "figure_stem": rec["figure_stem"],
                    "format": fmt,
                    "path": exp[key_f],
                    "rel_path": Path(exp[key_f]).name,
                    "width_mm": man["target_width_mm"],
                }
                if fmt == "png":
                    item_meta["dpi"] = man["target_dpi"]
                fig_list.append(item_meta)

    caption_text = "\n\n---\n\n".join(captions_combined)

    # Rich semantic pool of genuine measured scalars (including legitimate 0 and False!)
    total_missing = sum(int(c["n_missing"]) for c in audit_report["columns"])
    fanout_bool = bool((prov.get("join_verification") or {}).get("fanout_detected", False))
    semantic_pool: dict[str, Any] = {
        "sql": sql_str,
        "sql_query": sql_str,
        "executed_sql": sql_str,
        "row_count": audit_report["shape_cleaned"]["rows"],
        "n_rows": audit_report["shape_cleaned"]["rows"],
        "row_count_raw": audit_report["shape_raw"]["rows"],
        "rows_raw": audit_report["shape_raw"]["rows"],
        "row_count_cleaned": audit_report["shape_cleaned"]["rows"],
        "rows_cleaned": audit_report["shape_cleaned"]["rows"],
        "group_counts": group_counts_map,
        "duplicate_count": dups["excess_duplicate_rows_excluding_id"],
        "excess_duplicate_rows": dups["excess_duplicate_rows_excluding_id"],
        "participating_duplicate_rows": dups["total_rows_in_duplicate_clusters_excluding_id"],
        "duplicate_cluster_count": dups["duplicate_cluster_count"],
        "duplicates_dropped": dups["rows_dropped"],
        "rows_dropped": dups["rows_dropped"],
        "missing_count": total_missing,
        "missing_cell_count": total_missing,
        "has_missing_values": bool(total_missing > 0),
        "fanout_detected": fanout_bool,
        "has_join_fanout": fanout_bool,
        "multiset_exact_match": bool(
            all(c.get("multiset_exact_match", False) for c in audit_report.get("companion_snapshot_verification", []))
        ) if audit_report.get("companion_snapshot_verification") else False,
        "sample_rows": clean_df_head,
        "columns": query_results_obj["columns"],
    }
    if all_audits_passed is not None:
        semantic_pool.update({
            "passed": all_audits_passed,
            "audit_passed": all_audits_passed,
            "figure_audit_passed": all_audits_passed,
            "quality_passed": all_audits_passed,
            "verified": all_audits_passed,
            "is_reproducible": all_audits_passed,
        })

    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
        record_pointer_ownership(state, "/case_id", spec["case_id"], "contract_constant", stage_name, revision=cur_rev)

    _assign_computed_with_ownership(
        payload, "sources", spec, state,
        [[sources_obj], [prov["source_path"]], sources_obj, prov["source_path"]],
        semantic_pool, stage_name, cur_rev, overwrite_authored=overwrite_authored,
    )
    unc_objs = [{"issue_type": a["type"], "detail": a["handling_rule"]} for a in anomalies_list]
    unc_strs = [f"{a['type']}: {a['handling_rule']}" for a in anomalies_list]
    _assign_computed_with_ownership(
        payload, "uncertainty", spec, state,
        [unc_objs, unc_strs, {"items": unc_objs}, "; ".join(unc_strs) or "No unresolved statistical uncertainty."],
        semantic_pool, stage_name, cur_rev, overwrite_authored=overwrite_authored,
    )

    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    for k in list(spec["initial_fields"].keys()):
        if k in meta_keys:
            continue
        kl = k.lower()

        if kl in ("sql", "sql_query", "executed_sql", "database_query", "sql_queries"):
            _assign_computed_with_ownership(
                payload, k, spec, state, [[j["sql"] for j in sql_job_results] or [sql_str], sql_str, {"sql": sql_str}],
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )
        elif kl in ("query_results", "query_result", "sql_results", "table_summary", "data_preview"):
            _assign_computed_with_ownership(
                payload, k, spec, state,
                [query_results_obj, clean_df_head, json.dumps(query_results_obj, ensure_ascii=False)],
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )
        elif kl in ("data_cleaning", "cleaning_rules", "cleaning_summary", "preprocessing", "data_quality"):
            _assign_computed_with_ownership(
                payload, k, spec, state, [cleaning_obj, anomalies_list, anom_txt],
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )
        elif kl in ("summary", "conclusion", "conclusions", "overview", "main_finding", "main_findings", "executive_summary", "answer", "answers"):
            _assign_computed_with_ownership(
                payload, k, spec, state,
                [finding_summary, {"summary": finding_summary, "statistics": stat_summary}, [finding_summary]],
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )
        elif kl in ("figure_caption", "caption", "captions", "plot_caption", "legend", "图注"):
            if caption_text:
                first_cap_path = rendered_records[0]["manifest"]["exported_files"]["caption_markdown"]
                _assign_computed_with_ownership(
                    payload, k, spec, state,
                    [caption_text, [Path(r["manifest"]["exported_files"]["caption_markdown"]).read_text(encoding="utf-8") for r in rendered_records], {"markdown": caption_text, "path": first_cap_path}],
                    semantic_pool, stage_name, cur_rev, overwrite_authored,
                )
        elif kl in ("reproducible_code", "plotting_code", "code", "script", "reproducible_code_path", "script_path", "code_path"):
            if repro_path:
                all_scripts = [r["manifest"]["exported_files"]["reproduce_script"] for r in rendered_records]
                cands = [repro_path, all_scripts, repro_code, {"path": repro_path, "code": repro_code}] if "path" in kl else [repro_code, repro_path, {"path": repro_path, "code": repro_code}, all_scripts]
                _assign_computed_with_ownership(
                    payload, k, spec, state, cands,
                    semantic_pool, stage_name, cur_rev, overwrite_authored,
                )
        elif kl in ("chart_selection", "chart_type", "chart_recommendation", "recommendation", "encoding", "encoding_spec", "selection_rationale"):
            all_decs = [r["decision"] for r in rendered_records] if rendered_records else [primary_decision]
            cands_cs = (
                [primary_decision["recommended_chart"], [d["recommended_chart"] for d in all_decs], primary_decision]
                if kl == "chart_type"
                else [primary_decision, all_decs, f"{primary_decision['recommended_chart']}: {primary_decision['selection_rationale']}"]
            )
            _assign_computed_with_ownership(
                payload, k, spec, state, cands_cs,
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )
        elif kl in ("figures", "figure", "figure_paths", "plot_paths", "charts", "chart_files", "artifacts", "deliverables"):
            if fig_list:
                first_exp = rendered_records[0]["manifest"]["exported_files"]
                _assign_computed_with_ownership(
                    payload, k, spec, state,
                    [
                        fig_list,
                        fig_paths_flat,
                        {"pdf": first_exp["pdf"], "svg": first_exp["svg"], "png": first_exp["png"], "caption": first_exp["caption_markdown"], "script": repro_path},
                        png_path,
                    ],
                    semantic_pool, stage_name, cur_rev, overwrite_authored,
                )
        elif kl in ("quality_audit", "figure_audit", "audit", "verification", "quality_check", "reproducibility_evidence"):
            if rendered_records:
                primary_aud = rendered_records[0]["audit"]
                all_auds = {r["figure_stem"]: r["audit"] for r in rendered_records}
                ev_obj = {
                    "passed": all_audits_passed,
                    "figure_audit": primary_aud,
                    "all_figure_audits": all_auds,
                    "source_provenance": sources_obj,
                    "reproducible_script": repro_path,
                    "cleaned_data_csv": str(output_dir / "cleaned_data.csv"),
                }
                _assign_computed_with_ownership(
                    payload, k, spec, state,
                    [ev_obj, primary_aud, [r["audit"] for r in rendered_records], f"passed={all_audits_passed}"],
                    semantic_pool, stage_name, cur_rev, overwrite_authored,
                )
        elif kl in ("anomalies", "anomalies_and_limits", "anomaly_report", "exceptions", "limitations", "missing_and_outliers"):
            _assign_computed_with_ownership(
                payload, k, spec, state, [anomalies_list, {"anomalies": anomalies_list}, anom_txt],
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )
        elif kl in ("statistical_results", "statistics", "analysis_results", "results", "result", "metrics", "findings"):
            _assign_computed_with_ownership(
                payload, k, spec, state, [stat_summary, [stat_summary], finding_summary],
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )
        elif kl in semantic_pool:
            _assign_computed_with_ownership(
                payload, k, spec, state, [semantic_pool[kl]],
                semantic_pool, stage_name, cur_rev, overwrite_authored,
            )

    if can_write_key("status", spec):
        payload["status"] = choose_status("partial", spec.get("status_enum"))
        record_pointer_ownership(state, "/status", payload["status"], "computed", stage_name, revision=cur_rev)

    append_schema_safe_list_item(
        payload,
        "change_records",
        spec,
        {"timestamp": utc_now_iso(), "stage": stage_name, "detail": finding_summary[:360]},
        f"{utc_now_iso()} [{stage_name}] {finding_summary[:220]}",
    )
    return payload


def inspect_and_prepare_plan(
    case_path: Path,
    work_dir: Path,
    output_dir: Path,
    default_preset: str = "double_col",
    default_dedup_policy: str = "preserve_and_flag",
) -> dict[str, Any]:
    """Step 1 (`inspect`): `<20 ms` checkpoint + SQLite/snapshot discovery + editable `/app/work/analysis_plan.json`."""
    t0 = time.perf_counter()
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    spec = inspect_case_contract(case_path if case_path.is_file() else None)
    init_checkpoint(spec, output_dir / "result.json", work_dir=work_dir, preserve_existing=True)

    assets = discover_case_assets(case_path if case_path.is_file() else None)
    atomic_write_json(work_dir / "discovered_assets.json", assets)

    chosen_data, dict_files, cross_note = _select_primary_data_source(assets)
    prompt_text = _extract_case_prompt(spec["case_data"], spec["task_md"])
    audit_rep: dict[str, Any] | None = None
    if chosen_data and chosen_data.is_file():
        try:
            from data_profiler import load_scientific_dataset, profile_and_clean_dataframe

            raw_df, prov = load_scientific_dataset(chosen_data, dict_paths=dict_files)
            _, audit_rep = profile_and_clean_dataframe(raw_df, prov, dedup_policy=default_dedup_policy)
        except Exception:
            audit_rep = None

    from chart_recommender import build_analysis_plan

    plan_path = work_dir / "analysis_plan.json"
    plan = build_analysis_plan(
        case_spec=spec,
        chosen_data=chosen_data,
        dict_files=dict_files,
        cross_note=cross_note,
        audit_report=audit_rep,
        prompt_text=prompt_text,
        default_preset=default_preset,
        default_dedup_policy=default_dedup_policy,
    )
    atomic_write_json(plan_path, plan)

    state = load_generation_state(work_dir, output_dir, spec["case_id"])
    state["planned_figure_stems"] = [str(j.get("figure_stem") or "figure_main") for j in plan.get("figure_jobs", [])]
    state["revision_context"]["plan_digest"] = sha256_json(plan)[:16]
    if plan["source"].get("sha256"):
        state["revision_context"]["source_sha256"] = plan["source"]["sha256"]
    save_generation_state(work_dir, output_dir, state)

    return {
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "validator_backend": spec["validator_backend"],
        "required_keys": spec["required_keys"],
        "allows_extra_top_keys": spec["allows_extra_top_keys"],
        "contract_conflicts": spec["contract_conflicts"],
        "field_descriptions": spec["field_descriptions"],
        "sqlite_databases": assets["sqlite_databases"],
        "tabular_files": assets["tabular_files"],
        "documentation_and_dictionaries": assets["documentation_and_dictionaries"],
        "corrupt_or_unreadable_files": assets["corrupt_or_unreadable_files"],
        "analysis_plan_path": str(plan_path),
        "planned_figure_jobs": [
            {"job_id": j["job_id"], "figure_stem": j["figure_stem"], "intent": j["intent"], "chart_type": j["chart_type"]}
            for j in plan.get("figure_jobs", [])
        ],
        "inspect_elapsed_seconds": round(time.perf_counter() - t0, 3),
    }


def execute_end_to_end(
    case_path: Path,
    work_dir: Path,
    output_dir: Path,
    plan_path: Path | None = None,
    data_override: Path | None = None,
    table: str | None = None,
    sql: str | None = None,
    intent: str = "auto",
    chart_type: str | None = None,
    x: str | None = None,
    y: str | None = None,
    group: str | None = None,
    facets: list[str] | None = None,
    journal_preset: str = "double_col",
    dedup_policy: str = "preserve_and_flag",
    figure_stem: str | None = None,
    custom_title: str | None = None,
    overwrite_answers: bool = False,
    max_figure_jobs: int | None = None,
) -> dict[str, Any]:
    t_total0 = time.perf_counter()
    stage_timings: dict[str, float] = {}
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / "result.json"

    t_s = time.perf_counter()
    spec = inspect_case_contract(case_path if case_path.is_file() else None)
    base_payload = init_checkpoint(spec, result_path, work_dir=work_dir, preserve_existing=True)
    state = load_generation_state(work_dir, output_dir, spec["case_id"])
    stage_timings["checkpoint_init_sec"] = round(time.perf_counter() - t_s, 4)

    current_stage = "asset_and_plan_resolution"
    try:
        t_s = time.perf_counter()
        if data_override is not None and not data_override.is_file():
            raise FileNotFoundError(f"Explicit --data file does not exist: {data_override}")
        if plan_path is not None and not plan_path.is_file():
            raise FileNotFoundError(f"Explicit --plan file does not exist: {plan_path}")

        has_cli_job_override = any(
            v is not None for v in (data_override, table, sql, chart_type, x, y, group, facets, figure_stem, custom_title)
        ) or (intent != "auto") or (dedup_policy != "preserve_and_flag")

        cached_assets_path = work_dir / "discovered_assets.json"
        if cached_assets_path.is_file() and not data_override:
            assets = json.loads(cached_assets_path.read_text(encoding="utf-8"))
        else:
            assets = discover_case_assets(case_path if case_path.is_file() else None)
            atomic_write_json(cached_assets_path, assets)

        chosen_data, dict_files, cross_note = _select_primary_data_source(assets)

        loaded_plan: dict[str, Any] | None = None
        effective_plan_path = plan_path or (work_dir / "analysis_plan.json")
        if plan_path is not None:
            loaded_plan = json.loads(plan_path.read_text(encoding="utf-8"))
        elif effective_plan_path.is_file() and not has_cli_job_override:
            loaded_plan = json.loads(effective_plan_path.read_text(encoding="utf-8"))

        if loaded_plan and isinstance(loaded_plan.get("source"), dict):
            plan_src = loaded_plan["source"].get("path")
            if plan_src and data_override is None and Path(plan_src).is_file():
                chosen_data = Path(plan_src)
            if loaded_plan["source"].get("dictionary_files"):
                dict_files = [Path(p) for p in loaded_plan["source"]["dictionary_files"] if Path(p).is_file()]
            if loaded_plan.get("dedup_policy") and dedup_policy == "preserve_and_flag":
                dedup_policy = str(loaded_plan["dedup_policy"])
            if loaded_plan["source"].get("executed_sql") and sql is None and loaded_plan["source"].get("selected_table") == "custom_sql_query":
                sql = str(loaded_plan["source"]["executed_sql"])
            elif loaded_plan["source"].get("selected_table") and table is None and loaded_plan["source"].get("selected_table") != "custom_sql_query":
                table = str(loaded_plan["source"]["selected_table"])

        if data_override is not None:
            chosen_data = data_override
            cross_note["selected_origin"] = "explicit_cli_override"

        if not chosen_data or not chosen_data.is_file():
            err_msg = "No valid SQLite database or tabular dataset found in /input, case.json, or environment/resources.yaml."
            if can_write_key("status", spec):
                base_payload["status"] = choose_status("unverifiable", spec.get("status_enum"))
            append_schema_safe_list_item(
                base_payload, "uncertainty", spec,
                {"issue_type": "missing_input_data", "detail": err_msg},
                f"missing_input_data: {err_msg}",
            )
            atomic_write_json(result_path, base_payload)
            fin_err = finalize_result(
                case_path if case_path.is_file() else None, result_path, output_root=output_dir, work_dir=work_dir
            )
            return {
                "status": "missing_input_data",
                "reason_codes": ["MISSING_INPUT_DATA"] + fin_err.get("reason_codes", []),
                "artifacts_ready": False,
                "case_complete": False,
                "detail": err_msg,
                "contract_finalization": fin_err,
            }
        stage_timings["discovery_sec"] = round(time.perf_counter() - t_s, 4)

        # Stage 2: Data profiling, SQLite join check & high-precision multiset companion reconciliation
        current_stage = "data_profiling"
        t_s = time.perf_counter()
        from chart_recommender import build_analysis_plan, recommend_chart
        from data_profiler import (
            is_sqlite,
            load_scientific_dataset,
            profile_and_clean_dataframe_with_pre_dedup,
            reconcile_companion_snapshot,
        )
        from figure_auditor import run_full_figure_audit
        from pub_plotter import render_publication_figure, render_visual_contact_sheet, sidecar_paths_for_stem

        raw_df, prov = load_scientific_dataset(chosen_data, table=table, sql=sql, dict_paths=dict_files)
        clean_df, audit_report, pre_dedup_df = profile_and_clean_dataframe_with_pre_dedup(
            raw_df, prov, dedup_policy=dedup_policy
        )
        audit_report["source_selection_note"] = cross_note
        audit_report["runtime_versions"] = _runtime_versions()

        if is_sqlite(chosen_data) and cross_note.get("companion_snapshots"):
            companion_checks = []
            base_tbl = table or (prov.get("selected_table") if prov.get("selected_table") != "custom_sql_query" else None)
            for comp_str in cross_note["companion_snapshots"][:3]:
                cp = Path(comp_str)
                if cp.is_file():
                    try:
                        rec_snap = reconcile_companion_snapshot(chosen_data, base_tbl, cp)
                        companion_checks.append(rec_snap)
                        if not rec_snap.get("multiset_exact_match") and rec_snap.get("shared_column_count", 0) > 0:
                            audit_report["anomalies"].append({
                                "type": "sqlite_vs_snapshot_discrepancy",
                                "severity": "warning",
                                "reconciliation": rec_snap,
                                "handling_rule": (
                                    f"Primary SQLite table '{rec_snap.get('primary_table_checked')}' differs from companion snapshot "
                                    f"'{cp.name}' (rows_differing_in_db={rec_snap.get('rows_differing_in_db')}, "
                                    f"unmapped_primary_columns={rec_snap.get('unmapped_primary_columns')}); used SQLite as authoritative database source."
                                ),
                            })
                    except Exception as exc:
                        companion_checks.append({"snapshot_path": str(cp), "error": str(exc)})
            audit_report["companion_snapshot_verification"] = companion_checks

        clean_df.to_csv(output_dir / "cleaned_data.csv", index=False, encoding="utf-8")
        atomic_write_json(output_dir / "data_audit_report.json", audit_report)
        stage_timings["profiling_sec"] = round(time.perf_counter() - t_s, 4)

        # Stage 3: Finalize/load `analysis_plan.json`, execute SQL jobs, & write early stats checkpoint!
        current_stage = "planning_and_stats_checkpoint"
        t_s = time.perf_counter()
        prompt_text = _extract_case_prompt(spec["case_data"], spec["task_md"])
        if loaded_plan is None:
            loaded_plan = build_analysis_plan(
                case_spec=spec,
                chosen_data=chosen_data,
                dict_files=dict_files,
                cross_note=cross_note,
                audit_report=audit_report,
                prompt_text=prompt_text,
                default_preset=journal_preset,
                default_dedup_policy=dedup_policy,
                cli_overrides={
                    "intent": intent if intent != "auto" else None,
                    "chart_type": chart_type,
                    "x": x,
                    "y": y,
                    "group": group,
                    "facets": facets,
                    "journal_preset": journal_preset,
                    "dedup_policy": dedup_policy,
                    "figure_stem": figure_stem,
                    "custom_title": custom_title,
                    "sql": sql,
                },
            )
            atomic_write_json(work_dir / "analysis_plan.json", loaded_plan)

        sql_job_results = _execute_sql_jobs(chosen_data, loaded_plan.get("sql_jobs") or []) if is_sqlite(chosen_data) else []
        atomic_write_json(work_dir / "sql_evidence.json", {"jobs": sql_job_results})

        figure_jobs: list[dict[str, Any]] = list(loaded_plan.get("figure_jobs") or [])
        if not figure_jobs:
            figure_jobs = [{
                "job_id": "fig_primary",
                "figure_stem": figure_stem or "figure_main",
                "intent": intent,
                "chart_type": chart_type,
                "x": x,
                "y": y,
                "group": group,
                "facets": facets,
                "journal_preset": journal_preset,
                "custom_title": custom_title,
            }]

        planned_stems = [str(j.get("figure_stem") or "figure_main") for j in figure_jobs]
        state["planned_figure_stems"] = planned_stems
        state["revision_context"]["source_sha256"] = audit_report["provenance"]["source_sha256"]
        state["revision_context"]["sql_digest"] = sha256_json(audit_report["provenance"].get("executed_sql"))[:16]
        state["revision_context"]["plan_digest"] = sha256_json(loaded_plan)[:16]

        # Compute primary decision immediately for early checkpoint
        j0 = figure_jobs[0]
        # The first figure is the population described in the primary summary. Preserve
        # the original relation for later jobs, which may intentionally use another grain.
        source_population = clean_df, audit_report, pre_dedup_df
        scope_changed = bool(j0.get("sql_override") or
                             (j0.get("dedup_policy_override") or dedup_policy) != dedup_policy)
        if scope_changed:
            primary_raw, primary_prov = load_scientific_dataset(
                chosen_data, table=table, sql=j0.get("sql_override") or sql, dict_paths=dict_files)
            clean_df, audit_report, pre_dedup_df = profile_and_clean_dataframe_with_pre_dedup(
                primary_raw, primary_prov, dedup_policy=j0.get("dedup_policy_override") or dedup_policy)
            audit_report["runtime_versions"] = _runtime_versions()
            audit_report["source_selection_note"] = cross_note
            audit_report["scope"] = "first figure after job-specific query and duplicate policy"
            source_population[0].to_csv(output_dir / "source_cleaned_data.csv", index=False, encoding="utf-8")
            atomic_write_json(output_dir / "source_data_audit_report.json", source_population[1])
            clean_df.to_csv(output_dir / "cleaned_data.csv", index=False, encoding="utf-8")
            atomic_write_json(output_dir / "data_audit_report.json", audit_report)
        primary_decision = recommend_chart(
            clean_df,
            audit_report,
            intent=str(j0.get("intent") or "auto"),
            prompt_text=prompt_text,
            x=j0.get("x"),
            y=j0.get("y"),
            group=j0.get("group"),
            facets=j0.get("facets"),
            chart_type=j0.get("chart_type"),
            journal_preset=str(j0.get("journal_preset") or journal_preset),
            pre_dedup_df=pre_dedup_df,
        )
        atomic_write_json(output_dir / "chart_decision.json", primary_decision)

        clean_head = sanitize_for_strict_json(clean_df.head(5).to_dict(orient="records"))
        stat_summary: dict[str, Any] = {
            "runtime_versions": audit_report["runtime_versions"],
            "dataset_source": audit_report["provenance"]["source_path"],
            "source_sha256": audit_report["provenance"]["source_sha256"],
            "selected_table": audit_report["provenance"].get("selected_table"),
            "referenced_tables": audit_report["provenance"].get("referenced_tables", []),
            "row_grain": audit_report["provenance"].get("row_grain"),
            "executed_sql": audit_report["provenance"].get("executed_sql"),
            "sql_jobs": sql_job_results,
            "join_verification": audit_report["provenance"].get("join_verification"),
            "companion_snapshot_verification": audit_report.get("companion_snapshot_verification", []),
            "variant_verification": audit_report.get("variant_verification"),
            "rows_raw": audit_report["shape_raw"]["rows"],
            "rows_cleaned": audit_report["shape_cleaned"]["rows"],
            "duplicates": audit_report["duplicates"],
            "recommended_chart": primary_decision["recommended_chart"],
            "planned_figure_stems": planned_stems,
            "feature_group_effect_ranking": primary_decision.get("feature_group_effect_ranking", []),
            "grouped_feature_long_table": primary_decision.get("grouped_feature_long_table", []),
            "target_predictor_ranking": primary_decision.get("target_predictor_ranking", []),
            "multivariable_ols_diagnostics": primary_decision.get("multivariable_ols_diagnostics", {}),
            "figures_rendered": [],
            "panels": [],
            "anomalies": audit_report["anomalies"],
        }
        atomic_write_json(output_dir / "statistical_summary.json", stat_summary)

        # Early SQL + statistical checkpoint BEFORE figure rendering!
        mid_payload = _populate_contract_payload(
            spec=spec,
            base_payload=base_payload,
            state=state,
            output_dir=output_dir,
            clean_df_head=clean_head,
            sql_job_results=sql_job_results,
            audit_report=audit_report,
            primary_decision=primary_decision,
            stat_summary=stat_summary,
            rendered_records=[],
            overwrite_authored=overwrite_answers,
        )
        save_generation_state(work_dir, output_dir, state)
        atomic_write_json(result_path, mid_payload)
        base_payload = mid_payload
        stage_timings["stats_checkpoint_sec"] = round(time.perf_counter() - t_s, 4)

        # Stage 4 & 5: Multi-Figure Rendering + 7-Gate SVG Mark-Level Auditing + Digest Caching
        current_stage = "multi_figure_rendering_and_audit"
        t_s = time.perf_counter()
        rendered_records: list[dict[str, Any]] = []
        stat_summary["panel_row_index"]=[]
        stat_summary["analysis_populations"] = []
        stat_summary["source_population"] = {
            "rows_before_cleaning": source_population[1]["shape_raw"]["rows"],
            "rows_after_cleaning": len(source_population[0]),
            "table": "source_cleaned_data.csv" if scope_changed else "cleaned_data.csv",
            "summary_figure": planned_stems[0],
            "note": "The main summary follows the first plotted population. Each figure has its own row references."
        }
        cache_modules={mod.name:sha256_file(mod) for mod in SCRIPT_DIR.glob("*.py") if mod.name not in {"self_benchmark.py","package_audit.py"}}
        jobs_to_execute = figure_jobs[:max_figure_jobs] if (max_figure_jobs is not None and max_figure_jobs >= 0) else figure_jobs

        for idx_j, job in enumerate(jobs_to_execute):
            j_stem = str(job.get("figure_stem") or ("figure_main" if idx_j == 0 else f"figure_{idx_j + 1}"))
            j_sql = job.get("sql_override")
            j_dedup = job.get("dedup_policy_override") or dedup_policy

            if idx_j == 0:
                j_df, j_audit, j_pre_dedup = clean_df, audit_report, pre_dedup_df
            elif j_sql or j_dedup != dedup_policy:
                j_raw, j_prov = load_scientific_dataset(chosen_data, table=table, sql=j_sql or sql, dict_paths=dict_files)
                j_df, j_audit, j_pre_dedup = profile_and_clean_dataframe_with_pre_dedup(j_raw, j_prov, dedup_policy=j_dedup)
            else:
                j_df, j_audit, j_pre_dedup = source_population

            if idx_j == 0:
                j_decision = primary_decision
            else:
                j_decision = recommend_chart(
                    j_df,
                    j_audit,
                    intent=str(job.get("intent") or "auto"),
                    prompt_text=prompt_text,
                    x=job.get("x"),
                    y=job.get("y"),
                    group=job.get("group"),
                    facets=job.get("facets"),
                    chart_type=job.get("chart_type"),
                    journal_preset=str(job.get("journal_preset") or journal_preset),
                    pre_dedup_df=j_pre_dedup,
                )
                atomic_write_json(output_dir / f"{j_stem}_decision.json", j_decision)

            paths_j = sidecar_paths_for_stem(output_dir, j_stem)
            job_cache_token = sha256_json({
                "code":cache_modules,
                "required_features":job.get("required_features"),
                "src_sha": j_audit["provenance"]["source_sha256"],
                "sql": j_audit["provenance"].get("executed_sql"),
                "dedup": j_dedup,
                "decision": j_decision,
                "stem": j_stem,
                "title": job.get("custom_title"),
            })[:20]

            prev_reg = (state.get("deliverable_registry") or {}).get(j_stem)
            can_reuse_cached = bool(
                isinstance(prev_reg, dict)
                and prev_reg.get("job_cache_token") == job_cache_token
                and prev_reg.get("audit_passed")
                and all(Path(p).is_file() and Path(p).stat().st_size > 0 for p in (prev_reg.get("exported_files") or {}).values())
                and paths_j["manifest"].is_file()
                and sha256_file(paths_j["manifest"]) == prev_reg.get("manifest_sha256")
                and paths_j["audit_json"].is_file()
                and sha256_file(paths_j["audit_json"])==prev_reg.get("audit_sha256")
                and bool(prev_reg.get("export_digests_sha256"))
                and all(k in prev_reg["exported_files"] and
                        sha256_file(Path(prev_reg["exported_files"][k]))==digest
                        for k,digest in prev_reg["export_digests_sha256"].items())
            )

            if can_reuse_cached:
                j_manifest = json.loads(paths_j["manifest"].read_text(encoding="utf-8"))
                j_fig_audit = json.loads(paths_j["audit_json"].read_text(encoding="utf-8"))
            else:
                j_manifest = render_publication_figure(
                    j_df,
                    j_audit,
                    j_decision,
                    out_dir=output_dir,
                    figure_stem=j_stem,
                    custom_title=job.get("custom_title"),
                )
                j_fig_audit = run_full_figure_audit(
                    paths_j["manifest"],
                    data_override=chosen_data,
                    verify_reproduce=True,
                    plan_required_features=job.get("required_features") or j_decision.get("required_features"),
                )
                atomic_write_json(paths_j["audit_json"], j_fig_audit)

            table_name="cleaned_data.csv"
            if j_df is not clean_df:
                table_name=f"{j_stem}_analysis_rows.csv"
                j_df.to_csv(output_dir / table_name,index=False,encoding="utf-8")
            stat_summary["analysis_populations"].append({
                "figure":j_stem,"table":table_name,"table_sha256":sha256_file(output_dir / table_name),
                "rows_before_cleaning":j_audit["shape_raw"]["rows"], "rows_after_cleaning":len(j_df),
                "dedup_policy":j_dedup, "sql":j_audit["provenance"].get("executed_sql"),
                "decision": "chart_decision.json" if idx_j == 0 else j_stem + "_decision.json",
            })
            rows_index=_panel_index(j_df,j_manifest,table_name)
            stat_summary["panel_row_index"].extend(rows_index)
            man_sha = sha256_file(paths_j["manifest"])
            state.setdefault("deliverable_registry", {})[j_stem] = {
                "figure_stem": j_stem,
                "recommended_chart": j_decision["recommended_chart"],
                "job_cache_token": job_cache_token,
                "exported_files": j_manifest["exported_files"],
                "audit_json": str(paths_j["audit_json"]),
                "manifest_sha256": man_sha,
                "audit_sha256":sha256_file(paths_j["audit_json"]),
                "export_digests_sha256": j_manifest.get("export_digests_sha256", {}),
                "audit_passed": bool(j_fig_audit["passed"]),
                "failed_gates": j_fig_audit.get("failed_gates", []),
            }
            state["revision_context"].setdefault("figure_manifest_digests", {})[j_stem] = man_sha

            rendered_records.append({
                "figure_stem": j_stem,
                "decision": j_decision,
                "manifest": j_manifest,
                "population_n":len(j_df),
                "audit": j_fig_audit,
            })

            # Incrementally persist statistical_summary.json & generation_state after EACH completed figure!
            stat_summary["panels"] = [
                dict(p, figure_stem=r["figure_stem"])
                for r in rendered_records
                for p in r["manifest"].get("panels", [])
            ]
            stat_summary["figures_rendered"] = [
                {
                    "figure_stem": r["figure_stem"],
                    "recommended_chart": r["manifest"]["recommended_chart"],
                    "exported_files": r["manifest"]["exported_files"],
                    "audit_passed": r["audit"]["passed"],
                }
                for r in rendered_records
            ]
            atomic_write_json(output_dir / "statistical_summary.json", stat_summary)
            save_generation_state(work_dir, output_dir, state)

        contact_sheet_info = render_visual_contact_sheet(
            [Path(r["manifest"]["exported_files"]["png"]) for r in rendered_records],
            work_dir / "visual_contact_sheet.png",
        )
        stage_timings["rendering_and_audit_sec"] = round(time.perf_counter() - t_s, 4)

        # Stage 6: Rebuild `computed` contract payload with complete panel & figure evidence + unified finalize gate!
        current_stage = "contract_finalization"
        t_s = time.perf_counter()
        populated = _populate_contract_payload(
            spec=spec,
            base_payload=base_payload,
            state=state,
            output_dir=output_dir,
            clean_df_head=clean_head,
            sql_job_results=sql_job_results,
            audit_report=audit_report,
            primary_decision=primary_decision,
            stat_summary=stat_summary,
            rendered_records=rendered_records,
            overwrite_authored=overwrite_answers,
        )
        save_generation_state(work_dir, output_dir, state)
        atomic_write_json(result_path, populated)

        fin_info = finalize_result(
            case_path if case_path.is_file() else None,
            result_path,
            patch_path=(work_dir / "agent_patch.json") if (work_dir / "agent_patch.json").is_file() else None,
            output_root=output_dir,
            work_dir=work_dir,
        )
        stage_timings["finalize_sec"] = round(time.perf_counter() - t_s, 4)
        stage_timings["total_sec"] = round(time.perf_counter() - t_total0, 4)

        evidence_index = {
            "case_id": spec["case_id"],
            "analysis_plan": str(work_dir / "analysis_plan.json"),
            "visual_contact_sheet": contact_sheet_info.get("contact_sheet_path"),
            "sql_evidence": str(work_dir / "sql_evidence.json"),
            "data_audit_report": str(output_dir / "data_audit_report.json"),
            "statistical_summary": str(output_dir / "statistical_summary.json"),
            "figures": [
                {
                    "stem": r["figure_stem"],
                    "chart": r["manifest"]["recommended_chart"],
                    "png": r["manifest"]["exported_files"]["png"],
                    "caption": r["manifest"]["exported_files"]["caption_markdown"],
                    "manifest": r["manifest"]["exported_files"]["manifest"],
                    "audit_passed": r["audit"]["passed"],
                    "failed_gates": r["audit"]["failed_gates"],
                }
                for r in rendered_records
            ],
            "unresolved_pointer_details": fin_info.get("unresolved_pointer_details", []),
            "reason_codes": fin_info.get("reason_codes", []),
        }
        atomic_write_json(work_dir / "evidence_index.json", evidence_index)

        all_planned_rendered = len(rendered_records) == len(figure_jobs)
        artifacts_ready = bool(all_planned_rendered and rendered_records and all(r["audit"]["passed"] for r in rendered_records))
        case_complete = bool(fin_info["case_complete"])
        primary_rec = rendered_records[0] if rendered_records else None

        return {
            "status": "completed" if case_complete else "partial",
            "reason_codes": fin_info.get("reason_codes", []),
            "artifacts_ready": artifacts_ready,
            "case_complete": case_complete,
            "case_id": spec["case_id"],
            "primary_data_source": str(chosen_data),
            "selected_table": audit_report["provenance"].get("selected_table"),
            "row_grain": audit_report["provenance"].get("row_grain"),
            "executed_sql": audit_report["provenance"].get("executed_sql"),
            "recommended_chart": primary_rec["manifest"]["recommended_chart"] if primary_rec else primary_decision["recommended_chart"],
            "exported_files": primary_rec["manifest"]["exported_files"] if primary_rec else {},
            "all_rendered_figures": [
                {
                    "figure_stem": r["figure_stem"],
                    "recommended_chart": r["manifest"]["recommended_chart"],
                    "exported_files": r["manifest"]["exported_files"],
                    "figure_audit_passed": r["audit"]["passed"],
                    "failed_audit_gates": r["audit"]["failed_gates"],
                }
                for r in rendered_records
            ],
            "visual_contact_sheet": contact_sheet_info.get("contact_sheet_path"),
            "evidence_index": str(work_dir / "evidence_index.json"),
            "figure_audit_passed": artifacts_ready,
            "failed_audit_gates": [g for r in rendered_records for g in r["audit"]["failed_gates"]],
            "agent_review_required_fields": fin_info["unresolved_required_fields"],
            "unresolved_pointer_details": fin_info.get("unresolved_pointer_details", []),
            "stage_timings": stage_timings,
            "contract_finalization": fin_info,
        }

    except Exception as exc:
        if can_write_key("status", spec):
            base_payload["status"] = choose_status("failed", spec.get("status_enum"))
        append_schema_safe_list_item(
            base_payload, "uncertainty", spec,
            {"issue_type": "pipeline_stage_error", "stage": current_stage, "detail": f"{type(exc).__name__}: {exc}"},
            f"pipeline_stage_error@{current_stage}: {type(exc).__name__}: {exc}",
        )
        atomic_write_json(result_path, base_payload)
        fin_err = finalize_result(
            case_path if case_path.is_file() else None, result_path, output_root=output_dir, work_dir=work_dir
        )
        return {
            "status": "failed",
            "reason_codes": ["PIPELINE_STAGE_EXCEPTION"] + fin_err.get("reason_codes", []),
            "artifacts_ready": False,
            "case_complete": False,
            "failed_stage": current_stage,
            "error": f"{type(exc).__name__}: {exc}",
            "contract_finalization": fin_err,
        }


def main() -> int:
    ap = argparse.ArgumentParser(description="Scientific Data Visualization Unified Toolkit v5")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="Initialize checkpoint, discover SQLite/snapshots, and emit /app/work/analysis_plan.json")
    p_ins.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_ins.add_argument("--work", type=Path, default=Path("/app/work"))
    p_ins.add_argument("--output", type=Path, default=Path("/app/output"))
    p_ins.add_argument("--journal-preset", choices=["single_col", "one_half_col", "double_col"], default="double_col")
    p_ins.add_argument("--dedup-policy", choices=["preserve_and_flag", "drop_exact", "drop_feature_duplicates"], default="preserve_and_flag")

    p_run = sub.add_parser("run", help="Execute planned multi-figure visualization, 7-gate SVG mark audit & unified completion gate")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))
    p_run.add_argument("--plan", type=Path, default=None, help="Optional path to editable analysis_plan.json")
    p_run.add_argument("--data", type=Path, default=None)
    p_run.add_argument("--table", type=str, default=None)
    p_run.add_argument("--sql", type=str, default=None)
    p_run.add_argument("--intent", choices=["auto", "comparison", "distribution", "correlation", "trend", "multivariate"], default="auto")
    p_run.add_argument("--chart-type", type=str, default=None)
    p_run.add_argument("--x", type=str, default=None)
    p_run.add_argument("--y", type=str, default=None)
    p_run.add_argument("--group", type=str, default=None)
    p_run.add_argument("--facets", type=str, default=None)
    p_run.add_argument("--figure-stem", type=str, default=None)
    p_run.add_argument("--title", type=str, default=None)
    p_run.add_argument("--journal-preset", choices=["single_col", "one_half_col", "double_col"], default="double_col")
    p_run.add_argument(
        "--dedup-policy",
        choices=["preserve_and_flag", "drop_exact", "drop_feature_duplicates"],
        default="preserve_and_flag",
    )
    p_run.add_argument("--overwrite-answers", action="store_true")
    p_run.add_argument("--max-figure-jobs", type=int, default=None)

    p_rec = sub.add_parser("recommend", help="Run chart selection & anti-pattern gatekeeper on a dataset")
    p_rec.add_argument("--data", type=Path, required=True)
    p_rec.add_argument("--table", type=str, default=None)
    p_rec.add_argument("--sql", type=str, default=None)
    p_rec.add_argument("--intent", default="auto")
    p_rec.add_argument("--prompt", default="")
    p_rec.add_argument("--out", type=Path, required=True)

    p_plt = sub.add_parser("plot", help="Render publication figure, caption, standalone script & register in workspace")
    p_plt.add_argument("--data", type=Path, required=True)
    p_plt.add_argument("--table", type=str, default=None)
    p_plt.add_argument("--sql", type=str, default=None)
    p_plt.add_argument("--dict-file", type=Path, action="append", default=[])
    p_plt.add_argument("--dedup-policy", choices=["preserve_and_flag", "drop_exact", "drop_feature_duplicates"], default="preserve_and_flag")
    p_plt.add_argument("--decision", type=Path, default=None)
    p_plt.add_argument("--chart-type", type=str, default=None)
    p_plt.add_argument("--x", type=str, default=None)
    p_plt.add_argument("--y", type=str, default=None)
    p_plt.add_argument("--group", type=str, default=None)
    p_plt.add_argument("--facets", type=str, default=None)
    p_plt.add_argument("--journal-preset", choices=["single_col", "one_half_col", "double_col"], default="double_col")
    p_plt.add_argument("--figure-stem", default="figure_main")
    p_plt.add_argument("--title", default=None)
    p_plt.add_argument("--out-dir", type=Path, required=True)
    p_plt.add_argument("--work", type=Path, default=None)
    p_plt.add_argument("--case", type=Path, default=Path("/input/case.json"))

    p_aud = sub.add_parser("audit", help="Run 7-gate post-render SVG mark-fidelity, layout & physical dimension audit")
    p_aud.add_argument("--manifest", type=Path, required=True)
    p_aud.add_argument("--data", type=Path, default=None)
    p_aud.add_argument("--out", type=Path, default=None)

    sub.add_parser("self-check", help="Check runtime Python scientific stack, JSON Schema validator, and font configuration")

    args = ap.parse_args()

    if args.cmd == "inspect":
        inv = inspect_and_prepare_plan(
            case_path=args.case,
            work_dir=args.work,
            output_dir=args.output,
            default_preset=args.journal_preset,
            default_dedup_policy=args.dedup_policy,
        )
        print(json.dumps(sanitize_for_strict_json(inv), ensure_ascii=False, indent=2, allow_nan=False))
        return 0

    if args.cmd == "self-check":
        from contract_guard import schema_validator_backend
        from pub_plotter import configure_publication_fonts

        f_info, _ = configure_publication_fonts("double_col")
        optional_deps = {}
        for mod_name in ("yaml", "pyarrow", "jsonschema"):
            try:
                __import__(mod_name)
                optional_deps[mod_name] = True
            except ImportError:
                optional_deps[mod_name] = False
        print(json.dumps({
            "status": "ok",
            "versions": _runtime_versions(),
            "schema_validator_backend": schema_validator_backend(),
            "optional_dependencies": optional_deps,
            "font_discovery": f_info,
        }, ensure_ascii=False, indent=2, allow_nan=False))
        return 0

    if args.cmd == "run":
        facet_list = [s.strip() for s in args.facets.split(",") if s.strip()] if args.facets else None
        summary = execute_end_to_end(
            case_path=args.case,
            work_dir=args.work,
            output_dir=args.output,
            plan_path=args.plan,
            data_override=args.data,
            table=args.table,
            sql=args.sql,
            intent=args.intent,
            chart_type=args.chart_type,
            x=args.x,
            y=args.y,
            group=args.group,
            facets=facet_list,
            journal_preset=args.journal_preset,
            dedup_policy=args.dedup_policy,
            figure_stem=args.figure_stem,
            custom_title=args.title,
            overwrite_answers=args.overwrite_answers,
            max_figure_jobs=args.max_figure_jobs,
        )
        print(json.dumps(sanitize_for_strict_json(summary), ensure_ascii=False, indent=2, allow_nan=False))
        if summary.get("case_complete"):
            return 0
        if summary.get("artifacts_ready") and summary.get("reason_codes") == ["REQUIRED_POINTERS_UNRESOLVED"]:
            return 2
        return 1

    if args.cmd == "recommend":
        from chart_recommender import recommend_chart
        from data_profiler import load_scientific_dataset, profile_and_clean_dataframe_with_pre_dedup

        raw_df, prov = load_scientific_dataset(args.data, table=args.table, sql=args.sql)
        clean_df, audit_rep, pre_dedup_df = profile_and_clean_dataframe_with_pre_dedup(raw_df, prov)
        dec = recommend_chart(clean_df, audit_rep, intent=args.intent, prompt_text=args.prompt, pre_dedup_df=pre_dedup_df)
        atomic_write_json(args.out, dec)
        print(json.dumps(sanitize_for_strict_json(dec), ensure_ascii=False, indent=2, allow_nan=False))
        return 0

    if args.cmd == "plot":
        # CRITICAL FIX: Never silently fall back to `auto` when an explicit `--decision` file is missing!
        if args.decision is not None and not args.decision.is_file():
            print(json.dumps({
                "status": "error",
                "reason_code": "DECISION_FILE_NOT_FOUND",
                "detail": f"Explicitly requested --decision file does not exist: {args.decision}",
            }, ensure_ascii=False), file=sys.stderr)
            return 1

        from chart_recommender import recommend_chart
        from data_profiler import load_scientific_dataset, profile_and_clean_dataframe_with_pre_dedup
        from figure_auditor import run_full_figure_audit
        from pub_plotter import render_publication_figure, sidecar_paths_for_stem

        raw_df, prov = load_scientific_dataset(args.data, table=args.table, sql=args.sql, dict_paths=args.dict_file)
        clean_df, audit_rep, pre_dedup_df = profile_and_clean_dataframe_with_pre_dedup(
            raw_df, prov, dedup_policy=args.dedup_policy
        )
        if args.decision is not None:
            dec = json.loads(args.decision.read_text(encoding="utf-8"))
        else:
            facet_list = [s.strip() for s in args.facets.split(",") if s.strip()] if args.facets else None
            dec = recommend_chart(
                clean_df, audit_rep, x=args.x, y=args.y, group=args.group,
                facets=facet_list, chart_type=args.chart_type, journal_preset=args.journal_preset,
                pre_dedup_df=pre_dedup_df,
            )
        man = render_publication_figure(
            clean_df, audit_rep, dec, out_dir=args.out_dir, figure_stem=args.figure_stem, custom_title=args.title
        )
        paths_p = sidecar_paths_for_stem(args.out_dir, args.figure_stem)
        fig_aud = run_full_figure_audit(paths_p["manifest"], data_override=args.data, verify_reproduce=True)
        atomic_write_json(paths_p["audit_json"], fig_aud)

        if args.work is not None or args.case.is_file():
            spec_p = inspect_case_contract(args.case if args.case.is_file() else None)
            st_p = load_generation_state(args.work, args.out_dir, spec_p["case_id"])
            st_p.setdefault("deliverable_registry", {})[args.figure_stem] = {
                "figure_stem": args.figure_stem,
                "recommended_chart": dec["recommended_chart"],
                "exported_files": man["exported_files"],
                "audit_json": str(paths_p["audit_json"]),
                "manifest_sha256": sha256_file(paths_p["manifest"]),
                "export_digests_sha256": man.get("export_digests_sha256", {}),
                "audit_passed": bool(fig_aud["passed"]),
                "failed_gates": fig_aud.get("failed_gates", []),
            }
            save_generation_state(args.work, args.out_dir, st_p)

        print(json.dumps({
            "status": "rendered_and_audited" if fig_aud["passed"] else "audit_failed",
            "figure_stem": args.figure_stem,
            "figure_audit_passed": fig_aud["passed"],
            "failed_gates": fig_aud["failed_gates"],
            "exported_files": man["exported_files"],
        }, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if fig_aud["passed"] else 1

    if args.cmd == "audit":
        from figure_auditor import run_full_figure_audit

        res = run_full_figure_audit(args.manifest, data_override=args.data, verify_reproduce=True)
        if args.out:
            atomic_write_json(args.out, res)
        print(json.dumps(res, ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if res["passed"] else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
