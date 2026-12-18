"""Resolve only attested paper and paragraph IDs, keeping the original selectors."""
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from folio import key, norm

SOURCE=("source_id","article_id","paper_id","document_id")
PARA=("paragraph_id","para_id","jats_id","pid")


class Scope:
    """Look up the nearest containing JSON record regardless of field order."""
    def __init__(self, src):
        self.fields=defaultdict(dict)
        self.articles=defaultdict(set)
        for r in src.values():
            file=r["file"]
            ptr=r["loc"].get("pointer","")
            if not ptr:
                continue
            parent,_,name=ptr.rpartition("/")
            name=re.sub(r"(?<=[a-z])(?=[A-Z])","_",name).lower().replace("-","_")
            if name in SOURCE+PARA+("id","doi","section_title","section","heading","title"):
                self.fields[file,parent][name]=r
            if name in SOURCE:
                self.articles[file].add(norm(r["text"]))

    def context(self,r):
        file=r["file"]
        ptr=r["loc"].get("pointer","")
        if not ptr:
            return {}
        parent=ptr.rpartition("/")[0]
        found={}
        while True:
            fields=self.fields.get((file,parent),{})
            for k,aliases in (("source_id",SOURCE),("paragraph_id",PARA)):
                for name in aliases:
                    if name in fields and k not in found:
                        found[k]=fields[name]
            if "paragraph_id" not in found and "id" in fields and re.search(
                    r"/(?:paragraphs?|paras?|body_text|paragraph_records)/[^/]+$",parent,re.I):
                found["paragraph_id"]=fields["id"]
            # Root DOI and authors may belong only to the first article of a corpus.
            local_article=any(k in fields and fields[k]["id"]==found.get("source_id",{}).get("id") for k in SOURCE)
            if "doi" in fields and "doi" not in found and (len(self.articles[file])<=1 or local_article):
                found["doi"]=fields["doi"]
            if not parent:
                break
            parent=parent.rpartition("/")[0]
        return found

    def enrich(self,source):
        out={}
        for sid,r in source.items():
            info=self.context(r)
            out[sid]=dict(r)
            if info:
                out[sid]["context_ids"]={k:v["id"] for k,v in info.items()}
                out[sid].update({k:norm(v["text"]) for k,v in info.items()})
        return out


def identity(pin):
    # Prefer the declared paper identifier. A filename is never a JATS paragraph.
    if pin.get("source_id"):
        return "source:"+pin["source_id"]
    if pin.get("doi"):
        return "doi:"+key(pin["doi"])
    return "file:"+pin["file"]


def mentions(name, text):
    """Latin abbreviations must match a whole token, not a piece of another word."""
    name=norm(name)
    if not name:
        return False
    left=r"(?<![A-Za-z0-9_])" if re.match(r"[A-Za-z0-9_]",name) else ""
    right=r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]$",name) else ""
    return bool(re.search(left+re.escape(name)+right,norm(text)))


QUANTITY=re.compile(r"(?<![A-Za-z0-9_.])([+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?)"
                    r"(?!\d|\.\d)[ \t\u00a0]*(%|‰|[A-Za-zµμΩ°℃℉]+(?:[/·][A-Za-zµμΩ°]+)*(?:[²³]|[-−]\d+)?)?")
def paired_measure(a,label,obj,pins):
    """Flag a substituted unit when the claimed number has explicit other units."""
    if obj.get("value") is None or not obj.get("unit"):
        return
    def unit(s):
        return norm(s).replace("μ","µ").replace("℃","°C").replace("℉","°F")
    def num(s):
        return Decimal(str(s).replace("−","-").rstrip("%‰"))
    try:
        value=num(obj["value"])
    except (ValueError,InvalidOperation):
        return
    expected=unit(obj["unit"])
    if not re.fullmatch(r"[%‰A-Za-zµμΩ°²³/·−0-9-]+",expected):
        return
    units=set()
    for pin in pins:
        for hit in QUANTITY.finditer(pin["quote"]):
            if hit[2] and num(hit[1])==value:
                units.add(unit(hit[2]))
    if expected in units:
        return
    # Separate table headings, translations and derived units require review.
    short={"ms","s","min","h","mm","m","cm","kg","g","mg","µg","ng","K","°C","°F",
           "L","mL","µL","mg/L","mg/mL","g/L","m/s","Hz","kHz","MHz","Pa","kPa","%","‰","W","V","A","kW","dB","points"}
    if units and units<=short and expected in short and not obj.get("conversion"):
        a.issue(label,"value_unit_mismatch",{"value":obj["value"],"unit":expected,"found":sorted(units)})
    elif units or not any(mentions(expected,p["quote"]) for p in pins):
        a.issue(label,"check_measurement_binding",{"value":obj["value"],"unit":expected,"found":sorted(units)},"review")
