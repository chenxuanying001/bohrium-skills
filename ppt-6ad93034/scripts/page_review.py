"""Reopen the delivered presentation and compare page-level evidence across revisions.

Read-only inputs; writes review files to a separate work folder. No scoring or
network access. Run after each generation with the same --work to compare saves.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def shapes(items):
    for obj in items:
        if obj.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from shapes(obj.shapes)
        else:
            yield obj


def normalize(text):
    return unicodedata.normalize("NFKC", text).replace("−", "-").replace("μ", "µ")


def measurements(text):
    # Require a measurement context to suppress titles, slide numbers and dates.
    # This is a visual triage list, never proof that the numbers are correct.
    pattern = r'(?<![0-9A-Za-z_.])(?:[np]\s*[<>=≤≥]{1,2}\s*)?[-+]?(?:\d+\.\d+|\d+|\.\d+)(?:[eE][+-]?\d+)?(?:\s*(?:%|‰|°C|GB|MB|ms|µs|MHz|GHz|mg/L|mmol/L|mV|mA|µm|nm|dB|kg|mpa|kPa|Hz|PP|s|x|×|倍)(?![A-Za-z]))?'
    return Counter(re.sub(r"\s+", "", v) for v in re.findall(pattern, normalize(text), flags=re.I)
                   if re.search(r"[.%‰°<>=≤≥×倍A-Za-z]", v))


def paragraphs(shape):
    if shape.has_text_frame:
        yield shape.text_frame.text
    if shape.has_table:
        for row in shape.table.rows:
            for cell in row.cells:
                yield cell.text


def summarize(deck, output, pdf=None):
    files = ("slide_evidence_map.json", "evidence_map.json")
    mapping = next((read(output / name) for name in files if (output / name).is_file()), {})
    records = mapping.get("slides", []) if isinstance(mapping, dict) else mapping
    by_no = {str(item["slide_number"]):item for item in (records or []) if isinstance(item, dict) and item.get("slide_number")}
    expected = mapping.get("pptx_sha256") if isinstance(mapping, dict) else None
    sha = digest(deck.read_bytes())
    global_checks = []
    if expected and sha != expected:
        global_checks.append("Map and PPTX hashes differ. Regenerate the map from this file.")
    prs = Presentation(str(deck))
    if len(prs.slides) != len(by_no):
        global_checks.append("Map/deck count mismatch. Check the slide numbering.")
    doc = None
    if pdf:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        doc = fitz.open(str(pdf))
        if len(doc) != len(prs.slides):
            global_checks.append("PDF page count differs. Check hidden slides before interpreting page comparisons.")
    else:
        global_checks.append("No native render supplied. Visual parity remains unverified.")
    pages = []
    for i, slide in enumerate(prs.slides, 1):
        record = by_no.get(str(i), {})
        visible = list(shapes(slide.shapes))
        lines = [line.strip() for obj in visible for line in paragraphs(obj) if line.strip()]
        text = "\n".join(lines)
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        notes = notes.text.strip() if notes is not None else ""
        anchors = record.get("evidence_links") or ([record.get("locator")] if record.get("locator") else [])
        seconds = record.get("speaking_seconds", record.get("allocated_seconds"))
        numbers = measurements(text)
        flags = []
        if not anchors:
            flags.append("Check source locator")
        if not notes:
            flags.append("Missing oral notes")
        if any(len(x) > 16 and x in notes for x in lines):
            flags.append("Review repeated notes")
        if re.search(r"(?:click to (?:add|edit)|单击此处|lorem ipsum|待填写|待补充|TODO\b)", text, re.I):
            flags.append("Check template leftovers")
        if re.search(r"[\u2026]|[.]{3}", text):
            flags.append("Check truncation")
        if len(lines) > 1 and len([x for x in lines if len(x)>150]) > 1:
            flags.append("Review long passages")
        if i>1 and lines and re.fullmatch(r"(?:实验结果|方法|结论|(?:key )?results?|method(?:ology|s)?|conclusions?)", lines[0], re.I):
            flags.append("Replace section label with supported finding if allowed")
        missing = None
        if doc is not None and len(doc) == len(prs.slides):
            rendered = doc[i-1].get_text()
            missing = list((numbers - measurements(rendered)).elements())
            if missing:
                flags.append("Verify PDF text layer against image for " + ", ".join(missing[:5]))
        media = []
        for shape in visible:
            if shape.has_chart:
                media.append(digest(shape.chart.part.blob))
                book=shape.chart.part.chart_workbook.xlsx_part
                if book is not None:
                    media.append(digest(book.blob))
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    media.append(digest(shape.image.blob))
                except (ValueError, KeyError, AttributeError):
                    flags.append("Check linked image")
        parts = {"xml": digest(slide._element.xml.encode("utf8")), "notes": digest(notes.encode("utf8")),
                 "media": digest("".join(media).encode()), "references": digest(json.dumps(anchors, sort_keys=True).encode())}
        pages.append({"slide":i, "claim":record.get("core_claim") or record.get("claim") or (lines[0] if lines else ""),
                      "layout":str(slide.slide_layout.part.partname), "seconds":seconds,
                      "source_count":len(anchors), "measures":dict(numbers), "missing_in_pdf":missing,
                      "notes_chars":len(notes), "flags":flags, "hashes":parts})
    if doc is not None:
        doc.close()
    return {"deck":deck.name,"pptx_sha256":sha,"pdf":pdf.name if pdf else None,
            "global_checks":global_checks,"pages":pages}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("/app/output"))
    parser.add_argument("--work", type=Path, default=Path("/app/work"))
    parser.add_argument("--pptx", type=Path)
    parser.add_argument("--pdf", type=Path, help="Only an actual office export from this exact save")
    args = parser.parse_args()
    decks = [args.pptx] if args.pptx else list(args.out.glob("*.pptx"))
    if len(decks) != 1:
        parser.error("Select the current file using --pptx when multiple presentations exist.")
    args.work.mkdir(parents=True, exist_ok=True)
    state = args.work / "page_review.json"
    previous = read(state)
    current = summarize(decks[0], args.out, args.pdf)
    if previous.get("deck") == current["deck"]:
        old = {p["slide"]:p for p in previous["pages"]}
        current["previous_sha256"] = previous["pptx_sha256"]
        current["changed_at_position"] = [
            {"slide":p["slide"],"components":[k for k,h in p["hashes"].items() if old.get(p["slide"],{}).get("hashes",{}).get(k) != h]}
            for p in current["pages"] if p["hashes"] != old.get(p["slide"],{}).get("hashes",{})
        ]
        current["removed_positions"] = sorted(set(old)-{p["slide"] for p in current["pages"]})
        print("Changed positions",current["changed_at_position"], "Removed positions",current["removed_positions"])
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps(current,ensure_ascii=False,indent=2),encoding="utf-8")
    tmp.replace(state)
    print("Review only. XML and text comparisons cannot verify scientific validity.")
    for msg in current["global_checks"]:
        print("*", msg)
    for page in current["pages"]:
        print(page["slide"], str(page["claim"])[:76], "|", page["seconds"], "s |",
              page["source_count"], "references |", " / ".join(page["flags"]) or "inspect visually")
    print(state)


if __name__ == "__main__":
    main()
