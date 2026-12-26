#!/usr/bin/env python3
"""Environment capability probing and PDF preflight diagnostics.

Detects encryption/lock state, page count, digital vs. scanned vs. hybrid vs. garbled pages,
Private-Use-Area (PUA) / replacement-character font corruption, repeating running headers and
footers across pages, and printed page numbers vs. physical PDF page indices.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any


def _usable(name: str, methods: tuple[str, ...], failures: dict[str, str]) -> Any | None:
    # A package spec may survive a broken installation, especially a missing DLL.
    if not _has_module(name):
        return None
    try:
        mod = importlib.import_module(name)
        if all(callable(getattr(mod, attr, None)) for attr in methods):
            return mod
        failures[name] = "Required API is unavailable."
    except (Exception, SystemExit) as exc:
        failures[name] = f"Cannot import module ({type(exc).__name__})."
    return None


def _mupdf(failures: dict[str, str]) -> Any | None:
    for name in ("pymupdf", "fitz"):
        module = _usable(name, ("open", "Document", "Rect"), failures)
        if module is not None:
            return module
    return None


def get_pymupdf(profile: dict[str, Any] | None = None) -> Any | None:
    """Keep extraction on the PDF reader that successfully inspected this document."""
    if profile and (profile.get("locked") or profile.get("backend") not in (None, "pymupdf")):
        return None
    return _mupdf({})


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _parse_resources_yaml(yaml_path: Path) -> dict[str, Any]:
    if not yaml_path.is_file():
        return {"present": False, "path": str(yaml_path)}
    try:
        raw = yaml_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"present": True, "path": str(yaml_path), "parse_error": type(exc).__name__}
    if _has_module("yaml"):
        try:
            import yaml  # type: ignore
            parsed = yaml.safe_load(raw)
            return {"present": True, "path": str(yaml_path), "data": json.loads(json.dumps(parsed, default=str, allow_nan=False))}
        except (Exception, SystemExit) as exc:
            return {"present": True, "path": str(yaml_path), "parse_error": type(exc).__name__}
    return {"present": True, "path": str(yaml_path), "line_count": len(raw.splitlines())}


def probe_environment(resources_yaml_path: str | Path | None = None) -> dict[str, Any]:
    """Probe available Python libraries, CLI tools, and optional container resources.yaml."""
    import_failures: dict[str, str] = {}
    mupdf = _mupdf(import_failures)
    py_modules = {
        "pymupdf": mupdf is not None,
        "pdfplumber": _usable("pdfplumber", ("open",), import_failures) is not None,
        "pypdf": _usable("pypdf", ("PdfReader",), import_failures) is not None,
        "pypdfium2": _has_module("pypdfium2"),
        "pillow": _has_module("PIL"),
        "numpy": _has_module("numpy"),
        "pyyaml": _usable("yaml", ("safe_load",), import_failures) is not None,
        "rapidocr": _has_module("rapidocr_onnxruntime"),
        "paddleocr": _has_module("paddleocr"),
        "pytesseract": _has_module("pytesseract"),
    }
    cli_names = [
        "pdftotext",
        "pdftohtml",
        "pdfinfo",
        "pdftoppm",
        "tesseract",
        "soffice",
        "pdflatex",
    ]
    cli_tools = {}
    for name in cli_names:
        try:
            cli_tools[name] = shutil.which(name)
        except OSError:
            cli_tools[name] = None

    res_candidates = []
    if resources_yaml_path:
        res_candidates.append(Path(resources_yaml_path))
    res_candidates.extend([
        Path("environment/resources.yaml"),
        Path("/app/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
    ])
    resources_info: dict[str, Any] = {"present": False}
    for cand in res_candidates:
        if cand.is_file():
            resources_info = _parse_resources_yaml(cand)
            break

    ocr_backends = []
    if cli_tools.get("tesseract"):
        ocr_backends.append("tesseract_cli")
    if py_modules["rapidocr"]:
        ocr_backends.append("rapidocr_onnxruntime")
    if py_modules["paddleocr"]:
        ocr_backends.append("paddleocr")
    if py_modules["pytesseract"] and cli_tools.get("tesseract"):
        ocr_backends.append("pytesseract")

    text_backends = []
    if py_modules["pymupdf"]:
        text_backends.append("pymupdf")
    if py_modules["pdfplumber"]:
        text_backends.append("pdfplumber")
    if py_modules["pypdf"]:
        text_backends.append("pypdf")
    if cli_tools.get("pdftohtml") or cli_tools.get("pdftotext"):
        text_backends.append("poppler_cli")

    return {
        "python_modules": py_modules,
        "import_failures": import_failures,
        "pymupdf_module": getattr(mupdf, "__name__", None),
        "cli_tools": cli_tools,
        "preferred_text_backend": text_backends[0] if text_backends else "none",
        "available_text_backends": text_backends,
        "preferred_ocr_backend": ocr_backends[0] if ocr_backends else "none",
        "available_ocr_backends": ocr_backends,
        "resources_yaml": resources_info,
    }


_CID_RE = re.compile(r"\(cid:\d+\)")
_PAGE_NUM_PATTERNS = [
    re.compile(r"^\s*(?:page|p\.?)?\s*(\d{1,5})\s*(?:of\s*\d{1,5})?\s*$", re.IGNORECASE),
    re.compile(r"^\s*[-–—]?\s*(\d{1,5})\s*[-–—]?\s*$"),
    re.compile(r"^\s*([ivxlcdm]{1,8})\s*$", re.IGNORECASE),
    re.compile(r"^\s*([A-Z]?-?\d{1,4})\s*$"),
]


_NORM_CHAR_TABLE = str.maketrans({
    "\u00a0": " ",   # NBSP -> ASCII space
    "\u2009": " ",   # thin space
    "\u202f": " ",   # narrow NBSP
    "\u00ad": "-",   # soft hyphen often emitted by TrueType CMaps for '-'
    "\u2212": "-",   # mathematical minus -> '-'
    "\u2010": "-",   # hyphen
    "\u2011": "-",   # non-breaking hyphen
    "\ua78f": "·",   # sinological dot emitted by Windows Arial CMap for middle dot
    "\u22c5": "·",   # dot operator -> middle dot
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
})


def normalize_pdf_text(text: str) -> str:
    """Normalize PDF CMap quirks (NBSP, soft-hyphen minus, ligatures) and strip NUL/C0 control bytes."""
    if not text:
        return ""
    out = text.translate(_NORM_CHAR_TABLE)
    # Replace NUL and raw C0 control chars (except \n, \r, \t) with U+FFFD so garble detector catches them
    # without poisoning output UTF-8 text/markdown files as binary.
    cleaned = []
    for ch in out:
        code = ord(ch)
        if code < 32 and ch not in "\n\r\t":
            cleaned.append("\uFFFD")
        else:
            cleaned.append(ch)
    return "".join(cleaned)


def count_garbled_chars(text: str) -> tuple[int, list[str]]:
    """Count PUA glyphs (U+E000..U+F8FF), U+FFFD replacement chars, (cid:N) tokens, and ??? bursts."""
    pua = sum(1 for ch in text if "\uE000" <= ch <= "\uF8FF")
    repl = text.count("\uFFFD")
    cid_hits = len(_CID_RE.findall(text))
    qbursts = sum(len(m.group(0)) for m in re.finditer(r"\?{3,}", text))
    ctrl = sum(1 for ch in text if ord(ch) < 32 and ch not in "\n\r\t")
    reasons = []
    if pua:
        reasons.append(f"private_use_glyphs:{pua}")
    if repl:
        reasons.append(f"replacement_char_ufffd:{repl}")
    if cid_hits:
        reasons.append(f"unmapped_cid_tokens:{cid_hits}")
    if qbursts:
        reasons.append(f"question_mark_corruption_burst:{qbursts}")
    if ctrl:
        reasons.append(f"control_chars:{ctrl}")
    return pua + repl + cid_hits * 4 + qbursts + ctrl, reasons


def normalize_running_band(text: str) -> str:
    """Mask digits and collapse whitespace to compare running headers/footers across pages."""
    collapsed = re.sub(r"\s+", " ", text.strip())
    masked = re.sub(r"\d+", "#", collapsed)
    return masked.lower()


def extract_standalone_page_label(text: str) -> str | None:
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 24:
        return None
    for pat in _PAGE_NUM_PATTERNS:
        m = pat.match(cleaned)
        if m:
            return m.group(1)
    return None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _make_doc_id(path: Path, sha256_hex: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", path.stem).strip("_") or "document"
    return f"{stem}_{sha256_hex[:8]}"


def _rect_area(bbox: list[float] | tuple[float, ...]) -> float:
    return max(0.0, float(bbox[2]) - float(bbox[0])) * max(0.0, float(bbox[3]) - float(bbox[1]))


def _rect_intersection_area(a: list[float], b: list[float]) -> float:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0)


def _locked_error(exc: BaseException) -> bool:
    """pdfplumber can wrap a PDFPasswordIncorrect exception with an empty message."""
    for _ in range(6):
        desc = type(exc).__name__ + " " + str(exc)
        if re.search(r"password|notdecrypted|not been decrypted|file has not been decrypted", desc, re.I):
            return True
        cause = exc.__cause__ or exc.__context__
        if not cause:
            break
        exc = cause
    return False


def inspect_pdf(pdf_path: str | Path, caps: dict[str, Any] | None = None) -> dict[str, Any]:
    """Try available readers per document. A confirmed password requirement is terminal."""
    path = Path(pdf_path)
    if caps is None:
        caps = probe_environment()
    attempts: list[dict[str, Any]] = []
    base = {"path": str(path), "exists": path.is_file(), "backend_attempts": attempts,
            "locked": False, "page_count": 0, "pages": [], "classification_counts": {}}
    if not base["exists"]:
        return {**base, "status": "missing_file", "errors": ["PDF file does not exist."]}
    try:
        digest = _sha256_file(path)
        size = path.stat().st_size
    except OSError as exc:
        return {**base, "status": "corrupt_or_unreadable_pdf",
                "errors": [f"Cannot read PDF ({type(exc).__name__})."]}
    doc_id = _make_doc_id(path, digest)
    base.update(doc_id=doc_id, sha256=digest, file_bytes=size)
    if size == 0:
        return {**base, "status": "corrupt_or_unreadable_pdf", "errors": ["Empty input file."]}
    modules = caps.get("python_modules", {})
    readers = []
    if modules.get("pymupdf", "python_modules" not in caps):
        readers.append(("pymupdf", _inspect_with_pymupdf))
    if modules.get("pdfplumber"):
        readers.append(("pdfplumber", _inspect_with_pdfplumber))
    if modules.get("pypdf"):
        readers.append(("pypdf", _inspect_with_pypdf))
    if any(caps.get("cli_tools", {}).get(tool) for tool in ("pdftohtml", "pdftotext", "pdfinfo")):
        readers.append(("poppler_cli", _inspect_with_poppler))
    for name, reader in readers:
        reason = ""
        try:
            if name == "pymupdf":
                fitz = get_pymupdf()
                if fitz is None:
                    raise ImportError("PyMuPDF unavailable")
                report = reader(path, doc_id, digest, size, fitz, caps)
            else:
                report = reader(path, doc_id, digest, size, caps)
            status = report.get("status")
            if status == "ok":
                # NaN/Infinity in a malformed page box must not break the caller's JSON output.
                json.dumps(report, allow_nan=False)
            if status == "ok" and not report.get("pages"):
                status = "corrupt_or_unreadable_pdf"
                reason = "No readable PDF pages."
            if status == "rejected_encrypted" or report.get("locked"):
                status = "rejected_encrypted"
            if not reason:
                reason = "; ".join(report.get("errors", []))
        except (Exception, SystemExit) as exc:
            if _locked_error(exc):
                status = "rejected_encrypted"
            elif isinstance(exc, (ImportError, OSError, subprocess.TimeoutExpired, SystemExit)):
                status = "no_pdf_backend"
            else:
                status = "corrupt_or_unreadable_pdf"
            reason = f"Reader failed ({type(exc).__name__})."
        if status == "rejected_encrypted":
            reason = "A password is required to read this PDF."
        attempts.append({"backend": name, "status": status, "reason": reason})
        if status == "ok":
            return {**base, **report}
        if status == "rejected_encrypted":
            return {**base, "status": status, "backend": name, "locked": True,
                    "was_encrypted": True, "errors": [reason]}
    unavailable = all(t["status"] == "no_pdf_backend" for t in attempts)
    errors = [t["backend"] + ": " + t["reason"] for t in attempts]
    if unavailable:
        errors.append("No working PDF reader. Check PyMuPDF, pdfplumber, pypdf or Poppler.")
    return {**base, "status": "no_pdf_backend" if unavailable else "corrupt_or_unreadable_pdf",
            "errors": errors}


def _inspect_with_pdfplumber(
    path: Path,
    doc_id: str,
    sha256_hex: str,
    file_bytes: int,
    caps: dict[str, Any],
) -> dict[str, Any]:
    import pdfplumber  # type: ignore

    pdf = pdfplumber.open(str(path))
    pages_info: list[dict[str, Any]] = []
    with pdf:
        for idx, page in enumerate(pdf.pages):
            w = float(page.width)
            h = float(page.height)
            txt = normalize_pdf_text(page.extract_text() or "")
            non_ws = sum(1 for c in txt if not c.isspace())
            g_cnt, g_reasons = count_garbled_chars(txt)
            imgs = page.images or []
            img_area = sum(_rect_area([float(im.get("x0", 0)), float(im.get("top", 0)), float(im.get("x1", 0)), float(im.get("bottom", 0))]) for im in imgs)
            cov = round(min(1.0, img_area / max(1.0, w * h)), 4)
            if non_ws < 20 and (cov >= 0.25 or len(imgs) >= 1):
                cls = "scanned"
            elif not non_ws:
                cls = "empty"
            elif g_cnt / max(1, non_ws) >= 0.08:
                cls = "garbled"
            elif len(imgs) >= 1 or g_cnt > 0:
                cls = "hybrid"
            else:
                cls = "digital"
            pages_info.append({
                "page": idx + 1,
                "pdf_page_index": idx,
                "pdf_logical_label": None,
                "printed_page_label": None,
                "width": round(w, 2),
                "height": round(h, 2),
                "rotation": int(getattr(page, "rotation", 0) or 0),
                "char_count": non_ws,
                "line_count": len(txt.splitlines()),
                "garble_count": g_cnt,
                "garble_ratio": round(g_cnt / max(1, non_ws), 4),
                "garble_reasons": g_reasons,
                "image_coverage_ratio": cov,
                "raster_regions": [
                    {
                        "image_index": i,
                        "bbox": [round(float(im.get("x0", 0)), 2), round(float(im.get("top", 0)), 2), round(float(im.get("x1", 0)), 2), round(float(im.get("bottom", 0)), 2)],
                        "area_ratio": round(_rect_area([float(im.get("x0", 0)), float(im.get("top", 0)), float(im.get("x1", 0)), float(im.get("bottom", 0))]) / max(1.0, w * h), 4),
                        "needs_ocr": True,
                    }
                    for i, im in enumerate(imgs)
                ],
                "unbacked_raster_count": len(imgs),
                "classification": cls,
            })

    return {
        "exists": True,
        "doc_id": doc_id,
        "path": str(path),
        "sha256": sha256_hex,
        "file_bytes": file_bytes,
        "status": "ok",
        "backend": "pdfplumber",
        "locked": False,
        "was_encrypted": False,
        "page_count": len(pages_info),
        "classification_counts": dict(Counter(p["classification"] for p in pages_info)),
        "repeating_header_patterns": [],
        "repeating_footer_patterns": [],
        "has_scanned_or_hybrid": any(p["classification"] in ("scanned", "hybrid", "garbled") for p in pages_info),
        "pages": pages_info,
        "errors": [],
    }


def _inspect_with_pymupdf(
    path: Path,
    doc_id: str,
    sha256_hex: str,
    file_bytes: int,
    fitz: Any,
    caps: dict[str, Any],
) -> dict[str, Any]:
    doc = fitz.open(str(path))
    try:
        if not getattr(doc, "is_pdf", True):
            raise ValueError("Not a PDF")
        if getattr(doc, "needs_pass", False):
            raise ValueError("password required")
        return _read_open_document(doc, path, doc_id, sha256_hex, file_bytes)
    finally:
        doc.close()


def _read_open_document(doc, path, doc_id, sha256_hex, file_bytes):
    was_encrypted = bool(getattr(doc, "is_encrypted", False))
    page_count = len(doc)
    top_band_candidates: dict[int, list[dict[str, Any]]] = {}
    bottom_band_candidates: dict[int, list[dict[str, Any]]] = {}
    top_norm_counter: Counter[str] = Counter()
    bottom_norm_counter: Counter[str] = Counter()
    pages_info: list[dict[str, Any]] = []

    for idx in range(page_count):
        page = doc[idx]
        rect = page.rect
        width = float(rect.width)
        height = float(rect.height)
        page_area = max(1.0, width * height)
        rotation = int(getattr(page, "rotation", 0))
        pdf_label = ""
        try:
            pdf_label = page.get_label() or ""
        except Exception:
            pdf_label = ""

        raw_dict = page.get_text("dict")
        text_boxes: list[list[float]] = []
        all_lines: list[dict[str, Any]] = []
        full_chars: list[str] = []

        for blk in raw_dict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for line in blk.get("lines", []):
                lbbox = [round(float(v), 2) for v in line.get("bbox", [0, 0, 0, 0])]
                ltext = "".join(sp.get("text", "") for sp in line.get("spans", []))
                if ltext.strip():
                    all_lines.append({"bbox": lbbox, "text": ltext.strip()})
                    text_boxes.append(lbbox)
                    full_chars.append(ltext)

        joined_text = "\n".join(full_chars)
        non_ws_chars = sum(1 for ch in joined_text if not ch.isspace())
        garble_count, garble_reasons = count_garbled_chars(joined_text)
        garble_ratio = round(garble_count / max(1, non_ws_chars), 4)

        # Collect top/bottom running band candidates
        top_lines = [ln for ln in all_lines if ln["bbox"][3] <= 0.095 * height and len(ln["text"]) <= 140]
        bot_lines = [ln for ln in all_lines if ln["bbox"][1] >= 0.905 * height and len(ln["text"]) <= 140]
        top_band_candidates[idx] = top_lines
        bottom_band_candidates[idx] = bot_lines
        for norm in {normalize_running_band(ln["text"]) for ln in top_lines if len(ln["text"]) >= 3}:
            top_norm_counter[norm] += 1
        for norm in {normalize_running_band(ln["text"]) for ln in bot_lines if len(ln["text"]) >= 3}:
            bottom_norm_counter[norm] += 1

        # Raster image coverage & non-overlapping embedded image regions
        raster_boxes: list[dict[str, Any]] = []
        covered_area = 0.0
        try:
            img_infos = page.get_image_info(hashes=False)
        except Exception:
            img_infos = []

        for img_idx, info in enumerate(img_infos):
            ibbox = [round(float(v), 2) for v in info.get("bbox", [0, 0, 0, 0])]
            area = _rect_area(ibbox)
            if area < 900.0:
                continue
            covered_area += min(area, page_area)
            # Check how much selectable vector text already overlaps this image bbox
            overlap_text_chars = 0
            for ln in all_lines:
                if _rect_intersection_area(ibbox, ln["bbox"]) > 0.25 * max(1.0, _rect_area(ln["bbox"])):
                    overlap_text_chars += len(ln["text"])
            raster_boxes.append({
                "image_index": img_idx,
                "bbox": ibbox,
                "area_ratio": round(min(1.0, area / page_area), 4),
                "width_px": int(info.get("width", 0)),
                "height_px": int(info.get("height", 0)),
                "overlapping_vector_chars": overlap_text_chars,
                "needs_ocr": overlap_text_chars < 12 and area >= 4500.0,
            })

        image_coverage = round(min(1.0, covered_area / page_area), 4)
        unbacked_rasters = [rb for rb in raster_boxes if rb["needs_ocr"]]

        if non_ws_chars < 20 and (image_coverage >= 0.25 or len(unbacked_rasters) >= 1):
            classification = "scanned"
        elif not non_ws_chars and image_coverage < 0.05:
            classification = "empty"
        elif garble_ratio >= 0.08:
            classification = "garbled"
        elif len(unbacked_rasters) >= 1 or garble_count > 0:
            classification = "hybrid"
        else:
            classification = "digital"

        pages_info.append({
            "page": idx + 1,
            "pdf_page_index": idx,
            "pdf_logical_label": pdf_label or None,
            "printed_page_label": None,
            "width": round(width, 2),
            "height": round(height, 2),
            "rotation": rotation,
            "char_count": non_ws_chars,
            "line_count": len(all_lines),
            "garble_count": garble_count,
            "garble_ratio": garble_ratio,
            "garble_reasons": garble_reasons,
            "image_coverage_ratio": image_coverage,
            "raster_regions": raster_boxes,
            "unbacked_raster_count": len(unbacked_rasters),
            "classification": classification,
        })

    min_recurrence = 2 if page_count >= 2 else 999
    repeating_headers = sorted(k for k, cnt in top_norm_counter.items() if cnt >= min_recurrence)
    repeating_footers = sorted(k for k, cnt in bottom_norm_counter.items() if cnt >= min_recurrence)

    # Second pass: assign printed_page_label from bottom/top standalone page numbers or PDF labels
    for idx, pinfo in enumerate(pages_info):
        printed: str | None = None
        for ln in bottom_band_candidates.get(idx, []) + top_band_candidates.get(idx, []):
            cand = extract_standalone_page_label(ln["text"])
            if cand is not None:
                printed = cand
                break
        if printed is None and pinfo["pdf_logical_label"]:
            printed = str(pinfo["pdf_logical_label"])
        pinfo["printed_page_label"] = printed

    summary_counts = Counter(p["classification"] for p in pages_info)
    return {
        "exists": True,
        "doc_id": doc_id,
        "path": str(path),
        "sha256": sha256_hex,
        "file_bytes": file_bytes,
        "status": "ok",
        "backend": "pymupdf",
        "locked": False,
        "was_encrypted": was_encrypted,
        "page_count": page_count,
        "classification_counts": dict(summary_counts),
        "repeating_header_patterns": repeating_headers,
        "repeating_footer_patterns": repeating_footers,
        "has_scanned_or_hybrid": any(p["classification"] in ("scanned", "hybrid", "garbled") for p in pages_info),
        "pages": pages_info,
        "errors": [],
    }


def _inspect_with_pypdf(
    path: Path,
    doc_id: str,
    sha256_hex: str,
    file_bytes: int,
    caps: dict[str, Any],
) -> dict[str, Any]:
    from pypdf import PdfReader  # type: ignore

    reader = PdfReader(str(path))
    pages_info = []
    for idx, page in enumerate(reader.pages):
        box = page.mediabox
        w = float(box.width)
        h = float(box.height)
        txt = normalize_pdf_text(page.extract_text() or "")
        non_ws = sum(1 for c in txt if not c.isspace())
        g_cnt, g_reasons = count_garbled_chars(txt)
        cls = "empty" if not non_ws else ("garbled" if g_cnt / non_ws >= 0.08 else "digital")
        if not non_ws:
            # Probe image references without rendering or decoding compressed streams.
            try:
                resources = page["/Resources"].get_object()
                objects = resources["/XObject"].get_object()
                if any(obj.get_object().get("/Subtype") == "/Image" for obj in objects.values()):
                    cls = "scanned"
            except Exception:
                pass
        pages_info.append({
            "page": idx + 1,
            "pdf_page_index": idx,
            "pdf_logical_label": None,
            "printed_page_label": None,
            "width": round(w, 2),
            "height": round(h, 2),
            "rotation": int(page.get("/Rotate", 0) or 0),
            "char_count": non_ws,
            "line_count": len(txt.splitlines()),
            "garble_count": g_cnt,
            "garble_ratio": round(g_cnt / max(1, non_ws), 4),
            "garble_reasons": g_reasons,
            "image_coverage_ratio": 0.0,
            "image_coverage_verified": False,
            "raster_regions": [],
            "unbacked_raster_count": 1 if cls == "scanned" else 0,
            "classification": cls,
        })

    return {
        "exists": True,
        "doc_id": doc_id,
        "path": str(path),
        "sha256": sha256_hex,
        "file_bytes": file_bytes,
        "status": "ok",
        "backend": "pypdf",
        "locked": False,
        "was_encrypted": bool(reader.is_encrypted),
        "page_count": len(pages_info),
        "classification_counts": dict(Counter(p["classification"] for p in pages_info)),
        "repeating_header_patterns": [],
        "repeating_footer_patterns": [],
        "has_scanned_or_hybrid": any(p["classification"] in ("scanned", "hybrid", "garbled") for p in pages_info),
        "pages": pages_info,
        "errors": [],
    }


def _inspect_with_poppler(
    path: Path,
    doc_id: str,
    sha256_hex: str,
    file_bytes: int,
    caps: dict[str, Any],
) -> dict[str, Any]:
    """Read all pages. Do not assume one page, A4 dimensions, or scans from metadata."""
    import xml.etree.ElementTree as ET
    tools = caps.get("cli_tools", {})
    source = str(path.resolve())
    count = 0
    issues = []
    failed_read = False
    mode = ""

    def run(name, *args):
        nonlocal failed_read
        try:
            proc = subprocess.run([tools[name], *args], capture_output=True, timeout=30,
                                  text=True, encoding="utf8", errors="replace")
        except (OSError, subprocess.TimeoutExpired) as exc:
            issues.append(f"{name} unavailable ({type(exc).__name__}).")
            return None
        if re.search(r"password|encrypted document", proc.stderr or "", re.I):
            raise ValueError("password required")
        if proc.returncode != 0:
            failed_read = True
            issues.append(f"{name} failed (exit {proc.returncode}).")
            return None
        return proc.stdout or ""

    if tools.get("pdfinfo"):
        info = run("pdfinfo", source)
        found = re.search(r"^Pages:\s*(\d+)", info or "", re.M)
        if found:
            count = int(found[1])

    blocks = []
    for name, args in (
        ("pdftohtml", ("-xml", "-zoom", "1.0", "-i", "-stdout", source)),
        ("pdftotext", ("-bbox-layout", "-enc", "UTF-8", source, "-")),
    ):
        if not tools.get(name):
            continue
        payload = run(name, *args)
        if payload is None:
            continue
        try:
            doc = ET.fromstring(payload)
            candidate = []
            for page in doc.iter():
                if page.tag.split("}")[-1] != "page":
                    continue
                text = " ".join("".join(t.itertext()) for t in page.iter()
                                if t.tag.split("}")[-1] in {"word", "text"})
                w, h = (float(page.get(k, 0)) for k in ("width", "height"))
                if not all(0 < v < float("inf") for v in (w,h)):
                    raise ValueError("invalid geometry")
                candidate.append((text, w, h))
            if not candidate or (count and len(candidate) != count):
                raise ValueError("page mismatch")
            blocks, mode = candidate, name
            break
        except (ET.ParseError, ValueError, OverflowError):
            issues.append(f"{name} did not return complete page geometry.")
            failed_read = True
    if not blocks and tools.get("pdftotext"):
        plain = run("pdftotext", "-layout", "-enc", "UTF-8", source, "-")
        if plain:
            chunks = plain.split("\f")
            if len(chunks) > 1 and not chunks[-1].strip():
                chunks.pop()
            if chunks and (not count or len(chunks) == count):
                blocks = [(chunk, 0.0, 0.0) for chunk in chunks]
                mode = "pdftotext"
            else:
                failed_read = True
                issues.append("Text page count disagrees with metadata.")
    if not blocks:
        return {"status": "corrupt_or_unreadable_pdf" if failed_read else "no_pdf_backend",
                "errors": issues or ["Metadata alone does not establish page content."]}

    pages_info = []
    for idx, (txt, w, h) in enumerate(blocks):
        txt = normalize_pdf_text(txt)
        non_ws = sum(not c.isspace() for c in txt)
        g_cnt, g_reasons = count_garbled_chars(txt)
        cls = "empty" if not non_ws else ("garbled" if g_cnt / non_ws >= 0.08 else "digital")
        pages_info.append({
            "page": idx + 1, "pdf_page_index": idx, "pdf_logical_label": None,
            "printed_page_label": None, "width": w, "height": h, "geometry_verified": bool(w and h),
            "rotation": 0, "char_count": non_ws, "line_count": len(txt.splitlines()),
            "garble_count": g_cnt, "garble_ratio": round(g_cnt / max(1, non_ws), 4),
            "garble_reasons": g_reasons, "image_coverage_ratio": 0.0, "raster_regions": [],
            "image_coverage_verified": False, "unbacked_raster_count": 0, "classification": cls,
        })
    return {
        "exists": True, "doc_id": doc_id, "path": str(path), "sha256": sha256_hex,
        "file_bytes": file_bytes, "status": "ok", "backend": "poppler_cli",
        "poppler_tool": mode, "poppler_warnings": issues, "locked": False, "page_count": len(pages_info),
        "classification_counts": dict(Counter(p["classification"] for p in pages_info)),
        "repeating_header_patterns": [], "repeating_footer_patterns": [],
        "has_scanned_or_hybrid": any(p["classification"] in ("scanned", "hybrid", "garbled") for p in pages_info),
        "pages": pages_info, "errors": [],
    }


if __name__ == "__main__":
    import sys
    # Structured CLI output must remain readable on redirected legacy consoles.
    if getattr(sys.stdout, "reconfigure", None) and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

    target = sys.argv[1] if len(sys.argv) > 1 else ""
    env_caps = probe_environment()
    out = {"capabilities": env_caps}
    if target:
        out["preflight"] = inspect_pdf(target, env_caps)
    print(json.dumps(out, ensure_ascii=False, indent=2))
