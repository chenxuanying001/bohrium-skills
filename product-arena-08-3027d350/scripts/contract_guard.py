#!/usr/bin/env python3
"""Harbor runtime contract inspector, early atomic checkpointer, and schema-aware finalizer.

Guarantees:
1. Preserves `case_id` value and exact JSON type from `/input/case.json`.
2. Respects closed JSON Schemas (`additionalProperties: false`) without injecting unauthorized keys
   or clobbering declared nested `result` sub-objects.
3. Never upgrades `partial` to `success` while required contract answer fields remain empty/unresolved.
4. Validates citations against `evidence.jsonl` (supporting both `d1_p1_b001` and unique `p1_b001` aliases),
   promotes referenced crops into `/app/output/previews/` with collision-safe names, and writes atomically.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import shutil
import re
import tempfile
from pathlib import Path
from typing import Any


def ensure_utf8_paths() -> None:
    """For a direct Python CLI in a POSIX ASCII locale, decode filenames as UTF-8."""
    import sys
    if os.name != "posix" or sys.getfilesystemencoding() != "ascii" or sys.flags.utf8_mode:
        return
    # Never restart an embedding process, an import, or a runpy wrapper.
    original = getattr(sys, "orig_argv", [])
    start = len(original) - len(sys.argv)
    if start < 1 or not sys.executable or original[start:] != sys.argv:
        return
    flags = original[1:start]
    if "-m" in flags or "-c" in flags:
        return
    if flags[-1:] == ["--"]:
        flags = flags[:-1]
    # The explicit interpreter option overrides PYTHONUTF8=0 and prevents recursion.
    os.execv(sys.executable, [sys.executable, *flags, "-X", "utf8", "--", *sys.argv])


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    """Serialize payload as strict UTF-8 JSON and replace target atomically in the same directory."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    json.loads(serialized)
    fd, tmp_name = tempfile.mkstemp(prefix=".result_tmp_", suffix=".json", dir=str(target_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _default_for_schema(prop_schema: Any) -> Any:
    if not isinstance(prop_schema, dict):
        return None
    if "default" in prop_schema:
        return copy.deepcopy(prop_schema["default"])
    enum_vals = prop_schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for preferred in ("partial", "partially_completed", "pending", "incomplete", "unverifiable", "unknown"):
            if preferred in enum_vals:
                return preferred
        return None  # A category must be observed, never inferred from enum order.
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
    if t in ("boolean", "integer", "number"):
        return None  # Do not invent a zero or negative observation.
    return None


def discover_case_pdfs(
    case_data: dict[str, Any],
    case_path: Path | None = None,
    explicit_pdfs: list[str] | None = None,
) -> tuple[list[Path], list[str]]:
    """Resolve case PDFs cleanly.

    - If `explicit_pdfs` (`--pdf`) is provided, treat it as an explicit override.
    - Else if `case_data` declares PDF references, resolve each one and report missing paths
      individually without silently substituting unrelated PDFs.
    - Only scan `/input/*.pdf` when no PDF references were declared in `case_data`.
    """
    found: list[Path] = []
    missing: list[str] = []
    seen: set[str] = set()
    base = case_path.resolve().parent if case_path and case_path.is_file() else None

    def resolve_one(raw_str: str, base_dir: Path | None) -> None:
        cand = Path(raw_str.replace("\\","/"))
        candidates: list[Path] = []
        if cand.is_absolute():
            candidates.append(cand)
        else:
            if base_dir is not None:
                candidates.append(base_dir / cand)
            candidates.append(Path.cwd() / cand)
            candidates.append(Path("/input") / cand)
        for p in candidates:
            if p.is_file():
                rp = str(p.resolve())
                if rp not in seen:
                    seen.add(rp)
                    found.append(p.resolve())
                return
        missing.append(raw_str)

    if explicit_pdfs:
        for ep in explicit_pdfs:
            resolve_one(ep, Path.cwd())
        return found, missing

    declared_strings: list[str] = []

    def collect_declared(val: Any) -> None:
        if isinstance(val, str) and val.lower().endswith(".pdf"):
            declared_strings.append(val)
        elif isinstance(val, list):
            for item in val:
                collect_declared(item)
        elif isinstance(val, dict):
            for sub_v in val.values():
                collect_declared(sub_v)

    for key in ("pdf_path", "pdf_paths", "input_pdf", "pdf", "file", "files", "documents", "materials", "inputs", "artifacts", "resources"):
        if key in case_data:
            collect_declared(case_data[key])

    if declared_strings:
        for ds in declared_strings:
            resolve_one(ds, base)
        return found, missing

    scan_dirs = [d for d in [base, Path("/input")] if d is not None and d.is_dir()]
    for sdir in scan_dirs:
        for p in sorted(sdir.rglob("*")):
            if not p.is_file() or p.suffix.lower()!=".pdf":
                continue
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                found.append(p.resolve())

    return found, missing


def inspect_case_contract(case_path: Path | None, explicit_case_id: str | None = None) -> dict[str, Any]:
    """Load case.json safely and compile output_contract constraints."""
    case_data: dict[str, Any] = {}
    case_parse_error: str | None = None
    if case_path and case_path.is_file():
        try:
            loaded = json.loads(case_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                case_data = loaded
            else:
                case_parse_error = f"case.json root must be an object, got {type(loaded).__name__}"
        except Exception as exc:
            case_parse_error = f"Failed to parse case.json: {exc}"

    if "case_id" in case_data:
        case_id: Any = case_data["case_id"]
    elif "id" in case_data:
        case_id = case_data["id"]
    elif explicit_case_id is not None:
        case_id = explicit_case_id
    else:
        case_id = "standalone-case"

    raw_contract = case_data.get("output_contract")
    if isinstance(raw_contract,dict) and "properties" not in raw_contract:
        if isinstance(raw_contract.get("required_fields"),list):
            raw_contract={"fields":raw_contract["required_fields"]}
        elif isinstance(raw_contract.get("fields"),dict):
            raw_contract=raw_contract["fields"]
        elif isinstance(raw_contract.get("required"),list) and set(raw_contract)<= {"required","optional","description"}:
            raw_contract={"fields":raw_contract["required"]}
    if isinstance(raw_contract,list) and any(isinstance(k,dict) for k in raw_contract):
        raw_contract={"fields":raw_contract}
    contract_kind = "unspecified"
    required_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra_top_keys = True
    result_has_declared_subprops = False

    if isinstance(raw_contract, dict):
        if raw_contract.get("type") == "object" or "properties" in raw_contract or "additionalProperties" in raw_contract:
            contract_kind = "json_schema"
            if raw_contract.get("additionalProperties") is False:
                allows_extra_top_keys = False
            props = raw_contract.get("properties", {})
            if isinstance(props, dict):
                for k, sub in props.items():
                    initial_fields[k] = _default_for_schema(sub)
                    if k == "status" and isinstance(sub, dict) and isinstance(sub.get("enum"), list):
                        status_enum = [str(x) for x in sub["enum"]]
                    if k == "result" and isinstance(sub, dict) and isinstance(sub.get("properties"), dict) and sub["properties"]:
                        result_has_declared_subprops = True
            req = raw_contract.get("required", [])
            if isinstance(req, list):
                required_keys = [str(k) for k in req]
                for rk in required_keys:
                    initial_fields.setdefault(rk, None)
        elif isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fname = str(item["name"])
                    initial_fields[fname] = _default_for_schema(item)
                    if item.get("required", True):
                        required_keys.append(fname)
                elif isinstance(item, str):
                    initial_fields[item] = None
                    required_keys.append(item)
        else:
            contract_kind = "field_map"
            for k, v in raw_contract.items():
                if isinstance(v, dict):
                    initial_fields[k] = _default_for_schema(v)
                elif isinstance(v, str):
                    t_low = v.lower()
                    if "list" in t_low or "array" in t_low:
                        initial_fields[k] = []
                    elif "dict" in t_low or "object" in t_low:
                        initial_fields[k] = {}
                    elif "bool" in t_low:
                        initial_fields[k] = None
                    elif "int" in t_low or "num" in t_low or "float" in t_low:
                        initial_fields[k] = None
                    else:
                        initial_fields[k] = ""
                else:
                    initial_fields[k] = copy.deepcopy(v)
                required_keys.append(str(k))
    elif isinstance(raw_contract, list):
        contract_kind = "key_list"
        for k in raw_contract:
            if isinstance(k, str):
                initial_fields[k] = None
                required_keys.append(k)
    elif isinstance(raw_contract, str) and raw_contract.strip():
        contract_kind = "prose"

    task_md_text = ""
    task_candidates = []
    if case_path and case_path.is_file():
        task_candidates.append(case_path.parent / "task.md")
    task_candidates.extend([Path("/input/task.md"), Path("task.md"), Path("/app/work/task.md")])
    for tc in task_candidates:
        if tc.is_file():
            task_md_text = tc.read_text(encoding="utf-8", errors="replace")
            break

    return {
        "case_data": case_data,
        "case_parse_error": case_parse_error,
        "case_id": case_id,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "required_keys": required_keys,
        "initial_fields": initial_fields,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra_top_keys,
        "result_has_declared_subprops": result_has_declared_subprops,
        "task_md_present": bool(task_md_text),
        "task_md_excerpt": task_md_text[:1200] if task_md_text else "",
    }


def can_write_top_key(key: str, spec: dict[str, Any]) -> bool:
    return bool(spec.get("allows_extra_top_keys", True)) or (key in spec.get("initial_fields", {})) or (key in spec.get("required_keys", []))


def project_generated(value: Any, schema: Any) -> Any:
    """Restrict generated records to declared closed fields, never invent missing values."""
    if not isinstance(schema, dict):
        return value
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [project_generated(item, schema["items"]) for item in value]
    if isinstance(value, dict):
        props = schema.get("properties", {})
        if isinstance(props, dict) and (props or schema.get("additionalProperties") is False):
            return {k: project_generated(v, props.get(k)) for k, v in value.items()
                    if k in props or schema.get("additionalProperties") is not False}
    return value


def generated_field(spec, key, value):
    if spec.get("contract_kind") != "json_schema":
        return value
    props = spec["raw_contract"].get("properties", {})
    return project_generated(value, props.get(key)) if isinstance(props, dict) else value


def append_generated(payload, spec, key, record):
    # Only constrain our own additions. Never trim an invalid user patch to make it pass.
    payload[key].extend(generated_field(spec, key, [record]))


def choose_allowed_status(desired: str, status_enum: list[str] | None) -> str:
    """Map desired lifecycle status to contract enum without ever coercing partial/failed to success."""
    if not status_enum:
        return desired
    if desired in status_enum:
        return desired
    synonyms = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable"],
        "success": ["success", "completed", "ok", "done", "complete"],
        "unverifiable": ["unverifiable", "cannot_determine", "partial", "incomplete", "failed", "error"],
        "rejected_encrypted": ["rejected_encrypted", "rejected", "unverifiable", "failed", "error", "partial"],
    }
    for cand in synonyms.get(desired, [desired]):
        if cand in status_enum:
            return cand
    # Avoid picking a success-like label when desired != success
    if desired != "success":
        for val in status_enum:
            if val.lower() not in {"success", "completed", "ok", "done", "complete"}:
                return val
    return status_enum[0] if desired=="success" else desired


def _blank(val):
    if isinstance(val,str):
        return not val.strip()
    if isinstance(val,dict):
        return all(_blank(v) for v in val.values())
    if isinstance(val,list):
        return all(_blank(v) for v in val)
    return val is None


def find_unresolved_required_fields(payload: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Keep zero and false as data. Check nested required fields as well as containers."""
    missing=[]
    def visit(val,schema,path):
        if _blank(val):
            missing.append(path)
            return
        if not isinstance(schema,dict):
            return
        if isinstance(val,dict):
            for k in schema.get("required",[]) or []:
                visit(val.get(k),schema.get("properties",{}).get(k,{}),path+"/"+str(k))
        elif isinstance(val,list) and isinstance(schema.get("items"),dict):
            for i,v in enumerate(val):
                visit(v,schema["items"],path+"/"+str(i))
    raw=spec.get("raw_contract")
    props=raw.get("properties",{}) if isinstance(raw,dict) else {}
    for name in spec["required_keys"]:
        if name not in {"case_id","status","sources","uncertainty","change_records"}:
            visit(payload.get(name),props.get(name,{}),name)
    return missing


def init_checkpoint(
    spec: dict[str, Any],
    result_path: Path,
    note: str = "Initial partial contract checkpoint created prior to heavy PDF extraction.",
    *, persist: bool = True,
) -> dict[str, Any]:
    """Write immediate valid partial result.json respecting closed additionalProperties schemas."""
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])

    if can_write_top_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    if can_write_top_key("status", spec):
        payload["status"] = choose_allowed_status("partial", spec.get("status_enum"))
    if can_write_top_key("sources", spec) and not isinstance(payload.get("sources"), list):
        payload["sources"] = []
    if can_write_top_key("uncertainty", spec) and not isinstance(payload.get("uncertainty"), list):
        payload["uncertainty"] = []
    if can_write_top_key("change_records", spec) and not isinstance(payload.get("change_records"), list):
        payload["change_records"] = []

    if isinstance(payload.get("change_records"), list):
        append_generated(payload, spec, "change_records", {
            "timestamp": utc_now_iso(),
            "stage": "init_checkpoint",
            "detail": note,
        })

    if spec.get("case_parse_error") and isinstance(payload.get("uncertainty"), list):
        append_generated(payload, spec, "uncertainty", {
            "issue_type": "malformed_case_json",
            "status": "warning",
            "detail": spec["case_parse_error"],
        })

    if spec["contract_kind"] == "prose" and isinstance(payload.get("uncertainty"), list):
        append_generated(payload, spec, "uncertainty", {
            "issue_type": "prose_output_contract",
            "status": "needs_agent_field_mapping",
            "detail": "output_contract is specified in prose; verify field names against task.md before finalization.",
        })

    if persist:
        atomic_write_json(result_path,payload)
        # A new parse supersedes all earlier field assignments, even if an ID was reused.
        old=result_path.parent/"field_provenance.json"
        if old.exists():
            atomic_write_json(old,{"case_id":spec["case_id"],"field_provenance":[]})
    return payload


def _set_json_pointer(doc: dict[str, Any], pointer: str, value: Any) -> None:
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
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                raise IndexError(f"JSON Pointer list index {idx} out of range for '{pointer}'")
            cur = cur[idx]
        else:
            raise TypeError(f"Cannot traverse non-container at '{part}' in '{pointer}'")
    last = parts[-1]
    if isinstance(cur, dict):
        cur[last] = value
    elif isinstance(cur, list):
        idx = int(last)
        if idx == len(cur):
            cur.append(value)
        elif 0 <= idx < len(cur):
            cur[idx] = value
        else:
            raise IndexError(f"JSON Pointer target index {idx} out of range for '{pointer}'")
    else:
        raise TypeError(f"Cannot set property '{last}' on non-container")


def load_evidence_index(evidence_jsonl: Path | None) -> dict[str, dict[str, Any]]:
    """Load evidence.jsonl safely, indexing both canonical `d1_p1_b001` IDs and unique short `p1_b001` aliases."""
    index: dict[str, dict[str, Any]] = {}
    ambiguous=set()
    alias_counts: dict[str, int] = {}
    alias_records: dict[str, dict[str, Any]] = {}
    if not evidence_jsonl or not evidence_jsonl.is_file():
        return index
    for line in evidence_jsonl.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        eid = rec.get("evidence_id") or rec.get("block_id") or rec.get("table_id") or rec.get("equation_id") or rec.get("region_id")
        if not eid:
            continue
        eid_s = str(eid)
        if eid_s in index:
            ambiguous.add(eid_s)
        index[eid_s] = rec
        # Register short alias without leading `d<N>_` ONLY when unambiguous across single-PDF cases
        if "_" in eid_s and eid_s.startswith("d") and eid_s.split("_", 1)[0][1:].isdigit():
            short_id = eid_s.split("_", 1)[1]
            alias_counts[short_id] = alias_counts.get(short_id, 0) + 1
            alias_records[short_id] = rec

    for short_id, cnt in alias_counts.items():
        if cnt == 1 and short_id not in index:
            index[short_id] = alias_records[short_id]

    for name in ambiguous:
        index.pop(name,None)
    return index


def promote_referenced_previews(
    payload: dict[str, Any],
    work_dir: Path | None,
    output_root: Path,
    *, deferred: dict[Path,Path] | None = None,
) -> tuple[list[str], list[str]]:
    """Check work/preview references. Finalization defers writes until all checks pass."""
    copies=deferred if deferred is not None else {}
    missing=[]
    visited=set()
    def rewrite(v):
        name=v.replace("\\","/")
        parts=name.split("/")
        if len(parts)!=2 or parts[0] not in {"crops","previews"} or not parts[1] or ":" in parts[1]:
            missing.append(v)
            return None
        source=work_dir if parts[0]=="crops" else output_root
        dest=output_root/"previews"/parts[1]
        if source is None:
            missing.append(v)
            return None
        src=source/name
        try:
            ok=(src.suffix.lower()==".png" and not src.is_symlink() and not src.parent.is_symlink()
                and src.resolve().parent==source.resolve()/parts[0] and src.is_file()
                and not dest.is_symlink() and not dest.parent.is_symlink()
                and dest.resolve().parent==output_root.resolve()/"previews")
        except (OSError,ValueError,RuntimeError):
            ok=False
        if not ok:
            missing.append(v)
            return None
        if parts[0]=="crops":
            copies[dest]=src
        return "previews/"+parts[1]
    def visit(obj):
        # The same records can belong to both uncertainty and the review queue.
        # A rewritten preview path is not on disk until traversal is complete.
        if isinstance(obj, (dict, list)):
            if id(obj) in visited:
                return
            visited.add(id(obj))
        if isinstance(obj,dict):
            for k,v in obj.items():
                if k in ("crop_path","preview_path") and isinstance(v,str) and v:
                    obj[k]=rewrite(v)
                else:
                    visit(v)
        elif isinstance(obj,list):
            for v in obj:
                visit(v)
    visit(payload)
    if deferred is None:
        for dst,src in copies.items():
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(src,dst)
    return ["previews/"+p.name for p in copies],list(dict.fromkeys(missing))


def _matches_json_type(val: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return val is None
    if expected_type == "boolean":
        return isinstance(val, bool)
    if expected_type == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected_type == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected_type == "string":
        return isinstance(val, str)
    if expected_type == "array":
        return isinstance(val, list)
    if expected_type == "object":
        return isinstance(val, dict)
    return True


def _validate_schema_node(val: Any, schema: dict[str, Any], path: str, errors: list[str]) -> None:
    t = schema.get("type")
    if isinstance(t, str):
        if not _matches_json_type(val, t):
            errors.append(f"{path}: expected type '{t}', got {type(val).__name__}")
            return
    elif isinstance(t, list):
        if not any(_matches_json_type(val, sub_t) for sub_t in t if isinstance(sub_t, str)):
            errors.append(f"{path}: expected one of types {t}, got {type(val).__name__}")
            return

    if "enum" in schema and isinstance(schema["enum"], list):
        if val not in schema["enum"]:
            errors.append(f"{path}: value {val!r} not in enum {schema['enum']}")

    if isinstance(val, dict):
        req = schema.get("required", [])
        if isinstance(req, list):
            for rk in req:
                if rk not in val:
                    errors.append(f"{path}: missing required property '{rk}'")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False and isinstance(props, dict):
            for k in val:
                if k not in props:
                    errors.append(f"{path}: unauthorized additional property '{k}'")
        if isinstance(props, dict):
            for k, sub_s in props.items():
                if k in val and isinstance(sub_s, dict):
                    _validate_schema_node(val[k], sub_s, f"{path}/{k}", errors)
    elif isinstance(val, list):
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for idx, item in enumerate(val):
                _validate_schema_node(item, items_schema, f"{path}[{idx}]", errors)


def validate_result_payload(payload: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Verify contract compliance including recursive JSON Schema & closed-schema checks."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["Result payload root must be a JSON object"]

    if can_write_top_key("case_id", spec):
        if payload.get("case_id") != spec["case_id"] or type(payload.get("case_id")) is not type(spec["case_id"]):
            errors.append(f"case_id mismatch: expected {spec['case_id']!r}, got {payload.get('case_id')!r}")

    for rk in spec.get("required_keys", []):
        if rk not in payload:
            errors.append(f"Missing required output_contract key: {rk}")

    for mandatory in ("status", "sources", "uncertainty", "change_records"):
        if can_write_top_key(mandatory, spec) and mandatory not in payload:
            errors.append(f"Missing runtime audit key: {mandatory}")

    if spec["contract_kind"] == "json_schema" and isinstance(spec.get("raw_contract"), dict):
        _validate_schema_node(payload, spec["raw_contract"], "", errors)
    elif spec.get("status_enum") and payload.get("status") not in spec["status_enum"]:
        errors.append(f"status {payload.get('status')!r} not in allowed enum {spec['status_enum']}")

    return errors


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    evidence_jsonl: Path | None = None,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    work_dir: Path | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Apply verified semantic patches, enforce citation traceability, promote previews, and validate."""
    spec = inspect_case_contract(case_path)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    if work_dir is None and evidence_jsonl is not None:
        work_dir = evidence_jsonl.parent

    def fail(reason):
        return {"status":"validation_failed","result_path":str(result_path),"validation_errors":[str(reason)]}
    def same_case(other):
        return type(other) is type(spec["case_id"]) and other==spec["case_id"]
    if case_path is not None and (not case_path.is_file() or spec["case_parse_error"]):
        return fail(spec["case_parse_error"] or "missing case")
    if result_path.is_file():
        payload=json.loads(result_path.read_text(encoding="utf-8-sig"))
        if not isinstance(payload,dict):
            return fail("result must be an object")
        if case_path is None and "case_id" in payload:
            spec["case_id"]=payload["case_id"]
        if "case_id" in payload and not same_case(payload["case_id"]):
            return fail("case_id mismatch; run a new parse in a separate directory")
    else:
        payload=init_checkpoint(spec,result_path,persist=False)

    ev_index = load_evidence_index(evidence_jsonl)
    unresolved_citations: list[str] = []
    uncited_patches: list[str] = []
    field_provenance: list[dict[str, Any]] = []
    cited_records: list[dict[str, Any]] = []

    prov_out=out_dir/"field_provenance.json"
    if prov_out.is_file() and result_path.is_file():
        history=json.loads(prov_out.read_text(encoding="utf-8-sig"))
        if isinstance(history,dict) and same_case(history.get("case_id")):
            field_provenance=[r for r in history.get("field_provenance",[]) if isinstance(r,dict) and r.get("path")]

    if patch_path and patch_path.is_file():
        patch_data = json.loads(patch_path.read_text(encoding="utf-8-sig"))
        if not isinstance(patch_data, dict):
            raise ValueError("agent_patch.json root must be a JSON object")

        if "case_id" in patch_data and not same_case(patch_data["case_id"]):
            return fail("patch case_id mismatch")
        if "patches" in patch_data and not isinstance(patch_data["patches"],list):
            return fail("patches must be an array")
        if isinstance(patch_data.get("patches"), list):
            for entry in patch_data["patches"]:
                if not isinstance(entry,dict):
                    return fail("patch entry must be an object")
                ptr=entry.get("path")
                if not isinstance(ptr,str) or not ptr.startswith("/") or ptr.startswith("//") or ptr=="/" or re.search("~(?![01])",ptr):
                    return fail(f"invalid JSON Pointer: {ptr!r}")
                top_key=ptr.split("/",2)[1].replace("~1","/").replace("~0","~")
                if top_key=="case_id":
                    return fail("a patch cannot change case_id")
                if not can_write_top_key(top_key, spec):
                    unresolved_citations.append(f"unauthorized_key:{top_key}")
                    continue

                eids = entry.get("evidence_ids")
                non_answer = entry.get("non_answer_status")
                valid_eids: list[str] = []
                if isinstance(eids, list) and eids:
                    for eid in eids:
                        eid_s = str(eid)
                        if eid_s in ev_index:
                            rec = ev_index[eid_s]
                            canonical_id = str(rec.get("evidence_id", eid_s))
                            valid_eids.append(canonical_id)
                            if not any(isinstance(s, dict) and s.get("evidence_id") == canonical_id for s in cited_records):
                                cited_records.append(rec)
                        else:
                            unresolved_citations.append(eid_s)
                elif not non_answer:
                    uncited_patches.append(ptr)

                if strict and _blank(entry.get("value")) and not non_answer:
                    return fail(f"empty value at {ptr}: give non_answer_status and reason")
                if non_answer and (not isinstance(non_answer,str) or not non_answer.strip() or not str(entry.get("reason") or "").strip()):
                    return fail(f"missing non-answer explanation at {ptr}")
                _set_json_pointer(payload, ptr, entry.get("value"))
                # Replacing an object also invalidates its previous children, and conversely.
                field_provenance=[r for r in field_provenance if not (
                    r["path"]==ptr or r["path"].startswith(ptr+"/") or ptr.startswith(r["path"]+"/"))]
                field_provenance.append({
                    "path": ptr,
                    "evidence_ids": valid_eids,
                    "non_answer_status": non_answer,
                    "reason": str(entry.get("reason", "")),
                })
        else:
            for k, v in patch_data.items():
                if k in ("case_id", "_note", "status") or not can_write_top_key(k, spec):
                    continue
                payload[k] = v
                if k not in ("sources", "uncertainty", "change_records"):
                    uncited_patches.append(f"/{k}")

        if "status" in patch_data and can_write_top_key("status", spec):
            payload["status"] = choose_allowed_status(str(patch_data["status"]), spec.get("status_enum"))

    for row in field_provenance:
        for eid in row.get("evidence_ids",[]):
            if evidence_jsonl is not None and eid not in ev_index:
                unresolved_citations.append(str(eid))
    if cited_records and can_write_top_key("sources", spec):
        existing_sources = payload.get("sources") if isinstance(payload.get("sources"), list) else []
        # Put explicitly cited evidence records first
        seen_eids = {str(r.get("evidence_id")) for r in cited_records}
        merged_sources = generated_field(spec, "sources", cited_records) + [
            s for s in existing_sources
            if isinstance(s, dict) and str(s.get("evidence_id")) not in seen_eids
        ]
        payload["sources"] = merged_sources

    if unresolved_citations and isinstance(payload.get("uncertainty"), list):
        append_generated(payload, spec, "uncertainty", {
            "issue_type": "unresolved_or_unauthorized_patch_references",
            "status": "warning",
            "detail": f"Patch contained unresolved references: {sorted(set(unresolved_citations))}",
        })
    if uncited_patches and isinstance(payload.get("uncertainty"), list):
        append_generated(payload, spec, "uncertainty", {
            "issue_type": "uncited_semantic_patch_fields",
            "status": "warning",
            "detail": f"Fields patched without explicit evidence_ids or non_answer_status: {uncited_patches}",
        })

    unresolved_req = find_unresolved_required_fields(payload, spec)
    if unresolved_req and isinstance(payload.get("uncertainty"), list):
        append_generated(payload, spec, "uncertainty", {
            "issue_type": "unresolved_required_contract_fields",
            "status": "partial",
            "fields": unresolved_req,
            "detail": f"Required contract fields remain empty/unresolved: {unresolved_req}",
        })

    if can_write_top_key("status", spec):
        if unresolved_citations or unresolved_req or uncited_patches or any(x.get("non_answer_status") for x in field_provenance):
            if str(payload.get("status", "")).lower() in {"success", "completed", "ok", "done", "complete"}:
                payload["status"] = choose_allowed_status("partial", spec.get("status_enum"))

    if can_write_top_key("case_id", spec):
        payload["case_id"] = spec["case_id"]

    pending={}
    preview_payload={"result":payload}
    if not can_write_top_key("sources",spec):
        preview_payload["cited"]=[copy.deepcopy(ev_index[e]) for r in field_provenance for e in r.get("evidence_ids",[]) if e in ev_index]
    promoted, missing_previews = promote_referenced_previews(preview_payload,work_dir,out_dir,deferred=pending)
    if missing_previews and isinstance(payload.get("uncertainty"), list):
        append_generated(payload, spec, "uncertainty", {
            "issue_type": "missing_preview_files",
            "status": "warning",
            "detail": f"Referenced crop/preview files could not be promoted: {missing_previews}",
        })

    if isinstance(payload.get("change_records"), list):
        append_generated(payload, spec, "change_records", {
            "timestamp": utc_now_iso(),
            "stage": "finalize",
            "detail": (
                f"Validated contract ({spec['contract_kind']}), cited_fields={len(field_provenance)}, "
                f"sources={len(payload.get('sources', []))}, uncertainty={len(payload.get('uncertainty', []))}, "
                f"promoted_previews={len(promoted)}."
            ),
        })

    errors = validate_result_payload(payload, spec)
    if strict:
        errors.extend("unknown citation or field: " + x for x in unresolved_citations)
        errors.extend("missing citation or non_answer_status: " + x for x in uncited_patches)
        errors.extend("unavailable preview: " + str(x) for x in missing_previews)
    if errors and strict:
        return {
            "status": "validation_failed",
            "result_path": str(result_path),
            "contract_kind": spec["contract_kind"],
            "validation_errors": errors,
            "sources_count": len(payload.get("sources", [])) if isinstance(payload.get("sources"), list) else 0,
            "uncertainty_count": len(payload.get("uncertainty", [])) if isinstance(payload.get("uncertainty"), list) else 0,
            "promoted_previews": promoted,
        }

    # The old result, field map and preview bytes remain untouched on validation failure.
    for dst,src in pending.items():
        dst.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(src,dst)
    if field_provenance or prov_out.exists():
        atomic_write_json(prov_out,{"case_id":spec["case_id"],"field_provenance":field_provenance})
    atomic_write_json(result_path, payload)
    return {
        "status": "finalized" if not errors else "finalized_with_warnings",
        "result_path": str(result_path),
        "contract_kind": spec["contract_kind"],
        "validation_errors": errors,
        "unresolved_required_fields": unresolved_req,
        "sources_count": len(payload.get("sources", [])) if isinstance(payload.get("sources"), list) else 0,
        "uncertainty_count": len(payload.get("uncertainty", [])) if isinstance(payload.get("uncertainty"), list) else 0,
        "promoted_previews": promoted,
    }


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Harbor case.json contract inspector and atomic result.json guard.")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Create immediate initial partial result.json from case.json")
    p_init.add_argument("--case", type=Path, required=True)
    p_init.add_argument("--result", type=Path, required=True)

    p_fin = sub.add_parser("finalize", help="Apply verified patches, promote previews, validate, and write result.json")
    p_fin.add_argument("--case", type=Path, required=False, default=None)
    p_fin.add_argument("--result", type=Path, required=True)
    p_fin.add_argument("--evidence", type=Path, required=False, default=None)
    p_fin.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p_fin.add_argument("--output-root", type=Path, required=False, default=None)
    p_fin.add_argument("--strict", action="store_true")

    return p


def main() -> int:
    args = _build_cli().parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, args.result)
        print(json.dumps({"status": "initialized", "case_id": spec["case_id"], "result": str(args.result)}, ensure_ascii=False))
        return 0
    if args.cmd == "finalize":
        summary = finalize_result(
            case_path=args.case,
            result_path=args.result,
            evidence_jsonl=args.evidence,
            patch_path=args.patch_if_present,
            output_root=args.output_root,
            strict=args.strict,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 2 if (args.strict and summary["validation_errors"]) else 0
    return 1


if __name__ == "__main__":
    ensure_utf8_paths()
    import sys
    # Structured CLI output must remain readable on redirected legacy consoles.
    if getattr(sys.stdout, "reconfigure", None) and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        raise SystemExit(main())
    except (ValueError,TypeError,IndexError,KeyError,OSError) as exc:
        print(json.dumps({"status":"validation_failed","validation_errors":[str(exc)]},ensure_ascii=False))
        raise SystemExit(2)
