#!/usr/bin/env python3
"""Evidence-Driven Narrative Role, Audience & Exact Time-Budget Planner (v4.0).

Key v4.0 upgrades (closing Codex v3 P0.3 & P1.2 findings):
1. Evidence-Driven & Audience-Specific Role Allocation:
   - Differentiates role sequences across `group_meeting`, `thesis_defense`, `grant_review`, and `conference_talk`.
   - Adapts roles to actual `source_signals` (`has_ablation`, `has_setup`, `has_limitations`, `has_multi_results`),
     never forcing an `ablation_comparison` slide when source materials contain no ablation study.
2. Exact Positive Time-Budget Enforcement:
   - Requires strictly positive `speaking_seconds` (`>= 1`) per slide summing to `round(duration_minutes * 60)`
     (raising an explicit error on infeasible sub-second durations rather than silently expanding total talk length).
   - Validates pacing across BOTH `deck_spec.json` and `edit_plan.json`.
3. Null-Safe & Non-Guessing Evidence Map Export:
   - Eliminates `str(None) -> "None"` non-empty bug and NEVER guesses a slide-wide `source_file` from word 0
     of a figure citation string; binds claims from `claim_ledger` / `slide.claims` / `slide.evidence` cleanly.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

AUDIENCE_PROFILES: dict[str, dict[str, Any]] = {
    "group_meeting": {
        "label_zh": "课题组组会汇报",
        "label_en": "Lab Group Meeting",
        "max_bullets_per_slide": 5,
        "zh_chars_per_min": 200,
        "en_words_per_min": 125,
        "core_roles": [
            "title",
            "motivation_problem",
            "method_mechanism",
            "experimental_setup",
            "key_results",
            "ablation_or_error_analysis",
            "open_questions_next_steps",
        ],
    },
    "lab_group_meeting": {
        "label_zh": "课题组组会汇报",
        "label_en": "Lab Group Meeting",
        "max_bullets_per_slide": 5,
        "zh_chars_per_min": 200,
        "en_words_per_min": 125,
        "core_roles": [
            "title",
            "motivation_problem",
            "method_mechanism",
            "experimental_setup",
            "key_results",
            "ablation_or_error_analysis",
            "open_questions_next_steps",
        ],
    },
    "thesis_defense": {
        "label_zh": "学位论文答辩/开题中期",
        "label_en": "Thesis Defense",
        "max_bullets_per_slide": 4,
        "zh_chars_per_min": 190,
        "en_words_per_min": 118,
        "core_roles": [
            "title",
            "problem_and_contributions",
            "method_architecture",
            "experimental_setup",
            "key_results",
            "validation_or_ablation",
            "limitations_and_conclusion",
        ],
    },
    "grant_review": {
        "label_zh": "基金申请与项目评审",
        "label_en": "Grant / Project Review",
        "max_bullets_per_slide": 4,
        "zh_chars_per_min": 185,
        "en_words_per_min": 115,
        "core_roles": [
            "title",
            "significance_and_bottleneck",
            "novelty_and_mechanism",
            "preliminary_evidence_results",
            "feasibility_and_milestones",
            "impact_and_risk_mitigation",
        ],
    },
    "conference_talk": {
        "label_zh": "学术会议同行报告",
        "label_en": "Peer Conference Talk",
        "max_bullets_per_slide": 4,
        "zh_chars_per_min": 195,
        "en_words_per_min": 120,
        "core_roles": [
            "title",
            "motivation_problem",
            "method_architecture",
            "key_results",
            "secondary_evidence",
            "limitations_and_conclusion",
        ],
    },
}

GENERIC_TOPIC_TITLES = {
    "introduction",
    "background",
    "motivation",
    "method",
    "methods",
    "methodology",
    "results",
    "experiment",
    "experiments",
    "ablation",
    "discussion",
    "limitations",
    "conclusion",
    "conclusions",
    "summary",
    "引言",
    "研究背景",
    "方法",
    "研究方法",
    "实验结果",
    "结果",
    "消融实验",
    "讨论",
    "局限性",
    "结论",
    "总结",
}


def detect_source_signals(bundle_or_inventory: dict[str, Any] | None) -> dict[str, bool]:
    """Detect whether ingested materials actually contain ablation, setup, multi-table results, or limitations."""
    if not isinstance(bundle_or_inventory, dict):
        return {"has_ablation": False, "has_setup": True, "has_limitations": True, "has_multi_results": True}

    chunks: list[str] = []
    for d in bundle_or_inventory.get("documents", []):
        for sec in d.get("sections", []):
            chunks.append(str(sec.get("heading", "")) if isinstance(sec, dict) else str(sec))
        for cap in d.get("captions", []):
            chunks.append(str(cap.get("text", "")) if isinstance(cap, dict) else str(cap))
    for t in bundle_or_inventory.get("tables", []):
        chunks.append(str(t.get("source_id", "")))
        for sh in t.get("sheets", []):
            chunks.append(str(sh.get("sheet_name", "")))
            chunks.extend(str(c) for c in sh.get("columns", []))

    joined = " ".join(chunks).lower()
    has_ablation = bool(re.search(r"(?:ablation|消融|w/o\b|without\b|component\s+analysis)", joined))
    has_setup = bool(re.search(r"(?:setup|dataset|benchmark|implementation|实验设置|数据集|评测)", joined))
    has_lim = bool(re.search(r"(?:limitation|boundary|failure|threat|risk|discussion|局限|边界|风险|失败)", joined))
    n_visual_sources = len(bundle_or_inventory.get("tables", [])) + sum(
        len(d.get("captions", [])) + len(d.get("pdf_tables", [])) for d in bundle_or_inventory.get("documents", [])
    )
    return {
        "has_ablation": has_ablation,
        "has_setup": has_setup,
        "has_limitations": has_lim,
        "has_multi_results": n_visual_sources >= 2,
    }


def allocate_roles_for_slide_count(
    slide_count: int,
    audience: str = "conference_talk",
    source_signals: dict[str, bool] | None = None,
) -> list[str]:
    """Allocate audience-tailored, evidence-driven narrative roles across exact `slide_count`."""
    if slide_count <= 0:
        raise ValueError(f"slide_count must be positive, got {slide_count}.")
    if slide_count == 1:
        return ["title"]
    if slide_count == 2:
        return ["title", "key_results_and_takeaway"]
    if slide_count == 3:
        return ["title", "method_mechanism", "key_results_and_takeaway"]

    signals = source_signals if isinstance(source_signals, dict) else {"has_ablation": False, "has_setup": False, "has_limitations": True}
    has_ablation = bool(signals.get("has_ablation", False))
    aud = audience.lower().strip()

    if "grant" in aud:
        seq5 = ["title", "significance_and_bottleneck", "novelty_and_mechanism", "preliminary_evidence_results", "impact_and_risk_mitigation"]
        seq6 = [
            "title",
            "significance_and_bottleneck",
            "novelty_and_mechanism",
            "preliminary_evidence_results",
            "feasibility_and_milestones",
            "impact_and_risk_mitigation",
        ]
        seq7 = seq6[:4] + ["ablation_comparison" if has_ablation else "secondary_evidence_results"] + seq6[4:]
    elif "group" in aud or "lab" in aud:
        fifth = "ablation_comparison" if has_ablation else "failure_and_boundary_analysis"
        seq5 = ["title", "motivation_problem", "method_mechanism", "key_results", "open_questions_next_steps"]
        seq6 = ["title", "motivation_problem", "method_mechanism", "key_results", fifth, "open_questions_next_steps"]
        seq7 = ["title", "motivation_problem", "method_mechanism", "experimental_setup", "key_results", fifth, "open_questions_next_steps"]
    elif "defense" in aud or "thesis" in aud:
        fifth = "ablation_comparison" if has_ablation else "key_results_secondary"
        seq5 = ["title", "problem_and_contributions", "method_architecture", "key_results", "limitations_and_conclusion"]
        seq6 = ["title", "problem_and_contributions", "method_architecture", "key_results", fifth, "limitations_and_conclusion"]
        seq7 = [
            "title",
            "problem_and_contributions",
            "method_architecture",
            "experimental_setup",
            "key_results",
            fifth,
            "limitations_and_conclusion",
        ]
    else:
        fifth = "ablation_comparison" if has_ablation else "key_results_secondary"
        seq5 = ["title", "motivation_problem", "method_architecture", "key_results", "limitations_and_conclusion"]
        seq6 = ["title", "motivation_problem", "method_architecture", "key_results", fifth, "limitations_and_conclusion"]
        seq7 = [
            "title",
            "motivation_problem",
            "method_architecture",
            "key_results",
            fifth,
            "discussion_limitations",
            "conclusion_takeaway",
        ]

    if slide_count == 4:
        return [seq5[0], seq5[1], seq5[2], "key_results_and_takeaway"]
    if slide_count == 5:
        return seq5
    if slide_count == 6:
        return seq6
    if slide_count == 7:
        return seq7

    base = list(seq7)
    insert_pool = (
        ["key_results_secondary", "method_detail", "ablation_secondary", "case_analysis"]
        if has_ablation
        else ["key_results_secondary", "method_detail", "experimental_setup", "boundary_analysis"]
    )
    extra = slide_count - len(base)
    idx = 0
    while extra > 0:
        role_to_add = insert_pool[idx % len(insert_pool)]
        insert_pos = min(len(base) - 2, 4 + (idx % 3))
        base.insert(insert_pos, role_to_add)
        idx += 1
        extra -= 1
    return base[:slide_count]


def allocate_time_budget(roles: list[str], duration_minutes: float) -> list[int]:
    """Allocate strictly positive integer `speaking_seconds` per slide summing EXACTLY to `round(duration_minutes * 60)`."""
    if not roles:
        return []
    if duration_minutes <= 0:
        raise ValueError(f"duration_minutes must be > 0, got {duration_minutes}.")
    total_sec = int(round(float(duration_minutes) * 60.0))
    if total_sec < len(roles):
        raise ValueError(
            f"Infeasible duration_minutes={duration_minutes} ({total_sec}s) across {len(roles)} slides: requires >= 1s per slide."
        )

    floor_sec = min(10, max(1, total_sec // (len(roles) * 2)))
    weights = []
    for r in roles:
        if r == "title":
            weights.append(0.45)
        elif "conclusion" in r or "takeaway" in r or "next_steps" in r or "impact" in r:
            weights.append(0.80)
        elif "result" in r or "ablation" in r or "method" in r or "mechanism" in r or "evidence" in r:
            weights.append(1.25)
        else:
            weights.append(1.0)

    w_sum = sum(weights) or 1.0
    secs = [max(floor_sec, int(round(total_sec * w / w_sum))) for w in weights]
    diff = total_sec - sum(secs)
    step = 1 if diff > 0 else -1
    order = sorted(range(len(secs)), key=lambda i: weights[i], reverse=(diff > 0))
    guard = 0
    while diff != 0 and guard < 5000:
        progressed = False
        for idx in order:
            if diff == 0:
                break
            if step < 0 and secs[idx] <= 1:
                continue
            secs[idx] += step
            diff -= step
            progressed = True
        if not progressed:
            break
        guard += 1

    if sum(secs) != total_sec or any(s <= 0 for s in secs):
        raise RuntimeError(f"Failed exact time budget allocation: sum({secs}) != {total_sec}s.")
    return secs


def build_skeleton_spec(
    case_id: str,
    slide_count: int,
    duration_minutes: float = 10.0,
    audience: str = "conference_talk",
    language: str = "zh",
    source_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a `deck_spec.json` skeleton grounded on evidence signals and exact positive timing."""
    prof_key = audience if audience in AUDIENCE_PROFILES else "conference_talk"
    signals = detect_source_signals(source_bundle) if source_bundle else None
    roles = allocate_roles_for_slide_count(slide_count, audience, source_signals=signals)
    secs = allocate_time_budget(roles, duration_minutes)
    slides = []
    for i, (role, sec) in enumerate(zip(roles, secs), start=1):
        slides.append({
            "slide_number": i,
            "narrative_role": role,
            "layout": "Title Slide" if role == "title" else "Title and Content",
            "title": "",
            "subtitle": "" if role == "title" else None,
            "claim": "",
            "bullets": [],
            "figure": None,
            "table": None,
            "speaking_seconds": sec,
            "speaker_notes": "",
            "evidence": [
                {
                    "claim_id": f"C{i:02d}",
                    "claim_or_element": "slide_claim",
                    "source_file": "",
                    "locator": "",
                    "verbatim_numbers": [],
                    "notes": "",
                }
            ],
        })
    return {
        "case_id": case_id,
        "meta": {
            "audience": prof_key,
            "duration_minutes": duration_minutes,
            "target_slide_count": slide_count,
            "language": language,
            "footer_text": "",
        },
        "slides": slides,
    }


def _non_empty_clean_str(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return ""
    s = str(val).strip()
    return s


def export_evidence_map(
    deck_spec: dict[str, Any],
    output_path: Path,
    slide_ids: list[int] | None = None,
    pptx_sha256: str | None = None,
    known_source_ids: set[str] | None = None,
    claim_ledger: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export `slide_evidence_map.json` without null-string bugs or unverified filename guessing."""
    meta = deck_spec.get("meta", {})
    slides = deck_spec.get("slides", [])
    entries: list[dict[str, Any]] = []
    unmapped_slides: list[int] = []

    # Index optional top-level or external `claims` by 1-based `slide_number`
    claims_by_slide: dict[int, list[dict[str, Any]]] = {}
    raw_claims = (claim_ledger or {}).get("claims") if isinstance(claim_ledger, dict) else None
    if not isinstance(raw_claims, list) and isinstance(deck_spec.get("claims"), list):
        raw_claims = deck_spec["claims"]
    if isinstance(raw_claims, list):
        for cl in raw_claims:
            if isinstance(cl, dict) and cl.get("slide_number") is not None:
                sf = _non_empty_clean_str(cl.get("source_file"))
                loc = _non_empty_clean_str(cl.get("locator"))
                if sf and loc:
                    claims_by_slide.setdefault(int(cl["slide_number"]), []).append({
                        "claim_id": cl.get("claim_id"),
                        "claim_or_element": _non_empty_clean_str(cl.get("surface") or cl.get("element") or "slide_claim"),
                        "source_file": sf,
                        "locator": loc,
                        "metric": cl.get("metric"),
                        "condition": cl.get("condition"),
                        "unit": cl.get("unit"),
                        "comparator": cl.get("comparator"),
                        "verbatim_numbers": cl.get("verbatim_numbers", [cl["value"]] if cl.get("value") is not None else []),
                    })

    for idx, s in enumerate(slides, start=1):
        s_num = idx
        s_id = slide_ids[idx - 1] if (slide_ids and idx - 1 < len(slide_ids)) else s.get("slide_id")
        ev_list = list(s.get("evidence") or [])
        if isinstance(s.get("claims"), list):
            for scl in s["claims"]:
                if isinstance(scl, dict):
                    ev_list.append({
                        "claim_id": scl.get("claim_id"),
                        "claim_or_element": scl.get("surface") or scl.get("claim_or_element") or "slide_claim",
                        "source_file": scl.get("source_file"),
                        "locator": scl.get("locator"),
                        "metric": scl.get("metric"),
                        "condition": scl.get("condition"),
                        "unit": scl.get("unit"),
                        "comparator": scl.get("comparator"),
                        "verbatim_numbers": scl.get("verbatim_numbers", [scl["value"]] if scl.get("value") is not None else []),
                    })
        ev_list.extend(claims_by_slide.get(s_num, []))

        fig = s.get("figure")
        fig_prov = None
        if isinstance(fig, dict):
            fig_prov = {
                "figure_id": fig.get("figure_id"),
                "provenance_mode": fig.get("provenance_mode", fig.get("mode", "referenced")),
                "source_file": _non_empty_clean_str(fig.get("source_file")),
                "source_citation": _non_empty_clean_str(fig.get("source_citation")),
                "source_locator": _non_empty_clean_str(fig.get("source_locator")),
                "page": fig.get("page"),
                "bbox_pt": fig.get("bbox_pt"),
                "sha256": fig.get("sha256"),
                "crop_verified": fig.get("crop_verified"),
                "caption": _non_empty_clean_str(fig.get("caption")),
            }

        valid_ev: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for e in ev_list:
            if not isinstance(e, dict):
                continue
            sf = _non_empty_clean_str(e.get("source_file"))
            loc = _non_empty_clean_str(e.get("locator"))
            if not sf or not loc:
                continue
            if known_source_ids and sf not in known_source_ids and Path(sf).name not in known_source_ids and not Path(sf).is_file():
                continue
            dedup_k = f"{e.get('claim_id') or e.get('claim_or_element') or ''}::{sf}::{loc}"
            if dedup_k not in seen_keys:
                seen_keys.add(dedup_k)
                cleaned_e = dict(e)
                cleaned_e["source_file"] = sf
                cleaned_e["locator"] = loc
                valid_ev.append(cleaned_e)

        if not valid_ev:
            unmapped_slides.append(s_num)

        entries.append({
            "slide_number": s_num,
            "slide_id": s_id,
            "narrative_role": s.get("narrative_role", "content"),
            "title": _non_empty_clean_str(s.get("title")),
            "claim": _non_empty_clean_str(s.get("claim")) or _non_empty_clean_str(s.get("title")),
            "speaking_seconds": s.get("speaking_seconds"),
            "figure_provenance": fig_prov,
            "evidence_links": valid_ev,
        })

    report = {
        "case_id": deck_spec.get("case_id", "academic-ppt"),
        "pptx_sha256": pptx_sha256,
        "audience": meta.get("audience", "conference_talk"),
        "duration_minutes": meta.get("duration_minutes"),
        "slide_count": len(entries),
        "coverage_ratio": round((len(entries) - len(unmapped_slides)) / max(len(entries), 1), 4),
        "unmapped_slides": unmapped_slides,
        "slides": entries,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def validate_deck_spec(deck_spec: dict[str, Any], enforce_exact_duration: bool = False) -> dict[str, Any]:
    """Validate slide count, strictly positive exact time budgets, Assertion-Evidence headlines, and notes."""
    meta = deck_spec.get("meta", {})
    slides = deck_spec.get("slides", [])
    audience = str(meta.get("audience") or "conference_talk")
    prof = AUDIENCE_PROFILES.get(audience, AUDIENCE_PROFILES["conference_talk"])
    target_n = int(meta.get("target_slide_count", len(slides)))
    raw_dur = meta.get("duration_minutes")

    issues: list[dict[str, Any]] = []
    if len(slides) != target_n:
        issues.append({
            "severity": "error",
            "check": "slide_count_mismatch",
            "detail": f"Deck has {len(slides)} slides, expected target_slide_count={target_n}.",
        })

    # Auto-allocate exact positive time budget if duration_minutes is specified and slides omitted speaking_seconds
    if raw_dur is not None and float(raw_dur) > 0 and slides and all(s.get("speaking_seconds") is None for s in slides):
        roles = [str(s.get("narrative_role", "title" if i == 0 else "content")) for i, s in enumerate(slides)]
        try:
            alloc = allocate_time_budget(roles, float(raw_dur))
            for s, sec in zip(slides, alloc):
                s["speaking_seconds"] = sec
        except ValueError as exc:
            issues.append({"severity": "error", "check": "infeasible_duration", "detail": str(exc)})

    total_sec = 0
    for idx, s in enumerate(slides, start=1):
        raw_s_sec = s.get("speaking_seconds")
        if raw_s_sec is not None:
            try:
                sec_val = float(raw_s_sec)
            except (TypeError, ValueError):
                sec_val = -1.0
            if sec_val <= 0:
                issues.append({
                    "severity": "error",
                    "slide": idx,
                    "check": "nonpositive_speaking_seconds",
                    "detail": f"Slide {idx} has nonpositive speaking_seconds={raw_s_sec!r}; every slide requires > 0 seconds.",
                })
            else:
                total_sec += int(round(sec_val))
        elif raw_dur is not None:
            issues.append({
                "severity": "error" if enforce_exact_duration else "warning",
                "slide": idx,
                "check": "missing_speaking_seconds",
                "detail": f"Slide {idx} omits speaking_seconds under fixed duration_minutes={raw_dur}.",
            })

    if raw_dur is not None:
        dur_f = float(raw_dur)
        if dur_f <= 0:
            issues.append({
                "severity": "error",
                "check": "nonpositive_duration_minutes",
                "detail": f"duration_minutes={raw_dur} must be positive.",
            })
        else:
            expected_sec = int(round(dur_f * 60.0))
            if expected_sec < max(1, len(slides)):
                issues.append({
                    "severity": "error",
                    "check": "infeasible_duration_minutes",
                    "detail": f"duration_minutes={dur_f} ({expected_sec}s) cannot allocate >=1s across {len(slides)} slides.",
                })
            elif total_sec > 0 and abs(total_sec - expected_sec) > 1:
                sev = "error" if (enforce_exact_duration or abs(total_sec - expected_sec) > max(15, int(expected_sec * 0.10))) else "warning"
                issues.append({
                    "severity": sev,
                    "check": "time_budget_drift",
                    "detail": f"Sum of speaking_seconds={total_sec}s != target {expected_sec}s (duration_minutes={dur_f}).",
                })

    preserve_titles = bool(meta.get("preserve_mandated_titles", False))
    for idx, s in enumerate(slides, start=1):
        role = str(s.get("narrative_role", ""))
        title = re.sub(r"\s+", " ", _non_empty_clean_str(s.get("title")))
        bullets = s.get("bullets") or []
        notes = _non_empty_clean_str(s.get("speaker_notes"))

        if not title:
            issues.append({"severity": "error", "slide": idx, "check": "empty_title", "detail": "Slide title is empty."})
        elif role != "title" and not preserve_titles and not s.get("mandated_title") and title.lower().strip(" :：.") in GENERIC_TOPIC_TITLES:
            issues.append({
                "severity": "warning",
                "slide": idx,
                "check": "generic_topic_headline",
                "detail": f"Slide {idx} uses generic topic label '{title}' instead of an Assertion-Evidence takeaway headline.",
            })

        if len(bullets) > int(prof["max_bullets_per_slide"]) + 1:
            issues.append({
                "severity": "warning",
                "slide": idx,
                "check": "excess_bullet_count",
                "detail": f"Slide {idx} has {len(bullets)} bullets (recommended <= {prof['max_bullets_per_slide']} for {audience}).",
            })

        if not notes:
            issues.append({
                "severity": "warning",
                "slide": idx,
                "check": "missing_speaker_notes",
                "detail": f"Slide {idx} has empty speaker_notes.",
            })

    return {
        "valid": not any(i["severity"] == "error" for i in issues),
        "slide_count": len(slides),
        "target_slide_count": target_n,
        "total_speaking_seconds": total_sec,
        "issues": issues,
    }


def validate_edit_plan_pacing(edit_plan: dict[str, Any], final_slide_count: int) -> list[dict[str, Any]]:
    """Validate optional/frozen duration pacing on `edit_plan` (`slide_time_budgets` or `duration_minutes`)."""
    issues: list[dict[str, Any]] = []
    raw_dur = edit_plan.get("duration_minutes")
    budgets = edit_plan.get("slide_time_budgets")
    if raw_dur is not None:
        dur_f = float(raw_dur)
        expected_sec = int(round(dur_f * 60.0))
        if dur_f <= 0 or expected_sec < max(1, final_slide_count):
            issues.append({
                "severity": "error",
                "check": "infeasible_edit_duration",
                "detail": f"duration_minutes={raw_dur} ({expected_sec}s) infeasible for {final_slide_count} slides.",
            })
        elif isinstance(budgets, list) and budgets:
            if len(budgets) != final_slide_count:
                issues.append({
                    "severity": "error",
                    "check": "edit_pacing_count_mismatch",
                    "detail": f"slide_time_budgets has {len(budgets)} entries, but edited deck has {final_slide_count} slides.",
                })
            elif any(float(x) <= 0 for x in budgets):
                issues.append({
                    "severity": "error",
                    "check": "nonpositive_speaking_seconds",
                    "detail": f"slide_time_budgets contains nonpositive entry: {budgets}.",
                })
            elif abs(sum(int(round(float(x))) for x in budgets) - expected_sec) > 1:
                issues.append({
                    "severity": "error",
                    "check": "edit_time_budget_drift",
                    "detail": f"sum(slide_time_budgets)={sum(int(round(float(x))) for x in budgets)}s != {expected_sec}s.",
                })
    return issues


def main() -> int:
    ap = argparse.ArgumentParser(description="Academic PPT Narrative & Exact Time-Budget Planner v4.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_skel = sub.add_parser("skeleton")
    p_skel.add_argument("--case-id", default="academic-ppt")
    p_skel.add_argument("--slides", type=int, required=True)
    p_skel.add_argument("--duration-min", type=float, default=10.0)
    p_skel.add_argument("--audience", default="conference_talk")
    p_skel.add_argument("--language", default="zh")
    p_skel.add_argument("--source-bundle", type=Path, default=None)
    p_skel.add_argument("--output", type=Path, required=True)

    p_val = sub.add_parser("validate")
    p_val.add_argument("--spec", type=Path, required=True)
    p_val.add_argument("--evidence-out", type=Path, default=None)

    args = ap.parse_args()
    if args.cmd == "skeleton":
        sb = json.loads(args.source_bundle.read_text(encoding="utf-8")) if (args.source_bundle and args.source_bundle.is_file()) else None
        skel = build_skeleton_spec(args.case_id, args.slides, args.duration_min, args.audience, args.language, source_bundle=sb)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(skel, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"status": "ok", "output": str(args.output), "slides": args.slides}, ensure_ascii=False))
        return 0
    if args.cmd == "validate":
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
        res = validate_deck_spec(spec)
        if args.evidence_out:
            ev = export_evidence_map(spec, args.evidence_out)
            res["evidence_coverage_ratio"] = ev["coverage_ratio"]
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["valid"] else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
