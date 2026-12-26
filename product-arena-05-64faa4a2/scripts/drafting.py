"""Expand explicit run evidence and experimental design fields into editable prose."""
import re
from collections import defaultdict
from bindings import field, RUN, equivalent
from folio import save, norm

ZH={"steps":"方法步骤","setup":"实验设置","parameters":"运行参数","dataset":"数据与划分","controls":"对照设计",
    "reproducibility":"复现方式","limitations":"适用范围"}
LABEL={"learning_rate":"学习率","seed":"随机种子","batch_size":"批大小","epochs":"训练轮数",
       "repeats":"重复次数","optimizer":"优化器","train":"训练集","validation":"验证集","test":"测试集"}
def clean(x):
    return norm(x if x is not None else "").rstrip("。；. ;")

def bind_run(a,candidates):
    """Accept a single explicitly selected log record, refusing ambiguous or unbound runs."""
    spec=a.p.get("recorded_run")
    if not spec:
        return
    sid=spec.get("source")
    scope=norm(spec.get("scope") or "")
    a.fields("recorded_run",spec,"source scope keys")
    if not isinstance(sid,str):
        a.issue("recorded_run","use_one_source_id")
        return
    src=a.src.get(sid,{})
    run_ids={v.rstrip(".") for v in RUN.findall(src.get("text",""))}
    if run_ids!={scope}:
        a.issue("recorded_run","run_not_unique",{"expected":scope,"seen":sorted(run_ids)})
        return
    grouped=defaultdict(list)
    for entry in candidates:
        if entry["sid"]==sid and entry["kind"]=="log":
            grouped[entry["key"]].append(entry["literal"])
    parameters=a.p.setdefault("parameters",[])
    taken={field(item["key"]) for item in parameters}
    for k in spec.get("keys",[]):
        name=field(k)
        if name in taken:
            a.issue(name,"recorded_key_already_declared")
            continue
        vals=grouped.get(name,[])
        if not vals or any(not equivalent(v,vals[0]) for v in vals[1:]):
            a.issue(name,"log_value_not_unique",{"id":sid,"values":vals})
            continue
        literal=vals[0]
        if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?%?|[A-Za-z][A-Za-z0-9_+.-]*",literal):
            a.issue(name,"use_explicit_parameter",literal)
            continue
        measure={"scope":scope,"kind":"log","source":sid,"value":literal}
        originals=[{"scope":scope,"kind":"config","source":c["sid"],"value":c["literal"]}
                   for c in candidates if c["key"]==name and c["kind"]=="config" and
                   c["sid"] in spec.get("config_sources",[])]
        reason=f"The selected run log {sid} records {name} for {scope}."
        if originals:
            reason+=" Retain the linked configuration as proposed values only."
        parameters.append({"key":name,"observed":True,"observations":originals+[measure],"use":len(originals),
                           "decision":reason})
        taken.add(name)
        a.changes.append({"operation":"extract_from_run","field":name,"id":sid,"scope":scope,"value":literal})

def compose(a,observations,checks):
    p=a.p
    if not p.get("compose"):
        return []
    english=str(p.get("language","zh")).lower().startswith("en")
    if not english:
        p.setdefault("titles",ZH)
    marks=[]
    join=", " if english else "、"
    def label(k):
        return p.get("labels",{}).get(k,k.replace("_"," ") if english else LABEL.get(k,k))
    def coordinate(seq):
        if not english:
            return "、".join(seq)
        return " and ".join(seq) if len(seq)<=2 else ", ".join(seq[:-1])+", and "+seq[-1]
    def phrase(x):
        return clean(x)+("." if english else "。")
    def reserve(row,reason):
        row["missing"]=reason
        row["text"]=phrase(reason)
    for row in p.get("passages",[]):
        if clean(row.get("text")):
            continue
        item=row["id"]
        section=row["section"]
        slots=[]
        def get(k):
            slots.append(k)
            return clean(row.get(k))
        if row.get("missing"):
            row["text"]=phrase(row["missing"])
        elif section=="steps":
            inp,action,outcome=get("input"),get("action"),get("output")
            if inp and action and outcome:
                row["text"]=phrase(f"Using {inp}, we {action} to obtain {outcome}" if english else f"以{inp}为输入，{action}，得到{outcome}")
                if row.get("criterion"):
                    row["text"]+=(" " if english else "")+phrase(get("criterion"))
        elif section=="setup":
            env=get("environment")
            if env:
                row["text"]=phrase(f"The experiment ran on {env}" if english else f"实验使用 {env}")
        elif section=="parameters":
            run=p.get("recorded_run") or {}
            if run:
                row.setdefault("scope",run.get("scope"))
                row.setdefault("parameters",run.get("keys",[]))
            scope=get("scope")
            slots.append("parameters")
            pairs=[]
            for raw in row.get("parameters",[]):
                name=field(raw)
                chosen=observations.get(name,{}).get("selected")
                if not chosen or str(chosen.get("scope"))!=scope:
                    continue
                display=label(name)
                value=str(chosen.get("value",""))
                unit=chosen.get("unit") or ""
                shown=(value+" "+str(unit)).strip()
                if english:
                    if display in {"learning rate","batch size","seed","random seed"}:
                        pairs.append(f"a {display} of {shown}")
                    elif display=="repeats" and not unit:
                        pairs.append(shown+(" repetition" if shown=="1" else " repetitions"))
                    else:
                        pairs.append(f"{display} {shown}")
                else:
                    pairs.append(f"{display}为 {shown}")
            if pairs and len(pairs)==len(row.get("parameters",[])):
                desc=coordinate(pairs) if english or len(pairs)<2 else join.join(pairs[:-1])+"，"+pairs[-1]
                row["text"]=phrase(f"Run {scope} used {desc}" if english else f"运行 {scope} 的{desc}")
            else:
                reserve(row,"Confirm the effective parameters for this run" if english else "需确认本次运行采用的参数")
            if row.get("pending_fields") and not row.get("missing"):
                pending=join.join(row["pending_fields"])
                row["text"]+=(" " if english else "")+phrase(f"The following settings remain unconfirmed for this run — {pending}" if english else f"{pending}的实际取值仍需确认")
        elif section=="dataset":
            selected=[s for s in checks if row.get("dataset",s["dataset"])==s["dataset"]]
            slots.append("splits")
            if len(selected)==1:
                split=selected[0]
                name=split["dataset"]
                row["dataset"]=name
                row.setdefault("refs",split.get("refs"))
                counts=coordinate([f"{n} for "+{"train":"training","test":"testing","validation":"validation"}.get(k,label(k)) if english else f"{label(k)}为 {n} 条" for k,n in split["parts"].items()])
                if split.get("version") and split.get("total") is not None and counts:
                    version=split["version"]
                    amount=split["total"]
                    row["text"]=phrase(f"{name} ({version}) comprised {amount} records, with {counts}" if english else f"{name}（{version}）共有 {amount} 条记录，其中{counts}")
                    if row.get("allocation"):
                        row["text"]+=(" " if english else "")+phrase(get("allocation"))
            else:
                a.issue(item,"select_one_dataset")
        elif section=="controls":
            baseline,fixed,varied=get("baseline"),get("fixed"),get("varied")
            if baseline and fixed and varied:
                row["text"]=phrase(f"In the comparison with {baseline}, we held {fixed} constant and varied {varied}" if english else f"以{baseline}为基线，在{fixed}相同的条件下，比较{varied}")
                if row.get("evaluation"):
                    row["text"]+=(" " if english else "")+phrase(get("evaluation"))
        elif section=="reproducibility":
            command=row.get("command")
            pieces=[]
            if row.get("procedure"):
                pieces.append(phrase(get("procedure")))
            if command:
                slots.append("command")
                pins=a.pins(item,row.get("refs"))
                if isinstance(command,str) and any(command in e["quote"] for e in pins):
                    prefix="The recorded invocation was" if english else "记录中的运行命令为"
                    pieces.append(prefix+"\n\n    "+command.replace("\n","\n    "))
                else:
                    reserve(row,"Confirm the recorded command" if english else "请确认真实运行命令")
            if pieces:
                row["text"]="\n\n".join(pieces)
        elif section=="limitations":
            restriction,impact=get("condition"),get("impact")
            if restriction and impact:
                row["text"]=phrase(f"Because {restriction}, {impact}" if english else f"由于{restriction}，{impact}")
        if not clean(row.get("text")):
            a.issue(item,"missing_composition_fields",slots)
            reserve(row,"Verify source material for this section" if english else "请补充本段原始记录")
        marks.append({"operation":"compose_passage","id":item,"fields":slots,"pending":bool(row.get("missing"))})
    a.changes.extend(marks)
    expanded={k:v for k,v in p.items() if k not in ("compose","recorded_run","runs","design")}
    save(a.work/"expanded_methods.json",expanded)
    return marks
