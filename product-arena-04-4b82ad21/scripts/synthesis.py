"""Create an editable route comparison from locally selected evidence."""
from folio import save, write_csv, norm, key
import re
from decimal import Decimal


def comparable(value):
    """Normalize decimal notation and spacing only, preserving unit case and scale."""
    match=re.fullmatch(r"([-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d{1,4})?)\s*([A-Za-zμµ%]+)?",value)
    return (Decimal(match[1]),match[2]) if match else value


def tidy(s):
    return norm(s or "").rstrip(" .。；;")


def catalogue(a,groups):
    """Copy explicitly identified catalogue entries, keeping all identifiers for review."""
    works=a.p.setdefault("works",[])
    names={w["id"] for w in works}
    for group in groups:
        for row in group.get("studies",[]):
            ref=row.get("catalog")
            if not ref:
                continue
            work=row.setdefault("work","W"+str(len(works)+1))
            if work in names:
                continue
            if isinstance(ref,dict) and "id" not in ref:
                meta={}
                anchors=[]
                for field,source in ref.items():
                    value=a.pins(work,source)
                    if len(value)==1 and field in ("author","title","venue","year","doi"):
                        meta[field]=value[0]["quote"].strip()
                        anchors.append(source)
            else:
                value=a.pins(work,ref)
                cells=[x.strip() for x in value[0]["quote"].split("|")] if len(value)==1 else []
                if len(cells) not in (4,5) or not re.fullmatch(r"\d{4}[a-z]?",cells[3]):
                    a.issue(work,"catalog_needs_explicit_fields",ref)
                    continue
                meta=dict(zip(("author","title","venue","year","doi"),cells))
                anchors=[ref]
            works.append(dict(meta,id=work,refs=anchors))
            names.add(work)
            a.changes.append({"operation":"copy_metadata","work":work,"refs":anchors})

def prepare(a):
    p=a.p
    groups=p.get("comparisons",[])
    if not groups:
        return []
    english=str(p.get("language","zh")).lower().startswith("en")
    if "headings" not in p and not english:
        p["headings"]={"background":"研究问题","related":"相关工作","gap":"尚待回答的问题","contribution":"本文工作"}
    p.setdefault("join"," " if english else "")
    claims=p.setdefault("claims",[])
    catalogue(a,groups)
    by_id={w["id"]:w for w in p.get("works",[])}
    report=[]
    for gi,g in enumerate(groups,1):
        gid=str(g.get("id",f"set{gi}"))
        a.fields(gid,g,"axis question studies")
        rows=g.get("studies",[])
        if len(rows)<2:
            a.issue(gid,"comparison_needs_two_studies")
            continue
        setup=[r.get("conditions",{}) for r in rows]
        factors=list(dict.fromkeys(k for m in setup for k in m))
        if not factors:
            a.issue(gid,"no_comparison_conditions")
        axis=tidy(g.get("axis"))
        if axis not in factors:
            a.issue(gid,"axis_not_recorded",axis)
        matrix=[]
        buckets={"same":[],"different":[],"missing":[]}
        for k in factors:
            vals=[norm(s[k]) if s.get(k) is not None else "" for s in setup]
            unknown=any(key(v) in ("","na","n/a","?","unknown","未报告","未知","不详","未说明") for v in vals)
            status="missing" if unknown else ("same" if len({comparable(v) for v in vals})==1 else "different")
            buckets[status].append(k)
            matrix.append({"field":k,"values":vals,"status":status})
            if unknown:
                a.issue(gid,"factor_unreported",k,"review")
        listed=[]
        linked={}
        seen=set()
        frame=tidy(g.get("frame"))
        if frame and set(re.findall(r"\{([^{}]+)\}",frame))!=set(factors):
            a.issue(gid,"check_condition_slots",factors)
            frame=""
        for index,s in enumerate(rows,1):
            rid=f"{gid}-r{index}"
            a.fields(rid,s,"work route conditions limitation refs")
            if not frame and not s.get("sentence"):
                a.fields(rid,s,"finding")
            k=s.get("work","")
            if k in seen:
                a.issue(rid,"duplicate_work_in_group",k)
                continue
            seen.add(k)
            if k not in by_id:
                a.issue(rid,"unknown_work",k)
                continue
            anchors=a.pins(rid,s.get("refs"))
            if not anchors:
                continue
            basis=tidy(s.get("finding"))
            if frame:
                slots={name:norm(val) for name,val in s["conditions"].items() if val is not None and norm(val)}
                if set(slots)==set(factors):
                    basis=re.sub(r"\{([^{}]+)\}",lambda token:slots[token[1]],frame)
                else:
                    basis=tidy(s.get("finding")) or ("has incomplete reporting" if english else "的记录不全")
            sentence=tidy(s.get("sentence"))
            if sentence:
                slots={h["field"]:h["values"][index-1] for h in matrix}
                names=re.findall(r"\{([^{}]+)\}",sentence)
                if all(slots.get(name) and key(slots[name]) not in ("na","n/a","unknown","?","未报告","未知","不详","未说明") for name in names):
                    basis=re.sub(r"\{([^{}]+)\}",lambda m:slots[m[1]],sentence)
                else:
                    unknown=[name for name in names if not slots.get(name) or name in buckets["missing"]]
                    basis=(tidy(s.get("fallback")) or
                           (f"The record for {s.get('route')} does not specify "+", ".join(unknown) if english else
                            str(s.get("route"))+"的材料未说明"+"、".join(unknown)))
                    a.issue(rid,"verify_missing_condition",unknown,"review")
            entry={"refs":s["refs"],"basis":basis}
            if s.get("source_link"):
                entry["source_link"]=s["source_link"]
            linked[k]=entry
            route=tidy(s.get("route"))
            limitation=tidy(s.get("limitation"))
            observed=[(h["field"],h["values"][index-1]) for h in matrix if h["values"][index-1]]
            if english:
                setting=", ".join(str(name)+" "+v for name,v in observed)
                text=f"{route} ({setting}) {basis}, with {limitation} [@{k}]."
            else:
                setting="、".join(str(name)+"为"+v for name,v in observed)
                text=f"{route}（{setting}）{basis}，但{limitation} [@{k}]。"
            if frame:
                text=(f"{route} {basis}, with {limitation} [@{k}]." if english else f"{route}{basis}，但{limitation} [@{k}]。")
            if sentence:
                text=basis+" [@"+k+"]"+("." if english else "。")
            listed.append({"id":rid,"role":"related","text":text,"support":{k:entry},"route":route,
                           "axis":axis,"setting":setting,"limitation":limitation,"paragraph":gi})
        if len(listed)!=len(rows):
            a.issue(gid,"too_few_supported_studies")
            continue
        cites="".join("[@"+k+"]" for k in linked)
        question=tidy(g.get("question")).rstrip("？?")
        intro=tidy(g.get("context"))
        if not intro:
            intro=(f"The comparison concerns {axis}" if english else f"比较这些研究时，需要先核对{axis}")
        claims.append({"id":gid+"-bg","role":"background","paragraph":gi,"text":intro+" "+cites+("." if english else "。"),"support":linked})
        claims.extend(listed)
        def list_of(items):
            if not english:
                return "、".join(items)
            if len(items)<3:
                return " and ".join(items)
            return ", ".join(items[:-1])+", and "+items[-1]
        same,diff,missing=[list_of(buckets[b]) for b in ("same","different","missing")]
        boundary=tidy(g.get("boundary")) or ("the cited studies" if english else "所引研究")
        facets=[]
        if same:
            facets.append(("the studies report the same " if english else "各项记录的")+same+("" if english else "相同"))
        if diff:
            facets.append(("the records differ in " if english else "")+diff+("" if english else "有差异"))
        if missing:
            facets.append(("reporting is incomplete for " if english else "")+missing+("" if english else "的记录不全"))
        if not facets:
            a.issue(gid,"no_comparable_evidence")
            continue
        # Field differences are descriptive. No causal inference or measured superiority follows.
        if english:
            why=", and ".join(facets)
            question=re.sub(r"(?i)^whether\s+","",question)
            prompt=question if re.match(r"(?i)^(?:how|which|does|do|did|can|could|is|are|why|what|would|will|when|where)\b",question) else ""
            prompt=(prompt[0].upper()+prompt[1:]+"?") if prompt else "We therefore ask whether "+question+"."
            gap=(f"The cited studies differ in {diff} {cites}. " if boundary=="the cited studies" and diff and not same and not missing else f"Within {boundary}, {why} {cites}. ")+prompt
        else:
            why="，".join(facets)
            gap=f"在{boundary}中，{why} {cites}。"+(question+"？" if g.get("direct_question") else "本文进一步考察"+question+"。")
        rationale=tidy(g.get("reasoning"))
        dependencies=set(g.get("requires_difference",factors))
        if rationale and diff and not missing and dependencies and dependencies<=set(buckets["different"]):
            gap=gap.replace(cites+". ",cites+". "+rationale+". ",1) if english else gap.replace(cites+"。",cites+"。"+rationale+"。",1)
            why+=" / "+rationale
        elif rationale:
            a.issue(gid,"revisit_reasoning_after_change",None,"review")
        premises=[r["id"] for r in listed]
        gapid=gid+"-gap"
        claims.append({"id":gapid,"role":"gap","premises":premises,"support":linked,"text":gap,
                       "inference":why,"boundary":boundary,"paragraph":gi})
        response=g.get("response") or {}
        stage=response.get("stage")
        marks={"planned":("We plan to ","本文拟"),"performed":("We ","本文已")}
        if stage not in marks or not response.get("action") or not response.get("verification") or not response.get("own"):
            a.issue(gid,"response_needs_status_and_own_material",None,"review")
        elif a.pins(gid,response["own"]):
            action=tidy(response["action"])
            text=marks[stage][0 if english else 1]+action+("." if english else "。")
            claims.append({"id":gid+"-own","role":"contribution","paragraph":gi,"text":text,"addresses":[gapid],
                           "own":response["own"],"verification":response["verification"],"stage":stage})
            result=response.get("result") or {}
            if result:
                # A result is an independent claim: protocol numbers never validate outcomes.
                outcome=tidy(result.get("text"))
                pins=a.pins(gid+"-outcome",result.get("refs"),False)
                where=tidy(result.get("location"))
                from folio import numbers
                unsupported=set(numbers(outcome))-set(numbers(" ".join(x["quote"] for x in pins)))
                protocol={(x["id"],x["start"],x["end"]) for x in a.pins(gid,response["own"])}
                separate=bool(pins) and not any(x["id"]==i and x["start"]<end and x["end"]>start
                    for x in pins for i,start,end in protocol)
                from result_check import concerns
                problems=concerns(outcome,where,pins)
                if problems:
                    a.issue(gid+"-outcome","verify_result_against_record",
                            {"text":outcome,"sources":[x["id"] for x in pins],"details":problems},"review")
                if stage=="performed" and separate and where and outcome and not unsupported and not problems:
                    claims.append({"id":gid+"-outcome","role":"contribution","paragraph":gi,
                                   "text":outcome+("." if english else "。"),"addresses":[gapid],
                                   "own":result["refs"],"verification":where,"stage":"observed"})
                elif not problems or not separate or stage!="performed" or unsupported:
                    a.issue(gid,"result_needs_completed_study_and_specific_evidence",
                            {"location":where,"stage":stage,"separate_evidence":separate,"unverified":sorted(unsupported)},"review")
        summary={"id":gid,"axis":axis,"works":list(linked),"question":question,"factors":matrix,
                 "buckets":buckets,"premises":premises,"response_stage":stage}
        report.append(summary)
        a.changes.append({"operation":"compose_comparison","id":gid,"input_works":list(linked),
                          "premises":premises,"classification":buckets,"response_stage":stage})
    roles=list(dict.fromkeys(r.get("role") for r in claims))
    core=["background","related","gap","contribution"]
    p.setdefault("order",[r for r in core if r in roles]+[r for r in roles if r not in core])
    write_csv(a.out/"conditions.csv",["group","axis","condition","state","work","value"],[
        [g["id"],g["axis"],f["field"],f["status"],k,val]
        for g in report for f in g["factors"] for k,val in zip(g["works"],f["values"])])
    # Expose the expanded plan for revision without repeating the derivation on the next run.
    expanded={k:v for k,v in p.items() if k!="comparisons"}
    save(a.work/"expanded_argument.json",expanded)
    return report
