"""Select a uniquely supported comparison without changing the source or claim."""
import re
from claim_scope import explicit_comparison
from evidence_scope import mentions
from folio import key, numbers


def match_condition(a,label,c,pins):
    """Avoid pooling numbers from different conditions in a single comparison block."""
    if len(pins)!=1 or c.get("support")!="direct" or c.get("predicate") not in ("higher_than","lower_than"):
        return pins
    pin=pins[0]
    # A sentence can end in a single-letter device label like "Sensor B.".
    # Require a full comparison on both sides before narrowing the selector.
    pieces=[]
    text=pin["quote"]
    offset=0
    for mark in re.finditer(r"[。！？!?；;]+|\.(?=\s+|$)|\Z",text):
        part=text[offset:mark.end()]
        if part.strip():
            pieces.append((offset+len(part)-len(part.lstrip()),part.strip()))
        offset=mark.end()
    if len(pieces)<2:
        return pins
    left=c.get("subject_mention",c.get("subject",""))
    right=c.get("object_mention",c.get("object",""))
    if not left or not right:
        return pins
    trials=[(i,s) for i,s in pieces if explicit_comparison(s,left,right)]
    if len(trials)<2:
        return pins
    hint=c.get("condition_mention",c.get("condition"))
    matched=[(i,s) for i,s in trials if hint and mentions(key(hint),key(s))]
    if len(matched)!=1:
        a.issue(label,"check_comparison_scope","Select one explicit comparison and include qualifiers.","review")
        return pins
    offset,quote=matched[0]
    # Preserve the exact inventory coordinates, including a supplied non-zero quote offset.
    start=pin["start"]+offset
    if a.src[pin["id"]]["text"][start:start+len(quote)]!=quote:
        a.issue(label,"comparison_offset_changed",pin["id"])
        return pins
    wanted=set(numbers(c.get("value","")))
    if wanted and not wanted.issubset(set(numbers(quote))):
        a.issue(label,"wrong_condition_value",{"condition":hint,"value":c["value"],"id":pin["id"]})
    a.changes.append({"operation":"bind_comparison_to_condition","record":label,"source":pin["id"],
                      "condition":hint,"previous":[pin["start"],pin["end"]],"selected":[start,start+len(quote)]})
    return [{**pin,"quote":quote,"start":start,"end":start+len(quote)}]


def comparison_focus(c):
    """Offer an exact reading pointer inside the evidence. Never replace the evidence."""
    sign={"higher_than":1,"lower_than":-1}.get(c.get("predicate"))
    if not sign or c["support"]!="direct" or c["polarity"]!="positive" or c["modality"]!="observed":
        return
    left=c.get("subject_mention",c["subject"])
    right=c.get("object_mention",c["object"])
    hint=c.get("condition_mention",c["condition"])
    matches=[]
    for pos,pin in enumerate(c["anchors"]):
        text=pin["quote"]
        offset=0
        for mark in re.finditer(r"[。！？!?；;]+|\.(?=\s+|$)|\Z",text):
            chunk=text[offset:mark.end()]
            start=pin["start"]+offset+len(chunk)-len(chunk.lstrip())
            offset=mark.end()
            sentence=chunk.strip()
            if not sentence or explicit_comparison(sentence,left,right)!={sign}:
                continue
            if not mentions(key(hint),key(sentence)):
                continue
            if any(c.get(k) and not mentions(key(c[k]),key(sentence))
                   for k in ("population","time","comparator_mention")):
                continue
            if c.get("value") is not None:
                value=str(c["value"]).replace("−","-")
                unit=re.escape(str(c.get("unit","")))
                pattern=r"(?<![0-9A-Za-z.+-])"+re.escape(value)+r"(?!\d|\.\d)\s*"+unit+r"(?![a-zA-Z0-9/])"
                if not re.search(pattern,sentence.replace("−","-")):
                    continue
            matches.append({"anchor_index":pos,"id":pin["id"],"start":start,
                            "end":start+len(sentence),"quote":sentence})
    if len(matches)==1:
        return matches[0]
