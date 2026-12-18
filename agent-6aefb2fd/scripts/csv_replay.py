"""Recalculate per-feature results from the delivered CSV with the standard library."""
import csv
import io
import json
import math
import statistics
from pathlib import Path


def label(text):
    s = str(text or "")
    return "'" + s if s.lstrip().startswith(("+", "-", "@", "=")) else s


def render_table(path, descriptors):
    fields = ["n", "missing_n", "mean", "sd", "se", "median", "q25", "q75", "iqr", "min", "max"]
    data = {name: [] for name in sorted(descriptors)}
    count = 0
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not set(data).issubset(reader.fieldnames or ()):
            raise ValueError("Metric absent from cleaned dataset")
        for row in reader:
            count += 1
            for name, values in data.items():
                try:
                    x = float(row[name])
                except (TypeError, ValueError):
                    continue
                if math.isfinite(x):
                    values.append(x)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["feature", "unit", *fields])
    for name, values in data.items():
        item = descriptors[name]
        n = len(values)
        if n < 2:
            raise ValueError(f"{name}: insufficient numeric records for sample SD")
        lo, med, hi = statistics.quantiles(values, n=4, method="inclusive")
        sd = statistics.stdev(values)
        results = [n, count-n, statistics.mean(values), sd, sd/math.sqrt(n), med,
                   lo, hi, hi-lo, min(values), max(values)]
        for key, expected in zip(fields, results):
            actual = item[key]
            if (isinstance(actual, bool) or not isinstance(actual, (int, float)) or
                    (expected != actual if key in ("n", "missing_n") else
                     not math.isclose(actual, expected, rel_tol=1e-8, abs_tol=1e-9))):
                raise ValueError(f"{name}.{key}: CSV gives {expected}, ledger gives {actual}")
        writer.writerow([label(name), label(item.get("unit")), *results])
    return buf.getvalue(), {"rows": count, "features": len(data), "estimates": len(fields)*len(data)}


def verify_table(output, s3, s4):
    desc = s3.get("descriptives", {})
    ledger = json.loads((output/"pipeline_ledger.json").read_text(encoding="utf-8-sig"))
    delivered = ledger["stage3_statistics"].get("descriptives", {})
    text, stats = render_table(output/"cleaned_dataset.csv", delivered)
    if desc != delivered:
        raise ValueError("Stage 3 differs from delivered descriptive estimates")
    if (output/"descriptive_replay.csv").read_text(encoding="utf-8-sig") != text:
        raise ValueError("Descriptive replay table differs from CSV")
    report = (output/"analysis_report.md").read_text(encoding="utf-8-sig")
    if "](descriptive_replay.csv)" not in report:
        raise ValueError("Missing descriptive data link")
    previews = 0
    for fg in s4.get("figures", []):
        for ext in ("png", "svg", "pdf"):
            rel = "figures/" + Path(fg[ext+"_path"]).name
            if f"[{rel}]({rel})" not in report or not (output/rel).is_file():
                raise ValueError(f"Missing report figure or link: {rel}")
            if ext == "png" and f"![{fg['figure_id']}]({rel})" not in report:
                raise ValueError(f"Missing figure preview: {rel}")
        previews += 1
    return {"passed": True, "previews": previews, **stats}
