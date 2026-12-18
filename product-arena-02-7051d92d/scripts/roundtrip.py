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

def take_batch(work,plan,translation,limit,budget):
    if limit<=0 or budget<=0:
        raise ValueError("positive --limit and --chars required")
    rows,original=seeded(work,plan,translation)
    selected=[]
    used=0
    for entry in original:
        r=rows[entry["id"]]
        if r.get("after","").strip():
            continue
        if len(selected)>=limit or (selected and used+len(r["before"])>budget):
            break
        selected.append(r)
        used+=len(r["before"])
    pending=sum(not r.get("after","").strip() for r in rows.values())
    return {**anchor(work,plan),"terms":plan.get("terms",{}),"pending":pending,
            "selected_ids":[r["id"] for r in selected],"rows":selected}

def verify(work,plan,obj):
    if not isinstance(obj,dict) or any(obj.get(k)!=v for k,v in anchor(work,plan).items()):
        raise ValueError("inventory or plan changed since this review began")
    if obj.get("terms")!=plan.get("terms",{}):
        raise ValueError("edit terminology in the master plan, then request a fresh batch")

def merge(work,plan,obj,translation):
    verify(work,plan,obj)
    rows,_=seeded(work,plan,translation)
    edits=index(obj["rows"])
    if not edits or list(edits)!=obj.get("selected_ids"):
        raise ValueError("empty batch or changed row selection")
    applied=0
    for k,edit in edits.items():
        previous=rows.get(k)
        if previous is None or previous.get("after","").strip():
            raise ValueError("unknown or already filled id "+k)
        if any(edit.get(name)!=previous.get(name) for name in set(edit)|set(previous) if name not in EDIT_FIELDS):
            raise ValueError("source, position, context or lock changed at "+k)
        if not all(isinstance(edit.get(name,""),str) for name in EDIT_FIELDS):
            raise ValueError("editing fields must be strings")
        if not edit.get("after","").strip():
            continue
        if edit["after"].strip()!=previous["before"].strip() and (
                not edit.get("reason","").strip() or (not translation and not edit.get("kind","").strip())):
            raise ValueError("explain the modification at "+k)
        previous.update({name:edit[name] for name in EDIT_FIELDS if name in edit})
        applied+=1
    if not applied:
        raise ValueError("no filled rows")
    return {"added":applied,"pending":sum(not r.get("after","").strip() for r in rows.values())}

def review_digest(rows):
    return fingerprint([{k:r.get(k) for k in ("id","review_codes","source")} for r in rows])

def choices(a,aligned):
    signals={}
    for finding in a.issues:
        signals.setdefault(finding["item"],set()).add(finding["code"])
    decisions=[]
    for row in aligned:
        if row["before"]==row["after"]:
            continue
        item={k:row.get(k) for k in ("id","before","after","kind","reason","uncertainty")}
        item.update(source={k:row["source"][k] for k in ("id","file","loc","start","end")},
                    review_codes=sorted(signals.get(row["id"],())),
                    decision="keep",note="")
        decisions.append(item)
    return {**anchor(a.work,a.p),"terms":a.p.get("terms",{}),
            "review_digest":review_digest(decisions),"rows":decisions}

def decide(work,plan,obj):
    from alignment import units
    verify(work,plan,obj)
    src=records(work)
    if plan.get("source_snapshot") and plan["source_snapshot"]!=obj["source_snapshot"]:
        raise ValueError("plan snapshot does not match source")
    original=units(src,plan.get("scope",list(src)),plan.get("sentences",True))
    rows=index(plan["rows"])
    if set(rows)!={x["id"] for x in original}:
        raise ValueError("resolve missing or extra rows before deciding")
    edits=index(obj["rows"])
    if obj.get("review_digest")!=review_digest(obj["rows"]):
        raise ValueError("review order, evidence or warning codes changed, generate a fresh review")
    changed={}
    for x in original:
        before=x["before"]
        r=rows[x["id"]]
        revised=r.get("after","").strip()
        if not revised or r.get("before",before)!=before:
            raise ValueError("resolve unfilled or stale row at "+x["id"])
        if revised!=before.strip():
            changed[x["id"]]=before
    if set(edits)!=set(changed):
        raise ValueError("incomplete or extra decision ids")
    reverted=[]
    staged={}
    for k,edit in edits.items():
        r=rows[k]
        if edit.get("before")!=changed[k] or edit.get("after","").strip()!=r["after"].strip():
            raise ValueError("decision text changed at "+k)
        if any(edit.get(field)!=r.get(field, "" if field!="uncertainty" else None) for field in ("kind","reason","uncertainty")):
            raise ValueError("decision context changed at "+k)
        if edit.get("decision") not in ("keep","revert"):
            raise ValueError("use keep or revert")
        if edit["decision"]=="revert":
            note=edit.get("note","").strip()
            if not note:
                raise ValueError("give a reason for reverting "+k)
            staged[k]={"reverted":{"after":r["after"],"kind":r.get("kind",""),
                                    "reason":r.get("reason",""),"note":note},
                       "after":changed[k],"kind":"reverted","reason":note}
            reverted.append(k)
        elif edit.get("note","").strip():
            staged[k]={"decision_note":edit["note"].strip()}
    for k,updated in staged.items():
        if "reverted" in updated:
            rows[k].pop("decision_note",None)
        rows[k].update(updated)
    return {"reverted":reverted,"kept":len(changed)-len(reverted)}

def main(translation):
    parser=argparse.ArgumentParser(description=__doc__)
    choices=("next","merge") if translation else ("next","merge","decide")
    parser.add_argument("command",choices=choices)
    parser.add_argument("work",type=Path)
    parser.add_argument("plan",type=Path)
    parser.add_argument("file",type=Path)
    parser.add_argument("new_plan",nargs="?",type=Path)
    parser.add_argument("--limit",type=int,default=8)
    parser.add_argument("--chars",type=int,default=3600)
    opts=parser.parse_args()
    try:
        plan=load(opts.plan)
        if opts.command=="next":
            if opts.new_plan is not None:
                parser.error("next takes work, plan and one new batch path")
            dest=opts.file
            payload=take_batch(opts.work,plan,translation,opts.limit,opts.chars)
            report={"pending":payload["pending"],"selected":payload["selected_ids"]}
        else:
            if not opts.new_plan:
                parser.error("specify a new plan path for the edited copy")
            dest=opts.new_plan
            packet=load(opts.file)
            report=(merge(opts.work,plan,packet,translation) if opts.command=="merge" else decide(opts.work,plan,packet))
            payload=plan
        if dest.exists():
            parser.error("choose a new path to preserve the earlier version")
        save(dest,payload)
        print(json.dumps(report,ensure_ascii=False))
    except (OSError,KeyError,ValueError,TypeError,AttributeError) as exc:
        parser.error(str(exc))
