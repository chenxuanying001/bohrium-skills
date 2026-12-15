#!/usr/bin/env python3
"""Source-Backed Academic Slide Planner, Compact `edits.json` Compiler & Hybrid Verifier (v3.0).

Key v3 Guarantees:
1. Exact Source-Object Accounting: In starting-deck migration, defaults to preserving exact
   `starting_deck.slide_count` when no slide-count change is requested; never duplicates charts/groups
   on split and never deletes charts/groups/notes/subtitles on merge. Every `SRC_S{s}_SHP{id}` object
   is reconciled exactly once unless explicitly explained.
2. Compact `edits.json` Compiler (`apply_compact_edits`): Accepts concise delta edits (migration) or
   `evidence_id`-backed slide specs (`P_...`, `FIG_...`, `TBL_...`) with strict JSON-pointer diagnostics,
   keeping Agent edits separate from `draft_slide_plan.json` so re-inspection NEVER wipes Agent work.
3. Hybrid Paper-vs-Draft Discrepancy Detection (`detect_hybrid_discrepancies`): Cross-checks starting
   deck quantitative claims & comparators against the paged paper `source_index` and records conflicts.
4. Fractional-Minute Proportional Speaking-Time Allocation (`allocate_weighted_durations`) summing
   exactly to `duration_seconds`, and slide-unique evidence-specific results narration.
"""
from __future__ import annotations

import copy
import math
import re
from pathlib import Path
from typing import Any

from template_inspector import (
    QUANT_PATTERN,
    contains_quant_token_exact,
    extract_quantitative_tokens,
)

CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
FIG_REF_RE = re.compile(r"(?:Fig(?:ure)?\.?\s*S?\d+[A-Za-z]?|图\s*S?\d+[A-Za-z]?)(?![0-9A-Za-z])", re.IGNORECASE)
TBL_REF_RE = re.compile(r"(?:Table\s*S?\d+[A-Za-z]?|Tab\.?\s*S?\d+[A-Za-z]?|表\s*S?\d+[A-Za-z]?)(?![0-9A-Za-z])", re.IGNORECASE)
NOTES_TIMING_PREFIX_RE = re.compile(r"^\[\d{2}:\d{2}[–\-]\d{2}:\d{2}\s*\|\s*~?\d+s\]\s*")

SCHEMATIC_HINTS = (
    "schematic", "architecture", "framework", "workflow", "pipeline", "overview", "setup", "diagram",
    "示意图", "架构", "框架", "流程", "原理", "实验装置",
)


def contains_cjk(text: str) -> bool:
    return bool(CJK_CHAR_RE.search(text or ""))


def visual_em_units(text: str) -> float:
    total = 0.0
    for ch in (text or ""):
        if CJK_CHAR_RE.match(ch):
            total += 1.02
        elif ch.isupper():
            total += 0.66
        else:
            total += 0.54
    return total


def estimate_wrapped_lines(text: str, box_width_pt: float, font_size_pt: float) -> int:
    usable_pt = max(45.0, box_width_pt - 12.0)
    max_em = max(3.5, usable_pt / max(7.0, font_size_pt))
    return max(1, int(math.ceil(visual_em_units(text) / max_em)))


def _ngram_jaccard(a: str, b: str, n: int = 3) -> float:
    sa = re.sub(r"\s+", "", (a or "").lower())
    sb = re.sub(r"\s+", "", (b or "").lower())
    if len(sa) < n or len(sb) < n:
        return 0.0
    ga = {sa[i:i + n] for i in range(len(sa) - n + 1)}
    gb = {sb[i:i + n] for i in range(len(sb) - n + 1)}
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / max(1, len(ga | gb))


def _strip_notes_wrappers(raw_notes: str) -> str:
    lines = []
    for ln in (raw_notes or "").splitlines():
        s = NOTES_TIMING_PREFIX_RE.sub("", ln.strip())
        if s.startswith(("[Evidence Anchor]", "【证据定位】")):
            continue
        s = re.sub(r"^(?:\[Oral Narration\]|【口头讲解】)\s*", "", s)
        if s:
            lines.append(s)
    return " ".join(lines).strip()


def allocate_weighted_durations(slides: list[dict[str, Any]], total_seconds: int) -> list[tuple[int, int]]:
    """Allocate integer `[start_sec, end_sec]` intervals proportional to slide narrative & visual load."""
    n = len(slides)
    if n == 0:
        return []
    tot = max(n, int(total_seconds))
    weights: list[float] = []
    for s in slides:
        role = s.get("section_role", "results")
        n_vis = len(s.get("figures", [])) + len(s.get("charts", [])) + len(s.get("tables", [])) + len(s.get("diagram_groups", []))
        n_bul = len(s.get("bullets", []))
        if role == "cover":
            w = 0.55
        elif role in {"outline", "section_header"}:
            w = 0.50
        elif n_vis > 0:
            w = 1.30 + 0.18 * min(3, n_vis) + 0.06 * min(5, n_bul)
        else:
            w = 0.95 + 0.08 * min(6, n_bul)
        weights.append(max(0.25, w))

    w_sum = sum(weights)
    raw_secs = [tot * (w / w_sum) for w in weights]
    floored = [max(1, int(math.floor(x))) for x in raw_secs]
    diff = tot - sum(floored)
    order = sorted(range(n), key=lambda i: (raw_secs[i] - floored[i]), reverse=(diff > 0))
    idx_ptr = 0
    while diff != 0 and n > 0:
        target_i = order[idx_ptr % n]
        if diff > 0:
            floored[target_i] += 1
            diff -= 1
        elif floored[target_i] > 1:
            floored[target_i] -= 1
            diff += 1
        idx_ptr += 1
        if idx_ptr > n * 4:
            break

    intervals: list[tuple[int, int]] = []
    cur = 0
    for d in floored:
        intervals.append((cur, cur + d))
        cur += d
    return intervals


def build_non_redundant_notes(
    slide: dict[str, Any],
    slide_idx: int,
    total_slides: int,
    start_sec: int,
    end_sec: int,
    is_zh: bool,
    preserve_original_migration_notes: bool = False,
) -> str:
    """Build timed speaker notes preserving original migration narration and crafting slide-specific evidence readouts."""
    raw_existing = (slide.get("speaker_notes") or "").strip()
    clean_body = _strip_notes_wrappers(raw_existing)
    bullets_blob = " ".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in slide.get("bullets", []))
    dur = max(1, end_sec - start_sec)
    t_tag = f"[{start_sec // 60:02d}:{start_sec % 60:02d}–{end_sec // 60:02d}:{end_sec % 60:02d} | ~{dur}s]"
    ev = slide.get("evidence", {})
    loc = ev.get("locator") or ev.get("source_file") or "Source material"

    if preserve_original_migration_notes and clean_body:
        # In migration mode, NEVER replace non-identical author narration with generic prompts!
        if clean_body.strip() != bullets_blob.strip():
            anchor_line = f"【证据定位】{loc}" if is_zh else f"[Evidence Anchor] {loc}"
            return f"{t_tag} {clean_body}\n{anchor_line}"

    is_redundant = bool(bullets_blob and len(bullets_blob) >= 25 and _ngram_jaccard(clean_body, bullets_blob) >= 0.56)
    if clean_body and not is_redundant:
        anchor_line = f"【证据定位】{loc}" if is_zh else f"[Evidence Anchor] {loc}"
        prefix = "【口头讲解】" if is_zh else "[Oral Narration] "
        return f"{t_tag} {prefix}{clean_body}\n{anchor_line}"

    role = slide.get("section_role", "results")
    figs = slide.get("figures", [])
    tbls = slide.get("tables", [])
    charts = slide.get("charts", [])
    q_anchors = ev.get("quantitative_anchors", [])[:4]
    q_hint = ("（核心核对指标：" + "、".join(q_anchors) + "）") if (is_zh and q_anchors) else ((f" (key verified metrics: {', '.join(q_anchors)})") if q_anchors else "")

    if is_zh:
        media_specific = ""
        if figs:
            f_desc = "；".join(f"{f.get('label', '图')}（原图 {f.get('source_figure_id', f.get('label', ''))}）" for f in figs)
            media_specific = f" 指向 {f_desc} 的坐标轴量纲与关键拐点{q_hint}，阐明实测变化如何定量印证本页标题论断。"
        elif tbls:
            t_hdrs = " / ".join(str(x) for x in (tbls[0].get("rows", [[]])[0][:4]))
            media_specific = f" 结合 {tbls[0].get('label', '表 1')} 列项（{t_hdrs}）横向解读主方法与对照基线的优劣权衡{q_hint}。"
        elif charts:
            c_t = charts[0].get("title") or "原生数据图"
            media_specific = f" 解读原生图表《{c_t}》各分组序列趋势与误差区间{q_hint}。"
        else:
            media_specific = f" 围绕“{slide.get('title', '')[:26]}”展开机制因果解释与实验控制条件说明{q_hint}。"

        role_lead = {
            "cover": "开场点明核心研究问题、实验场景与汇报整体证据脉络。",
            "outline": "简要预告从瓶颈界定、方法机制到实证对比与边界分析的推进顺序。",
            "problem": "对比现有工作瓶颈与约束边界，说明提出新机制的紧迫性。",
            "method": "顺着模块耦合逻辑讲解关键控制变量及相对基线的结构改进。",
            "results": "先交代实验测试基准与测量口径，再归纳主效应量级与统计稳健性。",
            "limitations": "如实说明适用工况边界、潜在敏感参数与不可外推场景。",
            "conclusion": "收束全篇可追溯证据链，回扣开场科学问题并指出后续验证重点。",
        }.get(role, "串联前后页证据逻辑，补充实验背景而非重复屏幕文字。")
        return f"{t_tag} 【口头讲解】{role_lead}{media_specific}\n【证据定位】{loc}"

    media_specific_en = ""
    if figs:
        f_desc_en = "; ".join(f"{f.get('label', 'Figure')} (source {f.get('source_figure_id', f.get('label', ''))})" for f in figs)
        media_specific_en = f" Walk through {f_desc_en} axes, regimes, and error bounds{q_hint} to show how visual data supports this slide's claim."
    elif tbls:
        t_hdrs_en = " | ".join(str(x) for x in (tbls[0].get("rows", [[]])[0][:4]))
        media_specific_en = f" Compare {tbls[0].get('label', 'Table 1')} columns ({t_hdrs_en}) across baselines and explain trade-offs{q_hint}."
    elif charts:
        c_t_en = charts[0].get("title") or "native chart"
        media_specific_en = f" Interpret series progression and intervals in '{c_t_en}'{q_hint}."
    else:
        media_specific_en = f" Contextualize '{slide.get('title', '')[:34]}' with experimental controls and causal assumptions{q_hint}."

    role_lead_en = {
        "cover": "Introduce the core research question, target domain, and evidence roadmap.",
        "outline": "Preview the logical progression from domain bottleneck to empirical validation and scope limits.",
        "problem": "Contrast prior limitations against domain constraints to motivate our formulation.",
        "method": "Trace the mechanism's causal pathway and controlled design variables.",
        "results": "Clarify evaluation protocol and baselines first, then interpret effect magnitude.",
        "limitations": "Disclose operational boundaries, sensitivity regimes, and unresolved edge conditions.",
        "conclusion": "Synthesize traceable findings back to the opening question with concrete takeaways.",
    }.get(role, "Bridge surrounding evidence with experimental context instead of reading bullets verbatim.")
    return f"{t_tag} [Oral Narration] {role_lead_en}{media_specific_en}\n[Evidence Anchor] {loc}"


def _make_assertion_title(raw_title: str, bullets: list[dict[str, Any]], role: str, is_zh: bool) -> str:
    t = " ".join((raw_title or "").split()).strip()
    generic_set = {
        "introduction", "background", "method", "methods", "methodology",
        "results", "result", "experiments", "experimental results", "discussion",
        "limitations", "conclusion", "conclusions",
        "引言", "背景", "研究背景", "研究方法", "方法", "实验", "实验结果", "结果", "讨论", "局限性", "结论", "总结",
    }
    if t and t.lower() not in generic_set and len(t) >= 5:
        return t[:105]
    if bullets:
        first_txt = bullets[0].get("text", "") if isinstance(bullets[0], dict) else str(bullets[0])
        clause = re.split(r"[。；;！？!?]|(?<!\d)\.(?!\d)", first_txt)[0].strip()
        if 8 <= len(clause) <= 72:
            prefix = f"{t}：" if (t and is_zh) else (f"{t}: " if t else "")
            return f"{prefix}{clause}"[:96]
    fb_zh = {
        "problem": "研究问题与现有方法关键瓶颈",
        "method": "核心方法框架与机制设计",
        "results": "关键实验结果与量化证据对比",
        "limitations": "方法适用边界、不确定性与局限分析",
        "conclusion": "核心研究结论与证据链总结",
    }
    fb_en = {
        "problem": "Research Problem & Key Bottlenecks in Prior Approaches",
        "method": "Proposed Methodological Framework & Core Mechanism",
        "results": "Empirical Results & Quantitative Evidence Comparison",
        "limitations": "Scope Boundaries, Uncertainties & Methodological Limitations",
        "conclusion": "Core Scientific Conclusions & Traceable Takeaways",
    }
    return (fb_zh if is_zh else fb_en).get(role, t or "Key Research Finding")


def _choose_content_layout_role(
    bullets: list[dict[str, Any]],
    figures: list[dict[str, Any]],
    tables: list[dict[str, Any]],
    charts: list[dict[str, Any]] | None = None,
    diagram_groups: list[dict[str, Any]] | None = None,
    smartart_or_ole: list[dict[str, Any]] | None = None,
) -> str:
    charts = charts or []
    diagram_groups = diagram_groups or []
    smartart_or_ole = smartart_or_ole or []
    visual_count = len(figures) + len(charts) + len(diagram_groups) + len(smartart_or_ole)
    if visual_count > 0 and tables:
        return "figure_and_table"
    if len(figures) >= 2 or visual_count >= 2:
        return "dual_figure"
    if visual_count == 1 and bullets:
        return "figure_with_bullets"
    if visual_count == 1 and not bullets:
        return "figure_focus"
    if tables and bullets:
        return "table_with_bullets"
    if tables:
        return "table_focus"
    if len(bullets) >= 6:
        return "two_column"
    return "title_and_content"


def detect_hybrid_discrepancies(
    planned_slides: list[dict[str, Any]],
    paper_profile: dict[str, Any],
) -> list[dict[str, Any]]:
    """Cross-check starting-deck quantitative claims against paper `source_index` and flag contradictions."""
    src_idx = paper_profile.get("source_index", {})
    paper_paras = src_idx.get("paragraphs", [])
    paper_tables = src_idx.get("tables", [])
    if not paper_paras and not paper_tables:
        return []

    all_paper_text = " ".join(p["text"] for p in paper_paras)
    for pt in paper_tables:
        for row in pt.get("rows", []):
            all_paper_text += " " + " ".join(row)
    all_paper_quants = extract_quantitative_tokens(all_paper_text)
    if not all_paper_quants:
        return []

    # Build keyword -> paper paragraph index for corroboration
    word_re = re.compile(r"[\u4e00-\u9fff]{2,5}|[A-Za-z][A-Za-z0-9\-]{3,}")
    stop_w = {"slide", "figure", "table", "results", "method", "using", "under", "across", "compared", "研究", "方法", "结果", "实验", "对比", "条件"}

    discrepancies: list[dict[str, Any]] = []
    for s in planned_slides:
        if s.get("section_role") == "cover":
            continue
        s_blob = " ".join([s.get("title", "")] + [b.get("text", "") for b in s.get("bullets", [])])
        for tbl in s.get("tables", []):
            for row in tbl.get("rows", []):
                s_blob += " " + " ".join(row)
        s_quants = extract_quantitative_tokens(s_blob)
        s_terms = {w.lower() for w in word_re.findall(s_blob) if w.lower() not in stop_w}

        best_p = None
        best_overlap = 0
        for pp in paper_paras:
            p_terms = {w.lower() for w in word_re.findall(pp["text"]) if w.lower() not in stop_w}
            ov = len(s_terms & p_terms)
            if ov > best_overlap:
                best_overlap = ov
                best_p = pp

        if best_p and best_overlap >= 2:
            s.setdefault("evidence", {})["paper_corroboration"] = {
                "evidence_id": best_p["evidence_id"],
                "locator": best_p["locator"],
            }

        for sq in s_quants:
            if not contains_quant_token_exact(all_paper_text, sq):
                discrepancies.append({
                    "slide_number": s.get("slide_number") or s.get("source_slide_number"),
                    "draft_token": sq,
                    "closest_paper_locator": best_p["locator"] if best_p else "paper_source_index",
                    "closest_paper_tokens": best_p.get("quant_tokens", [])[:5] if best_p else all_paper_quants[:5],
                    "detail": f"Draft slide quantitative token '{sq}' does not appear in source paper quantitative index.",
                })
    return discrepancies


def _build_from_starting_deck(
    deck_profile: dict[str, Any],
    paper_profile: dict[str, Any],
    constraints: dict[str, Any],
    is_zh: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_slides = deck_profile.get("slides", [])
    deck_name = Path(deck_profile["deck_path"]).name
    change_log: list[dict[str, Any]] = []
    planned: list[dict[str, Any]] = []

    for idx, s in enumerate(raw_slides, start=1):
        title = s.get("title", "").strip()
        tl = title.lower()
        if idx == 1:
            role = "cover"
        elif any(k in tl for k in ("outline", "目录", "提纲", "agenda", "contents")):
            role = "outline"
        elif any(k in tl for k in ("intro", "background", "problem", "motivation", "引言", "背景", "问题", "痛点")):
            role = "problem"
        elif any(k in tl for k in ("method", "framework", "approach", "model", "design", "方法", "框架", "模型", "机制")):
            role = "method"
        elif any(k in tl for k in ("limit", "uncertain", "threat", "boundary", "局限", "限制", "不足", "边界")):
            role = "limitations"
        elif idx == len(raw_slides) or any(k in tl for k in ("conclu", "summary", "takeaway", "结论", "总结", "展望")):
            role = "conclusion"
        else:
            role = "results"

        bullets = [
            {
                "text": b.get("text", "").strip(),
                "level": int(b.get("level", 0)),
                "runs": b.get("runs", []),
                "has_rich_formatting": bool(b.get("has_rich_formatting", False)),
                "source_shape_id": b.get("source_shape_id"),
            }
            for b in s.get("bullets", [])
            if b.get("text", "").strip()
        ]

        figures = []
        for img in s.get("images", []):
            figures.append({
                "object_id": img.get("object_id"),
                "source_shape_id": img.get("shape_id"),
                "source_slide": idx,
                "embed_path": img["path"],
                "source_path": img["path"],
                "px_width": img["px_width"],
                "px_height": img["px_height"],
                "aspect_ratio": img.get("true_cropped_aspect_ratio", img["orig_aspect_ratio"]),
                "orig_aspect_ratio": img["orig_aspect_ratio"],
                "is_distorted": bool(img.get("is_distorted", False)),
                "rotation_deg": img.get("rotation_deg", 0.0),
                "has_svg_vector": bool(img.get("has_svg_vector", False)),
                "crop": img.get("crop", {}),
                "transplant_via_opc": bool(img.get("transplant_via_opc", True)),
                "caption": "",
                "locator": f"{deck_name} Slide {idx}",
            })
            if img.get("is_distorted"):
                change_log.append({
                    "slide_origin": idx,
                    "object_id": img.get("object_id"),
                    "action": "repaired_source_image_distortion",
                    "detail": f"Corrected distorted image aspect ratio (was {img['aspect_delta']:.1%} off) on slide {idx} while preserving crop/rotation.",
                })

        charts = copy.deepcopy(s.get("charts", []))
        diagram_groups = copy.deepcopy(s.get("diagram_groups", []))
        smartart_or_ole = copy.deepcopy(s.get("smartart_or_ole", []))
        tables = copy.deepcopy(s.get("tables", []))
        unsupported_objs = copy.deepcopy(s.get("unsupported_objects", []))

        all_txt = " ".join([title, s.get("subtitle", "")] + [b["text"] for b in bullets])
        for tbl in tables:
            for r in tbl.get("rows", []):
                all_txt += " " + " ".join(r)
        for ch in charts:
            all_txt += " " + ch.get("title", "") + " " + " ".join(ch.get("categories", []))
        for dg in diagram_groups:
            all_txt += " " + " ".join(dg.get("texts", []))

        is_true_cover = (
            idx == 1
            and not tables
            and not charts
            and not diagram_groups
            and not smartart_or_ole
            and len(figures) == 0
            and len(bullets) <= 2
        )
        effective_role = "cover" if is_true_cover else ("problem" if idx == 1 else role)
        immutable_quants = extract_quantitative_tokens(all_txt)

        planned.append({
            "source_slide_number": idx,
            "source_slide_numbers": [idx],
            "migration_status": "preserved_and_reformatted",
            "section_role": effective_role,
            "layout_role": "cover" if is_true_cover else _choose_content_layout_role(bullets, figures, tables, charts, diagram_groups, smartart_or_ole),
            "title": title,
            "title_runs": s.get("title_runs", []),
            "subtitle": s.get("subtitle", ""),
            "subtitle_runs": s.get("subtitle_runs", []),
            "claim": title,
            "bullets": bullets,
            "figures": figures,
            "tables": tables,
            "charts": charts,
            "diagram_groups": diagram_groups,
            "smartart_or_ole": smartart_or_ole,
            "source_object_ids": list(s.get("object_ids", [])),
            "unsupported_objects": unsupported_objs,
            "speaker_notes": s.get("speaker_notes", ""),
            "notes_review_status": "preserved_from_source" if s.get("speaker_notes", "").strip() else "auto_draft",
            "footer_text": s.get("footer_text", ""),
            "evidence": {
                "source_file": deck_name,
                "source_files": [deck_name],
                "locator": f"{deck_name} Slide {idx}",
                "immutable_source_quantitative_anchors": immutable_quants,
                "quantitative_anchors": list(immutable_quants),
                "confidence": "high",
            },
        })

    return planned, change_log


def _build_from_paper(
    paper_profile: dict[str, Any],
    constraints: dict[str, Any],
    is_zh: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    change_log: list[dict[str, Any]] = []
    sections = paper_profile.get("sections", [])
    figures = list(paper_profile.get("figures", []))
    paper_tables = list(paper_profile.get("tables", []))
    has_real_content = bool(sections or figures or paper_tables)

    title = paper_profile.get("paper_title") or ("学术研究汇报" if is_zh else "Academic Research Presentation")
    authors = paper_profile.get("paper_authors") or ""
    aud = constraints.get("audience", "Academic Peers")
    dur = constraints.get("duration_minutes", 12)
    first_sfile = sections[0].get("source_file", "") if sections else (figures[0].get("source_file", "") if figures else "")

    sub_parts = [p for p in [authors, f"{aud} | {dur:g} min"] if p]
    planned: list[dict[str, Any]] = [{
        "section_role": "cover",
        "layout_role": "cover",
        "title": title[:140],
        "subtitle": "  •  ".join(sub_parts),
        "claim": title[:140],
        "bullets": [],
        "figures": [],
        "tables": [],
        "charts": [],
        "diagram_groups": [],
        "smartart_or_ole": [],
        "speaker_notes": "",
        "notes_review_status": "auto_draft",
        "evidence": {
            "source_file": first_sfile,
            "source_files": [first_sfile] if first_sfile else [],
            "locator": sections[0].get("locator", f"{first_sfile} p.1") if sections else (f"{first_sfile} p.1" if first_sfile else ""),
            "evidence_ids": [],
            "quantitative_anchors": [],
            "confidence": "high" if has_real_content else "low_missing_source_material",
        },
    }]

    if not has_real_content:
        return planned, change_log

    by_role: dict[str, list[dict[str, Any]]] = {}
    for sec in sections:
        by_role.setdefault(sec.get("role", "overview"), []).append(sec)

    def _collect_bullets_strict(roles: tuple[str, ...], max_items: int = 4) -> tuple[list[dict[str, Any]], list[str], list[str], list[str]]:
        cands = []
        for r in roles:
            for sec in by_role.get(r, []):
                for p in sec.get("paragraphs", []):
                    cands.append(p)
        scored = sorted(enumerate(cands), key=lambda iv: (-len(iv[1].get("quant_tokens", [])), iv[0]))
        chosen = [cands[iv[0]] for iv in sorted(scored[:max_items], key=lambda x: x[0])]
        out_b = [{"text": p["text"], "level": 0, "evidence_id": p.get("evidence_id")} for p in chosen]
        locs = list(dict.fromkeys(p["locator"] for p in chosen if p.get("locator")))
        sfiles = list(dict.fromkeys(p["source_file"] for p in chosen if p.get("source_file")))
        eids = [p["evidence_id"] for p in chosen if p.get("evidence_id")]
        return out_b, locs, sfiles, eids

    # 2. Problem & Motivation
    prob_b, prob_locs, prob_sfs, prob_eids = _collect_bullets_strict(("problem", "abstract", "overview"), max_items=4)
    if prob_b:
        q_prob = extract_quantitative_tokens(" ".join(b["text"] for b in prob_b))
        planned.append({
            "section_role": "problem",
            "layout_role": "title_and_content",
            "title": _make_assertion_title("", prob_b, "problem", is_zh),
            "subtitle": "",
            "claim": _make_assertion_title("", prob_b, "problem", is_zh),
            "bullets": prob_b,
            "figures": [],
            "tables": [],
            "charts": [],
            "diagram_groups": [],
            "smartart_or_ole": [],
            "speaker_notes": "",
            "notes_review_status": "auto_draft",
            "evidence": {
                "source_file": prob_sfs[0] if prob_sfs else first_sfile,
                "source_files": prob_sfs,
                "locator": " | ".join(prob_locs),
                "evidence_ids": prob_eids,
                "immutable_source_quantitative_anchors": q_prob,
                "quantitative_anchors": list(q_prob),
                "confidence": "high",
            },
        })

    # Partition figures into schematic/method figures vs empirical result figures by caption/section semantics!
    rem_figs = list(figures)
    meth_figs = []
    for fg in list(rem_figs):
        cap_l = (fg.get("caption_hint", "") + " " + fg.get("locator", "")).lower()
        if any(sh in cap_l for sh in SCHEMATIC_HINTS):
            meth_figs.append({
                "evidence_id": fg.get("evidence_id"),
                "source_figure_id": fg.get("source_figure_id", ""),
                "embed_path": fg["embed_path"],
                "source_path": fg["source_path"],
                "px_width": fg["px_width"],
                "px_height": fg["px_height"],
                "aspect_ratio": fg["aspect_ratio"],
                "caption": fg.get("caption_hint", ""),
                "locator": fg.get("locator", ""),
            })
            rem_figs.remove(fg)
            break

    # 3. Methodology
    meth_b, meth_locs, meth_sfs, meth_eids = _collect_bullets_strict(("method",), max_items=4)
    if meth_b or meth_figs:
        for mf in meth_figs:
            if mf.get("locator") and mf["locator"] not in meth_locs:
                meth_locs.append(mf["locator"])
            if mf.get("evidence_id"):
                meth_eids.append(mf["evidence_id"])
        q_meth = extract_quantitative_tokens(" ".join(b["text"] for b in meth_b))
        planned.append({
            "section_role": "method",
            "layout_role": _choose_content_layout_role(meth_b, meth_figs, []),
            "title": _make_assertion_title("", meth_b, "method", is_zh),
            "subtitle": "",
            "claim": _make_assertion_title("", meth_b, "method", is_zh),
            "bullets": meth_b,
            "figures": meth_figs,
            "tables": [],
            "charts": [],
            "diagram_groups": [],
            "smartart_or_ole": [],
            "speaker_notes": "",
            "notes_review_status": "auto_draft",
            "evidence": {
                "source_file": meth_sfs[0] if meth_sfs else first_sfile,
                "source_files": meth_sfs or ([first_sfile] if first_sfile else []),
                "locator": " | ".join(meth_locs) or f"{first_sfile} §Method",
                "evidence_ids": meth_eids,
                "immutable_source_quantitative_anchors": q_meth,
                "quantitative_anchors": list(q_meth),
                "confidence": "high",
            },
        })

    # 4. Results slides (including real extracted paper tables + empirical figures!)
    res_paras = []
    for sec in by_role.get("results", []) + by_role.get("overview", []):
        res_paras.extend(sec.get("paragraphs", []))
    if not res_paras and (rem_figs or paper_tables):
        for sec in sections:
            res_paras.extend(sec.get("paragraphs", []))

    rem_tables = list(paper_tables)
    num_res_slides = max(1, len(rem_figs) + len(rem_tables), min(4, max(1, (len(res_paras) + 2) // 3)))
    chunk_sz = max(1, int(math.ceil(len(res_paras) / max(1, num_res_slides))))

    for r_i in range(num_res_slides):
        sub_p = res_paras[r_i * chunk_sz:(r_i + 1) * chunk_sz][:4]
        r_bullets = [{"text": p["text"], "level": 0, "evidence_id": p.get("evidence_id")} for p in sub_p]
        r_locs = list(dict.fromkeys(p["locator"] for p in sub_p if p.get("locator")))
        r_sfs = list(dict.fromkeys(p["source_file"] for p in sub_p if p.get("source_file")))
        r_eids = [p["evidence_id"] for p in sub_p if p.get("evidence_id")]

        r_figs = []
        r_tbls = []
        if rem_figs:
            fg = rem_figs.pop(0)
            r_figs.append({
                "evidence_id": fg.get("evidence_id"),
                "source_figure_id": fg.get("source_figure_id", ""),
                "embed_path": fg["embed_path"],
                "source_path": fg["source_path"],
                "px_width": fg["px_width"],
                "px_height": fg["px_height"],
                "aspect_ratio": fg["aspect_ratio"],
                "caption": fg.get("caption_hint", ""),
                "locator": fg.get("locator", ""),
            })
            if fg.get("locator") and fg["locator"] not in r_locs:
                r_locs.append(fg["locator"])
            if fg.get("source_file") and fg["source_file"] not in r_sfs:
                r_sfs.append(fg["source_file"])
            if fg.get("evidence_id"):
                r_eids.append(fg["evidence_id"])
        elif rem_tables:
            ptb = rem_tables.pop(0)
            r_tbls.append({
                "evidence_id": ptb.get("evidence_id"),
                "source_table_id": ptb.get("source_table_id", ""),
                "caption": ptb.get("caption", ""),
                "rows": ptb["rows"],
                "merges": ptb.get("merges", []),
                "locator": ptb.get("locator", ""),
            })
            if ptb.get("locator") and ptb["locator"] not in r_locs:
                r_locs.append(ptb["locator"])
            if ptb.get("source_file") and ptb["source_file"] not in r_sfs:
                r_sfs.append(ptb["source_file"])
            if ptb.get("evidence_id"):
                r_eids.append(ptb["evidence_id"])

        if not r_bullets and not r_figs and not r_tbls:
            continue
        blob_r = " ".join(b["text"] for b in r_bullets)
        for tb_i in r_tbls:
            for rw in tb_i.get("rows", []):
                blob_r += " " + " ".join(rw)
        q_res = extract_quantitative_tokens(blob_r)
        planned.append({
            "section_role": "results",
            "layout_role": _choose_content_layout_role(r_bullets, r_figs, r_tbls),
            "title": _make_assertion_title("", r_bullets, "results", is_zh),
            "subtitle": "",
            "claim": _make_assertion_title("", r_bullets, "results", is_zh),
            "bullets": r_bullets,
            "figures": r_figs,
            "tables": r_tbls,
            "charts": [],
            "diagram_groups": [],
            "smartart_or_ole": [],
            "speaker_notes": "",
            "notes_review_status": "auto_draft",
            "evidence": {
                "source_file": r_sfs[0] if r_sfs else first_sfile,
                "source_files": r_sfs or ([first_sfile] if first_sfile else []),
                "locator": " | ".join(r_locs) or f"{first_sfile} §Results",
                "evidence_ids": r_eids,
                "immutable_source_quantitative_anchors": q_res,
                "quantitative_anchors": list(q_res),
                "confidence": "high",
            },
        })

    # 5. Limitations & Uncertainty
    lim_b, lim_locs, lim_sfs, lim_eids = _collect_bullets_strict(("limitations",), max_items=3)
    lim_conf = "high"
    if not lim_b:
        lim_conf = "medium_inferred_scope_boundary"
        lim_locs = [f"{first_sfile} (scope boundary synthesis)"] if first_sfile else ["scope boundary synthesis"]
        lim_sfs = [first_sfile] if first_sfile else []
        lim_b = [{
            "text": (
                "原论文未单列独立『局限性』小节；当前结论严格受限于文中报告的样本规模、实验工况与测量指标范围，跨场景外推需补充验证。"
                if is_zh else
                "Source text does not isolate a dedicated Limitations subsection; findings remain bounded by the reported sample regimes, experimental conditions, and measured metrics."
            ),
            "level": 0,
        }]
    q_lim = extract_quantitative_tokens(" ".join(b["text"] for b in lim_b))
    planned.append({
        "section_role": "limitations",
        "layout_role": "title_and_content",
        "title": _make_assertion_title("", lim_b, "limitations", is_zh),
        "subtitle": "",
        "claim": _make_assertion_title("", lim_b, "limitations", is_zh),
        "bullets": lim_b,
        "figures": [],
        "tables": [],
        "charts": [],
        "diagram_groups": [],
        "smartart_or_ole": [],
        "speaker_notes": "",
        "notes_review_status": "auto_draft",
        "evidence": {
            "source_file": lim_sfs[0] if lim_sfs else first_sfile,
            "source_files": lim_sfs,
            "locator": " | ".join(lim_locs),
            "evidence_ids": lim_eids,
            "immutable_source_quantitative_anchors": q_lim,
            "quantitative_anchors": list(q_lim),
            "confidence": lim_conf,
        },
    })

    # 6. Conclusion
    con_b, con_locs, con_sfs, con_eids = _collect_bullets_strict(("conclusion", "abstract"), max_items=4)
    if con_b:
        q_con = extract_quantitative_tokens(" ".join(b["text"] for b in con_b))
        planned.append({
            "section_role": "conclusion",
            "layout_role": "title_and_content",
            "title": _make_assertion_title("", con_b, "conclusion", is_zh),
            "subtitle": "",
            "claim": _make_assertion_title("", con_b, "conclusion", is_zh),
            "bullets": con_b,
            "figures": [],
            "tables": [],
            "charts": [],
            "diagram_groups": [],
            "smartart_or_ole": [],
            "speaker_notes": "",
            "notes_review_status": "auto_draft",
            "evidence": {
                "source_file": con_sfs[0] if con_sfs else first_sfile,
                "source_files": con_sfs,
                "locator": " | ".join(con_locs),
                "evidence_ids": con_eids,
                "immutable_source_quantitative_anchors": q_con,
                "quantitative_anchors": list(q_con),
                "confidence": "high",
            },
        })

    return planned, change_log


def _refresh_slide_quantitative_anchors(s: dict[str, Any]) -> None:
    parts = [s.get("title", ""), s.get("subtitle", "")]
    for b in s.get("bullets", []):
        parts.append(b.get("text", "") if isinstance(b, dict) else str(b))
    for tbl in s.get("tables", []):
        for row in tbl.get("rows", []):
            parts.append(" ".join(str(c) for c in row))
    for ch in s.get("charts", []):
        parts.append(ch.get("title", ""))
        parts.extend(str(c) for c in ch.get("categories", []))
    for dg in s.get("diagram_groups", []):
        parts.extend(dg.get("texts", []))
    s.setdefault("evidence", {})
    s["evidence"]["quantitative_anchors"] = extract_quantitative_tokens(" ".join(parts))


def _partition_slide_without_duplication(s: dict[str, Any], suffix_a: str = "(1/2)", suffix_b: str = "(2/2)") -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a slide into two continuation slides partitioning EVERY native object cleanly (0 duplication!)."""
    s1 = copy.deepcopy(s)
    s2 = copy.deepcopy(s)
    base_t = re.sub(r"\s*\((?:\d+/\d+|I+)\)\s*$", "", s["title"])
    s1["title"] = f"{base_t} {suffix_a}"
    s2["title"] = f"{base_t} {suffix_b}"
    s1["claim"] = s1["title"]
    s2["claim"] = s2["title"]
    s2["subtitle"] = ""
    s2["subtitle_runs"] = []

    b_list = list(s.get("bullets", []))
    mid_b = max(1, len(b_list) // 2) if len(b_list) >= 2 else len(b_list)
    s1["bullets"] = b_list[:mid_b]
    s2["bullets"] = b_list[mid_b:]

    # Partition visual/table objects without ever duplicating a single object ID!
    all_figs = list(s.get("figures", []))
    all_tbls = list(s.get("tables", []))
    all_chrs = list(s.get("charts", []))
    all_grps = list(s.get("diagram_groups", []))
    all_sart = list(s.get("smartart_or_ole", []))

    total_objs = len(all_figs) + len(all_tbls) + len(all_chrs) + len(all_grps) + len(all_sart)
    if total_objs <= 1:
        s2["figures"], s2["tables"], s2["charts"], s2["diagram_groups"], s2["smartart_or_ole"] = [], [], [], [], []
    else:
        # Distribute first half of objects to s1, remaining objects to s2
        tagged = (
            [("figures", x) for x in all_figs]
            + [("charts", x) for x in all_chrs]
            + [("diagram_groups", x) for x in all_grps]
            + [("smartart_or_ole", x) for x in all_sart]
            + [("tables", x) for x in all_tbls]
        )
        cut = max(1, len(tagged) // 2)
        for k in ("figures", "tables", "charts", "diagram_groups", "smartart_or_ole"):
            s1[k], s2[k] = [], []
        for k, obj in tagged[:cut]:
            s1[k].append(obj)
        for k, obj in tagged[cut:]:
            s2[k].append(obj)

    for sub_s in (s1, s2):
        sub_s["source_object_ids"] = [
            x.get("object_id")
            for k in ("figures", "tables", "charts", "diagram_groups", "smartart_or_ole")
            for x in sub_s.get(k, [])
            if x.get("object_id")
        ]
        sub_s["layout_role"] = _choose_content_layout_role(
            sub_s["bullets"], sub_s["figures"], sub_s["tables"], sub_s["charts"], sub_s["diagram_groups"], sub_s["smartart_or_ole"]
        )
        _refresh_slide_quantitative_anchors(sub_s)
    return s1, s2


def _merge_two_slides_losslessly(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Merge adjacent slides `a` and `b` preserving 100% of charts, groups, tables, figures, subtitles, notes, and source IDs!"""
    comb = copy.deepcopy(a)
    if b.get("title") and b["title"] != a.get("title"):
        comb["title"] = f"{a['title']} & {b['title']}"[:105]
        comb["claim"] = comb["title"]
    if b.get("subtitle") and b["subtitle"] != a.get("subtitle"):
        comb["subtitle"] = " | ".join(x for x in (a.get("subtitle", ""), b.get("subtitle", "")) if x)

    comb["bullets"] = list(a.get("bullets", [])) + list(b.get("bullets", []))
    comb["figures"] = list(a.get("figures", [])) + list(b.get("figures", []))
    comb["tables"] = list(a.get("tables", [])) + list(b.get("tables", []))
    comb["charts"] = list(a.get("charts", [])) + list(b.get("charts", []))
    comb["diagram_groups"] = list(a.get("diagram_groups", [])) + list(b.get("diagram_groups", []))
    comb["smartart_or_ole"] = list(a.get("smartart_or_ole", [])) + list(b.get("smartart_or_ole", []))
    comb["unsupported_objects"] = list(a.get("unsupported_objects", [])) + list(b.get("unsupported_objects", []))
    comb["source_object_ids"] = list(a.get("source_object_ids", [])) + list(b.get("source_object_ids", []))

    sn_a = a.get("source_slide_numbers") or ([a["source_slide_number"]] if a.get("source_slide_number") else [])
    sn_b = b.get("source_slide_numbers") or ([b["source_slide_number"]] if b.get("source_slide_number") else [])
    comb["source_slide_numbers"] = sn_a + sn_b

    notes_a = _strip_notes_wrappers(a.get("speaker_notes", ""))
    notes_b = _strip_notes_wrappers(b.get("speaker_notes", ""))
    comb["speaker_notes"] = " ".join(x for x in (notes_a, notes_b) if x)

    ev_a, ev_b = a.get("evidence", {}), b.get("evidence", {})
    sfs = list(dict.fromkeys((ev_a.get("source_files") or [ev_a.get("source_file", "")]) + (ev_b.get("source_files") or [ev_b.get("source_file", "")])))
    sfs = [x for x in sfs if x]
    comb["evidence"]["source_files"] = sfs
    comb["evidence"]["source_file"] = sfs[0] if sfs else ""
    comb["evidence"]["locator"] = " + ".join(x for x in (ev_a.get("locator", ""), ev_b.get("locator", "")) if x)
    comb["evidence"]["evidence_ids"] = list(dict.fromkeys(ev_a.get("evidence_ids", []) + ev_b.get("evidence_ids", [])))
    comb["evidence"]["immutable_source_quantitative_anchors"] = list(dict.fromkeys(
        ev_a.get("immutable_source_quantitative_anchors", []) + ev_b.get("immutable_source_quantitative_anchors", [])
    ))
    comb["layout_role"] = _choose_content_layout_role(
        comb["bullets"], comb["figures"], comb["tables"], comb["charts"], comb["diagram_groups"], comb["smartart_or_ole"]
    )
    _refresh_slide_quantitative_anchors(comb)
    return comb


def _rebalance_slide_count_and_density(
    slides: list[dict[str, Any]],
    constraints: dict[str, Any],
    is_zh: bool,
    change_log: list[dict[str, Any]],
    has_starting_deck: bool = False,
) -> list[dict[str, Any]]:
    """Enforce explicit slide bounds while strictly preserving starting-deck slide count by default."""
    explicit_cnt = bool(constraints.get("slide_count_explicit"))
    exact_s = constraints.get("exact_slides")
    if isinstance(exact_s, int) and exact_s >= 2:
        min_s = max_s = exact_s
    elif explicit_cnt:
        min_s = int(constraints.get("min_slides") or len(slides))
        max_s = int(constraints.get("max_slides") or max(min_s, len(slides)))
    elif has_starting_deck:
        # Strict preservation of starting slide count when no explicit count change was requested!
        min_s = max_s = len(slides)
    else:
        min_s = int(constraints.get("min_slides") or 7)
        max_s = int(constraints.get("max_slides") or 12)

    out = list(slides)

    # Pass 1: Auto-split dense overflowing slides ONLY when `len(out) < max_s` allows!
    i = 0
    while i < len(out) and len(out) < max_s:
        s = out[i]
        if s["section_role"] != "cover":
            b_list = s.get("bullets", [])
            total_em = sum(visual_em_units(b["text"]) for b in b_list)
            has_media = bool(s.get("figures") or s.get("tables") or s.get("charts") or s.get("diagram_groups"))
            em_cap = 165.0 if has_media else 280.0
            count_cap = 4 if has_media else 6
            if len(b_list) >= 4 and (total_em > em_cap or len(b_list) > count_cap):
                s1, s2 = _partition_slide_without_duplication(s, "(1/2)", "(2/2)")
                out[i:i + 1] = [s1, s2]
                change_log.append({
                    "action": "auto_split_overflow_slide",
                    "detail": f"Split dense slide '{s['title']}' into (1/2) and (2/2) partitioning all native objects without duplication.",
                })
                i += 2
                continue
        i += 1

    # Pass 2: Insert Roadmap slide at position 2 if `len(out) < min_s`
    if len(out) < min_s and not any(s["section_role"] == "outline" for s in out) and out:
        sec_titles = [s["title"] for s in out[1:7]]
        sfile0 = out[0].get("evidence", {}).get("source_file", "")
        outline_slide = {
            "section_role": "outline",
            "layout_role": "title_and_content",
            "title": "汇报提纲与核心证据链结构" if is_zh else "Presentation Roadmap & Evidence Structure",
            "subtitle": "",
            "claim": "汇报提纲与核心证据链结构" if is_zh else "Presentation Roadmap & Evidence Structure",
            "bullets": [{"text": st, "level": 0} for st in sec_titles[:6]],
            "figures": [],
            "tables": [],
            "charts": [],
            "diagram_groups": [],
            "smartart_or_ole": [],
            "speaker_notes": "",
            "notes_review_status": "auto_draft",
            "evidence": {
                "source_file": sfile0,
                "source_files": [sfile0] if sfile0 else [],
                "locator": f"{sfile0} (structural roadmap)" if sfile0 else "Full-deck structural roadmap",
                "quantitative_anchors": [],
                "confidence": "high",
            },
        }
        out.insert(1, outline_slide)
        change_log.append({
            "action": "inserted_roadmap_slide",
            "detail": f"Added roadmap slide to meet target slide count floor ({min_s}).",
        })

    # Pass 3: Split largest multi-bullet content slides without object duplication if still `len(out) < min_s`
    while len(out) < min_s:
        splittable = [
            (idx, len(s.get("bullets", [])))
            for idx, s in enumerate(out)
            if s["section_role"] not in {"cover", "outline"} and len(s.get("bullets", [])) >= 2
        ]
        if not splittable:
            break
        best_idx = max(splittable, key=lambda t: t[1])[0]
        s1, s2 = _partition_slide_without_duplication(out[best_idx], "(I)", "(II)")
        out[best_idx:best_idx + 1] = [s1, s2]

    # Pass 4: Merge adjacent slides losslessly if `len(out) > max_s`
    while len(out) > max_s and len(out) > 2:
        merged_any = False
        for idx in range(len(out) - 2, 0, -1):
            a, b = out[idx], out[idx + 1]
            if a["section_role"] == "cover" or b["section_role"] == "cover":
                continue
            comb = _merge_two_slides_losslessly(a, b)
            out[idx:idx + 2] = [comb]
            change_log.append({
                "action": "merged_adjacent_slides_losslessly_for_slide_budget",
                "detail": f"Merged slides {idx+1} and {idx+2} preserving 100% of native objects, text, and notes to respect max slide budget ({max_s}).",
            })
            merged_any = True
            break
        if not merged_any:
            break

    if len(out) < min_s or len(out) > max_s:
        change_log.append({
            "action": "slide_count_constraint_deviation",
            "detail": f"Planned slide count {len(out)} could not strictly match [{min_s}, {max_s}] without fabricating or dropping source data.",
        })

    return out


def _synchronize_figure_and_table_citations(
    slides: list[dict[str, Any]],
    is_zh: bool,
    change_log: list[dict[str, Any]],
    preserve_paper_source_numbering: bool = False,
) -> None:
    """Keep `source_figure_id` distinct from deck `label`, and only repair verifiably broken figure citations."""
    fig_counter = 0
    tbl_counter = 0

    # Collect all valid source figure numbers across the deck so valid paper citations (e.g. Figure 10) are never clobbered
    known_source_nums: set[str] = set()
    for s in slides:
        for f in s.get("figures", []):
            sfid = str(f.get("source_figure_id", ""))
            m_n = re.search(r"S?\d+[A-Za-z]?", sfid)
            if m_n:
                known_source_nums.add(m_n.group(0).lower())

    total_deck_figs = sum(len(sl.get("figures", [])) for sl in slides)

    for s_idx, s in enumerate(slides, start=1):
        slide_fig_labels: list[str] = []
        for f in s.get("figures", []):
            fig_counter += 1
            src_fid = f.get("source_figure_id") or ""
            if preserve_paper_source_numbering and src_fid and re.match(r"^(?:Figure|Fig\.?|图)\s*S?\d+", src_fid, re.I):
                num_tok = re.search(r"S?\d+[A-Za-z]?", src_fid).group(0)  # type: ignore[union-attr]
                lbl = f"图 {num_tok}" if is_zh else f"Figure {num_tok}"
            else:
                lbl = f.get("label") or (f"图 {fig_counter}" if is_zh else f"Figure {fig_counter}")
            f["figure_number"] = fig_counter
            f["source_figure_id"] = src_fid or lbl
            f["label"] = lbl
            raw_cap = re.sub(r"^\s*(?:Fig(?:ure)?\.?|图)\s*S?\d+[A-Za-z]?[\s:：.\-—]*", "", f.get("caption", ""), flags=re.I).strip()
            if not raw_cap:
                raw_cap = s.get("title", "")[:56]
            loc_short = f.get("locator", "").split("|")[0].strip()
            f["formatted_caption"] = f"{lbl}: {raw_cap}" + (f" [{loc_short}]" if loc_short else "")
            slide_fig_labels.append(lbl)

        slide_tbl_labels: list[str] = []
        for tbl in s.get("tables", []):
            tbl_counter += 1
            src_tid = tbl.get("source_table_id") or ""
            if preserve_paper_source_numbering and src_tid and re.match(r"^(?:Table|Tab\.?|表)\s*S?\d+", src_tid, re.I):
                t_tok = re.search(r"S?\d+[A-Za-z]?", src_tid).group(0)  # type: ignore[union-attr]
                tlbl = f"表 {t_tok}" if is_zh else f"Table {t_tok}"
            else:
                tlbl = tbl.get("label") or (f"表 {tbl_counter}" if is_zh else f"Table {tbl_counter}")
            tbl["table_number"] = tbl_counter
            tbl["source_table_id"] = src_tid or tlbl
            tbl["label"] = tlbl
            raw_tcap = tbl.get("caption", "").strip() or s.get("title", "")[:54]
            tbl["formatted_caption"] = f"{tlbl}: {raw_tcap}" if not raw_tcap.startswith(tlbl) else raw_tcap
            slide_tbl_labels.append(tlbl)

        def _has_exact_label(blob: str, label: str) -> bool:
            return bool(re.search(re.escape(label) + r"(?![0-9A-Za-z])", blob, re.IGNORECASE))

        if slide_fig_labels:
            if s.get("bullets"):
                if len(slide_fig_labels) == 1:
                    target_lbl = slide_fig_labels[0]
                    for b in s["bullets"]:
                        def _fix_invalid_ref(m: re.Match) -> str:
                            num_m = re.search(r"S?\d+[A-Za-z]?", m.group(0))
                            if not num_m:
                                return m.group(0)
                            tok_l = num_m.group(0).lower()
                            if tok_l in known_source_nums:
                                return m.group(0)
                            if tok_l.isdigit() and int(tok_l) > max(1, total_deck_figs):
                                return target_lbl
                            return m.group(0)

                        old_t = b["text"]
                        b["text"] = FIG_REF_RE.sub(_fix_invalid_ref, b["text"])
                        if b["text"] != old_t:
                            change_log.append({
                                "slide": s_idx,
                                "action": "repaired_out_of_range_figure_citation",
                                "detail": f"Repaired unresolvable out-of-range figure reference to '{target_lbl}' on slide {s_idx}.",
                            })
                joined_after = " ".join(b["text"] for b in s["bullets"])
                missing_refs = [lbl for lbl in slide_fig_labels if not _has_exact_label(joined_after, lbl)]
                if missing_refs:
                    cite_str = f"（见 {'、'.join(missing_refs)}）" if is_zh else f" (see {', '.join(missing_refs)})"
                    s["bullets"][0]["text"] = s["bullets"][0]["text"].rstrip("。.") + cite_str
            else:
                cite_note = f"核心视觉证据见 {'、'.join(slide_fig_labels)}。" if is_zh else f"Key visual evidence shown in {', '.join(slide_fig_labels)}."
                s["bullets"] = [{"text": cite_note, "level": 0}]

        if slide_tbl_labels and s.get("bullets"):
            joined_b = " ".join(b["text"] for b in s["bullets"])
            missing_t = [tl for tl in slide_tbl_labels if not _has_exact_label(joined_b, tl)]
            if missing_t:
                tcite = f"（对比数据见 {'、'.join(missing_t)}）" if is_zh else f" (see {', '.join(missing_t)})"
                s["bullets"][0]["text"] = s["bullets"][0]["text"].rstrip("。.") + tcite


def reconcile_source_object_accounting(
    slides: list[dict[str, Any]],
    deck_profile: dict[str, Any] | None,
    explained_omissions: list[str] | None = None,
    explained_duplications: list[str] | None = None,
) -> dict[str, Any]:
    """Verify every `SRC_S*_SHP*` native object from `starting_deck` appears exactly once unless declared."""
    if not deck_profile:
        return {"applicable": False, "passed": True, "missing_object_ids": [], "duplicate_object_ids": []}
    catalog = deck_profile.get("object_catalog", {})
    omitted_ok = set(explained_omissions or [])
    dup_ok = set(explained_duplications or [])
    counts: dict[str, int] = {oid: 0 for oid in catalog}
    for s in slides:
        for k in ("figures", "tables", "charts", "diagram_groups", "smartart_or_ole"):
            for obj in s.get(k, []):
                oid = obj.get("object_id")
                if oid in counts:
                    counts[oid] += 1
    missing = [oid for oid, c in counts.items() if c == 0 and oid not in omitted_ok]
    dups = [oid for oid, c in counts.items() if c > 1 and oid not in dup_ok]
    return {
        "applicable": True,
        "passed": len(missing) == 0 and len(dups) == 0,
        "total_source_objects": len(catalog),
        "missing_object_ids": missing,
        "duplicate_object_ids": dups,
        "explained_omissions": sorted(omitted_ok),
        "explained_duplications": sorted(dup_ok),
    }


def generate_slide_plan(
    assets: dict[str, Any],
    template_profile: dict[str, Any],
    deck_profile: dict[str, Any] | None,
    paper_profile: dict[str, Any],
) -> dict[str, Any]:
    constraints = assets.get("constraints", {})
    sample_blob = (paper_profile.get("paper_title") or "")
    if deck_profile:
        for s in deck_profile.get("slides", [])[:4]:
            sample_blob += " " + s.get("title", "") + " " + " ".join(b.get("text", "") for b in s.get("bullets", []))
    for sec in paper_profile.get("sections", [])[:3]:
        sample_blob += " " + sec.get("heading", "")

    lang_pref = str(constraints.get("language", "auto")).lower()
    is_zh = True if (lang_pref.startswith("zh") or "中文" in lang_pref) else (False if lang_pref.startswith("en") else contains_cjk(sample_blob))

    has_deck = bool(deck_profile and deck_profile.get("slides"))
    if has_deck:
        slides, change_log = _build_from_starting_deck(deck_profile, paper_profile, constraints, is_zh)  # type: ignore[arg-type]
    else:
        slides, change_log = _build_from_paper(paper_profile, constraints, is_zh)

    hybrid_discrepancies = detect_hybrid_discrepancies(slides, paper_profile) if has_deck else []
    slides = _rebalance_slide_count_and_density(slides, constraints, is_zh, change_log, has_starting_deck=has_deck)
    _synchronize_figure_and_table_citations(slides, is_zh, change_log, preserve_paper_source_numbering=(not has_deck))

    total_sec = max(
        len(slides),
        int(constraints.get("duration_seconds") or int(round(float(constraints.get("duration_minutes", 12.0)) * 60.0))),
    )
    intervals = allocate_weighted_durations(slides, total_sec)
    deck_title_short = (slides[0]["title"][:38] + "…") if (slides and len(slides[0]["title"]) > 40) else (slides[0]["title"] if slides else "")
    default_footer = template_profile.get("sample_footer_hint") or deck_title_short

    for idx, (s, (st_t, en_t)) in enumerate(zip(slides, intervals), start=1):
        s["slide_number"] = idx
        s["allocated_duration_sec"] = en_t - st_t
        s["footer_text"] = s.get("footer_text") or default_footer
        s["speaker_notes"] = build_non_redundant_notes(
            s, idx, len(slides), st_t, en_t, is_zh, preserve_original_migration_notes=has_deck,
        )

    obj_accounting = reconcile_source_object_accounting(slides, deck_profile)
    storyline = {
        "research_problem": next((s["claim"] for s in slides if s["section_role"] == "problem"), slides[0]["title"] if slides else ""),
        "methodology": next((s["claim"] for s in slides if s["section_role"] == "method"), "Structured methodological pipeline"),
        "key_results": [s["claim"] for s in slides if s["section_role"] == "results"],
        "limitations_and_scope": next((s["claim"] for s in slides if s["section_role"] == "limitations"), "Documented scope boundaries"),
        "conclusion": next((s["claim"] for s in slides if s["section_role"] == "conclusion"), slides[-1]["claim"] if slides else ""),
    }

    return {
        "case_id": assets.get("case_id", "ppt-case"),
        "mode": assets.get("mode", "paper_to_template"),
        "reviewed_by_agent": False,
        "language": "zh" if is_zh else "en",
        "constraints": constraints,
        "total_allocated_seconds": sum(s.get("allocated_duration_sec", 0) for s in slides),
        "target_aspect_ratio": template_profile.get("aspect_ratio", "16:9"),
        "unified_footer_text": default_footer,
        "storyline": storyline,
        "slide_count": len(slides),
        "slides": slides,
        "hybrid_discrepancies": hybrid_discrepancies,
        "source_object_accounting": obj_accounting,
        "planning_changes": change_log,
    }


def apply_compact_edits(
    draft_plan: dict[str, Any],
    edits_doc: dict[str, Any],
    template_profile: dict[str, Any],
    deck_profile: dict[str, Any] | None,
    paper_profile: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Compile compact `/app/work/edits.json` onto `draft_plan` with strict JSON-pointer diagnostics."""
    diagnostics: list[str] = []
    if not isinstance(edits_doc, dict):
        return draft_plan, ["/: edits.json root must be a JSON object"]

    plan = copy.deepcopy(draft_plan)
    if isinstance(edits_doc.get("reviewed_by_agent"), bool):
        plan["reviewed_by_agent"] = edits_doc["reviewed_by_agent"]
    if isinstance(edits_doc.get("unified_footer_text"), str) and edits_doc["unified_footer_text"].strip():
        plan["unified_footer_text"] = edits_doc["unified_footer_text"].strip()
    if isinstance(edits_doc.get("storyline"), dict):
        plan.setdefault("storyline", {}).update(edits_doc["storyline"])

    explained_omissions = [str(x) for x in edits_doc.get("explained_omissions", []) if isinstance(x, str)]
    explained_duplications = [str(x) for x in edits_doc.get("explained_duplications", []) if isinstance(x, str)]

    # Build fast lookup maps from paged paper source_index & starting deck object catalog
    src_idx = paper_profile.get("source_index", {})
    para_by_id = {p["evidence_id"]: p for p in src_idx.get("paragraphs", []) if p.get("evidence_id")}
    fig_by_id = {f["evidence_id"]: f for f in src_idx.get("figures", []) if f.get("evidence_id")}
    tbl_by_id = {t["evidence_id"]: t for t in src_idx.get("tables", []) if t.get("evidence_id")}

    valid_layout_parts = {li["layout_partname"] for li in template_profile.get("layouts", [])}
    valid_layout_names = {(li.get("name") or "").lower() for li in template_profile.get("layouts", [])}

    all_paper_text = " ".join(p.get("text", "") for p in src_idx.get("paragraphs", []))
    for pt in src_idx.get("tables", []):
        for rw in pt.get("rows", []):
            all_paper_text += " " + " ".join(str(x) for x in rw)

    # Branch A: Migration delta overrides (`slide_edits` keyed by `source_slide_number` or `slide_number`)
    if "slide_edits" in edits_doc:
        se_list = edits_doc["slide_edits"]
        if not isinstance(se_list, list):
            diagnostics.append("/slide_edits: must be an array of slide edit objects")
        else:
            slides = list(plan.get("slides", []))
            prior_discrepancies = plan.get("hybrid_discrepancies", [])
            if "slides" in edits_doc:
                diagnostics.append("/slides: choose slide_edits OR slides to avoid replacing migrated objects")
                return draft_plan, diagnostics
            for e_i, ed in enumerate(se_list):
                ptr = f"/slide_edits/{e_i}"
                if not isinstance(ed, dict):
                    diagnostics.append(f"{ptr}: must be an object")
                    continue
                requested = {key: ed[key] for key in ("source_slide_number", "slide_number") if key in ed}
                if not requested or any(type(n) is not int or n < 1 for n in requested.values()):
                    diagnostics.append(f"{ptr}: provide a positive integer source_slide_number or slide_number")
                    continue
                matches = [k for k, s in enumerate(slides) if all(s.get(key) == n for key,n in requested.items())]
                if len(matches) != 1:
                    diagnostics.append(f"{ptr}: selector {requested} matched {len(matches)} slides. Use an unambiguous slide_number.")
                    continue
                matched_idx = matches[0]
                target_s = slides[matched_idx]
                slide_disc_toks = {
                    hd.get("draft_token")
                    for hd in prior_discrepancies
                    if hd.get("slide_number") in (target_s.get("slide_number"), target_s.get("source_slide_number"))
                    and hd.get("draft_token")
                }

                if "target_layout_partname" in ed:
                    lp = str(ed["target_layout_partname"])
                    if lp not in valid_layout_parts:
                        diagnostics.append(f"{ptr}/target_layout_partname: unknown layout part '{lp}'")
                    else:
                        target_s["target_layout_partname"] = lp
                if "target_layout_name" in ed:
                    ln = str(ed["target_layout_name"])
                    if ln.lower() not in valid_layout_names:
                        diagnostics.append(f"{ptr}/target_layout_name: unknown layout name '{ln}'")
                    else:
                        target_s["target_layout_name"] = ln

                edited_text_fields = False
                for str_field in ("title", "subtitle", "claim", "speaker_notes", "section_role", "layout_role", "migration_status"):
                    if isinstance(ed.get(str_field), str):
                        target_s[str_field] = ed[str_field]
                        if str_field in {"title", "subtitle", "claim"}:
                            edited_text_fields = True
                        if str_field == "title":
                            target_s.pop("title_runs", None)
                            if "claim" not in ed:
                                target_s["claim"] = ed["title"]
                        if str_field == "subtitle":
                            target_s.pop("subtitle_runs", None)
                        if str_field == "speaker_notes":
                            target_s["notes_review_status"] = "reviewed_by_agent"
                if "bullets" in ed:
                    if not isinstance(ed["bullets"], list):
                        diagnostics.append(f"{ptr}/bullets: must be an array")
                    else:
                        edited_text_fields = True
                        target_s["bullets"] = [
                            {"text": b.strip(), "level": 0} if isinstance(b, str)
                            else {"text": str(b.get("text", "")).strip(), "level": int(b.get("level", 0))}
                            for b in ed["bullets"]
                            if (b.strip() if isinstance(b, str) else str(b.get("text", "")).strip())
                        ]

                if edited_text_fields:
                    ev_s = target_s.setdefault("evidence", {})
                    orig_immut = list(ev_s.get("immutable_source_quantitative_anchors", []))
                    new_blob = target_s.get("title", "") + " " + " ".join(b.get("text", "") for b in target_s.get("bullets", []))
                    new_quants = extract_quantitative_tokens(new_blob)
                    paper_verified_new: list[str] = []
                    for nq in new_quants:
                        in_orig = any(contains_quant_token_exact(nq, oq) or nq == oq for oq in orig_immut)
                        in_paper = bool(all_paper_text and contains_quant_token_exact(all_paper_text, nq))
                        if in_paper:
                            paper_verified_new.append(nq)
                        if not in_orig and not in_paper:
                            diagnostics.append(
                                f"{ptr}: authored quantitative token '{nq}' not verified in starting deck or source paper"
                            )
                    ev_s["quantitative_anchors"] = new_quants
                    if slide_disc_toks and paper_verified_new:
                        reconciled = [dt for dt in slide_disc_toks if dt and not contains_quant_token_exact(new_blob, dt)]
                        if reconciled:
                            ev_s["reconciled_draft_discrepancies"] = reconciled
                            updated_immut = [oq for oq in orig_immut if oq not in reconciled]
                            for pv in paper_verified_new:
                                if pv not in updated_immut:
                                    updated_immut.append(pv)
                            ev_s["immutable_source_quantitative_anchors"] = updated_immut

                if isinstance(ed.get("evidence_ids"), list):
                    e_locs = []
                    for k_i, eid in enumerate(ed["evidence_ids"]):
                        ref = para_by_id.get(eid) or fig_by_id.get(eid) or tbl_by_id.get(eid)
                        if ref is None:
                            diagnostics.append(f"{ptr}/evidence_ids/{k_i}: unknown source evidence_id '{eid}'")
                        elif ref.get("locator"):
                            e_locs.append(ref["locator"])
                    if e_locs:
                        target_s.setdefault("evidence", {})["paper_corroboration_locators"] = e_locs

                op = ed.get("operation")
                if op == "split":
                    s1, s2 = _partition_slide_without_duplication(target_s, "(1/2)", "(2/2)")
                    slides[matched_idx:matched_idx + 1] = [s1, s2]
                elif op == "merge_into_prev" and matched_idx == 0:
                    diagnostics.append(f"{ptr}/operation: first slide has no previous slide")
                elif op == "merge_into_prev" and matched_idx > 0:
                    comb = _merge_two_slides_losslessly(slides[matched_idx - 1], target_s)
                    slides[matched_idx - 1:matched_idx + 1] = [comb]
                if op in ("split", "merge_into_prev"):
                    for new_number, updated_slide in enumerate(slides, 1):
                        updated_slide["slide_number"] = new_number

            plan["slides"] = slides
            if all_paper_text:
                plan["hybrid_discrepancies"] = detect_hybrid_discrepancies(slides, paper_profile)

    # Branch B: Compact paper-authoring slide records (`slides` referencing `evidence_ids`)
    if "slides" in edits_doc:
        raw_s_list = edits_doc["slides"]
        if not isinstance(raw_s_list, list) or not raw_s_list:
            diagnostics.append("/slides: must be a non-empty array of slide specs")
        else:
            compiled_slides: list[dict[str, Any]] = []
            for s_i, spec_s in enumerate(raw_s_list):
                ptr = f"/slides/{s_i}"
                if not isinstance(spec_s, dict):
                    diagnostics.append(f"{ptr}: slide entry must be an object")
                    continue
                role = str(spec_s.get("section_role", "cover" if s_i == 0 else "results"))
                title = str(spec_s.get("title", "")).strip()
                if not title:
                    diagnostics.append(f"{ptr}/title: non-empty title/assertion is required")
                eids = spec_s.get("evidence_ids", [])
                if not isinstance(eids, list):
                    diagnostics.append(f"{ptr}/evidence_ids: must be an array of source IDs")
                    eids = []

                resolved_figs = list(spec_s.get("figures", []))
                resolved_tbls = list(spec_s.get("tables", []))
                resolved_paras: list[dict[str, Any]] = []
                locs: list[str] = []
                sfiles: list[str] = []
                immutable_quants: list[str] = []

                for k_i, eid in enumerate(eids):
                    if eid in para_by_id:
                        p = para_by_id[eid]
                        resolved_paras.append(p)
                        if p.get("locator") and p["locator"] not in locs:
                            locs.append(p["locator"])
                        if p.get("source_file") and p["source_file"] not in sfiles:
                            sfiles.append(p["source_file"])
                        for qt in p.get("quant_tokens", []):
                            if qt not in immutable_quants:
                                immutable_quants.append(qt)
                    elif eid in fig_by_id:
                        fg = fig_by_id[eid]
                        resolved_figs.append({
                            "evidence_id": eid,
                            "source_figure_id": fg.get("source_figure_id", ""),
                            "embed_path": fg["embed_path"],
                            "source_path": fg["source_path"],
                            "px_width": fg["px_width"],
                            "px_height": fg["px_height"],
                            "aspect_ratio": fg["aspect_ratio"],
                            "caption": spec_s.get("figure_caption") or fg.get("caption_hint", ""),
                            "locator": fg.get("locator", ""),
                        })
                        if fg.get("locator") and fg["locator"] not in locs:
                            locs.append(fg["locator"])
                        if fg.get("source_file") and fg["source_file"] not in sfiles:
                            sfiles.append(fg["source_file"])
                    elif eid in tbl_by_id:
                        tb = tbl_by_id[eid]
                        resolved_tbls.append({
                            "evidence_id": eid,
                            "source_table_id": tb.get("source_table_id", ""),
                            "caption": spec_s.get("table_caption") or tb.get("caption", ""),
                            "rows": tb["rows"],
                            "merges": tb.get("merges", []),
                            "locator": tb.get("locator", ""),
                        })
                        if tb.get("locator") and tb["locator"] not in locs:
                            locs.append(tb["locator"])
                        if tb.get("source_file") and tb["source_file"] not in sfiles:
                            sfiles.append(tb["source_file"])
                        for rw in tb.get("rows", []):
                            for qt in extract_quantitative_tokens(" ".join(rw)):
                                if qt not in immutable_quants:
                                    immutable_quants.append(qt)
                    else:
                        diagnostics.append(f"{ptr}/evidence_ids/{k_i}: unknown evidence_id '{eid}'")

                raw_bullets = spec_s.get("bullets")
                if isinstance(raw_bullets, list):
                    bullets = [
                        {"text": b.strip(), "level": 0} if isinstance(b, str)
                        else {"text": str(b.get("text", "")).strip(), "level": int(b.get("level", 0))}
                        for b in raw_bullets
                        if (b.strip() if isinstance(b, str) else str(b.get("text", "")).strip())
                    ]
                elif role == "cover":
                    bullets = []
                else:
                    bullets = [{"text": p["text"], "level": 0, "evidence_id": p["evidence_id"]} for p in resolved_paras[:4]]

                # Verify authored bullets never introduce unverified quantitative numbers absent from mapped evidence!
                slide_planned_blob = title + " " + " ".join(b["text"] for b in bullets)
                for rtb in resolved_tbls:
                    for rw in rtb.get("rows", []):
                        slide_planned_blob += " " + " ".join(str(x) for x in rw)
                for ch_spec in spec_s.get("charts", []):
                    for sr in ch_spec.get("series", []):
                        slide_planned_blob += " " + " ".join(str(v) for v in sr.get("values", []) if v is not None)
                slide_planned_quants = extract_quantitative_tokens(slide_planned_blob)

                if resolved_paras or resolved_tbls or resolved_figs:
                    source_blob = " ".join(p["text"] for p in resolved_paras)
                    for eid in eids:
                        original = fig_by_id.get(eid) or tbl_by_id.get(eid) or {}
                        source_blob += " " + str(original.get("caption_hint") or original.get("caption") or "")
                    for rtb in resolved_tbls:
                        for rw in rtb.get("rows", []):
                            source_blob += " " + " ".join(str(x) for x in rw)
                    authored_blob = " ".join((title, str(spec_s.get("subtitle") or ""), str(spec_s.get("claim") or ""), str(spec_s.get("figure_caption") or ""), str(spec_s.get("table_caption") or ""), " ".join(b["text"] for b in bullets)))
                    for aq in extract_quantitative_tokens(authored_blob):
                        if not contains_quant_token_exact(source_blob, aq):
                            diagnostics.append(f"{ptr}/bullets: authored number '{aq}' not found in bound source evidence_ids {eids}")

                ev_obj = spec_s.get("evidence") if isinstance(spec_s.get("evidence"), dict) else {}
                final_sfs = sfiles or (ev_obj.get("source_files") or ([ev_obj["source_file"]] if ev_obj.get("source_file") else []))
                final_loc = " | ".join(locs) or ev_obj.get("locator", "")
                compiled_slides.append({
                    "slide_number": s_i + 1,
                    "section_role": role,
                    "layout_role": spec_s.get("layout_role") or ("cover" if role == "cover" and not resolved_figs and not resolved_tbls else _choose_content_layout_role(bullets, resolved_figs, resolved_tbls, spec_s.get("charts", []))),
                    "target_layout_partname": spec_s.get("target_layout_partname"),
                    "target_layout_name": spec_s.get("target_layout_name"),
                    "title": title,
                    "subtitle": str(spec_s.get("subtitle", "")),
                    "claim": str(spec_s.get("claim", title)),
                    "bullets": bullets,
                    "figures": resolved_figs,
                    "tables": resolved_tbls,
                    "charts": list(spec_s.get("charts", [])),
                    "diagram_groups": list(spec_s.get("diagram_groups", [])),
                    "smartart_or_ole": list(spec_s.get("smartart_or_ole", [])),
                    "speaker_notes": str(spec_s.get("speaker_notes", "")),
                    "notes_review_status": "reviewed_by_agent" if str(spec_s.get("speaker_notes", "")).strip() else "auto_draft",
                    "footer_text": str(spec_s.get("footer_text", "")),
                    "evidence": {
                        "source_file": final_sfs[0] if final_sfs else "",
                        "source_files": final_sfs,
                        "locator": final_loc,
                        "evidence_ids": list(eids),
                        "bound_source_quant_pool": immutable_quants,
                        "immutable_source_quantitative_anchors": slide_planned_quants,
                        "quantitative_anchors": slide_planned_quants,
                        "confidence": ev_obj.get("confidence", "high" if (final_sfs and final_loc) else "low_unmapped_custom_slide"),
                    },
                })
            plan["slides"] = compiled_slides

    plan["source_object_accounting"] = reconcile_source_object_accounting(
        plan.get("slides", []), deck_profile, explained_omissions, explained_duplications,
    )
    plan = normalize_existing_plan(plan, template_profile)
    return plan, diagnostics


def normalize_existing_plan(plan: dict[str, Any], template_profile: dict[str, Any]) -> dict[str, Any]:
    """Idempotently normalize a plan with safe type guards (never crashing on malformed strings/dicts)."""
    if not isinstance(plan, dict):
        raise ValueError("Slide plan root must be a JSON object.")
    raw_slides = plan.get("slides")
    if not isinstance(raw_slides, list):
        raise ValueError("Slide plan 'slides' must be a JSON array.")

    is_zh = plan.get("language", "zh") == "zh" or any(contains_cjk(str(s.get("title", ""))) for s in raw_slides if isinstance(s, dict))
    constraints = plan.get("constraints") if isinstance(plan.get("constraints"), dict) else {}
    try:
        dur_sec = max(
            max(1, len(raw_slides)),
            int(constraints.get("duration_seconds") or int(round(float(constraints.get("duration_minutes", 12.0)) * 60.0))),
        )
    except (TypeError, ValueError):
        dur_sec = 720

    default_footer = (
        str(plan.get("unified_footer_text") or "")
        or str(template_profile.get("sample_footer_hint") or "")
        or (str(raw_slides[0].get("title", ""))[:38] if raw_slides and isinstance(raw_slides[0], dict) else "")
    )

    slides: list[dict[str, Any]] = [s for s in raw_slides if isinstance(s, dict)]
    fig_ord = 0
    tbl_ord = 0
    for idx, s in enumerate(slides, start=1):
        s["slide_number"] = idx
        for list_k in ("bullets", "figures", "tables", "charts", "diagram_groups", "smartart_or_ole"):
            if not isinstance(s.get(list_k), list):
                s[list_k] = []
        s.setdefault("section_role", "cover" if idx == 1 else "results")

        norm_b = []
        for b in s["bullets"]:
            if isinstance(b, str) and b.strip():
                norm_b.append({"text": b.strip(), "level": 0})
            elif isinstance(b, dict) and str(b.get("text", "")).strip():
                try:
                    lvl = int(b.get("level", 0) or 0)
                except (TypeError, ValueError):
                    lvl = 0
                entry_b = dict(b)
                entry_b["text"] = str(b["text"]).strip()
                entry_b["level"] = min(2, max(0, lvl))
                norm_b.append(entry_b)
        s["bullets"] = norm_b

        for fg in s["figures"]:
            if not isinstance(fg, dict):
                continue
            fig_ord += 1
            fg.setdefault("figure_number", fig_ord)
            fg.setdefault("label", fg.get("source_figure_id") or (f"图 {fig_ord}" if is_zh else f"Figure {fig_ord}"))
            fg.setdefault("source_figure_id", fg["label"])
            if not fg.get("formatted_caption"):
                cap_raw = str(fg.get("caption", "")).strip() or str(s.get("title", ""))[:56]
                fg["formatted_caption"] = f"{fg['label']}: {cap_raw}" if not cap_raw.startswith(str(fg["label"])) else cap_raw

        for tb in s["tables"]:
            if not isinstance(tb, dict):
                continue
            tbl_ord += 1
            tb.setdefault("table_number", tbl_ord)
            tb.setdefault("label", tb.get("source_table_id") or (f"表 {tbl_ord}" if is_zh else f"Table {tbl_ord}"))
            tb.setdefault("source_table_id", tb["label"])
            if not tb.get("formatted_caption"):
                tcap = str(tb.get("caption", "")).strip() or str(s.get("title", ""))[:54]
                tb["formatted_caption"] = f"{tb['label']}: {tcap}" if not tcap.startswith(str(tb["label"])) else tcap

        if not s.get("layout_role"):
            s["layout_role"] = (
                "cover"
                if (s["section_role"] == "cover" and not s["tables"] and not s["charts"] and not s["figures"] and not s["diagram_groups"])
                else _choose_content_layout_role(s["bullets"], s["figures"], s["tables"], s["charts"], s["diagram_groups"], s["smartart_or_ole"])
            )
        s.setdefault("claim", s.get("title", ""))
        if not isinstance(s.get("evidence"), dict):
            s["evidence"] = {
                "source_file": "",
                "source_files": [],
                "locator": "",
                "quantitative_anchors": [],
                "confidence": "low_unmapped_custom_slide",
            }
        if not s["evidence"].get("quantitative_anchors"):
            _refresh_slide_quantitative_anchors(s)
        s["footer_text"] = s.get("footer_text") or default_footer

    intervals = allocate_weighted_durations(slides, dur_sec)
    for idx, (s, (st_t, en_t)) in enumerate(zip(slides, intervals), start=1):
        s["allocated_duration_sec"] = en_t - st_t
        if not str(s.get("speaker_notes", "")).strip():
            s["speaker_notes"] = build_non_redundant_notes(s, idx, len(slides), st_t, en_t, is_zh)

    plan["slides"] = slides
    plan["slide_count"] = len(slides)
    plan["total_allocated_seconds"] = sum(s.get("allocated_duration_sec", 0) for s in slides)
    return plan
