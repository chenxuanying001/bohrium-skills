"""Non-destructive exact-span edits for an audited TeX project."""
from collections import defaultdict
from hashlib import sha256
from pathlib import PurePosixPath
import re

def apply(files, edits):
    """Resolve every anchor in the same original bytes, before staging any output."""
    if not isinstance(edits,list) or not edits:
        raise ValueError("provide a nonempty array of edits")
    plan=defaultdict(list)
    ledger=[]
    seen=set()
    for index,row in enumerate(edits,1):
        if not isinstance(row,dict) or set(row)-{"id","file","old","new","basis","line","sha256"}:
            raise ValueError(f"edit {index}: invalid record or unknown field")
        for key in ("id","file","old","new","basis"):
            if not isinstance(row.get(key),str) or (key!="new" and not row[key].strip()):
                raise ValueError(f"edit {index}: expected text for {key}")
        name=row["file"]
        ident=row["id"]
        if ident in seen or row["new"]==row["old"]:
            raise ValueError(f"edit {index}: repeated id or no change")
        seen.add(ident)
        if name not in files or PurePosixPath(name).suffix.lower() not in {".tex",".ltx",".bib",".cls",".sty",".table",".pdf_tex",".bst"}:
            raise ValueError(f"{ident}: target must be a listed project source")
        if "line" in row and (type(row["line"])!=int or row["line"]<1):
            raise ValueError(f"{ident}: line starts at one")
        data=files[name]
        digest=sha256(data).hexdigest()
        if "sha256" in row and row["sha256"]!=digest:
            raise ValueError(f"{ident}: stale file hash")
        # Match UTF-8 without normalizing spaces or disturbing other lines.
        data.decode("utf-8-sig")
        def encode(value):
            s=value.replace("\r\n","\n")
            return (s.replace("\n","\r\n") if b"\r\n" in data else s).encode("utf8")
        old=encode(row["old"])
        new=encode(row["new"])
        found=[]
        start=0
        while True:
            pos=data.find(old,start)
            if pos<0:break
            start=pos+1
            line=data.count(b"\n",0,pos)+1 if "line" in row else None
            if line==row.get("line"):
                found.append(pos)
                if len(found)>1:break
        if len(found)!=1:
            raise ValueError(f"{ident}: no unique match in {name}. Extend old text or give its original line.")
        start=found[0]
        line=data.count(b"\n",0,start)+1
        proof=dict(id=ident,file=name,line=line,basis=row["basis"],before=row["old"],after=row["new"],original_sha256=digest)
        ledger.append(proof)
        plan[name].append((start,start+len(old),new,proof))
    replacements={}
    for name,operations in plan.items():
        data=files[name]
        out=bytearray()
        last=0
        for a,b,new,proof in sorted(operations,key=lambda r:r[0]):
            if a<last:
                raise ValueError(f"overlapping edits in {name}")
            out.extend(data[last:a])
            proof["revised_line"]=out.count(b"\n")+1
            out.extend(new)
            last=b
        out.extend(data[last:])
        replacements[name]=bytes(out)
    return replacements,ledger

# Compare only corresponding, fully resolved references. Do not turn a genuine
# missing-key repair into an alert. Structural rewrites remain in changes.diff.
TOKEN=re.compile(r"\\(?P<cmd>(?:[cC]|eq|auto|page|name|v|V)?ref|[a-zA-Z]*cite\w*)\*?\s*(?P<note>(?:\[[^\]]*\]\s*){0,2})\{(?P<keys>[^{}]+)\}")

def targets(text,info):
    groups=defaultdict(list)
    for m in TOKEN.finditer(text):
        family="citation" if "cite" in m["cmd"] else "reference"
        keys=[x.strip() for x in m["keys"].split(",")]
        if keys==["*"]:continue
        domain=info["bibliography_keys"] if family=="citation" else info["labels"]
        groups[family].append((all(k in domain for k in keys),
            dict(line=text.count("\n",0,m.start())+1,value=" ".join(m[0].split())),
            (tuple(sorted(keys)),re.sub(r"\s+","",m["note"]))))
    return groups

def changed_targets(name,old,new,old_info,new_info):
    a,b=targets(old,old_info),targets(new,new_info)
    for kind,group in a.items():
        if len(group)!=len(b[kind]):continue
        for n,(left,right) in enumerate(zip(group,b[kind]),1):
            if left[0] and right[0] and left[2]!=right[2]:
                yield (name,kind,"target",n),dict(file=name,**left[1]),dict(file=name,**right[1])
