#!/usr/bin/env python3
"""Battle-hardened Harbor Runtime Contract Guard & Resources Manifest Resolver (v2.0)."""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    json.loads(serialized)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_res_", suffix=".json", dir=str(target_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(6):
            try:
                os.replace(tmp_name, target_path)
                break
            except PermissionError:
                if attempt==5: raise
                time.sleep(0.04 * (1+attempt))
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Locate and parse environment/resources.yaml, resolving relative file paths under environment/."""
    roots = list(search_roots or []) + [
        Path("environment"),
        Path("/app/environment"),
        Path("/environment"),
        Path("/input/environment"),
        Path("/input"),
    ]
    for r in roots:
        cand = r / "resources.yaml" if r.name != "resources.yaml" else r
        if cand.is_file():
            raw = cand.read_text(encoding="utf-8", errors="replace")
            data: Any = None
            try:
                import yaml  # type: ignore

                data = yaml.safe_load(raw)
            except Exception:
                data = {"raw_text": raw}
            resolved_files: dict[str, str] = {}
            base_dir = cand.parent
            items = data.get("resources", []) if isinstance(data, dict) else []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("name") and item.get("path"):
                        p = Path(str(item["path"]))
                        full = p if p.is_absolute() else (base_dir / p)
                        resolved_files[str(item["name"])] = str(full.resolve()) if full.exists() else str(full)
            return {"present": True, "manifest_path": str(cand), "data": data, "resolved_paths": resolved_files}
    return {"present": False, "resolved_paths": {}}


def _default_for_schema(prop_schema: Any) -> Any:
    if not isinstance(prop_schema, dict):
        return None
    if "default" in prop_schema:
        return copy.deepcopy(prop_schema["default"])
    for comb in ("anyOf", "oneOf"):
        if isinstance(prop_schema.get(comb), list) and prop_schema[comb]:
            non_null = [s for s in prop_schema[comb] if isinstance(s, dict) and s.get("type") != "null"]
            return _default_for_schema(non_null[0] if non_null else prop_schema[comb][0])
    enum_vals = prop_schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "partially_completed", "pending", "incomplete", "unverifiable"):
            if pref in enum_vals:
                return pref
        return enum_vals[0]
    t = prop_schema.get("type")
    if isinstance(t, list):
        if "null" in t:
            return None
        t = t[0] if t else "string"
    if t == "string":
        return ""
    if t == "array":
        return []
    if t == "object":
        out: dict[str, Any] = {}
        props = prop_schema.get("properties", {})
        if isinstance(props, dict):
            for k, v in props.items():
                out[k] = _default_for_schema(v)
        return out
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        return 0
    return None


def inspect_case_contract(case_path: Path | None, explicit_case_id: str | None = None) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    parse_err: str | None = None
    if case_path and case_path.is_file():
        try:
            loaded = json.loads(case_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                case_data = loaded
            else:
                parse_err = f"case.json root must be object, got {type(loaded).__name__}"
        except Exception as exc:
            parse_err = str(exc)

    case_id: Any = case_data.get("case_id", case_data.get("id", explicit_case_id or "standalone-case"))
    raw_contract = case_data.get("output_contract")
    contract_kind = "unspecified"
    required_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True

    if isinstance(raw_contract,dict):
        nested_schema=raw_contract.get("json_schema") or raw_contract.get("schema")
        if isinstance(nested_schema,dict) and ("required" in nested_schema or "properties" in nested_schema):
            raw_contract=nested_schema
    if isinstance(raw_contract,dict) and any(isinstance(raw_contract.get(key),list) for key in ("required","required_fields","required_keys","fields")):
        raw_contract=dict(raw_contract)
        props=dict(raw_contract.get("properties") or {})
        req=[]
        for field_list in ("fields","required","required_fields","required_keys"):
            for item in raw_contract.get(field_list) or []:
                if isinstance(item,str):
                    key=item
                    req.append(key)
                    props.setdefault(key,raw_contract.get(key) if isinstance(raw_contract.get(key),dict) else {})
                elif isinstance(item,dict):
                    key=item.get("name") or item.get("key") or item.get("field")
                    if not isinstance(key,str):continue
                    if item.get("required",True):req.append(key)
                    props.setdefault(key,item)
        raw_contract["properties"]=props
        raw_contract["required"]=list(dict.fromkeys(req))
    if isinstance(raw_contract,list):
        fields=raw_contract
        props={}
        for f in fields:
            if isinstance(f,str):props[f]={}
            elif isinstance(f,dict):
                key=f.get("key") or f.get("name") or f.get("field")
                if isinstance(key,str):props[key]=f
        raw_contract={"type":"object","properties":props,"required":[k for k,v in props.items() if v.get("required",True)]}
    if isinstance(raw_contract,dict):
        if raw_contract.get("type")=="object" or "properties" in raw_contract or "additionalProperties" in raw_contract:
            contract_kind="json_schema"
            allows_extra=raw_contract.get("additionalProperties") is not False
            required_keys=[str(x) for x in raw_contract.get("required",[]) if isinstance(x,str)]
            props=raw_contract.get("properties") or {}
        else:
            contract_kind="field_map"
            props=raw_contract
            required_keys=list(props)
        for key, desc in props.items():
            if isinstance(desc,str):
                low=desc.lower()
                desc={"type": next((kind for kind,words in (("array",("array","list")),("object",("dict","object")),("boolean",("boolean","bool")),("string",("string","str","path"))) if any(word in low for word in words)),None)}
            if isinstance(desc,dict):
                initial_fields[key]=_default_for_schema(desc)
                if isinstance(desc.get("enum"), list) and key=="status": status_enum=list(map(str,desc["enum"]))
            else: initial_fields[key]=None
        for k in required_keys:initial_fields.setdefault(k,None)
    elif isinstance(raw_contract, str) and raw_contract.strip():
        contract_kind = "prose"

    task_md = ""
    cands = ([case_path.parent / "task.md"] if case_path and case_path.is_file() else []) + [
        Path("/input/task.md"),
        Path("task.md"),
        Path("/app/work/task.md"),
    ]
    for tc in cands:
        if tc.is_file():
            task_md = tc.read_text(encoding="utf-8", errors="replace")
            break

    return {
        "case_data": case_data,
        "case_parse_error": parse_err,
        "case_id": case_id,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "required_keys": required_keys,
        "initial_fields": initial_fields,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "task_md": task_md,
    }


def can_write_key(key: str, spec: dict[str, Any]) -> bool:
    return (
        bool(spec.get("allows_extra_top_keys", True))
        or (key in spec.get("initial_fields", {}))
        or (key in spec.get("required_keys", []))
    )


def choose_status(desired: str, status_enum: list[str] | None) -> str:
    if not status_enum:
        return desired
    if desired in status_enum:
        return desired
    syn = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable"],
        "success": ["success", "completed", "ok", "done", "complete"],
        "unverifiable": ["unverifiable", "cannot_determine", "partial", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "partial"],
    }
    for c in syn.get(desired, [desired]):
        if c in status_enum:
            return c
    if desired != "success":
        for v in status_enum:
            if v.lower() not in {"success", "completed", "ok", "done", "complete"}:
                return v
    return status_enum[0]


def init_checkpoint(spec: dict[str, Any], result_path: Path, note: str = "Initial partial contract checkpoint.") -> dict[str, Any]:
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    if can_write_key("status", spec):
        payload["status"] = choose_status("partial", spec.get("status_enum"))
    for list_key in ("sources", "uncertainty", "change_records"):
        if can_write_key(list_key, spec) and not isinstance(payload.get(list_key), list):
            payload[list_key] = []
    if isinstance(payload.get("change_records"), list):
        payload["change_records"].append({"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note})
    atomic_write_json(result_path, payload)
    return payload


def set_json_pointer(doc: dict[str, Any], pointer: str, value: Any) -> None:
    if not pointer or pointer == "/":
        if isinstance(value, dict):
            doc.update(value)
        return
    parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer.lstrip("/").split("/")]
    cur: Any = doc
    for part in parts[:-1]:
        if isinstance(cur, dict):
            if part not in cur or not isinstance(cur[part], (dict, list)):
                cur[part] = {}
            cur = cur[part]
        elif isinstance(cur, list):
            cur = cur[int(part)]
    last = parts[-1]
    if isinstance(cur, dict):
        cur[last] = value
    elif isinstance(cur, list):
        idx = int(last)
        if idx == len(cur):
            cur.append(value)
        else:
            cur[idx] = value


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
) -> dict[str, Any]:
    spec = inspect_case_contract(case_path)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    if result_path.is_file():
        try:
            loaded = json.loads(result_path.read_text(encoding="utf-8"))
            payload = loaded if isinstance(loaded, dict) else init_checkpoint(spec, result_path)
        except Exception:
            payload = init_checkpoint(spec, result_path)
    else:
        payload = init_checkpoint(spec, result_path)

    for k, default_v in spec["initial_fields"].items():
        if k not in payload:
            payload[k] = copy.deepcopy(default_v)

    if patch_path and patch_path.is_file():
        pdata = json.loads(patch_path.read_text(encoding="utf-8"))
        if isinstance(pdata, dict):
            if isinstance(pdata.get("patches"), list):
                for entry in pdata["patches"]:
                    if isinstance(entry, dict) and entry.get("path"):
                        ptr = str(entry["path"])
                        if ptr not in ("/case_id", "case_id"):
                            set_json_pointer(payload, ptr, entry.get("value"))
            else:
                for k, v in pdata.items():
                    if k not in ("case_id", "_note"):
                        payload[k] = v
            if "status" in pdata and can_write_key("status", spec):
                payload["status"] = choose_status(str(pdata["status"]), spec.get("status_enum"))

    if not spec["allows_extra_top_keys"]:
        allowed = set(spec["initial_fields"].keys()) | set(spec["required_keys"])
        for k in list(payload.keys()):
            if k not in allowed:
                del payload[k]

    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]

    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    unresolved = [rk for rk in spec["required_keys"] if rk not in meta_keys and payload.get(rk) in (None, "")]
    raw_schema=spec.get("raw_contract")
    if isinstance(raw_schema,dict) and spec.get("contract_kind")=="json_schema":
        def required_values(node,data,prefix=""):
            if not isinstance(node,dict):return
            if isinstance(data,dict):
                for name in node.get("required",[]):
                    if name not in data or data[name] in (None,""):
                        field=prefix+str(name)
                        if field not in unresolved:unresolved.append(field)
                for key,child in (node.get("properties") or {}).items():
                    if key in data:required_values(child,data[key],prefix+key+".")
            if isinstance(data,list):
                for idx,item in enumerate(data):required_values(node.get("items"),item,f"{prefix}{idx}.")
        required_values(raw_schema,payload)
        try:
            from jsonschema import Draft202012Validator
            unresolved.extend(".".join(map(str,e.path))+" "+e.message[:150] for e in Draft202012Validator(raw_schema).iter_errors(payload))
        except ImportError:
            pass
        except Exception as exc:
            unresolved.append("schema review needed: "+str(exc)[:200])
    if unresolved:
        import sys
        print("Unresolved fields requiring case-specific edits:",unresolved,file=sys.stderr)
    if unresolved and can_write_key("status", spec):
        if str(payload.get("status", "")).lower() in {"success", "completed", "ok", "done", "complete"}:
            payload["status"] = choose_status("partial", spec.get("status_enum"))
        if isinstance(payload.get("uncertainty"), list):
            payload["uncertainty"].append(
                {
                    "issue_type": "unresolved_required_fields",
                    "fields": unresolved,
                    "detail": f"Required fields still empty: {unresolved}",
                }
            )

    if isinstance(payload.get("change_records"), list):
        payload["change_records"].append(
            {
                "timestamp": utc_now_iso(),
                "stage": "finalize",
                "detail": f"Finalized result.json (contract={spec['contract_kind']}, unresolved={unresolved}).",
            }
        )

    atomic_write_json(result_path, payload)
    return {
        "status": "finalized",
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "unresolved_required_fields": unresolved,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard v2")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("init")
    p1.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p1.add_argument("--result", type=Path, required=True)
    p2 = sub.add_parser("finalize")
    p2.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p2.add_argument("--result", type=Path, required=True)
    p2.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p2.add_argument("--output-root", type=Path, required=False, default=None)
    args = ap.parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, args.result)
        print(json.dumps({"status": "initialized", "case_id": spec["case_id"]}, ensure_ascii=False))
        return 0
    if args.cmd == "finalize":
        res = finalize_result(args.case, args.result, args.patch_if_present, args.output_root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
