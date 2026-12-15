#!/usr/bin/env python3
"""Slide-Level Deep Structural Diff & Atomic Version Rollback Ledger (v4.0).

Key v4.0 upgrades (closing Codex v3 P0.1 & P0.2 findings):
1. Deep Semantic `_slide_content_signature`:
   - Covers `is_hidden`, `table_structures` (rows + `merge_spans`), `charts` (`categories`, `series`,
     `workbook_sha256`, `chart_xml_sha256`), `smartart_parts`, `internal_slide_links`, `images`
     (`sha256`, `crop`, `rotation_deg`, `group_path`), `notes_extra_graphics_count`, `rel_content_signature`,
     and per-shape `xml_sha256` + `rotation_deg` + `box_pt` (excluding only allowlisted slide-number counters).
2. Remap-Consistent Relative Order & Target-Template Conformance:
   - Maps `before_surviving_order` through `id_remap` consistently with `before_by_id`.
   - Separates `target_template_conformance` (against `target_template_pptx` when rebinding) from
     `starting_deck_master_drift` (against `before_pptx`), omitting layout hash change from content modification
     when a slide's content was cleanly rebound onto a distinct target template.
3. Validated Version Tags, Atomic Ledger Writes & Stale-Artifact Cleanup on Rollback:
   - Validates `version_tag` (`^[A-Za-z0-9._-]+$`), writes `version_ledger.json` atomically, archives diff/evidence/audit
     per version, and removes stale `slide_evidence_map.json` / `slide_diff_report.*` when rolling back to a baseline
     snapshot (such as `v0`) that had none.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from contract_guard import atomic_write_json
from source_ingestor import inspect_pptx

SAFE_VERSION_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_footer_shape_entry(shp: dict[str, Any], slide_height_pt: float) -> bool:
    p_type = str(shp.get("placeholder_type") or "")
    if any(k in p_type for k in ("FOOTER", "SLIDE_NUMBER", "DATE")):
        return True
    gpath = str(shp.get("group_path") or "")
    if "/" not in gpath and float(shp.get("top_pt", 0)) >= slide_height_pt * 0.90:
        return True
    return False


def _slide_content_signature(
    s_info: dict[str, Any],
    slide_height_pt: float = 540.0,
    ignore_layout_identity: bool = False,
) -> dict[str, Any]:
    non_footer_shapes = []
    for shp in s_info.get("shapes", []):
        if _is_footer_shape_entry(shp, slide_height_pt):
            continue
        non_footer_shapes.append({
            "shape_type": shp.get("shape_type", ""),
            "group_path": shp.get("group_path", shp.get("name", "")),
            "rotation_deg": shp.get("rotation_deg", 0.0),
            "box_pt": [
                round(float(shp.get("left_pt", 0)), 1),
                round(float(shp.get("top_pt", 0)), 1),
                round(float(shp.get("width_pt", 0)), 1),
                round(float(shp.get("height_pt", 0)), 1),
            ],
            "xml_sha256": "" if ignore_layout_identity else shp.get("xml_sha256", ""),
        })

    return {
        "is_hidden": bool(s_info.get("is_hidden", False)),
        "layout_name": "" if ignore_layout_identity else s_info.get("layout_name", ""),
        "layout_xml_sha256": "" if ignore_layout_identity else s_info.get("layout_xml_sha256", ""),
        "title": s_info.get("title", ""),
        "bullets": s_info.get("bullets", []),
        "table_structures": [
            {"rows": t.get("rows", []), "merge_spans": t.get("merge_spans", [])}
            for t in s_info.get("table_structures", [])
        ] or [{"rows": r, "merge_spans": []} for r in s_info.get("tables", [])],
        "charts": [
            {
                "chart_type": c.get("chart_type", ""),
                "categories": c.get("categories", []),
                "series": c.get("series", []),
                "workbook_sha256": c.get("workbook_sha256"),
                "chart_xml_sha256": c.get("chart_xml_sha256"),
            }
            for c in s_info.get("charts", [])
        ],
        "smartart_parts": s_info.get("smartart_parts", []),
        "internal_slide_links": s_info.get("internal_slide_links", []),
        "images": [
            {
                "sha256": img.get("sha256", ""),
                "crop": img.get("crop", [0, 0, 0, 0]),
                "rotation_deg": img.get("rotation_deg", 0.0),
                "group_path": img.get("group_path", ""),
            }
            for img in s_info.get("images", [])
        ],
        "image_sha256s": [img.get("sha256", "") for img in s_info.get("images", [])],
        "speaker_notes": s_info.get("speaker_notes", ""),
        "notes_extra_graphics_count": int(s_info.get("notes_extra_graphics_count", 0)),
        "shape_signatures": non_footer_shapes,
        "rel_content_signature": s_info.get("rel_content_signature", []),
    }


def _compute_master_comparison(ref_info: dict[str, Any], after_info: dict[str, Any]) -> dict[str, Any]:
    ref_m_hashes = [m["master_xml_sha256"] for m in ref_info["masters"]]
    aft_m_hashes = [m["master_xml_sha256"] for m in after_info["masters"]]
    ref_dep_hashes = [m.get("master_dependencies_sha256", "") for m in ref_info["masters"]]
    aft_dep_hashes = [m.get("master_dependencies_sha256", "") for m in after_info["masters"]]
    ref_t_hashes = [m["theme"].get("theme_sha256") for m in ref_info["masters"]]
    aft_t_hashes = [m["theme"].get("theme_sha256") for m in after_info["masters"]]
    ref_layouts = [l["name"] for l in ref_info["layouts"]]
    aft_layouts = [l["name"] for l in after_info["layouts"]]
    ref_l_hashes = [l.get("layout_xml_sha256", "") for l in ref_info["layouts"]]
    aft_l_hashes = [l.get("layout_xml_sha256", "") for l in after_info["layouts"]]
    return {
        "master_count_expected": ref_info["master_count"],
        "master_count_actual": after_info["master_count"],
        "masters_xml_matched": ref_m_hashes == aft_m_hashes,
        "master_dependencies_matched": ref_dep_hashes == aft_dep_hashes,
        "themes_matched": ref_t_hashes == aft_t_hashes,
        "layouts_matched": (ref_layouts == aft_layouts) and (ref_l_hashes == aft_l_hashes),
        "aspect_ratio_matched": ref_info["aspect_ratio"] == after_info["aspect_ratio"],
    }


def compute_deck_diff(
    before_pptx: Path,
    after_pptx: Path,
    edit_plan: dict[str, Any] | None = None,
    resolved_op_logs: list[dict[str, Any]] | None = None,
    slide_id_map: dict[int, int] | None = None,
    target_template_pptx: Path | None = None,
) -> dict[str, Any]:
    """Compute exact structural, content, geometry, chart/workbook, SmartArt, and template conformance diff."""
    before = inspect_pptx(before_pptx)
    after = inspect_pptx(after_pptx)
    h_pt = float(after.get("slide_height_pt", 540.0))

    rebound_to_distinct_template = bool(
        target_template_pptx and target_template_pptx.is_file() and target_template_pptx.resolve() != before_pptx.resolve()
    )

    vs_starting = _compute_master_comparison(before, after)
    starting_deck_master_drift = {
        "master_count_before": before["master_count"],
        "master_count_after": after["master_count"],
        "masters_xml_unchanged": vs_starting["masters_xml_matched"],
        "themes_unchanged": vs_starting["themes_matched"],
        "layouts_unchanged": vs_starting["layouts_matched"],
        "aspect_ratio_unchanged": vs_starting["aspect_ratio_matched"],
    }

    if rebound_to_distinct_template and target_template_pptx is not None:
        tpl_info = inspect_pptx(target_template_pptx)
        target_conformance = {
            "target_source": str(target_template_pptx.resolve()),
            "rebound_to_distinct_template": True,
            **_compute_master_comparison(tpl_info, after),
        }
        master_integrity = {
            **starting_deck_master_drift,
            "rebound_to_target_template": True,
            "target_template_conformance": target_conformance,
            "effective_template_preserved": (
                target_conformance["masters_xml_matched"]
                and target_conformance["themes_matched"]
                and target_conformance["layouts_matched"]
            ),
        }
    else:
        target_conformance = {
            "target_source": str(before_pptx.resolve()),
            "rebound_to_distinct_template": False,
            **vs_starting,
        }
        master_integrity = {
            **starting_deck_master_drift,
            "rebound_to_target_template": False,
            "target_template_conformance": target_conformance,
            "effective_template_preserved": (
                starting_deck_master_drift["masters_xml_unchanged"]
                and starting_deck_master_drift["themes_unchanged"]
                and starting_deck_master_drift["layouts_unchanged"]
            ),
        }

    sid_rationales: dict[int, list[str]] = {}
    op_rationales: list[dict[str, Any]] = []
    global_rationale = ""
    if resolved_op_logs:
        for rl in resolved_op_logs:
            rat = str(rl.get("rationale", "")).strip()
            if not rat:
                continue
            for k_sid in ("slide_id", "deleted_slide_id", "kept_slide_id", "merged_deleted_slide_id"):
                if rl.get(k_sid) is not None:
                    raw_sid = int(rl[k_sid])
                    mapped_sid = int((slide_id_map or {}).get(raw_sid, raw_sid))
                    sid_rationales.setdefault(mapped_sid, []).append(rat)
    if isinstance(edit_plan, dict):
        global_rationale = str(edit_plan.get("summary_rationale", edit_plan.get("rationale", ""))).strip()
        for op in edit_plan.get("operations", []):
            if isinstance(op, dict):
                raw_tsid = op.get("slide_id")
                mapped_tsid = int((slide_id_map or {}).get(int(raw_tsid), int(raw_tsid))) if raw_tsid is not None else None
                op_rationales.append({
                    "op": op.get("op"),
                    "target_slide": op.get("slide_number") or op.get("primary_slide") or op.get("position"),
                    "target_slide_id": mapped_tsid,
                    "rationale": str(op.get("rationale", "")).strip(),
                })

    id_remap = {int(k): int(v) for k, v in (slide_id_map or {}).items()}
    before_by_id = {int(id_remap.get(int(s["slide_id"]), int(s["slide_id"]))): s for s in before["slides"]}
    after_by_id = {int(s["slide_id"]): s for s in after["slides"]}

    common_ids = [sid for sid in after_by_id if sid in before_by_id]
    added_ids = [sid for sid in after_by_id if sid not in before_by_id]
    removed_ids = [sid for sid in before_by_id if sid not in after_by_id]

    def _lookup_rationale(old_num: int | None, new_num: int | None, sid: int) -> str:
        if sid in sid_rationales:
            return "; ".join(dict.fromkeys(sid_rationales[sid]))
        reasons = []
        for item in op_rationales:
            if item.get("target_slide_id") == sid and item["rationale"]:
                reasons.append(item["rationale"])
            elif old_num is not None and item.get("target_slide") == old_num and item["rationale"]:
                reasons.append(item["rationale"])
            elif new_num is not None and item.get("op") == "insert_slide" and item.get("target_slide") == new_num and item["rationale"]:
                reasons.append(item["rationale"])
        if reasons:
            return "; ".join(dict.fromkeys(reasons))
        return global_rationale or "Targeted revision"

    slides_added: list[dict[str, Any]] = []
    for sid in added_ids:
        s_new = after_by_id[sid]
        slides_added.append({
            "new_slide_number": s_new["slide_number"],
            "slide_id": sid,
            "layout_name": s_new["layout_name"],
            "title": s_new["title"],
            "bullet_count": len(s_new["bullets"]),
            "image_sha256s": [img["sha256"] for img in s_new["images"]],
            "rationale": _lookup_rationale(None, s_new["slide_number"], sid),
        })

    slides_removed: list[dict[str, Any]] = []
    for sid in removed_ids:
        s_old = before_by_id[sid]
        slides_removed.append({
            "old_slide_number": s_old["slide_number"],
            "slide_id": sid,
            "layout_name": s_old["layout_name"],
            "title": s_old["title"],
            "rationale": _lookup_rationale(s_old["slide_number"], None, sid),
        })

    slides_reordered: list[dict[str, Any]] = []
    slides_modified: list[dict[str, Any]] = []
    slides_untouched: list[dict[str, Any]] = []

    before_surviving_order = [
        int(id_remap.get(int(s["slide_id"]), int(s["slide_id"])))
        for s in before["slides"]
        if int(id_remap.get(int(s["slide_id"]), int(s["slide_id"]))) in after_by_id
    ]
    after_surviving_order = [int(s["slide_id"]) for s in after["slides"] if int(s["slide_id"]) in before_by_id]
    relative_order_changed = before_surviving_order != after_surviving_order

    compare_fields = (
        "is_hidden",
        "layout_name",
        "layout_xml_sha256",
        "title",
        "bullets",
        "table_structures",
        "charts",
        "smartart_parts",
        "internal_slide_links",
        "images",
        "speaker_notes",
        "notes_extra_graphics_count",
        "shape_signatures",
        "rel_content_signature",
    )

    for sid in common_ids:
        s_old = before_by_id[sid]
        s_new = after_by_id[sid]
        old_sig = _slide_content_signature(s_old, h_pt, ignore_layout_identity=rebound_to_distinct_template)
        new_sig = _slide_content_signature(s_new, h_pt, ignore_layout_identity=rebound_to_distinct_template)

        if s_old["slide_number"] != s_new["slide_number"]:
            slides_reordered.append({
                "slide_id": sid,
                "old_slide_number": s_old["slide_number"],
                "new_slide_number": s_new["slide_number"],
                "relative_permutation": relative_order_changed,
                "title": s_new["title"],
            })

        changed_fields: dict[str, Any] = {}
        for field_k in compare_fields:
            if old_sig[field_k] != new_sig[field_k]:
                changed_fields[field_k] = {
                    "before": old_sig[field_k],
                    "after": new_sig[field_k],
                }

        if changed_fields:
            slides_modified.append({
                "slide_id": sid,
                "old_slide_number": s_old["slide_number"],
                "new_slide_number": s_new["slide_number"],
                "changed_fields": list(changed_fields.keys()),
                "diff": changed_fields,
                "rationale": _lookup_rationale(s_old["slide_number"], s_new["slide_number"], sid),
            })
        else:
            slides_untouched.append({
                "slide_id": sid,
                "old_slide_number": s_old["slide_number"],
                "new_slide_number": s_new["slide_number"],
                "title": s_new["title"],
                "layout_rebound": (s_old["layout_xml_sha256"] != s_new["layout_xml_sha256"]) if rebound_to_distinct_template else False,
                "image_sha256s": new_sig["image_sha256s"],
            })

    return {
        "generated_at": utc_now_iso(),
        "before_pptx": str(before_pptx.resolve()),
        "before_sha256": sha256_file(before_pptx),
        "after_pptx": str(after_pptx.resolve()),
        "after_sha256": sha256_file(after_pptx),
        "slide_count_before": before["slide_count"],
        "slide_count_after": after["slide_count"],
        "starting_deck_master_drift": starting_deck_master_drift,
        "target_template_conformance": target_conformance,
        "master_integrity": master_integrity,
        "summary": {
            "added": len(slides_added),
            "removed": len(slides_removed),
            "reordered": len(slides_reordered),
            "modified": len(slides_modified),
            "untouched": len(slides_untouched),
            "relative_order_permuted": relative_order_changed,
        },
        "slides_added": slides_added,
        "slides_removed": slides_removed,
        "slides_reordered": slides_reordered,
        "slides_modified": slides_modified,
        "slides_untouched": slides_untouched,
    }


def format_diff_markdown(diff_report: dict[str, Any]) -> str:
    """Render `slide_diff_report.md` for human & reviewer inspection."""
    mi = diff_report["master_integrity"]
    tc = diff_report.get("target_template_conformance", {})
    sm = diff_report["summary"]
    lines = [
        "# Slide-Level Version Diff Report",
        "",
        f"- **Before**: `{Path(diff_report['before_pptx']).name}` ({diff_report['slide_count_before']} slides, sha256 `{diff_report['before_sha256'][:12]}`)",
        f"- **After**: `{Path(diff_report['after_pptx']).name}` ({diff_report['slide_count_after']} slides, sha256 `{diff_report['after_sha256'][:12]}`)",
        f"- **Target Template Conformance**: Source=`{Path(str(tc.get('target_source', 'starting_deck'))).name}`, Effective template preserved=`{mi.get('effective_template_preserved')}`, Themes matched=`{tc.get('themes_matched', mi.get('themes_unchanged'))}`, Layouts matched=`{tc.get('layouts_matched', mi.get('layouts_unchanged'))}`",
        f"- **Starting Deck Master Drift**: Masters unchanged=`{mi['masters_xml_unchanged']}`, Rebound to distinct template=`{mi.get('rebound_to_target_template', False)}`",
        f"- **Change Summary**: +{sm['added']} added | -{sm['removed']} removed | ~{sm['modified']} modified | <-> {sm['reordered']} shifted/reordered | ={sm['untouched']} untouched",
        "",
    ]

    if diff_report["slides_added"]:
        lines.append("## Added Slides")
        for a in diff_report["slides_added"]:
            lines.append(f"- **Slide {a['new_slide_number']}** (`id={a['slide_id']}`, layout `{a['layout_name']}`): **{a['title']}** — *{a['rationale']}*")
        lines.append("")

    if diff_report["slides_removed"]:
        lines.append("## Removed Slides")
        for r in diff_report["slides_removed"]:
            lines.append(f"- **Old Slide {r['old_slide_number']}** (`id={r['slide_id']}`): ~~{r['title']}~~ — *{r['rationale']}*")
        lines.append("")

    if diff_report["slides_modified"]:
        lines.append("## Modified Slides")
        for m in diff_report["slides_modified"]:
            lines.append(
                f"### Slide {m['old_slide_number']} -> {m['new_slide_number']} (`id={m['slide_id']}`) — Fields: `{', '.join(m['changed_fields'])}`"
            )
            lines.append(f"- **Rationale**: {m['rationale']}")
            for fk, fv in m["diff"].items():
                b_str = json.dumps(fv["before"], ensure_ascii=False) if not isinstance(fv["before"], str) else fv["before"]
                a_str = json.dumps(fv["after"], ensure_ascii=False) if not isinstance(fv["after"], str) else fv["after"]
                lines.append(f"  - `{fk}` before: `{b_str[:220]}`")
                lines.append(f"  - `{fk}` after : `{a_str[:220]}`")
            lines.append("")

    if diff_report["slides_reordered"]:
        lines.append("## Position Changes / Reordering")
        for ro in diff_report["slides_reordered"]:
            lines.append(f"- `id={ro['slide_id']}` (**{ro['title']}**): Slide {ro['old_slide_number']} -> Slide {ro['new_slide_number']}")
        lines.append("")

    if diff_report["slides_untouched"]:
        lines.append("## Untouched Content Slides")
        for u in diff_report["slides_untouched"]:
            lines.append(f"- Slide {u['old_slide_number']} -> {u['new_slide_number']} (`id={u['slide_id']}`): {u['title']}")
        lines.append("")

    return "\n".join(lines) + "\n"


def _validate_version_tag(raw_tag: str) -> str:
    tag = str(raw_tag).strip()
    if not SAFE_VERSION_TAG_RE.match(tag) or ".." in tag:
        raise ValueError(f"Invalid version_tag {raw_tag!r}; must match {SAFE_VERSION_TAG_RE.pattern} without '..'.")
    return tag


def record_version_snapshot(
    ledger_path: Path,
    pptx_path: Path,
    version_tag: str | None = None,
    parent_version: str | None = None,
    rationale: str = "",
    diff_report_path: Path | None = None,
    evidence_map_path: Path | None = None,
    audit_report_path: Path | None = None,
    source_bundle_path: Path | None = None,
    expected_template_pptx: Path | None = None,
    target_slide_count: int | None = None,
) -> dict[str, Any]:
    """Archive versioned `.pptx`, diff report, and evidence map snapshots in `versions/` and atomically update ledger."""
    ledger_dir = ledger_path.parent
    versions_dir = ledger_dir / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)

    if ledger_path.is_file():
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    else:
        ledger = {"active_version": None, "versions": []}

    existing_tags = {v["version"] for v in ledger["versions"]}
    if version_tag is not None:
        v_tag = _validate_version_tag(version_tag)
    else:
        v_tag = f"v{len(existing_tags)}"
    if v_tag in existing_tags:
        v_tag = _validate_version_tag(f"{v_tag}_{len(existing_tags)}_{int(dt.datetime.now(dt.timezone.utc).timestamp())}")

    snap_file = versions_dir / f"{v_tag}.pptx"
    shutil.copy2(pptx_path, snap_file)
    digest = sha256_file(snap_file)
    info = inspect_pptx(snap_file)

    versioned_diff_path = None
    versioned_diff_md_path = None
    if diff_report_path and diff_report_path.is_file():
        versioned_diff = versions_dir / f"diff_{parent_version or 'base'}_to_{v_tag}.json"
        shutil.copy2(diff_report_path, versioned_diff)
        versioned_diff_path = str(versioned_diff.resolve())
        md_cand = diff_report_path.with_suffix(".md")
        if md_cand.is_file():
            v_md = versions_dir / f"diff_{parent_version or 'base'}_to_{v_tag}.md"
            shutil.copy2(md_cand, v_md)
            versioned_diff_md_path = str(v_md.resolve())

    versioned_ev_path = None
    if evidence_map_path and evidence_map_path.is_file():
        versioned_ev = versions_dir / f"{v_tag}_evidence_map.json"
        shutil.copy2(evidence_map_path, versioned_ev)
        versioned_ev_path = str(versioned_ev.resolve())

    versioned_audit_path = None
    if audit_report_path and audit_report_path.is_file():
        versioned_aud = versions_dir / f"{v_tag}_audit_report.json"
        shutil.copy2(audit_report_path, versioned_aud)
        versioned_audit_path = str(versioned_aud.resolve())

    entry = {
        "version": v_tag,
        "parent_version": parent_version if parent_version is not None else ledger.get("active_version"),
        "timestamp": utc_now_iso(),
        "snapshot_pptx": str(snap_file.resolve()),
        "sha256": digest,
        "slide_count": info["slide_count"],
        "target_slide_count": target_slide_count,
        "rationale": rationale,
        "diff_report_json": versioned_diff_path,
        "diff_report_md": versioned_diff_md_path,
        "evidence_map_json": versioned_ev_path,
        "audit_report_json": versioned_audit_path,
        "source_bundle_json": str(source_bundle_path.resolve()) if (source_bundle_path and source_bundle_path.is_file()) else None,
        "expected_template_pptx": str(expected_template_pptx.resolve()) if (expected_template_pptx and expected_template_pptx.is_file()) else None,
    }
    ledger["versions"].append(entry)
    ledger["active_version"] = v_tag
    atomic_write_json(ledger_path, ledger)
    return entry


def rollback_to_version(
    ledger_path: Path,
    target_version: str,
    output_pptx: Path,
    sync_evidence_map: Path | None = None,
    sync_diff_dir: Path | None = None,
) -> dict[str, Any]:
    """Deterministically restore `output_pptx`, evidence map, and diff report (removing stale artifacts when absent on target)."""
    if not ledger_path.is_file():
        raise FileNotFoundError(f"Version ledger not found: {ledger_path}")
    target_version = _validate_version_tag(target_version)
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    match = next((v for v in ledger.get("versions", []) if v["version"] == target_version), None)
    if match is None:
        available = [v["version"] for v in ledger.get("versions", [])]
        raise ValueError(f"Version '{target_version}' not found in ledger. Available: {available}")

    snap = Path(match["snapshot_pptx"])
    if not snap.is_file():
        raise FileNotFoundError(f"Snapshot file missing: {snap}")

    actual_hash = sha256_file(snap)
    if actual_hash != match["sha256"]:
        raise RuntimeError(f"Snapshot integrity mismatch for {target_version}: expected {match['sha256']}, got {actual_hash}")

    out_dir = output_pptx.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(snap, output_pptx)

    # Synchronize evidence map (remove stale evidence map if target revision e.g. v0 had none!)
    ev_restored = False
    ev_removed_stale = False
    target_ev = sync_evidence_map or (out_dir / "slide_evidence_map.json")
    if match.get("evidence_map_json") and Path(str(match["evidence_map_json"])).is_file():
        shutil.copy2(Path(str(match["evidence_map_json"])), target_ev)
        ev_restored = True
    elif target_ev.is_file():
        target_ev.unlink()
        ev_removed_stale = True

    # Synchronize diff report (restore revision's diff or remove stale diff when rolling back to v0!)
    diff_dir = sync_diff_dir or out_dir
    target_diff_json = diff_dir / "slide_diff_report.json"
    target_diff_md = diff_dir / "slide_diff_report.md"
    diff_restored = False
    diff_removed_stale = False
    if match.get("diff_report_json") and Path(str(match["diff_report_json"])).is_file():
        shutil.copy2(Path(str(match["diff_report_json"])), target_diff_json)
        diff_restored = True
        if match.get("diff_report_md") and Path(str(match["diff_report_md"])).is_file():
            shutil.copy2(Path(str(match["diff_report_md"])), target_diff_md)
        elif target_diff_md.is_file():
            target_diff_md.unlink()
    else:
        if target_diff_json.is_file():
            target_diff_json.unlink()
            diff_removed_stale = True
        if target_diff_md.is_file():
            target_diff_md.unlink()
            diff_removed_stale = True

    ledger["active_version"] = target_version
    ledger.setdefault("rollback_history", []).append({
        "timestamp": utc_now_iso(),
        "restored_version": target_version,
        "target_pptx": str(output_pptx.resolve()),
        "verified_sha256": actual_hash,
        "evidence_map_restored": ev_restored,
        "stale_evidence_removed": ev_removed_stale,
        "diff_report_restored": diff_restored,
        "stale_diff_removed": diff_removed_stale,
    })
    atomic_write_json(ledger_path, ledger)
    return {
        "status": "rolled_back",
        "restored_version": target_version,
        "output_pptx": str(output_pptx.resolve()),
        "verified_sha256": actual_hash,
        "slide_count": match["slide_count"],
        "target_slide_count": match.get("target_slide_count"),
        "evidence_map_restored": ev_restored,
        "stale_evidence_removed": ev_removed_stale,
        "diff_report_restored": diff_restored,
        "stale_diff_removed": diff_removed_stale,
        "source_bundle_json": match.get("source_bundle_json"),
        "expected_template_pptx": match.get("expected_template_pptx"),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Slide-level deep structural diff and atomic rollback ledger v4.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_diff = sub.add_parser("diff")
    p_diff.add_argument("--before", type=Path, required=True)
    p_diff.add_argument("--after", type=Path, required=True)
    p_diff.add_argument("--template", type=Path, default=None)
    p_diff.add_argument("--plan", type=Path, default=None)
    p_diff.add_argument("--json-out", type=Path, required=True)
    p_diff.add_argument("--md-out", type=Path, default=None)

    p_rb = sub.add_parser("rollback")
    p_rb.add_argument("--ledger", type=Path, required=True)
    p_rb.add_argument("--to-version", required=True)
    p_rb.add_argument("--output", type=Path, required=True)

    args = ap.parse_args()
    if args.cmd == "diff":
        plan = json.loads(args.plan.read_text(encoding="utf-8")) if (args.plan and args.plan.is_file()) else None
        rep = compute_deck_diff(args.before, args.after, plan, target_template_pptx=args.template)
        atomic_write_json(args.json_out, rep)
        if args.md_out:
            args.md_out.parent.mkdir(parents=True, exist_ok=True)
            args.md_out.write_text(format_diff_markdown(rep), encoding="utf-8")
        print(json.dumps(rep["summary"], ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "rollback":
        res = rollback_to_version(args.ledger, args.to_version, args.output)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
