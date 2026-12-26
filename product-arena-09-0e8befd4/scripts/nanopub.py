"""Build four-graph nanopublications from atomized claims and exact text selectors."""
import json, re
from urllib.parse import quote
from folio import *
from locators import bind
from condition_link import match_condition, comparison_focus
from claim_scope import paper_scope, candidates, audit_claim
from evidence_scope import Scope, mentions

RELATIONS={
    "uses":"agent or method → resource",
    "compares_with":"study arm → comparator",
    "measures":"experiment → variable",
    "reports":"study → observation",
    "associated_with":"factor → associated outcome, no causality",
    "higher_than":"measured variable → comparator",
    "lower_than":"measured variable → comparator",
    "increases":"intervention → increased outcome",
    "decreases":"intervention → decreased outcome",
    "predicts":"predictor → predicted variable",
    "limited_by":"study → limitation",
    "supports":"evidence → claim",
    "no_difference":"comparison → endpoint"
}
PREFIXES="""@prefix np: <http://www.nanopub.org/nschema#> .
@prefix prov: <http://www.w3.org/ns/prov#> .
@prefix dct: <http://purl.org/dc/terms/> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <urn:folio:v1:> .

"""

def lit(x):
    return json.dumps(str(x),ensure_ascii=False)
def iri(x):
    return "<urn:folio:"+quote(str(x),safe=":._-")+">"

def serialize(row,paper):
    root=row["uid"]
    n,h,aa,pr,pi,s=[iri(root+k) for k in ("",":head",":assertion",":provenance",":publicationInfo",":statement")]
    src=iri("source:"+paper["record_uid"])
    subj=iri("entity:"+paper["record_uid"]+":"+row["subject"])
    obj=iri("entity:"+paper["record_uid"]+":"+row["object"])
    pred=iri("relation:"+row["predicate"])
    head=[f"{n} a np:Nanopublication ; np:hasAssertion {aa} ; np:hasProvenance {pr} ; np:hasPublicationInfo {pi} ."]
    assertion=[f"{s} a rdf:Statement ; rdf:subject {subj} ; rdf:predicate {pred} ; rdf:object {obj} .",
               f"{subj} rdfs:label {lit(row['subject'])} .", f"{obj} rdfs:label {lit(row['object'])} .",
               f"{pred} rdfs:label {lit(row['predicate'])} ."]
    for field in ("text","polarity","condition","modality","value","unit","comparator","population","time"):
        if row.get(field) is not None:
            assertion.append(f"{s} ex:{field} {lit(row[field])} .")
    provenance=[f"{aa} prov:wasDerivedFrom {src} ; ex:evidenceType {lit(row['support'])} ; ex:confidence {lit(row['confidence'])} ; ex:justification {lit(row['basis'])} ."]
    for field in ("title","year","version","authors","doi","file","source_id"):
        if paper.get(field):
            provenance.append(f"{src} ex:{field} {lit(paper[field])} .")
    provenance.append(f"{src} ex:sourceSha256 {lit(paper['digest'])} .")
    # Keep the original literal for compatibility and provide ordered author nodes.
    authors=paper.get("authors") or []
    for i,name in enumerate(authors if isinstance(authors,list) else [authors],1):
        author=iri("source:"+paper["record_uid"]+":author:"+str(i))
        provenance.extend([f"{src} ex:author {author} .",
                           f"{author} ex:position {i} ; rdfs:label {lit(name)} ."])
    for i,r in enumerate(paper["metadata_anchors"],1):
        meta=iri(root+":m"+str(i))
        provenance.append(f"{src} ex:metadataSelector {meta} .")
        provenance.append(f"{meta} ex:part {lit(r['id'])} ; ex:metadataText {lit(r['quote'])} ; ex:file {lit(r['file'])} ; ex:start {r['start']} ; ex:end {r['end']} ; ex:sourceSha256 {lit(r['source_sha256'])} ; ex:location {lit(json.dumps(r['loc'],ensure_ascii=False,sort_keys=True))} .")
    for i,r in enumerate(row["anchors"],1):
        sel=iri(root+":e"+str(i))
        provenance.append(f"{aa} ex:selector {sel} .")
        provenance.append(f"{sel} prov:wasDerivedFrom {src} ; ex:part {lit(r['id'])} ; ex:exact {lit(r['quote'])} ; ex:start {r['start']} ; ex:end {r['end']} ; ex:location {lit(json.dumps(r['loc'],ensure_ascii=False,sort_keys=True))} .")
        provenance.append(f"{sel} ex:sourceSha256 {lit(r['source_sha256'])} .")
        focus=row.get("comparison_focus")
        if focus and focus["anchor_index"]==i-1:
            pointer=iri(root+":focus")
            provenance.append(f"{sel} ex:comparisonFocus {pointer} .")
            provenance.append(f"{pointer} ex:start {focus['start']} ; ex:end {focus['end']} ; ex:exact {lit(focus['quote'])} .")
        for field in ("file","source_id","paragraph_id"):
            if r.get(field):
                provenance.append(f"{sel} ex:{field} {lit(r[field])} .")
    info=[f"{n} dct:identifier {lit(root)} ; prov:wasGeneratedBy ex:localAssembly ; ex:sourceSha256 {lit(paper['digest'])} ."]
    return "\n".join(name+" {\n  "+"\n  ".join(lines)+"\n}" for name,lines in ((h,head),(aa,assertion),(pr,provenance),(pi,info)))+"\n\n"

def build(a):
    p=a.p
    a.src=Scope(a.src).enrich(a.src)
    bind(a,list(p.get("papers",{}).values())+p.get("claims",[]))
    papers={}
    relationships=dict(RELATIONS)
    for rel,meaning in p.get("relations",{}).items():
        if not meaning or not re.fullmatch(r"[A-Za-z_]\w*",rel):
            a.issue(rel,"undefined_relation")
        else:
            relationships[rel]=meaning
    for name,meta in p.get("papers",{}).items():
        start=len(a.issues)
        refs=a.pins(name,meta.get("refs"))
        if not refs:
            continue

        ok=True
        for k in ("title","authors","year","version","doi"):
            val=meta.get(k)
            if not val:
                if k!="doi":
                    a.issue(name,"metadata_missing",k,"review")
                continue
            for token in val if isinstance(val,list) else [val]:
                if not any(mentions(key(token),key(r["quote"])) for r in refs):
                    a.issue(name,"metadata_mismatch",k)
                    ok=False
        source=meta.get("file",refs[0]["file"])
        members=[r for r in a.src.values() if r["file"]==source]
        article=paper_scope(a,name,meta,refs,source)
        file_ids={x["source_id"] for x in members if x.get("source_id")}
        if len(file_ids)>1 and not article:
            a.issue(name,"ambiguous_paper_scope",sorted(file_ids))
        if not members:
            a.issue(name,"unknown_paper_file",source)
        elif ok and not any(e["level"]=="error" for e in a.issues[start:]):
            digest=members[0]["source_sha256"]
            token=[digest,article,meta.get("doi"),meta.get("version"),meta.get("title"),meta.get("year")]
            record_uid=sha(json.dumps(token,ensure_ascii=False,sort_keys=True))
            papers[name]={**meta,"metadata_anchors":refs,"digest":digest,"file":source,"record_uid":record_uid,
                          "source_id":article}
    ready,blocked,seen=[],[],{}
    for i,claim in enumerate(p.get("claims",[]),1):
        label=claim.get("id",str(i))
        start=len(a.issues)
        a.fields(label,claim,"paper subject predicate object text condition polarity modality support confidence basis")
        paper=papers.get(claim.get("paper"))
        pins=a.pins(label,claim.get("refs"))
        if not paper or any(t["file"]!=paper["file"] for t in pins):
            a.issue(label,"source_mismatch")
        if claim.get("predicate") not in relationships:
            a.issue(label,"unknown_relation")
        if claim.get("polarity") not in ("positive","negative","null"):
            a.issue(label,"polarity")
        if claim.get("support") not in ("direct","indirect","reported","inference"):
            a.issue(label,"support_type")
        if claim.get("confidence") not in ("low","medium","high"):
            a.issue(label,"confidence_label")
        if claim.get("modality") not in ("observed","proposed","possible","uncertain","reported"):
            a.issue(label,"modality")
        if claim.get("support")!="direct" and claim.get("confidence")=="high":
            a.issue(label,"review_inference_strength",None,"review")
        if any(not isinstance(claim.get(f),str) for f in ("subject","object","text")):
            a.issue(label,"split_compound_claim")
        evidence=norm(" ".join(e["quote"] for e in pins))
        pins=match_condition(a,label,claim,pins)
        audit_claim(a,label,claim,pins,paper)
        if len(re.findall(r"[。！？]|[.!?](?:\s|$)",str(claim.get("text",""))))>1:
            a.issue(label,"split_or_explain_compound",None,"review")
        if re.search(r"\b(no|not|without|non-significant)\b|未|无显著",evidence,re.I) and claim.get("polarity")=="positive":
            a.issue(label,"review_polarity",None,"review")
        if re.search(r"\b(correlat\w*|associat\w*)\b|相关|关联",evidence,re.I) and claim.get("predicate") in ("increases","decreases"):
            a.issue(label,"review_causality",None,"review")
        a.numbers(label," ".join(str(claim.get(x,"")) for x in ("text","value","condition","unit","time")),pins)
        if any(e["level"]=="error" for e in a.issues[start:]):
            blocked.append(label)
            continue
        identity=[paper["record_uid"]]+[claim.get(k) for k in ("subject","predicate","object","polarity","condition","modality","value","unit","comparator","population","time","support","text")]
        uid="np:"+sha(json.dumps(identity,ensure_ascii=False,sort_keys=True))
        if uid in seen:
            previous=seen[uid]
            for ev in pins:
                if ev not in previous["anchors"]:
                    previous["anchors"].append(ev)
            previous["refs"]=[{k:r[k] for k in ("id","quote","start")} for r in previous["anchors"]]
            if previous["confidence"]!=claim.get("confidence"):
                a.issue(label,"confidence_disagreement",uid,"review")
                previous["confidence"]=min((previous["confidence"],claim["confidence"]),key=["low","medium","high"].index)
            if previous["basis"]!=claim["basis"]:
                previous["bases"]=sorted(set(previous.get("bases",[previous["basis"]])+[claim["basis"]]))
                previous["basis"]=" / ".join(previous["bases"])
            a.changes.append({"id":label,"merged_into":uid,"reason":"identical qualified claim in same document"})
            continue
        row={**claim,"uid":uid,"anchors":pins,"source_uid":paper["record_uid"]}
        ready.append(row)
        seen[uid]=row
        a.changes.append({"id":label,"uid":uid,"operation":"reified qualified assertion"})
    for claim in ready:
        claim["anchors"].sort(key=lambda r:(r["file"],r["id"],r["start"],r["end"]))
        claim["refs"]=[{"id":r["id"],"quote":r["quote"],"start":r["start"]} for r in claim["anchors"]]
        claim.pop("comparison_focus",None)
        focus=comparison_focus(claim)
        if focus:
            claim["comparison_focus"]=focus
    if not ready:
        a.issue("claims","no_exportable_claim")
    save(a.out/"claims.json",{"papers":papers,"claims":ready,"vocabulary":relationships,"withheld":blocked})
    save(a.out/"claims.trig",PREFIXES+"".join(serialize(c,papers[c["paper"]]) for c in ready))
    markdown=[]
    for c in ready:
        markdown.append("## "+c["text"]+"\n\n"+f"{c['subject']} → {c['predicate']} → {c['object']} · {c['polarity']} · {c['modality']} · {c['condition']}\n\n{c['support']} / {c['confidence']} · {c['basis']}")
        paper=papers[c["paper"]]
        markdown.append(" · ".join(str(x) for x in (c["uid"],paper["file"],paper.get("title"),
                        paper.get("authors"),paper.get("year"),paper.get("version"),paper.get("doi")) if x))
        if c.get("comparison_focus"):
            f=c["comparison_focus"]
            markdown.append(f"Comparison in {f['id']} [{f['start']},{f['end']}) · {f['quote']}\n\nRead the full evidence below for scope and exceptions.")
        for ev in c["anchors"]:
            markdown.append(f"> {norm(ev['quote'])}\n\n{ev['file']} {ev['loc']} · {ev['id']} [{ev['start']},{ev['end']})")
    save(a.out/"review.md","\n\n".join(markdown)+"\n")
    write_csv(a.out/"selectors.csv",["uid","paper","role","file","source_id","paragraph_id","selector","location","start","end","quote","sha256"],
        [[c["uid"],c["paper"],role,pin["file"],pin.get("source_id",""),pin.get("paragraph_id",""),pin["id"],
          json.dumps(pin["loc"],ensure_ascii=False),pin["start"],pin["end"],pin["quote"],pin["source_sha256"]]
         for c in ready for role,items in (("evidence",c["anchors"]),("metadata",papers[c["paper"]]["metadata_anchors"])) for pin in items])
    return a.done({"exported":len(ready),"withheld":blocked,"graphs":4*len(ready)},["claims.json","claims.trig","review.md","selectors.csv"])

if __name__=="__main__":
    if sys.argv[1:2]==["candidates"]:
        candidates(Path(sys.argv[2]))
    else:
        run(build)
