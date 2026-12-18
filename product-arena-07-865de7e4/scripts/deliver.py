"""Prepare a case-specific draft and commit it only after human/Agent review."""
import argparse, json, sys
from pathlib import Path
from folio import check, load, save, schema_of, sha

META=("case_id","status","sources","uncertainty","change_records")
def project(obj,s):
    if not isinstance(s,dict):
        return obj
    kind=s.get("type")
    if kind=="object" or "properties" in s:
        if not isinstance(obj,dict):
            return {}
        props=s.get("properties",{})
        return {k:project(v,props.get(k,{})) for k,v in obj.items() if k in props or s.get("additionalProperties") is not False}
    if kind=="array" and isinstance(obj,list):
        return [project(v,s.get("items",{})) for v in obj]
    return obj

def skeleton(s):
    if not isinstance(s,dict):
        return None
    if s.get("type")=="object" or "properties" in s:
        return {k:skeleton(v) for k,v in s.get("properties",{}).items()}
    if s.get("type")=="array":
        return []
    if s.get("type")=="string":
        return ""
    return None

def placeholder_status(s):
    options=s.get("enum",[]) if isinstance(s,dict) else []
    if not options:
        return "partial"
    for word in ("partial","partially_completed","incomplete","pending","unknown","unverifiable","部分完成","无法判断"):
        for val in options:
            if str(val).casefold()==word:
                return val
    return None

def propose(case,out):
    audit=load(out/"audit.json") if (out/"audit.json").is_file() else {}
    spec=schema_of(case.get("output_contract"))
    props=spec.get("properties",{})
    data=dict(audit.get("data",{}))
    fields=dict(case_id=case.get("case_id",case.get("id")),status=placeholder_status(props.get("status")),
                sources=audit.get("sources",[]),change_records=audit.get("change_records",[]),
                uncertainty=audit.get("flags",[])+audit.get("input_review",[]))
    main=""
    objects={}
    for name in audit.get("files",[]):
        if Path(name).name!=name:
            continue
        path=out/name
        if not path.is_file():
            fields["uncertainty"].append({"issue":"missing_artifact","file":name})
            continue
        if path.suffix==".json":
            obj=load(path)
            data[path.stem]=obj
            objects[path.stem]=obj
            if isinstance(obj,dict):
                for k,v in obj.items():
                    if isinstance(v,(dict,list)):
                        data[k]=v
        elif not main and path.suffix in (".md",".tex"):
            main=path.read_text(encoding="utf-8-sig")
    files=audit.get("files",[])
    if (out/"build.json").is_file():
        report=load(out/"build.json")
        data.update(report)
        fields["sources"]=report["manifest"]
        fields["change_records"]=[{"diff":"changes.diff","log":"build.json"}]
        if report.get("science_review"):
            fields["change_records"][0]["science"]="science_changes.json"
            if report["science_review"]["pending"]:
                fields["uncertainty"].append({"awaiting_confirmation":report["science_review"]["pending"],"file":"science_changes.json"})
        fields["uncertainty"]+=report["static"]["findings"]+report["diagnostics"]
        files=["source","build.json","changes.diff"]+(["compiled.pdf"] if report["compiled"] else [])
        if report.get("science_review"):
            files.extend(["science_changes.json","science_changes.md"])
        entry=out/"source"/report["entry"]
        if entry.is_file():
            main=entry.read_text(encoding="utf-8-sig")
        else:
            fields["uncertainty"].append({"issue":"missing_entry","file":report["entry"]})
    if not audit and not files:
        fields["uncertainty"].append({"issue":"work_in_progress"})
    mapped={"files":files,"artifacts":files,**data,**fields}
    if main:
        for k in ("content","markdown","full_text","manuscript","revised_text","main_text"):
            mapped.setdefault(k,main)
    if "result" not in mapped:
        mapped["result"]={"content":main,"files":files,**{k:v for k,v in data.items() if k in props.get("result",{}).get("properties",{})}}
        if not main and data:
            mapped["result"].update({k:v for k,v in data.items() if k in ("nodes","edges","claims","cards","queries","points")})
    # A file named cards.json can hold {cards: [...], coverage: ...}.
    # Select the object or the array according to the current contract.
    def adapt(name,settings,level=0):
        if not isinstance(settings,dict) or level>8:
            return mapped.get(name)
        kind=settings.get("type")
        val=mapped.get(name)
        if (kind=="object" or "properties" in settings):
            if isinstance(objects.get(name),dict):
                val=objects[name]
            allowed=settings.get("properties",{})
            if name in ("answer","result","output","main_result"):
                obj=dict(val) if isinstance(val,dict) else {}
                for field,sub in allowed.items():
                    if field in mapped or field in objects or field in ("text","answer","main_result","result"):
                        obj[field]=adapt(field,sub,level+1)
                    elif field not in obj and field in settings.get("required",[]):
                        obj[field]=skeleton(sub)
                return obj
        if kind=="array" and isinstance(val,dict) and isinstance(val.get(name),list):
            return val[name]
        if kind=="string" and name in ("answer","text","result","main_result","output") and main and not isinstance(val,str):
            return main
        return val if val is not None else skeleton(settings)
    allowed=list(dict.fromkeys([*props,*spec.get("required",[])]))
    if spec.get("additionalProperties") is not False:
        allowed+=list(META)
        if not props:
            allowed.append("result")
    obj={}
    for k in dict.fromkeys(allowed+["case_id"]):
        settings=props.get(k,{})
        value=adapt(k,settings)
        if settings.get("type")=="string" and isinstance(value,(dict,list)):
            value=main if k=="result" and main else json.dumps(value,ensure_ascii=False)
        if settings.get("type")=="array" and not isinstance(value,list):
            value=[]
        obj[k]=project(value,settings)
    return obj

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action",choices=("init","draft","final"))
    ap.add_argument("case",type=Path)
    ap.add_argument("out",type=Path)
    ap.add_argument("draft",type=Path,nargs="?")
    ap.add_argument("--reviewed",type=Path,help="Optional object with filename => sha256 and reason for deliberately revised artifacts")
    args=ap.parse_args()
    out=args.out
    target=out/"result.json"
    source=load(args.case)
    if args.action=="init":
        if target.exists():
            print("Preserving existing result.")
            return 0
        obj=propose(source,out)
        save(target,obj)
        print("Initial checkpoint only. Inspect placeholders and complete the case contract.")
    elif not args.draft or args.draft.resolve()==target.resolve():
        ap.error("supply a separate draft path")
    elif args.action=="draft":
        save(args.draft,propose(source,out))
        print("Review actual draft in",args.draft,". Edit inferred fields, evidence, status, uncertainty and file links.")
    else:
        if check(args.case,args.draft):
            print("Kept last checkpoint. Resolve contract errors.",file=sys.stderr)
            return 2
        obj=load(args.draft)
        status=str(obj.get("status","")).strip().casefold()
        if status in ("success","completed","complete","done","ok","成功","完成","已完成"):
            checks=load(out/"audit.json") if (out/"audit.json").is_file() else {}
            if checks.get("errors"):
                print("Unresolved errors in audit.json. Repair evidence or retain honest partial status.",file=sys.stderr)
                return 2
            missing=[x for x in checks.get("files",[]) if not (out/x).is_file()]
            reviewed=load(args.reviewed) if args.reviewed else {}
            if not isinstance(reviewed,dict):
                ap.error("reviewed changes must be a JSON object")
            accepted=[]
            for name,digest in checks.get("artifact_sha256",{}).items():
                path=out/name
                if path.is_file() and sha(path.read_bytes())!=digest:
                    note=reviewed.get(name)
                    current=sha(path.read_bytes())
                    if not isinstance(note,dict) or note.get("sha256")!=current or not str(note.get("reason") or "").strip():
                        print("Artifact changed after audit. Rebuild from the revised plan or verify and document --reviewed:",name,file=sys.stderr)
                        return 2
                    accepted.append({"file":name,"before":digest,"sha256":current,"reason":note["reason"]})
            if (out/"build.json").is_file():
                report=load(out/"build.json")
                for item in report.get("manifest",[]):
                    if item.get("removed"):
                        continue
                    source=out/"source"/item["file"]
                    if not source.is_file() or sha(source.read_bytes())!=item.get("sha256"):
                        missing.append("source/"+item["file"]+" (missing or changed)")
                if report.get("compiled"):
                    pdf=out/"compiled.pdf"
                    if not pdf.is_file() or sha(pdf.read_bytes())!=report.get("pdf_sha256"):
                        missing.append("compiled.pdf (missing or changed)")
                science=report.get("science_review")
                if science:
                    proof=out/"science_changes.json"
                    if not proof.is_file() or sha(proof.read_bytes())!=science["sha256"]:
                        missing.append("science_changes.json (missing or changed)")
                    if science.get("pending"):
                        print("Review pending changes and repeat texcheck with --review before marking complete.",file=sys.stderr)
                        return 2
                if report.get("status") in {"build_failed","review_before_compile"}:
                    print("Failed build cannot be marked complete.",file=sys.stderr)
                    return 2
            if missing:
                print("Missing files",missing,file=sys.stderr)
                return 2
            if accepted:
                save(out/"reviewed_changes.json",accepted)
        save(target,obj)
        print("Saved",target)
    return 0

if __name__=="__main__":
    raise SystemExit(main())
