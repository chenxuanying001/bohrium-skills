"""Compile a manuscript from a claim map. Keep comparison and inference ledgers separate."""
from folio import *
from collections import defaultdict
from itertools import groupby
import re

CORE=("background","related","gap","contribution")
CITE=re.compile(r"\[@([a-zA-Z][\w.-]*)\]")
SCOPE=r"所给|给定|所引|本组|这[些两三四]|上述|所考察|所纳入|在此范围|在该范围|样本内|within|among|these|reviewed|in this (?:set|sample|corpus)|cited sources"

def build(a):
    p=a.p
    works={}
    for x in p.get("works",[]):
        name=x["id"]
        if name in works:
            a.issue(name,"duplicate_work")
        a.fields(name,x,"author year title venue")
        pins=a.pins(name,x.get("refs"))
        text=key(" ".join(ev["quote"] for ev in pins))
        for k in ("year","title","author","venue","doi"):
            if x.get(k) and key(x[k]) not in text:
                a.issue(name,"check_metadata",k)
        works[name]={**x,"anchors":pins}
    order=[]
    used=set()
    claims={}
    routes=defaultdict(list)
    sections=defaultdict(list)
    gaps,covered=set(),set()
    cite_order={}
    planned=p.get("required",list(CORE))
    for n,row in enumerate(p.get("claims",[])):
        cid=row["id"]
        if cid in claims:
            a.issue(cid,"duplicate_claim")
        role=row.get("role")
        if role not in CORE and role not in planned:
            a.issue(cid,"unknown_role",role)
        a.fields(cid,row,"role text")
        if not order or role!=order[-1]:
            order.append(role)
        text=row.get("text","")
        cited=CITE.findall(text)
        proof=row.get("support",{})
        for k in proof:
            if k not in cited:
                a.issue(cid,"detached_citation",k)
        evidence=[]
        for k in dict.fromkeys(cited):
            if k not in works:
                a.issue(cid,"unknown_work",k)
                continue
            used.add(k)
            cite_order.setdefault(k,len(cite_order)+1)
            entry=proof.get(k,{})
            a.fields(cid,entry,"basis")
            anchors=a.pins(cid,entry.get("refs"))
            titles={x["file"] for x in works[k]["anchors"]}
            if any(x["file"] not in titles for x in anchors) and not entry.get("source_link"):
                a.issue(cid,"explain_cross_file_link",k)
            evidence+=anchors
        local=a.pins(cid,row.get("own"),role=="contribution")
        evidence+=local
        if role in ("background","related") and not cited and not local and not row.get("author_judgment"):
            a.issue(cid,"unsupported_context")
        if role=="related":
            a.fields(cid,row,"route axis setting limitation")
            if not cited:
                a.issue(cid,"route_without_work")
            routes[row.get("route")].append(cid)
        if role=="gap":
            gaps.add(cid)
            a.fields(cid,row,"premises inference boundary")
            if not re.search(SCOPE,text,re.I):
                a.issue(cid,"scope_gap_in_prose",None,"review")
            premises=row.get("premises",[])
            for parent in premises:
                if parent not in claims or claims[parent]["role"]!="related":
                    a.issue(cid,"bad_gap_premise",parent)
                else:
                    evidence+=claims[parent]["anchors"]
            if not cited and not row.get("author_judgment"):
                a.issue(cid,"mark_synthesis_or_cite")
        if role=="contribution":
            a.fields(cid,row,"addresses verification")
            for gap in row.get("addresses",[]):
                if gap not in gaps:
                    a.issue(cid,"unknown_gap",gap)
                covered.add(gap)
            if local and all(x["file"] in {t["file"] for w in works.values() for t in w["anchors"]} for x in local):
                a.issue(cid,"check_own_vs_cited_work",None,"review")
        if re.search(r"\b(?:first ever|never before|no prior|all existing|unprecedented|state[- ]of[- ]the[- ]art)\b|首次|填补了.*空白|从未|无人|所有现有|首创|国内外尚无|遥遥领先",text,re.I):
            a.issue(cid,"unsupported_priority_or_supremacy",text,"review")
        a.numbers(cid,CITE.sub("",text),evidence)
        def display(m):
            k=m[1]
            if k not in works:
                return "[?"+k+"]"
            if p.get("style")=="author-year":
                return "("+str(works[k].get("author","?"))+", "+str(works[k].get("year","?"))+")"
            if p.get("style")=="latex":
                return "\\cite{"+k+"}"
            return "["+str(cite_order[k])+"]"
        rendered=CITE.sub(display,text)
        card={**row,"rendered":rendered,"anchors":evidence,"cited":cited}
        claims[cid]=card
        sections[role].append(card)
        a.changes.append({"operation":"bind_claim","id":cid,"role":role,"sources":[e["id"] for e in evidence],"links":row.get("premises",row.get("addresses",[]))})
    for k in planned:
        if k not in sections:
            a.issue(k,"missing_section")
    for name in p.get("must_cite",[]):
        if name not in used:
            a.issue(name,"missing_key_work")
    for name in p.get("required_routes",[]):
        if name not in routes:
            a.issue(name,"missing_route")
    for x in gaps-covered:
        a.issue(x,"gap_not_addressed",None,"review")
    for name in set(works)-used:
        if name not in p.get("exclusions",{}):
            a.issue(name,"unused_source_without_reason",None,"review")
    if len(routes)>1:
        dims=[{claims[cid].get("axis") for cid in group} for group in routes.values()]
        if not set.intersection(*dims):
            a.issue("comparison","no_common_axis",None,"review")
    headings=p.get("headings",{"background":"Introduction","related":"Related work","gap":"Open question","contribution":"Contributions"})
    paragraphs=[]
    for role in p.get("order",list(dict.fromkeys(order))):
        if not sections.get(role):
            continue
        head=headings.get(role)
        if head:
            paragraphs.append(("\\section{"+head+"}") if p.get("style")=="latex" else "## "+head)
        for g,items in groupby(sections[role],key=lambda x:x.get("paragraph",1)):
            paragraphs.append(p.get("join"," ").join(c["rendered"] for c in items))
    if set(p.get("order",order))!=set(order):
        a.issue("order","incorrect_section_set")
    bibliography=[]
    for k,n in cite_order.items():
        w=works[k]
        prefix=f"[{n}] " if p.get("style","numeric")=="numeric" else ""
        bibliography.append(prefix+f"{w.get('author','?')} ({w.get('year','?')}). {w.get('title','?')}. {w.get('venue','?')}"+(" · "+w["doi"] if w.get("doi") else ""))
    file="manuscript.tex" if p.get("style")=="latex" else "manuscript.md"
    body="\n\n".join(paragraphs)
    save(a.out/file,body+"\n")
    save(a.out/"sources.md","\n\n".join(bibliography)+"\n")
    save(a.out/"claim_map.json",{"claims":claims,"works":works,"routes":dict(routes),"order":cite_order,"exclusions":p.get("exclusions",{})})
    write_csv(a.out/"comparison.csv",["claim","route","axis","setting","finding","limitation","citations","evidence"],[
        [r["id"],r.get("route"),r.get("axis"),r.get("setting"),r["rendered"],r.get("limitation"),",".join(r["cited"]),",".join(x["id"] for x in r["anchors"])] for r in sections["related"]])
    return a.done({"sections":order,"work_coverage":[len(used),len(works)],"claims":len(claims),"routes":dict(routes),
                   "gaps":sorted(gaps),"unaddressed":sorted(gaps-covered),"word_count":len(body.split()),"characters":len(body)},[file,"sources.md","claim_map.json","comparison.csv"])
if __name__=="__main__":
    run(build)
