#!/usr/bin/env python3
"""Structured Scientific Paper Extractor with Occurrence-Level Evidence Index (v3.0).

Key v3.0 capabilities (Python 3.10+ compatible):
1. Document-scoped stable identifiers (`doc_01`, `doc_02`, `doc_01::Fig. 1`, `doc_01:occ_0001`)
   disambiguating multi-document inputs even when filenames and `Fig. 1` / `Table 1` IDs collide.
2. Dynamic gutter-detected multi-column reading-order reconstruction from line-level PDF spans,
   plus multi-block caption continuation stitching.
3. Global wall-clock bounded OCR (`max_ocr_seconds`, max 2 invocations/page) preserving TSV line
   coordinates and word confidence (`ocr_confidence`), marking OCR-derived numbers as pending
   confirmation, and reporting `unreadable_scanned_no_ocr` when scanned pages yield no usable text.
4. Shared minimum-cost spatial assignment across figures and tables, multi-panel figure union
   within strict sibling-caption fences, rescue of ALL unmatched ruled tables, and borderless
   column-aligned table extraction with multi-page continuation provenance.
5. Nuanced evidence classification (`experimental_data`, `mixed_comparison`, `schematic_conceptual`,
   `prior_work_baseline`, `setup_or_taxonomy`, `equation_formulation`, `unverified`) and
   occurrence-level quantitative indexing `(value_float, sign, exponent, unit, metric_name,
   condition_or_method, evidence_scope)` without dropping repeated values across rows/metrics.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 preferred import
except ImportError:  # pragma: no cover
    import fitz  # type: ignore


HEADING_PATTERNS = [
    re.compile(r"^(?:Abstract|ABSTRACT|摘\s*要)\s*[:.：—-]?\s*$"),
    re.compile(
        r"^(?:[IVXLC]+\.|[0-9]+(?:\.[0-9]+){0,2}\.?)\s+"
        r"([A-Z][A-Za-z0-9\s,&/():\-]{2,85}|[\u4e00-\u9fff][^\n]{1,45})$"
    ),
    re.compile(
        r"^(?:Introduction|Background|Related\s+Work|Preliminaries|Problem\s+Formulation|"
        r"Method(?:s|ology)?|Proposed\s+(?:Method|Framework|Approach)|Materials?\s+and\s+Methods?|"
        r"Experimental\s+Setup|Experiments?(?:\s+and\s+Results)?|Results?(?:\s+and\s+Discussion)?|"
        r"Evaluation|Ablation\s+Stud(?:y|ies)|Discussion|Limitations?(?:\s+and\s+Future\s+Work)?|"
        r"Conclusion(?:s)?|Summary|References|Bibliography|Acknowledgments?|Appendix|"
        r"引\s*言|研究背景|相关工作|研究方法|方法与原理|实验设置|实验与结果|结果与分析|消融实验|"
        r"讨论与局限|局限性|结\s*论|总结与展望|参考文献|致\s*谢|附\s*录)\s*$",
        re.IGNORECASE,
    ),
]

CAPTION_RE = re.compile(
    r"^\s*(?P<kind>Fig(?:ure)?\.?|FIG(?:URE)?\.?|图|Table|TABLE|Tab\.?|表|Scheme|Algorithm|算法)"
    r"\s*(?P<num>S?\d+[A-Za-z]?(?:[-–.]\d+)?)"
    r"(?:\s*\((?P<cont>continued|cont\.?|续表?)\))?"
    r"\s*(?P<sep>[:.|：—\-]\s*|\s+)(?P<body>.+)$",
    re.DOTALL | re.IGNORECASE,
)

PROSE_REF_VERBS_RE = re.compile(
    r"^(?:shows?|illustrates?|demonstrates?|summarizes?|compares?|lists?|presents?|depicts?|reveals?|"
    r"confirms?|indicates?|drops?|reports?|plots?|is\s+|are\s+|was\s+|were\s+|can\s+|in\s+|and\s+|has\s+|have\s+|"
    r"展示|显示|表明|给出|总结|对比|列出|说明|描述|呈现|为\s|中)",
    re.IGNORECASE,
)

KNOWN_UNITS_ALT = (
    r"%|‰|°C|K|ms|μs|us|ns|s|min|h|Hz|kHz|MHz|GHz|GB|MB|KB|TB|GiB|MiB|"
    r"TFLOPs|GFLOPs|MFLOPs|FLOPs|params|dB|dBm|nm|μm|um|mm|cm|m|km|"
    r"mg|g|kg|mL|L|mol|mmol|μM|mM|eV|meV|V|mV|A|mA|W|mW|kW|"
    r"Pa|kPa|MPa|GPa|fps|FPS|bps|kbps|Mbps|Gbps|fold|×|倍"
)

NUMBER_OCCURRENCE_RE = re.compile(
    r"(?<![A-Za-z0-9_/.])"
    r"(?P<cmp>[~≈<>≤≥]\s*)?"
    r"(?P<sign>[+\-−])?"
    r"(?P<digits>\d+(?:,\d{3})*(?:\.\d+)?)"
    r"(?P<exp>[eE][+\-−]?\d+|\s*[×xX]\s*10\^[+\-−]?\d+)?"
    r"(?:\s*(?P<pm>[±]\s*\d+(?:\.\d+)?(?:[eE][+\-−]?\d+)?))?"
    r"(?:\s*(?P<unit>" + KNOWN_UNITS_ALT + r"))?"
    r"(?![A-Za-z0-9_])"
)

PVAL_RE = re.compile(r"\bp\s*[<≤=]\s*0\.\d+(?:[eE][+\-−]?\d+)?\b", re.IGNORECASE)
CI_RE = re.compile(r"\b(?:95%\s*CI\s*[:=]?\s*\[?[-−+\d.,\s–to]+\]?|mean\s*±\s*(?:SD|SEM|std))\b", re.IGNORECASE)
SAMPLE_N_RE = re.compile(r"\bn\s*=\s*\d+(?:,\d{3})*\b", re.IGNORECASE)

ABBREV_DOT_RE = re.compile(
    r"\b(Fig|Figs|Tab|Tabs|Eq|Eqs|Sec|Secs|Ch|No|Vol|Dr|Prof|al|vs|cf|ca|approx|e\.g|i\.e)\.",
    re.IGNORECASE,
)

SCHEMATIC_KEYWORDS = (
    "schematic", "overview of", "architecture of", "system architecture", "framework of",
    "overall framework", "pipeline", "workflow", "conceptual", "illustration of", "diagram of",
    "mechanism diagram", "proposed architecture", "示意图", "架构图", "总体框架", "流程图",
    "工作流", "概念图", "原理示意", "结构示意", "方法框架",
)

SETUP_TAXONOMY_TABLE_KEYWORDS = (
    "hyperparameter", "hyper-parameter", "notation", "symbol", "terminology", "taxonomy",
    "configuration settings", "training settings", "dataset summary", "architecture specification",
    "超参数", "符号说明", "参数配置", "术语表", "分类体系",
)

EMPIRICAL_KEYWORDS = (
    "accuracy", "precision", "recall", "f1", "auc", "rmse", "mae", "psnr", "ssim", "bleu",
    "rouge", "latency", "throughput", "speedup", "ablation", "error bar", "standard deviation",
    "mean ±", "confidence interval", "p <", "p=", "benchmark", "comparison with", "measured",
    "spectrum", "spectra", "curve", "distribution", "准确率", "召回率", "误差", "延迟", "吞吐",
    "消融", "对比结果", "实验结果", "实测", "均值", "标准差", "显著性",
)

SIMULATION_KEYWORDS = (
    "numerical simulation", "simulated", "monte carlo simulation", "synthetic toy",
    "analytical simulation", "数值仿真", "仿真结果", "模拟仿真",
)

PURE_REPRODUCED_PRIOR_PATTERNS = [
    re.compile(r"\b(?:adapted|reproduced|reprinted|taken|modified)\s+from\b", re.IGNORECASE),
    re.compile(r"^(?:引自|改编自|转引自|据文献)\s*(?:\[\d+\])?"),
]

CITATION_CUE_PATTERNS = [
    re.compile(r"\[\d+(?:\s*[-,]\s*\d+)*\]"),
    re.compile(r"\b[A-Z][a-z]+\s+et\s+al\.\s*(?:\[\d+\]|\(\d{4}\))?"),
    re.compile(r"(?:现有方法|前人工作|文献基线)"),
]

OWN_WORK_MARKERS = (
    "our ", "ours", "we propose", "we present", "we achieve", "we observe", "this paper",
    "this work", "proposed", "本文", "我们提出", "本研究", "本方法", "本工作",
)

PERCENT_METRIC_HEADERS_ZH = ("准确率", "精确率", "召回率", "错误率", "命中率", "成功率", "覆盖率", "压缩率", "提升率")
NON_PERCENT_RATE_HEADERS_ZH = ("采样率", "帧率", "学习率", "吞吐率", "波特率", "传输率", "码率", "斜率", "曲率", "速率", "频率", "功率")


def _split_academic_sentences(text: str) -> list[str]:
    sentinel = "\u2024"
    protected = ABBREV_DOT_RE.sub(lambda m: m.group(0)[:-1] + sentinel, text)
    parts = re.split(r"(?<=[.!?;])\s+|(?<=[。！？；])\s*", protected)
    return [p.replace(sentinel, ".").strip() for p in parts if p.strip()]


def classify_section_role(heading: str) -> str:
    h = heading.lower()
    if any(k in h for k in ("abstract", "摘要")):
        return "abstract"
    if any(k in h for k in ("related work", "literature", "prior", "相关工作", "文献综述")):
        return "prior_work"
    if any(k in h for k in ("introduction", "background", "motivation", "problem", "引言", "背景", "问题")):
        return "problem_motivation"
    if any(k in h for k in ("reference", "bibliography", "acknowledg", "参考文献", "致谢")):
        return "references"
    if any(k in h for k in ("limitation", "threat", "future work", "broader impact", "局限", "不足")):
        return "limitations_discussion"
    if any(k in h for k in ("conclusion", "summary", "takeaway", "结论", "总结")):
        return "conclusion"
    if any(k in h for k in ("ablation", "消融")):
        return "ablation_analysis"
    if any(k in h for k in ("setup", "dataset", "implementation", "实验设置", "数据集", "实验条件")):
        return "experimental_setup"
    if any(k in h for k in ("experiment", "result", "evaluation", "performance", "benchmark", "实验", "结果", "评估", "性能")):
        return "results_evidence"
    if any(k in h for k in ("discussion", "analysis", "讨论", "分析")):
        return "discussion"
    if any(k in h for k in ("method", "approach", "framework", "architecture", "algorithm", "model", "formulation", "方法", "框架", "模型", "算法", "原理")):
        return "method_mechanism"
    return "body_general"


def classify_visual_evidence(
    kind_raw: str,
    caption_text: str,
    mention_sentences: list[str],
    section_role: str,
    structured_rows: list[list[str]] | None = None,
) -> dict[str, Any]:
    """Classify visual into experimental_data, mixed_comparison, schematic_conceptual, prior_work_baseline, setup_or_taxonomy, or unverified."""
    kl = kind_raw.lower()
    is_table = kl.startswith("tab") or "表" in kl
    cap_lower = caption_text.lower()
    blob = (caption_text + " " + " ".join(mention_sentences[:3])).lower()
    rows_blob = " ".join(" ".join(r) for r in (structured_rows or [])[:12]).lower()
    combined_all = f"{blob} {rows_blob}"

    is_sim = any(sk in combined_all for sk in SIMULATION_KEYWORDS)
    scope_tag = "simulation" if is_sim else "own_empirical"

    for pat in PURE_REPRODUCED_PRIOR_PATTERNS:
        if pat.search(caption_text):
            return {
                "evidence_kind": "prior_work_baseline",
                "evidence_scope": "prior_work_baseline",
                "confidence": "high",
                "usage_rule": "Reproduced/adapted from external literature; cite source explicitly and NEVER claim as this paper's empirical result.",
            }

    has_prior_cues = any(p.search(caption_text) or p.search(rows_blob) for p in CITATION_CUE_PATTERNS)
    has_own_cues = any(m in combined_all for m in OWN_WORK_MARKERS)

    if is_table:
        if any(k in cap_lower for k in SETUP_TAXONOMY_TABLE_KEYWORDS):
            return {
                "evidence_kind": "setup_or_taxonomy",
                "evidence_scope": "setup_parameter",
                "confidence": "high",
                "usage_rule": "Configuration, notation, or taxonomy summary table; use for setup/method context rather than empirical performance claims.",
            }
        if section_role == "prior_work" or (
            any(k in cap_lower for k in ("literature survey", "prior studies", "existing methods summary", "文献综述", "相关工作对比"))
            and not has_own_cues
        ):
            return {
                "evidence_kind": "prior_work_baseline",
                "evidence_scope": "prior_work_baseline",
                "confidence": "medium",
                "usage_rule": "Prior-work summary table; retain literature citations and do NOT claim as this paper's empirical benchmark.",
            }
        if has_prior_cues and (has_own_cues or section_role in ("results_evidence", "ablation_analysis")):
            return {
                "evidence_kind": "mixed_comparison",
                "evidence_scope": "mixed_own_and_prior",
                "confidence": "high",
                "usage_rule": "Comparative benchmark table containing both cited baselines and this paper's results; keep row-level method attribution exact.",
            }
        has_numeric_cells = bool(re.search(r"\d+(?:\.\d+)?", rows_blob or caption_text))
        if has_numeric_cells or any(kw in combined_all for kw in EMPIRICAL_KEYWORDS):
            return {
                "evidence_kind": "experimental_data",
                "evidence_scope": scope_tag,
                "confidence": "high" if not is_sim else "medium",
                "usage_rule": "Quantitative table; preserve exact row/column headers, units, and conditions.",
            }
        return {
            "evidence_kind": "setup_or_taxonomy",
            "evidence_scope": "setup_parameter",
            "confidence": "medium",
            "usage_rule": "Qualitative/structural table; do not badge as empirical measurement without quantitative rows.",
        }

    explicit_schem_head = any(
        kw in cap_lower for kw in (
            "schematic", "architecture", "conceptual workflow", "overall framework",
            "system overview", "示意图", "架构图", "总体框架", "流程图", "概念图",
        )
    )
    schem_hits = sum(1 for kw in SCHEMATIC_KEYWORDS if kw in blob)
    emp_hits = sum(1 for kw in EMPIRICAL_KEYWORDS if kw in blob)
    has_quant_metrics = bool(re.search(r"\d+(?:\.\d+)?\s*(?:%|±|ms|μs|dB|°C|K|p\s*[<≤=])", caption_text))

    if explicit_schem_head and not has_quant_metrics:
        return {
            "evidence_kind": "schematic_conceptual",
            "evidence_scope": "conceptual",
            "confidence": "high",
            "usage_rule": "Conceptual/method schematic ONLY; use on Problem/Method slides and NEVER present as experimental data proof.",
        }

    if (schem_hits > 0 and emp_hits == 0 and not has_quant_metrics) or (
        kl.startswith("scheme") or kl.startswith("alg") or "算法" in kl
    ):
        return {
            "evidence_kind": "schematic_conceptual",
            "evidence_scope": "conceptual",
            "confidence": "high" if schem_hits > 0 else "medium",
            "usage_rule": "Conceptual/method schematic ONLY; use on Problem/Method slides and NEVER present as experimental data proof.",
        }

    if section_role in ("problem_motivation", "method_mechanism") and schem_hits >= emp_hits and not has_quant_metrics and emp_hits == 0:
        return {
            "evidence_kind": "schematic_conceptual",
            "evidence_scope": "conceptual",
            "confidence": "medium",
            "usage_rule": "Method/motivation illustration; do NOT label as experimental measurement.",
        }

    if emp_hits > 0 or has_quant_metrics:
        if has_prior_cues and (has_own_cues or "comparison" in cap_lower or "对比" in cap_lower):
            return {
                "evidence_kind": "mixed_comparison",
                "evidence_scope": "mixed_own_and_prior",
                "confidence": "high",
                "usage_rule": "Comparative plot showing both baselines and proposed method; preserve series labels and axis units.",
            }
        return {
            "evidence_kind": "experimental_data",
            "evidence_scope": scope_tag,
            "confidence": "high",
            "usage_rule": "Empirical figure; retain figure ID, axis units, sample/condition context, and exact numbers.",
        }

    return {
        "evidence_kind": "unverified",
        "evidence_scope": "unverified",
        "confidence": "low",
        "usage_rule": "Visual evidence role could not be verified from caption/mentions alone; inspect cropped PNG before attributing.",
    }


def extract_units_and_conditions(text: str) -> dict[str, list[str]]:
    units = sorted(set(re.findall(
        r"(?:%|‰|°C|\b(?:K|ms|μs|ns|Hz|kHz|MHz|GHz|GB|MB|FLOPs|GFLOPs|TFLOPs|dB|nm|μm|mm|cm|mg|kg|mL|mol|mmol|μM|mM|eV|V|mA|W|kPa|MPa|GPa|fps|FPS)\b)",
        text,
    )))
    conds: list[str] = []
    for pat in (
        r"\bn\s*=\s*\d+(?:,\d{3})*\b",
        r"\bp\s*[<≤=]\s*0\.\d+(?:[eE][+\-−]?\d+)?\b",
        r"\b(?:mean\s*±\s*(?:SD|SEM|std)|95%\s*CI(?:\s*[:=]?\s*\[?[-−+\d.,\s–to]+\]?)?)\b",
        r"(?:温度|压力|批次|样本量|学习率|batch\s*size|epoch|seed|top-\d+)\s*[=:：]?\s*[A-Za-z0-9.±%-]+",
    ):
        for m in re.finditer(pat, text, re.IGNORECASE):
            val = m.group(0).strip()
            if val not in conds:
                conds.append(val)
    return {"units": units[:14], "conditions": conds[:12]}


def _detect_column_gutter_x(items: list[dict[str, Any]], page_w: float) -> float | None:
    """Detect the vertical column gutter dynamically in `[0.28 * page_w, 0.72 * page_w]`."""
    if len(items) < 2 or page_w < 180.0:
        return None
    lo_x = int(page_w * 0.28)
    hi_x = int(page_w * 0.72)
    if hi_x <= lo_x + 10:
        return None

    step = 4
    xs = list(range(lo_x, hi_x + 1, step))
    best_x: float | None = None
    best_score = -1.0
    mid = page_w * 0.5
    for cx in xs:
        cross = 0
        left_n = 0
        right_n = 0
        for it in items:
            x0, _, x1, _ = it["bbox"]
            if x1 <= cx + 4.0:
                left_n += 1
            elif x0 >= cx - 4.0:
                right_n += 1
            else:
                cross += 1
        if cross == 0 and left_n >= 1 and right_n >= 1:
            # Prefer balanced split and proximity to natural column separator
            balance = min(left_n, right_n) / max(1, max(left_n, right_n))
            center_bonus = 1.0 - (abs(cx - mid) / max(1.0, page_w))
            score = 10.0 + balance * 3.0 + center_bonus
            if score > best_score:
                best_score = score
                best_x = float(cx)
    return best_x


def _extract_line_aware_blocks(page: Any, page_w: float, page_h: float) -> list[dict[str, Any]]:
    """Extract line-merged text blocks, splitting accidental cross-gutter lines and keeping line counts."""
    raw_lines: list[dict[str, Any]] = []
    try:
        pdict = page.get_text("dict")
        for blk in pdict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                spans = [sp for sp in ln.get("spans", []) if str(sp.get("text") or "").strip()]
                if not spans:
                    continue
                spans.sort(key=lambda s: float(s["bbox"][0]))
                # Split a single PDF line if there is a wide column gap (> 26pt) between spans
                cur_spans = [spans[0]]
                segments: list[list[dict[str, Any]]] = []
                for sp in spans[1:]:
                    prev_x1 = float(cur_spans[-1]["bbox"][2])
                    cur_x0 = float(sp["bbox"][0])
                    if cur_x0 - prev_x1 > 26.0:
                        segments.append(cur_spans)
                        cur_spans = [sp]
                    else:
                        cur_spans.append(sp)
                segments.append(cur_spans)
                for seg in segments:
                    txt = re.sub(r"[ \t]+", " ", " ".join(str(s["text"]).strip() for s in seg)).strip()
                    if not txt:
                        continue
                    x0 = min(float(s["bbox"][0]) for s in seg)
                    y0 = min(float(s["bbox"][1]) for s in seg)
                    x1 = max(float(s["bbox"][2]) for s in seg)
                    y1 = max(float(s["bbox"][3]) for s in seg)
                    if (y1 < 34 or y0 > page_h - 34) and re.fullmatch(r"\d{1,4}", txt):
                        continue
                    max_sz = max(float(s.get("size", 9.0)) for s in seg)
                    raw_lines.append({"bbox": [x0, y0, x1, y1], "text": txt, "font_size": max_sz})
    except Exception:
        raw_lines = []

    if not raw_lines:
        fallback_tuples = page.get_text("blocks")
        return _xy_cut_sort_text_blocks(fallback_tuples, page_w, page_h)

    # Group consecutive lines within the same column into coherent paragraph/caption blocks
    raw_lines.sort(key=lambda d: (round(d["bbox"][1] / 3.0), d["bbox"][0]))
    gutter_x = _detect_column_gutter_x(
        [it for it in raw_lines if (it["bbox"][2] - it["bbox"][0]) < page_w * 0.58],
        page_w,
    ) or (page_w * 0.5)

    def _col_bucket(bb: list[float]) -> str:
        w = bb[2] - bb[0]
        if w > page_w * 0.56 or (bb[0] < gutter_x - 24.0 and bb[2] > gutter_x + 24.0):
            return "S"
        return "L" if bb[2] <= gutter_x + 10.0 else ("R" if bb[0] >= gutter_x - 10.0 else "S")

    by_bucket: dict[str, list[dict[str, Any]]] = {"L": [], "R": [], "S": []}
    for rl in raw_lines:
        by_bucket[_col_bucket(rl["bbox"])].append(rl)

    merged_blocks: list[dict[str, Any]] = []
    for b_key, lines_in_col in by_bucket.items():
        lines_in_col.sort(key=lambda d: (d["bbox"][1], d["bbox"][0]))
        cur: dict[str, Any] | None = None
        for ln in lines_in_col:
            ltxt = ln["text"]
            lbb = ln["bbox"]
            # A wrapped cross-reference ("Removing ... in" + "Table 1 drops ...")
            # must stay with its subject. Only split an independent caption.
            cap_start = CAPTION_RE.match(ltxt)
            if cap_start and cur and not cap_start.group("sep").strip():
                if PROSE_REF_VERBS_RE.match(cap_start.group("body")) or re.search(
                    r"\b(?:in|of|with|as|by|the|on|and|see|from|to|per|at|for)$", cur["lines"][-1], re.I
                ):
                    cap_start = None
            starts_new_semantic = bool(cap_start or any(hp.match(ltxt) for hp in HEADING_PATTERNS))
            if cur is None:
                cur = {"bbox": list(lbb), "lines": [ltxt], "font_size": ln["font_size"]}
                continue
            v_gap = lbb[1] - cur["bbox"][3]
            sz_diff = abs(ln["font_size"] - cur["font_size"])
            prev_is_heading = len(cur["lines"]) == 1 and any(hp.match(cur["lines"][0]) for hp in HEADING_PATTERNS)
            if starts_new_semantic or prev_is_heading or v_gap > max(10.5, cur["font_size"] * 1.15) or sz_diff > 1.8:
                merged_blocks.append({
                    "bbox": [round(v, 2) for v in cur["bbox"]],
                    "text": "\n".join(cur["lines"]),
                })
                cur = {"bbox": list(lbb), "lines": [ltxt], "font_size": ln["font_size"]}
            else:
                cur["bbox"] = _rect_union(cur["bbox"], lbb)
                cur["lines"].append(ltxt)
        if cur is not None:
            merged_blocks.append({
                "bbox": [round(v, 2) for v in cur["bbox"]],
                "text": "\n".join(cur["lines"]),
            })

    tuples = [(b["bbox"][0], b["bbox"][1], b["bbox"][2], b["bbox"][3], b["text"], i, 0) for i, b in enumerate(merged_blocks)]
    return _xy_cut_sort_text_blocks(tuples, page_w, page_h, gutter_hint=gutter_x)


def _xy_cut_sort_text_blocks(
    blocks: list[tuple[Any, ...]],
    page_w: float,
    page_h: float,
    gutter_hint: float | None = None,
) -> list[dict[str, Any]]:
    """Sort PDF text blocks in multi-column reading order using dynamically detected column gutters."""
    clean: list[dict[str, Any]] = []
    for b in blocks:
        if len(b) >= 7 and b[6] != 0:
            continue
        x0, y0, x1, y1, raw_txt = float(b[0]), float(b[1]), float(b[2]), float(b[3]), str(b[4])
        txt = re.sub(r"[ \t]+", " ", raw_txt).strip()
        if not txt:
            continue
        if (y1 < 34 or y0 > page_h - 34) and re.fullmatch(r"\d{1,4}", txt):
            continue
        clean.append({"bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)], "text": txt})

    if len(clean) <= 2:
        return sorted(clean, key=lambda d: (d["bbox"][1], d["bbox"][0]))

    narrow_candidates = [it for it in clean if (it["bbox"][2] - it["bbox"][0]) <= page_w * 0.58]
    gutter_x = gutter_hint or _detect_column_gutter_x(narrow_candidates, page_w) or (page_w * 0.5)

    spanning: list[dict[str, Any]] = []
    non_spanning: list[dict[str, Any]] = []
    for item in clean:
        x0, y0, x1, y1 = item["bbox"]
        w = x1 - x0
        crosses_gutter = (x0 < gutter_x - 22.0) and (x1 > gutter_x + 22.0)
        if w > page_w * 0.58 or (crosses_gutter and w > page_w * 0.30):
            spanning.append(item)
        else:
            non_spanning.append(item)

    spanning.sort(key=lambda d: (d["bbox"][1], d["bbox"][0]))

    ordered: list[dict[str, Any]] = []
    band_top = -1e6
    for sp in spanning + [None]:
        band_bottom = sp["bbox"][1] if sp is not None else (page_h + 1e6)
        band_items = [
            it for it in non_spanning
            if band_top <= it["bbox"][1] < band_bottom
        ]
        if band_items:
            band_gutter = _detect_column_gutter_x(band_items, page_w) or gutter_x
            left_col = [it for it in band_items if it["bbox"][2] <= band_gutter + 12.0]
            right_col = [it for it in band_items if it["bbox"][0] >= band_gutter - 12.0 and it not in left_col]
            other = [it for it in band_items if it not in left_col and it not in right_col]
            if left_col and right_col:
                left_col.sort(key=lambda d: (d["bbox"][1], d["bbox"][0]))
                right_col.sort(key=lambda d: (d["bbox"][1], d["bbox"][0]))
                other.sort(key=lambda d: (d["bbox"][1], d["bbox"][0]))
                ordered.extend(left_col + other + right_col)
            else:
                band_items.sort(key=lambda d: (d["bbox"][1], d["bbox"][0]))
                ordered.extend(band_items)
        if sp is not None:
            ordered.append(sp)
            band_top = band_bottom

    seen_ids = {id(x) for x in ordered}
    for it in clean:
        if id(it) not in seen_ids:
            ordered.append(it)
    return ordered


def _rect_union(r1: list[float], r2: list[float]) -> list[float]:
    return [min(r1[0], r2[0]), min(r1[1], r2[1]), max(r1[2], r2[2]), max(r1[3], r2[3])]


def _rects_close(r1: list[float], r2: list[float], pad: float = 16.0) -> bool:
    return not (
        r1[2] + pad < r2[0]
        or r2[2] + pad < r1[0]
        or r1[3] + pad < r2[1]
        or r2[3] + pad < r1[1]
    )


def _rects_close_column_aware(
    r1: list[float],
    r2: list[float],
    gutter_x: float,
    pad_x: float = 12.0,
    pad_y: float = 15.0,
) -> bool:
    left_limit = gutter_x - 3.0
    right_limit = gutter_x + 3.0
    r1_left = r1[2] <= left_limit
    r1_right = r1[0] >= right_limit
    r2_left = r2[2] <= left_limit
    r2_right = r2[0] >= right_limit
    if (r1_left and r2_right) or (r2_left and r1_right):
        return False
    return not (
        r1[2] + pad_x < r2[0]
        or r2[2] + pad_x < r1[0]
        or r1[3] + pad_y < r2[1]
        or r2[3] + pad_y < r1[1]
    )


def _coarse_prebucket_boxes(boxes: list[list[float]], gutter_x: float, cell_pt: float = 26.0) -> list[list[float]]:
    buckets: dict[tuple[str, int, int], list[float]] = {}
    left_limit = gutter_x - 3.0
    right_limit = gutter_x + 3.0
    for b in boxes:
        w = b[2] - b[0]
        h = b[3] - b[1]
        dom = "L" if b[2] <= left_limit else ("R" if b[0] >= right_limit else "S")
        if w > cell_pt * 2.4 or h > cell_pt * 2.4:
            key = (f"big_{dom}_{len(buckets)}", 0, 0)
            buckets[key] = list(b)
            continue
        gx = int(((b[0] + b[2]) * 0.5) // cell_pt)
        gy = int(((b[1] + b[3]) * 0.5) // cell_pt)
        k = (dom, gx, gy)
        if k in buckets:
            buckets[k] = _rect_union(buckets[k], b)
        else:
            buckets[k] = list(b)
    return list(buckets.values())


def _collect_visual_clusters(page: Any, page_w: float, page_h: float, gutter_x: float) -> list[list[float]]:
    """Cluster all raster and vector visual paths on a PDF page without stride loss or cross-gutter bleed."""
    raw_boxes: list[list[float]] = []

    try:
        for img_info in page.get_image_info(xrefs=True):
            bb = img_info.get("bbox")
            if bb and len(bb) == 4:
                x0, y0, x1, y1 = [float(v) for v in bb]
                w, h = x1 - x0, y1 - y0
                if w >= 22 and h >= 22 and not (w > page_w * 0.96 and h > page_h * 0.96):
                    raw_boxes.append([max(0.0, x0), max(0.0, y0), min(page_w, x1), min(page_h, y1)])
    except Exception:
        pass

    try:
        for d in page.get_drawings():
            rect = d.get("rect")
            if rect is not None:
                x0, y0, x1, y1 = float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)
                w, h = x1 - x0, y1 - y0
                if w > page_w * 0.94 and h > page_h * 0.94:
                    continue
                if h < 3.0 and (y1 < 42.0 or y0 > page_h - 42.0):
                    continue
                if w < 1.5 and h < 1.5:
                    continue
                raw_boxes.append([max(0.0, x0), max(0.0, y0), min(page_w, x1), min(page_h, y1)])
    except Exception:
        pass

    if len(raw_boxes) > 260:
        raw_boxes = _coarse_prebucket_boxes(raw_boxes, gutter_x, cell_pt=26.0)

    clusters: list[list[float]] = []
    for box in raw_boxes:
        merged = False
        for idx, cl in enumerate(clusters):
            if _rects_close_column_aware(box, cl, gutter_x, pad_x=12.0, pad_y=16.0):
                clusters[idx] = _rect_union(cl, box)
                merged = True
                break
        if not merged:
            clusters.append(list(box))

    changed = True
    while changed:
        changed = False
        out: list[list[float]] = []
        for box in clusters:
            hit = False
            for idx, ex in enumerate(out):
                if _rects_close_column_aware(box, ex, gutter_x, pad_x=12.0, pad_y=15.0):
                    out[idx] = _rect_union(ex, box)
                    hit = True
                    changed = True
                    break
            if not hit:
                out.append(box)
        clusters = out

    return [c for c in clusters if (c[2] - c[0]) >= 46.0 and (c[3] - c[1]) >= 32.0]


def _extract_borderless_table_from_page(
    page: Any,
    col_left: float,
    col_right: float,
    y_top: float,
    y_bot: float,
) -> tuple[list[list[str]], list[float]] | None:
    """Detect borderless whitespace-aligned multi-column tables (e.g. LaTeX booktabs with minimal rules)."""
    if y_bot - y_top < 36.0:
        return None
    try:
        words = page.get_text("words")
    except Exception:
        return None
    region_words = [
        w for w in words
        if float(w[0]) >= col_left - 6.0
        and float(w[2]) <= col_right + 6.0
        and float(w[1]) >= y_top - 2.0
        and float(w[3]) <= y_bot + 2.0
    ]
    if len(region_words) < 6:
        return None

    # Group words into horizontal rows by y-center proximity (<= 5.5 pt)
    region_words.sort(key=lambda w: (float(w[1]), float(w[0])))
    row_buckets: list[list[Any]] = []
    for w in region_words:
        yc = (float(w[1]) + float(w[3])) * 0.5
        if not row_buckets:
            row_buckets.append([w])
            continue
        prev_yc = sum((float(pw[1]) + float(pw[3])) * 0.5 for pw in row_buckets[-1]) / len(row_buckets[-1])
        if abs(yc - prev_yc) <= 5.5:
            row_buckets[-1].append(w)
        else:
            row_buckets.append([w])

    # Split each row into cell phrases separated by >= 14 pt horizontal gap; stop if prose paragraph encountered
    cell_rows: list[tuple[list[tuple[float, float, str]], list[float]]] = []
    for rb in row_buckets:
        rb.sort(key=lambda w: float(w[0]))
        cells: list[tuple[float, float, str]] = []
        cur_w = [rb[0]]
        for w in rb[1:]:
            gap = float(w[0]) - float(cur_w[-1][2])
            if gap >= 13.5:
                cells.append((float(cur_w[0][0]), float(cur_w[-1][2]), " ".join(str(x[4]) for x in cur_w).strip()))
                cur_w = [w]
            else:
                cur_w.append(w)
        cells.append((float(cur_w[0][0]), float(cur_w[-1][2]), " ".join(str(x[4]) for x in cur_w).strip()))
        r_bb = [
            min(float(x[0]) for x in rb),
            min(float(x[1]) for x in rb),
            max(float(x[2]) for x in rb),
            max(float(x[3]) for x in rb),
        ]
        # Stop at regular prose line (single wide cell > 75 chars) after collecting >= 2 table rows
        if len(cells) == 1 and len(cells[0][2]) > 75:
            if len(cell_rows) >= 2:
                break
            continue
        if len(cells) >= 2:
            cell_rows.append((cells, r_bb))
        elif cell_rows and len(cells) == 1 and len(cells[0][2]) <= 36:
            # Possible wrapped sub-header or continuation cell
            cell_rows.append((cells, r_bb))

    if len(cell_rows) < 2:
        return None

    # Derive canonical column centers from multi-cell rows
    col_intervals: list[list[float]] = []
    for cells, _ in cell_rows:
        if len(cells) < 2:
            continue
        for cx0, cx1, _ in cells:
            placed = False
            for ci in col_intervals:
                overlap = min(ci[1], cx1) - max(ci[0], cx0)
                if overlap >= -6.0:
                    ci[0] = min(ci[0], cx0)
                    ci[1] = max(ci[1], cx1)
                    placed = True
                    break
            if not placed:
                col_intervals.append([cx0, cx1])
    col_intervals.sort(key=lambda iv: iv[0])
    if len(col_intervals) < 2 or len(col_intervals) > 12:
        return None

    n_cols = len(col_intervals)
    structured: list[list[str]] = []
    union_bb: list[float] | None = None
    for cells, r_bb in cell_rows:
        row_arr = [""] * n_cols
        for cx0, cx1, ctxt in cells:
            cc = (cx0 + cx1) * 0.5
            best_c = min(range(n_cols), key=lambda idx: abs(((col_intervals[idx][0] + col_intervals[idx][1]) * 0.5) - cc))
            row_arr[best_c] = (f"{row_arr[best_c]} {ctxt}".strip() if row_arr[best_c] else ctxt)
        if any(row_arr):
            structured.append(row_arr)
            union_bb = r_bb if union_bb is None else _rect_union(union_bb, r_bb)

    if len(structured) >= 2 and union_bb is not None:
        return structured, [round(v, 2) for v in union_bb]
    return None


def _assign_page_captions_and_regions(
    page_captions: list[dict[str, Any]],
    visual_clusters: list[list[float]],
    page_tables: list[dict[str, Any]],
    text_blocks: list[dict[str, Any]],
    page: Any,
    page_w: float,
    page_h: float,
    gutter_x: float,
) -> dict[int, dict[str, Any]]:
    """Shared spatial assignment across all captions, clusters, and structured/borderless tables on a page."""
    results: dict[int, dict[str, Any]] = {}
    if not page_captions:
        return results

    cap_bboxes = [c["bbox"] for c in page_captions]

    def _caption_col_bounds(cb: list[float]) -> tuple[float, float, bool]:
        cx0, _, cx1, _ = cb
        spans = (cx0 < gutter_x - 24.0 and cx1 > gutter_x + 24.0) or ((cx1 - cx0) > page_w * 0.56)
        if spans:
            return 18.0, page_w - 18.0, True
        if cx1 <= gutter_x + 14.0:
            return 16.0, gutter_x + 4.0, False
        if cx0 >= gutter_x - 14.0:
            return gutter_x - 4.0, page_w - 16.0, False
        return max(16.0, cx0 - 18.0), min(page_w - 16.0, cx1 + 18.0), False

    def _fences_for_caption(c_idx: int) -> tuple[float, float, float, float, bool]:
        cb = cap_bboxes[c_idx]
        col_l, col_r, spans = _caption_col_bounds(cb)
        y_min = 12.0
        y_max = page_h - 12.0
        for j, sib in enumerate(cap_bboxes):
            if j == c_idx:
                continue
            inter = max(0.0, min(col_r, sib[2]) - max(col_l, sib[0]))
            ov = inter / max(1.0, min(col_r - col_l, sib[2] - sib[0]))
            if ov < 0.22:
                continue
            if sib[3] <= cb[1] + 2.0:
                y_min = max(y_min, sib[3] + 3.0)
            elif sib[1] >= cb[3] - 2.0:
                y_max = min(y_max, sib[1] - 3.0)
        return col_l, col_r, y_min, y_max, spans

    # 1. Joint minimum-cost bipartite matching between table captions and `find_tables()` objects
    tbl_cap_indices = [i for i, c in enumerate(page_captions) if c["vtype"] == "table"]
    tbl_pairs: list[tuple[float, int, int]] = []
    for ci in tbl_cap_indices:
        cb = cap_bboxes[ci]
        col_l, col_r, y_min, y_max, _ = _fences_for_caption(ci)
        for ti, t_cand in enumerate(page_tables):
            tb = t_cand["bbox"]
            if tb[1] < y_min - 8.0 or tb[3] > y_max + 8.0:
                continue
            inter = max(0.0, min(col_r, tb[2]) - max(col_l, tb[0]))
            h_ov = inter / max(1.0, min(col_r - col_l, tb[2] - tb[0]))
            if h_ov < 0.22:
                continue
            if tb[1] >= cb[3] - 18.0:
                v_cost = max(0.0, tb[1] - cb[3])
            elif tb[3] <= cb[1] + 18.0:
                v_cost = max(0.0, cb[1] - tb[3]) + 25.0  # slight preference for table below caption
            else:
                v_cost = 15.0
            if v_cost <= 210.0:
                tbl_pairs.append((v_cost - h_ov * 12.0, ci, ti))

    tbl_pairs.sort(key=lambda x: x[0])
    used_caps: set[int] = set()
    used_tbls: set[int] = set()
    for _, ci, ti in tbl_pairs:
        if ci in used_caps or ti in used_tbls:
            continue
        used_caps.add(ci)
        used_tbls.add(ti)
        page_tables[ti]["matched"] = True
        tb = page_tables[ti]["bbox"]
        _, _, y_min, y_max, _ = _fences_for_caption(ci)
        results[ci] = {
            "structured_table": page_tables[ti],
            "crop_box": [
                max(8.0, tb[0] - 6.0),
                max(y_min, tb[1] - 6.0),
                min(page_w - 8.0, tb[2] + 6.0),
                min(y_max, tb[3] + 6.0),
            ],
        }

    # 2. Try borderless table detection for remaining unmatched table captions
    for ci in tbl_cap_indices:
        if ci in used_caps:
            continue
        cb = cap_bboxes[ci]
        col_l, col_r, y_min, y_max, _ = _fences_for_caption(ci)
        search_bot = min(y_max, cb[3] + 260.0)
        b_res = _extract_borderless_table_from_page(page, col_l, col_r, cb[3] + 2.0, search_bot)
        if b_res is None and cb[1] - y_min >= 50.0:
            b_res = _extract_borderless_table_from_page(page, col_l, col_r, max(y_min, cb[1] - 220.0), cb[1] - 2.0)
        if b_res is not None:
            b_rows, b_bb = b_res
            used_caps.add(ci)
            results[ci] = {
                "structured_table": {
                    "bbox": b_bb,
                    "rows": b_rows,
                    "row_count": len(b_rows),
                    "col_count": max(len(r) for r in b_rows),
                    "borderless_inferred": True,
                },
                "crop_box": [
                    max(8.0, b_bb[0] - 6.0),
                    max(y_min, b_bb[1] - 6.0),
                    min(page_w - 8.0, b_bb[2] + 6.0),
                    min(y_max, b_bb[3] + 6.0),
                ],
            }

    # 3. Assign visual clusters to remaining captions, supporting multi-panel union within fences!
    claimed_clusters: set[int] = set()
    rem_cap_indices = [i for i in range(len(page_captions)) if i not in used_caps]
    cluster_pairs: list[tuple[float, int, int, str]] = []
    for ci in rem_cap_indices:
        cb = cap_bboxes[ci]
        is_tbl = page_captions[ci]["vtype"] == "table"
        col_l, col_r, y_min, y_max, spans = _fences_for_caption(ci)
        for cli, cl in enumerate(visual_clusters):
            if not spans and (cl[2] - cl[0]) > page_w * 0.62:
                continue
            inter = max(0.0, min(col_r, cl[2]) - max(col_l, cl[0]))
            h_ov = inter / max(1.0, min(col_r - col_l, cl[2] - cl[0]))
            if h_ov < 0.28:
                continue
            if cl[3] <= cb[1] + 18.0 and cl[1] >= y_min - 8.0:
                dist = max(0.0, cb[1] - cl[3]) + (30.0 if is_tbl else 0.0)
                if dist <= 220.0:
                    cluster_pairs.append((dist - h_ov * 10.0, ci, cli, "above"))
            elif cl[1] >= cb[3] - 18.0 and cl[3] <= y_max + 8.0:
                dist = max(0.0, cl[1] - cb[3]) + (0.0 if is_tbl else 35.0)
                if dist <= 220.0:
                    cluster_pairs.append((dist - h_ov * 10.0, ci, cli, "below"))

    cluster_pairs.sort(key=lambda x: x[0])
    anchor_for_cap: dict[int, tuple[int, str]] = {}
    for _, ci, cli, direc in cluster_pairs:
        if ci in anchor_for_cap or cli in claimed_clusters:
            continue
        anchor_for_cap[ci] = (cli, direc)
        claimed_clusters.add(cli)

    for ci in rem_cap_indices:
        cb = cap_bboxes[ci]
        is_tbl = page_captions[ci]["vtype"] == "table"
        col_l, col_r, y_min, y_max, spans = _fences_for_caption(ci)

        if ci in anchor_for_cap:
            seed_idx, direc = anchor_for_cap[ci]
            best = list(visual_clusters[seed_idx])
            # Multi-panel union: absorb unclaimed sibling sub-panels (`(a)`, `(b)`) within the same fenced band!
            for cli, cl in enumerate(visual_clusters):
                if cli in claimed_clusters:
                    continue
                if not spans and (cl[2] - cl[0]) > page_w * 0.62:
                    continue
                inter = max(0.0, min(col_r, cl[2]) - max(col_l, cl[0]))
                h_ov = inter / max(1.0, min(col_r - col_l, cl[2] - cl[0]))
                if h_ov < 0.28:
                    continue
                if direc == "above" and y_min - 4.0 <= cl[1] and cl[3] <= cb[1] + 12.0:
                    if _rects_close(best, cl, pad=44.0):
                        best = _rect_union(best, cl)
                        claimed_clusters.add(cli)
                elif direc == "below" and cb[3] - 12.0 <= cl[1] and cl[3] <= y_max + 4.0:
                    if _rects_close(best, cl, pad=44.0):
                        best = _rect_union(best, cl)
                        claimed_clusters.add(cli)

            # Include short axis/panel label text blocks (`(a)`, `(b)`, tick labels) strictly inside fences
            for tb in text_blocks:
                tbb = tb["bbox"]
                if any(tbb == c_b for c_b in cap_bboxes):
                    continue
                inter = max(0.0, min(col_r, tbb[2]) - max(col_l, tbb[0]))
                if inter / max(1.0, min(col_r - col_l, tbb[2] - tbb[0])) < 0.25:
                    continue
                if len(tb["text"]) <= 68 and _rects_close(best, tbb, pad=14.0):
                    if direc == "above" and y_min <= tbb[1] and tbb[3] <= cb[1] - 1.0:
                        best = _rect_union(best, tbb)
                    elif direc == "below" and cb[3] + 1.0 <= tbb[1] and tbb[3] <= y_max:
                        best = _rect_union(best, tbb)

            crop = [
                max(8.0, best[0] - 6.0),
                max(y_min, best[1] - 6.0),
                min(page_w - 8.0, best[2] + 6.0),
                min(y_max, min(cb[1] - 1.0, best[3] + 6.0) if direc == "above" else best[3] + 6.0),
            ]
            if direc == "below":
                crop[1] = max(cb[3] + 1.0, crop[1])
            results[ci] = {"structured_table": None, "crop_box": crop, "low_confidence_crop": False}
            continue

        # Strictly fence-clamped fallback box (NEVER crosses `y_min` or `y_max`!)
        if not is_tbl:
            ceiling = max(24.0, y_min)
            for tb in text_blocks:
                tbb = tb["bbox"]
                inter = max(0.0, min(col_r, tbb[2]) - max(col_l, tbb[0]))
                if tbb[3] <= cb[1] - 4.0 and tbb[3] >= y_min and inter / max(1.0, min(col_r - col_l, tbb[2] - tbb[0])) > 0.35 and len(tb["text"]) > 105:
                    ceiling = max(ceiling, tbb[3] + 5.0)
            bot = max(ceiling, cb[1] - 2.0)
            top = max(y_min, min(ceiling, max(y_min, bot - 165.0)))
            results[ci] = {
                "structured_table": None,
                "crop_box": [col_l, top, col_r, bot],
                "low_confidence_crop": (bot - top < 36.0),
            }
        else:
            floor = min(page_h - 24.0, y_max)
            for tb in text_blocks:
                tbb = tb["bbox"]
                inter = max(0.0, min(col_r, tbb[2]) - max(col_l, tbb[0]))
                if tbb[1] >= cb[3] + 4.0 and tbb[1] <= y_max and inter / max(1.0, min(col_r - col_l, tbb[2] - tbb[0])) > 0.35 and len(tb["text"]) > 130:
                    if not re.search(r"\d+\.\d+|\t|  ", tb["text"]):
                        floor = min(floor, tbb[1] - 5.0)
            top = min(y_max, cb[3] + 2.0)
            bot = min(y_max, max(top, min(floor, top + 220.0)))
            results[ci] = {
                "structured_table": None,
                "crop_box": [col_l, top, col_r, bot],
                "low_confidence_crop": (bot - top < 32.0),
            }

    return results


def _normalize_visual_id(kind_raw: str, num_raw: str) -> tuple[str, str]:
    kl = kind_raw.lower()
    if kl.startswith("tab") or "表" in kl:
        return "table", f"Table {num_raw}"
    if kl.startswith("scheme"):
        return "figure", f"Scheme {num_raw}"
    if kl.startswith("alg") or "算法" in kl:
        return "figure", f"Algorithm {num_raw}"
    return "figure", f"Fig. {num_raw}"


def _run_ocr_bounded(
    ocr_argv: list[str],
    tmp_png: Path,
    ocr_dpi: int,
    pw: float,
    ph: float,
    ocr_deadline: float,
) -> tuple[list[dict[str, Any]], float]:
    """Run Tesseract TSV within global `ocr_deadline`, returning `(line_blocks, mean_confidence_0_100)`."""
    rem = ocr_deadline - time.monotonic()
    if rem <= 1.2:
        return [], 0.0
    scale = 72.0 / float(ocr_dpi)
    per_call_timeout = min(7.0, max(1.5, rem))

    for lang_args in (["-l", "chi_sim+eng"], []):
        rem = ocr_deadline - time.monotonic()
        if rem <= 1.0:
            break
        try:
            proc = subprocess.run(
                [*ocr_argv, str(tmp_png), "stdout", *lang_args, "tsv"],
                capture_output=True,
                text=True,
                timeout=min(per_call_timeout, max(1.2, rem)),
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                line_groups: dict[tuple[str, str, str], dict[str, Any]] = {}
                confs: list[float] = []
                for row in proc.stdout.splitlines()[1:]:
                    cols = row.split("\t")
                    if len(cols) < 12:
                        continue
                    word = cols[11].strip()
                    if not word:
                        continue
                    try:
                        conf = float(cols[10])
                        lx = float(cols[6]) * scale
                        ly = float(cols[7]) * scale
                        lw = float(cols[8]) * scale
                        lh = float(cols[9]) * scale
                    except ValueError:
                        continue
                    if conf < 0:
                        continue
                    confs.append(conf)
                    # Preserve line-level TSV granularity (`block_num, par_num, line_num`)
                    key = (cols[2], cols[3], cols[4])
                    bb = [lx, ly, lx + lw, ly + lh]
                    if key not in line_groups:
                        line_groups[key] = {"bbox": bb, "words": [word]}
                    else:
                        line_groups[key]["bbox"] = _rect_union(line_groups[key]["bbox"], bb)
                        line_groups[key]["words"].append(word)
                raw_tuples: list[tuple[Any, ...]] = []
                for idx, g in enumerate(line_groups.values()):
                    b = g["bbox"]
                    txt = " ".join(g["words"]).strip()
                    if txt:
                        raw_tuples.append((b[0], b[1], b[2], b[3], txt, idx, 0))
                if raw_tuples:
                    mean_c = round(sum(confs) / max(1, len(confs)), 1) if confs else 0.0
                    return _xy_cut_sort_text_blocks(raw_tuples, pw, ph), mean_c
        except Exception:
            continue
    return [], 0.0


def _parse_numeric_value_and_exp(sign_str: str, digits_str: str, exp_str: str) -> tuple[str, float | None, str, int | None]:
    norm_sign = "-" if sign_str in ("-", "−") else ("+" if sign_str == "+" else "")
    clean_digits = digits_str.replace(",", "")
    exp_val: int | None = None
    norm_exp = ""
    if exp_str:
        es = exp_str.strip().replace("−", "-")
        m_e = re.search(r"[eE]([+\-]?\d+)", es)
        m_10 = re.search(r"10\^([+\-]?\d+)", es)
        if m_e:
            exp_val = int(m_e.group(1))
            norm_exp = f"e{exp_val}"
        elif m_10:
            exp_val = int(m_10.group(1))
            norm_exp = f"e{exp_val}"
    numeric_core = f"{norm_sign}{clean_digits}{norm_exp}"
    try:
        val_f: float | None = float(numeric_core)
        if not math.isfinite(val_f):
            val_f = None
    except ValueError:
        val_f = None
    return numeric_core, val_f, norm_sign, exp_val


def _infer_column_unit(header_text: str) -> str:
    """Extract explicit unit from a table column header without mislabeling non-percentage `率` metrics as `%`."""
    h = header_text.strip()
    if not h:
        return ""
    m_explicit = re.search(
        r"(?:\(|\[|/|,\s*)(" + KNOWN_UNITS_ALT + r")(?:\)|\]|\s|$)",
        h,
    )
    if m_explicit:
        return m_explicit.group(1)
    if "%" in h or re.search(r"\bpercent(?:age)?\b", h, re.I):
        return "%"
    if any(np_k in h for np_k in NON_PERCENT_RATE_HEADERS_ZH):
        return ""
    if any(pk in h for pk in PERCENT_METRIC_HEADERS_ZH):
        return "%"
    return ""


def _index_quantitative_occurrences_from_text(
    text: str,
    doc_id: str,
    source_path: str,
    page: int,
    section: str,
    section_role: str,
    evidence_scope: str,
    verbatim_numbers: list[dict[str, Any]],
    locator_kind: str = "body_paragraph",
    visual_id: str = "",
    scoped_visual_id: str = "",
    row_index: int | None = None,
    col_index: int | None = None,
    row_header: str = "",
    col_header: str = "",
    inferred_unit: str = "",
    line_no: int | None = None,
    context_override: str | None = None,
    ocr_pending: bool = False,
) -> None:
    p_m = PVAL_RE.search(text)
    ci_m = CI_RE.search(text)
    n_m = SAMPLE_N_RE.search(text)
    pval_ctx = p_m.group(0).strip() if p_m else ""
    ci_ctx = ci_m.group(0).strip() if ci_m else ""
    sample_ctx = n_m.group(0).strip() if n_m else ""
    ctx_str = (context_override if context_override is not None else text)[:240]

    for nm in NUMBER_OCCURRENCE_RE.finditer(text):
        raw_tok = re.sub(r"\s+", " ", nm.group(0)).strip()
        sign_s = (nm.group("sign") or "").strip()
        digits_s = (nm.group("digits") or "").strip()
        exp_s = (nm.group("exp") or "").strip()
        pm_s = re.sub(r"\s+", " ", (nm.group("pm") or "")).strip()
        orig_unit = (nm.group("unit") or "").strip()

        # Skip bare single digits 0..9 and 4-digit years 1990..2029 ONLY when unsigned, unexponentiated, and unitless
        if not sign_s and not exp_s and not pm_s and not orig_unit and not inferred_unit:
            if re.fullmatch(r"\d", digits_s):
                continue
            if re.fullmatch(r"(?:199\d|20[0-2]\d)", digits_s):
                continue

        # Skip citations like `[12]` or `Fig. 2` or `Eq. (1)` right before the match
        prefix_slice = text[max(0, nm.start() - 12) : nm.start()]
        if not orig_unit and not inferred_unit and re.search(r"(?:\[|Fig\.?\s*|Figure\s*|Table\s*|Tab\.?\s*|Eq\.?\s*\(?|图\s*|表\s*)$", prefix_slice, re.I):
            continue

        numeric_core, val_float, norm_sign, exp_int = _parse_numeric_value_and_exp(sign_s, digits_s, exp_s)
        eff_unit = orig_unit or inferred_unit
        full_tok = f"{raw_tok} {inferred_unit}".strip() if (inferred_unit and not orig_unit) else raw_tok
        occ_id = f"{doc_id}:occ_{len(verbatim_numbers) + 1:04d}"

        rec: dict[str, Any] = {
            "occurrence_id": occ_id,
            "doc_id": doc_id,
            "source_path": source_path,
            "token": full_tok,
            "raw_token": raw_tok,
            "numeric_core": numeric_core,
            "value_float": val_float,
            "sign": norm_sign,
            "exponent": exp_int,
            "unit": eff_unit,
            "original_unit": orig_unit,
            "header_unit": inferred_unit,
            "uncertainty_interval": pm_s or ci_ctx,
            "sample_size": sample_ctx,
            "p_value": pval_ctx,
            "page": page,
            "line": line_no,
            "char_offset": nm.start(),
            "locator_kind": locator_kind,
            "section": section,
            "section_role": section_role,
            "evidence_scope": evidence_scope,
            "is_prior_work_sentence": (evidence_scope == "prior_work_baseline"),
            "ocr_pending_confirmation": ocr_pending,
            "context": ctx_str,
        }
        if visual_id:
            rec["visual_id"] = visual_id
        if scoped_visual_id:
            rec["scoped_visual_id"] = scoped_visual_id
        if row_index is not None:
            rec["row_index"] = row_index
        if col_index is not None:
            rec["col_index"] = col_index
        if row_header:
            rec["condition_or_method"] = row_header[:90]
            rec["row_header"] = row_header[:90]
        if col_header:
            rec["metric_name"] = col_header[:90]
            rec["col_header"] = col_header[:90]
        verbatim_numbers.append(rec)

    if p_m:
        ptok = re.sub(r"\s+", " ", p_m.group(0)).strip()
        occ_id = f"{doc_id}:occ_{len(verbatim_numbers) + 1:04d}"
        verbatim_numbers.append({
            "occurrence_id": occ_id,
            "doc_id": doc_id,
            "source_path": source_path,
            "token": ptok,
            "raw_token": ptok,
            "numeric_core": ptok,
            "value_float": None,
            "sign": "",
            "exponent": None,
            "unit": "p_value",
            "original_unit": "",
            "header_unit": "",
            "uncertainty_interval": ci_ctx,
            "sample_size": sample_ctx,
            "p_value": ptok,
            "page": page,
            "line": line_no,
            "char_offset": p_m.start(),
            "locator_kind": locator_kind,
            "section": section,
            "section_role": section_role,
            "evidence_scope": evidence_scope,
            "is_prior_work_sentence": (evidence_scope == "prior_work_baseline"),
            "ocr_pending_confirmation": ocr_pending,
            "context": ctx_str,
        })


def _index_structured_table_numbers(
    table_entry: dict[str, Any],
    doc_id: str,
    source_path: str,
    verbatim_numbers: list[dict[str, Any]],
) -> None:
    """Index every cell occurrence in a structured table with exact `(row_header, col_header, unit, scope)`."""
    rows = table_entry.get("structured_rows") or []
    if len(rows) < 2:
        return
    pno = int(table_entry.get("page") or 1)
    vid = str(table_entry.get("id") or "")
    svid = str(table_entry.get("scoped_id") or f"{doc_id}::{vid}")
    tbl_kind = str(table_entry.get("evidence_kind") or "")

    # Detect multi-row header hierarchy if row 1 has no numbers and row 0 had grouped/blank headers
    hdr_depth = 1
    if len(rows) >= 3 and not any(re.search(r"\d", str(c)) for c in rows[1]):
        hdr_depth = 2
    n_cols = max(len(r) for r in rows)
    effective_headers: list[str] = []
    carry_top = ""
    for c_i in range(n_cols):
        top_h = str(rows[0][c_i]).strip() if c_i < len(rows[0]) else ""
        if top_h:
            carry_top = top_h
        if hdr_depth == 2:
            sub_h = str(rows[1][c_i]).strip() if c_i < len(rows[1]) else ""
            comb = f"{carry_top} / {sub_h}".strip(" /") if (carry_top and sub_h and carry_top != sub_h) else (sub_h or carry_top)
            effective_headers.append(comb or f"col_{c_i}")
        else:
            effective_headers.append(top_h or f"col_{c_i}")

    col_unit_map = {c_i: _infer_column_unit(h_txt) for c_i, h_txt in enumerate(effective_headers)}

    for r_i, row in enumerate(rows[hdr_depth:], hdr_depth):
        row_hdr = str(row[0]).strip() if row else f"row_{r_i}"
        row_ctx = f"{vid} [{row_hdr}]: " + " | ".join(
            f"{effective_headers[idx]}={str(cell).strip()}"
            for idx, cell in enumerate(row)
            if idx < len(effective_headers) and str(cell).strip()
        )
        # Row-level attribution: distinguish cited baseline rows (`[12]`, `et al.`) from own-method rows!
        row_has_cite = any(p.search(row_hdr) for p in CITATION_CUE_PATTERNS)
        row_is_own = any(m in row_hdr.lower() for m in ("ours", "proposed", "本文", "本方法"))
        if tbl_kind == "prior_work_baseline" or (row_has_cite and not row_is_own):
            row_scope = "prior_work_baseline"
        elif tbl_kind == "setup_or_taxonomy":
            row_scope = "setup_parameter"
        elif table_entry.get("evidence_scope") == "simulation":
            row_scope = "simulation"
        else:
            row_scope = "own_empirical"

        for c_i, cell_val in enumerate(row):
            if c_i == 0 and not re.search(r"\d+\.\d+", str(cell_val)):
                # Skip pure method-name labels like `Lin [12]` or `ResNet-50` in column 0
                continue
            c_str = str(cell_val).strip()
            if not c_str:
                continue
            c_hdr = effective_headers[c_i] if c_i < len(effective_headers) else f"col_{c_i}"
            u_hint = col_unit_map.get(c_i, "")
            cell_ctx = f"{vid} ({c_hdr} @ {row_hdr}): {row_ctx}"[:240]
            _index_quantitative_occurrences_from_text(
                text=c_str,
                doc_id=doc_id,
                source_path=source_path,
                page=pno,
                section=vid,
                section_role="results_evidence" if row_scope != "prior_work_baseline" else "prior_work",
                evidence_scope=row_scope,
                verbatim_numbers=verbatim_numbers,
                locator_kind="table_cell",
                visual_id=vid,
                scoped_visual_id=svid,
                row_index=r_i,
                col_index=c_i,
                row_header=row_hdr,
                col_header=c_hdr,
                inferred_unit=u_hint,
                context_override=cell_ctx,
            )


def extract_pdf_paper(
    pdf_path: Path,
    assets_dir: Path,
    dpi: int = 300,
    ocr_tool: dict[str, Any] | None = None,
    doc_id: str = "doc_01",
    doc_label: str | None = None,
    ocr_deadline: float | None = None,
) -> dict[str, Any]:
    """Extract sections, 300-DPI figures/tables/equations, and occurrence-level number index from a PDF."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    uncertainty: list[dict[str, Any]] = []
    label = doc_label or pdf_path.name
    if ocr_deadline is None:
        ocr_deadline = time.monotonic() + 24.0

    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        return {
            "doc_id": doc_id,
            "doc_label": label,
            "status": "corrupted_or_unreadable",
            "source_path": str(pdf_path),
            "source_type": "pdf",
            "page_count": 0,
            "title": pdf_path.stem,
            "sections": [],
            "figures": [],
            "tables": [],
            "equations": [],
            "verbatim_numbers": [],
            "uncertainty": [{
                "issue_type": "corrupted_pdf_open_failure",
                "doc_id": doc_id,
                "source": str(pdf_path),
                "detail": f"PyMuPDF failed to open PDF: {exc}",
            }],
        }

    if doc.is_encrypted:
        auth_ok = False
        try:
            auth_ok = bool(doc.authenticate(""))
        except Exception:
            auth_ok = False
        if not auth_ok or doc.needs_pass:
            doc.close()
            return {
                "doc_id": doc_id,
                "doc_label": label,
                "status": "encrypted_unreadable",
                "source_path": str(pdf_path),
                "source_type": "pdf",
                "page_count": 0,
                "title": pdf_path.stem,
                "sections": [],
                "figures": [],
                "tables": [],
                "equations": [],
                "verbatim_numbers": [],
                "uncertainty": [{
                    "issue_type": "encrypted_pdf_unreadable",
                    "doc_id": doc_id,
                    "source": str(pdf_path),
                    "detail": "PDF requires a user password; per security boundary, encryption is not bypassed.",
                }],
            }

    page_count = len(doc)
    if ocr_tool and ocr_tool.get("available") and ocr_tool.get("argv"):
        ocr_argv = list(ocr_tool["argv"])
    else:
        tb = shutil.which("tesseract")
        ocr_argv = [tb] if tb else []

    pages_blocks: list[dict[str, Any]] = []
    title_candidates: list[tuple[float, str]] = []

    if page_count > 0:
        try:
            p0_dict = doc[0].get_text("dict")
            for blk in p0_dict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                lines_txt: list[str] = []
                max_sz = 0.0
                for ln in blk.get("lines", []):
                    for sp in ln.get("spans", []):
                        st = str(sp.get("text", "")).strip()
                        if st:
                            lines_txt.append(st)
                            max_sz = max(max_sz, float(sp.get("size", 0.0)))
                joined = " ".join(lines_txt).strip()
                if 8 <= len(joined) <= 240 and not re.match(r"^(?:arXiv|doi|http|ISSN|Vol\.)", joined, re.I):
                    title_candidates.append((max_sz, joined))
        except Exception:
            pass

    sections: list[dict[str, Any]] = []
    cur_sec: dict[str, Any] = {
        "section_id": f"{doc_id}:sec_00",
        "doc_id": doc_id,
        "heading": "Front Matter / Title & Overview",
        "semantic_role": "front_matter",
        "start_page": 1,
        "end_page": 1,
        "paragraphs": [],
    }
    sections.append(cur_sec)

    raw_captions: list[dict[str, Any]] = []
    structured_tables_by_page: dict[int, list[dict[str, Any]]] = {}
    equations: list[dict[str, Any]] = []
    scanned_unrecovered_pages = 0
    usable_text_pages = 0

    for pno in range(page_count):
        page = doc[pno]
        pw, ph = float(page.rect.width), float(page.rect.height)
        blocks = _extract_line_aware_blocks(page, pw, ph)
        joined_page_txt = "\n".join(b["text"] for b in blocks).strip()
        # Detect misleading tiny text layers (e.g. only watermark/page stamp < 45 meaningful chars)
        alpha_num_chars = len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", joined_page_txt))
        page_was_ocr = False
        page_ocr_conf = 100.0

        if alpha_num_chars < 36:
            ocr_blocks: list[dict[str, Any]] = []
            ocr_conf = 0.0
            if ocr_argv and (ocr_deadline - time.monotonic()) > 1.2:
                tmp_png = assets_dir / f"_ocr_tmp_{doc_id}_p{pno + 1}.png"
                try:
                    pix = page.get_pixmap(dpi=180, alpha=False)
                    pix.save(str(tmp_png))
                    ocr_blocks, ocr_conf = _run_ocr_bounded(ocr_argv, tmp_png, 180, pw, ph, ocr_deadline)
                except Exception:
                    ocr_blocks, ocr_conf = [], 0.0
                finally:
                    tmp_png.unlink(missing_ok=True)
            if ocr_blocks and ocr_conf >= 35.0:
                blocks = ocr_blocks
                page_was_ocr = True
                page_ocr_conf = ocr_conf
                usable_text_pages += 1
                uncertainty.append({
                    "issue_type": "scanned_page_ocr_applied",
                    "doc_id": doc_id,
                    "page": pno + 1,
                    "ocr_confidence": ocr_conf,
                    "detail": f"Page {pno + 1} had <36 native alphanumeric chars; applied TSV OCR ({len(ocr_blocks)} lines, conf={ocr_conf}%).",
                })
            else:
                scanned_unrecovered_pages += 1
                uncertainty.append({
                    "issue_type": "scanned_or_low_text_page",
                    "doc_id": doc_id,
                    "page": pno + 1,
                    "ocr_confidence": ocr_conf,
                    "detail": f"Page {pno + 1} has minimal extractable text ({alpha_num_chars} chars) and no reliable OCR output.",
                })
        else:
            usable_text_pages += 1

        narrow_b = [b for b in blocks if (b["bbox"][2] - b["bbox"][0]) <= pw * 0.58]
        gutter_x = _detect_column_gutter_x(narrow_b, pw) or (pw * 0.5)
        visual_clusters = _collect_visual_clusters(page, pw, ph, gutter_x)
        pages_blocks.append({
            "page": pno + 1,
            "width": pw,
            "height": ph,
            "gutter_x": gutter_x,
            "blocks": blocks,
            "visual_clusters": visual_clusters,
            "ocr_applied": page_was_ocr,
            "ocr_confidence": page_ocr_conf,
        })

        if hasattr(page, "find_tables"):
            try:
                tf = page.find_tables()
                for tbl in (getattr(tf, "tables", []) or []):
                    extracted = tbl.extract()
                    cleaned_rows: list[list[str]] = []
                    for row in (extracted or []):
                        if not row:
                            continue
                        crow = [re.sub(r"\s+", " ", str(cell or "")).strip() for cell in row]
                        if any(crow):
                            cleaned_rows.append(crow)
                    if len(cleaned_rows) >= 2 and max(len(r) for r in cleaned_rows) >= 2:
                        tbb = [round(float(v), 2) for v in tbl.bbox]
                        structured_tables_by_page.setdefault(pno + 1, []).append({
                            "bbox": tbb,
                            "rows": cleaned_rows,
                            "row_count": len(cleaned_rows),
                            "col_count": max(len(r) for r in cleaned_rows),
                            "matched": False,
                        })
            except Exception:
                pass

        b_idx = 0
        while b_idx < len(blocks):
            blk = blocks[b_idx]
            txt = blk["text"].strip()
            one_line = re.sub(r"\s+", " ", txt).strip()

            m_cap = CAPTION_RE.match(one_line)
            if m_cap and len(one_line) <= 950:
                sep_str = m_cap.group("sep")
                body_str = m_cap.group("body").strip()
                has_explicit_punct = any(ch in sep_str for ch in (":", ".", "|", "：", "—", "-"))
                is_mid_sentence_wrap = False
                if not has_explicit_punct and b_idx > 0:
                    prev_blk = blocks[b_idx - 1]
                    pbb = prev_blk["bbox"]
                    cbb = blk["bbox"]
                    prev_txt = prev_blk["text"].strip()
                    if (
                        abs(pbb[0] - cbb[0]) <= 22.0
                        and 0.0 <= (cbb[1] - pbb[3]) <= 8.5
                        and prev_txt
                        and not prev_txt.endswith((".", "!", "?", ":", "。", "！", "？", "："))
                    ):
                        is_mid_sentence_wrap = True
                starts_lowercase_prose = (not has_explicit_punct) and bool(re.match(r"^[a-z]", body_str))
                # Reject wrapped body references like "...in Table 1\ndrops accuracy..." or "Fig. 2 shows..."
                if not is_mid_sentence_wrap and not starts_lowercase_prose and (has_explicit_punct or not PROSE_REF_VERBS_RE.match(body_str)):
                    cap_bb = list(blk["bbox"])
                    full_cap = one_line
                    # Stitch multi-block caption continuation sitting immediately below (< 7pt gap, same column width)
                    while b_idx + 1 < len(blocks):
                        nxt = blocks[b_idx + 1]
                        ntxt = re.sub(r"\s+", " ", nxt["text"]).strip()
                        nbb = nxt["bbox"]
                        same_col = abs(nbb[0] - cap_bb[0]) <= 18.0 and abs(nbb[2] - cap_bb[2]) <= 36.0
                        tight_y = 0.0 <= (nbb[1] - cap_bb[3]) <= 6.5
                        if (
                            same_col
                            and tight_y
                            and len(ntxt) <= 260
                            and not CAPTION_RE.match(ntxt)
                            and not any(hp.match(ntxt) for hp in HEADING_PATTERNS)
                            and not full_cap.endswith((".", "。"))
                        ):
                            full_cap = f"{full_cap} {ntxt}".strip()
                            body_str = f"{body_str} {ntxt}".strip()
                            cap_bb = _rect_union(cap_bb, nbb)
                            b_idx += 1
                        else:
                            break
                    vtype_c, _ = _normalize_visual_id(m_cap.group("kind"), m_cap.group("num"))
                    raw_captions.append({
                        "page": pno + 1,
                        "bbox": [round(v, 2) for v in cap_bb],
                        "kind_raw": m_cap.group("kind"),
                        "num_raw": m_cap.group("num"),
                        "is_continued": bool(m_cap.group("cont")),
                        "vtype": vtype_c,
                        "caption_body": body_str,
                        "full_caption": full_cap,
                        "section_role": cur_sec["semantic_role"],
                        "ocr_applied": page_was_ocr,
                    })
                    b_idx += 1
                    continue

            lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            first_ln = lines[0] if lines else one_line
            is_heading = False
            if len(first_ln) <= 95 and not first_ln.endswith((".", "。", ";", "；", ",")):
                for hpat in HEADING_PATTERNS:
                    if hpat.match(first_ln):
                        is_heading = True
                        break
            if is_heading:
                sec_role = classify_section_role(first_ln)
                cur_sec = {
                    "section_id": f"{doc_id}:sec_{len(sections):02d}",
                    "doc_id": doc_id,
                    "heading": first_ln,
                    "semantic_role": sec_role,
                    "start_page": pno + 1,
                    "end_page": pno + 1,
                    "paragraphs": [],
                }
                sections.append(cur_sec)
                if len(lines) > 1:
                    rest = " ".join(lines[1:]).strip()
                    if rest:
                        cur_sec["paragraphs"].append({
                            "page": pno + 1,
                            "bbox": blk["bbox"],
                            "text": rest,
                            "ocr_applied": page_was_ocr,
                        })
                b_idx += 1
                continue

            eq_match = re.search(r"\((\d{1,2}[a-z]?)\)\s*$", one_line)
            has_math_syms = any(sym in one_line for sym in ("=", "≈", "≤", "≥", "∑", "∫", "∂", "∇", "∈", "±", "argmin", "argmax"))
            if eq_match and has_math_syms and len(one_line) <= 220:
                eq_num = eq_match.group(1)
                eq_id = f"Eq. ({eq_num})"
                eq_crop_path = ""
                if len(equations) < 16:
                    eb = blk["bbox"]
                    erect = fitz.Rect(max(8.0, eb[0] - 12.0), max(8.0, eb[1] - 6.0), min(pw - 8.0, eb[2] + 12.0), min(ph - 8.0, eb[3] + 6.0))
                    try:
                        epix = page.get_pixmap(dpi=dpi, clip=erect, alpha=False)
                        epath = assets_dir / f"{doc_id}_eq_p{pno + 1}_{len(equations) + 1:02d}.png"
                        epix.save(str(epath))
                        eq_crop_path = str(epath)
                    except Exception:
                        eq_crop_path = ""
                equations.append({
                    "id": eq_id,
                    "equation_id": eq_id,
                    "scoped_id": f"{doc_id}::{eq_id}",
                    "doc_id": doc_id,
                    "page": pno + 1,
                    "section": cur_sec["heading"],
                    "bbox": blk["bbox"],
                    "text_preview": one_line,
                    "crop_path": eq_crop_path,
                    "evidence_kind": "equation_formulation",
                })

            cur_sec["end_page"] = pno + 1
            cur_sec["paragraphs"].append({
                "page": pno + 1,
                "bbox": blk["bbox"],
                "text": one_line,
                "ocr_applied": page_was_ocr,
            })
            b_idx += 1

    # If every page was scanned/low-text and OCR recovered zero usable pages, do NOT claim status=="ok"!
    if page_count > 0 and usable_text_pages == 0:
        doc.close()
        return {
            "doc_id": doc_id,
            "doc_label": label,
            "status": "unreadable_scanned_no_ocr",
            "source_path": str(pdf_path),
            "source_sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:16],
            "source_type": "pdf",
            "page_count": page_count,
            "title": pdf_path.stem,
            "sections": [],
            "figures": [],
            "tables": [],
            "equations": [],
            "verbatim_numbers": [],
            "uncertainty": uncertainty or [{
                "issue_type": "unreadable_scanned_pdf",
                "doc_id": doc_id,
                "source": str(pdf_path),
                "detail": "Scanned PDF contained no usable text layer and OCR did not produce reliable text.",
            }],
        }

    all_sentences: list[dict[str, Any]] = []
    verbatim_numbers: list[dict[str, Any]] = []

    for sec in sections:
        if sec["semantic_role"] == "references":
            continue
        for para in sec["paragraphs"]:
            ptxt = para["text"]
            pno = para["page"]
            ocr_flag = bool(para.get("ocr_applied"))
            for s in _split_academic_sentences(ptxt):
                has_cite = bool(re.search(r"\[\d+(?:\s*[-,]\s*\d+)*\]|\bet\s+al\.", s))
                has_own = any(m in s.lower() for m in OWN_WORK_MARKERS)
                is_sim = any(sk in s.lower() for sk in SIMULATION_KEYWORDS)
                if sec["semantic_role"] == "prior_work" or (has_cite and not has_own):
                    sent_scope = "prior_work_baseline"
                elif is_sim:
                    sent_scope = "simulation"
                elif sec["semantic_role"] == "experimental_setup":
                    sent_scope = "setup_parameter"
                else:
                    sent_scope = "own_empirical"
                all_sentences.append({
                    "page": pno,
                    "section": sec["heading"],
                    "section_role": sec["semantic_role"],
                    "evidence_scope": sent_scope,
                    "is_prior_work_sentence": (sent_scope == "prior_work_baseline"),
                    "text": s,
                })
                _index_quantitative_occurrences_from_text(
                    text=s,
                    doc_id=doc_id,
                    source_path=str(pdf_path),
                    page=pno,
                    section=sec["heading"],
                    section_role=sec["semantic_role"],
                    evidence_scope=sent_scope,
                    verbatim_numbers=verbatim_numbers,
                    locator_kind="body_paragraph",
                    ocr_pending=ocr_flag,
                )

    # Group captions by page and run shared spatial assignment per page
    caps_by_page: dict[int, list[dict[str, Any]]] = {}
    for cap in raw_captions:
        caps_by_page.setdefault(cap["page"], []).append(cap)

    figures: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    seen_vis_ids: dict[str, dict[str, Any]] = {}

    for pno in sorted(caps_by_page.keys()):
        p_caps = caps_by_page[pno]
        page = doc[pno - 1]
        pinfo = pages_blocks[pno - 1]
        p_tables = structured_tables_by_page.get(pno, [])
        assigned = _assign_page_captions_and_regions(
            page_captions=p_caps,
            visual_clusters=pinfo["visual_clusters"],
            page_tables=p_tables,
            text_blocks=pinfo["blocks"],
            page=page,
            page_w=pinfo["width"],
            page_h=pinfo["height"],
            gutter_x=pinfo["gutter_x"],
        )

        for ci, cap in enumerate(p_caps):
            vtype = cap["vtype"]
            _, norm_id = _normalize_visual_id(cap["kind_raw"], cap["num_raw"])
            is_cont = bool(cap.get("is_continued")) or (norm_id in seen_vis_ids and vtype == "table")
            uid = norm_id if norm_id not in seen_vis_ids else f"{norm_id} (p.{pno})"
            scoped_uid = f"{doc_id}::{uid}"

            num_esc = re.escape(cap["num_raw"])
            if vtype == "table":
                ment_re = re.compile(rf"(?:(?<![A-Za-z])(?:Table|Tab\.?)|表)\s*{num_esc}(?![0-9A-Za-z])", re.IGNORECASE)
            else:
                ment_re = re.compile(rf"(?:(?<![A-Za-z])(?:Fig(?:ure)?\.?|Scheme|Algorithm)|图|算法)\s*{num_esc}(?![0-9A-Za-z])", re.IGNORECASE)
            mentions = [s["text"] for s in all_sentences if ment_re.search(s["text"])][:5]

            match_info = assigned.get(ci, {})
            matched_struct = match_info.get("structured_table")

            # Multi-page continued table header inheritance!
            if is_cont and norm_id in seen_vis_ids and matched_struct and seen_vis_ids[norm_id].get("structured_rows"):
                prev_hdr = seen_vis_ids[norm_id]["structured_rows"][0]
                cur_rows = matched_struct["rows"]
                if cur_rows and len(cur_rows[0]) == len(prev_hdr) and any(re.search(r"\d", c) for c in cur_rows[0]):
                    matched_struct["rows"] = [list(prev_hdr)] + cur_rows
                    matched_struct["row_count"] = len(matched_struct["rows"])

            ev_class = classify_visual_evidence(
                cap["kind_raw"],
                cap["full_caption"],
                mentions,
                cap["section_role"],
                structured_rows=(matched_struct or {}).get("rows"),
            )
            uc = extract_units_and_conditions(cap["full_caption"] + " " + " ".join(mentions[:2]))

            _index_quantitative_occurrences_from_text(
                text=cap["full_caption"],
                doc_id=doc_id,
                source_path=str(pdf_path),
                page=pno,
                section=uid,
                section_role=cap["section_role"],
                evidence_scope=ev_class["evidence_scope"],
                verbatim_numbers=verbatim_numbers,
                locator_kind="caption",
                visual_id=uid,
                scoped_visual_id=scoped_uid,
                ocr_pending=bool(cap.get("ocr_applied")),
            )

            crop_box = match_info.get("crop_box") or [18.0, 18.0, pinfo["width"] - 18.0, pinfo["height"] - 18.0]
            low_conf_crop = bool(match_info.get("low_confidence_crop"))
            crop_path = ""
            width_px, height_px = 0, 0
            if not low_conf_crop:
                try:
                    crect = fitz.Rect(*crop_box)
                    if crect.width >= 30 and crect.height >= 25:
                        pix = page.get_pixmap(dpi=dpi, clip=crect, alpha=False)
                        from PIL import Image as _PILImage, ImageStat as _PILStat
                        gray_im = _PILImage.frombytes("RGB", [pix.width, pix.height], pix.samples).convert("L")
                        crop_std = float(_PILStat.Stat(gray_im).stddev[0])
                        if crop_std > 2.8:
                            slug = re.sub(r"[^A-Za-z0-9]+", "_", uid).strip("_").lower()
                            out_png = assets_dir / f"{doc_id}_{slug}_p{pno}.png"
                            pix.save(str(out_png))
                            crop_path = str(out_png)
                            width_px, height_px = int(pix.width), int(pix.height)
                        elif not matched_struct:
                            uncertainty.append({
                                "issue_type": "blank_visual_crop_discarded",
                                "doc_id": doc_id,
                                "visual_id": uid,
                                "page": pno,
                                "detail": f"Discarded near-blank crop region for {uid} (stddev={crop_std:.2f} <= 2.8).",
                            })
                except Exception as exc:
                    uncertainty.append({
                        "issue_type": "visual_crop_failed",
                        "doc_id": doc_id,
                        "visual_id": uid,
                        "page": pno,
                        "detail": f"Failed to crop {uid} on page {pno}: {exc}",
                    })
            else:
                uncertainty.append({
                    "issue_type": "low_confidence_visual_region_skipped",
                    "doc_id": doc_id,
                    "visual_id": uid,
                    "page": pno,
                    "detail": f"Could not isolate a clean bounding box above/below caption for {uid}; use prose/table substitution.",
                })

            entry: dict[str, Any] = {
                "id": uid,
                "scoped_id": scoped_uid,
                "doc_id": doc_id,
                "doc_label": label,
                "raw_number": cap["num_raw"],
                "visual_type": vtype,
                "is_continued": is_cont,
                "continued_from": norm_id if is_cont and uid != norm_id else None,
                "page": pno,
                "caption": cap["full_caption"],
                "caption_body": cap["caption_body"],
                "caption_bbox": cap["bbox"],
                "crop_bbox": [round(v, 2) for v in crop_box],
                "crop_path": crop_path,
                "width_px": width_px,
                "height_px": height_px,
                "aspect_ratio": round(width_px / height_px, 4) if height_px > 0 else None,
                "dpi": dpi if crop_path else None,
                "evidence_kind": ev_class["evidence_kind"],
                "evidence_scope": ev_class["evidence_scope"],
                "classification_confidence": "low" if low_conf_crop else ev_class["confidence"],
                "usage_rule": ev_class["usage_rule"],
                "units": uc["units"],
                "conditions": uc["conditions"],
                "body_mentions": mentions,
            }
            seen_vis_ids.setdefault(norm_id, entry)
            if vtype == "table":
                if matched_struct:
                    entry["structured_rows"] = matched_struct["rows"]
                    entry["row_count"] = matched_struct["row_count"]
                    entry["col_count"] = matched_struct["col_count"]
                    entry["borderless_inferred"] = bool(matched_struct.get("borderless_inferred"))
                    _index_structured_table_numbers(entry, doc_id, str(pdf_path), verbatim_numbers)
                tables.append(entry)
            else:
                figures.append(entry)

    # Rescue ALL unmatched structured tables across ALL pages (even when other captioned tables exist!)
    for pno, tlist in sorted(structured_tables_by_page.items()):
        unmatched_idx = 0
        for tbl in tlist:
            if tbl.get("matched"):
                continue
            unmatched_idx += 1
            uid = f"Table p{pno}-{unmatched_idx}"
            scoped_uid = f"{doc_id}::{uid}"
            t_ev = classify_visual_evidence("Table", " / ".join(tbl["rows"][0][:4]), [], "body_general", structured_rows=tbl["rows"])
            t_entry = {
                "id": uid,
                "scoped_id": scoped_uid,
                "doc_id": doc_id,
                "doc_label": label,
                "raw_number": f"p{pno}-{unmatched_idx}",
                "visual_type": "table",
                "is_continued": False,
                "continued_from": None,
                "page": pno,
                "caption": f"Uncaptioned structured table on page {pno}: {' / '.join(tbl['rows'][0][:4])}",
                "caption_body": f"Page {pno} table ({tbl['row_count']}x{tbl['col_count']})",
                "caption_bbox": tbl["bbox"],
                "crop_bbox": tbl["bbox"],
                "crop_path": "",
                "width_px": 0,
                "height_px": 0,
                "aspect_ratio": None,
                "dpi": None,
                "evidence_kind": t_ev["evidence_kind"] if t_ev["evidence_kind"] == "setup_or_taxonomy" else "unverified",
                "evidence_scope": t_ev["evidence_scope"],
                "classification_confidence": "low",
                "usage_rule": "Uncaptioned extracted table; verify header units and attribution against page prose.",
                "units": [],
                "conditions": [],
                "body_mentions": [],
                "structured_rows": tbl["rows"],
                "row_count": tbl["row_count"],
                "col_count": tbl["col_count"],
            }
            _index_structured_table_numbers(t_entry, doc_id, str(pdf_path), verbatim_numbers)
            tables.append(t_entry)

    known_fig_nums = {f["raw_number"].lower() for f in figures}
    known_tbl_nums = {t["raw_number"].lower() for t in tables}
    missing_refs: set[str] = set()
    for s in all_sentences:
        for fm in re.finditer(r"(?:(?<![A-Za-z])Fig(?:ure)?\.?|图)\s*(S?\d+[A-Za-z]?)(?![0-9A-Za-z])", s["text"]):
            fn = fm.group(1)
            if fn.lower() not in known_fig_nums and not fn.lower().startswith("s"):
                missing_refs.add(f"Fig. {fn}")
        for tm in re.finditer(r"(?:(?<![A-Za-z])(?:Table|Tab\.?)|表)\s*(S?\d+[A-Za-z]?)(?![0-9A-Za-z])", s["text"]):
            tn = tm.group(1)
            if tn.lower() not in known_tbl_nums and not tn.lower().startswith("s"):
                missing_refs.add(f"Table {tn}")
    if missing_refs:
        uncertainty.append({
            "issue_type": "referenced_visual_caption_not_found",
            "doc_id": doc_id,
            "missing_ids": sorted(missing_refs),
            "detail": f"Body text mentions {sorted(missing_refs)} whose standalone captions were not detected; verify before citing on slides.",
        })

    title_candidates.sort(key=lambda x: x[0], reverse=True)
    paper_title = title_candidates[0][1] if title_candidates else (doc.metadata.get("title") or pdf_path.stem)
    doc.close()

    non_empty_sections = [s for s in sections if s["paragraphs"]]
    doc_status = "partial_scanned" if scanned_unrecovered_pages > 0 else "ok"

    return {
        "doc_id": doc_id,
        "doc_label": label,
        "status": doc_status,
        "source_path": str(pdf_path),
        "source_sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:16],
        "source_type": "pdf",
        "page_count": page_count,
        "title": paper_title,
        "sections": non_empty_sections,
        "figures": figures,
        "tables": tables,
        "equations": equations,
        "verbatim_numbers": verbatim_numbers,
        "uncertainty": uncertainty,
    }


def _read_docx_text(docx_path: Path, assets_dir: Path, doc_id: str) -> tuple[str, list[str]]:
    assets_dir.mkdir(parents=True, exist_ok=True)
    extracted_imgs: list[str] = []
    paragraphs: list[str] = []
    with zipfile.ZipFile(docx_path, "r") as zf:
        for name in zf.namelist():
            if name.startswith("word/media/") and Path(name).suffix.lower() in (".png", ".jpg", ".jpeg"):
                out_p = assets_dir / f"{doc_id}_docx_{Path(name).name}"
                out_p.write_bytes(zf.read(name))
                extracted_imgs.append(str(out_p))
        if "word/document.xml" in zf.namelist():
            from lxml import etree  # type: ignore
            root = etree.fromstring(zf.read("word/document.xml"))
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            for p in root.findall(".//w:p", ns):
                texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
                line = "".join(texts).strip()
                if line:
                    paragraphs.append(line)
    return "\n\n".join(paragraphs), extracted_imgs


def extract_text_paper(
    text_path: Path,
    assets_dir: Path,
    supplementary_files: list[str] | None = None,
    doc_id: str = "doc_01",
    doc_label: str | None = None,
) -> dict[str, Any]:
    """Extract structured sections (with exact line anchors), tables, figures, and occurrences from text/MD/LaTeX/DOCX."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    ext = text_path.suffix.lower()
    label = doc_label or text_path.name
    extra_imgs = list(supplementary_files or [])
    if ext == ".docx":
        raw_text, docx_imgs = _read_docx_text(text_path, assets_dir, doc_id)
        extra_imgs.extend(docx_imgs)
    else:
        raw_text = text_path.read_text(encoding="utf-8", errors="replace")

    lines = raw_text.splitlines()
    paper_title = text_path.stem
    sections: list[dict[str, Any]] = []
    cur_sec: dict[str, Any] = {
        "section_id": f"{doc_id}:sec_00",
        "doc_id": doc_id,
        "heading": "Overview",
        "semantic_role": "front_matter",
        "start_page": 1,
        "end_page": 1,
        "start_line": 1,
        "end_line": 1,
        "paragraphs": [],
    }
    sections.append(cur_sec)

    md_heading_re = re.compile(r"^(#{1,4})\s+(.+)$")
    tex_sec_re = re.compile(r"\\(?:section|subsection|subsubsection)\*?\{([^}]+)\}")
    tex_title_re = re.compile(r"\\title\{([^}]+)\}")

    m_tt = tex_title_re.search(raw_text)
    if m_tt:
        paper_title = re.sub(r"\s+", " ", m_tt.group(1)).strip()

    buf: list[str] = []
    buf_start_line = 1
    md_tables: list[tuple[str, int, list[list[str]]]] = []
    tbl_buf: list[list[str]] = []
    tbl_start_line = 1

    def flush_buf(end_line_no: int) -> None:
        nonlocal buf
        if buf:
            joined = " ".join(buf).strip()
            if joined:
                cur_sec["end_line"] = end_line_no
                cur_sec["paragraphs"].append({
                    "page": 1,
                    "start_line": buf_start_line,
                    "end_line": end_line_no,
                    "anchor": f"{cur_sec['heading']}#L{buf_start_line}",
                    "bbox": None,
                    "text": joined,
                })
            buf = []

    def flush_tbl() -> None:
        nonlocal tbl_buf
        if len(tbl_buf) >= 2:
            md_tables.append((cur_sec["semantic_role"], tbl_start_line, tbl_buf))
        tbl_buf = []

    for lno, raw_ln in enumerate(lines, 1):
        ln = raw_ln.strip()
        if not ln:
            flush_buf(lno)
            flush_tbl()
            continue
        if ln.startswith("|") and ln.endswith("|") and ln.count("|") >= 3:
            flush_buf(lno)
            if not tbl_buf:
                tbl_start_line = lno
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if not all(re.fullmatch(r"[:\-]+", c or "-") for c in cells):
                tbl_buf.append(cells)
            continue
        else:
            flush_tbl()

        m_md = md_heading_re.match(ln)
        m_tx = tex_sec_re.search(ln)
        if m_md or m_tx:
            flush_buf(lno - 1)
            if m_md:
                lvl, htxt = len(m_md.group(1)), m_md.group(2).strip()
                if lvl == 1 and paper_title == text_path.stem:
                    paper_title = htxt
            else:
                htxt = m_tx.group(1).strip()  # type: ignore[union-attr]
            cur_sec = {
                "section_id": f"{doc_id}:sec_{len(sections):02d}",
                "doc_id": doc_id,
                "heading": htxt,
                "semantic_role": classify_section_role(htxt),
                "start_page": 1,
                "end_page": 1,
                "start_line": lno,
                "end_line": lno,
                "paragraphs": [],
            }
            sections.append(cur_sec)
        else:
            if not buf:
                buf_start_line = lno
            buf.append(ln)
    flush_buf(len(lines))
    flush_tbl()

    verbatim_numbers: list[dict[str, Any]] = []
    for sec in sections:
        if sec["semantic_role"] == "references":
            continue
        for para in sec["paragraphs"]:
            for s in _split_academic_sentences(para["text"]):
                has_cite = bool(re.search(r"\[\d+(?:\s*[-,]\s*\d+)*\]|\bet\s+al\.", s))
                has_own = any(m in s.lower() for m in OWN_WORK_MARKERS)
                scope = "prior_work_baseline" if (sec["semantic_role"] == "prior_work" or (has_cite and not has_own)) else "own_empirical"
                _index_quantitative_occurrences_from_text(
                    text=s,
                    doc_id=doc_id,
                    source_path=str(text_path),
                    page=1,
                    section=sec["heading"],
                    section_role=sec["semantic_role"],
                    evidence_scope=scope,
                    verbatim_numbers=verbatim_numbers,
                    locator_kind="body_paragraph",
                    line_no=para.get("start_line"),
                )

    figures: list[dict[str, Any]] = []
    text_uncertainty: list[dict[str, Any]] = []
    linked_paths_seen: set[str] = set()

    md_img_matches = list(re.finditer(r"!\[([^\]]*)\]\(([^)]+)\)", raw_text))
    tex_img_matches = list(re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", raw_text))
    explicit_refs: list[tuple[str, str]] = [(m.group(1).strip(), m.group(2).strip()) for m in md_img_matches] + [
        ("", m.group(1).strip()) for m in tex_img_matches
    ]

    for idx, (cap_txt, ref_rel) in enumerate(explicit_refs, 1):
        cand = (text_path.parent / ref_rel).resolve() if not Path(ref_rel).is_absolute() else Path(ref_rel)
        if not cand.is_file():
            for sup in extra_imgs:
                if Path(sup).name == Path(ref_rel).name and Path(sup).is_file():
                    cand = Path(sup).resolve()
                    break
        if not cand.is_file():
            text_uncertainty.append({"issue_type": "linked_image_not_found", "doc_id": doc_id, "target": ref_rel, "detail": f"Document referenced '{ref_rel}' which is missing."})
            continue
        linked_paths_seen.add(str(cand))
        w_px, h_px = 0, 0
        try:
            from PIL import Image
            with Image.open(cand) as im:
                w_px, h_px = im.size
        except Exception:
            pass
        m_id = CAPTION_RE.match(cap_txt)
        fig_id = f"Fig. {m_id.group('num')}" if m_id else f"Fig. {idx}"
        raw_n = m_id.group("num") if m_id else str(idx)
        scoped_fid = f"{doc_id}::{fig_id}"
        ev = classify_visual_evidence("Figure", cap_txt or cand.stem, [], "body_general")
        if cap_txt:
            _index_quantitative_occurrences_from_text(
                text=cap_txt,
                doc_id=doc_id,
                source_path=str(text_path),
                page=1,
                section=fig_id,
                section_role="body_general",
                evidence_scope=ev["evidence_scope"],
                verbatim_numbers=verbatim_numbers,
                locator_kind="caption",
                visual_id=fig_id,
                scoped_visual_id=scoped_fid,
            )
        figures.append({
            "id": fig_id,
            "scoped_id": scoped_fid,
            "doc_id": doc_id,
            "doc_label": label,
            "raw_number": raw_n,
            "visual_type": "figure",
            "page": 1,
            "caption": cap_txt or f"{fig_id}: {cand.name}",
            "caption_body": cap_txt or cand.name,
            "caption_bbox": None,
            "crop_bbox": None,
            "crop_path": str(cand),
            "width_px": w_px,
            "height_px": h_px,
            "aspect_ratio": round(w_px / h_px, 4) if h_px > 0 else None,
            "dpi": None,
            "evidence_kind": ev["evidence_kind"],
            "evidence_scope": ev["evidence_scope"],
            "classification_confidence": ev["confidence"],
            "usage_rule": ev["usage_rule"],
            "units": [],
            "conditions": [],
            "body_mentions": [],
        })

    for u_idx, img_str in enumerate([p for p in extra_imgs if Path(p).suffix.lower() in (".png", ".jpg", ".jpeg")], 1):
        ip = Path(img_str).resolve() if Path(img_str).exists() else Path(img_str)
        if not ip.is_file() or str(ip) in linked_paths_seen:
            continue
        w_px, h_px = 0, 0
        try:
            from PIL import Image
            with Image.open(ip) as im:
                w_px, h_px = im.size
        except Exception:
            pass
        aid = f"Asset-{u_idx} ({ip.name})"
        text_uncertainty.append({
            "issue_type": "unlinked_supplementary_image",
            "doc_id": doc_id,
            "asset_id": aid,
            "detail": f"Supplementary image '{ip.name}' had no explicit Markdown/LaTeX link; verify caption and evidence role before slide placement.",
        })
        figures.append({
            "id": aid,
            "scoped_id": f"{doc_id}::{aid}",
            "doc_id": doc_id,
            "doc_label": label,
            "raw_number": f"asset_{u_idx}",
            "visual_type": "figure",
            "page": 1,
            "caption": f"{aid}: unlinked supplementary visual",
            "caption_body": ip.stem,
            "caption_bbox": None,
            "crop_bbox": None,
            "crop_path": str(ip),
            "width_px": w_px,
            "height_px": h_px,
            "aspect_ratio": round(w_px / h_px, 4) if h_px > 0 else None,
            "dpi": None,
            "evidence_kind": "unverified",
            "evidence_scope": "unverified",
            "classification_confidence": "low",
            "usage_rule": "Unlinked asset; inspect visually before attributing as schematic or empirical data.",
            "units": [],
            "conditions": [],
            "body_mentions": [],
        })

    tables: list[dict[str, Any]] = []
    for tidx, (t_sec_role, t_line, rows) in enumerate(md_tables, 1):
        tid = f"Table {tidx}"
        scoped_tid = f"{doc_id}::{tid}"
        cap_s = f"{tid}: {' / '.join(rows[0][:4])}"
        t_ev = classify_visual_evidence("Table", cap_s, [], t_sec_role, structured_rows=rows)
        t_entry = {
            "id": tid,
            "scoped_id": scoped_tid,
            "doc_id": doc_id,
            "doc_label": label,
            "raw_number": str(tidx),
            "visual_type": "table",
            "page": 1,
            "start_line": t_line,
            "caption": cap_s,
            "caption_body": " / ".join(rows[0][:4]),
            "caption_bbox": None,
            "crop_bbox": None,
            "crop_path": "",
            "width_px": 0,
            "height_px": 0,
            "aspect_ratio": None,
            "dpi": None,
            "evidence_kind": t_ev["evidence_kind"],
            "evidence_scope": t_ev["evidence_scope"],
            "classification_confidence": t_ev["confidence"],
            "usage_rule": t_ev["usage_rule"],
            "units": [],
            "conditions": [],
            "body_mentions": [],
            "structured_rows": rows,
            "row_count": len(rows),
            "col_count": max(len(r) for r in rows),
        }
        _index_structured_table_numbers(t_entry, doc_id, str(text_path), verbatim_numbers)
        tables.append(t_entry)

    return {
        "doc_id": doc_id,
        "doc_label": label,
        "status": "ok",
        "source_path": str(text_path),
        "source_sha256": hashlib.sha256(text_path.read_bytes()).hexdigest()[:16],
        "source_type": ext.lstrip(".") or "text",
        "page_count": 1,
        "line_count": len(lines),
        "title": paper_title,
        "sections": [s for s in sections if s["paragraphs"]],
        "figures": figures,
        "tables": tables,
        "equations": [],
        "verbatim_numbers": verbatim_numbers,
        "uncertainty": text_uncertainty,
    }


def extract_paper_bundle(
    paper_files: list[str],
    work_dir: Path,
    supplementary_files: list[str] | None = None,
    dpi: int = 300,
    ocr_tool: dict[str, Any] | None = None,
    document_catalog: list[dict[str, Any]] | None = None,
    max_ocr_seconds: float = 24.0,
) -> dict[str, Any]:
    """Extract and merge evidence across one or more source paper files with document-scoped IDs."""
    assets_dir = work_dir / "extracted_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    if not paper_files:
        empty = {
            "status": "missing_paper_source",
            "primary_title": "Missing Source Paper",
            "documents": [],
            "sections": [],
            "figures": [],
            "tables": [],
            "equations": [],
            "verbatim_numbers": [],
            "narrative_backbone_hints": {},
            "uncertainty": [{
                "issue_type": "missing_source_material",
                "detail": "No .pdf/.md/.tex/.docx/.txt paper source file was found in input.",
            }],
        }
        (work_dir / "paper_evidence.json").write_text(json.dumps(empty, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return empty

    # Disambiguate basenames when multiple documents share `paper.pdf`
    cat_by_path: dict[str, dict[str, Any]] = {}
    if document_catalog:
        for entry in document_catalog:
            sp = str(entry.get("source_path") or "")
            if sp:
                cat_by_path[sp] = entry

    basename_counts: dict[str, int] = {}
    for fp_s in paper_files:
        bn = Path(fp_s).name
        basename_counts[bn] = basename_counts.get(bn, 0) + 1

    global_ocr_deadline = time.monotonic() + max(2.0, float(max_ocr_seconds))

    docs: list[dict[str, Any]] = []
    all_sections: list[dict[str, Any]] = []
    all_figures: list[dict[str, Any]] = []
    all_tables: list[dict[str, Any]] = []
    all_equations: list[dict[str, Any]] = []
    all_numbers: list[dict[str, Any]] = []
    all_uncertainty: list[dict[str, Any]] = []

    for idx, fp_str in enumerate(paper_files, 1):
        fp = Path(fp_str)
        resolved_s = str(fp.resolve()) if fp.exists() else str(fp)
        cat_meta = cat_by_path.get(resolved_s) or cat_by_path.get(fp_str) or {}
        doc_id = str(cat_meta.get("doc_id") or f"doc_{idx:02d}")
        if cat_meta.get("label"):
            doc_label = str(cat_meta["label"])
        elif basename_counts.get(fp.name, 0) > 1:
            doc_label = f"{fp.parent.name}/{fp.name}" if fp.parent.name else f"{doc_id}:{fp.name}"
        else:
            doc_label = fp.name

        if not fp.is_file():
            all_uncertainty.append({
                "issue_type": "file_not_found",
                "doc_id": doc_id,
                "source": fp_str,
                "detail": "Declared paper path does not exist.",
            })
            continue
        sub_assets = assets_dir / doc_id
        if fp.suffix.lower() == ".pdf":
            res = extract_pdf_paper(
                fp,
                sub_assets,
                dpi=dpi,
                ocr_tool=ocr_tool,
                doc_id=doc_id,
                doc_label=doc_label,
                ocr_deadline=global_ocr_deadline,
            )
        else:
            res = extract_text_paper(
                fp,
                sub_assets,
                supplementary_files=(supplementary_files if idx == 1 else None),
                doc_id=doc_id,
                doc_label=doc_label,
            )
        docs.append({
            "doc_id": doc_id,
            "doc_label": doc_label,
            "is_primary": bool(cat_meta.get("is_primary", idx == 1)),
            "source_path": res["source_path"],
            "source_sha256": res.get("source_sha256", ""),
            "source_type": res["source_type"],
            "status": res["status"],
            "page_count": res["page_count"],
            "line_count": res.get("line_count"),
            "title": res["title"],
        })
        for s in res["sections"]:
            s_copy = dict(s)
            s_copy["doc_id"] = doc_id
            s_copy["doc_label"] = doc_label
            s_copy["source_path"] = res["source_path"]
            all_sections.append(s_copy)
        for f in res["figures"]:
            f_copy = dict(f)
            f_copy["doc_id"] = doc_id
            f_copy["doc_label"] = doc_label
            f_copy["source_path"] = res["source_path"]
            all_figures.append(f_copy)
        for t in res["tables"]:
            t_copy = dict(t)
            t_copy["doc_id"] = doc_id
            t_copy["doc_label"] = doc_label
            t_copy["source_path"] = res["source_path"]
            all_tables.append(t_copy)
        for e in res["equations"]:
            e_copy = dict(e)
            e_copy["doc_id"] = doc_id
            e_copy["doc_label"] = doc_label
            e_copy["source_path"] = res["source_path"]
            all_equations.append(e_copy)
        for num in res["verbatim_numbers"]:
            n_copy = dict(num)
            n_copy["doc_id"] = doc_id
            n_copy["doc_label"] = doc_label
            n_copy["source_path"] = res["source_path"]
            all_numbers.append(n_copy)
        all_uncertainty.extend(res["uncertainty"])

    # Detect short-ID collisions across multiple documents (`Fig. 1` in both `doc_01` and `doc_02`)
    short_id_docs: dict[str, list[str]] = {}
    for v in all_figures + all_tables + all_equations:
        sid = str(v.get("id") or "").lower()
        if sid:
            short_id_docs.setdefault(sid, []).append(str(v.get("doc_id")))
    colliding_short_ids = sorted(k for k, dlist in short_id_docs.items() if len(set(dlist)) > 1)
    if colliding_short_ids:
        all_uncertainty.append({
            "issue_type": "multi_document_visual_id_collision",
            "colliding_ids": colliding_short_ids,
            "detail": "Multiple source documents share visual IDs; bind visuals using `scoped_id` (`doc_XX::Fig. Y`) or explicit `source_file`.",
        })

    role_buckets: dict[str, list[dict[str, Any]]] = {}
    for sec in all_sections:
        role = sec["semantic_role"]
        preview = " ".join(p["text"] for p in sec["paragraphs"][:3])[:600]
        role_buckets.setdefault(role, []).append({
            "section_id": sec["section_id"],
            "doc_id": sec["doc_id"],
            "heading": sec["heading"],
            "pages": f"{sec['start_page']}-{sec['end_page']}",
            "preview": preview,
        })

    ok_count = sum(1 for d in docs if d["status"] == "ok")
    partial_count = sum(1 for d in docs if d["status"] == "partial_scanned")
    if ok_count == len(docs) and len(docs) > 0 and not any(u.get("issue_type") == "file_not_found" for u in all_uncertainty):
        overall_status = "ok"
    elif (ok_count + partial_count) > 0:
        overall_status = "partial"
    else:
        overall_status = docs[0]["status"] if docs else "failed"

    use_scoped = len(docs) > 1
    def _hint_id(v: dict[str, Any]) -> str:
        return str(v["scoped_id"]) if use_scoped else str(v["id"])

    all_visuals = all_figures + all_tables
    bundle = {
        "status": overall_status,
        "primary_title": docs[0]["title"] if docs else "Untitled Paper",
        "documents": docs,
        "sections": all_sections,
        "figures": all_figures,
        "tables": all_tables,
        "equations": all_equations,
        "verbatim_numbers": all_numbers,
        "narrative_backbone_hints": {
            "roles_detected": role_buckets,
            "colliding_visual_ids": colliding_short_ids,
            "schematic_visuals": [_hint_id(v) for v in all_visuals if v["evidence_kind"] == "schematic_conceptual"],
            "empirical_visuals": [_hint_id(v) for v in all_visuals if v["evidence_kind"] in ("experimental_data", "mixed_comparison")],
            "prior_work_visuals": [_hint_id(v) for v in all_visuals if v["evidence_kind"] == "prior_work_baseline"],
            "setup_or_taxonomy_visuals": [_hint_id(v) for v in all_visuals if v["evidence_kind"] == "setup_or_taxonomy"],
            "unverified_visuals": [_hint_id(v) for v in all_visuals if v["evidence_kind"] == "unverified"],
        },
        "uncertainty": all_uncertainty,
    }
    out_json = work_dir / "paper_evidence.json"
    out_json.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bundle


def query_paper_evidence(
    bundle: dict[str, Any],
    visual_id: str | None = None,
    page: int | None = None,
    section_query: str | None = None,
    doc_id: str | None = None,
) -> dict[str, Any]:
    """Search `paper_evidence.json` by visual ID, page, section substring, or `doc_id` for concise agent lookup."""
    secs = bundle.get("sections", [])
    vis = list(bundle.get("figures", [])) + list(bundle.get("tables", [])) + list(bundle.get("equations", []))
    nums = bundle.get("verbatim_numbers", [])

    if doc_id:
        secs = [s for s in secs if s.get("doc_id") == doc_id]
        vis = [v for v in vis if v.get("doc_id") == doc_id]
        nums = [n for n in nums if n.get("doc_id") == doc_id]
    if page is not None:
        secs = [s for s in secs if int(s.get("start_page", 1)) <= page <= int(s.get("end_page", 1))]
        vis = [v for v in vis if v.get("page") == page]
        nums = [n for n in nums if n.get("page") == page]
    if section_query:
        sq = section_query.lower()
        secs = [s for s in secs if sq in str(s.get("heading", "")).lower() or sq in str(s.get("semantic_role", "")).lower()]
        nums = [n for n in nums if sq in str(n.get("section", "")).lower()]
    if visual_id:
        vq = visual_id.lower()
        vis = [v for v in vis if vq in str(v.get("id", "")).lower() or vq == str(v.get("scoped_id", "")).lower()]
        nums = [n for n in nums if vq in str(n.get("visual_id", "")).lower() or vq == str(n.get("scoped_visual_id", "")).lower()]

    return {
        "matched_sections": secs[:10],
        "matched_visuals": vis[:15],
        "matched_occurrences": nums[:60],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Extract structured scientific evidence from PDF/MD/LaTeX papers (v3.0)")
    ap.add_argument("--input", nargs="+", required=True, help="One or more paper file paths (.pdf, .md, .tex, .docx)")
    ap.add_argument("--work", type=Path, required=True, help="Working directory for paper_evidence.json and cropped assets")
    ap.add_argument("--supplementary", nargs="*", default=[], help="Optional external image/table paths")
    ap.add_argument("--dpi", type=int, default=300)
    args = ap.parse_args()
    bundle = extract_paper_bundle(args.input, args.work, supplementary_files=args.supplementary, dpi=args.dpi)
    summary = {
        "status": bundle["status"],
        "primary_title": bundle["primary_title"],
        "documents": len(bundle["documents"]),
        "sections": len(bundle["sections"]),
        "figures": len(bundle["figures"]),
        "tables": len(bundle["tables"]),
        "equations": len(bundle["equations"]),
        "verbatim_numbers": len(bundle["verbatim_numbers"]),
        "colliding_visual_ids": bundle["narrative_backbone_hints"].get("colliding_visual_ids", []),
        "schematic_visuals": bundle["narrative_backbone_hints"].get("schematic_visuals", []),
        "empirical_visuals": bundle["narrative_backbone_hints"].get("empirical_visuals", []),
        "prior_work_visuals": bundle["narrative_backbone_hints"].get("prior_work_visuals", []),
        "setup_or_taxonomy_visuals": bundle["narrative_backbone_hints"].get("setup_or_taxonomy_visuals", []),
        "unverified_visuals": bundle["narrative_backbone_hints"].get("unverified_visuals", []),
        "uncertainty_count": len(bundle["uncertainty"]),
        "output_json": str(args.work / "paper_evidence.json"),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if bundle["status"] in ("ok", "partial") else 2


if __name__ == "__main__":
    raise SystemExit(main())
