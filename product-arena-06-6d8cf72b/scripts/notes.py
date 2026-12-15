"""Index paper sections and assemble queryable evidence cards."""
import re, sys, json
from collections import defaultdict
from pathlib import Path
from folio import *

FIELDS="question data method result conclusion limitation".split()
HEADING=r"^(?:#{1,6}\s+.+|(?:\d+(?:\.\d+)*[.)、]?|[一二三四五六七八九十]+、)\s+\S.{0,95}|(?:abstract|introduction|background|related work|materials and methods|methods?|experiments?|datasets?|results?(?: and discussion)?|discussion|limitations?|conclusions?|references|appendix|摘要|引言|研究背景|方法|材料与方法|结果|讨论|结论|局限性|参考文献)\s*[:：]?)$"

def outline(src,manual=None):
    manual=manual or {}
    byfile=defaultdict(list)
    loc={}
    for sid,r in src.items():
        chain=byfile[r["file"]]
        first=r["text"].splitlines()[0].strip()
        if sid in manual or re.match(HEADING,first,re.I):
            spec=manual.get(sid,{})
            if spec is not False:
                default= len(first)-len(first.lstrip("#")) or (len(first.split()[0].rstrip(".)").split(".")) if first[:1].isdigit() else 1)
                depth=int(spec.get("depth",default))
                chain[:]=[c for c in chain if c["depth"]<depth]
                chain.append({"id":sid,"title":spec.get("title",first.lstrip("#").strip()),"depth":depth})
        loc[sid]={"file":r["file"],"path":[x["title"] for x in chain],"headings":[x["id"] for x in chain]}
    return loc

def build(a):
    p=a.p
    required=p.get("fields",FIELDS)
    outline_map=outline(a.src,p.get("headings"))
    papers=p.get("papers") or list(dict.fromkeys(r["file"] for r in a.src.values() if r["file"]!="case.json"))
    ids=set()
    rows=[]
    groups=defaultdict(list)
    facts=defaultdict(list)
    coverage=defaultdict(set)
    seen_heads=set()
    order={s:i for i,s in enumerate(a.src)}
    gloss={key(word):tag for tag,words in p.get("aliases",{}).items() for word in [tag]+words}
    for n,x in enumerate(p.get("cards",[]),1):
        ident=str(x.get("id",n))
        a.fields(ident,x,"field text")
        if ident in ids:
            a.issue(ident,"duplicate_id")
        ids.add(ident)
        f=x.get("field","")
        if f not in required+p.get("extra_fields",[]):
            a.issue(ident,"unknown_field",f)
        missing=x.get("status") in ("not_reported","unreadable","conflict","uncertain")
        pins=a.pins(ident,x.get("refs"),not missing or x.get("status")=="conflict")
        anchor=pins[0]["id"] if pins else None
        section=outline_map.get(anchor,{"file":x.get("paper"),"path":[],"headings":[]})
        paper=x.get("paper",section["file"])
        if paper not in papers or paper!=section["file"]:
            a.issue(ident,"wrong_paper",paper)
        if x.get("section") and x["section"] not in section["headings"]:
            a.issue(ident,"wrong_section",section)
        if missing:
            a.fields(ident,x,"reason paper")
            a.issue(ident,x["status"],x.get("reason"),"review")
        elif pins:
            a.numbers(ident,x["text"]+" "+x.get("conditions",""),pins)
            if f in ("result","method") and not x.get("conditions"):
                a.issue(ident,"check_conditions",None,"review")
            for anchor_record in pins:
                seen_heads.update(outline_map[anchor_record["id"]]["headings"])
        if pins or missing:
            coverage[paper].add(f)
        tags=list(dict.fromkeys(gloss.get(key(t),t) for t in x.get("tags",[])))
        new={**x,"id":ident,"paper":paper,"path":section["path"],"anchors":pins,"tags":tags,"position":order.get(anchor,10**9)}
        rows.append(new)
        groups[(paper,key(x.get("text","")),f)].append(ident)
        if x.get("metric") and x.get("value") is not None:
            if str(x["value"]) not in x.get("text",""):
                a.issue(ident,"value_not_in_note")
            facts[(paper,key(x["metric"]),key(x.get("conditions","")),key(x.get("unit","")))].append((ident,x["value"]))
    if not rows:
        a.issue("cards","no_cards")
    for paper in papers:
        for f in set(required)-coverage[paper]:
            a.issue(paper,"field_gap",f)
    for ref in p.get("required_sections",[]):
        if ref not in seen_heads:
            a.issue(ref,"section_gap")
    for members in groups.values():
        if len(members)>1:
            a.issue(members,"possible_duplicate",None,"review")
    for k,v in facts.items():
        if len({str(x[1]) for x in v})>1:
            a.issue(k,"conflicting_values",v,"review")
    rows.sort(key=lambda x:x["position"])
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
        text.append(f"- **{row['field']} · {row['id']}** {row['text']} {row.get('conditions','')} [{refs or row.get('status','')}]")
        if row.get("reason"):
            text.append("  - "+row["reason"])
        for ev in row["anchors"]:
            text.append(f"  - {ev['file']} {ev['loc']} · {norm(ev['quote'])}")
        a.changes.append({"id":row["id"],"operation":"anchor_and_classify","section":row["path"],"tags":row["tags"]})
    save(a.out/"notes.md","\n\n".join(text)+"\n")
    save(a.out/"cards.json",{"cards":rows,"aliases":p.get("aliases",{}),"coverage":{k:sorted(v) for k,v in coverage.items()}})
    write_csv(a.out/"comparison.csv",["paper"]+required,[[paper]+[" | ".join(f"{x['id']} {x['text']}" for x in rows if x["paper"]==paper and x["field"]==f) for f in required] for paper in papers])
    return a.done({"counts":{k:len(v) for k,v in coverage.items()},"sections_covered":sorted(seen_heads)},["notes.md","cards.json","comparison.csv"])

def query(path,term):
    data=load(path)
    terms={key(term)}
    for tag,aliases in data["aliases"].items():
        group=set(map(key,aliases+[tag]))
        if terms & group:
            terms.update(group)
    for card in data["cards"]:
        if any(t in key(json.dumps(card,ensure_ascii=False)) for t in terms):
            print(json.dumps(card,ensure_ascii=False))

if __name__=="__main__":
    if sys.argv[1:2]==["outline"]:
        w=Path(sys.argv[2]);save(w/"outline.json",outline(records(w)))
    elif sys.argv[1:2]==["query"]:
        query(*sys.argv[2:])
    else:
        run(build)
