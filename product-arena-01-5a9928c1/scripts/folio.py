"""Offline evidence inventory. Use real input coordinates, not generated answer text."""
from __future__ import annotations
import argparse, csv, hashlib, json, re, shutil, sys, zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from collections import Counter, defaultdict

def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))

def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name("." + path.name + ".writing")
    pending.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)+"\n", encoding="utf8")
    pending.replace(path)

def sha(content):
    return hashlib.sha256(content if isinstance(content, bytes) else content.encode()).hexdigest()

def norm(x):
    return " ".join(str(x).split())

def key(x):
    return norm(x).casefold()

def linearize(value, ptr=""):
    if isinstance(value, (dict,list)):
        for name, sub in (value.items() if isinstance(value,dict) else enumerate(value)):
            part = str(name).replace("~","~0").replace("/","~1")
            yield from linearize(sub, ptr+"/"+part)
    elif value is not None and str(value).strip():
        yield {"pointer":ptr or "/"}, str(value)

def pdf(path, problems):
    try:
        import fitz
    except ImportError:
        fitz = None
    if fitz is not None and hasattr(fitz,"open"):
        with fitz.open(path) as doc:
            if doc.needs_pass:
                raise ValueError("encrypted file, authorized readable copy needed")
            for page in doc:
                number = page.number+1
                blocks = [b for b in page.get_text("blocks") if b[6]==0 and b[4].strip()]
                w = page.rect.width
                left = [b for b in blocks if b[2]<w*.545 and b[0]<w*.30]
                right = [b for b in blocks if b[0]>w*.455 and b[2]>w*.70]
                dual = min(len(left),len(right)) >= 2 and max([b[2] for b in left],default=0)<min([b[0] for b in right],default=w)
                barriers = sorted(b[1] for b in blocks if dual and b[0]<w*.35 and b[2]>w*.65)
                def order(b):
                    if not dual:
                        return b[1], b[0]
                    return (sum(y<b[1] for y in barriers),int(b in right),b[1],b[0])
                if not blocks:
                    problems.append({"page":number,"reason":"no text layer, inspect rendered page or OCR"})
                if dual:
                    problems.append({"page":number,"reason":"verify column order at spanning figures","kind":"review"})
                for i,b in enumerate(sorted(blocks,key=order),1):
                    yield {"page":number,"block":i,"bbox":[round(x,2) for x in b[:4]],"backend":"fitz"},b[4].strip()
        return
    try:
        from pypdf import PdfReader
        reader = PdfReader(path)
        for i,page in enumerate(reader.pages,1):
            txt = page.extract_text() or ""
            if not txt.strip():
                problems.append({"page":i,"reason":"check scan or empty page"})
            for n,line in enumerate(txt.splitlines(),1):
                yield {"page":i,"line":n,"backend":"pypdf"},line
        problems.append({"kind":"review","reason":"check PDF reading order in original"})
        return
    except ImportError:
        pass
    import subprocess
    if not shutil.which("pdftotext"):
        raise RuntimeError("need PyMuPDF, pypdf or pdftotext")
    txt = subprocess.run(["pdftotext","-layout",str(path.resolve()),"-"],capture_output=True,check=True,timeout=90).stdout.decode("utf8","replace")
    for i,pg in enumerate(txt.split("\f"),1):
        for n,line in enumerate(pg.splitlines(),1):
            yield {"page":i,"line":n,"backend":"poppler"},line
    problems.append({"kind":"review","reason":"check page breaks and empty scans"})

def segments(path, problems):
    ext = path.suffix.lower()
    if ext == ".pdf":
        yield from pdf(path,problems)
    elif ext in (".docx",".pptx"):
        with zipfile.ZipFile(path) as z:
            names = [x for x in z.namelist() if re.fullmatch(r"word/(?:document|footnotes|endnotes|header\d+|footer\d+)\.xml|ppt/slides/slide\d+\.xml",x)]
            for file in sorted(names,key=lambda x:int((re.findall(r"\d+",x) or [0])[0])):
                xml = ET.fromstring(z.read(file))
                for n,para in enumerate(xml.iterfind(".//{*}p"),1):
                    yield {"part":file,"paragraph":n},"".join(t.text or "" for t in para.iterfind(".//{*}t"))
            problems.append({"kind":"review","reason":"inspect equations, tables, tracked changes and drawings in document"})
    elif ext in (".xlsx",".xlsm"):
        import openpyxl
        book = openpyxl.load_workbook(path,read_only=True,data_only=False)
        for sheet in book:
            for cells in sheet:
                parts = [f"{x.coordinate}={x.value}" for x in cells if x.value is not None]
                if parts:
                    yield {"sheet":sheet.title,"row":next(x.row for x in cells if x.value is not None)}," | ".join(parts)
        book.close()
    elif ext in (".json",".ipynb"):
        data = load(path)
        if path.name=="case.json" and isinstance(data,dict):
            data = {k:v for k,v in data.items() if k not in ("output_contract","case_id","rubric","instructions","task")}
        yield from linearize(data)
    elif ext in (".csv",".tsv"):
        with path.open(encoding="utf-8-sig",newline="") as f:
            for i,row in enumerate(csv.reader(f,delimiter="\t" if ext==".tsv" else ","),1):
                yield {"record":i}, " | ".join(row)
    elif ext in ".txt .md .rst .tex .ltx .log .in .bib .bibtex .ris .enw .bbl .cls .bst .sty .yaml .yml .py .r .sh .ini .cfg .conf .toml .jsonl .html .xml .c .cpp .m .jl .out .text .ts .js .tsv .sql .rtf .org".split() or not ext:
        for i,line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(),1):
            yield {"line":i},line
    else:
        raise ValueError("inspect separately, unsupported media")

def inventory(inp, work):
    base = inp if inp.is_dir() else inp.parent
    if base.resolve()==work.resolve():
        raise ValueError("keep sources separate from work files")
    rows,files,warnings=[],[],[]
    paths = sorted(inp.rglob("*")) if inp.is_dir() else [inp]
    for path in paths:
        if not path.is_file() or path.is_symlink() or work.resolve() in path.resolve().parents:
            continue
        name = path.relative_to(base).as_posix()
        if name=="task.md" or any(p.startswith(".") for p in Path(name).parts):
            continue
        problems = []
        n = len(rows)
        try:
            digest = sha(path.read_bytes())
            files.append({"file":name,"sha256":digest,"bytes":path.stat().st_size})
            for loc,txt in segments(path,problems):
                if not txt.strip():
                    continue
                if "\ufffd" in txt or re.search(r"\(cid:\d+\)",txt):
                    problems.append({"loc":loc,"reason":"unreliable characters"})
                idx="S"+str(len(rows)+1).zfill(5)
                rows.append({"id":idx,"file":name,"loc":loc,"text":txt,"source_sha256":digest})
        except Exception as e:
            problems.append({"reason":type(e).__name__+" "+str(e)[:240]})
        if len(rows)==n and not problems:
            problems.append({"reason":"no readable segments"})
        warnings += [dict(p,file=name) for p in problems]
    save(work/"sources.jsonl","".join(json.dumps(x,ensure_ascii=False)+"\n" for x in rows))
    save(work/"map.tsv","".join(f"{r['id']}\t{r['file']}\t{json.dumps(r['loc'],ensure_ascii=False)}\t{norm(r['text'])}\n" for r in rows))
    save(work/"inventory.json",{"index_sha256":sha((work/"sources.jsonl").read_bytes()),"files":files,"warnings":warnings,"count":len(rows)})
    print(json.dumps({"files":len(files),"segments":len(rows),"inspect":len(warnings),"inventory":str(work/"inventory.json")},ensure_ascii=False))

def records(work):
    return {x["id"]:x for x in map(json.loads,(Path(work)/"sources.jsonl").read_text(encoding="utf8").splitlines())}


class Audit:
    def __init__(self,work,plan,out):
        self.src = records(work)
        self.work=Path(work)
        self.p = load(plan)
        self.out = Path(out)
        self.out.mkdir(parents=True,exist_ok=True)
        self.issues = []
        self.used = {}
        self.changes = []
        inventory = load(Path(work)/"inventory.json")
        self.warnings = inventory["warnings"]
        if inventory.get("index_sha256") and inventory["index_sha256"] != sha((Path(work)/"sources.jsonl").read_bytes()):
            self.issue("input","source_index_changed","Re-index original materials before reusing anchors.")
        if not self.src:
            self.issue("input","empty_inventory")
        if self.p.get("source_snapshot") and self.p["source_snapshot"] != sha((Path(work)/"sources.jsonl").read_bytes()):
            self.issue("input","changed_inventory")

    def issue(self,item,code,detail=None,level="error"):
        self.issues.append({"item":item,"code":code,"detail":detail,"level":level})

    def pins(self,item,refs,required=True):
        if isinstance(refs,(str,dict)):
            refs=[refs]
        if not isinstance(refs,list):
            refs=[]
        hits=[]
        for entry in refs:
            spec = entry if isinstance(entry,dict) else {"id":entry}
            sid = str(spec.get("id",""))
            r = self.src.get(sid)
            if not r:
                self.issue(item,"unknown_source",sid)
                continue
            t = r["text"]
            q = spec.get("quote",t)
            if not isinstance(q,str) or not q.strip() or q not in t:
                self.issue(item,"quote_mismatch",sid)
                continue
            start = spec.get("start",t.find(q))
            if not isinstance(start,int) or start<0 or t[start:start+len(q)]!=q:
                self.issue(item,"bad_offset",sid)
                continue
            if t.count(q)>1 and "start" not in spec:
                self.issue(item,"ambiguous_quote",sid,"review")
            if spec.get("sha256") and spec["sha256"]!=r["source_sha256"]:
                self.issue(item,"stale_source",sid)
                continue
            anchor={k:v for k,v in r.items() if k!="text"}
            anchor.update(quote=q,start=start,end=start+len(q))
            hits.append(anchor)
            self.used[sid]=r
        if required and not hits:
            self.issue(item,"no_valid_evidence")
        return hits

    def fields(self,item,obj,fields):
        for f in fields.split():
            if obj.get(f) in (None,"",[],{}):
                self.issue(item,"missing_field",f)

    def numbers(self,item,claim,pins):
        existing=Counter(numbers(" ".join(p["quote"] for p in pins)))
        missing=sorted(set(numbers(claim))-set(existing))
        if missing:
            self.issue(item,"unlinked_number",missing)

    def done(self,data,deliverables):
        digests = {}
        for name in deliverables:
            file=self.out/name
            if file.is_file():
                digests[name]=sha(file.read_bytes())
            else:
                self.issue("output","missing_artifact",name)
        errors=sum(i["level"]=="error" for i in self.issues)
        state = "partial" if errors else ("review" if self.issues or self.warnings else "checked")
        info={"state":state,"errors":errors,"flags":self.issues,"input_review":self.warnings,
              "sources":list(self.used.values()),"change_records":self.changes,
              "files":deliverables,"artifact_sha256":digests,"data":data}
        save(self.out/"audit.json",info)
        print(json.dumps({"state":state,"errors":errors,"flags":len(self.issues),"sources":len(self.used),"files":deliverables},ensure_ascii=False))
        return 2 if errors else 0

def numbers(text):
    return re.findall(r"(?<![A-Za-z0-9])(?:[+−-])?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?%?",str(text).replace("−","-"))

def write_csv(path,head,rows):
    with Path(path).open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(head)
        for row in rows:
            writer.writerow([("'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) and not re.fullmatch(r"[-+]\d+(?:\.\d+)?",v) else v) for v in row])

def run(fn):
    ap=argparse.ArgumentParser(description=fn.__doc__)
    ap.add_argument("work",type=Path)
    ap.add_argument("plan",type=Path)
    ap.add_argument("out",type=Path)
    a=ap.parse_args()
    raise SystemExit(fn(Audit(a.work,a.plan,a.out)))

def local_fields(node, root=None, seen=()):
    """Resolve local field definitions only. Preserve recursive or external references."""
    if root is None:
        root=node
    if not isinstance(node,dict):
        return node
    ref=node.get("$ref")
    if isinstance(ref,str) and ref.startswith("#/") and ref not in seen:
        target=root
        try:
            for seg in ref[2:].split("/"):
                target=target[seg.replace("~1","/").replace("~0","~")]
            if isinstance(target,dict):
                node={**local_fields(target,root,(*seen,ref)),**{k:v for k,v in node.items() if k!="$ref"}}
                seen=(*seen,ref)
        except (KeyError,TypeError):
            pass
    out=dict(node)
    if isinstance(node.get("properties"),dict):
        out["properties"]={k:local_fields(v,root,seen) for k,v in node["properties"].items()}
    if isinstance(node.get("items"),dict):
        out["items"]=local_fields(node["items"],root,seen)
    return out

def schema_of(c):
    # Some briefs use the compact {fields: [...], required: [...]} notation.
    if isinstance(c,dict) and ("fields" in c or "required_fields" in c) and "properties" not in c:
        inner=schema_of(c.get("fields",c.get("required_fields")))
        if isinstance(c.get("required"),list):
            inner["required"]=list(c["required"])
        if "additionalProperties" in c:
            inner["additionalProperties"]=c["additionalProperties"]
        return inner
    if isinstance(c,dict) and "$ref" in c:
        return local_fields(c)
    if isinstance(c,dict) and ("properties" in c or c.get("type")=="object" or "additionalProperties" in c):
        return local_fields(c)
    if isinstance(c,dict) and isinstance(c.get("required"),list) and set(c)<= {"required","optional","description"}:
        return {"type":"object","properties":{k:{} for k in c["required"]+c.get("optional",[])},"required":c["required"]}
    if isinstance(c,list):
        c={str(f.get("name",f.get("key","")) if isinstance(f,dict) else f):f if isinstance(f,dict) else {} for f in c}
    if isinstance(c,dict):
        props={}
        for k,d in c.items():
            if isinstance(d,dict):
                props[k]={x:v for x,v in d.items() if x not in ("name","key","required") or x=="required" and isinstance(v,list)}
            else:
                kind=key(d)
                kind={"list":"array","dict":"object","str":"string","bool":"boolean","int":"integer","float":"number"}.get(kind,kind)
                props[k]={"type":kind} if kind in ("string","number","integer","boolean","array","object") else {}
        return {"type":"object","properties":props,"required":[k for k,v in c.items() if not isinstance(v,dict) or v.get("required",True) is not False]}
    return {}

def simple_errors(v,s,loc="$"):
    if s is False:
        yield loc+" forbidden"
        return
    if not isinstance(s,dict):
        return
    kinds={"array":list,"object":dict,"number":(int,float),"integer":int,"string":str,"null":type(None),"boolean":bool}
    types=s.get("type",[])
    if isinstance(types,str):
        types=[types]
    if types and not any(isinstance(v,kinds.get(t,object)) and not (t in ("integer","number") and type(v)==bool) for t in types):
        yield loc+" wrong type "+str(types)
    if "enum" in s and v not in s["enum"]:
        yield loc+" out of enum"
    if "const" in s and v!=s["const"]:
        yield loc+" wrong constant"
    if isinstance(v,dict):
        props=s.get("properties",{})
        for f in s.get("required",[]):
            if f not in v:
                yield loc+" missing "+f
        for f,x in v.items():
            if s.get("additionalProperties") is False and f not in props:
                yield loc+" unexpected "+f
            yield from simple_errors(x,props.get(f,{}),loc+"."+f)
    if isinstance(v,list):
        if len(v)<s.get("minItems",0):
            yield loc+" too few elements"
        for i,x in enumerate(v):
            yield from simple_errors(x,s.get("items",{}),loc+"["+str(i)+"]")
    if isinstance(v,str):
        if len(v)<s.get("minLength",0):
            yield loc+" too short"
        if "maxLength" in s and len(v)>s["maxLength"]:
            yield loc+" too long"
    if isinstance(v,list):
        if "maxItems" in s and len(v)>s["maxItems"]:
            yield loc+" too many elements"
        if s.get("uniqueItems"):
            values={json.dumps(x,ensure_ascii=False,sort_keys=True) for x in v}
            if len(values)<len(v):
                yield loc+" duplicate elements"
    if type(v) in (int,float):
        if ("minimum" in s and v<s["minimum"]) or ("maximum" in s and v>s["maximum"]):
            yield loc+" numeric range"
    if isinstance(v,dict):
        if len(v)<s.get("minProperties",0):
            yield loc+" too few properties"

def check(case,result):
    source=load(case)
    payload=load(result)
    if not isinstance(payload,dict):
        print("result must be a JSON object")
        return 2
    identity=source.get("case_id",source.get("id"))
    schema=schema_of(source.get("output_contract"))
    errors=list(simple_errors(payload,schema))
    try:
        json.dumps(payload,allow_nan=False)
    except ValueError:
        errors.append("non-finite number")
    if identity is None:
        errors.append("missing case identifier in input")
    if "case_id" not in payload or payload["case_id"]!=identity or type(payload["case_id"])!=type(identity):
        errors.append("case_id missing, wrong value or wrong type")
    validator="basic"
    if schema and '"$ref"' not in json.dumps(schema):
        try:
            import jsonschema
            validator="jsonschema"
            cls=jsonschema.validators.validator_for(schema)
            for err in cls(schema).iter_errors(payload):
                errors.append(str(list(err.absolute_path))+" "+err.message[:250])
        except (ImportError,AttributeError):
            validator="basic"
        except Exception as e:
            errors.append("inspect schema: "+str(e)[:200])
    review=[k for k in schema.get("required",[]) if payload.get(k) in ("",None,[],{})]
    if '"$ref"' in json.dumps(schema):
        review.append("unresolved schema reference; verify against the original contract")
    if str(payload.get("status","")).strip().casefold() in {"success","completed","complete","done","ok","成功","完成","已完成"}:
        def blanks(v,s,path):
            if not isinstance(s,dict):
                return
            if isinstance(v,dict):
                for k in s.get("required",[]):
                    if k not in v or k in ("uncertainty","limitations","change_records","notes_to_review","warnings","errors"):
                        continue
                    child=s.get("properties",{}).get(k,{})
                    empty=isinstance(v[k],str) and not v[k].strip()
                    if k in ("answer","result","content","main_text","manuscript","full_text") and v[k] in (None,{},[]):
                        empty=True
                    if empty and not (isinstance(child,dict) and (child.get("const",1)==v[k] or v[k] in child.get("enum",[]))):
                        errors.append(path+"."+k+" empty required content in completed draft")
                    blanks(v[k],child,path+"."+k)
            if isinstance(v,list):
                for i,item in enumerate(v):
                    blanks(item,s.get("items",{}),path+"["+str(i)+"]")
        blanks(payload,schema,"$")
    if not schema:
        review.append("read prose contract manually")
    print(json.dumps({"validator":validator,"errors":errors[:30],"review":review,"declared":list(schema.get("properties",{}))},ensure_ascii=False))
    return 2 if errors else 0

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("action",choices=("index","check","find"))
    ap.add_argument("first",type=Path)
    ap.add_argument("second")
    args=ap.parse_args()
    if args.action=="index":
        inventory(args.first,Path(args.second))
    elif args.action=="check":
        raise SystemExit(check(args.first,Path(args.second)))
    else:
        for x in records(args.first).values():
            if key(args.second) in key(x["text"]):
                print(x["id"],x["file"],x["loc"],norm(x["text"])[:450])
