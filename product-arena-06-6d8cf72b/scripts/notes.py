"""Index paper sections and assemble queryable evidence cards."""
import re, sys, json
from collections import defaultdict
from pathlib import Path
from folio import *
from structure import structured, evidence, lookup, describe, number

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
    tree=structured(src,manual)
    structured_scopes={(node["file"],node.get("source_id")) for node in tree.values() if node["headings"]}
    for sid,node in tree.items():
        scope=(node["file"],node.get("source_id"))
        if scope not in structured_scopes:
            # A flat JSON array can contain ordinary inline or manual headings.
            # Restore the original sequence only within the same paper.
            old=loc[sid]
            for hid,title in zip(old["headings"],old["path"]):
                if tree.get(hid,{}).get("source_id")==node.get("source_id"):
                    node["headings"].append(hid)
                    node["path"].append(title)
        if sid in manual and isinstance(manual[sid],dict) and sid not in node["headings"]:
            node["path"].append(manual[sid].get("title",norm(src[sid]["text"])))
            node["headings"].append(sid)
        loc[sid]=node
    return loc

def build(a):
    p=a.p
    required=p.get("fields",FIELDS)
    outline_map=outline(a.src,p.get("headings"))
    papers=p.get("papers") or list(dict.fromkeys(r["file"] for r in a.src.values() if r["file"]!="case.json"))
    split=p.get("group_by_source_id",False)
    if split and not p.get("papers"):
        article_files={row["file"] for row in outline_map.values() if row.get("source_id")}
        papers=list(dict.fromkeys(row.get("source_id",row["file"]) for row in outline_map.values()
                       if row["file"]!="case.json" and (row.get("source_id") or row["file"] not in article_files)))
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
        for ev in pins:
            ev.update(outline_map[ev["id"]])
        expected=section.get("source_id",section["file"]) if split else section["file"]
        paper=x.get("paper",expected)
        if paper not in papers or paper!=expected:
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
        if section.get("source_id"):
            new["source_id"]=section["source_id"]
        scope={(ev["file"],ev.get("source_id")) for ev in pins}
        if len(scope)>1:
            new["status"]="uncertain"
            a.issue(ident,"check_cross_document_context",sorted(str(k) for k in scope),"review")
        rows.append(new)
        groups[(paper,new.get("source_id"),key(x.get("text","")),f,key(x.get("conditions","")))].append(ident)
        if x.get("metric") and x.get("value") is not None:
            if str(x["value"]) not in x.get("text",""):
                a.issue(ident,"value_not_in_note")
            facts[(paper,new.get("source_id"),norm(x["metric"]),norm(x.get("conditions","")),norm(x.get("unit","")))].append((ident,x["value"]))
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
    conflicts={}
    for k,v in facts.items():
        if len({number(x[1]) for x in v})>1:
            for ident,x in v:
                conflicts[ident]=sorted(other for other,y in v if number(y)!=number(x))
            a.issue(k,"conflicting_values",v,"review")
    rows.sort(key=lambda x:(papers.index(x["paper"]) if x["paper"] in papers else len(papers),x["position"]))
    byid={x["id"]:x for x in rows}
    for item in rows:
        if item["id"] in conflicts:
            item["conflicting_cards"]=conflicts[item["id"]]
            item.setdefault("status","conflict")
        if "links" in item:
            wanted=list(dict.fromkeys(str(k) for k in item["links"]))
            item["links"]=[k for k in wanted if k in byid and k!=item["id"] and
                           (item["paper"],item.get("source_id"))==(byid[k]["paper"],byid[k].get("source_id"))]
            if len(wanted)!=len(item["links"]):
                a.issue(item["id"],"check_related_cards",wanted,"review")
    text=[]
    prev=None
    for row in rows:
        label=(row["paper"],tuple(row["path"]),row.get("source_id"))
        if label!=prev:
            if not prev or label[0]!=prev[0]:
                text.append("# "+str(label[0]))
            name=label[2]+" · " if label[2] and label[2]!=label[0] else ""
            text.append("## "+name+(" › ".join(label[1]) or "Front matter / unassigned"))
            prev=label
        refs=", ".join(x["id"] for x in row["anchors"])
        text.append(f"- **{row['field']} · {row['id']}** {row['text']} {row.get('conditions','')} [{refs or row.get('status','')}]")
        for k in ("links","conflicting_cards"):
            if row.get(k):
                text.append("  - "+k+" · "+", ".join(row[k]))
        if row.get("status"):
            text.append("  - "+str(row["status"]))
        if row.get("reason"):
            text.append("  - "+row["reason"])
        for ev in row["anchors"]:
            text.append(f"  - {ev['file']} {ev['loc']} {' › '.join(ev['path'])} · {norm(ev['quote'])}")
        a.changes.append({"id":row["id"],"operation":"anchor_and_classify","section":row["path"],"tags":row["tags"]})
    save(a.out/"notes.md","\n\n".join(text)+"\n")
    save(a.out/"cards.json",{"cards":rows,"aliases":p.get("aliases",{}),"coverage":{k:sorted(v) for k,v in coverage.items()}})
    write_csv(a.out/"comparison.csv",["paper"]+required,[[paper]+[" | ".join(describe(x) for x in rows if x["paper"]==paper and x["field"]==f) for f in required] for paper in papers])
    evidence(a.out,rows)
    return a.done({"counts":{k:len(v) for k,v in coverage.items()},"sections_covered":sorted(seen_heads)},["notes.md","cards.json","comparison.csv","evidence.csv"])

def query(path,term,*args):
    parser=argparse.ArgumentParser()
    parser.add_argument("--source")
    parser.add_argument("--field")
    parser.add_argument("--related",action="store_true")
    options=parser.parse_args(args)
    for card in lookup(load(path),term,**vars(options)):
        print(json.dumps(card,ensure_ascii=False))

if __name__=="__main__":
    if sys.argv[1:2]==["outline"]:
        w=Path(sys.argv[2]);save(w/"outline.json",outline(records(w)))
    elif sys.argv[1:2]==["query"]:
        query(*sys.argv[2:])
    else:
        run(build)
