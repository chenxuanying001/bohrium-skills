"""Compile exact, scoped references against the current inventory without guessing."""
from collections import defaultdict
import json
from pathlib import Path
from folio import records, save
from evidence_scope import Scope

KEYS=("file","source_id","paragraph_id","pointer","page","line")


def where(row,k):
    return row.get(k,row["loc"].get(k))


def reference(row):
    return {k:where(row,k) for k in KEYS if where(row,k) is not None}


def catalog(work):
    rows=records(work)
    out=Scope(rows).enrich(rows)
    refs=[dict(current_id=x["id"],locator=reference(x),preview=x["text"][:160]) for x in out.values()]
    save(work/"locators.jsonl","".join(json.dumps(r,ensure_ascii=False)+"\n" for r in refs))
    print(json.dumps({"entries":len(refs),"note":"Copy locator, add an exact quote from the source."}))


class Resolver:
    def __init__(self,src):
        self.src=src
        self.buckets=defaultdict(set)
        for sid,r in src.items():
            for k,v in reference(r).items():
                self.buckets[k,str(v)].add(sid)

    def resolve(self,ref):
        if not isinstance(ref,dict):
            return ref,None
        keys=[k for k in KEYS if k in ref]
        if not keys:
            return ref,None
        options=[self.buckets[k,str(ref[k])] for k in keys]
        if ref.get("id") is not None:
            options.append({str(ref["id"])})
        hits=set.intersection(*options)
        quote=ref.get("quote")
        if not ref.get("id") and (not isinstance(quote,str) or not quote.strip()):
            return None,"locator_needs_exact_quote"
        if quote is not None:
            if not isinstance(quote,str) or not quote:
                return None,"locator_needs_exact_quote"
            hits={sid for sid in hits if quote in self.src[sid]["text"]}
        if len(hits)!=1:
            return None,("ambiguous_locator" if hits else "locator_not_found")
        sid=next(iter(hits))
        text=self.src[sid]["text"]
        if quote and "start" not in ref and text.find(quote)!=text.rfind(quote):
            return None,"ambiguous_offset"
        return {**ref,"id":sid},None


def bind(a,items):
    resolver=Resolver(a.src)
    for item in items:
        if not isinstance(item,dict) or not item.get("refs"):
            continue
        locs=item["refs"]
        resolved=[]
        for ref in (locs if isinstance(locs,list) else [locs]):
            hit,problem=resolver.resolve(ref)
            if problem:
                a.issue(item.get("id",item.get("paper","refs")),problem,ref)
                # Preserve a per-record validation failure, even if a sibling was valid.
                resolved.append({"id":"UNRESOLVED_"+problem})
            else:
                resolved.append(hit)
                if isinstance(hit,dict) and "id" in hit and not ref.get("id"):
                    a.changes.append({"operation":"resolve_exact_reference","selected":hit["id"],
                                      "item":item.get("id"),"locator":{k:hit[k] for k in KEYS if k in hit}})
        item["refs"]=resolved


if __name__=="__main__":
    import sys
    if len(sys.argv)!=2:
        raise SystemExit("python -B scripts/locators.py WORK")
    catalog(Path(sys.argv[1]))
