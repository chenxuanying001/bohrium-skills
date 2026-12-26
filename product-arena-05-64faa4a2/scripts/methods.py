"""Reconcile recorded experiments with manuscript claims without executing input scripts."""
import re,sys
from collections import defaultdict
from folio import *
from bindings import field,equivalent,numeric,text_has,check_numbers,verify_pair,check_splits,written_run,written_command
CORE=["steps","setup","parameters","dataset","controls","reproducibility","limitations"]

def find(work,emit=True):
    found=[]
    def add(r,name,value,kind):
        found.append({"key":field(name),"literal":str(value),"original_key":name,"kind":kind,"sid":r["id"],"file":r["file"],"loc":r["loc"]})
    for r in records(work).values():
        f=r["file"]
        ext=Path(f).suffix.lower()
        text=r["text"]
        kind=("log" if f.lower().endswith((".out",".log",".log.txt",".out.txt")) else "code" if ext in (".py",".r",".sh",".jl") else "config" if ext in (".json",".yaml",".yml",".ini",".cfg",".toml") else "notes")
        if "pointer" in r["loc"] and not f.endswith("ipynb"):
            add(r,r["loc"]["pointer"].split("/")[-1],text,kind)
        else:
            for m in re.finditer(r"""(?<![\w.])(?:--)?([a-zA-Z][a-zA-Z0-9_.-]*)['"]?\s*(?:=(?!=)|:)\s*("[^"]+"|'[^']+'|[^\s,;}\]]+)""",text):
                add(r,m[1].split(".")[-1],m[2].strip("'\""),kind)
            for m in re.finditer(r"(?<!\w)--([a-zA-Z][\w-]*)\s+((?!-[-a-zA-Z])[^\s]+)",text):
                add(r,m[1],m[2].strip("'\""),"command")
    groups=defaultdict(list)
    for candidate in found:
        groups[candidate["key"]].append(candidate)
    conflicts={k:v for k,v in groups.items() if any(not equivalent(x["literal"],v[0]["literal"]) for x in v)}
    save(Path(work)/"parameters.json",{"candidates":found,"possible_conflicts":conflicts})
    if emit:
        print(json.dumps({"candidate_values":len(found),"check_keys":list(conflicts)},ensure_ascii=False))
    return found

def overlap_check(a,split,pins,questions):
    en=str(a.p.get("language","")).lower().startswith("en")
    dataset=split["dataset"]
    parts=split.get("parts",{})
    info={}
    for level,key_ in [("sample","ids"),("group","group_ids")]:
        buckets=split.get(key_,{})
        details={"available":sorted(buckets),"coverage":"absent","overlap":[]}
        info[level]=details
        if not buckets:
            if level=="sample":
                questions.append(f"Provide the sample IDs for each partition of {dataset} to check overlap." if en else f"{dataset} 未提供逐条样本标识，暂不能验证集合独立性。请补充各分组清单或划分脚本及对应的运行记录。")
                a.issue(dataset,"split_ids_unavailable",list(parts),"review")
            continue
        details["coverage"]="complete" if set(parts)==set(buckets) else "partial"
        if details["coverage"]=="partial":
            a.issue(dataset,"split_identifier_coverage",{"kind":level,"given":list(buckets),"expected":list(parts)},"review")
            questions.append(f"Check the {level} identifier list for every partition in {dataset}." if en else f"{dataset} 的 {level} 标识未逐分组覆盖，请核对划分名称。")
        seen={}
        no_source=[]
        source=" ".join(pin["quote"] for pin in pins)
        tokens=set(re.findall(r"[A-Za-z0-9_.-]+",source))
        for phase,identifiers in buckets.items():
            if not isinstance(identifiers,list):
                a.issue(dataset,"expected_identifier_list",phase)
                continue
            if phase in parts and len(identifiers)!=numeric(parts[phase]):
                a.issue(dataset,"split_size_mismatch",{"kind":level,"phase":phase})
            for idx in identifiers:
                if not isinstance(idx,(str,int)) or type(idx)==bool or not str(idx).strip():
                    a.issue(dataset,"missing_identifier",phase)
                    continue
                label=str(idx).strip()
                if label in seen and (level=="sample" or seen[label]!=phase):
                    details["overlap"].append({"id":label,"from":seen[label],"to":phase})
                if label not in tokens and not text_has(label,source):
                    no_source.append(label)
                seen[label]=phase
        if details["overlap"]:
            a.issue(dataset,"split_overlap" if level=="sample" else "group_leakage",details["overlap"][:10])
            questions.append(f"Check repeated {level} identifiers in {dataset} against the original roster." if en else f"{dataset} 的 {level} 标识出现重复，请对照样本清单确认是否需要重新划分。")
        if no_source:
            a.issue(dataset,"unverified_identifiers",{"kind":level,"examples":no_source[:8]},"review")
    return info

def replication(answers,checks,observations,questions,en=False):
    if en:
        lines=["# Replication notes","","Source records only. Commands were not executed.",""]
        for row in answers:
            refs=", ".join(dict.fromkeys(e["id"] for e in row["sources"]))
            lines.extend(["## "+row["id"]+" · "+row["section"],"",row["text"],"","Sources · "+(refs or "pending"),""])
            for k in row.get("parameters",[]):
                rec=observations.get(field(k),{})
                if rec.get("decision"):
                    lines.append("- "+rec["decision"])
            lines.append("")
        for split in checks:
            lines.extend(["## "+split["dataset"]+" · "+str(split.get("version","?")),""])
            for kind,info in split["id_check"].items():
                desc=kind+" IDs · "+info["coverage"]
                if info["available"]:
                    desc+=" · overlap entries "+str(len(info["overlap"]))
                lines.append("- "+desc)
            lines.append("")
        if questions:
            lines+=["## Author queries","",*["- "+q for q in questions]]
        return "\n".join(lines)+"\n"
    lines=["# 方法与实验复核清单","","以下内容仅复述已标记材料。脚本不执行命令，候选值及异常需回查原始记录。",""]
    for row in answers:
        section=row["section"]
        refs=", ".join(dict.fromkeys(e["id"] for e in row["sources"]))
        lines.extend([f"## {row['id']}　{section}","","原文位置　"+(refs or "待补证据"),""])
        if section=="steps":
            dep=", ".join(map(str,row.get("depends_on",[])))
            if dep:
                lines.append("先完成　"+dep)
            lines.append(f"- 输入　{row.get('input','?')}\n- 操作　{row.get('action','?')}\n- 输出　{row.get('output','?')}")
        elif section=="controls":
            lines.append(f"- 比较对象　{row.get('baseline','?')}\n- 保持一致　{row.get('fixed','?')}\n- 改变条件　{row.get('varied','?')}")
        else:
            lines.append(row["text"])
        for k in row.get("parameters",[]):
            rec=observations.get(field(k),{})
            chosen=rec.get("selected")
            if chosen:
                lines.append(f"- {k}　{chosen.get('value','?')} {chosen.get('unit','')}　{chosen.get('scope','?')}　{chosen.get('kind','?')}")
                if rec.get("decision"):
                    lines.append(f"  取舍依据　{rec['decision']}")
        if row.get("command"):
            lines.extend(["","    "+str(row["command"]).replace("\n","\n    ")])
        lines.append("")
    for q in checks:
        lines.extend([f"## {q['dataset']}　{q.get('version','?')}",""])
        for label,quantity in q["parts"].items():
            lines.append(f"- {label}　{quantity}")
        for key_,desc in [("sample","样本"),("group","组别")]:
            cov=q["id_check"][key_]
            text={"complete":"已提供各组","partial":"部分提供","absent":"未提供"}[cov["coverage"]]
            if cov["available"]:
                text+=f"，发现 {len(cov['overlap'])} 条重叠记录"
            lines.append(f"- {desc}标识　{text}")
        lines.append("")
    if questions:
        lines.extend(["## 待作者确认","",*["- "+q for q in questions]])
    return "\n".join(lines)+"\n"

def build(a):
    p=a.p
    # Always index the same evidence snapshot as the manuscript, even after a re-index.
    candidates=find(a.work,emit=False)
    from drafting import bind_run,compose
    from record_plan import derive
    derive(a,candidates)
    bind_run(a,candidates)
    observations={}
    conflicts,questions,answers,checks=[],[],[],[]
    rows=[]
    requested=p.get("required_parameters",[])
    for x in p.get("parameters",[]):
        name=field(x["key"])
        source_key=field(x.get("source_key",name))
        if name in observations:
            a.issue(name,"duplicate_parameter_id")
        entries=x.get("observations",[])
        choice=x.get("use")
        evidence=[]
        by_scope=defaultdict(list)
        for o in entries:
            a.fields(name,o,"value source scope kind")
            anchors=a.pins(name,o.get("source"))
            literal=str(o.get("value",""))
            if not literal or not any(text_has(literal,e["quote"]) or e["quote"]==literal for e in anchors):
                a.issue(name,"observation_value_mismatch",literal)
            verify_pair(a,name,source_key,o,anchors)
            evidence+=anchors
            by_scope[o.get("scope","")].append(o)
            rows.append([name,o.get("scope"),o.get("kind"),literal,o.get("unit",""),",".join(e["id"] for e in anchors),o is entries[choice] if type(choice)==int and 0<=choice<len(entries) else False,x.get("decision",""),source_key])
        for scope,values in by_scope.items():
            if len(values)>1 and any(not equivalent(v.get("value"),values[0].get("value")) or v.get("unit","")!=values[0].get("unit","") for v in values[1:]):
                conflicts.append({"key":name,"scope":scope,"records":values,"decision":x.get("decision"),"selected_index":choice})
                if not x.get("decision"):
                    a.issue(name,"unresolved_conflict",scope)
                    if x.get("question"):
                        continue
                    questions.append("Which value was effective for "+name+" in "+str(scope)+"? Supply the executed configuration or run log.")
        if type(choice)==int and 0<=choice<len(entries):
            selected=entries[choice]
            if selected.get("kind") in ("default","code","plan") and x.get("observed"):
                a.issue(name,"default_not_execution")
            if selected.get("kind") in ("config","command") and x.get("observed") and not x.get("decision"):
                a.issue(name,"confirm_execution",selected.get("kind"),"review")
                questions.append(f"请核对 {name} 的运行日志，或说明配置如何与对应实际运行关联。")
            if len(entries)>1 and not x.get("decision"):
                a.issue(name,"selection_needs_reason")
        else:
            selected=None
            a.issue(name,"missing_effective_value",x.get("question"),"review")
            questions.append(x.get("question") or "Confirm "+name+" and its run, unit and source.")
        observations[name]={"source_key":source_key,"entries":entries,"selected":selected,"evidence":evidence,"decision":x.get("decision")}
        a.changes.append({"key":name,"choice":choice,"basis":x.get("decision"),"operation":"retain_candidates"})
    for k,v in observations.items():
        observed={ev["id"] for z in observations.values() if z["source_key"]==v["source_key"] for ev in z["evidence"]}
        other=[c for c in candidates if c["key"]==v["source_key"] and c["sid"] not in observed and not any(equivalent(c["literal"],o.get("value")) for o in v["entries"])]
        if other and not p.get("excluded_candidates",{}).get(k):
            a.issue(k,"unreviewed_source_value",other,"review")
            questions.append("Check other runs or defaults for "+k+" at "+", ".join(x["sid"] for x in other)+".")
    for k in requested:
        if field(k) not in observations and not any(v["source_key"]==field(k) for v in observations.values()):
            a.issue(k,"required_parameter_gap")
            questions.append("Supply the source and value of "+k+".")
    for split in p.get("splits",[]):
        name=split.get("dataset","dataset")
        a.fields(name,split,"dataset version parts total")
        pins=a.pins(name,split.get("refs"))
        parts=split.get("parts",{})
        values=[numeric(x) for x in parts.values()]
        if None in values or any(v<0 for v in values) or numeric(split.get("total"))!=sum(values):
            a.issue(name,"split_total_mismatch",parts)
        check_numbers(a,name," ".join(map(str,[*parts.values(),split.get("total","")])),pins)
        if split.get("version") and not any(text_has(split["version"],pin["quote"]) for pin in pins):
            a.issue(name,"check_dataset_version",split["version"],"review")
        by_phase=check_splits(a,name,parts,pins)
        verify=overlap_check(a,{**split,"dataset":name},pins,questions)
        checks.append({**split,"dataset":name,"parts":parts,"anchors":pins,"source_counts":by_phase,"id_check":verify})
    generated=compose(a,observations,checks)
    sections=defaultdict(list)
    used=set()
    seen_passages=set()
    step_ids=[]
    for row in p.get("passages",[]):
        item=row["id"]
        if item in seen_passages:
            a.issue(item,"duplicate_passage_id")
        seen_passages.add(item)
        a.fields(item,row,"section text")
        section=row.get("section","unknown")
        missing=row.get("missing")
        pins=a.pins(item,row.get("refs"),not missing and not row.get("parameters"))
        chosen=[]
        if section=="parameters" and not missing:
            scope=written_run(row.get("text",""))
            declared=row.get("scope")
            selected_scopes={x.get("scope") for k in row.get("parameters",[])
                             if (x:=observations.get(field(k),{}).get("selected"))}
            if scope and ((declared and declared!=scope) or (selected_scopes and selected_scopes!={scope})):
                a.issue(item,"passage_run_mismatch",{"written":scope,"declared":declared,"evidence":sorted(map(str,selected_scopes))})
        if missing:
            a.issue(item,"missing_material",missing,"review")
            questions.append(str(missing))
        for raw in row.get("parameters",[]):
            k=field(raw)
            used.add(k)
            o=observations.get(k,{})
            selected=o.get("selected")
            if not selected:
                a.issue(item,"unknown_or_unresolved_parameter",k)
                continue
            support=a.pins(item,selected.get("source"))
            chosen.extend(support)
            if row.get("scope") and row["scope"]!=selected.get("scope"):
                a.issue(item,"wrong_run_scope",k)
            value=str(selected.get("value",""))
            if missing:
                continue
            if not text_has(value,row.get("text","")):
                a.issue(item,"text_selection_mismatch",{"key":k,"value":value})
            verify_pair(a,item,o["source_key"],selected,support,row.get("text",""))
        if section=="steps":
            a.fields(item,row,"input action output")
            for dep in row.get("depends_on",[]):
                if dep not in step_ids:
                    a.issue(item,"step_order",dep)
            step_ids.append(item)
        if section=="controls":
            a.fields(item,row,"baseline fixed varied")
        if section=="dataset" and not missing:
            for split in checks:
                if (row.get("dataset")==split["dataset"] or (not row.get("dataset") and len(checks)==1)):
                    check_splits(a,item,split["parts"],pins,row.get("text",""))
        if section=="reproducibility" and row.get("command"):
            if not any(row["command"] in e["quote"] for e in pins):
                a.issue(item,"command_not_verbatim")
            quoted=written_command(row.get("text",""),row["command"])
            expected=row["command"].replace("\r\n","\n").strip()
            if quoted and expected not in quoted:
                a.issue(item,"passage_command_mismatch",{"written":quoted,"recorded":expected})
        if not missing:
            check_numbers(a,item,row.get("text",""),pins+chosen)
        detail={**row,"section":section,"text":row.get("text",""),"sources":pins+chosen}
        answers.append(detail)
        sections[section].append(detail)
        a.changes.append({"id":item,"operation":"link_paragraph","refs":[t["id"] for t in detail["sources"]]})
    for name in p.get("required_sections",CORE):
        if not sections.get(name):
            a.issue(name,"missing_section")
            questions.append("Supply or mark missing the information for "+name+".")
    for k in sorted(observations.keys()-used):
        if not observations[k]["selected"]:
            continue
        a.issue(k,"parameter_only_in_table",None,"review")
    body=[]
    order=p.get("order",list(sections))
    if set(order)!=set(sections) or len(order)!=len(set(order)):
        a.issue("order","omitted_section")
        order=list(dict.fromkeys([k for k in order if k in sections]+list(sections)))
    section_text={}
    for k in order:
        if not sections.get(k):
            continue
        h=p.get("titles",{}).get(k,k.replace("_"," ").title())
        if h:
            body.append("## "+h)
        section_text[k]="\n\n".join(x["text"] for x in sections[k])
        body.append(section_text[k])
    questions=list(dict.fromkeys(questions))
    write_csv(a.out/"passage_evidence.csv",["passage","section","scope","text","source","file","location","start","end","quote"],[
        [row["id"],row["section"],row.get("scope",""),row["text"],pin["id"],pin["file"],json.dumps(pin["loc"],ensure_ascii=False),pin["start"],pin["end"],pin["quote"]]
        for row in answers for pin in {(x["id"],x["start"],x["end"]):x for x in row["sources"]}.values()])
    save(a.out/"methods.md","\n\n".join(body)+"\n")
    write_csv(a.out/"parameters.csv",["key","scope","kind","literal","unit","ids","selected","decision","source_key"],rows)
    save(a.out/"lineage.json",{"generated_passages":generated,"parameters":observations,"excluded_candidates":p.get("excluded_candidates",{}),"passages":answers,"section_text":section_text,"conflicts":conflicts,"splits":checks,"questions":questions})
    save(a.out/"confirm.md","\n".join("- "+q for q in questions)+"\n")
    save(a.out/"replication.md",replication(answers,checks,observations,questions,str(p.get("language","")).lower().startswith("en")))
    return a.done({"methods":"\n\n".join(body),"ordered_steps":step_ids,"parameters":len(observations),"conflicts":conflicts,"questions":questions},["methods.md","parameters.csv","lineage.json","confirm.md","replication.md","passage_evidence.csv"])

if __name__=="__main__":
    if sys.argv[1:2]==["scan"]:
        find(Path(sys.argv[2]))
    else:
        run(build)
