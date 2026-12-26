"""Compact, opt-in plan for documents with several named runs and labelled splits."""
from collections import defaultdict
import re
from bindings import RUN,field,equivalent,check_splits,PHASE_ALIAS
from folio import key,norm
from drafting import LABEL

ORDER=("steps","setup","parameters","dataset","controls","reproducibility","limitations")
ID_LINE=re.compile(r"(?i)(?:^|[.;。；]\s*)\s*(train(?:ing)?|test(?:ing)?|val(?:idation)?|dev|训练集?|验证集?|测试集?)\s*(?:IDs?|编号|标识)\s*[:：=]?\s*([^.;。；]+)")

def dataset(a,split):
    """Infer only from unambiguous and explicitly labelled source counts and lists."""
    name=split.get("dataset","dataset")
    pins=a.pins(name,split.get("refs"))
    if "parts" not in split:
        found=check_splits(a,name,{},pins)
        if found and all(len(v)==1 for v in found.values()):
            split["parts"]={k:v[0] for k,v in found.items()}
            a.changes.append({"operation":"copy_partition_sizes","dataset":name,"parts":split["parts"],"sources":[x["id"] for x in pins]})
    labelled=defaultdict(list)
    for pin in pins:
        for m in ID_LINE.finditer(pin["quote"]):
            which=PHASE_ALIAS.get(key(m[1]))
            values=re.split(r"[\s,，、]+",m[2].strip())
            if which and values and all(re.fullmatch(r"[a-zA-Z0-9_-]+",v) for v in values):
                labelled[which].append((pin["id"],values))
    recorded={}
    for label in split.get("parts",{}):
        matched=labelled.get(PHASE_ALIAS.get(key(label)),[])
        if len(matched)==1:
            sid,values=matched[0]
            recorded[label]=values
            supplied=split.get("ids",{}).get(label)
            if isinstance(supplied,list) and set(map(str,supplied))!=set(values):
                a.issue(name,"membership_disagrees_with_roster",{"phase":label,"source":sid,"source_ids":values,"listed":supplied})
    if recorded and not split.get("ids") and not split.get("group_ids"):
        split["ids"]=recorded
        a.changes.append({"operation":"copy_sample_ids","dataset":name,"sources":[x["id"] for x in pins]})

def derive(a,candidates):
    p=a.p
    if "design" not in p and "runs" not in p:
        return
    en=str(p.get("language","zh")).lower().startswith("en")
    p["compose"]=True
    labels=p.setdefault("labels",{})
    params=p.setdefault("parameters",[])
    design=p.get("design",{})
    grouped=defaultdict(list)
    # Keep passage order within each section. Never replace existing prose.
    for typ,record in design.items():
        for i,row in enumerate(record if isinstance(record,list) else [record],1):
            grouped[typ].append({"id":typ+str(i),"section":typ,**row})
    for si,split in enumerate(p.get("splits",[]),1):
        dataset(a,split)
        if "dataset" not in design and not any(r.get("section")=="dataset" for r in p.get("passages",[])):
            grouped["dataset"].append({"id":"data"+str(si),"dataset":split.get("dataset"),"section":"dataset"})
    seen=set()
    for ri,run in enumerate(p.get("runs",[]),1):
        sources=run.get("source",[])
        if isinstance(sources,str):
            sources=[sources]
        rid=f"run{ri}"
        pins=a.pins(rid,sources)
        runs=[{v.rstrip(".") for v in RUN.findall(x["quote"])} for x in pins]
        if not runs or not all(len(ids)==1 and ids==runs[0] for ids in runs):
            a.issue(rid,"select_one_recorded_run",sources)
            continue
        scope=next(iter(runs[0]))
        if scope in seen or run.get("scope",scope)!=scope:
            a.issue(rid,"check_run_group",scope)
            continue
        seen.add(scope)
        found=defaultdict(list)
        for c in candidates:
            if c["sid"] in sources and c["kind"]=="log":
                found[c["key"]].append(c)
        keys=run.get("keys",p.get("keys",[x for x in found if x in LABEL and x not in PHASE_ALIAS]))
        selected=[]
        pending=[]
        for src in dict.fromkeys(map(field,keys)):
            dest=rid+"_"+src
            disp=labels.get(src,src.replace("_"," ") if en else LABEL.get(src,src))
            labels[dest]=disp
            entries=[]
            for c in candidates:
                if c["key"]==src and c["sid"] in run.get("config_sources",[]) and c["kind"]=="config":
                    entries.append(dict(value=c["literal"],source=c["sid"],kind="config",scope=scope))
            logs=found[src]
            for v in logs:
                entries.append(dict(value=v["literal"],source=v["sid"],kind="log",scope=scope))
            ok=bool(logs) and all(equivalent(v["literal"],logs[0]["literal"]) for v in logs)
            spec=dict(key=dest,source_key=src,observed=True,observations=entries)
            if ok:
                selected.append(dest)
                spec["use"]=len(entries)-len(logs)
                spec["decision"]=(f"Run {scope} records {src} in {logs[0]['sid']}. Retain any configuration separately." if en else
                                  f"运行 {scope} 在 {logs[0]['sid']} 记录了{disp}，配置值另列。")
            else:
                pending.append(disp)
                loc=", ".join(sources)
                spec["question"]=(f"Confirm {disp} for run {scope} against the final log ({loc})." if en else
                                  f"请依据最终日志确认运行 {scope} 的{disp}，核对 {loc}。")
            params.append(spec)
        row={"id":rid,"section":"parameters","scope":scope,"parameters":selected,"refs":sources,"pending_fields":pending}
        if not selected:
            row["missing"]=(f"Confirm the effective parameters of run {scope}" if en else f"请确认运行 {scope} 的实际参数")
        grouped["parameters"].append(row)
        a.changes.append({"operation":"group_log_records","scope":scope,"sources":sources,"confirmed":selected,"pending":pending})
    rows=p.setdefault("passages",[])
    for typ in dict.fromkeys([*ORDER,*grouped]):
        rows.extend(grouped[typ])
    if not p.get("order"):
        used=list(dict.fromkeys(x["section"] for x in rows))
        p["order"]=[k for k in dict.fromkeys([*ORDER,*used]) if k in used]
