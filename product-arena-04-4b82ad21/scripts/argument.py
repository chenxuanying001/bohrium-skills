"""Compile a manuscript and check how local references support each contrast."""
from collections import defaultdict
from itertools import groupby
import re
from folio import *

CORE=("background","related","gap","contribution")
CITE=re.compile(r"\[@([a-zA-Z][\w.-]*)\]")
SCOPE=r"所给|给定|所引|本组|这[些两三四]|上述|所考察|所纳入|在此范围|在该范围|样本内|within|among|these|reviewed|in this (?:set|sample|corpus)|cited sources|cited studies"
# A split point must not divide a decimal point, thousands separator or a citation group.
SPLIT=re.compile(r"(?<=[。；;！!?？])|(?<=\.)\s+|，|,(?!\d)|\s+(?:whereas|while|versus)\s+",re.I)
JOINED=re.compile(r"\[(@[a-zA-Z][\w.-]*(?:\s*;\s*@[a-zA-Z][\w.-]*)+)\]")
def expand(text):
    return JOINED.sub(lambda m:"".join("["+v.strip()+"]" for v in m[1].split(";")),text)

def present(needle, text, kind):
    val=key(needle)
    if kind=="doi":
        val=re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)","",val)
        return bool(val and re.search(r"(?<![0-9])"+re.escape(val)+r"(?![a-z0-9/_-]|\.[a-z0-9])",text))
    return bool(val and re.search(r"(?<![a-z0-9])"+re.escape(val)+r"(?![a-z0-9])",text))

def author_labels(keys,works):
    """Resolve same-name/year collisions using titles independently of citation order."""
    grouped=defaultdict(list)
    for k in keys:
        w=works[k]
        grouped[(key(w.get('author','?')),key(w.get('year','?')))].append(k)
    result={}
    for group in grouped.values():
        for ix,k in enumerate(sorted(group,key=lambda t:(key(works[t].get("title","")),t))):
            year=str(works[k].get("year","?"))
            suffix=""
            if len(group)>1:
                n=ix+1
                while n:
                    n,rem=divmod(n-1,26)
                    suffix=chr(97+rem)+suffix
            result[k]=year+suffix
    return result

MEASURE=re.compile(r"(?<![A-Za-z0-9_.+−-])([+−-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*(kHz|MHz|Hz|ms|μs|µs|s|kg|mg|g|cm|mm|m)(?![A-Za-z])")
DIMENSIONS=[("kHz","MHz","Hz"),("ms","μs","s"),("kg","mg","g"),("cm","mm","m")]
def unit_review(a,cid,span,source):
    for val,unit in MEASURE.findall(CITE.sub("",span["clause"])):
        unit=unit.replace("µ","μ")
        dim=next(group for group in DIMENSIONS if unit in group)
        known={u.replace("µ","μ") for x in source for num,u in MEASURE.findall(x["quote"])
               if num==val and u.replace("µ","μ") in dim}
        if known and unit not in known:
            a.issue(cid,"verify_citation_unit",{"value":val,"unit":unit,"source_units":sorted(known),
                                                  "clause":span["clause"],"works":span["works"]},"review")

def pinpoint(a,cid,text,by_work,own,role):
    """Cross-check separable, locally cited numeric clauses without pooling their sources."""
    spans=[]
    clauses=[s.strip() for s in SPLIT.split(text) if s.strip()]
    all_refs=set(CITE.findall(text))
    for seq,s in enumerate(clauses,1):
        keys=list(dict.fromkeys(CITE.findall(s)))
        if not keys:
            continue
        source=[hit for k in keys for hit in by_work.get(k,[])]
        explicit=numbers(CITE.sub("",s))
        span={"position":seq,"clause":s,"works":keys,"sources":[hit["id"] for hit in source],"numbers":explicit}
        spans.append(span)
        if not own and role in ("background","related"):
            unit_review(a,cid,span,source)
        if not explicit or len(all_refs)<2 or role not in ("background","related") or own:
            continue
        # A scoped contradiction only exists if each compared clause has an explicit reference.
        # Trailing collective citations and mixed own-data comparisons need semantic review.
        if len(keys)>1:
            a.issue(cid,"shared_quantities_need_attribution",span,"review")
            continue
        remote=set(numbers(" ".join(hit["quote"] for hit in source)))
        missing=sorted(set(explicit)-remote)
        if not missing:
            continue
        peers=[z for z in clauses if z!=s and CITE.search(z) and numbers(CITE.sub("",z))]
        level="error" if peers and s.rstrip(".。;；!?！？ ").endswith("[@"+keys[0]+"]") else "review"
        a.issue(cid,"citation_quantity_mismatch",{**span,"unmatched":missing},level)
    return spans

def tex_escape(s):
    esc={"\\":r"\textbackslash{}","~":r"\textasciitilde{}","^":r"\textasciicircum{}"}
    return "".join(esc.get(c,"\\"+c if c in "#$%&_{}" else c) for c in s)

def build(a):
    from synthesis import prepare
    comparisons=prepare(a)
    p=a.p
    works={}
    dois={}
    for x in p.get("works",[]):
        name=x["id"]
        if name in works:
            a.issue(name,"duplicate_work")
        if not CITE.fullmatch("[@"+str(name)+"]"):
            a.issue(name,"invalid_cite_key")
        a.fields(name,x,"author year title venue")
        pins=a.pins(name,x.get("refs"))
        text=key(" ".join(ev["quote"] for ev in pins))
        for k in ("year","title","author","venue","doi"):
            if x.get(k) and not present(x[k],text,k):
                a.issue(name,"check_metadata",k)
        if x.get("doi"):
            d=re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)","",key(x["doi"])).rstrip(".,")
            if d in dois:
                a.issue(name,"possible_duplicate_doi",dois[d],"review")
            dois[d]=name
        works[name]={**x,"anchors":pins}
    used=set()
    claims={}
    routes=defaultdict(list)
    sections=defaultdict(list)
    gaps,covered=set(),set()
    planned=p.get("required",list(CORE))
    for row in p.get("claims",[]):
        cid=row["id"]
        if cid in claims:
            a.issue(cid,"duplicate_claim")
        role=row.get("role")
        if role not in CORE and role not in planned:
            a.issue(cid,"unknown_role",role)
        a.fields(cid,row,"role text")
        text=expand(row.get("text",""))
        cited=CITE.findall(text)
        if "[@" in CITE.sub("",text):
            a.issue(cid,"unparsed_citation",text)
        proof=row.get("support",{})
        for k in proof:
            if k not in cited:
                a.issue(cid,"detached_citation",k)
        evidence=[]
        by_work={}
        for k in dict.fromkeys(cited):
            if k not in works:
                a.issue(cid,"unknown_work",k)
                continue
            used.add(k)
            entry=proof.get(k,{})
            a.fields(cid,entry,"basis")
            anchors=a.pins(cid,entry.get("refs"))
            titles={x["file"] for x in works[k]["anchors"]}
            if any(x["file"] not in titles for x in anchors) and not entry.get("source_link"):
                a.issue(cid,"explain_cross_file_link",k)
            by_work[k]=anchors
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
            basis=set()
            for parent in premises:
                if parent not in claims or claims[parent]["role"]!="related":
                    a.issue(cid,"bad_gap_premise",parent)
                else:
                    evidence+=claims[parent]["anchors"]
                    basis.update(claims[parent]["cited"])
            if cited and basis and not set(cited).intersection(basis):
                a.issue(cid,"gap_sources_not_in_premises",sorted(basis),"review")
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
            if local and row.get("stage")=="observed":
                from result_check import concerns
                issues=concerns(CITE.sub("",text),row.get("verification",""),local)
                if issues:
                    a.issue(cid,"verify_result_against_record",issues,"error")
            if local and cited:
                only_external=sorted(set(numbers(CITE.sub("",text)))-set(numbers(" ".join(t["quote"] for t in local))))
                if only_external:
                    a.issue(cid,"separate_baseline_from_own_numbers",only_external,"review")
        if re.search(r"\b(?:first ever|never before|no prior|all existing|unprecedented|state[- ]of[- ]the[- ]art)\b|首次|填补了.*空白|从未|无人|所有现有|首创|国内外尚无|遥遥领先",text,re.I):
            a.issue(cid,"unsupported_priority_or_supremacy",text,"review")
        a.numbers(cid,CITE.sub("",text),evidence)
        marked=pinpoint(a,cid,text,by_work,local,role)
        card={**row,"text":text,"anchors":evidence,"own_anchors":local,"by_work":by_work,"cited":cited,"attribution":marked}
        claims[cid]=card
        sections[role].append(card)
        a.changes.append({"operation":"bind_claim","id":cid,"role":role,"sources":[e["id"] for e in evidence],"links":row.get("premises",row.get("addresses",[]))})
    for k in planned:
        if not sections.get(k):
            a.issue(k,"missing_section")
    for name in p.get("must_cite",[]):
        if name not in used:
            a.issue(name,"missing_key_work")
    for name in p.get("required_routes",[]):
        if name not in routes:
            a.issue(name,"missing_route")
    for x in sorted(gaps-covered):
        a.issue(x,"gap_not_addressed",None,"review")
    for name in sorted(set(works)-used):
        if name not in p.get("exclusions",{}):
            a.issue(name,"unused_source_without_reason",None,"review")
        elif not norm(p["exclusions"][name]):
            a.issue(name,"empty_exclusion_reason",None,"review")
    for name in sorted(used.intersection(p.get("exclusions",{}))):
        a.issue(name,"excluded_work_cited")
    if len(routes)>1:
        dims=[{claims[cid].get("axis") for cid in group} for group in routes.values()]
        if not set.intersection(*dims):
            a.issue("comparison","no_common_axis",None,"review")

    style=p.get("style","numeric")
    if style not in ("numeric","author-year","latex"):
        a.issue("style","unsupported_citation_style",style)
        style="numeric"
    order=p.get("order",list(sections))
    if set(order)!=set(sections) or len(order)!=len(set(order)):
        a.issue("order","incorrect_section_set")
        order=list(dict.fromkeys([x for x in order if x in sections]+list(sections)))
    # Number citations at first appearance in the finished manuscript, not plan order.
    cite_order={}
    for role in order:
        for card in sections[role]:
            for k in card["cited"]:
                if k in works:
                    cite_order.setdefault(k,len(cite_order)+1)
    labels=author_labels(cite_order,works) if style=="author-year" else {k:str(works[k].get("year","?")) for k in cite_order}
    def display(m):
        k=m[1]
        if k not in works:
            return "[?"+k+"]"
        if style=="author-year":
            return "("+str(works[k].get("author","?"))+", "+labels[k]+")"
        if style=="latex":
            return "\\cite{"+k+"}"
        return "["+str(cite_order[k])+"]"
    def render(text):
        esc=tex_escape if style=="latex" and not p.get("raw_latex") else str
        chunks=[]
        at=0
        for group in re.finditer(r"(?:\[@[a-zA-Z][\w.-]*\])+",text):
            chunks.append(esc(text[at:group.start()]))
            keys=list(dict.fromkeys(CITE.findall(group[0])))
            if len(keys)==1 or not all(k in works for k in keys):
                chunks.append(CITE.sub(display,group[0]))
            elif style=="latex":
                chunks.append(r"\cite{"+",".join(keys)+"}")
            elif style=="author-year":
                chunks.append("("+"; ".join(str(works[k].get("author","?"))+", "+labels[k] for k in keys)+")")
            else:
                chunks.append("["+", ".join(str(cite_order[k]) for k in keys)+"]")
            at=group.end()
        return "".join(chunks)+esc(text[at:])
    headings=p.get("headings",{"background":"Introduction","related":"Related work","gap":"Open question","contribution":"Contributions"})
    paragraphs=[]
    prose={}
    for role in order:
        head=headings.get(role)
        if head:
            paragraphs.append(("\\section{"+tex_escape(head)+"}") if style=="latex" else "## "+head)
        for c in sections[role]:
            c["rendered"]=render(c["text"])
        prose[role]="\n\n".join(p.get("join"," ").join(c["rendered"] for c in items)
                                  for _,items in groupby(sections[role],key=lambda x:x.get("paragraph",1)))
        paragraphs.append(prose[role])
    bibliography=[]
    texbib=[]
    for k,n in cite_order.items():
        w=works[k]
        prefix=f"[{n}] " if style=="numeric" else ""
        ref=f"{w.get('author','?')} ({labels[k]}). {w.get('title','?')}. {w.get('venue','?')}"+(" · "+w["doi"] if w.get("doi") else "")
        bibliography.append(prefix+ref)
        if style=="latex":
            texbib.append(r"\bibitem{"+k+"} "+tex_escape(ref))
    file="manuscript.tex" if style=="latex" else "manuscript.md"
    body="\n\n".join(paragraphs)
    save(a.out/file,body+"\n")
    files=[file,"sources.md","claim_map.json","comparison.csv","argument_chain.md","attribution.csv"]
    if comparisons:
        files.append("conditions.csv")
    if style=="latex":
        save(a.out/"sources.tex",r"\begin{thebibliography}{"+str(max(1,len(texbib)))+"}\n"+"\n".join(texbib)+"\n\\end{thebibliography}\n")
        files.append("sources.tex")
    save(a.out/"sources.md","\n\n".join(bibliography)+"\n")
    save(a.out/"claim_map.json",{"claims":claims,"works":works,"routes":dict(routes),"order":cite_order,
                                  "exclusions":p.get("exclusions",{}),"section_text":prose,"author_year_labels":labels,"comparisons":comparisons})
    write_csv(a.out/"comparison.csv",["claim","route","axis","setting","finding","limitation","citations","evidence"],[
        [r["id"],r.get("route"),r.get("axis"),r.get("setting"),r["rendered"],r.get("limitation"),",".join(r["cited"]),",".join(x["id"] for x in r["anchors"])] for r in sections.get("related",[])])
    write_csv(a.out/"attribution.csv",["claim","position","clause","works","numbers","sources"],[
        [c["id"],s["position"],s["clause"],", ".join(s["works"]),", ".join(s["numbers"]),", ".join(s["sources"])]
        for role in order for c in sections[role] for s in c["attribution"]])
    # One row per independent assertion/source pair. Never pool a protocol with results.
    evidence_rows=[]
    for role in order:
        for c in sections[role]:
            parents=c.get("premises",c.get("addresses",[]))
            sources=list(c["by_work"].items())+[("own",c["own_anchors"])]
            for work,pins in sources:
                for h in pins:
                    evidence_rows.append([c["id"],role,c.get("stage",""),c["rendered"],",".join(parents),
                        c.get("verification",c.get("inference","")),work,h["id"],h["file"],
                        json.dumps(h["loc"],ensure_ascii=False),h["start"],h["end"],h["quote"]])
    write_csv(a.out/"claim_evidence.csv",["claim","section","stage","text","depends_on","location_or_reason",
        "work","source","file","locator","start","end","quote"],evidence_rows)
    files.append("claim_evidence.csv")
    en=p.get("language","").lower().startswith("en")
    chain=["# Evidence for the research question" if en else "# 研究问题与证据复查"]
    for gap in sections.get("gap",[]):
        gid=gap["id"]
        chain.extend(["",f"## {gid}　{gap['rendered']}",""])
        for parent in gap.get("premises",[]):
            r=claims.get(parent,{})
            anchors=", ".join(dict.fromkeys(t["id"] for t in r.get("anchors",[])))
            chain.append(f"- {parent} · {r.get('route','?')} · {r.get('axis','?')} · {r.get('setting','?')}  ")
            chain.append(f"  {r.get('rendered','?')}  ")
            chain.append(f"  Limits · {r.get('limitation','?')} · Sources · {anchors}" if en else f"  适用限制　{r.get('limitation','?')}　证据　{anchors}")
        chain.extend(["",("Reasoning · " if en else "推断　")+str(gap.get("inference","?")),"",("Scope · " if en else "范围　")+str(gap.get("boundary","?")),""])
        for c in sections.get("contribution",[]):
            if gid in c.get("addresses",[]):
                evidence=", ".join(t["id"] for t in c.get("own_anchors",[]))
                if en:
                    chain.append(f"- {c['id']} · {c['rendered']}  \n  Check · {c.get('verification','?')} · Study records · {evidence or 'pending'}")
                    continue
                chain.append(f"- {c['id']}　{c['rendered']}  \n  核对位置　{c.get('verification','?')}　本文材料　{evidence or '待确认'}")
        if gid not in covered:
            chain.append("- Confirm which part this study addresses." if en else "- 待确认本文回应了哪部分问题。")
    save(a.out/"argument_chain.md","\n".join(chain)+"\n")
    return a.done({**prose,"related_work":prose.get("related",""),"sections":order,"work_coverage":[len(used),len(works)],"claims":len(claims),"routes":dict(routes),
                   "gaps":sorted(gaps),"unaddressed":sorted(gaps-covered),"word_count":len(body.split()),"characters":len(body)},files)

if __name__=="__main__":
    run(build)
