"""Scoped selector hints and high-precision contradiction checks for nanopublications."""
import re, json
from folio import records, save, norm, key
from evidence_scope import Scope, mentions, paired_measure


def spans(text):
    # An author may need several fragments. Never make automatic claims from these spans.
    start=0
    for match in re.finditer(r"[。！？!?；;]+|(?<!\b[A-Za-z])\.(?=\s+|$)|\Z",text):
        stop=match.end()
        raw=text[start:stop]
        pos=start+len(raw)-len(raw.lstrip())
        if raw.strip():
            yield pos,raw.strip()
        start=stop


def candidates(work):
    rows=records(work)
    hints=[]
    for sid,r in Scope(rows).enrich(rows).items():
        for start,quote in spans(r["text"]):
            hint={k:v for k,v in r.items() if k in ("file","loc","source_id","paragraph_id")}
            hint["ref"]={"id":sid,"quote":quote,"start":start,"sha256":r["source_sha256"]}
            hints.append(hint)
    save(work/"selectors.jsonl","".join(json.dumps(r,ensure_ascii=False)+"\n" for r in hints))
    print(json.dumps({"candidate_fragments":len(hints),"note":"Check scope, pronouns and table labels before selecting."}))


def paper_scope(a,name,meta,refs,file):
    """Require a verifiable join when metadata and passage are in separate files."""
    source_ids={p["source_id"] for p in refs if p.get("source_id")}
    article=meta.get("source_id")
    if article is not None and str(article):
        source_ids.add(str(article))
        if not any(str(article)==x.get("source_id") or str(article)==x["text"] for x in a.src.values() if x["file"]==file):
            a.issue(name,"paper_id_not_found",article)
    if len(source_ids)>1:
        a.issue(name,"mixed_paper_metadata",sorted(source_ids))
    if any(r["file"]!=file for r in refs):
        # Require a common source_id or DOI. Vague reasons alone are not evidence.
        linked=True
        body_ids={r.get("source_id") for r in a.src.values() if r["file"]==file and r.get("source_id")}
        doi=key(meta.get("doi",""))
        body_has_doi=bool(doi and any(mentions(doi,key(r["text"])) for r in a.src.values() if r["file"]==file))
        for other in {r["file"] for r in refs if r["file"]!=file}:
            other_refs=[r for r in refs if r["file"]==other]
            common=any(p.get("source_id") in body_ids for p in other_refs)
            same_doi=body_has_doi and any(mentions(doi,key(p["quote"])) for p in other_refs)
            if not common and not same_doi:
                linked=False
        if not linked:
            a.issue(name,"unlinked_metadata_file",file)
    return next(iter(source_ids),None)


def explicit_comparison(text,left,right):
    """Recognize only simple two-endpoint comparisons in a single clause."""
    def segment(s):
        return r"(?<![A-Za-z0-9_])"+re.escape(key(s))+r"(?![A-Za-z0-9_])"
    if not left or not right or key(left)==key(right):
        return set()
    labels=set()
    for _,piece in spans(text):
        source=key(piece)
        if not (mentions(key(left),source) and mentions(key(right),source)):
            continue
        if re.search(r"\b(?:not|no|never|without|may|might)\b|未|不|可能",source):
            continue
        for l,r,sign in ((left,right,1),(right,left,-1)):
            # Accept measured differences before 'higher/lower', but not offsets of other entities.
            pattern=(segment(l)+r"\s*(?:(?:is|was|scored|measured|ranked|were|are)\s+)?"
                     r"(?:[+\-]?\d+(?:\.\d+)?\s*(?:%|[\w/]+)?\s+)?"
                     r"(higher\s+than|lower\s+than|greater\s+than|less\s+than|高于|低于)\s*"+segment(r))
            m=re.search(pattern,source)
            if m:
                labels.add(sign if m[1] in ("higher than","greater than","高于") else -sign)
    return labels


def audit_claim(a,label,c,pins,paper):
    ids={p["source_id"] for p in pins if p.get("source_id")}
    if len(ids)>1 or paper and paper.get("source_id") and ids!={paper["source_id"]}:
        a.issue(label,"mixed_paper_evidence",sorted(ids))
    if paper and paper.get("doi") and any(key(p["doi"])!=key(paper["doi"]) for p in pins if p.get("doi")):
        a.issue(label,"doi_mismatch")
    for pin in pins:
        if len(pin["quote"])>420 or len(list(spans(pin["quote"])))>2:
            a.issue(label,"check_minimal_selector",pin["id"],"review")
    left=c.get("subject_mention",c.get("subject",""))
    right=c.get("object_mention",c.get("object",""))
    for kind,name in (("subject",left),("object",right)):
        if not name or not any(mentions(key(name),key(p["quote"])) for p in pins):
            a.issue(label,"endpoint_not_in_evidence",kind)
    if c.get("support")=="direct" and not any(
            mentions(key(left),key(p["quote"])) and mentions(key(right),key(p["quote"])) for p in pins):
        a.issue(label,"check_distributed_evidence","Confirm co-reference or table row and headers.","review")
    pred=c.get("predicate")
    sign={"higher_than":1,"lower_than":-1}.get(pred)
    paired_measure(a,label,c,pins)
    if sign and c.get("polarity")=="positive":
        if c.get("support")=="direct" and left and right:
            # A negation is not proof of the reverse inequality.
            for u,v,direction in ((left,right,sign),(right,left,-sign)):
                link=(r"(?:higher\s+than|greater\s+than|高于)" if direction>0 else
                      r"(?:lower\s+than|less\s+than|低于)")
                denial=(r"(?<![a-z0-9_])"+re.escape(key(u))+r"(?![a-z0-9_])\s*"
                        r"(?:(?:was|is|were|are)\s+)?(?:not\s+|never\s+|并不|不|未)"+link+
                        r"\s*(?<![a-z0-9_])"+re.escape(key(v))+r"(?![a-z0-9_])")
                if any(re.search(denial,key(p["quote"])) for p in pins):
                    a.issue(label,"negated_comparison",pred)
                    break
        observed=set()
        for p in pins:
            observed.update(explicit_comparison(p["quote"],left,right))
        if observed=={-sign}:
            a.issue(label,"opposite_comparison",pred)
        elif len(observed)>1:
            a.issue(label,"mixed_comparison_directions",pred)
        if explicit_comparison(str(c.get("text","")),c.get("subject"),c.get("object"))=={-sign}:
            a.issue(label,"text_predicate_mismatch",pred)
        if len(pins)==1 and not observed and len(list(spans(pins[0]["quote"])))==1:
            text=key(pins[0]["quote"])
            if re.search(r"\b(?:no|without)(?: statistically)?(?: significant)? difference\b|无显著差异|没有显著差异",text):
                a.issue(label,"check_null_scope",pred,"review")
    if c.get("predicate")=="no_difference" and c.get("polarity")!="null":
        a.issue(label,"check_null_polarity",c.get("polarity"),"review")
    if c.get("support")=="direct" and c.get("modality")=="observed":
        if any(re.search(r"\b(?:hypothesized|suggests?|possibly|may|might)\b|可能|推测",p["quote"],re.I) for p in pins):
            a.issue(label,"check_modality",None,"review")
    conditions=c.get("condition")
    if c.get("condition_mention") and not any(mentions(key(c["condition_mention"]),key(p["quote"])) for p in pins):
        a.issue(label,"unlinked_condition",conditions)
    if c.get("comparator_mention") and not any(mentions(key(c["comparator_mention"]),key(p["quote"])) for p in pins):
        a.issue(label,"unlinked_comparator",c.get("comparator"))
