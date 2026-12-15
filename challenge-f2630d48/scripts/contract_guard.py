#!/usr/bin/env python3
"""Harbor Runtime Contract Guard & Resources Manifest Resolver for G04 (`sci-figure-bilingual-typesetter`).

Guarantees:
1. Immediate (<30ms) atomic partial checkpoint preserving exact `case_id` value & type.
2. Closed JSON Schema awareness (`additionalProperties: false` at root and nested objects).
3. Schema-enum intelligent matching for `status` and `language_mode` (`en`/`zh`/`bilingual` vs Chinese/English labels).
4. Non-destructive finalization merging `result.json` and optional `agent_patch.json` atomically.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import tempfile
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
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Locate and parse environment/resources.yaml, resolving bundled files, fonts, and model/tool specs."""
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
            fonts: list[str] = []
            image_tools: list[dict[str, Any]] = []
            base_dir = cand.parent

            def _scan_item(item: Any) -> None:
                if not isinstance(item, dict):
                    return
                name = str(item.get("name") or item.get("id") or "")
                kind = str(item.get("kind") or item.get("type") or "").lower()
                raw_p = item.get("path") or item.get("file")
                if raw_p:
                    p = Path(str(raw_p))
                    full = p if p.is_absolute() else (base_dir / p)
                    full_s = str(full.resolve()) if full.exists() else str(full)
                    if name:
                        resolved_files[name] = full_s
                    if full_s.lower().endswith((".ttf", ".ttc", ".otf")):
                        fonts.append(full_s)
                if any(k in kind or k in name.lower() for k in ("image", "vision", "gen", "draw", "paint", "model", "endpoint")):
                    if item.get("endpoint") or item.get("url") or item.get("command") or kind in ("tool", "model", "api"):
                        image_tools.append(item)

            if isinstance(data, dict):
                for key in ("resources", "files", "inputs", "tools", "models", "fonts"):
                    seq = data.get(key)
                    if isinstance(seq, list):
                        for it in seq:
                            _scan_item(it)
                    elif isinstance(seq, dict):
                        for k_name, v_val in seq.items():
                            if isinstance(v_val, str):
                                _scan_item({"name": k_name, "path": v_val})
                            elif isinstance(v_val, dict):
                                d_copy = {"name": k_name}
                                d_copy.update(v_val)
                                _scan_item(d_copy)

            return {
                "present": True,
                "manifest_path": str(cand),
                "data": data,
                "resolved_paths": resolved_files,
                "fonts": fonts,
                "image_tools": image_tools,
            }
    return {"present": False, "resolved_paths": {}, "fonts": [], "image_tools": []}


def _default_for_schema(prop_schema: Any) -> Any:
    if not isinstance(prop_schema, dict):
        return None
    if "const" in prop_schema:
        return copy.deepcopy(prop_schema["const"])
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
    if t == "object" or ("properties" in prop_schema and t is None):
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
            loaded = json.loads(case_path.read_text(encoding="utf-8"))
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
    prop_schemas: dict[str, dict[str, Any]] = {}
    status_enum: list[str] | None = None
    allows_extra = True

    if isinstance(raw_contract, dict):
        if isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            if raw_contract.get("additionalProperties") is False:
                allows_extra = False
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fn = str(item["name"])
                    prop_schemas[fn] = item
                    initial_fields[fn] = _default_for_schema(item)
                    if fn == "status" and isinstance(item.get("enum"), list):
                        status_enum = [str(x) for x in item["enum"]]
                    if item.get("required", True):
                        required_keys.append(fn)
                elif isinstance(item, str):
                    initial_fields[item] = None
                    required_keys.append(item)
        elif raw_contract.get("type") == "object" or "properties" in raw_contract or "additionalProperties" in raw_contract:
            contract_kind = "json_schema"
            if raw_contract.get("additionalProperties") is False:
                allows_extra = False
            props = raw_contract.get("properties", {})
            if isinstance(props, dict):
                for k, sub in props.items():
                    if isinstance(sub, dict):
                        prop_schemas[k] = sub
                    initial_fields[k] = _default_for_schema(sub)
                    if k == "status" and isinstance(sub, dict) and isinstance(sub.get("enum"), list):
                        status_enum = [str(x) for x in sub["enum"]]
            req = raw_contract.get("required", [])
            if isinstance(req, list):
                required_keys = [str(k) for k in req]
                for rk in required_keys:
                    initial_fields.setdefault(rk, None)
        else:
            contract_kind = "field_map"
            for k, v in raw_contract.items():
                if isinstance(v, dict):
                    prop_schemas[k] = v
                    initial_fields[k] = _default_for_schema(v)
                elif isinstance(v, str):
                    tl = v.lower()
                    prop_schemas[k] = {"type": "array" if ("list" in tl or "array" in tl) else ("object" if ("dict" in tl or "object" in tl) else ("boolean" if "bool" in tl else ("number" if ("int" in tl or "num" in tl or "float" in tl) else "string")))}
                    initial_fields[k] = _default_for_schema(prop_schemas[k])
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

    task_md = ""
    cands = ([case_path.parent / "task.md"] if case_path and case_path.is_file() else []) + [
        Path("/input/task.md"), Path("task.md"), Path("/app/work/task.md")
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
        "prop_schemas": prop_schemas,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "task_md": task_md,
    }


def can_write_key(key: str, spec: dict[str, Any]) -> bool:
    return bool(spec.get("allows_extra_top_keys", True)) or (key in spec.get("initial_fields", {})) or (key in spec.get("required_keys", []))


def choose_status(desired: str, status_enum: list[str] | None) -> str:
    if not status_enum:
        return desired
    if desired in status_enum:
        return desired
    syn = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable"],
        "success": ["success", "completed", "ok", "done", "complete", "passed"],
        "unverifiable": ["unverifiable", "cannot_determine", "partial", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "partial"],
    }
    for c in syn.get(desired, [desired]):
        for ev in status_enum:
            if ev.lower() == c.lower():
                return ev
    if desired != "success":
        for v in status_enum:
            if v.lower() not in {"success", "completed", "ok", "done", "complete", "passed"}:
                return v
    return status_enum[0]


def choose_language_value(canonical_lang: str, prop_schema: dict[str, Any] | None) -> str:
    """Adapt canonical `'en' | 'zh' | 'bilingual'` to any enum declared in `output_contract`."""
    if not isinstance(prop_schema, dict) or not isinstance(prop_schema.get("enum"), list):
        return canonical_lang
    enums = [str(x) for x in prop_schema["enum"]]
    if canonical_lang in enums:
        return canonical_lang
    synonyms = {
        "en": ["en", "english", "eng", "en-us", "英文", "英文版", "纯英文"],
        "zh": ["zh", "zh-cn", "cn", "chinese", "中文", "中文版", "简体中文", "纯中文"],
        "bilingual": ["bilingual", "zh-en", "en-zh", "zh_en", "dual", "中英双语", "双语", "双语版", "中英文"],
    }
    for cand in synonyms.get(canonical_lang, [canonical_lang]):
        for ev in enums:
            if ev.lower() == cand.lower():
                return ev
    return canonical_lang


def sanitize_against_schema(value: Any, schema: dict[str, Any] | None) -> Any:
    """Recursively prune unauthorized keys on closed sub-objects and coerce compatible primitives."""
    if not isinstance(schema, dict):
        return value
    if "const" in schema:
        return copy.deepcopy(schema["const"])
    for comb in ("anyOf", "oneOf"):
        variants = schema.get(comb)
        if isinstance(variants, list) and variants:
            non_null = [s for s in variants if isinstance(s, dict) and s.get("type") != "null"]
            if value is None and len(non_null) < len(variants):
                return None
            return sanitize_against_schema(value, non_null[0] if non_null else variants[0])

    t = schema.get("type")
    if isinstance(t, list):
        if value is None and "null" in t:
            return None
        t = [x for x in t if x != "null"][0] if any(x != "null" for x in t) else "string"

    if (t == "object" or ("properties" in schema and t is None)) and isinstance(value, dict):
        out = dict(value)
        props = schema.get("properties", {})
        if isinstance(props, dict):
            for rk in schema.get("required", []):
                if rk not in out and rk in props:
                    out[rk] = _default_for_schema(props[rk])
            for k, sub_s in props.items():
                if k in out and isinstance(sub_s, dict):
                    out[k] = sanitize_against_schema(out[k], sub_s)
            if schema.get("additionalProperties") is False:
                allowed = set(props.keys()) | set(schema.get("required", []))
                out = {k: v for k, v in out.items() if k in allowed}
        return out

    if t == "array" and isinstance(value, list):
        item_s = schema.get("items")
        if isinstance(item_s, dict):
            return [sanitize_against_schema(v, item_s) for v in value]
        return value

    if t == "string" and value is not None and not isinstance(value, str):
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)
    if t == "integer" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(round(value))
    if t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if t == "boolean" and not isinstance(value, bool):
        return bool(value)
    return value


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
    """Non-destructively merge patches/edits, enforce closed schemas recursively, and atomically save."""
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

    patch_parse_err: str | None = None
    if patch_path and patch_path.is_file():
        try:
            pdata = json.loads(patch_path.read_text(encoding="utf-8"))
        except Exception as exc:
            pdata = None
            patch_parse_err = str(exc)
        if isinstance(pdata, dict):
            if isinstance(pdata.get("patches"), list):
                for entry in pdata["patches"]:
                    if isinstance(entry, dict) and entry.get("path"):
                        ptr = str(entry["path"])
                        if ptr not in ("/case_id", "case_id"):
                            try:
                                set_json_pointer(payload, ptr, entry.get("value"))
                            except Exception as exc:
                                patch_parse_err = f"pointer {ptr}: {exc}"
            else:
                for k, v in pdata.items():
                    if k not in ("case_id", "_note"):
                        payload[k] = v
            if "status" in payload and can_write_key("status", spec):
                payload["status"] = choose_status(str(payload["status"]), spec.get("status_enum"))

    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    unresolved: list[str] = []
    for rk in spec["required_keys"]:
        if rk in meta_keys:
            continue
        val = payload.get(rk)
        if val in (None, ""):
            unresolved.append(rk)
        elif isinstance(val, dict):
            sub_s = spec.get("prop_schemas", {}).get(rk, {})
            for srk in (sub_s.get("required", []) if isinstance(sub_s, dict) else []):
                if val.get(srk) in (None, ""):
                    unresolved.append(f"{rk}.{srk}")

    if patch_parse_err and isinstance(payload.get("uncertainty"), list):
        payload["uncertainty"].append({"issue_type": "patch_parse_warning", "detail": patch_parse_err})

    if unresolved and can_write_key("status", spec):
        if str(payload.get("status", "")).lower() in {"success", "completed", "ok", "done", "complete", "passed"}:
            payload["status"] = choose_status("partial", spec.get("status_enum"))
        if isinstance(payload.get("uncertainty"), list):
            payload["uncertainty"].append({
                "issue_type": "unresolved_required_fields",
                "fields": unresolved,
                "detail": f"Required fields still empty: {unresolved}",
            })

    if isinstance(payload.get("change_records"), list):
        payload["change_records"].append({
            "timestamp": utc_now_iso(),
            "stage": "finalize",
            "detail": f"Finalized result.json (contract={spec['contract_kind']}, unresolved={unresolved}).",
        })

    # Final schema sanitation pass AFTER diagnostics so nested closed objects remain 100% schema-valid
    for k, p_schema in spec.get("prop_schemas", {}).items():
        if k in payload:
            payload[k] = sanitize_against_schema(payload[k], p_schema)

    if not spec["allows_extra_top_keys"]:
        allowed = set(spec["initial_fields"].keys()) | set(spec["required_keys"])
        for k in list(payload.keys()):
            if k not in allowed:
                del payload[k]

    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]

    atomic_write_json(result_path, payload)
    return {
        "status": "finalized",
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "unresolved_required_fields": unresolved,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard for G04 scientific figure typesetting")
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
