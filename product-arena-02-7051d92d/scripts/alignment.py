"""Positioned bilingual alignment and conservative scientific editing checks."""
import difflib, re, sys
from collections import Counter, defaultdict
from pathlib import Path
from folio import Audit, key, load, norm, numbers, records, run, save, sha, write_csv

MATH=r"(?s)\$\$.*?\$\$|(?<!\\)\$(?:\\.|[^$\n])+\$|\\\(.*?\\\)|\\\[.*?\\\]"
CITE=r"\[[\d,\-–;，、\s]+\]|\\(?:cite\w*|eqref|ref)\{[^}]*\}|[（(][^()（）]{0,70}?(?:19|20)\d\d[a-z]?[）)]"
UNITS=r"(?<![A-Za-z])([+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(mmol|mol|μmol|mm|km|cm|nm|μm|µm|mL|ml|mg|kg|g|kHz|GHz|MHz|Hz|mV|V|mA|mW|kW|MPa|Pa|kPa|mM|μM|°C|℃|K|min|ms|s|h|%|‰|dB|MB|GB|m|L)(?![a-zA-Z])"
RISK={"negation":r"\b(?:not|no|never|failed to|without|neither|cannot|didn't|unable)\b|无显著|未|并非|不能|没有|不(?:能|会|是|支持|足|显著|存在|包括|适用|代表)|禁止",
      "hedge":r"\b(?:may|might|could|possibly|likely|suggest\w*|potentially|can|appears?|tends? to)\b|可能|或许|提示|有望|倾向|可以|推测|似乎",
      "restriction":r"\b(?:only|at most|at least|except|unless|limited to|under|provided that)\b|仅|只在|至多|至少|除非|条件下|限于",
      "association":r"\b(?:correlat\w*|associat\w*|relationship)\b|相关|关联",
      "causality":r"\b(?:caus(?:e|es|ed|al)|leads? to|results? in|proves?|demonstrates?|guarantees?)\b|导致|引起|造成|证明|保证|必然",
      "contrast":r"\b(?:although|however|despite|whereas|nevertheless)\b|尽管|但是|然而|虽然|相比之下|但",
      "direction_up":r"\b(?:increas\w*|higher|rise|rose|improve\w*|larger)\b|增加|升高|提高|更高|上升|改善",
      "direction_down":r"\b(?:decreas\w*|lower|reduc\w*|smaller|declin\w*)\b|降低|下降|减少|更低|缩小"}
LABELS={"figure":r"(?:fig(?:ure)?s?\.?|图)\s*([A-Z]?\d+[a-z]?)","table":r"(?:tables?|表)\s*([A-Z]?\d+[a-z]?)","equation":r"(?:eq(?:uation)?\.?|式)\s*[\(（]?(\d+)"}
def units(src,scope,sentence):
    out=[]
    for sid in scope:
        if sid not in src:
            raise ValueError("unknown scope id "+sid)
        t=src[sid]["text"]
        cuts=[0]
        if sentence:
            hidden=list(re.finditer(MATH+"|"+CITE,t))
            for m in re.finditer(r"[。！？!?](?:[”’」])?|[.](?=\s+[A-Z0-9])",t):
                if any(p.start()<=m.start()<p.end() for p in hidden):
                    continue
                if re.search(r"(?:\b(?:[A-Z]|Dr|al|Fig|Eq|Tab|Sec|Ref|vs)|e\.g|i\.e)\.$",t[:m.end()]):
                    continue
                cuts.append(m.end())
        if cuts[-1]!=len(t):
            cuts.append(len(t))
        for ix,(start,end) in enumerate(zip(cuts,cuts[1:]),1):
            orig=t[start:end]
            if not orig.strip():
                continue
            out.append({"id":sid+(f".{ix}" if sentence else ""),"source":sid,"start":start,"before":orig})
    return out

def protected(t):
    math=re.findall(MATH,t)
    plain=re.sub(MATH," ",t)
    cites=re.findall(CITE,plain)
    plain=re.sub(CITE," ",plain)
    return {"math":math,"citations":[re.sub(r"\s","",x) for x in cites],
            "numbers":numbers(plain),"units":[v.replace("−","-")+u.replace("℃","°C") for v,u in re.findall(UNITS,plain)],
            "inequality":re.findall(r"<=|>=|<|>|≤|≥|±|≈|≠|=",plain.replace("≤","<=").replace("≥",">=")),
            **{k:re.findall(rx,plain,re.I) for k,rx in LABELS.items()}}

def hits(token,t):
    if re.fullmatch(r"[a-zA-Z0-9 \-]+",token):
        return len(re.findall(r"(?<![A-Za-z0-9])"+re.escape(token)+r"(?![A-Za-z0-9])",t,0 if token.isupper() else re.I))
    return t.count(token)

def checkpair(a,unit,before,after,terms,counts):
    old,new=protected(before),protected(after)
    for field in old:
        if Counter(old[field]) != Counter(new[field]):
            a.issue(unit,"changed_"+field,{"from":old[field],"to":new[field]})
    for name,pattern in RISK.items():
        def clauses(text):
            plain=re.sub(MATH+"|"+CITE," ",text)
            seen=[]
            prior=None
            for m in re.finditer(pattern,plain,re.I):
                if not (prior and prior[0].casefold()==m[0].casefold() and
                        not plain[prior.end():m.start()].strip() and name=="restriction"):
                    seen.append(m.span())
                prior=m
            return len(seen)
        n1,n2=clauses(before),clauses(after)
        if bool(n1)!=bool(n2) or n1!=n2 and n1:
            a.issue(unit,"review_"+name,[n1,n2],"review")
    for source,target in terms.items():
        n=hits(source,before)
        if not n:
            continue
        found=hits(target,after)
        counts[source][0]+=n
        counts[source][1]+=min(n,found)
        if found<n:
            a.issue(unit,"term_drift",{"term":source,"required":target,"expected":n,"found":found})
    if any(m in after for m in ["⟦","[TODO]","{{TERM","待翻译","[MISSING]"]):
        a.issue(unit,"unfilled_marker")

def patches(old,new):
    return [{"op":op,"before":[i,j],"after":[p,q],"removed":old[i:j],"inserted":new[p:q]}
            for op,i,j,p,q in difflib.SequenceMatcher(None,old,new,autojunk=False).get_opcodes() if op!="equal"]

def compose(before,edits):
    """Apply disjoint, author-selected changes in original coordinates."""
    if not isinstance(edits,list) or not edits:
        raise ValueError("edits must be a nonempty list")
    proposed=[]
    for n,e in enumerate(edits,1):
        if not isinstance(e,dict) or not all(isinstance(e.get(k),str) and e[k].strip() for k in ("match","kind","reason")):
            raise ValueError(f"edit {n} needs match, kind and reason")
        text=e["match"]
        start=e.get("start",before.find(text))
        if "start" not in e and before.find(text,start+1)!=-1:
            raise ValueError(f"edit {n} needs an exact start for a repeated phrase")
        if type(start)!=int or start<0 or not before.startswith(text,start):
            raise ValueError(f"edit {n} does not match the source")
        decision=e.get("decision","accept")
        if decision not in ("accept","reject") or not isinstance(e.get("replacement"),str):
            raise ValueError(f"edit {n} needs replacement and accept/reject")
        proposed.append((start,start+len(text),n,e,decision))
    old=new=0
    fragments=[]
    details=[]
    for start,end,n,e,decision in sorted(proposed):
        if start<old:
            raise ValueError(f"edit {n} overlaps an earlier edit")
        prefix=before[old:start]
        actual=e["replacement"] if decision=="accept" else e["match"]
        fragments.extend((prefix,actual))
        new+=len(prefix)
        details.append({"number":n,"kind":e["kind"],"reason":e["reason"],"decision":decision,
                        "original":e["match"],"proposal":e["replacement"],"retained":actual,
                        "before_span":[start,end],"after_span":[new,new+len(actual)]})
        old=end
        new+=len(actual)
    final="".join(fragments)+before[old:]
    if not final.strip():
        raise ValueError("edit would remove the entire unit")
    return final,details


def build(a,translation):
    p=a.p
    scope=p.get("scope",list(a.src))
    if not scope or len(set(scope))!=len(scope):
        a.issue("scope","empty_or_repeated_id")
    source=units(a.src,scope,p.get("sentences",not translation))
    if len(scope)<len(a.src) and not p.get("scope_reason"):
        a.issue("scope","explain_omissions",len(a.src)-len(scope),"review")
    todo={x["id"]:x for x in source}
    plan={}
    for r in p.get("rows",[]):
        i=r["id"]
        if i in plan or i not in todo:
            a.issue(i,"duplicate_or_extra_row")
        plan[i]=r
    terms=p.get("terms",{})
    if not terms:
        a.issue("terms","confirm_no_terms",None,"review")
    if any(not k.strip() or not v.strip() for k,v in terms.items()):
        raise ValueError("term entries require two nonempty strings")
    counts=defaultdict(lambda:[0,0])
    aligned=[]
    targets={}
    completed=set()
    body, appendices, changes = [],[],[]
    for unit in source:
        i,sid,before=unit["id"],unit["source"],unit["before"]
        r=plan.get(i,{})
        raw=r.get("after","")
        kind,reason=r.get("kind",""),r.get("reason","")
        edits=[]
        if r.get("before") is not None and r["before"]!=before:
            a.issue(i,"source_changed")
            raw=before
        elif "edits" in r:
            try:
                candidate,details=compose(before,r["edits"])
                if raw.strip() and raw.strip()!=candidate.strip():
                    raise ValueError("after disagrees with the selected edits")
                raw,edits=candidate,details
                accepted=[e for e in edits if e["decision"]=="accept"]
                kind=", ".join(dict.fromkeys(e["kind"] for e in accepted)) or "unchanged"
                reason=" | ".join(e["reason"] for e in accepted) or "All changes declined"
                completed.add(i)
            except ValueError as exc:
                a.issue(i,"check_edits",str(exc))
                raw=before
        elif not raw.strip():
            a.issue(i,"missing_target",r.get("uncertainty"))
            raw="[待核原文]" if translation else before.strip()
        else:
            completed.add(i)
        if before.strip()!=raw.strip() and not (reason and (translation or kind)):
            a.issue(i,"missing_rationale")
        if translation and norm(before)==norm(raw) and not r.get("verbatim_reason"):
            a.issue(i,"untranslated_or_literal",None,"review")
        if translation and key(raw) in targets and targets[key(raw)]!=key(before):
            a.issue(i,"same_translation_for_distinct_inputs",None,"review")
        targets[key(raw)]=key(before)
        evidence=a.pins(i,{"id":sid,"quote":before,"start":unit["start"]})[0]
        checkpair(a,i,before,raw,terms,counts)
        prefix=before[:len(before)-len(before.lstrip())]
        suffix=before[len(before.rstrip()):]
        after=raw if edits else prefix+raw.strip()+suffix
        diff=[] if translation else patches(before,after)
        row=dict(id=i,source=evidence,before=before,after=after,kind=kind,reason=reason,uncertainty=r.get("uncertainty"),diff=diff)
        if edits:
            row["edits"]=edits
        if row["uncertainty"]:
            a.issue(i,"author_review",row["uncertainty"],"review")
        aligned.append(row)
        if translation:
            body.append(f"### {i} · {evidence['file']} {evidence['loc']}\n\n{before.strip()}\n\n{after.strip()}\n\n> {reason or r.get('verbatim_reason','')} {row['uncertainty'] or ''}")
        else:
            if body and body[-1][0]==sid:
                body[-1][1]+=after
            else:
                body.append([sid,after])
            changes.append([i,before,after,kind or "unchanged",reason,row["uncertainty"] or ""])
        a.changes.append({"id":i,"kind":kind or ("translation" if translation else "unchanged"),"reason":reason,"diff":diff})
        if edits:
            a.changes[-1]["edits"]=edits
    if not translation:
        # Reconstruct source line breaks, including Markdown rows, and index the clean text.
        assembled=[]
        offsets={}
        size=0
        previous=None
        for sid,part in body:
            src=a.src[sid]
            if previous:
                l=previous["loc"].get("line")
                adjacent=(src["file"]==previous["file"] and src["loc"].get("page")==previous["loc"].get("page")
                          and isinstance(l,int) and l+1==src["loc"].get("line"))
                separator="\n" if adjacent else "\n\n"
                assembled.append(separator)
                size+=len(separator)
            offsets[sid]=size
            assembled.append(part)
            size+=len(part)
            previous=src
        body=["".join(assembled)]
        for row in aligned:
            sid=row["source"]["id"]
            pos=offsets[sid]
            offsets[sid]+=len(row["after"])
            row["manuscript_span"]=[pos,offsets[sid]]
            for e in row.get("edits",[]):
                e["manuscript_span"]=[pos+n for n in e["after_span"]]
                e["source_span"]=[row["source"]["start"]+n for n in e["before_span"]]
        seen=set()
        for row in aligned:
            for token in re.findall(r"\b[A-Z][A-Z0-9-]{1,10}\b",re.sub(MATH+"|"+CITE," ",row["after"])):
                if token not in seen and token not in p.get("allow_acronyms",[]) and not re.search(r"[(（]"+re.escape(token)+r"[)）]",row["after"]):
                    a.issue(row["id"],"check_first_use",token,"review")
                seen.add(token)
        write_csv(a.out/"changes.csv",["id","original","revision","category","reason","review"],changes)
        appendices.append("changes.csv")
    main="bilingual.md" if translation else "manuscript.md"
    save(a.out/main,"\n\n".join(body)+"\n")
    save(a.out/"alignment.json",aligned)
    write_csv(a.out/"terms.csv",["source","target","expected_hits","matched_hits"],[[s,t,*counts[s]] for s,t in terms.items()])
    data={"required":len(source),"filled":len(completed),"missing_ids":[u["id"] for u in source if u["id"] not in completed],
          "term_counts":dict(counts),"scope_reason":p.get("scope_reason"),"scope":scope}
    return a.done(data,[main,"alignment.json","terms.csv"]+appendices)

def main(translation):
    if len(sys.argv)>1 and sys.argv[1]=="seed":
        work,output=Path(sys.argv[2]),Path(sys.argv[3])
        src=records(work)
        scope=load(sys.argv[4]) if len(sys.argv)>4 else list(src)
        rows=units(src,scope,not translation)
        for i,x in enumerate(rows):
            x.update(after="",reason="",kind="",previous=rows[i-1]["before"][-120:] if i else "",following=rows[i+1]["before"][:120] if i+1<len(rows) else "",locks=protected(x["before"]))
        save(output,{"scope":scope,"terms":{},"sentences":not translation,"source_snapshot":sha((work/"sources.jsonl").read_bytes()),"rows":rows})
    else:
        run(lambda a:build(a,translation))
