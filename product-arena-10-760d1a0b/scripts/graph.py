"""Typed, directed, evidence-linked multigraph with conservative alias handling."""
import json,re,sys
from collections import defaultdict,deque
from pathlib import Path
from xml.etree import ElementTree as ET
from folio import *

def canon(s):
    return re.sub(r"\s+"," ",str(s).strip()).casefold()

def inspect_query(graph,q):
    nodes={n["id"]:n for n in graph["nodes"]}
    edges=graph["edges"]
    start=q.get("start")
    end=q.get("end")
    def resolve(name):
        if name in nodes:
            return [name]
        return [i for i,n in nodes.items() if canon(name) in {canon(v) for v in [n["label"]]+n.get("aliases",[])}]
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
    chosen=[e for e in edges if all(e.get(k)==q[k] for k in ("relation","polarity","condition","support") if k in q)
            and ("file" not in q or any(p["file"]==q["file"] for p in e["anchors"]))]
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
            if limit<0:
                break
            nxt=e["source" if q.get("incoming") else "target"]
            if nxt in path:
                continue
            path2,via2=path+[nxt],via+[e]
            if end is None or nxt==end:
                results.append({"path":path2,"edges":via2})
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
    nodes,edges,aliases={},[],defaultdict(set)
    rules=p.get("relations",{})
    if not rules:
        a.issue("schema","missing_relation_schema")
    for node in p.get("nodes",[]):
        i=node["id"]
        start=len(a.issues)
        a.fields(i,node,"id label type")
        if i in nodes or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*",str(i)):
            a.issue(i,"duplicate_or_invalid_id")
        pins=a.pins(i,node.get("refs"))
        names=[node["label"]]+node.get("aliases",[])
        if len(names)>1 and not node.get("merge_basis"):
            a.issue(i,"merge_needs_evidence")
        for name in names:
            if not any(name in hit["quote"] for hit in pins):
                a.issue(i,"unattested_name",name)
        if any(e["level"]=="error" for e in a.issues[start:]):
            continue
        copy={**node,"anchors":pins}
        nodes[i]=copy
        for word in names:
            aliases[canon(word)].add(i)
        if len(names)>1:
            a.changes.append({"id":i,"operation":"linked_aliases","names":names,"reason":node["merge_basis"],"refs":[x["id"] for x in pins]})
    for term,ids in aliases.items():
        if len(ids)>1:
            a.issue(term,"ambiguous_alias_kept_separate",sorted(ids),"review")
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
        if not source or not target:
            a.issue(name,"dangling_endpoint")
        elif not relation:
            a.issue(name,"unknown_relation")
        else:
            for node,k in ((source,"from"),(target,"to")):
                if relation.get(k) not in ("*",node["type"]) and node["type"] not in (relation[k] if isinstance(relation.get(k),list) else []):
                    a.issue(name,"direction_or_type_mismatch",k)
                mentions=[node["label"]]+node.get("aliases",[])
                if not any(m in e["quote"] for m in mentions for e in pins):
                    a.issue(name,"missing_mention",node["id"])
            if l==r and not relation.get("reflexive"):
                a.issue(name,"unexplained_self_loop")
        if edge.get("support") not in ("direct","secondary","inference","hypothesis"):
            a.issue(name,"unknown_support")
        if edge.get("polarity") not in ("positive","negative","null","uncertain"):
            a.issue(name,"unknown_polarity")
        if len({s["file"] for s in pins})>1 and edge.get("support")=="direct":
            a.issue(name,"separate_direct_sources")
        a.numbers(name,str(edge.get("value",""))+" "+str(edge.get("condition","")),pins)
        if any(e["level"]=="error" for e in a.issues[start:]):
            continue
        base=(l,rel,r,key(edge["condition"]))
        sign[base].add(edge["polarity"])
        content=[*base,edge["polarity"],edge["support"],edge.get("value"),edge.get("unit"),edge.get("metric"),pins[0]["source_sha256"]]
        eid="e"+sha(json.dumps(content,ensure_ascii=False,sort_keys=True))[:24]
        if eid in dedup:
            for ref in pins:
                if ref not in dedup[eid]["anchors"]:
                    dedup[eid]["anchors"].append(ref)
            a.changes.append({"operation":"combined_repeated_observation","record":name,"into":eid})
            continue
        obj={**edge,"id":eid,"anchors":pins,"local_id":name}
        dedup[eid]=obj
        edges.append(obj)
    conflicts=[{"tuple":list(k),"signs":sorted(v)} for k,v in sign.items() if len(v)>1]
    if conflicts:
        a.issue("graph","conflict_retained",conflicts,"review")
    if not nodes or not edges:
        a.issue("graph","empty_graph")
    g={"nodes":list(nodes.values()),"edges":edges,"relations":rules,"conflicts":conflicts,"aliases":{k:sorted(v) for k,v in aliases.items()}}
    if len(p.get("queries",[]))<p.get("min_queries",3):
        a.issue("queries","insufficient_queries")
    answers=[]
    for n,q in enumerate(p.get("queries",[])):
        ans=inspect_query(g,q)
        if ans["state"] in ("ambiguous_or_unknown","truncated","no_supported_path"):
            a.issue(n,"query_"+ans["state"],q,"review")
        answers.append({"query":q,"result":ans})
    save(a.out/"graph.json",g)
    save(a.out/"queries.json",answers)
    save(a.out/"graph.graphml",graphml(g))
    write_csv(a.out/"nodes.csv",["id","type","label","aliases","references"],[[n["id"],n["type"],n["label"]," | ".join(n.get("aliases",[])),",".join(s["id"] for s in n["anchors"])] for n in nodes.values()])
    write_csv(a.out/"edges.csv",["source","relation","target","condition","polarity","support","references","id"],[[e[x] for x in ("source","relation","target","condition","polarity","support")]+[",".join(s["id"] for s in e["anchors"]),e["id"]] for e in edges])
    a.changes.append({"operation":"assemble_graph","nodes":len(nodes),"edges":len(edges),"rules":rules})
    return a.done({"nodes":len(nodes),"edges":len(edges),"queries":len(answers),"conflicts":conflicts},["graph.json","graph.graphml","nodes.csv","edges.csv","queries.json"])

if __name__=="__main__":
    if sys.argv[1:2]==["query"]:
        print(json.dumps(inspect_query(load(sys.argv[2]),load(sys.argv[3])),ensure_ascii=False,indent=2))
    else:
        run(build)
