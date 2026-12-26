"""Typed, directed, evidence-linked multigraph with conservative alias handling."""
import json,re,sys
from collections import defaultdict,deque
from pathlib import Path
from xml.etree import ElementTree as ET
from folio import *
from locators import bind
from query_set import complete_queries, answer_review
from evidence_scope import Scope, identity, mentions, paired_measure

def catalog(work):
    """List primary paragraph selectors before adjudicating node identities."""
    rows=records(work)
    prepared=Scope(rows).enrich(rows)
    selectors=[]
    by_paper=defaultdict(set)
    for row in prepared.values():
        if row.get("source_id") and row.get("paragraph_id"):
            pointer=row["loc"].get("pointer","")
            if pointer.rsplit("/",1)[-1].lower() not in ("text","p","content","paragraph","paragraph_text","body","plain_text","sentence"):
                continue
            by_paper[row["source_id"]].add(row["paragraph_id"])
            selectors.append({k:row[k] for k in ("id","file","source_id","paragraph_id","doi","loc","text") if k in row})
    save(work/"paragraphs.jsonl","".join(json.dumps(x,ensure_ascii=False)+"\n" for x in selectors))
    print(json.dumps({"paragraphs_found":len(selectors),"unique_by_source":{k:len(v) for k,v in by_paper.items()},
                      "note":"Candidate text fields only. Check against the manifest, originals and map.tsv."},ensure_ascii=False))

def located(pin):
    return {k:pin[k] for k in ("source_id","paragraph_id","doi","file","id","loc","quote","start","end") if k in pin}

def selector_ids(pins):
    return sorted({p["source_id"] for p in pins if p.get("source_id")})

def validate_pins(a, row, label, pins, strict):
    if strict and not pins:
        a.issue(label,"no_paragraph_evidence")
    for pin in pins:
        if strict and (not pin.get("source_id") or not pin.get("paragraph_id")):
            a.issue(label,"missing_paper_or_paragraph",pin["id"])
        if strict and len(pin["quote"])>400:
            a.issue(label,"shorten_quote",pin["id"],"review")
        if row.get("source_id") and pin.get("source_id")!=str(row["source_id"]):
            a.issue(label,"source_id_mismatch",pin["id"])
        if row.get("paragraph_id") and pin.get("paragraph_id")!=str(row["paragraph_id"]):
            a.issue(label,"paragraph_id_mismatch",pin["id"])
    return selector_ids(pins)

FILTERS=("relation","polarity","condition","support","metric","unit","population","time")
OPTIONS=(*FILTERS,"start","end","depth","incoming","file","source_id","paragraph_id")
def selected_edge(e,q):
    if not all(e.get(k)==q[k] for k in FILTERS if k in q):
        return False
    # Source and paragraph must match the same anchor.
    return any(all(p.get(k)==q[k] for k in ("file","source_id","paragraph_id") if k in q)
               for p in e["anchors"])

def evidence_selection(edge,selectors):
    """A query can locate a paragraph without proving the relation in isolation."""
    pins=edge["anchors"]
    hit=[i for i,p in enumerate(pins) if all(p.get(k)==v for k,v in selectors.items())]
    positions=set(hit)
    rest=[i for i in range(len(pins)) if i not in positions]
    return {**edge,"selection":{"matched":hit,"context":rest,
            "support_scope":"entire_edge","standalone_support":"not_assessed" if rest else "all_anchors_returned"}}


def inspect_query(graph,q):
    if not isinstance(q,dict) or not any(k in q for k in OPTIONS if k not in ("depth","incoming")):
        return {"state":"unsupported_query","detail":"Provide an endpoint or evidence filter."}
    unknown=sorted(set(q)-set((*OPTIONS,"id","question","description","label","text","name","purpose")))
    if unknown:
        return {"state":"unsupported_query","unknown_filters":unknown}
    try:
        depth=int(q.get("depth",1))
        if depth<1 or depth>5 or isinstance(q.get("depth"),(bool,float)):
            raise ValueError
    except (ValueError,TypeError):
        return {"state":"unsupported_query","detail":"depth 1..5"}
    if "incoming" in q and not isinstance(q["incoming"],bool):
        return {"state":"unsupported_query","detail":"incoming must be boolean"}
    for field in ("start","end"):
        if field in q and (not isinstance(q[field],str) or not q[field].strip()):
            return {"state":"unsupported_query","detail":"Use an entity ID, name or alias for "+field}
    ans=paths(graph,q)
    hits=ans.get("edges",[])+[e for path in ans.get("paths",[]) for e in path["edges"]]
    endpoint_ids={e[k] for e in hits for k in ("source","target")}
    if hits:
        ans["nodes"]=[{k:n[k] for k in ("id","label","type","aliases","source_ids") if k in n}
                      for n in graph["nodes"] if n["id"] in endpoint_ids]
        ans["evidence_sources"]=selector_ids([p for e in hits for p in e["anchors"]])
        scoped={e["id"]:e for e in hits if e.get("selection")}
        if scoped:
            ans["matched_sources"]=selector_ids([e["anchors"][i] for e in scoped.values()
                                                  for i in e["selection"]["matched"]])
            ans["context_required"]=sorted(k for k,e in scoped.items() if e["selection"]["context"])
            if ans["context_required"]:
                ans["evidence_note"]="Read all anchors for these edges. Support is not established by the selected excerpts alone."
    elif ans["state"]=="filtered":
        ans["state"]="no_supported_path"
    return ans

def canon(s):
    return re.sub(r"\s+"," ",str(s).strip()).casefold()

def paths(graph,q):
    nodes={n["id"]:n for n in graph["nodes"]}
    edges=graph["edges"]
    start=q.get("start")
    end=q.get("end")
    def resolve(name):
        if name in nodes:
            return [name]
        candidates=[i for i,n in nodes.items() if canon(name) in {canon(v) for v in [n["label"]]+n.get("aliases",[])}]
        if len(candidates)>1 and "source_id" in q:
            candidates=[i for i in candidates if q["source_id"] in nodes[i].get("source_ids",[])]
        return candidates
    if start is not None:
        options=resolve(start)
        if len(options)!=1:
            return {"state":"ambiguous_or_unknown","options":options}
        start=options[0]
    if end is not None:
        options=resolve(end)
        if len(options)!=1:
            return {"state":"ambiguous_or_unknown","options":options}
        end=options[0]
    chosen=sorted((e for e in edges if selected_edge(e,q)),key=lambda e:e["id"])
    selectors={k:q[k] for k in ("source_id","paragraph_id","file") if k in q}
    if selectors:
        chosen=[evidence_selection(e,selectors) for e in chosen]
    if start is None:
        return {"state":"filtered","edges":[e for e in chosen if not end or e["target"]==end]}
    adj=defaultdict(list)
    for e in chosen:
        adj[e["target" if q.get("incoming") else "source"]].append(e)
    queue=deque([([start],[])])
    results=[]
    depth=max(1,min(5,int(q.get("depth",1))))
    limit=2000
    while queue and len(results)<100 and limit>0:
        path,via=queue.popleft()
        for e in adj[path[-1]]:
            limit-=1
            if limit<0 or len(results)>=100:
                limit=-1
                break
            nxt=e["source" if q.get("incoming") else "target"]
            if nxt in path:
                continue
            path2,via2=path+[nxt],via+[e]
            if end is None or nxt==end:
                row={"path":path2,"edges":via2}
                sources=[set(edge.get("source_ids",[])) for edge in via2]
                if len(via2)>1 and all(sources) and not set.intersection(*sources):
                    row["cross_source_only"]=True
                results.append(row)
            if len(via2)<depth and nxt!=end:
                queue.append((path2,via2))
    return {"state":"truncated" if queue or limit<0 else ("found" if results else "no_supported_path"),"paths":results,
            "interpretation":"Paths report connectivity only. Direction, conditions and sign are edge-specific."}

def graphml(g):
    root=ET.Element("graphml",xmlns="http://graphml.graphdrawing.org/xmlns")
    ET.SubElement(root,"key",id="item",**{"for":"all","attr.name":"record","attr.type":"string"})
    main=ET.SubElement(root,"graph",id="G",edgedefault="directed")
    for kind in ("node","edge"):
        for row in g[kind+"s"]:
            attrs={f:row[f] for f in (["id"] if kind=="node" else ["id","source","target"])}
            el=ET.SubElement(main,kind,**attrs)
            ET.SubElement(el,"data",key="item").text=json.dumps(row,ensure_ascii=False)
    return ET.tostring(root,encoding="unicode")

def build(a):
    p=a.p
    scope=Scope(a.src)
    a.src=scope.enrich(a.src)
    bind(a,p.get("nodes",[])+p.get("edges",[]))
    required={str(x) for x in p.get("required_sources",[])}
    corpus_ids={v for values in scope.articles.values() for v in values}
    strict=p.get("require_paragraph_ids",False) or bool(required)
    if not required and len(corpus_ids)>1:
        a.issue("scope","confirm_paper_set",sorted(corpus_ids),"review")
    decisions=[]
    nodes,edges,aliases={},[],defaultdict(set)
    rules=p.get("relations",{})
    if not rules:
        a.issue("schema","missing_relation_schema")
    for node in p.get("nodes",[]):
        i=node.get("id","")
        start=len(a.issues)
        a.fields(i,node,"id label type")
        if i in nodes or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*",str(i)):
            a.issue(i,"duplicate_or_invalid_id")
        pins=a.pins(i,node.get("refs"))
        paper_ids=validate_pins(a,node,i,pins,strict)
        names=[node.get("label","")]+node.get("aliases",[])
        if not all(isinstance(v,str) and v.strip() for v in names):
            a.issue(i,"empty_or_invalid_label")
            continue
        if len(paper_ids)>1 and not norm(node.get("merge_basis") or ""):
            a.issue(i,"cross_paper_merge_needs_basis",paper_ids)
        if len(paper_ids)>1 and node.get("scope")=="instance":
            a.issue(i,"verify_instance_identity",paper_ids,"review")
        for hit in pins:
            if not any(mentions(name,hit["quote"]) for name in names):
                a.issue(i,"check_node_reference",hit["id"],"review")
        if len(names)>1 and not node.get("merge_basis"):
            a.issue(i,"merge_needs_evidence")
        for name in names:
            if not any(mentions(name,hit["quote"]) for hit in pins):
                a.issue(i,"unattested_name",name)
        if any(e["level"]=="error" for e in a.issues[start:]):
            continue
        copy={**node,"anchors":pins,"source_ids":paper_ids}
        if len(paper_ids)>1:
            decisions.append({"decision":"merged","node":i,"source_ids":paper_ids,"scope":node.get("scope","unspecified"),
                              "basis":node["merge_basis"],"evidence":[located(pin) for pin in pins]})
        nodes[i]=copy
        for word in names:
            aliases[canon(word)].add(i)
        if len(names)>1:
            a.changes.append({"id":i,"operation":"linked_aliases","names":names,"reason":node["merge_basis"],"refs":[x["id"] for x in pins]})
    for term,ids in aliases.items():
        if len(ids)>1:
            a.issue(term,"ambiguous_alias_kept_separate",sorted(ids),"review")
            decisions.append({"decision":"kept_separate","shared_label":term,"nodes":sorted(ids),
                              "reason":"Ambiguous label alone cannot establish identity."})
    for item in p.get("separations",[]):
        pair=item.get("nodes",[])
        if len(pair)!=2 or pair[0]==pair[1] or not all(i in nodes for i in pair) or not item.get("reason"):
            a.issue("separations","invalid_separation",item)
            continue
        decisions.append({"decision":"kept_separate","nodes":pair,"reason":item["reason"],
                          "evidence":{i:[located(q) for q in nodes[i]["anchors"]] for i in pair}})
    dedup={}
    sign=defaultdict(set)
    for ix,edge in enumerate(p.get("edges",[]),1):
        name=edge.get("id","e"+str(ix))
        start=len(a.issues)
        a.fields(name,edge,"source target relation condition support polarity basis")
        l,r,rel=edge.get("source"),edge.get("target"),edge.get("relation")
        source,target=nodes.get(l),nodes.get(r)
        relation=rules.get(rel)
        pins=a.pins(name,edge.get("refs"))
        paper_ids=validate_pins(a,edge,name,pins,strict)
        if len(paper_ids)>1 and edge.get("support")=="direct":
            a.issue(name,"cross_paper_direct_edge",paper_ids)
        if not source or not target:
            a.issue(name,"dangling_endpoint")
        elif not relation:
            a.issue(name,"unknown_relation")
        else:
            for node,k in ((source,"from"),(target,"to")):
                if relation.get(k) not in ("*",node["type"]) and node["type"] not in (relation[k] if isinstance(relation.get(k),list) else []):
                    a.issue(name,"direction_or_type_mismatch",k)
                terms=[node["label"]]+node.get("aliases",[])
                if (edge.get("support")=="direct" and node["source_ids"] and paper_ids
                        and not set(paper_ids)<=set(node["source_ids"])):
                    a.issue(name,"wrong_instance_for_paper",node["id"])
                if not any(mentions(m,e["quote"]) for m in terms for e in pins):
                    a.issue(name,"missing_mention",node["id"])
            if l==r and not relation.get("reflexive"):
                a.issue(name,"unexplained_self_loop")
        if edge.get("support") not in ("direct","secondary","inference","hypothesis"):
            a.issue(name,"unknown_support")
        if edge.get("polarity") not in ("positive","negative","null","uncertain"):
            a.issue(name,"unknown_polarity")
        if len({s["file"] for s in pins})>1 and len({identity(s) for s in pins})>1 and edge.get("support")=="direct":
            a.issue(name,"separate_direct_sources")
        paired_measure(a,name,edge,pins)
        a.numbers(name,str(edge.get("value",""))+" "+str(edge.get("condition","")),pins)
        if any(e["level"]=="error" for e in a.issues[start:]):
            continue
        base=(l,rel,r,key(edge["condition"]),key(edge.get("metric","")),norm(edge.get("unit","")),
              key(edge.get("population","")),key(edge.get("time","")),key(edge.get("comparator","")))
        sign[base].add(edge["polarity"])
        content=[*base,edge["polarity"],edge["support"],edge.get("value"),sorted({identity(s) for s in pins})]
        eid="e"+sha(json.dumps(content,ensure_ascii=False,sort_keys=True))[:24]
        if eid in dedup:
            for ref in pins:
                if ref not in dedup[eid]["anchors"]:
                    dedup[eid]["anchors"].append(ref)
            dedup[eid]["refs"]=[{k:ev[k] for k in ("id","quote","start")} for ev in dedup[eid]["anchors"]]
            a.changes.append({"operation":"combined_repeated_observation","record":name,"into":eid})
            continue
        obj={**edge,"id":eid,"anchors":pins,"local_id":name,"source_ids":paper_ids}
        dedup[eid]=obj
        edges.append(obj)
    conflicts=[{"tuple":list(k),"signs":sorted(v)} for k,v in sign.items() if len(v)>1]
    if conflicts:
        a.issue("graph","conflict_retained",conflicts,"review")
    if not nodes or not edges:
        a.issue("graph","empty_graph")
    g={"nodes":list(nodes.values()),"edges":edges,"relations":rules,"conflicts":conflicts,"aliases":{k:sorted(v) for k,v in aliases.items()}}
    all_ids=required|{s for row in list(nodes.values())+edges for s in row["source_ids"]}
    coverage={k:{"nodes":[n["id"] for n in nodes.values() if k in n["source_ids"]],
                 "edges":[e["id"] for e in edges if k in e["source_ids"]]} for k in sorted(all_ids)}
    for k in required:
        if not coverage[k]["nodes"] or not coverage[k]["edges"]:
            a.issue(k,"paper_scope_gap")
    g.update({"paper_coverage":coverage,"alignment_decisions":decisions})
    queries=complete_queries(a,g,p.get("queries",[]),OPTIONS)
    query_keys={json.dumps({k:v for k,v in q.items() if k in OPTIONS},sort_keys=True,ensure_ascii=False)
                for q in queries if isinstance(q,dict)}
    if len(query_keys)<max(3,int(p.get("min_queries",3))):
        a.issue("queries","insufficient_queries")
    answers=[]
    for n,q in enumerate(queries):
        ans=inspect_query(g,q)
        if ans["state"]=="unsupported_query":
            a.issue(n,"invalid_query_filter",ans)
        if ans["state"] in ("ambiguous_or_unknown","truncated","no_supported_path"):
            a.issue(n,"query_"+ans["state"],q,"review")
        answers.append({"query":q,"result":ans})
    answer_review(a,answers)
    from query_report import render
    save(a.out/"query_answers.md",render(g,answers,p.get("language","")))
    save(a.out/"graph.json",g)
    save(a.out/"queries.json",answers)
    save(a.out/"graph.graphml",graphml(g))
    write_csv(a.out/"nodes.csv",["id","type","label","aliases","references"],[[n["id"],n["type"],n["label"]," | ".join(n.get("aliases",[])),",".join(s["id"] for s in n["anchors"])] for n in nodes.values()])
    write_csv(a.out/"edges.csv",["source","relation","target","condition","polarity","support","references","id"],[[e[x] for x in ("source","relation","target","condition","polarity","support")]+[",".join(s["id"] for s in e["anchors"]),e["id"]] for e in edges])
    write_csv(a.out/"evidence.csv",["kind","item_id","source_id","paragraph_id","file","pointer_or_location","quote","start","end"],
        [[kind,row["id"],r.get("source_id",""),r.get("paragraph_id",""),r["file"],json.dumps(r["loc"],ensure_ascii=False),r["quote"],r["start"],r["end"]]
         for kind,items in (("node",nodes.values()),("edge",edges)) for row in items for r in row["anchors"]])
    a.changes.extend(decisions)
    a.changes.append({"operation":"assemble_graph","nodes":len(nodes),"edges":len(edges),"rules":rules})
    return a.done({"nodes":len(nodes),"edges":len(edges),"queries":len(answers),"conflicts":conflicts},["graph.json","graph.graphml","nodes.csv","edges.csv","queries.json","evidence.csv","query_review.csv","query_answers.md"])

if __name__=="__main__":
    if sys.argv[1:2]==["catalog"]:
        catalog(Path(sys.argv[2]))
    elif sys.argv[1:2]==["query"]:
        print(json.dumps(inspect_query(load(sys.argv[2]),load(sys.argv[3])),ensure_ascii=False,indent=2))
    else:
        run(build)
