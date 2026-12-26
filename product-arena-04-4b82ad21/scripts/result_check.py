"""Conservative checks for observations, distinct from protocol numbers."""
from collections import Counter
from decimal import Decimal
import re

VALUE=re.compile(r"(?<![A-Za-z0-9_.+−-])([+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d{1,4})?)\s*"
                 r"(kHz|MHz|Hz|ms|μs|µs|s|kg|mg|g|cm|mm|km|m|mL|μL|µL|L|nm|μm|µm|°C|%|％)(?![A-Za-z])")
FIG=re.compile(r"(?<![A-Za-z])(?P<kind>fig(?:ure)?\.?|table|tab\.?|图|表)\s*(?P<num>[sS]?\d+(?:\.\d+)*[a-zA-Z]?)(?![A-Za-z0-9])",re.I)
def measurements(text):
    return [(str(Decimal(v.replace("−","-")).normalize()),u.replace("µ","μ").replace("％","%"))
            for v,u in VALUE.findall(text)]

def labels(text):
    return sorted(set(("table" if m["kind"].casefold().startswith(("t","表")) else "figure",m["num"].lower())
                      for m in FIG.finditer(text)))

def concerns(text,where,pins):
    """Unusual order triggers review, never an automatic rearrangement of the claim."""
    source=" ".join(p["quote"] for p in pins)
    annotated=labels(str(where)+" "+text)
    original=labels(source)
    result={}
    if original and set(annotated)-set(original):
        result["locator"]={"claim":annotated,"record":original}
    elif labels(text) and labels(str(where)) and set(labels(text))-set(labels(str(where))):
        result["locator"]={"claim":labels(text),"declared":labels(str(where))}
    given=measurements(source)
    claimed=measurements(text)
    # Missing units in tables often mean that the heading carries them. Ask, never convert.
    if claimed and Counter(claimed)-Counter(given):
        result["quantity_or_unit"]={"claim":claimed,"record":given}
    elif len(claimed)>1:
        stream=iter(given)
        if not all(pair in stream for pair in claimed):
            result["check_condition_order"]={"claim":claimed,"record":given}
    return result
