"""Section-aligned paper cards. Retain the context of every quotation, not just the first."""
import re, sys, json
from collections import defaultdict
from pathlib import Path
from folio import *
from collections import Counter
from locators import bind
from evidence_scope import Scope, paired_measure

from decimal import Decimal, InvalidOperation


def magnitude(value):
    # Compare exact decimals without changing the precision printed in quotations.
    raw=norm(str(value)).replace("−","-")
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?[%‰]?",raw):
        try:
            return Decimal(raw.rstrip("%‰"))
        except InvalidOperation:
            pass
    return raw


def contains_value(value,text,unit):
    target=magnitude(value)
    raw=norm(str(value))
    if isinstance(target,Decimal):
        symbol=raw[-1] if raw[-1:] in ("%","‰") else ""
        if symbol and unit and symbol!=unit:
            return False
        pattern=r"(?<![A-Za-z0-9_.])[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?(?!\d|\.\d)\s*([%‰]?)"
        for match in re.finditer(pattern,str(text)):
            if symbol and match[1]!=symbol or match[1] and unit and match[1]!=unit:
                continue
            if magnitude(match[0].rstrip("%‰").strip())==target:
                return True
        return False
    return bool(target) and target in norm(str(text)).replace("−","-")


FIELDS="question data method result conclusion limitation".split()
UNRESOLVED={"not_reported","unreadable","conflict","uncertain"}
HEADING=r"^(?:#{1,6}\s+.+|(?:\d+(?:\.\d+)*[.)、]?|[一二三四五六七八九十]+、)\s+\S.{0,95}|(?:abstract|introduction|background|related work|materials and methods|methods?|experiments?|datasets?|results?(?: and discussion)?|discussion|limitations?|conclusions?|references|appendix|摘要|引言|研究背景|方法|材料与方法|结果|讨论|结论|局限性|参考文献)\s*[:：]?)$"


def outline(src,manual=None):
    manual=manual or {}
    byfile=defaultdict(list)
    structured=defaultdict(list)
    # JSON object field order need not match the author's heading order.
    for sid,row in src.items():
        pointer=row["loc"].get("pointer","")
        parent,_,field=pointer.rpartition("/")
        label=field.casefold()
        is_heading=label in {"section","section_title","section_name","heading","subsection","subsection_title"}
        if label=="title" and re.search(r"/(?:sub)?(?:sections?|chapters?)/[^/]+$",parent,re.I):
            is_heading=True
        if is_heading and sid not in manual and len(row["text"])<=180:
            level=1 if label.startswith("sub") else 0
            structured[row["file"],parent].append((level,sid,norm(row["text"])))
    loc={}
    for sid,r in src.items():
        chain=byfile[r["file"]]
        first=(r["text"].splitlines() or [""])[0].strip()
        ptr=r["loc"].get("pointer","")
        heading=not ptr and re.match(HEADING,first,re.I)
        if first[:1].isdigit() and (re.search(r"[.!?。！？]$",first) or
                re.match(r"^\d+(?:\.\d+)?\s+(?:ms|s|cm|mm|mg|kg|mL|participants?|samples?|observations?|trials?)\b",first,re.I)):
            heading=False
        if sid in manual or heading:
            spec=manual.get(sid,{})
            if spec is not False:
                default=len(first)-len(first.lstrip("#")) or (len(first.split()[0].rstrip(".)").split(".")) if first[:1].isdigit() else 1)
                depth=int(spec.get("depth",default))
                chain[:]=[c for c in chain if c["depth"]<depth]
                chain.append({"id":sid,"title":spec.get("title",first.lstrip("#").strip()),"depth":depth})
        trail=list(chain)
        if ptr:
            parts=ptr.split("/")
            for i in range(1,len(parts)):
                parent="/".join(parts[:i])
                for _,h,title in sorted(structured.get((r["file"],parent),())):
                    if not trail or trail[-1]["title"]!=title:
                        trail.append({"id":h,"title":title})
        loc[sid]={"file":r["file"],"path":[x["title"] for x in trail],"headings":[x["id"] for x in trail]}
        loc[sid].update({k:r[k] for k in ("source_id","paragraph_id","doi") if k in r})
    return loc


def heading_key(tag):
    return key(tag) if not re.fullmatch("[A-Z]{2,6}",str(tag)) else str(tag)


def build(a):
    p=a.p
    a.src=Scope(a.src).enrich(a.src)
    cards=p.get("cards",[])
    bind(a,cards)
    # A missing local ID should not change when the plan is sorted differently.
    for row in cards:
        if "id" not in row:
            content=[row.get(k) for k in ("paper","field","text","conditions","metric","value","unit")]
            sources=[]
            for ref in row.get("refs") or []:
                sid=ref.get("id") if isinstance(ref,dict) else str(ref)
                record=a.src.get(sid,{})
                sources.append([record.get("file"),record.get("source_id"),record.get("paragraph_id"),
                                record.get("loc"),ref.get("quote") if isinstance(ref,dict) else None])
            tag=sha(json.dumps([content,sources],sort_keys=True,ensure_ascii=False))[:16]
            row["id"]="card-"+tag
    frequency=Counter(str(r["id"]) for r in cards)
    required=p.get("fields",FIELDS)
    outline_map=outline(a.src,p.get("headings"))
    relevant_files=set()
    for card in p.get("cards",[]):
        refs=card.get("refs") or []
        for ref in refs if isinstance(refs,list) else [refs]:
            sid=str(ref.get("id","")) if isinstance(ref,dict) else str(ref)
            if sid in a.src:
                relevant_files.add(a.src[sid]["file"])
    selected=[r for r in a.src.values() if r["file"] in relevant_files]
    source_ids={r["source_id"] for r in selected if "source_id" in r}
    multi_article_file=any(len({r.get("source_id") for r in selected if r["file"]==name and "source_id" in r})>1
                           for name in relevant_files)
    by_id=bool(p.get("group_by_source_id",multi_article_file))
    def paper_of(r):
        return r.get("source_id") if by_id else r["file"]
    default_papers=list(dict.fromkeys(paper_of(r) for r in a.src.values()
                         if r["file"]!="case.json" and paper_of(r)))
    papers=p.get("papers") or (sorted(source_ids) if by_id else default_papers)
    if multi_article_file and not by_id:
        a.issue("papers","check_multiple_articles_in_files",sorted(source_ids),"review")

    rows=[]
    withheld=[]
    groups=defaultdict(list)
    facts=defaultdict(list)
    coverage=defaultdict(set)
    seen_heads=set()
    order={s:i for i,s in enumerate(a.src)}
    candidates=defaultdict(set)
    for tag,words in p.get("aliases",{}).items():
        for word in [tag]+words:
            candidates[heading_key(word)].add(tag)
    for word,targets in candidates.items():
        if len(targets)>1:
            a.issue(word,"ambiguous_alias",sorted(targets),"review")
    for n,x in enumerate(p.get("cards",[]),1):
        ident=str(x.get("id",n))
        start=len(a.issues)
        a.fields(ident,x,"field text")
        if not ident.strip() or x.get("id") is None:
            a.issue(ident,"blank_card_id")
        if frequency[ident]>1:
            a.issue(ident,"duplicate_id")

        f=x.get("field","")
        if f not in required+p.get("extra_fields",[]):
            a.issue(ident,"unknown_field",f)
        missing=x.get("status") in UNRESOLVED
        if not missing and x.get("status") not in (None,"anchored","reported","supported","verified"):
            a.issue(ident,"check_card_status",x.get("status"),"review")
        pins=a.pins(ident,x.get("refs"),not missing or x.get("status")=="conflict")
        anchor=pins[0]["id"] if pins else None
        section=outline_map.get(anchor,{"file":x.get("paper"),"path":[],"headings":[]})
        paper=x.get("paper",paper_of(pins[0]) if pins else None)
        if paper not in papers:
            a.issue(ident,"wrong_paper",paper)
        for pin in pins:
            where=outline_map[pin["id"]]
            pin.update(path=where["path"],headings=where["headings"])
            if paper_of(pin)!=paper or (x.get("source_id") and str(x["source_id"])!=pin.get("source_id")):
                a.issue(ident,"cross_paper_evidence",pin["id"])
        if len({r["source_id"] for r in pins if r.get("source_id")})>1:
            a.issue(ident,"cross_paper_evidence")
        if x.get("section") and x["section"] not in section["headings"]:
            a.issue(ident,"wrong_section",section)
        if missing:
            a.fields(ident,x,"reason paper")
            if not pins and x.get("value") is not None:
                a.issue(ident,"unanchored_structured_value")
            if x.get("status")=="conflict" and len(pins)<2:
                a.issue(ident,"check_conflict_scope","Identify each side of the conflict.","review")
            a.issue(ident,x["status"],x.get("reason"),"review")
        if pins and not x.get("section") and section["headings"]:
            x["section"]=section["headings"][-1]
        if pins:
            a.numbers(ident,str(x.get("text",""))+" "+str(x.get("conditions","")),pins)
            if not missing and f in ("result","method") and not x.get("conditions"):
                a.issue(ident,"check_conditions",None,"review")
            paired_measure(a,ident,x,pins)
        if x.get("metric") and x.get("value") is not None:
            if not contains_value(x["value"],x.get("text",""),norm(str(x.get("unit","")))):
                a.issue(ident,"value_not_in_note")
        errors=[e["code"] for e in a.issues[start:] if e["level"]=="error"]
        if errors:
            withheld.append({"id":ident,"field":f,"paper":paper,"errors":errors})
            continue
        coverage[paper].add(f)
        if not missing:
            for ev in pins:
                seen_heads.update(ev["headings"])
        tags=[]
        for t in x.get("tags",[]):
            opts=candidates.get(heading_key(t),set())
            tags.append(next(iter(opts)) if len(opts)==1 else t)
        row={**x,"id":ident,"paper":paper,"path":section["path"],"anchors":pins,
             "tags":list(dict.fromkeys(tags)),"position":order.get(anchor,10**9)}
        rows.append(row)
        groups[(paper,key(x["text"]),f,key(x.get("conditions","")))].append(ident)
        if not missing and x.get("metric") and x.get("value") is not None:
            scope=tuple(norm(str(x.get(k,""))) for k in ("population","time","comparator","denominator"))
            raw=norm(str(x["value"]))
            unit=norm(x.get("unit","")) or (raw[-1:] if raw[-1:] in ("%","‰") else "")
            facts[(paper,norm(x["metric"]),norm(x.get("conditions","")),unit,*scope)].append((ident,x["value"]))
    if not rows:
        a.issue("cards","no_cards")
    for paper in papers:
        for f in sorted(set(required)-coverage[paper]):
            a.issue(paper,"field_gap",f)
    for ref in p.get("required_sections",[]):
        if ref not in seen_heads:
            a.issue(ref,"section_gap")
    for members in groups.values():
        if len(members)>1:
            a.issue(members,"possible_duplicate",None,"review")
    conflict_ids={}
    for k,v in facts.items():
        if len({magnitude(x[1]) for x in v})>1:
            a.issue(k,"conflicting_values",v,"review")
            for i,value in v:
                conflict_ids[i]=sorted(other for other,y in v if magnitude(y)!=magnitude(value))
    rows.sort(key=lambda x:(papers.index(x["paper"]),x["position"]))
    cardmap={r["id"]:r for r in rows}
    for row in rows:
        row.pop("conflicting_cards",None)
        if row["id"] in conflict_ids:
            row["conflicting_cards"]=conflict_ids[row["id"]]
            row["status"]="conflict"
            row.setdefault("reason","Multiple values at matching stated conditions. Verify scope and denominator.")
        links=[]
        for target in row.pop("links",[]):
            peer=cardmap.get(str(target))
            if peer is None or peer is row or peer["paper"]!=row["paper"]:
                a.issue(row["id"],"invalid_card_link",target)
            else:
                links.append(str(target))
        row["links"]=links
    text=[]
    prev=None
    for row in rows:
        label=(row["paper"],tuple(row["path"]))
        if label!=prev:
            if not prev or label[0]!=prev[0]:
                text.append("# "+str(label[0]))
            text.append("## "+(" › ".join(label[1]) or "Front matter / unassigned"))
            prev=label
        refs=", ".join(x["id"] for x in row["anchors"])
        status=row.get('status','anchored')
        text.append(f"- **{row['field']} · {row['id']} · {status}** {row['text']} {row.get('conditions','')} [{refs}]")
        if row.get("reason"):
            text.append("  - "+row["reason"])
        if row.get("conflicting_cards"):
            text.append("  - Conflicting observations · "+", ".join(row["conflicting_cards"]))
        if row["links"]:
            text.append("  - Related cards · "+", ".join(row["links"]))
        for ev in row["anchors"]:
            trail=" › ".join(ev["path"])
            text.append(f"  - {ev['file']} {ev['loc']} {trail} · {norm(ev['quote'])}")
        a.changes.append({"id":row["id"],"operation":"anchor_and_classify","section":row["path"],"tags":row["tags"]})
    def state(x):
        return x.get("status","anchored")
    statuses={k:{field:[{"id":x["id"],"status":state(x)} for x in rows if x["paper"]==k and x["field"]==field]
                     for field in required} for k in papers}
    # Keep field completion separate from the presence of a verifiable assertion.
    matrix=[]
    for paper,fields in statuses.items():
        for field,items in fields.items():
            supported=[r["id"] for r in items if r["status"] in ("anchored","reported","supported","verified")]
            open_ids=[r["id"] for r in items if r["id"] not in supported]
            classification=("mixed" if open_ids else "evidenced") if supported else ("unresolved" if open_ids else "missing")
            matrix.append([paper,field,classification,",".join(supported),",".join(open_ids)])
    write_csv(a.out/"field_status.csv",["paper","field","state","evidenced_ids","unresolved_ids"],matrix)
    save(a.out/"notes.md","\n\n".join(text or ["No verified cards. Inspect audit.json."])+"\n")
    save(a.out/"cards.json",{"cards":rows,"aliases":p.get("aliases",{}),"coverage":{k:sorted(v) for k,v in coverage.items()},
                             "field_status":statuses,"withheld":withheld})
    def brief(x):
        return " · ".join(str(t) for t in (x["id"],state(x),x["text"],x.get("conditions"),x.get("reason"),
                       ", ".join(a["id"] for a in x["anchors"])) if t)
    write_csv(a.out/"comparison.csv",["paper"]+required,[[paper]+[" | ".join(brief(x) for x in rows if x["paper"]==paper and x["field"]==f)
                                                          for f in required] for paper in papers])
    write_csv(a.out/"evidence.csv",["paper","card","field","status","evidence","file","section","locator","start","end","quote"],
              [[x["paper"],x["id"],x["field"],state(x),r["id"],r["file"]," › ".join(r["path"]),json.dumps(r["loc"],ensure_ascii=False),
                r["start"],r["end"],r["quote"]] for x in rows for r in x["anchors"]])
    return a.done({"counts":{k:len(v) for k,v in coverage.items()},"sections_covered":sorted(seen_heads),
                   "field_states":dict(Counter(x[2] for x in matrix)),
                   "withheld":withheld},["notes.md","cards.json","comparison.csv","evidence.csv","field_status.csv"])


def query(path,term):
    data=load(path)
    terms={heading_key(term)}
    matched=[]
    for tag,aliases in data["aliases"].items():
        group=set(map(heading_key,aliases+[tag]))
        if terms & group:
            matched.append(group)
    if len(matched)==1:
        terms.update(matched[0])
    def contains(t,s):
        if not t:
            return False
        if t.isascii() and re.fullmatch(r"[\w.-]+",t):
            return bool(re.search(r"(?<![A-Za-z0-9_])"+re.escape(t)+r"(?![A-Za-z0-9_])",norm(s),
                                  0 if t.isupper() and len(t)<=6 else re.I))
        return key(t) in key(s)
    for card in data["cards"]:
        # Exclude JSON keys, SHA digests and other incidental metadata.
        fields=[card.get(k,"") for k in ("id","text","field","conditions","metric","unit","paper","reason","status")]
        fields+=card.get("tags",[])+card.get("path",[])+[r["quote"] for r in card["anchors"]]
        identifiers={str(r[k]) for r in card["anchors"] for k in ("source_id","paragraph_id","doi","id") if k in r}
        if term in identifiers or any(contains(t,s) for s in fields for t in terms):
            print(json.dumps(card,ensure_ascii=False))


if __name__=="__main__":
    if sys.argv[1:2]==["outline"]:
        w=Path(sys.argv[2])
        src=records(w)
        save(w/"outline.json",outline(Scope(src).enrich(src)))
    elif sys.argv[1:2]==["query"]:
        query(*sys.argv[2:])
    else:
        run(build)
