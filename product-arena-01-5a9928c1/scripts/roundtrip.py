"""Bounded batches anchored to a source inventory and a particular editable plan."""
import argparse, json
from pathlib import Path
from folio import records, load, save, sha

def fingerprint(value):
    return sha(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")))

def anchor(work,plan):
    return {"source_snapshot":sha((Path(work)/"sources.jsonl").read_bytes()),"plan_id":fingerprint(plan)}

EDIT_FIELDS=("after","reason","kind","uncertainty","verbatim_reason")
def index(rowset):
    if not isinstance(rowset,list):
        raise ValueError("rows must be an array")
    rows={}
    for r in rowset:
        if not isinstance(r,dict) or not isinstance(r.get("id"),str) or not r["id"].strip() or r["id"] in rows:
            raise ValueError("missing or duplicate row id")
        rows[r["id"]]=r
    return rows

def seeded(work,plan,translation):
    from alignment import units
    src=records(work)
    scope=plan.get("scope",list(src))
    if not scope or len(scope)!=len(set(scope)):
        raise ValueError("need a nonempty scope with unique source ids")
    original=units(src,scope,plan.get("sentences",not translation))
    rows=index(plan["rows"])
    if set(rows)!={x["id"] for x in original}:
        raise ValueError("plan does not cover the selected range exactly")
    if plan.get("source_snapshot")!=sha((work/"sources.jsonl").read_bytes()):
        raise ValueError("reseed from the current inventory before batching")
    for original_row in original:
        row=rows[original_row["id"]]
        for name in ("before","source","start"):
            if row.get(name)!=original_row[name]:
                raise ValueError("source or location changed at "+row["id"])
    return rows,original

def translated(row):
    value=row.get("after","")
    return isinstance(value,str) and bool(value.strip()) and not any(
        mark in value for mark in ("[待核原文]","⟦","[TODO]","{{TERM","待翻译","[MISSING]"))

def take_batch(work,plan,translation,limit,budget,retry=False):
    if type(limit)!=int or type(budget)!=int or type(retry)!=bool or limit<=0 or budget<=0:
        raise ValueError("positive limits and a boolean retry flag required")
    rows,original=seeded(work,plan,translation)
    src=records(work)
    pending=[r["id"] for r in original if not translated(rows[r["id"]])]
    deferred=[i for i in pending if rows[i].get("deferred_reason")]
    delayed=set(deferred)
    selected=[]
    used=0
    context={}
    for i,entry in enumerate(original):
        sid=entry["source"]
        rid=entry["id"]
        r=rows[rid]
        if translated(r) or (rid in delayed)!=retry:
            continue
        if len(selected)>=limit or (selected and used+len(r["before"])>budget):
            break
        prior=None
        if i and src[original[i-1]["source"]]["file"]==src[sid]["file"]:
            prev=rows[original[i-1]["id"]]
            if translated(prev):
                prior={"id":prev["id"],"end":prev["after"][-240:]}
        context[rid]={"file":src[sid]["file"],"loc":src[sid]["loc"],"previous_target":prior}
        selected.append(dict(r))
        used+=len(r["before"])
    return {**anchor(work,plan),"terms":plan.get("terms",{}),"pending":len(pending),
            "deferred_ids":deferred,"context":context,
            "selection":{"limit":limit,"budget":budget,"retry":retry},
            "selected_ids":[r["id"] for r in selected],"rows":selected}

def verify(work,plan,obj):
    if not isinstance(obj,dict) or any(obj.get(k)!=v for k,v in anchor(work,plan).items()):
        raise ValueError("inventory or plan changed since this review began")
    if obj.get("terms")!=plan.get("terms",{}):
        raise ValueError("edit terminology in the master plan, then request a fresh batch")

def merge(work,plan,obj,translation):
    verify(work,plan,obj)
    selection=obj.get("selection")
    if not isinstance(selection,dict) or set(selection)!={"limit","budget","retry"}:
        raise ValueError("request a fresh batch with its selection settings")
    expected=take_batch(work,plan,translation,**selection)
    if any(obj.get(name)!=v for name,v in expected.items() if name!="rows"):
        raise ValueError("selection or source context changed, request a fresh batch")
    rows=index(plan["rows"])
    edits=index(obj["rows"])
    if not edits or list(edits)!=expected["selected_ids"]:
        raise ValueError("empty batch or changed row selection")
    staged={}
    deferred=[]
    for k,edit in edits.items():
        previous=rows.get(k)
        if previous is None or translated(previous):
            raise ValueError("unknown or already filled id "+k)
        if any(edit.get(name)!=previous.get(name) for name in set(edit)|set(previous) if name not in EDIT_FIELDS):
            raise ValueError("source, position, context or lock changed at "+k)
        if not all(isinstance(edit.get(name,""),str) for name in EDIT_FIELDS):
            raise ValueError("editing fields must be strings")
        if not edit.get("after","").strip():
            note=edit.get("uncertainty","").strip()
            if note:
                staged[k]=dict(previous,after="",deferred_reason=note,uncertainty="")
                deferred.append(k)
            continue
        if not translated(edit):
            raise ValueError("leave uncertain text blank and give the reason in uncertainty at "+k)
        if edit["after"].strip()!=previous["before"].strip() and not edit.get("reason","").strip():
            raise ValueError("explain the modification at "+k)
        updated=dict(previous)
        updated.update({name:edit[name] for name in EDIT_FIELDS if name in edit})
        if "deferred_reason" in updated:
            updated["previous_deferral"]=updated.pop("deferred_reason")
        staged[k]=updated
    if not staged:
        raise ValueError("no filled or explicitly deferred rows")
    for k,item in staged.items():
        rows[k].clear()
        rows[k].update(item)
    return {"added":len(staged)-len(deferred),"deferred_now":deferred,
            "pending":sum(not translated(r) for r in rows.values())}

def main(translation):
    parser=argparse.ArgumentParser(description=__doc__)
    choices=("next","merge")
    parser.add_argument("command",choices=choices)
    parser.add_argument("work",type=Path)
    parser.add_argument("plan",type=Path)
    parser.add_argument("file",type=Path)
    parser.add_argument("new_plan",nargs="?",type=Path)
    parser.add_argument("--limit",type=int,default=8)
    parser.add_argument("--chars",type=int,default=3600)
    parser.add_argument("--retry-deferred",action="store_true")
    opts=parser.parse_args()
    if opts.retry_deferred and opts.command!="next":
        parser.error("use --retry-deferred when requesting a batch")
    try:
        plan=load(opts.plan)
        if opts.command=="next":
            if opts.new_plan is not None:
                parser.error("next takes work, plan and one new batch path")
            dest=opts.file
            payload=take_batch(opts.work,plan,translation,opts.limit,opts.chars,opts.retry_deferred)
            report={"pending":payload["pending"],"selected":payload["selected_ids"],"deferred_ids":payload["deferred_ids"]}
        else:
            if not opts.new_plan:
                parser.error("specify a new plan path for the edited copy")
            dest=opts.new_plan
            packet=load(opts.file)
            report=merge(opts.work,plan,packet,translation)
            payload=plan
        if dest.exists():
            parser.error("choose a new path to preserve the earlier version")
        save(dest,payload)
        print(json.dumps(report,ensure_ascii=False))
    except (OSError,KeyError,ValueError,TypeError,AttributeError) as exc:
        parser.error(str(exc))
