"""Extract a compact editorial outline. Apply reviewed text without retyping evidence links.
Use for paper-to-deck authoring. It never marks a deck reviewed or exports slides by itself.
"""
from pathlib import Path
import argparse, copy, json, re, hashlib, os, tempfile

def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))

def version(spec):
    canonical=json.dumps(spec,sort_keys=True,ensure_ascii=False,separators=(",",":"))
    return hashlib.sha256(canonical.encode()).hexdigest()

def outline(spec):
    rows=[]
    for s in spec["slides"]:
        v=s.get("visual") or {}
        links=s.get("evidence_links") or []
        txt=" ".join(str(b) for b in s.get("bullets",[]))
        issues=[]
        if not links or not all(e.get("page") for e in links): issues.append("locate-source")
        if any(str(b).rstrip().endswith(("…","...","：",":")) for b in s.get("bullets",[])):issues.append("cut-clause")
        if str(spec.get("language","")).lower().startswith("zh") and len(re.findall(r"[A-Za-z]+",txt))>10 and not re.search(r"[\u3400-\u9fff]",txt):
            issues.append("translate-with-conditions")
        if len(txt)>235 or len(s.get("bullets",[]))>4:issues.append("tighten-or-move-to-notes")
        if v and v.get("evidence_kind") in {"unverified","mixed_comparison"}: issues.append("check-attribution")
        rows.append({"slide":s["slide_number"],"role":s["narrative_role"],"seconds":s.get("allocated_seconds"),
            "title":s.get("assertion_title"),"points":s.get("bullets",[]),"visual":v.get("visual_id"),
            "source_caption":v.get("caption"),"subtitle":s.get("subtitle"),"pages":sorted({e["page"] for e in links if e.get("page")}),"review":issues})
    return {"draft_sha256":version(spec),"language":spec.get("language"),"outline":rows}

def numeric_tokens(text):
    # Preserve signs, exponents and percent scale. Ignore ordinary identifiers such as H2O.
    pat=r"(?<![a-zA-Z0-9.])[+\-−]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-−]?\d+)?(?:\s*[%％])?"
    return {v.replace("−","-").replace("％","%").replace(" ","") for v in re.findall(pat,text)}

def measurement_tokens(text):
    # Comparison scope is still a human decision. Match literal values plus
    # common physical units so rewriting milliseconds as seconds cannot pass.
    pat=(r"(?<![a-zA-Z0-9.])([+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?)\s*"
         r"(ns|μs|ms|s|min|h|kHz|MHz|GHz|Hz|kB|KB|MB|GB|TB|Pa|kPa|MPa|K|°C|μm|mm|cm|km|m|μg|mg|kg|g|mL|L)"
         r"(?![A-Za-z0-9])")
    return {(n.replace("−","-"),u) for n,u in re.findall(pat,text.replace("µ","μ").replace("℃","°C"))}


def column_measurements(rows):
    """Pair simple numeric cells with an explicit unit in the same column header."""
    if not isinstance(rows,list) or not rows or not isinstance(rows[0],list):
        return set()
    result=set()
    for i,label in enumerate(rows[0]):
        suffix=re.search(r"[(（\[]\s*([^()（）\[\]\s]+)\s*[）)\]]\s*$",str(label))
        if not suffix:
            continue
        unit=suffix[1].replace("µ","μ").replace("℃","°C")
        if ("1",unit) not in measurement_tokens("1 "+unit):
            continue
        for row in rows[1:]:
            if not isinstance(row,list) or i>=len(row):
                continue
            number=str(row[i]).strip()
            if number in numeric_tokens(number):
                result.add((number,unit))
    return result

def apply_reviews(draft,reviews):
    if reviews.get("draft_sha256")!=version(draft):
        raise ValueError("Outline and draft differ. Re-open the current outline before applying edits.")
    result=copy.deepcopy(draft)
    pages={s["slide_number"]:s for s in result["slides"]}
    seen=set()
    for e in reviews["edits"]:
        n=e["slide"]
        if type(n) is not int or n not in pages or n in seen:
            raise ValueError(f"Nonexistent or repeated slide {n}")
        seen.add(n)
        s=pages[n]
        if s.get("operation")=="keep":
            raise ValueError(f"Slide {n} retains native source content. Use a targeted edit in the full specification.")
        if set(e)-{"slide","title","points","notes","uncertainty","display_caption","audience_label"}:
            raise ValueError(f"Slide {n}: unknown editorial field.")
        old=[s.get("assertion_title",""),*s.get("bullets",[]),s.get("uncertainty_notes",""),s.get("speaker_notes","")]
        sources=[a.get("verbatim_quote_or_numbers","") for a in s.get("evidence_links",[])]
        visual=s.get("visual") or {}
        sources.extend([visual.get("caption",""),visual.get("table_rows",[])])
        allowed=numeric_tokens(" ".join(map(str,old+sources)))
        fresh=[]
        if "audience_label" in e:
            label=e["audience_label"]
            if (s.get("narrative_role")!="cover" or not isinstance(label,str)
                    or not label.strip() or any(c in label for c in "\r\n·")
                    or not result.get("duration_minutes") or numeric_tokens(label)):
                raise ValueError(f"Slide {n}: use a plain audience label on a timed cover.")
            unit="分钟" if str(result.get("language","")).lower().startswith("zh") else "min"
            s["subtitle"]=f'{label.strip()}   ·   {float(result["duration_minutes"]):g} {unit}'
        if "display_caption" in e:
            caption=e["display_caption"]
            if (not visual.get("visual_id") or not isinstance(caption,str) or not caption.strip()
                    or re.search(r"(?:Fig(?:ure)?[.]?|Table|图|表)\s*\d",caption,re.I)):
                raise ValueError(f"Slide {n}: give a reviewed caption without a figure or table number.")
            visual["display_caption"]=caption.strip()
            fresh.append(caption)
        for k,t in [("title","assertion_title"),("points","bullets"),("notes","speaker_notes"),("uncertainty","uncertainty_notes")]:
            if k not in e:continue
            val=e[k]
            if k=="points":
                if not isinstance(val,list) or any(not isinstance(x,str) or not x.strip() for x in val):
                    raise ValueError(f"Slide {n}: use complete text items in points.")
                fresh.extend(val)
            else:
                if not isinstance(val,str) or not val.strip(): raise ValueError(f"Slide {n}: empty {k}")
                fresh.append(val)
            s[t]=val
        source_text=" ".join(map(str,old+sources))
        measures=measurement_tokens(" ".join(fresh))-measurement_tokens(source_text)-column_measurements(visual.get("table_rows"))
        if measures:
            raise ValueError(f"Slide {n}: check changed units {sorted(measures)}. Link a source and explain conversions in the full specification.")
        missing=numeric_tokens(" ".join(fresh))-allowed
        if missing:
            raise ValueError(f"Slide {n}: check unsupported numbers {sorted(missing)}. Use the full spec for new source links, derivations or conversions.")
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--draft",type=Path,default=Path("/app/work/draft_deck_spec.json"))
    p.add_argument("--review",type=Path)
    p.add_argument("--out",type=Path,default=Path("/app/work/deck_spec.json"))
    a=p.parse_args()
    draft=read(a.draft)
    if not a.review:
        print(json.dumps(outline(draft),ensure_ascii=False,indent=2));return
    if a.out.resolve() in {a.draft.resolve(),a.review.resolve()}:p.error("Keep sources separate from --out.")
    obj=apply_reviews(draft,read(a.review))
    a.out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf8",dir=a.out.parent,delete=False) as stream:
        json.dump(obj,stream,ensure_ascii=False,indent=2)
    os.replace(stream.name,a.out)
    print(f"Prepared {len(obj['slides'])} slides. Recheck all numbers, units and comparison labels before rendering.")
if __name__=="__main__":
    main()
