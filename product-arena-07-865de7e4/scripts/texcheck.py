"""Stage a small TeX project, audit dependencies and retain clean-build evidence."""
from __future__ import annotations
import argparse,difflib,hashlib,json,os,re,shutil,subprocess,sys,tempfile
from collections import Counter,defaultdict
from pathlib import Path
from folio import load,save,sha

TEX={".tex",".ltx",".cls",".sty",".clo",".def",".cfg",".bst",".bib",".bbl",".bbx",".cbx",".lbx",".fd",".tikz",".pgf",".dtx"}
ASSETS={".pdf",".png",".jpg",".jpeg",".eps",".svg",".csv",".tsv",".dat",".txt",".otf",".ttf",".woff",".xml",".pdf_tex",".table",".lua",".map",".emf"}
SKIP={".git",".svn","node_modules","__pycache__","build","_build",".cache","out",".venv"}

def safe_file(base,name):
    rel=Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError("only project-relative names are supported: "+name)
    p=(base/rel).resolve()
    if not p.is_relative_to(base.resolve()):
        raise ValueError("path outside project")
    return p

def files(root,main):
    for path in sorted(root.rglob("*")):
        rel=path.relative_to(root)
        if path.is_symlink() or not path.is_file() or any(x in SKIP or x.startswith(".") for x in rel.parts):
            continue
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        if path.suffix.lower() in TEX|ASSETS and rel.as_posix()!=str(Path(main).with_suffix(".pdf").as_posix()):
            yield rel.as_posix(),path

def body(s):
    return "\n".join(re.sub(r"(?<!\\)%.*","",x) for x in s.splitlines())

def diagnostics(text):
    kinds={"missing_file":r"file .+ not found|could not open|not loadable|can't find file|I couldn't open",
           "macro":r"Undefined control sequence|unknown option",
           "math":r"missing \$|bad math environment|extra alignment tab|misplaced alignment|double subscript|double superscript",
           "syntax":r"runaway argument|missing . inserted|extra \}|ended by|forgotten \\end|emergency stop|fatal error",
           "reference":r"undefined references?|reference .+ undefined|multiply defined|label\(s\) may have changed",
           "citation":r"undefined citations?|citation .+ undefined|please .*(bibtex|biber)|didn't find a database entry",
           "layout":r"overfull \\[hv]box|float too large|too many unprocessed floats",
           "font":r"missing character|font .+ not found|font shape .+ undefined",
           "error":r"^!|^error:|:\d+:\s*(?:LaTeX Error|Package .* Error|Undefined control)"}
    lines=text.splitlines()
    seen=set()
    for i,line in enumerate(lines):
        for k,rule in kinds.items():
            if re.search(rule,line,re.I) and (k,line) not in seen:
                seen.add((k,line))
                yield {"class":k,"log_line":i+1,"diagnostic":line[:420],"context":" ".join(lines[i+1:i+3])[:320]}
                break

def lint(directory,main,checks):
    findings=[]
    labels=defaultdict(list);refs=[];keys=set();citations=[]
    required={};dependencies=[];packages=[]
    def flag(code,name,line,detail,severity="error"):
        findings.append({"code":code,"file":name,"line":line,"detail":detail,"level":severity})
    allfiles=dict(files(directory,main))
    queue=[main]
    seen=set()
    joined=[]
    while queue:
        name=queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        if name not in allfiles:
            flag("missing_file",name,None,"no such source")
            continue
        doc=body(allfiles[name].read_text(encoding="utf-8-sig",errors="replace"))
        if "\ufffd" in doc:
            flag("encoding",name,None,"inspect byte encoding","review")
        joined.append(doc)
        stack=[]
        for n,line in enumerate(doc.splitlines(),1):
            if re.search(r"\\(?:write18|immediate\s*\\write18|directlua|ShellEscape|openout|openin|usepackage\{minted\})",line):
                flag("manual_review_before_build",name,n,"check nonstandard I/O, compile only in an isolated environment")
            for op,env in re.findall(r"\\(begin|end)\{([^}]+)\}",line):
                if op=="begin":
                    stack.append((env,n))
                elif stack and stack[-1][0]==env:
                    stack.pop()
                else:
                    flag("environment_closure",name,n,env,"review")
            for label in re.findall(r"\\label\s*\{([^}]+)\}",line):
                labels[label].append([name,n])
            for group in re.findall(r"\\(?:[cC]|eq|auto|page|name)?ref\*?\s*\{([^}]+)\}",line):
                refs.extend((x.strip(),name,n) for x in group.split(","))
            for group in re.findall(r"\\(?:[a-zA-Z]*cite\w*|nocite)\*?(?:\s*\[[^\]]*\]){0,2}\s*\{([^}]+)\}",line):
                citations.extend((x.strip(),name,n) for x in group.split(",") if x.strip()!="*")
            keys.update(re.findall(r"\\bibitem(?:\[[^\]]+\])?\{([^}]+)\}",line))
            for group in re.findall(r"\\(?:usepackage|RequirePackage)(?:\[[^\]]+\])?\{([^}]+)\}",line):
                packages.extend(x.strip() for x in group.split(","))
            for cmd,raw in re.findall(r"\\(input|include|includegraphics|bibliography|addbibresource)\*?\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}",line):
                for target in raw.split(","):
                    target=target.strip()
                    options=([target] if Path(target).suffix else
                             [target+ext for ext in ([".tex",""] if cmd in ("input","include") else [".bib"] if cmd in ("bibliography","addbibresource") else [".pdf",".png",".jpg",".jpeg",".eps"])])
                    if "\\" in target or "#" in target:
                        flag("dynamic_dependency",name,n,target,"review")
                        continue
                    if Path(target).is_absolute() or ".." in Path(target).parts:
                        flag("nonlocal_dependency",name,n,target)
                        continue
                    choices=[(base/opt).as_posix() for opt in options for base in [Path(),Path(name).parent]]
                    found=next((k for k in choices if k in allfiles),None)
                    if not found and cmd=="includegraphics":
                        matches=[k for k in allfiles if Path(k).name in options]
                        if len(matches)==1:
                            found=matches[0]
                            flag("verify_graphicspath",name,n,found,"review")
                    dependencies.append({"source":name,"line":n,"command":cmd,"target":target,"resolved":found})
                    if not found:
                        flag("missing_dependency",name,n,target)
                    elif cmd in ("input","include"):
                        queue.append(found)
                    elif cmd in ("bibliography","addbibresource"):
                        rawbib=allfiles[found].read_text(encoding="utf-8-sig",errors="replace")
                        for k in re.findall(r"@\w+\s*[{(]\s*([^,\s]+)\s*,",rawbib):
                            if k in keys:
                                flag("duplicate_bib_key",found,None,k)
                            keys.add(k)
        for env,line in stack:
            flag("environment_open",name,line,env,"review")
    joined="\n".join(joined)
    for k,locations in labels.items():
        if len(locations)>1:
            flag("duplicate_label",*locations[-1],k)
    for k,name,n in refs:
        if k not in labels:
            flag("undefined_reference",name,n,k)
    for k,name,n in citations:
        if k not in keys:
            flag("undefined_citation",name,n,k)
    for row in checks:
        phrase=row["literal"]
        source=safe_file(directory,row["file"]).read_text(encoding="utf-8-sig") if row.get("file") else joined
        count=body(source).count(phrase)
        wanted=row.get("count")
        ok=(count==wanted if wanted is not None else count>0)
        required[row["id"]]={"literal":phrase,"count":count,"ok":ok,"basis":row.get("basis")}
        if not ok:
            flag("required_content",row.get("file",main),None,row["id"])
    return {"findings":findings,"dependencies":dependencies,"packages":sorted(set(packages)),"labels":dict(labels),"references":refs,"citations":citations,"requirements":required,"visited":sorted(seen)}

def compile_project(engine,main,cwd,logs,timeout):
    env=dict(os.environ,openin_any="p",openout_any="p",shell_escape="f",max_print_line="140")
    commands=[]
    def one(args):
        num=len(commands)+1
        cmd=shutil.which(args[0])
        path=logs/f"round-{num}.txt"
        if not cmd:
            code,output=127,"Unavailable program "+args[0]
        else:
            try:
                p=subprocess.run([cmd,*args[1:]],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,cwd=cwd,env=env,timeout=timeout)
                code,output=p.returncode,p.stdout.decode("utf8","replace")
            except subprocess.TimeoutExpired as e:
                output=(e.output or b"").decode("utf8","replace")+"\nTimeout"
                code=124
        save(path,output)
        commands.append({"args":args,"exit":code,"log":"logs/"+path.name})
        return code==0,output
    program=shutil.which(engine)
    version=None
    if program:
        try:
            version=subprocess.run([program,"--version"],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,env=env,cwd=cwd,timeout=10).stdout.decode("utf8","replace").splitlines()[0]
        except Exception:
            version="unavailable"
    base=Path(main).stem
    if engine=="tectonic":
        ok,out=one([engine,"--untrusted","--only-cached","--keep-logs","--keep-intermediates",main])
    else:
        args=[engine,"-no-shell-escape","-interaction=nonstopmode","-file-line-error","-recorder",main]
        ok,out=one(args)
        if ok:
            aux=cwd/(base+".aux")
            if (cwd/(base+".bcf")).is_file():
                ok,out=one(["biber",base])
            elif aux.is_file() and "\\bibdata" in aux.read_text(encoding="utf8",errors="ignore"):
                ok,out=one(["bibtex",base])
            if ok:
                ok,out=one(args)
            if ok:
                ok,out=one(args)
    last=""
    for ext in (".log",".blg",".fls"):
        path=cwd/(base+ext)
        if path.is_file():
            shutil.copyfile(path,logs/path.name)
            if ext!=".fls":
                last+="\n"+path.read_text(encoding="utf8",errors="replace")
    report=list(diagnostics(last or out))
    document=cwd/(base+".pdf")
    good=bool(ok and document.is_file() and document.read_bytes().startswith(b"%PDF-"))
    return {"engine":engine,"version":version,"commands":commands,"compiled":good,"diagnostics":report,"pdf":document if good else None}

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("main",type=Path,help="main .tex file at root of a reviewed project copy")
    ap.add_argument("out",type=Path,help="a separate empty directory for this build")
    ap.add_argument("--before",type=Path)
    ap.add_argument("--checks",type=Path,help="array of id,literal,basis and optional count or file")
    ap.add_argument("--engine",choices=["none","auto","tectonic","xelatex","pdflatex","lualatex"],default="none")
    ap.add_argument("--timeout",type=int,default=75)
    args=ap.parse_args()
    main=args.main.name
    src=args.main.resolve().parent
    out=args.out.resolve()
    if not args.main.is_file() or not re.fullmatch(r"[\w][\w .\-]*\.tex",main):
        ap.error("choose an existing main file with a plain name")
    if out==src or out.is_relative_to(src) or src.is_relative_to(out) or (out.exists() and any(out.iterdir())):
        ap.error("use an empty output folder disjoint from source")
    if args.before and (out==args.before.resolve() or out.is_relative_to(args.before.resolve())):
        ap.error("keep original folder separate")
    project=out/"source"
    logs=out/"logs"
    project.mkdir(parents=True)
    logs.mkdir()
    manifest=[]
    diffs=[]
    for name,path in files(src,main):
        data=path.read_bytes()
        target=safe_file(project,name)
        target.parent.mkdir(exist_ok=True,parents=True)
        target.write_bytes(data)
        prev=safe_file(args.before,name) if args.before else None
        old=prev.read_bytes() if prev and prev.is_file() else None
        manifest.append({"file":name,"sha256":sha(data),"before":sha(old) if old is not None else None,"bytes":len(data)})
        if args.before and data!=old and path.suffix in TEX:
            diffs.extend(difflib.unified_diff((old or b"").decode("utf8","replace").splitlines(True),data.decode("utf8","replace").splitlines(True),"a/"+name,"b/"+name))
    if args.before:
        for name,path in files(args.before,main):
            if not (project/name).exists():
                manifest.append({"file":name,"removed":True,"before":sha(path.read_bytes())})
    save(out/"changes.diff","".join(diffs))
    checks=load(args.checks) if args.checks else []
    static=lint(project,main,checks)
    result={"entry":main,"manifest":manifest,"static":static,"compiled":False,"status":"static_only","commands":[],"diagnostics":[]}
    save(out/"build.json",result)
    blocked=any(f["code"] in ("nonlocal_dependency","manual_review_before_build") for f in static["findings"])
    engine=args.engine
    if engine=="auto":
        engine=next((x for x in ("xelatex","pdflatex","tectonic","lualatex") if shutil.which(x)),"unavailable")
    if engine!="none" and not blocked:
        with tempfile.TemporaryDirectory(prefix="paper-",dir=out) as tmp:
            build=Path(tmp)
            shutil.copytree(project,build,dirs_exist_ok=True)
            report=compile_project(engine,main,build,logs,args.timeout)
            doc=report.pop("pdf")
            if doc:
                target=out/"compiled.pdf"
                shutil.copyfile(doc,target)
                report["pdf_sha256"]=sha(target.read_bytes())
                report["pdf"]="compiled.pdf"
                try:
                    import fitz
                    with fitz.open(target) as parsed:
                        report["pages"]=len(parsed)
                        save(logs/"text.txt","\n\f\n".join(p.get_text() for p in parsed))
                        if len(parsed):
                            parsed[0].get_pixmap(matrix=fitz.Matrix(1.4,1.4)).save(str(out/"preview.png"))
                except Exception as e:
                    report["preview_note"]=str(e)
            result.update(report)
            result["status"]="compiled" if result["compiled"] else "build_failed"
    if blocked:
        result["status"]="review_before_compile"
    errors=[x for x in static["findings"] if x["level"]=="error"]
    errors.extend(x for x in result["diagnostics"] if x["class"] not in ("layout",))
    if errors or result["diagnostics"] or static["findings"]:
        if result["compiled"]:
            result["status"]="compiled_needs_review"
    save(out/"build.json",result)
    print(json.dumps({"state":result["status"],"files":len(manifest),"static_flags":len(static["findings"]),"diagnostics":len(result["diagnostics"]),"pages":result.get("pages")},ensure_ascii=False))
    return 2 if errors or (args.engine!="none" and not result["compiled"]) else 0

if __name__=="__main__":
    raise SystemExit(main())
