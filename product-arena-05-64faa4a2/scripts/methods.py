"""Build an experiment ledger without executing supplied scripts or commands."""
import re,sys
from collections import defaultdict
from decimal import Decimal,InvalidOperation
from folio import *

ALIASES={"lr":"learning_rate","learningrate":"learning_rate","eta":"learning_rate","bs":"batch_size",
         "batch":"batch_size","random_seed":"seed","num_epochs":"epochs","n_epochs":"epochs","epoch_count":"epochs",
         "eval_batch_size":"eval_batch_size","optimizer_name":"optimizer"}
CORE=["steps","setup","parameters","dataset","controls","reproducibility","limitations"]
def field(s):
    k=key(s).strip("-").replace("-","_").replace(" ","_")
    return ALIASES.get(k,k)

def numeric(x):
    try:
        y=Decimal(str(x))
        return y if y.is_finite() else None
    except (ValueError,InvalidOperation,TypeError):
        return None

def equivalent(a,b):
    return norm(a)==norm(b) or (numeric(a) is not None and numeric(a)==numeric(b))

def find(work):
    found=[]
    def add(r,name,value,kind):
        found.append({"key":field(name),"literal":str(value),"original_key":name,"kind":kind,"sid":r["id"],"file":r["file"],"loc":r["loc"]})
    for r in records(work).values():
        f=r["file"]
        ext=Path(f).suffix.lower()
        text=r["text"]
        kind=("log" if ext in (".out",".log") else "code" if ext in (".py",".r",".sh",".jl") else "config" if ext in (".json",".yaml",".yml",".ini",".cfg",".toml") else "notes")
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
    print(json.dumps({"candidate_values":len(found),"check_keys":list(conflicts)},ensure_ascii=False))
    return found

def build(a):
    p=a.p
    scan=a.work/"parameters.json"
    candidates=load(scan)["candidates"] if scan.is_file() else []
    observations={}
    conflicts,questions,answers=[],[],[]
    rows=[]
    requested=p.get("required_parameters",[])
    for x in p.get("parameters",[]):
        name=field(x["key"])
        if name in observations:
            a.issue(name,"duplicate_parameter_id")
        entries=x.get("observations",[])
        choice=x.get("use")
        evidence=[]
        by_scope=defaultdict(list)
        for o in entries:
            a.fields(name,o,"source scope kind")
            anchors=a.pins(name,o.get("source"))
            literal=str(o.get("value",""))
            if not literal or not any(re.search(r"(?<![\w.])"+re.escape(literal)+r"(?!\w|\.\d)",e["quote"]) or e["quote"]==literal for e in anchors):
                a.issue(name,"observation_value_mismatch",literal)
            evidence+=anchors
            by_scope[o.get("scope","")].append(o)
            rows.append([name,o.get("scope"),o.get("kind"),literal,o.get("unit",""),",".join(e["id"] for e in anchors),o is entries[choice] if type(choice)==int and 0<=choice<len(entries) else False,x.get("decision","")])
        for scope,values in by_scope.items():
            if len(values)>1 and any(not equivalent(v["value"],values[0]["value"]) or v.get("unit","")!=values[0].get("unit","") for v in values[1:]):
                conflicts.append({"key":name,"scope":scope,"records":values,"decision":x.get("decision"),"selected_index":choice})
                if not x.get("decision"):
                    a.issue(name,"unresolved_conflict",scope)
                    questions.append("Which value was effective for "+name+" in "+str(scope)+"? Supply the executed configuration or run log.")
        if type(choice)==int and 0<=choice<len(entries):
            selected=entries[choice]
            if selected.get("kind") in ("default","code","plan") and x.get("observed"):
                a.issue(name,"default_not_execution")
            if len(entries)>1 and not x.get("decision"):
                a.issue(name,"selection_needs_reason")
        else:
            selected=None
            a.issue(name,"missing_effective_value",x.get("question"),"review")
            questions.append(x.get("question") or "Confirm "+name+" and its run, unit and source.")
        observations[name]={"entries":entries,"selected":selected,"evidence":evidence,"decision":x.get("decision")}
        a.changes.append({"key":name,"choice":choice,"basis":x.get("decision"),"operation":"retain_candidates"})
    for k,v in observations.items():
        observed={ev["id"] for ev in v["evidence"]}
        other=[c for c in candidates if c["key"]==k and c["sid"] not in observed and not any(equivalent(c["literal"],o["value"]) for o in v["entries"])]
        if other and k not in p.get("excluded_candidates",{}):
            a.issue(k,"unreviewed_source_value",other,"review")
            questions.append("Check other runs or defaults for "+k+" at "+", ".join(x["sid"] for x in other)+".")
    for k in requested:
        if field(k) not in observations:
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
        a.numbers(name," ".join(map(str,[*parts.values(),split.get("total","")])),pins)
        buckets=split.get("ids",{})
        seen=set()
        for phase,identifiers in buckets.items():
            if seen.intersection(identifiers) or len(identifiers)!=len(set(identifiers)):
                a.issue(name,"split_overlap",phase)
            if phase in parts and len(identifiers)!=numeric(parts[phase]):
                a.issue(name,"split_size_mismatch",phase)
            seen.update(identifiers)
    sections=defaultdict(list)
    used=set()
    step_ids=[]
    for row in p.get("passages",[]):
        item=row["id"]
        a.fields(item,row,"section text")
        section=row.get("section","unknown")
        missing=row.get("missing")
        pins=a.pins(item,row.get("refs"),not missing and not row.get("parameters"))
        chosen=[]
        if missing:
            a.issue(item,"missing_material",missing,"review")
            questions.append(str(missing))
        for raw in row.get("parameters",[]):
            k=field(raw); used.add(k)
            o=observations.get(k,{})
            selected=o.get("selected")
            if not selected:
                a.issue(item,"unknown_or_unresolved_parameter",k)
                continue
            support=a.pins(item,selected["source"])
            chosen.extend(support)
            if row.get("scope") and row["scope"]!=selected["scope"]:
                a.issue(item,"wrong_run_scope",k)
            value=str(selected["value"])
            if not re.search(r"(?<![\w.])"+re.escape(value)+r"(?!\w|\.\d)",row["text"]):
                a.issue(item,"text_selection_mismatch",{"key":k,"value":value})
        if section=="steps":
            a.fields(item,row,"input action output")
            for dep in row.get("depends_on",[]):
                if dep not in step_ids:
                    a.issue(item,"step_order",dep)
            step_ids.append(item)
        if section=="controls":
            a.fields(item,row,"baseline fixed varied")
        if section=="reproducibility" and row.get("command"):
            if not any(row["command"] in e["quote"] for e in pins):
                a.issue(item,"command_not_verbatim")
        if not missing:
            a.numbers(item,row.get("text",""),pins+chosen)
        detail={**row,"sources":pins+chosen}
        answers.append(detail)
        sections[section].append(detail)
        a.changes.append({"id":item,"operation":"link_paragraph","refs":[t["id"] for t in detail["sources"]]})
    for name in p.get("required_sections",CORE):
        if not sections.get(name):
            a.issue(name,"missing_section")
            questions.append("Supply or mark missing the information for "+name+".")
    for k in observations.keys()-used:
        a.issue(k,"parameter_only_in_table",None,"review")
    body=[]
    for k in p.get("order",list(sections)):
        if not sections.get(k):
            continue
        h=p.get("titles",{}).get(k,k.replace("_"," ").title())
        if h:
            body.append("## "+h)
        body.extend(x["text"] for x in sections[k])
    if set(p.get("order",sections))!=set(sections):
        a.issue("order","omitted_section")
    save(a.out/"methods.md","\n\n".join(body)+"\n")
    write_csv(a.out/"parameters.csv",["key","scope","kind","literal","unit","ids","selected","decision"],rows)
    save(a.out/"lineage.json",{"parameters":observations,"excluded_candidates":p.get("excluded_candidates",{}),"passages":answers,"conflicts":conflicts,"splits":p.get("splits",[]),"questions":questions})
    save(a.out/"confirm.md","\n".join("- "+q for q in questions)+"\n")
    return a.done({"ordered_steps":step_ids,"parameters":len(observations),"conflicts":conflicts,"questions":questions},["methods.md","parameters.csv","lineage.json","confirm.md"])

if __name__=="__main__":
    if sys.argv[1:2]==["scan"]:
        find(Path(sys.argv[2]))
    else:
        run(build)
