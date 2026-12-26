"""Use only measured grid boundaries. Expose uncertainty instead of invented merges."""
from preflight import normalize_pdf_text


def caption_lines(page):
    """Convert only the word boxes needed by the shared table-caption selector."""
    rows = []
    try:
        words = sorted(page.extract_words() or [], key=lambda w: (w["top"], w["x0"]))
        for word in words:
            if not rows or abs(rows[-1][0]["top"] - word["top"]) > 2.5:
                rows.append([])
            rows[-1].append(word)
    except (AttributeError, ValueError, KeyError, TypeError):
        return {}
    lines = []
    for row in rows:
        group = []
        for w in sorted(row, key=lambda w: w["x0"]):
            if group and w["x0"] - group[-1]["x1"] > 42:
                group = []
            if not group:
                lines.append({"spans": [], "bbox": [w["x0"], w["top"], w["x1"], w["bottom"]]})
            group.append(w)
            l = lines[-1]
            l["bbox"][2] = max(l["bbox"][2], w["x1"])
            l["bbox"][3] = max(l["bbox"][3], w["bottom"])
            l["spans"].append({"text": w["text"] + " "})
    return {"blocks": [{"type": 0, "lines": lines}]}


def prepare_grid(table, rows, page):
    """Link text to the top-left physical owner of every grid slot."""
    nr, nc = len(rows), max(map(len, rows))
    boxes = [tuple(round(float(v), 2) for v in b) for b in getattr(table, "cells", []) if b]
    xs = sorted({v for box in boxes for v in (box[0], box[2])})
    ys = sorted({v for box in boxes for v in (box[1], box[3])})
    def value(r, c):
        return normalize_pdf_text(str(rows[r][c] or "")).strip() if c < len(rows[r]) else ""
    def make(r, c, rs, cs, box, geometry):
        return {"row": r, "col": c, "row_span": rs, "col_span": cs, "bbox": list(box),
                "text": value(r, c), "page": page, "geometry": geometry}
    if len(xs) == nc + 1 and len(ys) == nr + 1:
        cells, taken = [], set()
        x_index = {x: i for i, x in enumerate(xs)}
        y_index = {y: i for i, y in enumerate(ys)}
        for box in boxes:
            c, r, end_c, end_r = x_index[box[0]], y_index[box[1]], x_index[box[2]], y_index[box[3]]
            slots = {(i, j) for i in range(r, end_r) for j in range(c, end_c)}
            if not slots or taken.intersection(slots) or any(value(i, j) for i, j in slots if (i, j) != (r, c)):
                break
            taken.update(slots)
            cells.append(make(r, c, end_r-r, end_c-c, box, "cell"))
        else:
            if len(taken) == nr * nc:
                return sorted(cells, key=lambda el:(el["row"], el["col"])), []
    # A backend can omit physical boxes. Keep the text but do not imply cell localization.
    cells = [make(r, c, 1, 1, table.bbox, "table_only") for r in range(nr) for c in range(nc)]
    return cells, ["Unresolved physical boundaries. Coordinates refer to the table only. Verify spans on the page."]
