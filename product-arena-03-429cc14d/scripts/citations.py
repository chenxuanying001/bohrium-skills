"""Edit citations by source span, then number once in final manuscript order."""
from collections import defaultdict
from folio import *
from library import doi,catalog

def plain(x):
    return re.sub(r"[^\w]","",key(x))

def author(x):
    names=re.split(r"\s+and\s+",str(x.get("author","")))
    first=names[0]
    name=first.split(",")[0] if "," in first else (first.split() or ["?"])[-1]
    return name+(" et al." if len(names)>1 else "")

def bibtex(x):
    typ=x.get("kind","article")
    if not re.fullmatch(r"[a-zA-Z]+",typ):
        typ="misc"
    fields=[]
    for f in ("author","title","year","journal","booktitle","publisher","volume","number","pages","doi","url"):
        if x.get(f):
            value=norm(x[f])
            if value.count("{")!=value.count("}"):
                value=value.replace("{","").replace("}","")
            fields.append(f"  {f} = {{{value}}}")
    return "@"+typ+"{"+x["id"]+",\n"+",\n".join(fields)+"\n}"

def build(a):
    p=a.p
    style=p.get("style","numeric")
    if style not in ("numeric","author-year","latex","superscript"):
        raise ValueError("expected numeric, author-year, latex or superscript")
    refs,lookup,bydoi,bytitle={},{},{},{}
    merges={x["from"]:x for x in p.get("merges",[])}
    for r in p["references"]:
        k=r["id"]
        if k in lookup or not re.fullmatch(r"[\w:./-]+",k):
            a.issue(k,"bad_or_duplicate_key")
            continue
        a.fields(k,r,"author title year")
        pins=a.pins(k,r.get("refs"))
        evidence=plain(" ".join(e["quote"] for e in pins))
        for f in ("title","year","journal","booktitle","publisher","volume","pages","number"):
            if r.get(f) and plain(r[f]) not in evidence:
                a.issue(k,"metadata_not_in_source",f)
        for word in re.split(r"[\s,;]+",r.get("author","")):
            if len(word)>1 and word!="and" and plain(word) not in evidence:
                a.issue(k,"author_not_in_source",word)
        d=doi(r.get("doi",""))
        if d and (not re.fullmatch(r"10\.\d{4,9}/\S+",d) or not any(d in key(t["quote"]) for t in pins)):
            a.issue(k,"doi_unverified",d)
        if not any(r.get(x) for x in ("journal","booktitle","publisher")):
            a.issue(k,"missing_venue",None,"review")
        t=plain(r.get("title",""))
        same=bydoi.get(d) if d else None
        if k in merges:
            merge=merges[k]
            target=merge.get("into")
            proof=a.pins(k,merge.get("refs"))
            if target in refs and proof and merge.get("reason") and not (d and refs[target].get("doi") and d!=refs[target]["doi"]):
                lookup[k]=target
                a.changes.append({**merge,"operation":"confirmed_merge","anchors":proof})
                continue
            a.issue(k,"invalid_merge")
        if same:
            old=refs[same]
            checks=[f for f in ("title","year","author") if plain(old.get(f))!=plain(r.get(f))]
            if checks:
                a.issue(k,"doi_metadata_conflict",checks)
            else:
                lookup[k]=same
                a.changes.append({"operation":"exact_doi_merge","from":k,"into":same,"doi":d,"anchors":pins})
                continue
        if t in bytitle:
            a.issue(k,"version_or_duplicate_review",bytitle[t],"review")
        bytitle[t]=k
        if d:
            bydoi[d]=k
        refs[k]={**r,"doi":d,"anchors":pins}
        lookup[k]=k
    lines=p.get("scope",[])
    if not lines or len(set(lines))!=len(lines):
        a.issue("scope","missing_or_duplicate_scope")
    edits=defaultdict(list)
    for n,c in enumerate(p.get("citations",[]),1):
        tag=f"point-{n}"
        sid=c.get("sid")
        if sid not in lines or sid not in a.src:
            a.issue(tag,"unknown_citation_span",sid)
            continue
        text=a.src[sid]["text"]
        match=c.get("match","")
        if not match or (text.count(match)!=1 and "start" not in c):
            a.issue(tag,"ambiguous_span",match)
            continue
        start=c.get("start",text.find(match))
        if start<0 or text[start:start+len(match)]!=match:
            a.issue(tag,"span_changed")
            continue
        end=start+len(match)
        mode=c.get("where","replace")
        if mode=="after":
            start=end
        elif mode=="before":
            end=start
        elif mode!="replace":
            a.issue(tag,"unknown_action")
            continue
        claims=[]
        mapped=[]
        for rid in c.get("keys",[]):
            if rid not in lookup:
                a.issue(tag,"unknown_reference",rid)
                continue
            canonical=lookup[rid]
            if canonical in mapped:
                continue
            mapped.append(canonical)
            support=c.get("support",{}).get(rid,{})
            ev=a.pins(tag,support.get("refs"),False)
            if not ev or not support.get("basis"):
                a.issue(tag,"metadata_only_check",rid,"review")
            claims.append({"key":canonical,"support":ev,"basis":support.get("basis"),"status":support.get("status","needs_semantic_review")})
        if not mapped and not c.get("delete_reason"):
            a.issue(tag,"empty_citation")
            continue
        edits[sid].append((start,end,tag,mapped,claims,c.get("delete_reason"),mode))
    order=[]
    for sid in lines:
        for e in sorted(edits[sid]):
            for k in e[3]:
                if k not in order:
                    order.append(k)
    if not order and not p.get("allow_no_citations"):
        a.issue("manuscript","no_citations")
    families=defaultdict(list)
    for k in order:
        x=refs[k]
        families[(author(x),x.get("year"))].append(k)
    suffix={}
    for group in families.values():
        for i,k in enumerate(sorted(group,key=lambda k:key(refs[k]["title"]))):
            suffix[k]=chr(ord("a")+i) if len(group)>1 else ""
    def year(k):
        return str(refs[k].get("year","?"))+(suffix[k] if style=="author-year" else "")
    ids={k:i for i,k in enumerate(order,1)}
    def mark(keys):
        if not keys:
            return ""
        if style=="latex":
            return "\\cite{"+",".join(keys)+"}"
        if style=="author-year":
            return "("+"; ".join(author(refs[k])+", "+year(k) for k in keys)+")"
        string=", ".join(map(str,sorted(ids[k] for k in keys)))
        return "<sup>"+string+"</sup>" if style=="superscript" else "["+string+"]"
    body,points=[],[]
    for sid in lines:
        pin=a.pins(sid,sid)
        if not pin:
            continue
        text=pin[0]["quote"]
        cursor=0
        parts=[]
        for start,end,tag,keys,support,reason,mode in sorted(edits[sid]):
            if start<cursor:
                a.issue(tag,"overlapping_citation_spans")
                continue
            parts.append(text[cursor:start])
            marker=mark(keys)
            if mode=="after" and marker and style in ("numeric","author-year"):
                marker=" "+marker
            parts.append(marker)
            pt={"point":tag,"sid":sid,"original":text,"from":text[start:end],"to":marker,"range":[start,end],"canonical":keys,"support":support,"deletion":reason}
            points.append(pt)
            a.changes.append(pt)
            cursor=end
        parts.append(text[cursor:])
        if re.search(r"\[\d+(?:[,\-– ]+\d+)*\]|\\cite\w*\{|\\parencite\{|\[@|\[(?:CITE|REF)\b"," ".join(parts[::2])):
            a.issue(sid,"unmapped_marker")
        body.append("".join(parts))
    used=sorted(order,key=lambda k:(author(refs[k]),year(k),key(refs[k]["title"]))) if style=="author-year" else order
    bib=[]
    for k in used:
        x=refs[k]
        venue=x.get("journal") or x.get("booktitle") or x.get("publisher") or "[venue unreported]"
        prefix=f"[{ids[k]}] " if style in ("numeric","superscript") else ""
        vol=str(x.get("volume",""))+("("+str(x["number"])+")" if x.get("number") else "")
        details=", ".join(str(v) for v in (venue,vol,x.get("pages")) if v)
        bib.append(prefix+f"{x.get('author','?')} ({year(k)}). {str(x.get('title','?')).rstrip('.')}. {details}."+(" https://doi.org/"+x["doi"] if x.get("doi") else ""))
    save(a.out/"references.bib","\n\n".join(bibtex(refs[k]) for k in used)+"\n")
    save(a.out/"references.md","\n\n".join(bib)+"\n")
    filename="body.tex" if style=="latex" else "manuscript.md"
    content="\n\n".join(body)
    save(a.out/filename,content+("\n" if style=="latex" else "\n\n## "+p.get("heading","References")+"\n\n"+"\n\n".join(bib)+"\n"))
    summary={"style":style,"id_map":lookup,"first_appearance":ids,"unused":sorted(set(refs)-set(used)),"records":refs,"points":points}
    save(a.out/"crosswalk.json",summary)
    return a.done({"unique":len(refs),"used":len(used),"points":len(points),"unused":summary["unused"]},[filename,"references.md","references.bib","crosswalk.json"])

if __name__=="__main__":
    if sys.argv[1:2]==["catalog"]:
        catalog(Path(sys.argv[2]))
    else:
        run(build)
