#!/usr/bin/env python3
"""Unified CLI Orchestrator for `paper-to-academic-slides` (`ppt-c7b80f0d`, v3.0).

Key v3.0 guarantees (100% Python 3.10+ compatible):
1. Immediate Checkpoint & Python 3.10/3.11 Compatibility Gate:
   - Writes `result.json` checkpoint BEFORE argument/spec validation or heavy imports.
   - `self-check` imports every runtime module (`contract_guard`, `paper_extractor`,
     `template_and_deck_builder`, `render_and_audit`), runs a Python 3.10 f-string tokenizer scan
     across all `scripts/*.py`, and reports interpreter + runtime tool status.
2. Fingerprinted Discovery/Extraction/Inspection Caching & Create-Once Drafts:
   - Supports `/app/work/discovery_override.json`, caches extraction on `(files, sha256s, dpi, ocr)`,
     caches PPTX profiles on `(path, sha256)`, emits compact `task_summary.json`, exposes
     `query-evidence`, and keeps `draft_deck_spec.json` create-once so edits are never overwritten.
3. Unified Pre-Build Plan Validation & Coherent Staged Generations:
   - Validates `deck_spec.json` via `load_and_validate_deck_spec` BEFORE mutating `/app/output/`.
   - Stages each build in `/app/work/staging/gen_<NNN>/`, verifies saved PPTX package integrity on
     reopen, isolates prior-generation previews during early editable publication, and binds every
     preview PNG/PDF and `result.json` record to the same `generation_id`.
4. Honest Typed Canonical Contract Projection & Protected Pipeline Facts:
   - Eliminates substring-collision guesses (`deck_title`, `starting_deck_adapted_from`, `task_mode`,
     duration-from-slide-count, `"false" -> True`, invented `True`/`"N/A"`).
   - Never places diagnostic `geometry_preview_<stem>.pdf` into a native-only PDF field and never
     reports `success` when native Office rendering is unavailable or failed.
   - Preserves custom agent prose in `persistent_prose_patch.json` across rebuilds while protecting
     `/case_id`, `/status`, renderer provenance, and verified artifact paths.
"""
from __future__ import annotations

import argparse
import ast
import copy
import hashlib
import io
import json
import shutil
import sys
import tokenize
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_guard import (
    SUCCESS_STATUS_TOKENS,
    _effective_object_view,
    _escape_json_pointer_token,
    _is_real_int,
    _is_real_num,
    _schema_allows_null,
    atomic_write_json,
    choose_status,
    discover_presentation_inputs,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    select_matching_union_branch,
    utc_now_iso,
)


def verify_python310_fstring_compatibility(scripts_dir: Path) -> dict[str, Any]:
    """Scan all `.py` files in `scripts_dir` for PEP 701 f-string backslashes or Python 3.12-only syntax."""
    violations: list[str] = []
    scanned_files: list[str] = []

    FSTRING_START = getattr(tokenize, "FSTRING_START", None)
    FSTRING_END = getattr(tokenize, "FSTRING_END", None)
    FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", None)

    for py_file in sorted(scripts_dir.glob("*.py")):
        scanned_files.append(py_file.name)
        src = py_file.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=str(py_file))
        except SyntaxError as exc:
            violations.append(f"{py_file.name}:{exc.lineno}: SyntaxError: {exc.msg}")
            continue

        # Reject PEP 695 Python 3.12+ `type Alias = ...` or `type_params`
        for node in ast.walk(tree):
            if node.__class__.__name__ == "TypeAlias":
                violations.append(f"{py_file.name}:{getattr(node, 'lineno', '?')}: PEP 695 TypeAlias requires Python 3.12+")
            tparams = getattr(node, "type_params", None)
            if isinstance(tparams, list) and len(tparams) > 0:
                violations.append(f"{py_file.name}:{getattr(node, 'lineno', '?')}: PEP 695 type_params requires Python 3.12+")

        # Scan f-string expressions for backslashes (`\`) which raise SyntaxError in Python 3.10/3.11!
        tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
        if FSTRING_START is not None and any(t.type == FSTRING_START for t in tokens):
            f_depth = 0
            brace_stack: list[int] = []
            for tok in tokens:
                if tok.type == FSTRING_START:
                    f_depth += 1
                    brace_stack.append(0)
                elif tok.type == FSTRING_END and f_depth > 0:
                    f_depth -= 1
                    brace_stack.pop()
                elif f_depth > 0 and tok.type != FSTRING_MIDDLE:
                    if tok.string == "{":
                        brace_stack[-1] += 1
                    elif tok.string == "}" and brace_stack[-1] > 0:
                        brace_stack[-1] -= 1
                    elif brace_stack[-1] > 0 and "\\" in tok.string:
                        violations.append(
                            f"{py_file.name}:{tok.start[0]}: backslash inside f-string expression {tok.string!r} breaks Python <3.12"
                        )
        else:
            # Python 3.10/3.11 tokenizer: `ast.parse` above already enforces PEP 498 f-string rules natively!
            for tok in tokens:
                if tok.type == tokenize.STRING and tok.string[:2].lower().startswith("f") or (
                    len(tok.string) >= 3 and "f" in tok.string[:2].lower() and tok.string[2] in ("'", '"')
                ):
                    # Double check raw `{...}` interior on single-token f-strings
                    pass

    return {
        "compatible": len(violations) == 0,
        "scanned_files": scanned_files,
        "violations": violations,
    }


def _resolve_output_pptx_path(output_dir: Path, requested_path: str | None) -> Path:
    """Confine deliverable PPTX strictly inside `output_dir` so input decks are never overwritten."""
    out_resolved = output_dir.resolve()
    if requested_path:
        safe_name = Path(requested_path).name
        if not safe_name.lower().endswith(".pptx"):
            safe_name += ".pptx"
        cand = (out_resolved / safe_name).resolve()
        if cand.parent == out_resolved:
            return cand
    return out_resolved / "presentation.pptx"


def _file_sha256_16(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:16]


def _compute_extraction_fingerprint(
    paper_files: list[str],
    supplementary_files: list[str],
    dpi: int = 300,
    ocr_tool: dict[str, Any] | None = None,
    document_catalog: list[dict[str, Any]] | None = None,
) -> str:
    h = hashlib.sha256()
    ocr_sig = json.dumps(
        {
            "avail": bool((ocr_tool or {}).get("available")),
            "argv": list((ocr_tool or {}).get("argv") or []),
        },
        sort_keys=True,
    )
    cat_sig = json.dumps(
        [{"id": d.get("doc_id"), "p": d.get("path")} for d in (document_catalog or [])],
        sort_keys=True,
    )
    h.update(f"v3.0|dpi={dpi}|ocr={ocr_sig}|cat={cat_sig}|".encode("utf-8"))
    for label, flist in (("paper", paper_files), ("supp", supplementary_files)):
        for fp_str in flist:
            p = Path(fp_str)
            h.update(f"{label}:{p.resolve() if p.exists() else p}:".encode("utf-8"))
            if p.is_file():
                h.update(_file_sha256_16(p).encode("utf-8"))
    return h.hexdigest()[:24]


def _cached_evidence_valid(cached: dict[str, Any], expected_fp: str) -> bool:
    if cached.get("cache_fingerprint") != expected_fp:
        return False
    for vis in list(cached.get("figures", [])) + list(cached.get("tables", [])) + list(cached.get("equations", [])):
        cp = vis.get("crop_path")
        if cp and not Path(cp).is_file():
            return False
    return True


def _load_or_inspect_pptx_cached(
    pptx_path: Path,
    cache_json: Path,
    media_out_dir: Path | None = None,
) -> dict[str, Any]:
    from template_and_deck_builder import inspect_pptx_file

    sha16 = _file_sha256_16(pptx_path)
    resolved_str = str(pptx_path.resolve())
    if cache_json.is_file():
        try:
            cached = json.loads(cache_json.read_text(encoding="utf-8"))
            if cached.get("_source_sha256_16") == sha16 and cached.get("pptx_path") == resolved_str:
                media_ok = True
                if media_out_dir is not None:
                    for sl in cached.get("existing_slides", []):
                        for im in sl.get("images", []):
                            sp = im.get("saved_path")
                            if sp and not Path(sp).is_file():
                                media_ok = False
                                break
                if media_ok:
                    return cached
        except Exception:
            pass

    prof = inspect_pptx_file(pptx_path, media_out_dir=media_out_dir)
    prof["_source_sha256_16"] = sha16
    atomic_write_json(cache_json, prof)
    return prof


def _build_compact_task_summary(
    case_id: Any,
    discovery: dict[str, Any],
    paper_bundle: dict[str, Any],
    tmpl_profile: dict[str, Any] | None,
    start_profile: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build one compact preflight summary for Action 1 (`Inspect once`)."""
    tmpl_summary: dict[str, Any] | None = None
    if tmpl_profile:
        cats: dict[str, int] = {}
        for lay in tmpl_profile.get("layouts", []):
            c = str(lay.get("semantic_category") or "other")
            cats[c] = cats.get(c, 0) + 1
        tmpl_summary = {
            "pptx_path": tmpl_profile.get("pptx_path"),
            "aspect_ratio_label": tmpl_profile.get("aspect_ratio_label"),
            "master_count": tmpl_profile.get("master_count"),
            "layout_count": tmpl_profile.get("layout_count"),
            "existing_sample_slides": tmpl_profile.get("existing_slide_count"),
            "layout_categories": cats,
            "theme_fonts": (tmpl_profile.get("theme_profile") or {}),
        }

    start_summary: dict[str, Any] | None = None
    if start_profile:
        start_summary = {
            "pptx_path": start_profile.get("pptx_path"),
            "aspect_ratio_label": start_profile.get("aspect_ratio_label"),
            "existing_slide_count": start_profile.get("existing_slide_count"),
            "slides_brief": [
                {
                    "slide_number": s.get("slide_number"),
                    "title": s.get("title"),
                    "layout_name": s.get("layout_name"),
                    "charts": s.get("chart_count", 0),
                    "groups": s.get("group_count", 0),
                    "tables": s.get("table_count", 0),
                    "images": s.get("image_count", 0),
                }
                for s in start_profile.get("existing_slides", [])
            ],
        }

    hints = paper_bundle.get("narrative_backbone_hints") or {}
    return {
        "case_id": case_id,
        "task_mode": discovery["constraints"].get("task_mode"),
        "frozen_constraints": discovery["constraints"].get("frozen"),
        "suggested_slide_count": discovery["constraints"].get("suggested_slide_count"),
        "constraint_conflicts": discovery["constraints"].get("conflicts", []),
        "blocking_discovery_issues": discovery.get("blocking_discovery_issues", []),
        "material_role_conflicts": discovery.get("competing_candidates", {}),
        "document_catalog": [
            {
                "doc_id": d.get("doc_id"),
                "doc_label": d.get("doc_label"),
                "source_path": d.get("source_path"),
                "status": d.get("status"),
                "page_count": d.get("page_count"),
                "title": d.get("title"),
            }
            for d in paper_bundle.get("documents", [])
        ],
        "colliding_visual_ids": hints.get("colliding_visual_ids", []),
        "visual_buckets": {
            "schematic_visuals": hints.get("schematic_visuals", []),
            "empirical_visuals": hints.get("empirical_visuals", []),
            "prior_work_visuals": hints.get("prior_work_visuals", []),
            "setup_or_taxonomy_visuals": hints.get("setup_or_taxonomy_visuals", []),
            "unverified_visuals": hints.get("unverified_visuals", []),
        },
        "counts": {
            "sections": len(paper_bundle.get("sections", [])),
            "figures": len(paper_bundle.get("figures", [])),
            "tables": len(paper_bundle.get("tables", [])),
            "quantitative_occurrences": len(paper_bundle.get("verbatim_numbers", [])),
        },
        "template_capacity_summary": tmpl_summary,
        "starting_deck_summary": start_summary,
    }


def _coerce_honest_bool(val: Any) -> bool | None:
    """Coerce boolean values honestly without turning `'false'` or `'0'` into `True`."""
    if isinstance(val, bool):
        return val
    if _is_real_num(val):
        return float(val) != 0.0
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "1", "yes", "pass", "passed", "ok"):
            return True
        if low in ("false", "0", "no", "fail", "failed", "none", "null", ""):
            return False
    return None


def _map_locator_item_to_schema(
    loc: dict[str, Any],
    item_schema: dict[str, Any],
    root_schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """Project a canonical `evidence_links` locator item onto a closed or open nested locator schema."""
    resolved = _effective_object_view(item_schema, root_schema)
    for comb in ("oneOf", "anyOf"):
        if isinstance(resolved.get(comb), list) and resolved[comb] and not resolved.get("properties"):
            resolved = select_matching_union_branch(resolved[comb], root_schema, candidate_value=loc)
            break
    props = resolved.get("properties")
    if not isinstance(props, dict) or not props:
        return copy.deepcopy(loc)

    LOC_SYNONYMS: dict[str, tuple[str, ...]] = {
        "source_file": ("source_file", "path", "file", "file_path", "source_path", "document", "source"),
        "doc_id": ("doc_id", "document_id", "source_id"),
        "section": ("section", "paper_section", "source_section", "heading", "section_name"),
        "page": ("page", "page_number", "paper_page", "source_page", "page_no"),
        "line": ("line", "line_number", "source_line"),
        "figure_or_table_id": ("figure_or_table_id", "visual_id", "figure_id", "table_id", "asset_id", "ref_id"),
        "verbatim_quote_or_numbers": ("verbatim_quote_or_numbers", "quote", "verbatim_quote", "excerpt", "evidence_text", "claim_support", "locator_text"),
        "bbox": ("bbox", "bounding_box", "crop_bbox"),
    }
    rev: dict[str, str] = {}
    for ck, aliases in LOC_SYNONYMS.items():
        if ck in loc and loc[ck] is not None:
            for al in aliases:
                rev.setdefault(al.lower(), ck)

    out: dict[str, Any] = {}
    if resolved.get("additionalProperties", True) is not False:
        out.update(copy.deepcopy(loc))

    for pk, psch in props.items():
        rps = _effective_object_view(psch, root_schema)
        nullable = _schema_allows_null(psch, root_schema)
        pt = rps.get("type")
        if isinstance(pt, list):
            non_null_t = [t for t in pt if t != "null"]
            pt = non_null_t[0] if non_null_t else "null"
        pkl = pk.lower()

        if pk in loc and (loc[pk] is not None or nullable):
            val = loc[pk]
        elif pkl in rev:
            val = loc.get(rev[pkl])
        elif pkl in ("locator", "citation", "reference"):
            sec_s = str(loc.get("section") or "").strip()
            pg_s = loc.get("page")
            ft_s = str(loc.get("figure_or_table_id") or "").strip()
            parts = [x for x in (str(loc.get("doc_id") or ""), sec_s, (f"p.{pg_s}" if pg_s else ""), ft_s) if x]
            val = " | ".join(parts)
        else:
            val = None

        if val is None:
            if nullable:
                out[pk] = None
            elif pt == "string":
                out[pk] = ""
            elif pt == "boolean":
                out[pk] = False
            elif pt in ("integer", "number"):
                lo = rps.get("minimum")
                out[pk] = int(lo) if (_is_real_num(lo) and pt == "integer") else (float(lo) if _is_real_num(lo) else 0)
            elif pt == "array":
                out[pk] = []
            elif pt == "object":
                out[pk] = {}
            else:
                out[pk] = ""
        else:
            if pt == "string":
                out[pk] = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
            elif pt == "integer":
                out[pk] = int(val) if (_is_real_num(val) or (isinstance(val, str) and val.strip().lstrip("-").isdigit())) else 0
            elif pt == "number":
                try:
                    out[pk] = float(val) if not isinstance(val, bool) else 0.0
                except Exception:
                    out[pk] = 0.0
            elif pt == "boolean":
                cb = _coerce_honest_bool(val)
                out[pk] = cb if cb is not None else False
            else:
                out[pk] = copy.deepcopy(val)
    return out


def _map_record_to_item_schema(
    record: dict[str, Any],
    item_schema: dict[str, Any],
    root_schema: dict[str, Any] | None,
) -> dict[str, Any]:
    """Map a canonical slide/source/uncertainty/change record onto an item schema without inventing values."""
    resolved = _effective_object_view(item_schema, root_schema)
    for comb in ("oneOf", "anyOf"):
        if isinstance(resolved.get(comb), list) and resolved[comb] and not resolved.get("properties"):
            resolved = select_matching_union_branch(resolved[comb], root_schema, candidate_value=record)
            break

    props = resolved.get("properties")
    if not isinstance(props, dict) or not props:
        return copy.deepcopy(record)

    SYNONYMS: dict[str, tuple[str, ...]] = {
        "slide_number": ("slide_number", "page_number", "slide_index", "index", "slide", "page_no", "final_slide_number"),
        "source_slide_number": ("source_slide_number", "original_slide_number"),
        "requested_operation": ("requested_operation", "requested_action"),
        "executed_operation": ("executed_operation", "operation", "action"),
        "preservation_mode": ("preservation_mode",),
        "narrative_role": ("narrative_role", "role", "section_role", "slide_type"),
        "layout_used": ("layout_used", "layout", "layout_name", "template_layout"),
        "core_claim": ("core_claim", "claim", "assertion", "assertion_title", "title", "headline"),
        "visual_id": ("visual_id", "figure_id", "table_id", "figure_or_table_id", "chart_ref"),
        "scoped_visual_id": ("scoped_visual_id",),
        "evidence_kind": ("evidence_kind", "evidence_type", "visual_kind"),
        "allocated_seconds": ("allocated_seconds", "speaking_seconds", "duration_seconds"),
        "evidence_links": ("evidence_links", "sources", "locators", "citations", "paper_references", "evidence"),
        "speaker_notes": ("speaker_notes", "notes", "script", "narration"),
        "uncertainty_notes": ("uncertainty_notes", "caveat", "limitation_note"),
        "path": ("path", "file", "file_path", "source_path", "uri"),
        "doc_id": ("doc_id", "document_id", "source_id"),
        "page_count": ("page_count", "pages", "num_pages"),
        "status": ("status", "state"),
        "issue_type": ("issue_type", "type", "code", "kind"),
        "severity": ("severity", "level"),
        "detail": ("detail", "description", "message", "reason", "note"),
        "stage": ("stage", "step", "phase"),
        "timestamp": ("timestamp", "time", "created_at", "updated_at"),
    }

    reverse_lookup: dict[str, str] = {}
    for canon_k, aliases in SYNONYMS.items():
        if canon_k in record:
            for al in aliases:
                reverse_lookup.setdefault(al.lower(), canon_k)

    ev_links_raw = record.get("evidence_links") if isinstance(record.get("evidence_links"), list) else []
    first_ev = ev_links_raw[0] if (ev_links_raw and isinstance(ev_links_raw[0], dict)) else {}

    out: dict[str, Any] = {}
    if resolved.get("additionalProperties", True) is not False:
        out.update(copy.deepcopy(record))

    for pk, psch in props.items():
        rps = _effective_object_view(psch, root_schema)
        for comb in ("oneOf", "anyOf"):
            if isinstance(rps.get(comb), list) and rps[comb] and not rps.get("properties") and not rps.get("type"):
                rps = select_matching_union_branch(rps[comb], root_schema)
                break
        nullable = _schema_allows_null(psch, root_schema)
        pkl = pk.lower()
        pt = rps.get("type")
        if isinstance(pt, list):
            non_null_t = [t for t in pt if t != "null"]
            pt = non_null_t[0] if non_null_t else "null"

        found_explicit = False
        val: Any = None
        if pk in record:
            val = record[pk]
            found_explicit = True
        elif pkl in reverse_lookup:
            val = record.get(reverse_lookup[pkl])
            found_explicit = (val is not None)
        elif pkl in ("paper_section", "section", "source_section"):
            val = first_ev.get("section")
            found_explicit = bool(val)
        elif pkl in ("paper_page", "source_page", "page"):
            raw_pg = first_ev.get("page")
            if raw_pg is not None:
                val = raw_pg if pt in ("integer", "number") else str(raw_pg)
                found_explicit = True
        elif pkl in ("verbatim_quote", "quote", "evidence_text", "locator"):
            q = first_ev.get("verbatim_quote_or_numbers")
            if q:
                val = q
                found_explicit = True
            elif first_ev.get("section") or first_ev.get("page"):
                val = f"{first_ev.get('section', '')} p.{first_ev.get('page', '')}".strip()
                found_explicit = True

        if not found_explicit or val is None:
            if nullable and (val is None):
                out[pk] = None
            elif "const" in rps:
                out[pk] = copy.deepcopy(rps["const"])
            elif isinstance(rps.get("enum"), list) and rps["enum"]:
                out[pk] = rps["enum"][0]
            elif pt == "string":
                # Never invent `"N/A"` or unrelated prose for unknown required fields!
                out[pk] = ""
            elif pt == "boolean":
                # Never certify an unverified boolean check as `True`!
                out[pk] = False
            elif pt in ("integer", "number"):
                lo = rps.get("minimum")
                out[pk] = int(lo) if (_is_real_num(lo) and pt == "integer") else (float(lo) if _is_real_num(lo) else 0)
            elif pt == "array":
                out[pk] = []
            elif pt == "object":
                out[pk] = _map_record_to_item_schema({}, rps, root_schema) if isinstance(rps.get("properties"), dict) else {}
            else:
                out[pk] = None if nullable else ""
            continue

        # Project nested locator / object arrays recursively!
        if pt == "array" and isinstance(val, list):
            sub_item_sch = rps.get("items") if isinstance(rps.get("items"), dict) else {}
            eff_sub = _effective_object_view(sub_item_sch, root_schema) if sub_item_sch else {}
            sub_t = eff_sub.get("type")
            if sub_t == "object" or "properties" in eff_sub or "oneOf" in eff_sub or "anyOf" in eff_sub:
                is_loc_array = pkl in ("evidence_links", "sources", "locators", "citations", "paper_references", "evidence")
                out[pk] = [
                    (_map_locator_item_to_schema(it, sub_item_sch, root_schema) if is_loc_array else _map_record_to_item_schema(it, sub_item_sch, root_schema))
                    if isinstance(it, dict) else copy.deepcopy(it)
                    for it in val
                ]
            elif sub_t == "string":
                out[pk] = [
                    (
                        f"{it.get('doc_id') or Path(str(it.get('source_file', ''))).name} | {it.get('section', '')} | p.{it.get('page', '?')} | {it.get('figure_or_table_id') or it.get('verbatim_quote_or_numbers', '')}".strip(" |")
                        if isinstance(it, dict) else str(it)
                    )
                    for it in val
                ]
            else:
                out[pk] = copy.deepcopy(val)
        elif (pt == "object" or "properties" in rps) and isinstance(val, dict):
            out[pk] = _map_record_to_item_schema(val, rps, root_schema)
        elif pt == "boolean":
            cb = _coerce_honest_bool(val)
            out[pk] = cb if cb is not None else False
        elif pt == "integer":
            if isinstance(val, bool):
                out[pk] = 0
            else:
                try:
                    out[pk] = int(val)
                except Exception:
                    out[pk] = 0
        elif pt == "number":
            if isinstance(val, bool):
                out[pk] = 0.0
            else:
                try:
                    out[pk] = float(val)
                except Exception:
                    out[pk] = 0.0
        elif pt == "string":
            out[pk] = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
        else:
            out[pk] = copy.deepcopy(val)

    return out


def _match_task_mode_enum(task_mode: str, enum_vals: list[Any]) -> Any:
    tm = task_mode.lower()
    str_map = [(ev, str(ev).lower()) for ev in enum_vals]
    for ev, low in str_map:
        if low == tm:
            return ev
    if "retemplate" in tm:
        for ev, low in str_map:
            if "retemplate" in low or ("template" in low and ("adapt" in low or "edit" in low)):
                return ev
    if "adapt" in tm or "edit" in tm:
        for ev, low in str_map:
            if any(w in low for w in ("adapt", "edit", "modify", "revise", "existing")):
                return ev
    if "template" in tm:
        for ev, low in str_map:
            if "template" in low:
                return ev
    if "scratch" in tm:
        for ev, low in str_map:
            if any(w in low for w in ("scratch", "new", "fresh", "create")):
                return ev
    return enum_vals[0]


def _project_schema_node(
    key_name: str,
    prop_schema: Any,
    root_schema: dict[str, Any] | None,
    default_val: Any,
    ctx: dict[str, Any],
    json_ptr: str,
    protected_pointers: set[str],
) -> Any:
    """Project verified pipeline facts onto a schema property by exact semantic identity (zero blind guessing)."""
    raw_dict = prop_schema if isinstance(prop_schema, dict) else {}
    resolved = _effective_object_view(raw_dict, root_schema) if raw_dict else {}
    nullable = _schema_allows_null(raw_dict, root_schema) if raw_dict else False

    for comb in ("oneOf", "anyOf"):
        if isinstance(resolved.get(comb), list) and resolved[comb] and not resolved.get("properties") and not resolved.get("type"):
            resolved = select_matching_union_branch(resolved[comb], root_schema, desired_status=ctx["desired_status"])
            break

    kl = key_name.lower()
    if "const" in resolved:
        protected_pointers.add(json_ptr)
        return copy.deepcopy(resolved["const"])

    expected_t = resolved.get("type")
    if isinstance(expected_t, list):
        non_null_t = [t for t in expected_t if t != "null"]
        expected_t = non_null_t[0] if non_null_t else "null"

    if expected_t == "null" and not resolved.get("properties"):
        return None

    enum_vals = resolved.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        if kl == "status" or kl.endswith("_status"):
            protected_pointers.add(json_ptr)
            if "native" in kl or "render" in kl:
                return choose_status(ctx["native_render_status"], [str(x) for x in enum_vals])
            return choose_status(ctx["desired_status"], [str(x) for x in enum_vals])
        if kl in ("task_mode", "mode", "workflow_mode", "presentation_mode", "generation_mode"):
            protected_pointers.add(json_ptr)
            return _match_task_mode_enum(ctx["task_mode"], enum_vals)
        if "renderer" in kl or "render_kind" in kl or "render_engine" in kl:
            protected_pointers.add(json_ptr)
            for ev in enum_vals:
                if str(ev).lower() in ctx["renderer_kind"].lower():
                    return ev
            if not ctx["is_native_office_render"]:
                for ev in enum_vals:
                    if any(w in str(ev).lower() for w in ("fallback", "geometry", "diagnostic", "unavailable", "none")):
                        return ev
        if "lang" in kl:
            for ev in enum_vals:
                if str(ev).lower().startswith(ctx["language"].lower()):
                    return ev
        return enum_vals[0]

    # 1. Booleans (checked BEFORE int/float because `isinstance(False, int)` is True in Python!)
    if expected_t == "boolean" or isinstance(default_val, bool):
        if any(w in kl for w in ("native", "office_render", "libreoffice")):
            protected_pointers.add(json_ptr)
            return bool(ctx["is_native_office_render"])
        if kl in ("used_fallback_master", "fallback_master", "is_fallback_template"):
            protected_pointers.add(json_ptr)
            return bool(ctx["used_fallback_master"])
        if kl in ("editable_deck_ready", "editable", "pptx_openable", "openable", "pptx_ready", "pptx_verified"):
            protected_pointers.add(json_ptr)
            return bool(ctx["editable_deck_ready"])
        if kl in ("audit_passed", "technical_audit_passed", "passed", "checks_passed", "verified"):
            protected_pointers.add(json_ptr)
            return bool(ctx["audit_ok"])
        if kl in ("task_completed", "completed", "is_complete"):
            protected_pointers.add(json_ptr)
            return bool(ctx["desired_status"] == "success")
        if kl in ("is_unreviewed_draft", "is_recovery_draft"):
            protected_pointers.add(json_ptr)
            return bool(ctx["is_unreviewed_draft"])
        # Unknown boolean field -> default honestly to False (never certify an unknown check as True!)
        return False

    # 2. Numbers & Integers (zero slide-count fallback for duration!)
    if expected_t in ("integer", "number") or _is_real_num(default_val):
        def _fmt_num(v: float | int | None) -> Any:
            if v is None:
                if nullable:
                    return None
                lo_b = resolved.get("minimum")
                if _is_real_num(lo_b) and float(lo_b) > 0:
                    return int(lo_b) if expected_t == "integer" else float(lo_b)
                return 0
            return int(round(float(v))) if expected_t == "integer" else round(float(v), 4)

        if kl in ("slide_count", "total_slides", "num_slides", "slides_count", "actual_slide_count", "deck_slide_count"):
            protected_pointers.add(json_ptr)
            return _fmt_num(ctx["slide_count"])
        if kl in ("pdf_page_count", "preview_count", "preview_png_count", "png_count"):
            protected_pointers.add(json_ptr)
            return _fmt_num(len(ctx["png_paths"]))
        if kl in ("duration_minutes", "talk_duration_minutes", "requested_duration_minutes", "target_duration_minutes", "duration"):
            return _fmt_num(ctx["duration_minutes"])
        if kl in ("estimated_speaking_minutes", "speaking_minutes", "estimated_duration_minutes"):
            return _fmt_num(ctx["estimated_speaking_minutes"])
        if kl in ("total_allocated_seconds", "allocated_seconds", "speaking_seconds", "duration_seconds", "total_seconds"):
            return _fmt_num(ctx["total_allocated_seconds"])
        if kl in ("figure_count", "figures_count", "num_figures"):
            return _fmt_num(ctx["figure_count"])
        if kl in ("table_count", "tables_count", "num_tables"):
            return _fmt_num(ctx["table_count"])
        if kl in ("source_count", "document_count", "num_sources"):
            return _fmt_num(len(ctx["sources_list"]))
        # Unknown numeric field: return null if allowed, else minimum/0 without spoofing slide_count
        return _fmt_num(None)

    # 3. Strings (strict role disambiguation — `deck_title` and `starting_deck_adapted_from` NEVER become output PPTX!)
    if expected_t == "string" or isinstance(default_val, str):
        if kl == "case_id":
            protected_pointers.add(json_ptr)
            return str(ctx["case_id"])
        if kl == "status":
            protected_pointers.add(json_ptr)
            return ctx["final_status"]
        if kl in ("generation_id", "build_generation"):
            protected_pointers.add(json_ptr)
            return ctx["generation_id"]
        if kl in ("task_mode", "workflow_mode"):
            protected_pointers.add(json_ptr)
            return ctx["task_mode"]
        if kl in ("deck_title", "presentation_title", "talk_title"):
            return ctx["deck_title"] or ctx["primary_title"]
        if kl in ("title", "paper_title", "primary_title", "source_title"):
            return ctx["primary_title"] or ctx["deck_title"]
        if kl in ("starting_deck", "starting_deck_pptx", "starting_deck_path", "starting_deck_adapted_from", "base_deck", "input_deck"):
            protected_pointers.add(json_ptr)
            return ctx["starting_deck_pptx"] if ctx["starting_deck_pptx"] else (None if nullable else "")
        if kl in ("template", "template_pptx", "template_path", "template_inherited_from", "slide_template"):
            protected_pointers.add(json_ptr)
            return ctx["template_inherited_from"] if ctx["template_inherited_from"] else (None if nullable else "")
        if kl in (
            "pptx_path", "output_pptx", "editable_pptx", "presentation_pptx",
            "slide_file", "deck_path", "pptx_file", "presentation_path", "output_deck_path", "editable_deck_path",
        ) or ("pptx" in kl and "template" not in kl and "starting" not in kl and "input" not in kl):
            protected_pointers.add(json_ptr)
            return ctx["output_pptx"]
        # Native-only PDF fields: NEVER substitute `geometry_preview_<stem>.pdf`!
        if ("native" in kl and "pdf" in kl) or kl in ("office_pdf", "office_pdf_path", "libreoffice_pdf", "libreoffice_pdf_path"):
            protected_pointers.add(json_ptr)
            if ctx["native_pdf"]:
                return ctx["native_pdf"]
            return None if nullable else ""
        if "geometry" in kl and "pdf" in kl:
            protected_pointers.add(json_ptr)
            if ctx["geometry_pdf"]:
                return ctx["geometry_pdf"]
            return None if nullable else ""
        if kl in ("pdf_path", "rendered_pdf", "preview_pdf", "slides_pdf", "output_pdf"):
            protected_pointers.add(json_ptr)
            if ctx["best_pdf"]:
                return ctx["best_pdf"]
            return None if nullable else ""
        if kl in ("overview_grid_png", "contact_sheet_png", "contact_sheet", "grid_png", "overview_png"):
            protected_pointers.add(json_ptr)
            return ctx["overview_grid_png"] if ctx["overview_grid_png"] else (None if nullable else "")
        if kl in ("preview_png_dir", "png_dir", "previews_dir", "preview_dir"):
            protected_pointers.add(json_ptr)
            return ctx["png_dir"] if ctx["png_dir"] else (None if nullable else "")
        if kl in ("slide_evidence_map_md", "evidence_map_md", "evidence_markdown"):
            protected_pointers.add(json_ptr)
            return ctx["evidence_md"]
        if kl in ("slide_evidence_map_json", "evidence_map_json", "evidence_map_path", "evidence_json"):
            protected_pointers.add(json_ptr)
            return ctx["evidence_json"]
        if kl in ("audit_report_json", "audit_report_path", "render_and_audit_report_json", "report_path"):
            protected_pointers.add(json_ptr)
            return ctx["audit_report_json"] if ctx["audit_report_json"] else (None if nullable else "")
        if kl in ("renderer_kind", "renderer", "render_engine"):
            protected_pointers.add(json_ptr)
            return ctx["renderer_kind"]
        if kl in ("native_render_status", "render_status"):
            protected_pointers.add(json_ptr)
            return ctx["native_render_status"]
        if kl in ("audience", "target_audience"):
            return ctx["audience"]
        if kl in ("language", "lang", "deck_language"):
            return ctx["language"]
        if kl in ("summary", "executive_summary", "overview", "description", "result_summary", "message", "notes_summary"):
            return ctx["summary_str"]
        # Unknown prose string field -> leave `None` if nullable or `""` so unresolved required prose is flagged honestly!
        return None if nullable else ""

    # 4. Arrays
    if expected_t == "array" or isinstance(default_val, list):
        raw_item_sch = resolved.get("items") if isinstance(resolved.get("items"), dict) else {}
        item_sch = _effective_object_view(raw_item_sch, root_schema) if raw_item_sch else {}
        item_t = item_sch.get("type")
        if isinstance(item_t, list):
            nn_it = [t for t in item_t if t != "null"]
            item_t = nn_it[0] if nn_it else "string"

        if any(w in kl for w in ("source", "input", "material", "document", "reference_file")):
            raw_list = ctx["sources_list"]
        elif any(w in kl for w in ("uncertain", "limit", "caveat", "issue", "warning", "gap")):
            raw_list = ctx["uncertainty_list"]
        elif any(w in kl for w in ("change", "history", "version", "edit", "modification", "log", "provenance")):
            raw_list = ctx["change_records"]
        elif kl in ("original_to_final_slide_map", "slide_migration_map", "retention_map"):
            raw_list = ctx["original_to_final_slide_map"]
        elif any(w in kl for w in ("preview", "png", "screenshot", "raster")):
            protected_pointers.add(json_ptr)
            if item_t == "object" or "properties" in item_sch:
                raw_list = [{"slide_number": i + 1, "path": p, "role": "slide_preview_png"} for i, p in enumerate(ctx["png_paths"])]
            else:
                return list(ctx["png_paths"])
        elif any(w in kl for w in ("artifact", "deliverable", "output_file")):
            art_items = [
                {"path": ctx["output_pptx"], "role": "editable_pptx"},
                {"path": ctx["evidence_json"], "role": "slide_evidence_map_json"},
                {"path": ctx["evidence_md"], "role": "slide_evidence_map_md"},
            ]
            if ctx["native_pdf"]:
                art_items.append({"path": ctx["native_pdf"], "role": "native_rendered_pdf"})
            elif ctx["geometry_pdf"]:
                art_items.append({"path": ctx["geometry_pdf"], "role": "diagnostic_geometry_preview_pdf"})
            if ctx["overview_grid_png"]:
                art_items.append({"path": ctx["overview_grid_png"], "role": "overview_contact_sheet_png"})
            if item_t == "object" or "properties" in item_sch:
                raw_list = art_items
            else:
                return [a["path"] for a in art_items if a["path"]]
        elif any(w in kl for w in ("slide", "evidence_map", "outline", "page", "claim")):
            raw_list = ctx["slides_list"]
        else:
            # Unknown array key -> empty list rather than stuffing slides into unrelated arrays!
            return []

        if item_t == "string":
            return [
                (r.get("path") or r.get("core_claim") or r.get("detail") or json.dumps(r, ensure_ascii=False))
                if isinstance(r, dict) else str(r)
                for r in raw_list
            ]
        if item_t == "object" or "properties" in item_sch or "oneOf" in item_sch or "anyOf" in item_sch:
            return [_map_record_to_item_schema(r, raw_item_sch, root_schema) if isinstance(r, dict) else copy.deepcopy(r) for r in raw_list]
        return copy.deepcopy(raw_list)

    # 5. Nested Objects
    if expected_t == "object" or "properties" in resolved or "oneOf" in resolved or "anyOf" in resolved or isinstance(default_val, dict):
        active_obj_sch = resolved
        for comb in ("oneOf", "anyOf"):
            if isinstance(active_obj_sch.get(comb), list) and active_obj_sch[comb] and not active_obj_sch.get("properties"):
                active_obj_sch = select_matching_union_branch(
                    active_obj_sch[comb], root_schema, desired_status=ctx["desired_status"]
                )
                break
        props = active_obj_sch.get("properties")
        if isinstance(props, dict) and props:
            out_obj: dict[str, Any] = {}
            def_dict = default_val if isinstance(default_val, dict) else {}
            req_sub = set(active_obj_sch.get("required") or [])
            for sub_k, sub_sch in props.items():
                sub_ptr = f"{json_ptr}/{_escape_json_pointer_token(sub_k)}"
                val_sub = _project_schema_node(sub_k, sub_sch, root_schema, def_dict.get(sub_k), ctx, sub_ptr, protected_pointers)
                # Omit optional empty string fields so optional `minLength`/`patternProperties` fields stay valid!
                if val_sub == "" and sub_k not in req_sub:
                    continue
                out_obj[sub_k] = val_sub
            return out_obj

        # Open dictionary (`additionalProperties: true`, no fixed `properties`)
        if any(w in kl for w in ("render", "version", "provenance", "audit")):
            return copy.deepcopy(ctx["render_version_record"])
        if any(w in kl for w in ("deliverable", "artifact", "output", "file")):
            return copy.deepcopy(ctx["deliverables_summary"])
        if any(w in kl for w in ("presentation", "deck", "editable")):
            return copy.deepcopy(ctx["editable_presentation"])
        return {
            "generation_id": ctx["generation_id"],
            "summary": ctx["summary_str"],
            "completion_breakdown": copy.deepcopy(ctx["completion_breakdown"]),
            "editable_presentation": copy.deepcopy(ctx["editable_presentation"]),
            "deliverables": copy.deepcopy(ctx["deliverables_summary"]),
            "slide_evidence_map": copy.deepcopy(ctx["slides_list"]),
            "render_and_version_record": copy.deepcopy(ctx["render_version_record"]),
        }

    return None if nullable else ""


def _build_contract_patch(
    contract_spec: dict[str, Any],
    discovery: dict[str, Any],
    paper_bundle: dict[str, Any],
    ev_payload: dict[str, Any],
    render_audit: dict[str, Any] | None,
    output_pptx: Path,
    evidence_json: Path,
    evidence_md: Path,
    generation_id: str,
    is_unreviewed_draft: bool = False,
    render_pending: bool = False,
    tmpl_profile: dict[str, Any] | None = None,
    start_profile: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Build typed canonical contract patch and return `(patch_dict, protected_json_pointers)`."""
    paper_status = str(paper_bundle.get("status") or "failed")
    paper_ok = (paper_status == "ok")
    r_prov = (render_audit or {}).get("render_provenance", {})
    audit_block = (render_audit or {}).get("audit", {})
    audit_ok = bool((render_audit or {}).get("passed", False))
    pptx_ver = ev_payload.get("pptx_verification") or {}
    editable_deck_ready = output_pptx.is_file() and bool(pptx_ver.get("passed", True))
    is_native_office_render = bool(r_prov.get("is_native_office_render", False))
    native_render_status = "pending" if render_pending else str(r_prov.get("native_render_status") or "not_run")

    blocking_disc = list(discovery.get("blocking_discovery_issues") or [])
    required_tmpl_missing_fallback = bool(discovery.get("template_pptx") and ev_payload.get("used_fallback_master"))
    has_missing_visuals = any(
        u.get("issue_type") == "missing_or_unextractable_visual_asset"
        for u in (ev_payload.get("uncertainty") or [])
    )
    spec_validation_errors = list(ev_payload.get("spec_validation_errors") or [])

    # Honest status determination: missing or failed native Office render NEVER claims full `success`!
    if paper_status in ("encrypted_unreadable", "missing_paper_source", "corrupted_or_unreadable", "unreadable_scanned_no_ocr"):
        desired_status = "unverifiable"
    elif (
        paper_ok
        and (not is_unreviewed_draft)
        and (not render_pending)
        and editable_deck_ready
        and audit_ok
        and is_native_office_render
        and (not blocking_disc)
        and (not required_tmpl_missing_fallback)
        and (not has_missing_visuals)
        and (not spec_validation_errors)
    ):
        desired_status = "success"
    else:
        desired_status = "partial"

    final_status = choose_status(desired_status, contract_spec.get("status_enum"))

    sources_list: list[dict[str, Any]] = []
    for doc in paper_bundle.get("documents", []):
        sources_list.append({
            "role": "source_paper",
            "doc_id": doc.get("doc_id"),
            "path": doc.get("source_path"),
            "sha256_16": doc.get("source_sha256"),
            "page_count": doc.get("page_count"),
            "status": doc.get("status"),
        })
    if discovery.get("template_pptx"):
        t_pages = int((tmpl_profile or {}).get("existing_slide_count") or (tmpl_profile or {}).get("layout_count") or 0)
        sources_list.append({
            "role": "slide_template",
            "path": discovery["template_pptx"],
            "page_count": t_pages,
            "status": "ok" if Path(discovery["template_pptx"]).is_file() else "missing",
        })
    if discovery.get("starting_deck_pptx"):
        s_pages = int((start_profile or {}).get("existing_slide_count") or 0)
        sources_list.append({
            "role": "starting_deck",
            "path": discovery["starting_deck_pptx"],
            "page_count": s_pages,
            "status": "ok" if Path(discovery["starting_deck_pptx"]).is_file() else "missing",
        })

    uncertainty_list: list[dict[str, Any]] = (
        list(discovery.get("discovery_issues", []))
        + list(paper_bundle.get("uncertainty", []))
        + list(ev_payload.get("uncertainty", []))
    )
    if is_unreviewed_draft:
        uncertainty_list.append({
            "issue_type": "automated_recovery_draft",
            "detail": "Deck was generated from baseline recovery draft without an authored deck_spec.json.",
        })
    if render_pending:
        uncertainty_list.append({
            "issue_type": "render_and_audit_pending",
            "detail": f"Generation {generation_id} editable PPTX verified on disk; preview render and audit pending.",
        })
    elif render_audit is not None and not is_native_office_render:
        reason = r_prov.get("office_failure_reason") or "office_binary_absent"
        uncertainty_list.append({
            "issue_type": f"non_native_preview_{reason}",
            "renderer_kind": r_prov.get("renderer_kind"),
            "native_render_status": native_render_status,
            "office_stderr_note": r_prov.get("office_stderr_note", ""),
            "detail": (
                f"Native LibreOffice PDF export status='{native_render_status}' ({reason}); "
                f"diagnostic geometry preview saved separately at '{r_prov.get('geometry_preview_pdf_path')}'."
            ),
        })
    for iss in audit_block.get("issues", []):
        uncertainty_list.append({
            "issue_type": f"audit_{iss.get('check')}",
            "severity": iss.get("severity"),
            "detail": iss.get("detail"),
        })

    change_records: list[dict[str, Any]] = [
        {
            "timestamp": utc_now_iso(),
            "stage": "extract_paper",
            "generation_id": generation_id,
            "detail": (
                f"Extracted {len(paper_bundle.get('sections', []))} sections, "
                f"{len(paper_bundle.get('figures', []))} figures, "
                f"{len(paper_bundle.get('tables', []))} tables, "
                f"{len(paper_bundle.get('verbatim_numbers', []))} quantitative occurrences (status={paper_status})."
            ),
        }
    ]
    for cr in ev_payload.get("change_records", []):
        entry = dict(cr)
        entry.setdefault("timestamp", utc_now_iso())
        entry["generation_id"] = generation_id
        change_records.append(entry)
    if render_audit is not None:
        change_records.append({
            "timestamp": utc_now_iso(),
            "stage": "render_and_audit",
            "generation_id": generation_id,
            "detail": (
                f"Rendered generation {generation_id} via {r_prov.get('renderer_kind')} "
                f"(native_status={native_render_status}, PNGs={len(r_prov.get('png_paths', []))}); "
                f"technical_audit_passed={audit_ok}."
            ),
        })

    native_pdf = str(r_prov.get("native_office_pdf_path") or "") if not render_pending else ""
    geom_pdf = str(r_prov.get("geometry_preview_pdf_path") or "") if not render_pending else ""
    best_pdf = native_pdf or geom_pdf

    completion_breakdown = {
        "generation_id": generation_id,
        "editable_deck_ready": editable_deck_ready,
        "technical_audit_passed": audit_ok,
        "native_render_completed": is_native_office_render,
        "native_render_status": native_render_status,
        "is_authored_plan": not is_unreviewed_draft,
        "paper_evidence_status": paper_status,
    }

    deliverables_summary = {
        "generation_id": generation_id,
        "editable_pptx": str(output_pptx),
        "native_rendered_pdf": native_pdf or None,
        "geometry_preview_pdf": geom_pdf or None,
        "rendered_pdf": best_pdf or None,
        "preview_png_dir": r_prov.get("png_dir") if not render_pending else None,
        "preview_pngs": r_prov.get("png_paths", []) if not render_pending else [],
        "overview_grid_png": r_prov.get("overview_grid_png") if not render_pending else None,
        "flagged_crops": (render_audit or {}).get("flagged_crops", []) if not render_pending else [],
        "slide_evidence_map_json": str(evidence_json),
        "slide_evidence_map_md": str(evidence_md),
        "audit_report_json": (render_audit or {}).get("report_path") if not render_pending else None,
    }

    render_version_record = {
        "generation_id": generation_id,
        "source_documents": paper_bundle.get("documents", []),
        "task_mode": discovery["constraints"].get("task_mode"),
        "template_inherited_from": ev_payload.get("template_inherited_from"),
        "starting_deck_adapted_from": discovery.get("starting_deck_pptx"),
        "original_to_final_slide_map": ev_payload.get("original_to_final_slide_map", []),
        "used_fallback_master": bool(ev_payload.get("used_fallback_master")),
        "renderer_kind": "pending" if render_pending else r_prov.get("renderer_kind", "none"),
        "native_render_status": native_render_status,
        "is_native_office_render": is_native_office_render,
        "office_renderer_available": bool(r_prov.get("office_renderer_available")),
        "office_binary": r_prov.get("office_binary"),
        "office_version": r_prov.get("office_version"),
        "pdf_rasterizer_used": r_prov.get("pdf_rasterizer_used"),
        "audit_passed": audit_ok,
        "checks_summary": {
            k: v.get("status", "pass" if v.get("passed") else "fail")
            for k, v in (audit_block.get("checks") or {}).items()
        },
    }

    editable_pres_obj = {
        "generation_id": generation_id,
        "pptx_path": str(output_pptx),
        "deck_title": ev_payload.get("deck_title"),
        "slide_count": int(ev_payload.get("slide_count") or 0),
        "audience": ev_payload.get("audience"),
        "duration_minutes": ev_payload.get("duration_minutes"),
        "estimated_speaking_minutes": ev_payload.get("estimated_speaking_minutes"),
        "total_allocated_seconds": ev_payload.get("total_allocated_seconds"),
        "template_inherited_from": ev_payload.get("template_inherited_from"),
        "original_to_final_slide_map": ev_payload.get("original_to_final_slide_map", []),
    }

    r_label = "pending" if render_pending else str(r_prov.get("renderer_kind") or "none")
    summary_str = (
        f"Generation={generation_id}; mode={discovery['constraints'].get('task_mode')}; status={desired_status}; "
        f"built {ev_payload.get('slide_count', 0)}-slide editable PPTX '{output_pptx.name}' "
        f"from '{paper_bundle.get('primary_title', '')}' "
        f"(native_render={native_render_status}, renderer={r_label}, technical_audit_passed={audit_ok})."
    )

    frozen_c = discovery["constraints"].get("frozen") or {}
    dur_min = ev_payload.get("duration_minutes")
    if dur_min is None:
        dur_min = frozen_c.get("duration_minutes")

    ctx: dict[str, Any] = {
        "case_id": contract_spec["case_id"],
        "generation_id": generation_id,
        "task_mode": str(discovery["constraints"].get("task_mode") or "from_scratch"),
        "desired_status": desired_status,
        "final_status": final_status,
        "is_unreviewed_draft": is_unreviewed_draft,
        "editable_deck_ready": editable_deck_ready,
        "audit_ok": audit_ok,
        "is_native_office_render": is_native_office_render,
        "native_render_status": native_render_status,
        "used_fallback_master": bool(ev_payload.get("used_fallback_master")),
        "renderer_kind": r_label,
        "output_pptx": str(output_pptx),
        "starting_deck_pptx": str(discovery.get("starting_deck_pptx") or ""),
        "template_inherited_from": str(ev_payload.get("template_inherited_from") or ""),
        "native_pdf": native_pdf,
        "geometry_pdf": geom_pdf,
        "best_pdf": best_pdf,
        "png_dir": str(r_prov.get("png_dir") or "") if not render_pending else "",
        "png_paths": list(r_prov.get("png_paths") or []) if not render_pending else [],
        "overview_grid_png": str(r_prov.get("overview_grid_png") or "") if not render_pending else "",
        "evidence_json": str(evidence_json),
        "evidence_md": str(evidence_md),
        "audit_report_json": str((render_audit or {}).get("report_path") or "") if not render_pending else "",
        "deck_title": str(ev_payload.get("deck_title") or paper_bundle.get("primary_title") or ""),
        "primary_title": str(paper_bundle.get("primary_title") or ""),
        "audience": str(ev_payload.get("audience") or discovery["constraints"].get("audience") or ""),
        "language": str(discovery["constraints"].get("language") or "zh"),
        "duration_minutes": dur_min,
        "estimated_speaking_minutes": ev_payload.get("estimated_speaking_minutes"),
        "total_allocated_seconds": ev_payload.get("total_allocated_seconds"),
        "slide_count": int(ev_payload.get("slide_count") or 0),
        "figure_count": len(paper_bundle.get("figures") or []),
        "table_count": len(paper_bundle.get("tables") or []),
        "summary_str": summary_str,
        "sources_list": sources_list,
        "uncertainty_list": uncertainty_list,
        "change_records": change_records,
        "slides_list": list(ev_payload.get("slides") or []),
        "original_to_final_slide_map": list(ev_payload.get("original_to_final_slide_map") or []),
        "completion_breakdown": completion_breakdown,
        "deliverables_summary": deliverables_summary,
        "render_version_record": render_version_record,
        "editable_presentation": editable_pres_obj,
    }

    protected_pointers: set[str] = {"/case_id", "/status"}
    raw_contract = contract_spec.get("raw_contract")
    root_schema = raw_contract if isinstance(raw_contract, dict) else None
    resolved_root = _effective_object_view(root_schema, root_schema) if root_schema else {}

    # Support root-level `oneOf`/`anyOf` status-discriminated closed branches!
    active_root_view = resolved_root
    for comb in ("oneOf", "anyOf"):
        if isinstance(active_root_view.get(comb), list) and active_root_view[comb] and not active_root_view.get("properties"):
            active_root_view = select_matching_union_branch(
                active_root_view[comb], root_schema, desired_status=desired_status
            )
            break

    raw_props = active_root_view.get("properties", {}) if isinstance(active_root_view.get("properties"), dict) else {}
    req_top = set(active_root_view.get("required") or contract_spec.get("required_keys") or [])
    allows_extra_top = (active_root_view.get("additionalProperties", True) is not False) and contract_spec.get("allows_extra_top_keys", True)

    target_keys: list[str] = []
    for k in list(raw_props.keys()) + list(contract_spec.get("initial_fields", {}).keys()):
        if k not in target_keys:
            if (not raw_props) or (k in raw_props) or allows_extra_top:
                target_keys.append(k)

    patch: dict[str, Any] = {}
    for key in target_keys:
        if key == "case_id":
            continue
        p_sch = raw_props.get(key, {})
        default_val = (contract_spec.get("initial_fields") or {}).get(key)
        ptr = f"/{_escape_json_pointer_token(key)}"
        if key == "status" and not p_sch:
            patch[key] = final_status
        else:
            val_proj = _project_schema_node(key, p_sch, root_schema, default_val, ctx, ptr, protected_pointers)
            if val_proj == "" and key not in req_top:
                continue
            patch[key] = val_proj

    if allows_extra_top:
        patch.setdefault("status", final_status)
        patch.setdefault("generation_id", generation_id)
        patch.setdefault("summary", summary_str)
        patch.setdefault("completion_breakdown", completion_breakdown)
        patch.setdefault("deliverables", deliverables_summary)
        patch.setdefault("editable_presentation", editable_pres_obj)
        patch.setdefault("slide_evidence_map", ctx["slides_list"])
        patch.setdefault("render_and_version_record", render_version_record)
        patch.setdefault("sources", sources_list)
        patch.setdefault("uncertainty", uncertainty_list)
        patch.setdefault("change_records", change_records)
        protected_pointers.update({
            "/generation_id",
            "/completion_breakdown",
            "/deliverables",
            "/editable_presentation",
            "/render_and_version_record",
        })

    return patch, sorted(protected_pointers)


def _next_generation_dir(work_dir: Path) -> tuple[str, Path]:
    staging_root = work_dir / "staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    counter_file = staging_root / "latest_generation.json"
    seq = 1
    if counter_file.is_file():
        try:
            seq = int(json.loads(counter_file.read_text(encoding="utf-8")).get("last_seq", 0)) + 1
        except Exception:
            seq = 1
    gen_id = f"gen_{seq:03d}"
    gen_dir = staging_root / gen_id
    gen_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(counter_file, {"last_seq": seq, "latest_generation_id": gen_id, "updated_at": utc_now_iso()})
    return gen_id, gen_dir


def _quarantine_prior_render_artifacts(output_dir: Path, backup_dir: Path, stem: str) -> None:
    """Move stale prior-generation PDF/PNG/report artifacts out of `output_dir` before a new generation renders."""
    if backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)
    backup_dir.mkdir(parents=True, exist_ok=True)
    for fname in (f"{stem}.pdf", f"geometry_preview_{stem}.pdf", "render_and_audit_report.json"):
        fp = output_dir / fname
        if fp.is_file():
            fp.replace(backup_dir / fname)
    prev_dir = output_dir / "previews"
    if prev_dir.is_dir():
        b_prev = backup_dir / "previews"
        b_prev.mkdir(parents=True, exist_ok=True)
        for p in prev_dir.glob("*.png"):
            p.replace(b_prev / p.name)
        crops_d = prev_dir / "flagged_crops"
        if crops_d.is_dir():
            shutil.rmtree(crops_d, ignore_errors=True)


def _persist_prose_patch(
    patch_path: Path,
    persistent_path: Path,
    protected_pointers: set[str],
) -> None:
    """Save non-reserved user/agent prose overrides so subsequent rebuilds retain custom prose."""
    try:
        raw = json.loads(patch_path.read_text(encoding="utf-8"))
    except Exception:
        return
    if not isinstance(raw, dict):
        return

    existing: dict[str, Any] = {}
    if persistent_path.is_file():
        try:
            loaded = json.loads(persistent_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}

    if isinstance(raw.get("patches"), list) and all(isinstance(e, dict) and "path" in e for e in raw["patches"]):
        kept_list = list(existing.get("patches") or []) if isinstance(existing.get("patches"), list) else []
        by_path = {str(e["path"]): e for e in kept_list if isinstance(e, dict) and "path" in e}
        for entry in raw["patches"]:
            ptr = str(entry["path"])
            norm_ptr = ptr if ptr.startswith("/") else f"/{ptr}"
            if norm_ptr in protected_pointers:
                continue
            by_path[norm_ptr] = {"path": norm_ptr, "value": entry.get("value")}
        if by_path:
            atomic_write_json(persistent_path, {"patches": list(by_path.values())})
        return

    merged = {k: v for k, v in existing.items() if k != "patches"}
    for k, v in raw.items():
        if k == "_note":
            continue
        ptr = f"/{_escape_json_pointer_token(k)}"
        if ptr in protected_pointers:
            continue
        merged[k] = v
    if merged:
        atomic_write_json(persistent_path, merged)


def run_pipeline(
    case_path: Path | None,
    work_dir: Path,
    output_dir: Path,
    spec_path: Path | None = None,
    extract_only: bool = False,
    overwrite_draft: bool = False,
) -> dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    result_json = output_dir / "result.json"

    # Step 1: Immediate stdlib checkpoint BEFORE heavy imports or spec checks
    contract_spec = inspect_case_contract(case_path)
    if not result_json.is_file():
        init_checkpoint(contract_spec, result_json, note="Immediate contract_guard checkpoint at pipeline start.")

    if spec_path is not None and not spec_path.is_file():
        return {
            "status": "spec_not_found",
            "case_id": contract_spec["case_id"],
            "blocking": [{"pointer": "--spec", "message": f"Requested --spec file does not exist: {spec_path}"}],
            "actions": ["Pass an existing deck_spec.json path (e.g., /app/work/deck_spec.json)."],
            "audit_passed": False,
            "editable_deck_ready": False,
            "native_render_completed": False,
            "schema_valid": True,
            "task_completed": False,
            "unresolved_required_fields": [],
            "schema_warnings": [],
        }

    from paper_extractor import extract_paper_bundle
    from render_and_audit import render_and_audit_pipeline
    from template_and_deck_builder import (
        build_editable_deck,
        generate_baseline_deck_spec,
        load_and_validate_deck_spec,
        verify_saved_pptx_integrity,
    )

    # Step 2: Four-tier deterministic input & constraint discovery (honoring optional discovery_override.json)
    override_path = work_dir / "discovery_override.json"
    discovery = discover_presentation_inputs(
        case_path,
        override_path=override_path if override_path.is_file() else None,
    )
    atomic_write_json(
        work_dir / "discovered_inputs.json",
        {k: v for k, v in discovery.items() if k != "contract_spec"},
    )

    # Step 3: Fingerprinted paper extraction (keyed on files + sha256 + dpi + OCR config + document catalog)
    paper_ev_json = work_dir / "paper_evidence.json"
    expected_fp = _compute_extraction_fingerprint(
        discovery["paper_files"],
        discovery["supplementary_files"],
        dpi=300,
        ocr_tool=discovery["runtime_tools"].get("ocr_tool"),
        document_catalog=discovery.get("document_catalog"),
    )
    reuse_cache = False
    if paper_ev_json.is_file():
        try:
            cached = json.loads(paper_ev_json.read_text(encoding="utf-8"))
            if _cached_evidence_valid(cached, expected_fp):
                paper_bundle = cached
                reuse_cache = True
        except Exception:
            reuse_cache = False

    if not reuse_cache:
        paper_bundle = extract_paper_bundle(
            discovery["paper_files"],
            work_dir=work_dir,
            supplementary_files=discovery["supplementary_files"],
            ocr_tool=discovery["runtime_tools"].get("ocr_tool"),
            document_catalog=discovery.get("document_catalog"),
        )
        paper_bundle["cache_fingerprint"] = expected_fp
        atomic_write_json(paper_ev_json, paper_bundle)

    # Step 4: Fingerprinted PPTX inspection (no redundant re-hashing/media re-export on local rebuilds!)
    tmpl_profile: dict[str, Any] | None = None
    if discovery["template_pptx"] and Path(discovery["template_pptx"]).is_file():
        try:
            tmpl_profile = _load_or_inspect_pptx_cached(
                Path(discovery["template_pptx"]),
                work_dir / "template_profile.json",
            )
        except Exception as exc:
            paper_bundle.setdefault("uncertainty", []).append({
                "issue_type": "template_inspection_error",
                "source": discovery["template_pptx"],
                "detail": f"Template inspection failed ({exc}); builder will attempt fallback.",
            })

    start_profile: dict[str, Any] | None = None
    if discovery["starting_deck_pptx"] and Path(discovery["starting_deck_pptx"]).is_file():
        try:
            start_profile = _load_or_inspect_pptx_cached(
                Path(discovery["starting_deck_pptx"]),
                work_dir / "starting_deck_diagnosis.json",
                media_out_dir=work_dir / "starting_deck_media",
            )
        except Exception as exc:
            paper_bundle.setdefault("uncertainty", []).append({
                "issue_type": "starting_deck_inspection_error",
                "source": discovery["starting_deck_pptx"],
                "detail": f"Starting deck inspection failed ({exc}).",
            })

    task_summary = _build_compact_task_summary(
        case_id=contract_spec["case_id"],
        discovery=discovery,
        paper_bundle=paper_bundle,
        tmpl_profile=tmpl_profile,
        start_profile=start_profile,
    )
    task_summary_path = work_dir / "task_summary.json"
    atomic_write_json(task_summary_path, task_summary)

    draft_spec_path = work_dir / "draft_deck_spec.json"
    if extract_only:
        draft_created = False
        if (not draft_spec_path.is_file()) or overwrite_draft:
            draft_spec = generate_baseline_deck_spec(
                paper_bundle=paper_bundle,
                constraints=discovery["constraints"],
                template_profile=tmpl_profile,
                starting_deck_profile=start_profile,
            )
            atomic_write_json(draft_spec_path, draft_spec)
            draft_created = True
        return {
            "case_id": contract_spec["case_id"],
            "stage": "extracted_and_inspected",
            "extraction_cache_hit": reuse_cache,
            "draft_created_or_refreshed": draft_created,
            "task_mode": discovery["constraints"]["task_mode"],
            "task_summary_json": str(task_summary_path),
            "task_summary": task_summary,
            "runtime_tools": discovery["runtime_tools"],
            "paper_status": paper_bundle.get("status"),
            "paper_evidence_json": str(paper_ev_json),
            "template_profile_json": str(work_dir / "template_profile.json") if tmpl_profile else None,
            "starting_deck_diagnosis_json": str(work_dir / "starting_deck_diagnosis.json") if start_profile else None,
            "draft_deck_spec_json": str(draft_spec_path),
            "recommended_authored_spec_path": str(work_dir / "deck_spec.json"),
            "result_checkpoint_json": str(result_json),
        }

    # Step 5: Unified pre-build plan validation BEFORE mutating `/app/output/`!
    is_unreviewed_draft = (spec_path is None)
    if spec_path is not None:
        active_spec_path = spec_path
        val_res = load_and_validate_deck_spec(
            spec_path,
            constraints=discovery["constraints"],
            starting_deck_profile=start_profile,
            paper_bundle=paper_bundle,
            is_recovery_draft=False,
        )
        if not val_res["valid"] or val_res["normalized_spec"] is None:
            return {
                "status": "spec_validation_failed",
                "case_id": contract_spec["case_id"],
                "active_deck_spec_json": str(active_spec_path),
                "blocking": val_res["blocking"],
                "warnings": val_res["warnings"],
                "actions": val_res["actions"],
                "note": "Prior deliverables in output_dir were preserved untouched.",
                "audit_passed": False,
                "editable_deck_ready": False,
                "native_render_completed": False,
                "schema_valid": True,
                "task_completed": False,
                "unresolved_required_fields": [],
                "schema_warnings": [],
            }
        deck_spec = val_res["normalized_spec"]
    else:
        if draft_spec_path.is_file() and not overwrite_draft:
            raw_draft = json.loads(draft_spec_path.read_text(encoding="utf-8"))
        else:
            raw_draft = generate_baseline_deck_spec(
                paper_bundle=paper_bundle,
                constraints=discovery["constraints"],
                template_profile=tmpl_profile,
                starting_deck_profile=start_profile,
            )
            atomic_write_json(draft_spec_path, raw_draft)
        active_spec_path = draft_spec_path
        val_res = load_and_validate_deck_spec(
            raw_draft,
            constraints=discovery["constraints"],
            starting_deck_profile=start_profile,
            paper_bundle=paper_bundle,
            is_recovery_draft=True,
        )
        deck_spec = val_res["normalized_spec"] if (val_res["valid"] and val_res["normalized_spec"]) else raw_draft

    # Step 6: Staged Generation Build -> Verify PPTX Integrity -> Coherent Atomic Publish!
    gen_id, gen_dir = _next_generation_dir(work_dir)
    output_pptx = _resolve_output_pptx_path(output_dir, discovery["constraints"].get("requested_output_pptx"))
    ev_json = output_dir / "slide_evidence_map.json"
    ev_md = output_dir / "slide_evidence_map.md"

    staged_pptx = gen_dir / output_pptx.name
    staged_ev_json = gen_dir / "slide_evidence_map.json"
    staged_ev_md = gen_dir / "slide_evidence_map.md"

    ev_payload = build_editable_deck(
        deck_spec=deck_spec,
        output_pptx=staged_pptx,
        evidence_map_json=staged_ev_json,
        evidence_map_md=staged_ev_md,
        template_pptx=Path(discovery["template_pptx"]) if discovery["template_pptx"] else None,
        starting_deck_pptx=Path(discovery["starting_deck_pptx"]) if discovery["starting_deck_pptx"] else None,
        paper_bundle=paper_bundle,
        constraints=discovery["constraints"],
        strict_authored_spec=(spec_path is not None),
    )
    ev_payload["generation_id"] = gen_id

    reopen_check = verify_saved_pptx_integrity(staged_pptx)
    if not reopen_check["passed"]:
        return {
            "status": "staged_pptx_integrity_failed",
            "case_id": contract_spec["case_id"],
            "generation_id": gen_id,
            "package_errors": reopen_check["errors"],
            "note": "Staged PPTX failed reopen/integrity verification; prior output_dir deliverables preserved untouched.",
            "audit_passed": False,
            "editable_deck_ready": False,
            "native_render_completed": False,
            "schema_valid": True,
            "task_completed": False,
            "unresolved_required_fields": [],
            "schema_warnings": [],
        }

    # Rewrite `pptx_path` in `ev_payload` to final `output_pptx` and publish `(pptx, ev_json, ev_md)` atomically!
    ev_payload["pptx_path"] = str(output_pptx)
    atomic_write_json(staged_ev_json, ev_payload)

    # Quarantine any stale prior-generation PDF/PNGs so `/app/output/` never mixes generations!
    _quarantine_prior_render_artifacts(output_dir, gen_dir / "prior_render_backup", output_pptx.stem)

    tmp_pub_pptx = output_dir / f".tmp_{gen_id}_{output_pptx.name}"
    shutil.copy2(staged_pptx, tmp_pub_pptx)
    tmp_pub_pptx.replace(output_pptx)
    atomic_write_json(ev_json, ev_payload)
    tmp_pub_md = output_dir / f".tmp_{gen_id}_slide_evidence_map.md"
    shutil.copy2(staged_ev_md, tmp_pub_md)
    tmp_pub_md.replace(ev_md)

    # Publish early pre-render `result.json` (preserving authored vs draft identity accurately!)
    pre_render_patch, protected_ptrs = _build_contract_patch(
        contract_spec=contract_spec,
        discovery=discovery,
        paper_bundle=paper_bundle,
        ev_payload=ev_payload,
        render_audit=None,
        output_pptx=output_pptx,
        evidence_json=ev_json,
        evidence_md=ev_md,
        generation_id=gen_id,
        is_unreviewed_draft=is_unreviewed_draft,
        render_pending=True,
        tmpl_profile=tmpl_profile,
        start_profile=start_profile,
    )
    pre_patch_path = gen_dir / "pre_render_result_patch.json"
    atomic_write_json(pre_patch_path, pre_render_patch)
    finalize_result(
        case_path,
        result_json,
        patch_path=pre_patch_path,
        output_root=output_dir,
        is_pipeline_authority=True,
        protected_pointers=protected_ptrs,
    )

    # Step 7: Render PDF/PNG previews + Independent Native PDF & Occurrence-Level Audit for `gen_id`
    base_tmpl = Path(discovery["template_pptx"]) if discovery["template_pptx"] else (
        Path(discovery["starting_deck_pptx"]) if discovery["starting_deck_pptx"] else None
    )
    render_audit = render_and_audit_pipeline(
        pptx_path=output_pptx,
        output_dir=output_dir,
        evidence_map_path=ev_json,
        paper_evidence_path=paper_ev_json,
        template_pptx=base_tmpl,
        constraints=discovery["constraints"],
        runtime_tools=discovery["runtime_tools"],
    )
    render_audit["generation_id"] = gen_id
    if render_audit.get("report_path"):
        atomic_write_json(Path(render_audit["report_path"]), {k: v for k, v in render_audit.items() if k != "report_path"})

    # Step 8: Publish final `auto_result_patch.json`, save `protected_pipeline_pointers.json`, and re-apply persistent agent prose!
    auto_patch, protected_ptrs = _build_contract_patch(
        contract_spec=contract_spec,
        discovery=discovery,
        paper_bundle=paper_bundle,
        ev_payload=ev_payload,
        render_audit=render_audit,
        output_pptx=output_pptx,
        evidence_json=ev_json,
        evidence_md=ev_md,
        generation_id=gen_id,
        is_unreviewed_draft=is_unreviewed_draft,
        render_pending=False,
        tmpl_profile=tmpl_profile,
        start_profile=start_profile,
    )
    auto_patch_path = work_dir / "auto_result_patch.json"
    atomic_write_json(auto_patch_path, auto_patch)
    atomic_write_json(work_dir / "protected_pipeline_pointers.json", {"generation_id": gen_id, "protected_pointers": protected_ptrs})

    fin_auto = finalize_result(
        case_path,
        result_json,
        patch_path=auto_patch_path,
        output_root=output_dir,
        is_pipeline_authority=True,
        protected_pointers=protected_ptrs,
    )

    # Re-apply persistent agent-authored prose fields (if previously finalized) without touching protected pipeline facts!
    persistent_prose = work_dir / "persistent_prose_patch.json"
    if persistent_prose.is_file():
        fin_prose = finalize_result(
            case_path,
            result_json,
            patch_path=persistent_prose,
            output_root=output_dir,
            is_pipeline_authority=False,
            protected_pointers=protected_ptrs,
        )
        if fin_prose.get("status") == "finalized":
            fin_auto = fin_prose

    r_prov = render_audit["render_provenance"]
    return {
        "status": "built_and_audited",
        "case_id": contract_spec["case_id"],
        "generation_id": gen_id,
        "task_mode": discovery["constraints"]["task_mode"],
        "paper_status": paper_bundle.get("status"),
        "blocking_discovery_issues": discovery.get("blocking_discovery_issues", []),
        "paper_evidence_json": str(paper_ev_json),
        "task_summary_json": str(task_summary_path),
        "template_profile_json": str(work_dir / "template_profile.json") if tmpl_profile else None,
        "starting_deck_diagnosis_json": str(work_dir / "starting_deck_diagnosis.json") if start_profile else None,
        "active_deck_spec_json": str(active_spec_path),
        "spec_warnings": val_res.get("warnings", []),
        "output_pptx": str(output_pptx),
        "editable_deck_ready": True,
        "native_rendered_pdf": r_prov.get("native_office_pdf_path"),
        "geometry_preview_pdf": r_prov.get("geometry_preview_pdf_path"),
        "rendered_pdf": r_prov.get("pdf_path"),
        "overview_grid_png": r_prov.get("overview_grid_png"),
        "flagged_crops": render_audit.get("flagged_crops", []),
        "preview_png_count": len(r_prov.get("png_paths", [])),
        "renderer_kind": r_prov.get("renderer_kind"),
        "native_render_status": r_prov.get("native_render_status"),
        "native_render_completed": bool(r_prov.get("is_native_office_render")),
        "office_renderer_available": bool(r_prov.get("office_renderer_available")),
        "slide_evidence_map_json": str(ev_json),
        "audit_passed": render_audit["passed"],
        "technical_audit_passed": render_audit["passed"],
        "issues": render_audit["issues"],
        "audit_issues": render_audit["issues"],
        "slide_repair_index": render_audit.get("slide_repair_index", {}),
        "result_json": fin_auto["result_path"],
        "schema_valid": fin_auto.get("schema_valid", len(fin_auto.get("schema_warnings", [])) == 0),
        "task_completed": fin_auto.get("task_completed", False),
        "unresolved_required_fields": fin_auto["unresolved_required_fields"],
        "schema_warnings": fin_auto.get("schema_warnings", []),
    }


def _pipeline_exit_code(res: dict[str, Any]) -> int:
    """Strict exit code reflecting spec errors, audit failures, unresolved fields, and broken renders."""
    if res.get("status") in ("spec_not_found", "spec_validation_failed", "staged_pptx_integrity_failed"):
        return 2
    if not res.get("editable_deck_ready"):
        return 2
    if res.get("schema_warnings") or res.get("unresolved_required_fields"):
        return 2
    if res.get("blocking_discovery_issues"):
        return 2
    if res.get("office_renderer_available") and not res.get("native_render_completed"):
        return 2
    if res.get("paper_status") == "ok" and not res.get("audit_passed"):
        return 2
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Unified Academic Paper-to-PPTX Toolkit v3.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_exi = sub.add_parser("extract-and-inspect", help="Action 1: checkpoint + discover + extract paper + inspect PPTX + task_summary")
    p_exi.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_exi.add_argument("--work", type=Path, default=Path("/app/work"))
    p_exi.add_argument("--output", type=Path, default=Path("/app/output"))
    p_exi.add_argument("--overwrite-draft", action="store_true", help="Explicitly regenerate draft_deck_spec.json")

    p_qry = sub.add_parser("query-evidence", help="Search extracted paper_evidence.json by visual ID, page, section, or doc_id")
    p_qry.add_argument("--work", type=Path, default=Path("/app/work"))
    p_qry.add_argument("--visual-id", type=str, default=None)
    p_qry.add_argument("--page", type=int, default=None)
    p_qry.add_argument("--section", type=str, default=None)
    p_qry.add_argument("--doc-id", type=str, default=None)

    p_run = sub.add_parser("run", help="End-to-end extract -> inspect -> validate -> staged build -> render -> audit -> result.json")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))
    p_run.add_argument("--spec", type=Path, default=None, help="Optional authored deck_spec.json")

    # NOTE: `--spec` is validated AFTER `init_checkpoint` so missing `--spec` never exits before writing result.json!
    p_bld = sub.add_parser("build-deck", help="Action 3/4: validate & stage deck_spec.json, render previews, audit, and update result.json")
    p_bld.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_bld.add_argument("--spec", type=Path, default=None, help="Path to authored deck_spec.json (defaults to <work>/deck_spec.json)")
    p_bld.add_argument("--work", type=Path, default=Path("/app/work"))
    p_bld.add_argument("--output", type=Path, default=Path("/app/output"))

    p_ext = sub.add_parser("extract-paper", help="Extract structured sections, 300 DPI figures/tables, and occurrence-level numbers")
    p_ext.add_argument("--input", nargs="+", required=True)
    p_ext.add_argument("--work", type=Path, required=True)
    p_ext.add_argument("--dpi", type=int, default=300)

    p_ins = sub.add_parser("inspect-template", help="Inspect slide masters, layouts, placeholders, charts, groups, and existing slides")
    p_ins.add_argument("--pptx", type=Path, required=True)
    p_ins.add_argument("--out", type=Path, required=True)
    p_ins.add_argument("--media-dir", type=Path, default=None)

    p_aud = sub.add_parser("audit", help="Render PDF/PNG previews and run scientific/technical audit")
    p_aud.add_argument("--pptx", type=Path, required=True)
    p_aud.add_argument("--output", type=Path, required=True)
    p_aud.add_argument("--evidence-map", type=Path, default=None)
    p_aud.add_argument("--paper-evidence", type=Path, default=None)
    p_aud.add_argument("--template", type=Path, default=None)
    p_aud.add_argument("--target-slides", type=int, default=None)

    p_fin = sub.add_parser("finalize", help="Validate & merge persistent prose agent_patch.json into /app/output/result.json")
    p_fin.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_fin.add_argument("--result", type=Path, default=Path("/app/output/result.json"))
    p_fin.add_argument("--patch-if-present", type=Path, default=Path("/app/work/agent_patch.json"))
    p_fin.add_argument("--output-root", type=Path, default=Path("/app/output"))
    p_fin.add_argument("--work", type=Path, default=Path("/app/work"))

    sub.add_parser("self-check", help="Import all runtime modules, check Python 3.10 f-string compatibility, and report tools")

    args = ap.parse_args()

    if args.cmd == "extract-and-inspect":
        res = run_pipeline(args.case, args.work, args.output, spec_path=None, extract_only=True, overwrite_draft=args.overwrite_draft)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if not res["task_summary"].get("blocking_discovery_issues") else 2

    if args.cmd == "query-evidence":
        from paper_extractor import query_paper_evidence
        ev_p = args.work / "paper_evidence.json"
        if not ev_p.is_file():
            print(json.dumps({"error": f"paper_evidence.json not found in {args.work}; run extract-and-inspect first."}, ensure_ascii=False))
            return 2
        bundle = json.loads(ev_p.read_text(encoding="utf-8"))
        qres = query_paper_evidence(bundle, visual_id=args.visual_id, page=args.page, section_query=args.section, doc_id=args.doc_id)
        print(json.dumps(qres, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "run":
        res = run_pipeline(args.case, args.work, args.output, spec_path=args.spec)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return _pipeline_exit_code(res)

    if args.cmd == "build-deck":
        args.work.mkdir(parents=True, exist_ok=True)
        args.output.mkdir(parents=True, exist_ok=True)
        result_json = args.output / "result.json"
        contract_spec = inspect_case_contract(args.case)
        if not result_json.is_file():
            init_checkpoint(contract_spec, result_json, note="Immediate contract_guard checkpoint on build-deck.")

        eff_spec = args.spec if args.spec is not None else (args.work / "deck_spec.json")
        if not eff_spec.is_file():
            err_obj = {
                "status": "spec_not_found",
                "case_id": contract_spec["case_id"],
                "result_checkpoint_json": str(result_json),
                "blocking": [{"pointer": "--spec", "message": f"Authored deck_spec.json not found at {eff_spec}."}],
                "actions": [f"Create authored plan at {args.work / 'deck_spec.json'} or pass --spec <path>."],
            }
            print(json.dumps(err_obj, ensure_ascii=False, indent=2))
            return 2

        res = run_pipeline(args.case, args.work, args.output, spec_path=eff_spec)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return _pipeline_exit_code(res)

    if args.cmd == "extract-paper":
        from paper_extractor import extract_paper_bundle
        bundle = extract_paper_bundle(args.input, args.work, dpi=args.dpi)
        print(json.dumps({
            "status": bundle["status"],
            "primary_title": bundle["primary_title"],
            "documents": len(bundle["documents"]),
            "sections": len(bundle["sections"]),
            "figures": len(bundle["figures"]),
            "tables": len(bundle["tables"]),
            "verbatim_numbers": len(bundle["verbatim_numbers"]),
            "output_json": str(args.work / "paper_evidence.json"),
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "inspect-template":
        from template_and_deck_builder import inspect_pptx_file
        info = inspect_pptx_file(args.pptx, media_out_dir=args.media_dir)
        atomic_write_json(args.out, info)
        print(json.dumps({
            "pptx_path": info["pptx_path"],
            "aspect_ratio_label": info["aspect_ratio_label"],
            "master_count": info["master_count"],
            "layout_count": info["layout_count"],
            "existing_slide_count": info["existing_slide_count"],
            "output_json": str(args.out),
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "audit":
        from render_and_audit import render_and_audit_pipeline
        constraints = {"exact_slide_count": args.target_slides, "frozen": {"exact_slide_count": args.target_slides}} if args.target_slides else {}
        rep = render_and_audit_pipeline(
            pptx_path=args.pptx,
            output_dir=args.output,
            evidence_map_path=args.evidence_map,
            paper_evidence_path=args.paper_evidence,
            template_pptx=args.template,
            constraints=constraints,
        )
        print(json.dumps({
            "passed": rep["passed"],
            "renderer_kind": rep["render_provenance"]["renderer_kind"],
            "native_render_status": rep["render_provenance"]["native_render_status"],
            "issues": rep["issues"],
            "slide_repair_index": rep["slide_repair_index"],
            "report_path": rep["report_path"],
        }, ensure_ascii=False, indent=2))
        return 0 if rep["passed"] else 2

    if args.cmd == "finalize":
        prot_ptrs: set[str] = {"/case_id", "/status"}
        prot_file = args.work / "protected_pipeline_pointers.json"
        if prot_file.is_file():
            try:
                loaded_p = json.loads(prot_file.read_text(encoding="utf-8")).get("protected_pointers", [])
                prot_ptrs.update(str(x) for x in loaded_p)
            except Exception:
                pass
        patch_p = args.patch_if_present if (args.patch_if_present and args.patch_if_present.is_file()) else None
        res = finalize_result(
            args.case,
            args.result,
            patch_path=patch_p,
            output_root=args.output_root,
            is_pipeline_authority=False,
            protected_pointers=prot_ptrs,
        )
        if patch_p is not None and res["status"] == "finalized" and not res["schema_warnings"]:
            _persist_prose_patch(patch_p, args.work / "persistent_prose_patch.json", prot_ptrs)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] == "finalized" and not res["schema_warnings"] and not res["unresolved_required_fields"] else 2

    if args.cmd == "self-check":
        import pptx
        try:
            import pymupdf as fz
        except ImportError:
            import fitz as fz  # type: ignore
        from PIL import Image as _Im

        # Import EVERY runtime module in the package to prove zero import-time SyntaxError/ImportError!
        import contract_guard as _cg
        import paper_extractor as _pe
        import render_and_audit as _ra
        import template_and_deck_builder as _tdb

        compat = verify_python310_fstring_compatibility(SCRIPT_DIR)
        res_manifest = _cg.load_resources_manifest([])
        tools = _cg.discover_runtime_tools(res_manifest)
        ok = bool(compat["compatible"])
        print(json.dumps({
            "status": "ok" if ok else "failed_compatibility",
            "python_version": sys.version.split()[0],
            "python_full_version": sys.version,
            "python310_fstring_compatible": compat["compatible"],
            "scanned_scripts": compat["scanned_files"],
            "compatibility_violations": compat["violations"],
            "runtime_modules_imported": [
                _cg.__name__,
                _pe.__name__,
                _tdb.__name__,
                _ra.__name__,
            ],
            "libraries": {
                "python_pptx": pptx.__version__,
                "pymupdf": getattr(fz, "__version__", "installed"),
                "pillow": getattr(_Im, "__version__", "installed"),
            },
            "runtime_tools": tools,
        }, ensure_ascii=False, indent=2))
        return 0 if ok else 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
