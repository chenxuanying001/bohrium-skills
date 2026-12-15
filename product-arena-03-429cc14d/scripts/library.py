"""Offline import of common exported bibliography records. Always compare with raw rows."""
import json,re,sys
from pathlib import Path
from collections import defaultdict
from folio import load,save,records,norm,key

def doi(text):
    if not text:
        return ""
    raw=re.sub(r"(?i)^\s*(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)","",text).strip()
    return raw.casefold().rstrip(".,;")

def bibtex(text):
    for item in re.split(r"(?m)(?=^\s*@\w+\s*[{(])",text):
        m=re.match(r"(?is)\s*@(\w+)\s*[{(]\s*([^,\s]+)\s*,",item)
        if not m or m.group(1).lower() in ("comment","string","preamble"):
            continue
        result={"id":m.group(2),"kind":m.group(1).lower()}
        pos=m.end()
        while pos<len(item):
            fld=re.match(r"[\s,]*(\w+)\s*=\s*",item[pos:])
            if not fld:
                break
            pos+=fld.end()
            if pos>=len(item):
                break
            char=item[pos]
            if char in '{"':
                depth,start=1,pos+1
                pos+=1
                while pos<len(item) and depth:
                    c=item[pos]
                    if c=="\\":
                        pos+=2
                        continue
                    if char=='"':
                        if c=='"':
                            depth-=1
                    else:
                        depth+=(c=="{")-(c=="}")
                    pos+=1
                value=item[start:pos-1]
            else:
                end=re.search(r"[,})\n]",item[pos:])
                value=item[pos:pos+end.start()] if end else item[pos:]
                pos+=len(value)
            field=fld.group(1).lower()
            result[field]=norm(value)
        yield result

def ris(text):
    record={}
    names={"TI":"title","T1":"title","ID":"id","PY":"year","Y1":"year","JO":"journal","JF":"journal","T2":"journal","DO":"doi","VL":"volume","IS":"number","SP":"pages","EP":"endpage"}
    for line in text.splitlines()+["ER  - "]:
        match=re.match(r"^([A-Z0-9]{2})\s+-\s*(.*)",line)
        if not match:
            continue
        tag,v=match.groups()
        if tag=="ER" and record:
            if "endpage" in record:
                record["pages"]=record.get("pages","")+"-"+record.pop("endpage")
            yield record
            record={}
        elif tag in ("AU","A1"):
            record["author"]=" and ".join(filter(None,[record.get("author"),v]))
        elif tag in names:
            record[names[tag]]=v.split("/")[0] if tag in ("PY","Y1") else v

def catalog(work):
    files=defaultdict(list)
    for sid,r in records(work).items():
        files[r["file"]].append(r)
    items=[]
    for name,rows in files.items():
        ext=Path(name).suffix.lower()
        txt="\n".join(r["text"] for r in rows)
        if ext in (".bib",".bibtex",".ris"):
            parsed=ris(txt) if ext==".ris" else bibtex(txt)
            for n,x in enumerate(parsed,1):
                fields=[norm(v) for v in x.values() if len(str(v))>=4]
                refs=[r["id"] for r in rows if any(f in r["text"] for f in fields)]
                x.setdefault("id","R"+str(len(items)+1))
                x.update(file=name,refs=refs)
                items.append(x)
        elif ext==".json":
            group=defaultdict(dict)
            for r in rows:
                ptr=r["loc"]["pointer"].strip("/").split("/")
                if ptr[0] in ("items","references","records"):
                    ptr=ptr[1:]
                if not ptr:
                    continue
                idx=ptr.pop(0) if ptr[0].isdigit() else "0"
                if not ptr:
                    continue
                field=ptr[0]
                obj=group[idx]
                if field=="author" and ptr[-1] in ("family","given"):
                    obj.setdefault("_names",{}).setdefault(ptr[1],{})[ptr[-1]]=r["text"]
                elif field=="issued" and ptr[-1]=="0":
                    obj["year"]=r["text"]
                elif field in ("id","title","volume","page","DOI","container-title","year"):
                    obj[{"DOI":"doi","container-title":"journal","page":"pages"}.get(field,field)]=r["text"]
                else:
                    continue
                obj.setdefault("refs",[]).append(r["id"])
            for obj in group.values():
                if "title" not in obj:
                    continue
                obj["author"]=" and ".join(", ".join(v.get(f,"") for f in ("family","given")).strip(", ") for v in obj.pop("_names",{}).values())
                obj.setdefault("id","R"+str(len(items)+1))
                items.append(dict(obj,file=name))
    save(Path(work)/"catalog.json",items)
    print(len(items),"candidate records, confirm all anchors and versions")

if __name__=="__main__":
    catalog(Path(sys.argv[1]))
