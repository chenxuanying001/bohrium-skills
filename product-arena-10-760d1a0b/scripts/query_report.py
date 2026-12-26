"""Human-readable evidence groups for requested questions and diagnostic walks."""
import html, json, re
from folio import key, norm

def text(v):
    if isinstance(v,(dict,list)):
        v=json.dumps(v,ensure_ascii=False)
    return re.sub(r'([\\*_\[\]|\x60])',r'\\\1',html.escape(" ".join(str(v).split()),quote=False))

def signature(e):
    return (e["source"],e["relation"],e["target"],key(e["condition"]),
            key(e.get("metric","")),norm(e.get("unit","")),key(e.get("population","")),
            key(e.get("time","")),key(e.get("comparator","")))

def render(graph, answers, language=""):
    nodes={n["id"]:n for n in graph["nodes"]}
    by_tuple={}
    for e in graph["edges"]:
        by_tuple.setdefault(signature(e),[]).append(e)
    def label(n):
        v=nodes.get(n,{})
        return text(v.get("label",n))+" ("+text(n)+")"
    chinese=str(language).lower().startswith(("zh","cn","中文")) if language else bool(
        re.search("[\u4e00-\u9fff]",json.dumps([x["query"] for x in answers],ensure_ascii=False)))
    def tr(zh,en):return zh if chinese else en
    signs={"positive":tr("肯定","positive"),"negative":tr("否定","negative"),
           "null":tr("未观察到效应（按原文核实）","null result"),"uncertain":tr("不确定","uncertain")}
    kinds={"direct":tr("直接证据","direct"),"secondary":tr("二手证据","secondary"),
           "hypothesis":tr("假设","hypothesis"),"inference":tr("推断","inference")}
    def origin(e):
        return text("、".join(e.get("source_ids",[])) or ", ".join(sorted(set(x["file"] for x in e["anchors"]))))
    def brief(e):
        return origin(e)+" · "+text(e["relation"])+" · "+signs.get(e["polarity"],text(e["polarity"]))
    lines=["# "+tr("查询结果与原文证据","Query results and source evidence"),""]
    for number,item in enumerate(answers,1):
        q=item["query"] if isinstance(item["query"],dict) else {}
        result=item["result"]
        supplied=q.get("purpose")!="supplementary_graph_check"
        heading=tr("问题","Question") if supplied else tr("补充检查","Additional check")
        question=q.get("question") or q.get("text") or q.get("description") or q.get("id") or ""
        lines.extend([f"## {heading} {number}　{text(question)}",""])
        filters={k:v for k,v in q.items() if k not in ("question","text","description","id","purpose")}
        if filters:
            parts=[text(k)+"="+text(v) for k,v in filters.items()]
            lines.extend([tr("查询条件　","Filters　")+" · ".join(parts),""])
        state=result["state"]
        if state=="ambiguous_or_unknown":
            options=result.get("options",[])
            if options:
                lines.append(tr("名称不唯一，请按编号区分。","Ambiguous name. Choose an ID."))
                for k in options:
                    lines.append("- "+label(k)+" · "+text(nodes[k].get("source_ids",[])))
            else:lines.append(tr("没有找到可确认的实体。","No identified entity matches."))
        elif state=="unsupported_query":
            lines.append(tr("无法执行该查询。","Cannot evaluate the query. ")+text(result.get("unknown_filters") or result.get("detail","")))
        elif state=="no_supported_path":
            lines.append(tr("给定材料和筛选范围内未找到支持，不能据此断言关系不存在。","No support in the selected evidence. This does not establish absence."))
        elif state=="truncated":
            lines.append(tr("查询达到上限，仅列部分结果。","Traversal limit reached. These results are incomplete."))
        paths=result.get("paths",[])
        unique={e["id"]:e for e in result.get("edges",[])}
        if paths:
            lines.append(tr("路径只表示连接，逐条查看方向、条件与证据。","Paths indicate connectivity only. Check each direction, condition and evidence group."))
            lines.append("")
            for pos,walk in enumerate(paths,1):
                trail=label(walk["path"][0])
                for step,edge in enumerate(walk["edges"]):
                    unique[edge["id"]]=edge
                    arrow=" → " if edge["source"]==walk["path"][step] else " ← "
                    trail+=arrow+label(walk["path"][step+1])
                detail=" / ".join(brief(e) for e in walk["edges"])
                if walk.get("cross_source_only"):
                    detail+=tr("。跨篇连接，不能将各步的读数或条件归给同一篇论文。",
                               ". Cross-paper path. Do not combine the measurements or conditions into a single study.")
                lines.append(f"{pos}. {trail}　({detail})")
        if unique:
            if paths:lines.append("")
            joined={}
            for e in unique.values():
                joined.setdefault(signature(e),set()).add(e["polarity"])
            if any(len(values)>1 for values in joined.values()):
                lines.append(tr("同一关系在相同条件下存在不同结论，请对照各自的来源和方向。","The records disagree under the same conditions. Compare their sources and directions."))
            elif len(unique)==1:
                edge=next(iter(unique.values()))
                lines.append(tr("对应记录　","Record　")+brief(edge))
            else:
                lines.append(tr(f"检得 {len(unique)} 条不同的关系记录。",f"Distinct relation records retrieved: {len(unique)}."))
        lines.append("")
        for edge in unique.values():
            sign=signs.get(edge["polarity"],edge["polarity"])
            scope=edge.get("selection",{})
            lines.extend([f"### {text(sign)} · {label(edge['source'])} → {text(edge['relation'])} → {label(edge['target'])}",""])
            conditions=[tr("条件　","Condition　")+text(edge["condition"])]
            for name in ("metric","value","unit","population","time","comparator"):
                if edge.get(name) not in (None,""):conditions.append(name+"="+text(edge[name]))
            lines.append(" · ".join(conditions))
            lines.append("")
            if scope.get("context"):
                lines.extend([tr("命中段落需结合下方上下文阅读，未独立确认其支持强度。","Read the matched passages with the context below. A hit alone has not been verified."),""])
            lines.extend([tr("整组证据　","Group support　")+kinds.get(edge["support"],text(edge["support"]))+" · "+text(edge["basis"]),""])
            for n,p in enumerate(edge["anchors"]):
                role=(tr("命中","Hit") if n in scope["matched"] else tr("上下文","Context")) if scope else tr("原文","Evidence")
                loc=" / ".join(text(p[k]) for k in ("source_id","paragraph_id","id","file") if p.get(k))
                lines.append(f"- **{role}**　{loc}　“{text(p['quote'])}”")
            other=[v for v in by_tuple[signature(edge)] if v["polarity"]!=edge["polarity"] and v["id"] not in unique]
            if other:
                lines.append("")
                lines.append(tr("同条件下还有不同结论。以下为全图中的对照记录，单独核查。","Different conclusions under the same conditions. Review these full-graph records separately."))
                for v in other:
                    lines.append("- "+text(signs.get(v["polarity"],v["polarity"]))+" · "+origin(v)+" · "+", ".join(text(p.get("paragraph_id",p["id"])) for p in v["anchors"])+" · "+text(v["id"]))
            lines.extend(["",tr("关系编号　","Edge ID　")+text(edge["id"]),""])
    return "\n".join(lines).rstrip()+"\n"
