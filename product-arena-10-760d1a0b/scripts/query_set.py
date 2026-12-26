"""Execute reproducible, evidence-bounded diagnostic queries alongside user questions."""
import json
from folio import write_csv


def complete_queries(a,g,queries,options):
    """Keep every supplied question. Generate only explicitly labelled additional questions."""
    if not isinstance(queries,list):
        a.issue("queries","invalid_query_list")
        queries=[]
    def key(q):
        return json.dumps({k:v for k,v in q.items() if k in options},sort_keys=True,ensure_ascii=False)
    active=list(queries)
    seen={key(q) for q in queries if isinstance(q,dict)}
    if len(seen)>=3 or not g["edges"] or a.p.get("suggest_queries",True) is False:
        return active
    nodes={n["id"]:n for n in g["nodes"]}
    edges=sorted(g["edges"],key=lambda e:(e["support"]!="direct",e["id"]))
    rank={i:0 for i in nodes}
    for edge in edges:
        rank[edge["source"]]+=1
        rank[edge["target"]]+=1
    first=min(edges,key=lambda e:(e["support"]!="direct",-rank[e["source"]]-rank[e["target"]],e["id"]))
    left,right=first["source"],first["target"]
    proposed=[
        {"start":left,"depth":1,"question":f"What outgoing observations are anchored to {nodes[left]['label']}?"},
        {"end":right,"relation":first["relation"],"question":f"Which observations link to {nodes[right]['label']} via {first['relation']}?"}]
    sources=sorted({s for row in edges for s in row["source_ids"]})
    if len(sources)>1:
        # Use a source represented in the result rather than selecting a file path.
        proposed.insert(0,{"source_id":sources[0],"question":f"Which observations are recorded by source {sources[0]}?"})
    proposed.extend([
        {"support":first["support"],"question":f"Which observations use {first['support']} support and under what conditions?"},
        {"start":left,"depth":2,"question":f"Which one- or two-edge paths start at {nodes[left]['label']}?"},
        {"start":right,"incoming":True,"question":f"Which incoming edges end at {nodes[right]['label']}?"}])
    generated=[]
    for q in proposed:
        if len(seen)>=3:
            break
        if key(q) in seen:
            continue
        seen.add(key(q))
        generated.append(len(active)+1)
        active.append({**q,"purpose":"supplementary_graph_check"})
    if generated:
        a.changes.append({"operation":"add_supplementary_queries","query_numbers":generated})
        a.issue("queries","supplementary_questions",{"added":generated,
              "action":"Check the original questions explicitly. Supplemental checks cannot replace them."},"review")
    return active


def answer_review(a,answers):
    records=[]
    for i,answer in enumerate(answers,1):
        q=answer["query"] if isinstance(answer["query"],dict) else {}
        result=answer["result"]
        touched=list(result.get("edges",[]))
        visits={}
        for n,path in enumerate(result.get("paths",[]),1):
            for hop,edge in enumerate(path["edges"],1):
                touched.append(edge)
                visits.setdefault(edge["id"],[]).append({"path":n,"hop":hop,
                    "from":path["path"][hop-1],"to":path["path"][hop]})
        unique={e["id"]:e for e in touched}
        for e in list(unique.values()) or [None]:
            scope=(e or {}).get("selection",{})
            def parts(role):
                return " | ".join(e["anchors"][j]["id"] for j in scope.get(role,[]))
            records.append([i,q.get("question",q.get("text","")),q.get("purpose","requested"),result["state"],
                e["id"] if e else "",e["source"] if e else "",e["relation"] if e else "",e["target"] if e else "",
                e["condition"] if e else "",e["polarity"] if e else "",e["support"] if e else "",
                " | ".join(p["id"] for p in e["anchors"]) if e else "",
                " | ".join(result.get("options",[])),
                json.dumps({k:v for k,v in q.items() if k not in ("question","text","purpose")},ensure_ascii=False,sort_keys=True),
                " | ".join(sorted(set(e.get("source_ids",[])))) if e else "",
                " | ".join(sorted({x["paragraph_id"] for x in e["anchors"] if x.get("paragraph_id")})) if e else "",
                parts("matched"),parts("context"),scope.get("standalone_support",""),
                json.dumps(visits.get(e["id"],[]),ensure_ascii=False) if e else ""])
    write_csv(a.out/"query_review.csv",["query","question","purpose","state","edge_id","source","relation","target",
              "condition","polarity","support","evidence_ids","options","query_json","source_ids","paragraph_ids",
              "matched_ids","context_ids","standalone_support","walks_json"],records)
