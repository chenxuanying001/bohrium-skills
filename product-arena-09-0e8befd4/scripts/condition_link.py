"""Select a uniquely supported comparison without changing the source or claim."""
import re
from claim_scope import explicit_comparison
from evidence_scope import mentions
from folio import key, numbers


def match_condition(a,label,c,pins):
    """Avoid pooling numbers from different conditions in a single comparison block."""
    if not pins or c.get("support")!="direct" or c.get("predicate") not in ("higher_than","lower_than"):
        return pins
    # Never narrow across papers, even when one of the passages matches exactly.
    if len({(p["file"],p.get("source_id"),p.get("doi")) for p in pins})>1:
        return pins
    pieces=[]
    for j,pin in enumerate(pins):
        offset=0
        text=pin["quote"]
        for mark in re.finditer(r"[。！？!?；;]+|\.(?=\s+|$)|\Z",text):
            part=text[offset:mark.end()]
            if part.strip():
                pieces.append((j,offset+len(part)-len(part.lstrip()),part.strip()))
            offset=mark.end()
    if len(pieces)<2:
        return pins
    left=c.get("subject_mention",c.get("subject",""))
    right=c.get("object_mention",c.get("object",""))
    if not left or not right:
        return pins
    trials=[(j,i,s) for j,i,s in pieces if explicit_comparison(s,left,right)]
    if len(trials)<2:
        return pins
    hint=c.get("condition_mention",c.get("condition"))
    matched=[(j,i,s) for j,i,s in trials if hint and mentions(key(hint),key(s))]
    if len(matched)!=1:
        a.issue(label,"check_comparison_scope","Select one explicit comparison and include qualifiers.","review")
        return pins
    j,offset,quote=matched[0]
    pin=pins[j]
    # A separate header, definition or caution must not be dropped as a distractor.
    if len(pins)>1 and (len(trials)!=len(pieces) or len(trials)!=len(pins)):
        a.issue(label,"check_comparison_scope","Review contextual references separately.","review")
        return pins
    # Preserve the exact inventory coordinates, including a supplied non-zero quote offset.
    start=pin["start"]+offset
    if a.src[pin["id"]]["text"][start:start+len(quote)]!=quote:
        a.issue(label,"comparison_offset_changed",pin["id"])
        return pins
    wanted=set(numbers(c.get("value","")))
    if wanted and not wanted.issubset(set(numbers(quote))):
        a.issue(label,"wrong_condition_value",{"condition":hint,"value":c["value"],"id":pin["id"]})
    a.changes.append({"operation":"bind_comparison_to_condition","record":label,"source":pin["id"],
                      "condition":hint,"candidate_ids":[p["id"] for p in pins],"previous":[pin["start"],pin["end"]],"selected":[start,start+len(quote)]})
    return [{**pin,"quote":quote,"start":start,"end":start+len(quote)}]
