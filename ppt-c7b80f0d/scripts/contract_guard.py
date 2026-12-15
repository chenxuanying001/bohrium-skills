#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Tiered Input Discovery & Strict Schema Validator (v3.0).

Key v3.0 guarantees (Python 3.10+ compatible):
1. Four-tier deterministic input discovery (`override -> case_explicit -> task_prose ->
   resources_manifest -> directory_heuristic`) with explicit precedence, competing-candidate
   provenance, Unicode/space-safe prose filename parsing, missing-declared-file blocking, and
   stable document-scoped IDs (`doc_01`, `doc_02`, ...) even when basenames collide.
2. Normalized constraint object separating `frozen` constraints (`exact_slide_count`,
   `min_slides`, `max_slides`, `duration_minutes`, `audience`, `language`) from advisory
   `suggested_slide_count` defaults, with strict boolean/float rejection, compound duration
   parsing, negative-number blocking, and conflict detection.
3. Cycle-safe JSON Schema `$ref`/`$defs` resolution, intersection-preserving `allOf` validation,
   discriminator-aware `oneOf`/`anyOf` branch selection, overlapping `properties` +
   `patternProperties` pruning, full-length array required-field walking (no 20-item cap),
   legal `null`/empty-string handling, and candidate-copy validation BEFORE atomic publication
   so invalid patches never overwrite a valid `result.json`.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import Any

PIPELINE_RESERVED_TOP_KEYS = {"case_id", "status"}
SUCCESS_STATUS_TOKENS = {"success", "completed", "ok", "done", "complete", "passed"}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _is_real_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_real_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _coerce_strict_positive_int(val: Any) -> int | None:
    if _is_real_int(val) and int(val) > 0:
        return int(val)
    return None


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


def _parse_command_argv(raw_cmd: Any, base_dir: Path | None = None) -> list[str]:
    if isinstance(raw_cmd, list):
        argv = [str(x).strip() for x in raw_cmd if str(x).strip()]
    elif isinstance(raw_cmd, str) and raw_cmd.strip():
        try:
            argv = shlex.split(raw_cmd.strip(), posix=(os.name != "nt"))
        except Exception:
            argv = raw_cmd.strip().split()
    else:
        return []
    if not argv:
        return []
    exe = argv[0].strip("\"'")
    argv[0] = exe
    if base_dir is not None and ("/" in exe or "\\" in exe) and not Path(exe).is_absolute():
        rel_cand = (base_dir / exe).resolve()
        if rel_cand.is_file():
            argv[0] = str(rel_cand)
    return argv


def _resolve_executable_argv(argv: list[str]) -> dict[str, Any]:
    if not argv:
        return {"available": False, "binary": None, "argv": []}
    exe = argv[0]
    p = Path(exe)
    if p.is_absolute() or "/" in exe or "\\" in exe:
        if p.is_file():
            resolved = str(p.resolve())
            return {"available": True, "binary": resolved, "argv": [resolved] + argv[1:]}
    found = shutil.which(exe)
    if found:
        return {"available": True, "binary": found, "argv": [found] + argv[1:]}
    return {"available": False, "binary": None, "argv": argv}


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Locate and parse environment/resources.yaml, separating data documents from executable tools."""
    roots = list(search_roots or []) + [
        Path("environment"),
        Path("/app/environment"),
        Path("/environment"),
        Path("/input/environment"),
        Path("/input"),
    ]
    seen_cands: set[str] = set()
    for r in roots:
        cand = r / "resources.yaml" if r.name != "resources.yaml" else r
        try:
            ckey = str(cand.resolve()) if cand.exists() else str(cand)
        except Exception:
            ckey = str(cand)
        if ckey in seen_cands:
            continue
        seen_cands.add(ckey)
        if cand.is_file():
            raw = cand.read_text(encoding="utf-8", errors="replace")
            data: Any = None
            parse_error: str | None = None
            try:
                import yaml  # type: ignore
                data = yaml.safe_load(raw)
            except Exception as exc:
                parse_error = str(exc)
                data = None
            resolved_files: dict[str, dict[str, Any]] = {}
            resolved_tools: dict[str, dict[str, Any]] = {}
            base_dir = cand.parent
            if isinstance(data, dict):
                items = data.get("resources", [])
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict) or not item.get("name"):
                            continue
                        nm = str(item["name"])
                        kind = str(item.get("kind") or "").lower().strip()
                        iface = str(item.get("interface") or item.get("adapter") or item.get("tool_type") or "").lower().strip()
                        cmd_raw = item.get("command") or item.get("argv") or item.get("binary") or item.get("executable")
                        if kind == "tool" or cmd_raw is not None:
                            t_val = cmd_raw if cmd_raw is not None else item.get("path")
                            argv = _parse_command_argv(t_val, base_dir=base_dir)
                            if argv:
                                resolved_tools[nm] = {"argv": argv, "interface": iface}
                        elif item.get("path"):
                            p = Path(str(item["path"]))
                            full = p if p.is_absolute() else (base_dir / p)
                            resolved_files[nm] = {
                                "kind": kind or "data",
                                "path": str(full.resolve()) if full.exists() else str(full),
                                "exists": full.is_file(),
                                "role": str(item.get("role") or ""),
                            }
                tools_sec = data.get("tools", {})
                if isinstance(tools_sec, dict):
                    for tk, tv in tools_sec.items():
                        if isinstance(tv, (str, list)):
                            argv = _parse_command_argv(tv, base_dir=base_dir)
                            if argv:
                                resolved_tools[str(tk)] = {"argv": argv, "interface": ""}
                        elif isinstance(tv, dict):
                            raw_t = tv.get("command") or tv.get("argv") or tv.get("binary") or tv.get("executable") or tv.get("path")
                            iface = str(tv.get("interface") or tv.get("adapter") or tv.get("type") or "").lower().strip()
                            argv = _parse_command_argv(raw_t, base_dir=base_dir)
                            if argv:
                                resolved_tools[str(tk)] = {"argv": argv, "interface": iface}
            return {
                "present": True,
                "manifest_path": str(cand),
                "parse_error": parse_error,
                "data": data if isinstance(data, dict) else {},
                "resolved_files": resolved_files,
                "resolved_paths": {k: v["path"] for k, v in resolved_files.items() if v.get("exists")},
                "resolved_tools": {k: v["argv"] for k, v in resolved_tools.items()},
                "resolved_tool_specs": resolved_tools,
            }
    return {
        "present": False,
        "manifest_path": None,
        "parse_error": None,
        "data": {},
        "resolved_files": {},
        "resolved_paths": {},
        "resolved_tools": {},
        "resolved_tool_specs": {},
    }


def _infer_tool_interface(role_key: str, declared_iface: str, argv: list[str], manifest_name: str = "") -> str:
    joined = f"{declared_iface} {manifest_name} {' '.join(argv)}".lower()
    if role_key == "office_renderer":
        if "soffice" in joined or "libreoffice" in joined or "office-renderer" in joined:
            return "libreoffice_cli"
        return declared_iface or "libreoffice_cli"
    if role_key == "pdf_render_tool":
        if "mutool" in joined:
            return "mutool_draw"
        if "pdftoppm" in joined or "poppler" in joined or "pdf-render" in joined:
            return "pdftoppm"
        return declared_iface or "generic_pdf_rasterizer"
    if role_key == "ocr_tool":
        if "tesseract" in joined or "ocr-tool" in joined:
            return "tesseract_cli"
        return declared_iface or "tesseract_cli"
    return declared_iface or "unknown"


def discover_runtime_tools(resources_info: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Resolve `office-renderer`, `pdf-render-tool`, and `ocr-tool` with explicit adapter interfaces."""
    t_specs = (resources_info or {}).get("resolved_tool_specs", {})
    if not isinstance(t_specs, dict) or not t_specs:
        raw_rt = (resources_info or {}).get("resolved_tools", {})
        t_specs = {k: {"argv": v, "interface": ""} for k, v in raw_rt.items()} if isinstance(raw_rt, dict) else {}

    def _find_tool(role_key: str, match_tokens: tuple[str, ...], path_names: tuple[str, ...], std_paths: tuple[str, ...] = ()) -> dict[str, Any]:
        for k, spec_obj in t_specs.items():
            argv = list(spec_obj.get("argv") or [])
            iface = str(spec_obj.get("interface") or "")
            joined = (k + " " + iface + " " + " ".join(argv)).lower()
            if any(tok in joined for tok in match_tokens):
                chk = _resolve_executable_argv(argv)
                if chk["available"]:
                    chk["source"] = f"resources_manifest:{k}"
                    chk["interface"] = _infer_tool_interface(role_key, iface, chk["argv"], k)
                    return chk
        for nm in path_names:
            found = shutil.which(nm)
            if found:
                return {
                    "available": True,
                    "binary": found,
                    "argv": [found],
                    "source": f"system_path:{nm}",
                    "interface": _infer_tool_interface(role_key, "", [found], nm),
                }
        for sp in std_paths:
            if Path(sp).is_file():
                return {
                    "available": True,
                    "binary": sp,
                    "argv": [sp],
                    "source": "standard_install_path",
                    "interface": _infer_tool_interface(role_key, "", [sp], Path(sp).name),
                }
        return {"available": False, "binary": None, "argv": [], "source": "unavailable", "interface": "none"}

    office = _find_tool(
        "office_renderer",
        ("office-renderer", "soffice", "libreoffice"),
        ("soffice", "libreoffice"),
        (
            "/usr/bin/soffice",
            "/usr/bin/libreoffice",
            "/usr/local/bin/soffice",
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ),
    )
    pdf_render = _find_tool(
        "pdf_render_tool",
        ("pdf-render", "pdftoppm", "mutool"),
        ("pdftoppm", "mutool"),
    )
    ocr = _find_tool(
        "ocr_tool",
        ("ocr-tool", "tesseract"),
        ("tesseract",),
    )
    return {
        "office_renderer": office,
        "pdf_render_tool": pdf_render,
        "ocr_tool": ocr,
    }


def discover_office_renderer(resources_info: dict[str, Any] | None = None) -> dict[str, Any]:
    return discover_runtime_tools(resources_info)["office_renderer"]


def _unescape_json_pointer_token(tok: str) -> str:
    return tok.replace("~1", "/").replace("~0", "~")


def _escape_json_pointer_token(tok: str) -> str:
    return str(tok).replace("~", "~0").replace("/", "~1")


def _resolve_local_ref_only(
    schema: Any,
    root_schema: dict[str, Any] | None,
    _seen: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Resolve `#/...` `$ref` chains with cycle protection without lossy flattening of `allOf`."""
    if not isinstance(schema, dict):
        return {}
    ref = schema.get("$ref")
    if isinstance(ref, str) and root_schema and ref.startswith("#"):
        if ref in _seen:
            return {k: v for k, v in schema.items() if k != "$ref"}
        cur: Any = root_schema
        if ref.startswith("#/"):
            for part in ref[2:].split("/"):
                key = _unescape_json_pointer_token(part)
                if isinstance(cur, dict) and key in cur:
                    cur = cur[key]
                else:
                    cur = None
                    break
        elif ref == "#":
            cur = root_schema
        else:
            cur = None
        if isinstance(cur, dict):
            resolved_target = _resolve_local_ref_only(cur, root_schema, _seen | {ref})
            siblings = {k: v for k, v in schema.items() if k != "$ref"}
            if not siblings:
                return resolved_target
            # Keep both target and sibling constraints via allOf intersection when keys overlap!
            overlap = set(resolved_target.keys()) & set(siblings.keys()) - {"$defs", "definitions", "title", "description"}
            if not overlap:
                merged = dict(resolved_target)
                merged.update(siblings)
                return merged
            return {"allOf": [resolved_target, siblings]}
    return schema


def _effective_object_view(schema: Any, root_schema: dict[str, Any] | None) -> dict[str, Any]:
    """Collect merged properties, required keys, and strictest additionalProperties across `allOf`."""
    resolved = _resolve_local_ref_only(schema, root_schema)
    if not isinstance(resolved, dict):
        return {}
    if not isinstance(resolved.get("allOf"), list) or not resolved["allOf"]:
        return resolved

    props_by_key: dict[str, list[dict[str, Any]]] = {}
    pat_props: dict[str, list[dict[str, Any]]] = {}
    req_acc: list[str] = []
    addl_false = False
    addl_schemas: list[dict[str, Any]] = []
    types_seen: list[Any] = []
    enums_seen: list[list[Any]] = []
    sub_branches: list[dict[str, Any]] = []
    consts_seen: list[Any] = []
    items_schemas: list[dict[str, Any]] = []
    min_items_seen: list[int] = []
    max_items_seen: list[int] = []
    min_len_seen: list[int] = []
    max_len_seen: list[int] = []
    mins_seen: list[float] = []
    maxs_seen: list[float] = []
    patterns_seen: list[str] = []

    all_parts = list(resolved["allOf"]) + [{k: v for k, v in resolved.items() if k != "allOf"}]
    for part in all_parts:
        rp = _effective_object_view(part, root_schema)
        if not rp:
            continue
        sub_branches.append(rp)
        if "type" in rp:
            types_seen.append(rp["type"])
        if "const" in rp:
            consts_seen.append(rp["const"])
        if isinstance(rp.get("enum"), list):
            enums_seen.append(rp["enum"])
        if isinstance(rp.get("items"), dict):
            items_schemas.append(rp["items"])
        if _is_real_int(rp.get("minItems")):
            min_items_seen.append(int(rp["minItems"]))
        if _is_real_int(rp.get("maxItems")):
            max_items_seen.append(int(rp["maxItems"]))
        if _is_real_int(rp.get("minLength")):
            min_len_seen.append(int(rp["minLength"]))
        if _is_real_int(rp.get("maxLength")):
            max_len_seen.append(int(rp["maxLength"]))
        if _is_real_num(rp.get("minimum")):
            mins_seen.append(float(rp["minimum"]))
        if _is_real_num(rp.get("maximum")):
            maxs_seen.append(float(rp["maximum"]))
        if isinstance(rp.get("pattern"), str):
            patterns_seen.append(rp["pattern"])
        if isinstance(rp.get("properties"), dict):
            for pk, pv in rp["properties"].items():
                if isinstance(pv, dict):
                    props_by_key.setdefault(pk, []).append(pv)
        if isinstance(rp.get("patternProperties"), dict):
            for pat, pv in rp["patternProperties"].items():
                if isinstance(pv, dict):
                    pat_props.setdefault(pat, []).append(pv)
        if isinstance(rp.get("required"), list):
            for rk in rp["required"]:
                if rk not in req_acc:
                    req_acc.append(rk)
        ap = rp.get("additionalProperties", True)
        if ap is False:
            addl_false = True
        elif isinstance(ap, dict):
            addl_schemas.append(ap)

    view: dict[str, Any] = {"_allOf_branches": sub_branches}
    if types_seen:
        # Intersect allowed types
        type_sets = [set(t) if isinstance(t, list) else {t} for t in types_seen]
        common_t = set.intersection(*type_sets) if type_sets else set()
        if not common_t:
            view["_impossible_intersection"] = True
        elif len(common_t) == 1:
            view["type"] = next(iter(common_t))
        else:
            view["type"] = sorted(str(x) for x in common_t)
    if enums_seen:
        common_e = [x for x in enums_seen[0] if all(x in es for es in enums_seen[1:])]
        view["enum"] = common_e
        if not common_e:
            view["_impossible_intersection"] = True
    if consts_seen:
        first_c = consts_seen[0]
        view["const"] = first_c
        if any(c != first_c or type(c) is not type(first_c) for c in consts_seen[1:]):
            view["_impossible_intersection"] = True
    if items_schemas:
        view["items"] = items_schemas[0] if len(items_schemas) == 1 else {"allOf": items_schemas}
    if min_items_seen:
        view["minItems"] = max(min_items_seen)
    if max_items_seen:
        view["maxItems"] = min(max_items_seen)
    if min_len_seen:
        view["minLength"] = max(min_len_seen)
    if max_len_seen:
        view["maxLength"] = min(max_len_seen)
    if mins_seen:
        view["minimum"] = max(mins_seen)
    if maxs_seen:
        view["maximum"] = min(maxs_seen)
        if mins_seen and max(mins_seen) > min(maxs_seen):
            view["_impossible_intersection"] = True
    if patterns_seen:
        view["pattern"] = patterns_seen[0]
    if props_by_key:
        merged_props: dict[str, Any] = {}
        for pk, sch_list in props_by_key.items():
            merged_props[pk] = sch_list[0] if len(sch_list) == 1 else {"allOf": sch_list}
        view["properties"] = merged_props
    if pat_props:
        merged_pats: dict[str, Any] = {}
        for pat, sch_list in pat_props.items():
            merged_pats[pat] = sch_list[0] if len(sch_list) == 1 else {"allOf": sch_list}
        view["patternProperties"] = merged_pats
    if req_acc:
        view["required"] = req_acc
    if addl_false:
        view["additionalProperties"] = False
    elif addl_schemas:
        view["additionalProperties"] = addl_schemas[0] if len(addl_schemas) == 1 else {"allOf": addl_schemas}
    for carry_k in ("default", "oneOf", "anyOf"):
        if carry_k in resolved:
            view[carry_k] = resolved[carry_k]
    return view


def _resolve_schema_ref(schema: Any, root_schema: dict[str, Any] | None) -> dict[str, Any]:
    return _effective_object_view(schema, root_schema)


def _schema_allows_null(schema: Any, root_schema: dict[str, Any] | None) -> bool:
    resolved = _effective_object_view(schema, root_schema)
    if not resolved:
        return True
    t = resolved.get("type")
    if t == "null" or (isinstance(t, list) and "null" in t):
        return True
    if "const" in resolved and resolved["const"] is None:
        return True
    if isinstance(resolved.get("enum"), list) and None in resolved["enum"]:
        return True
    for comb in ("anyOf", "oneOf"):
        if isinstance(resolved.get(comb), list):
            if any(_schema_allows_null(b, root_schema) for b in resolved[comb]):
                return True
    return False


def _validate_pure_schema(
    value: Any,
    schema: Any,
    root_schema: dict[str, Any] | None,
    ptr: str = "",
) -> list[str]:
    """Deterministic pure-Python JSON Schema validator supporting `$ref`, `allOf`, `oneOf`, `anyOf`, `patternProperties`."""
    if not isinstance(schema, dict):
        return []
    root_schema = root_schema or schema
    raw_resolved = _resolve_local_ref_only(schema, root_schema)
    errors: list[str] = []

    if isinstance(raw_resolved.get("allOf"), list):
        for sub in raw_resolved["allOf"]:
            errors.extend(_validate_pure_schema(value, sub, root_schema, ptr))
        rem = {k: v for k, v in raw_resolved.items() if k != "allOf"}
        if rem:
            errors.extend(_validate_pure_schema(value, rem, root_schema, ptr))
        return errors

    if isinstance(raw_resolved.get("anyOf"), list) and raw_resolved["anyOf"]:
        branch_errs = [_validate_pure_schema(value, b, root_schema, ptr) for b in raw_resolved["anyOf"]]
        if not any(len(be) == 0 for be in branch_errs):
            errors.append(f"{ptr or '<root>'}: value did not match any branch in anyOf")
            errors.extend(branch_errs[0][:2])

    if isinstance(raw_resolved.get("oneOf"), list) and raw_resolved["oneOf"]:
        branch_errs = [_validate_pure_schema(value, b, root_schema, ptr) for b in raw_resolved["oneOf"]]
        ok_count = sum(1 for be in branch_errs if len(be) == 0)
        if ok_count != 1:
            errors.append(f"{ptr or '<root>'}: value matched {ok_count} branches in oneOf (expected 1)")
            if ok_count == 0 and branch_errs:
                errors.extend(branch_errs[0][:2])

    if "const" in raw_resolved and value != raw_resolved["const"]:
        errors.append(f"{ptr or '<root>'}: expected const {raw_resolved['const']!r}, got {value!r}")

    if isinstance(raw_resolved.get("enum"), list):
        enum_list = raw_resolved["enum"]
        # Strict bool vs int equality in enum!
        matched_enum = any(
            (value == ev and type(value) is type(ev))
            or (_is_real_num(value) and _is_real_num(ev) and float(value) == float(ev))
            for ev in enum_list
        )
        if not matched_enum:
            errors.append(f"{ptr or '<root>'}: {value!r} is not one of enum {enum_list!r}")

    t = raw_resolved.get("type")
    if t is not None:
        t_list = t if isinstance(t, list) else [t]
        type_ok = False
        for expected in t_list:
            if expected == "null" and value is None:
                type_ok = True
            elif expected == "boolean" and isinstance(value, bool):
                type_ok = True
            elif expected == "integer" and _is_real_int(value):
                type_ok = True
            elif expected == "number" and _is_real_num(value):
                type_ok = True
            elif expected == "string" and isinstance(value, str):
                type_ok = True
            elif expected == "array" and isinstance(value, list):
                type_ok = True
            elif expected == "object" and isinstance(value, dict):
                type_ok = True
        if not type_ok:
            errors.append(f"{ptr or '<root>'}: type mismatch (expected {t!r}, got {type(value).__name__})")
            return errors

    if isinstance(value, str):
        if _is_real_int(raw_resolved.get("minLength")) and len(value) < int(raw_resolved["minLength"]):
            errors.append(f"{ptr or '<root>'}: string length {len(value)} < minLength {raw_resolved['minLength']}")
        if _is_real_int(raw_resolved.get("maxLength")) and len(value) > int(raw_resolved["maxLength"]):
            errors.append(f"{ptr or '<root>'}: string length {len(value)} > maxLength {raw_resolved['maxLength']}")
        if isinstance(raw_resolved.get("pattern"), str):
            try:
                if re.search(raw_resolved["pattern"], value) is None:
                    errors.append(f"{ptr or '<root>'}: string does not match pattern {raw_resolved['pattern']!r}")
            except re.error:
                pass

    elif _is_real_num(value):
        if _is_real_num(raw_resolved.get("minimum")) and float(value) < float(raw_resolved["minimum"]):
            errors.append(f"{ptr or '<root>'}: {value} < minimum {raw_resolved['minimum']}")
        if _is_real_num(raw_resolved.get("maximum")) and float(value) > float(raw_resolved["maximum"]):
            errors.append(f"{ptr or '<root>'}: {value} > maximum {raw_resolved['maximum']}")

    elif isinstance(value, list):
        if _is_real_int(raw_resolved.get("minItems")) and len(value) < int(raw_resolved["minItems"]):
            errors.append(f"{ptr or '<root>'}: array len {len(value)} < minItems {raw_resolved['minItems']}")
        if _is_real_int(raw_resolved.get("maxItems")) and len(value) > int(raw_resolved["maxItems"]):
            errors.append(f"{ptr or '<root>'}: array len {len(value)} > maxItems {raw_resolved['maxItems']}")
        items_sch = raw_resolved.get("items")
        if isinstance(items_sch, dict):
            for i, it in enumerate(value):
                errors.extend(_validate_pure_schema(it, items_sch, root_schema, f"{ptr}/{i}"))

    elif isinstance(value, dict):
        req = raw_resolved.get("required")
        if isinstance(req, list):
            for rk in req:
                if rk not in value:
                    errors.append(f"{ptr}/{_escape_json_pointer_token(rk)}: required property missing")
        if _is_real_int(raw_resolved.get("minProperties")) and len(value) < int(raw_resolved["minProperties"]):
            errors.append(f"{ptr or '<root>'}: object len {len(value)} < minProperties {raw_resolved['minProperties']}")
        props = raw_resolved.get("properties") if isinstance(raw_resolved.get("properties"), dict) else {}
        pat_props = raw_resolved.get("patternProperties") if isinstance(raw_resolved.get("patternProperties"), dict) else {}
        addl = raw_resolved.get("additionalProperties", True)
        for pk, pv in value.items():
            c_ptr = f"{ptr}/{_escape_json_pointer_token(pk)}"
            matched_prop_or_pat = False
            if pk in props:
                matched_prop_or_pat = True
                errors.extend(_validate_pure_schema(pv, props[pk], root_schema, c_ptr))
            for pat_str, pat_sch in pat_props.items():
                try:
                    if re.search(pat_str, pk):
                        matched_prop_or_pat = True
                        errors.extend(_validate_pure_schema(pv, pat_sch, root_schema, c_ptr))
                except re.error:
                    continue
            if not matched_prop_or_pat:
                if addl is False:
                    errors.append(f"{c_ptr}: additionalProperty {pk!r} not allowed")
                elif isinstance(addl, dict):
                    errors.extend(_validate_pure_schema(pv, addl, root_schema, c_ptr))

    return errors


def select_matching_union_branch(
    branches: list[Any],
    root_schema: dict[str, Any] | None,
    candidate_value: Any = None,
    desired_status: str | None = None,
) -> dict[str, Any]:
    """Select the `oneOf`/`anyOf` branch matching `candidate_value` or `desired_status` discriminator."""
    valid_dicts = [b for b in branches if isinstance(b, dict)]
    if not valid_dicts:
        return {}
    if candidate_value is not None:
        best_branch = valid_dicts[0]
        best_err_count: int | None = None
        for b in valid_dicts:
            pruned_cand = _prune_to_schema(copy.deepcopy(candidate_value), b, root_schema)
            errs = _validate_pure_schema(pruned_cand, b, root_schema)
            if len(errs) == 0:
                return _effective_object_view(b, root_schema)
            if best_err_count is None or len(errs) < best_err_count:
                best_err_count = len(errs)
                best_branch = b
        return _effective_object_view(best_branch, root_schema)

    if desired_status:
        for b in valid_dicts:
            eb = _effective_object_view(b, root_schema)
            st_sch = _effective_object_view((eb.get("properties") or {}).get("status", {}), root_schema)
            if st_sch.get("const") == desired_status:
                return eb
            if isinstance(st_sch.get("enum"), list) and desired_status in st_sch["enum"]:
                return eb
        # Second pass via status synonym matching
        for b in valid_dicts:
            eb = _effective_object_view(b, root_schema)
            st_sch = _effective_object_view((eb.get("properties") or {}).get("status", {}), root_schema)
            if isinstance(st_sch.get("enum"), list) and st_sch["enum"]:
                mapped = choose_status(desired_status, [str(x) for x in st_sch["enum"]])
                if (desired_status.lower() in SUCCESS_STATUS_TOKENS) == (mapped.lower() in SUCCESS_STATUS_TOKENS):
                    return eb

    non_null = [b for b in valid_dicts if _effective_object_view(b, root_schema).get("type") != "null"]
    return _effective_object_view(non_null[0] if non_null else valid_dicts[0], root_schema)


def _default_for_schema(prop_schema: Any, root_schema: dict[str, Any] | None = None) -> Any:
    if not isinstance(prop_schema, dict):
        return None
    resolved = _effective_object_view(prop_schema, root_schema)
    if "default" in resolved:
        return copy.deepcopy(resolved["default"])
    if "const" in resolved:
        return copy.deepcopy(resolved["const"])
    for comb in ("anyOf", "oneOf"):
        if isinstance(resolved.get(comb), list) and resolved[comb]:
            chosen = select_matching_union_branch(resolved[comb], root_schema, desired_status="partial")
            return _default_for_schema(chosen, root_schema)
    enum_vals = resolved.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "partially_completed", "pending", "incomplete", "unverifiable"):
            if pref in enum_vals:
                return pref
        return enum_vals[0]
    t = resolved.get("type")
    if isinstance(t, list):
        if "null" in t:
            return None
        t = t[0] if t else "string"
    if t == "null":
        return None
    if t == "string":
        return ""
    if t == "array":
        return []
    if t == "object" or "properties" in resolved:
        out: dict[str, Any] = {}
        props = resolved.get("properties", {})
        req_set = set(resolved.get("required") or [])
        if isinstance(props, dict):
            for k, v in props.items():
                if not req_set or k in req_set:
                    out[k] = _default_for_schema(v, root_schema)
        return out
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        lo = resolved.get("minimum")
        if _is_real_num(lo) and float(lo) > 0:
            return int(math.ceil(float(lo))) if t == "integer" else float(lo)
        return 0
    return None


def _is_json_schema_dict(raw_contract: dict[str, Any]) -> bool:
    markers = {
        "type", "properties", "additionalProperties", "patternProperties",
        "allOf", "anyOf", "oneOf", "$ref", "$defs", "definitions", "$schema", "required",
    }
    return bool(set(raw_contract.keys()) & markers) and not isinstance(raw_contract.get("fields"), list)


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

    if "case_id" in case_data:
        case_id: Any = case_data["case_id"]
    elif "id" in case_data:
        case_id = case_data["id"]
    else:
        case_id = explicit_case_id if explicit_case_id is not None else "standalone-case"

    raw_contract = case_data.get("output_contract")
    contract_kind = "unspecified"
    required_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True

    if isinstance(raw_contract, dict):
        if _is_json_schema_dict(raw_contract):
            contract_kind = "json_schema"
            resolved_root = _effective_object_view(raw_contract, raw_contract)
            for comb in ("oneOf", "anyOf"):
                if isinstance(resolved_root.get(comb), list) and resolved_root[comb] and not resolved_root.get("properties"):
                    # Collect union status enums across all top-level branches
                    union_statuses: list[str] = []
                    for br in resolved_root[comb]:
                        eb = _effective_object_view(br, raw_contract)
                        st_s = _effective_object_view((eb.get("properties") or {}).get("status", {}), raw_contract)
                        if isinstance(st_s.get("const"), str) and st_s["const"] not in union_statuses:
                            union_statuses.append(st_s["const"])
                        for ev in (st_s.get("enum") or []):
                            if str(ev) not in union_statuses:
                                union_statuses.append(str(ev))
                    if union_statuses:
                        status_enum = union_statuses
                    resolved_root = select_matching_union_branch(resolved_root[comb], raw_contract, desired_status="partial")
                    break

            if resolved_root.get("additionalProperties") is False:
                allows_extra = False
            props = resolved_root.get("properties", {})
            if isinstance(props, dict):
                for k, sub in props.items():
                    rsub = _effective_object_view(sub, raw_contract)
                    initial_fields[k] = _default_for_schema(rsub, raw_contract)
                    if k == "status" and status_enum is None:
                        if isinstance(rsub.get("enum"), list):
                            status_enum = [str(x) for x in rsub["enum"]]
                        elif isinstance(rsub.get("const"), str):
                            status_enum = [rsub["const"]]
            req = resolved_root.get("required", [])
            if isinstance(req, list):
                required_keys = [str(k) for k in req]
                for rk in required_keys:
                    initial_fields.setdefault(rk, None)
        elif isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fn = str(item["name"])
                    initial_fields[fn] = _default_for_schema(item)
                    if item.get("required", True):
                        required_keys.append(fn)
                elif isinstance(item, str):
                    initial_fields[item] = None
                    required_keys.append(item)
        else:
            contract_kind = "field_map"
            for k, v in raw_contract.items():
                if isinstance(v, dict):
                    initial_fields[k] = _default_for_schema(v)
                elif isinstance(v, str):
                    tl = v.lower()
                    initial_fields[k] = (
                        [] if ("list" in tl or "array" in tl)
                        else ({} if ("dict" in tl or "object" in tl)
                              else (False if "bool" in tl
                                    else (0 if ("int" in tl or "num" in tl or "float" in tl) else "")))
                    )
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
        "case_id_type": type(case_id).__name__,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "required_keys": required_keys,
        "initial_fields": initial_fields,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "task_md": task_md,
    }


def _resolve_candidate_path(val: str, base_dirs: list[Path]) -> Path | None:
    val_clean = val.strip().strip("`'\"")
    if not val_clean or len(val_clean) > 400 or "\n" in val_clean:
        return None
    try:
        p = Path(val_clean)
        if p.is_absolute() and p.is_file():
            return p.resolve()
        for bd in base_dirs:
            cand = bd / p
            if cand.is_file():
                return cand.resolve()
        if p.is_file():
            return p.resolve()
    except Exception:
        return None
    return None


def _parse_duration_to_minutes(val: Any) -> float | None:
    """Parse numeric or compound duration (`1h 15m`, `10 min 30 sec`, `15 分钟`), rejecting negatives/bools."""
    if isinstance(val, bool) or val is None:
        return None
    if _is_real_num(val):
        f = float(val)
        return round(f, 3) if f > 0 else None
    if not isinstance(val, str) or not val.strip():
        return None
    s = val.strip()
    if re.match(r"^\s*[-−]", s):
        return None

    total_min = 0.0
    matched_any = False
    unit_pat = re.compile(
        r"(?<![-−\d.])(\d+(?:\.\d+)?)\s*(小时|hrs?|hours?|h\b|分钟|mins?|minutes?|m\b|秒钟?|secs?|seconds?|s\b)",
        re.IGNORECASE,
    )
    for m in unit_pat.finditer(s):
        num = float(m.group(1))
        u = m.group(2).lower()
        matched_any = True
        if u in ("小时", "h", "hr", "hrs") or u.startswith("hour"):
            total_min += num * 60.0
        elif u.startswith("秒") or u == "s" or u.startswith("sec"):
            total_min += num / 60.0
        else:
            total_min += num

    if matched_any:
        return round(total_min, 3) if total_min > 0 else None

    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        f = float(s)
        return round(f, 3) if f > 0 else None
    return None


def _extract_prose_filenames(prose: str) -> list[tuple[str, int, int]]:
    """Extract filenames from prose supporting spaces and Unicode inside backticks/quotes plus bare paths."""
    found: list[tuple[str, int, int]] = []
    exts = r"(?:pptx|potx|pdf|tex|md|docx|txt)"
    patterns = [
        re.compile(rf"`([^`\n]{{1,220}}\.{exts})`", re.IGNORECASE),
        re.compile(rf'"([^"\n]{{1,220}}\.{exts})"', re.IGNORECASE),
        re.compile(rf"'([^'\n]{{1,220}}\.{exts})'", re.IGNORECASE),
        re.compile(rf"([\w\u4e00-\u9fff.\-/\\]{{1,200}}\.{exts})(?![\w\u4e00-\u9fff])", re.IGNORECASE),
    ]
    occupied: list[tuple[int, int]] = []
    for pat in patterns:
        for m in pat.finditer(prose):
            st, en = m.start(1), m.end(1)
            if any(not (en <= ost or st >= oen) for ost, oen in occupied):
                continue
            occupied.append((st, en))
            found.append((m.group(1).strip(), m.start(), m.end()))
    found.sort(key=lambda x: x[1])
    return found


def build_document_catalog(paper_files: list[str], primary_files: list[str] | None = None) -> list[dict[str, Any]]:
    """Assign stable `doc_01`, `doc_02` IDs and disambiguated labels even when basenames collide."""
    prim_set = set(primary_files or [])
    basename_counts: dict[str, int] = {}
    for fp in paper_files:
        bn = Path(fp).name
        basename_counts[bn] = basename_counts.get(bn, 0) + 1

    catalog: list[dict[str, Any]] = []
    for idx, fp in enumerate(paper_files, 1):
        p = Path(fp)
        doc_id = f"doc_{idx:02d}"
        if basename_counts.get(p.name, 0) > 1:
            label = f"{p.parent.name}/{p.name}" if p.parent.name else f"{doc_id}:{p.name}"
        else:
            label = p.name
        sha16 = hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.is_file() else ""
        catalog.append({
            "doc_id": doc_id,
            "label": label,
            "source_path": str(p.resolve()) if p.exists() else str(p),
            "sha256_16": sha16,
            "is_primary": fp in prim_set or (idx == 1 and not prim_set),
        })
    return catalog


def discover_presentation_inputs(
    case_path: Path | None,
    override_path: Path | None = None,
) -> dict[str, Any]:
    """Tiered deterministic discovery of paper sources, template, starting deck, and frozen vs suggested constraints."""
    spec = inspect_case_contract(case_path)
    case_data = spec["case_data"]
    task_md = spec["task_md"]
    base_dirs: list[Path] = []
    if case_path and case_path.parent.is_dir():
        base_dirs.append(case_path.parent)
    for d in (Path("/input"), Path("."), Path("/app/input")):
        if d.is_dir() and d not in base_dirs:
            base_dirs.append(d)

    res_manifest = load_resources_manifest(base_dirs)
    runtime_tools = discover_runtime_tools(res_manifest)

    override_data: dict[str, Any] = {}
    if override_path and override_path.is_file():
        try:
            loaded_ov = json.loads(override_path.read_text(encoding="utf-8"))
            if isinstance(loaded_ov, dict):
                override_data = loaded_ov
        except Exception:
            override_data = {}

    TEMPLATE_KEYS = {
        "template", "template_pptx", "template_path", "slide_template", "master_template",
        "pptx_template", "target_template", "layout_template", "potx_path",
    }
    STARTING_KEYS = {
        "starting_deck", "starting_deck_pptx", "starting_deck_path", "draft_pptx", "draft_deck",
        "existing_deck", "existing_pptx", "input_pptx", "input_deck", "deck_to_edit",
        "base_deck", "slides_to_edit", "starting_slides",
    }
    PRIMARY_PAPER_KEYS = {
        "paper", "paper_path", "pdf_path", "source_pdf", "source_paper", "manuscript",
        "manuscript_path", "article_path", "primary_paper", "papers", "paper_files",
    }
    CONSTRAINT_CONTAINER_KEYS = {
        "constraints", "presentation_constraints", "slide_constraints", "requirements",
        "talk", "presentation", "settings", "parameters", "config",
    }
    OUTPUT_KEY_MARKERS = ("output", "target_pptx", "deliverable", "result_path", "export")

    # Tiered candidate lists: each item is `{"path": str, "tier": str, "source": str, "role_hint": str}`
    candidates_by_tier: dict[str, list[dict[str, str]]] = {
        "override": [],
        "case_explicit": [],
        "task_prose": [],
        "resources_manifest": [],
        "directory_heuristic": [],
    }
    supplementary_files: list[str] = []
    discovery_issues: list[dict[str, Any]] = []
    missing_explicit_roles: set[str] = set()

    def _classify_role_from_key(fp: Path, leaf_key: str, is_explicit: bool) -> str:
        ext = fp.suffix.lower()
        lk = leaf_key.lower().strip()
        if any(ok in lk for ok in OUTPUT_KEY_MARKERS):
            return "ignore"
        if ext in (".pptx", ".potx"):
            if lk in STARTING_KEYS or (is_explicit and any(w in lk for w in ("start", "draft", "existing", "deck_to_edit", "input_pptx"))):
                return "starting_deck"
            if lk in TEMPLATE_KEYS or ext == ".potx" or (is_explicit and "template" in lk):
                return "template"
            return "pptx_unlabeled"
        if ext in (".pdf", ".md", ".tex", ".txt", ".html", ".xml", ".docx"):
            if fp.name.lower() in ("task.md", "readme.md", "skill.md", "submission.md", "resources.yaml"):
                return "ignore"
            if lk in PRIMARY_PAPER_KEYS or (is_explicit and any(w in lk for w in ("paper", "manuscript", "article", "pdf", "source_doc"))):
                return "primary_paper"
            return "secondary_paper"
        if ext in (".png", ".jpg", ".jpeg", ".svg", ".csv", ".tsv", ".xlsx", ".json"):
            if fp.name.lower() not in ("case.json", "result.json", "discovered_inputs.json", "discovery_override.json"):
                return "supplementary"
        return "ignore"

    def _add_candidate(tier: str, fp: Path, role: str, source_desc: str) -> None:
        if role == "ignore":
            return
        s = str(fp.resolve())
        if role == "supplementary":
            if s not in supplementary_files:
                supplementary_files.append(s)
            return
        bucket = candidates_by_tier[tier]
        if not any(c["path"] == s and c["role_hint"] == role for c in bucket):
            bucket.append({"path": s, "tier": tier, "source": source_desc, "role_hint": role})

    # Tier 0: Explicit override file
    if override_data:
        if isinstance(override_data.get("template_pptx"), str):
            rp = _resolve_candidate_path(override_data["template_pptx"], base_dirs)
            if rp:
                _add_candidate("override", rp, "template", "override.template_pptx")
        if isinstance(override_data.get("starting_deck_pptx"), str):
            rp = _resolve_candidate_path(override_data["starting_deck_pptx"], base_dirs)
            if rp:
                _add_candidate("override", rp, "starting_deck", "override.starting_deck_pptx")
        for p_raw in (override_data.get("paper_files") or []):
            if isinstance(p_raw, str):
                rp = _resolve_candidate_path(p_raw, base_dirs)
                if rp:
                    _add_candidate("override", rp, "primary_paper", "override.paper_files")

    # Tier 1: Explicit `case.json` walk
    def _walk_case(obj: Any, key_ctx: str = "", leaf: str = "") -> None:
        if isinstance(obj, dict):
            if isinstance(obj.get("path"), str) and (obj.get("role") or obj.get("kind") or obj.get("type")):
                rh = str(obj.get("role") or obj.get("kind") or obj.get("type")).lower().strip()
                rp = _resolve_candidate_path(obj["path"], base_dirs)
                if rp is not None:
                    role = _classify_role_from_key(rp, rh, is_explicit=True)
                    _add_candidate("case_explicit", rp, role, f"{key_ctx}.{rh}".strip("."))
                else:
                    logical_role = (
                        "template" if (rh in TEMPLATE_KEYS or "template" in rh)
                        else ("starting_deck" if (rh in STARTING_KEYS or "start" in rh or "draft" in rh)
                              else ("primary_paper" if (rh in PRIMARY_PAPER_KEYS or "paper" in rh) else rh))
                    )
                    missing_explicit_roles.add(logical_role)
                    discovery_issues.append({
                        "issue_type": "declared_input_not_found",
                        "blocking": logical_role in ("template", "starting_deck", "primary_paper"),
                        "role": logical_role,
                        "declared_path": obj["path"],
                    })
                return
            for k, v in obj.items():
                ks = str(k)
                if ks in ("output_contract", "schema", "expected_outputs", "output_schema"):
                    continue
                _walk_case(v, f"{key_ctx}.{ks}" if key_ctx else ks, ks)
        elif isinstance(obj, list):
            for item in obj:
                _walk_case(item, key_ctx, leaf)
        elif isinstance(obj, str) and len(obj) < 400 and ("." in obj or "/" in obj or "\\" in obj):
            lk = leaf.lower().strip()
            if any(ok in lk for ok in OUTPUT_KEY_MARKERS):
                return
            rp = _resolve_candidate_path(obj, base_dirs)
            if rp is not None:
                role = _classify_role_from_key(rp, leaf, is_explicit=True)
                _add_candidate("case_explicit", rp, role, key_ctx)
            elif lk in (TEMPLATE_KEYS | STARTING_KEYS | PRIMARY_PAPER_KEYS):
                logical_role = (
                    "template" if lk in TEMPLATE_KEYS
                    else ("starting_deck" if lk in STARTING_KEYS else "primary_paper")
                )
                missing_explicit_roles.add(logical_role)
                discovery_issues.append({
                    "issue_type": "declared_input_not_found",
                    "blocking": True,
                    "role": logical_role,
                    "declared_path": obj,
                })

    _walk_case(case_data)

    # Tier 2: `task.md` & prose instruction mentions (Unicode + space-safe!)
    prose_instruction = "\n".join(
        str(case_data.get(k, "")) for k in ("instruction", "prompt", "description", "task_description", "notes")
        if isinstance(case_data.get(k), str)
    ) + "\n" + task_md
    for raw_fn, m_start, m_end in _extract_prose_filenames(prose_instruction):
        rp = _resolve_candidate_path(raw_fn, base_dirs)
        if rp is None:
            continue
        ctx_win = prose_instruction[max(0, m_start - 56) : min(len(prose_instruction), m_end + 56)].lower()
        if any(w in ctx_win for w in ("output to", "save to", "write to", "输出到", "保存为", "/app/output")):
            continue
        ext = rp.suffix.lower()
        if ext in (".pptx", ".potx"):
            has_tmpl_ctx = ext == ".potx" or any(w in ctx_win for w in ("template", "master", "layout", "模板", "母版", "版式"))
            has_start_ctx = any(w in ctx_win for w in ("starting", "draft", "existing", "edit", "adapt", "modify", "初稿", "原稿", "起始", "现有", "修改", "修订", "改写"))
            if has_start_ctx and not has_tmpl_ctx:
                _add_candidate("task_prose", rp, "starting_deck", "task_prose")
            elif has_tmpl_ctx and not has_start_ctx:
                _add_candidate("task_prose", rp, "template", "task_prose")
            else:
                _add_candidate("task_prose", rp, "pptx_unlabeled", "task_prose")
        else:
            _add_candidate("task_prose", rp, "primary_paper", "task_prose")

    # Tier 3: `environment/resources.yaml` data entries
    for rname, rmeta in res_manifest.get("resolved_files", {}).items():
        if rmeta.get("exists"):
            rp = Path(rmeta["path"])
            role = _classify_role_from_key(rp, rmeta.get("role") or rname, is_explicit=bool(rmeta.get("role")))
            _add_candidate("resources_manifest", rp, role, f"resources.{rname}")

    # Tier 4: Directory scan heuristic (never overrides higher tiers or missing explicit declarations!)
    if case_path and case_path.parent.is_dir():
        for item in sorted(case_path.parent.rglob("*")):
            if item.is_file() and item.name.lower() != "case.json":
                role = _classify_role_from_key(item, "", is_explicit=False)
                _add_candidate("directory_heuristic", item, role, f"dir_scan:{item.parent.name}")

    prose_low = prose_instruction.lower()
    prose_requests_edit = any(
        w in prose_low for w in (
            "starting deck", "existing deck", "draft deck", "edit the", "adapt the",
            "revise the", "起始", "初稿", "原稿", "现有ppt", "已有ppt", "修改已有", "在此基础上修订",
        )
    )

    # Resolve PPTX roles strictly by tier precedence (never substituting a random PPTX when an explicit role is missing!)
    template_pptx: str | None = None
    starting_deck_pptx: str | None = None
    pptx_provenance: dict[str, str] = {}

    for tier in ("override", "case_explicit", "task_prose", "resources_manifest"):
        for c in candidates_by_tier[tier]:
            if c["role_hint"] == "template" and template_pptx is None and ("template" not in missing_explicit_roles or tier == "override"):
                template_pptx = c["path"]
                pptx_provenance["template_pptx"] = f"{tier}:{c['source']}"
            elif c["role_hint"] == "starting_deck" and starting_deck_pptx is None and ("starting_deck" not in missing_explicit_roles or tier == "override"):
                if c["path"] != template_pptx:
                    starting_deck_pptx = c["path"]
                    pptx_provenance["starting_deck_pptx"] = f"{tier}:{c['source']}"

    # Only inspect unlabeled / directory PPTX files for roles STILL unbound AND not blocked by missing explicit paths
    seen_pptx_paths = {x for x in (template_pptx, starting_deck_pptx) if x}
    unlabeled_pool: list[dict[str, str]] = []
    for tier in ("case_explicit", "task_prose", "resources_manifest", "directory_heuristic"):
        for c in candidates_by_tier[tier]:
            if c["role_hint"] in ("template", "starting_deck", "pptx_unlabeled") and c["path"] not in seen_pptx_paths:
                seen_pptx_paths.add(c["path"])
                unlabeled_pool.append(c)

    ambiguous_pptx: list[str] = []
    for c in unlabeled_pool:
        p = c["path"]
        fn_low = Path(p).name.lower()
        is_t = Path(p).suffix.lower() == ".potx" or any(w in fn_low for w in ("template", "master", "theme", "模板", "母版"))
        is_s = any(w in fn_low for w in ("start", "draft", "existing", "init", "初稿", "原稿", "起始", "待改"))
        if is_t and not is_s:
            if template_pptx is None and "template" not in missing_explicit_roles:
                template_pptx = p
                pptx_provenance["template_pptx"] = f"{c['tier']}:filename_token"
            else:
                # A second template in the folder is a competing template, NEVER a starting deck!
                discovery_issues.append({
                    "issue_type": "competing_template_ignored",
                    "blocking": False,
                    "path": p,
                    "detail": "Additional template-named PPTX ignored; never reassigned as starting_deck.",
                })
        elif is_s and not is_t:
            if starting_deck_pptx is None and "starting_deck" not in missing_explicit_roles:
                starting_deck_pptx = p
                pptx_provenance["starting_deck_pptx"] = f"{c['tier']}:filename_token"
            else:
                discovery_issues.append({
                    "issue_type": "competing_starting_deck_ignored",
                    "blocking": False,
                    "path": p,
                })
        else:
            ambiguous_pptx.append(p)

    if len(ambiguous_pptx) == 1:
        only_p = ambiguous_pptx[0]
        if template_pptx is None and starting_deck_pptx is None:
            if prose_requests_edit and "starting_deck" not in missing_explicit_roles:
                starting_deck_pptx = only_p
                pptx_provenance["starting_deck_pptx"] = "single_pptx_prose_edit_context"
            elif "template" not in missing_explicit_roles:
                template_pptx = only_p
                pptx_provenance["template_pptx"] = "single_pptx_default_template"
        elif template_pptx is None and "template" not in missing_explicit_roles and not prose_requests_edit:
            template_pptx = only_p
            pptx_provenance["template_pptx"] = "remaining_pptx_as_template"
        elif starting_deck_pptx is None and "starting_deck" not in missing_explicit_roles and prose_requests_edit:
            starting_deck_pptx = only_p
            pptx_provenance["starting_deck_pptx"] = "remaining_pptx_as_starting_deck"
    elif len(ambiguous_pptx) > 1:
        discovery_issues.append({
            "issue_type": "ambiguous_unlabeled_pptx_roles",
            "blocking": (template_pptx is None and starting_deck_pptx is None),
            "candidates": ambiguous_pptx,
            "action": "Provide /app/work/discovery_override.json specifying 'template_pptx' and/or 'starting_deck_pptx'.",
        })

    # Resolve paper files preserving explicit designation order ahead of heuristic scans!
    primary_papers: list[str] = []
    secondary_papers: list[str] = []
    ext_rank = {".pdf": 0, ".tex": 1, ".md": 2, ".docx": 3, ".html": 4, ".txt": 5}

    for tier in ("override", "case_explicit", "task_prose", "resources_manifest"):
        for c in candidates_by_tier[tier]:
            if c["role_hint"] == "primary_paper" and c["path"] not in primary_papers:
                primary_papers.append(c["path"])
            elif c["role_hint"] == "secondary_paper" and c["path"] not in primary_papers and c["path"] not in secondary_papers:
                secondary_papers.append(c["path"])

    dir_papers = [
        c["path"] for c in candidates_by_tier["directory_heuristic"]
        if c["role_hint"] in ("primary_paper", "secondary_paper")
        and c["path"] not in primary_papers
        and c["path"] not in secondary_papers
    ]
    dir_papers.sort(key=lambda x: (ext_rank.get(Path(x).suffix.lower(), 9), x))
    secondary_papers.extend(dir_papers)
    paper_files = primary_papers + secondary_papers
    document_catalog = build_document_catalog(paper_files, primary_papers)

    # Extract explicit constraints from known constraint containers (avoiding arbitrary unrelated nested dicts)
    provenance: dict[str, str] = dict(pptx_provenance)
    constraint_conflicts: list[dict[str, Any]] = []

    constraint_sources: list[tuple[str, dict[str, Any]]] = []
    if isinstance(override_data.get("constraints"), dict):
        constraint_sources.append(("override.constraints", override_data["constraints"]))
    constraint_sources.append(("case_root", case_data))
    for ck in CONSTRAINT_CONTAINER_KEYS:
        sub_d = case_data.get(ck)
        if isinstance(sub_d, dict):
            constraint_sources.append((f"case.{ck}", sub_d))
            for sub_k in CONSTRAINT_CONTAINER_KEYS:
                if isinstance(sub_d.get(sub_k), dict):
                    constraint_sources.append((f"case.{ck}.{sub_k}", sub_d[sub_k]))

    exact_slide_count: int | None = None
    min_slides: int | None = None
    max_slides: int | None = None
    duration_minutes: float | None = None
    audience: str | None = None
    language: str | None = None
    requested_output_pptx: str | None = None

    def _record_exact(val_int: int, src_tag: str) -> None:
        nonlocal exact_slide_count
        if exact_slide_count is None:
            exact_slide_count = val_int
            provenance["exact_slide_count"] = src_tag
        elif exact_slide_count != val_int:
            constraint_conflicts.append({
                "field": "exact_slide_count",
                "kept": exact_slide_count,
                "kept_from": provenance.get("exact_slide_count"),
                "conflicting": val_int,
                "conflicting_from": src_tag,
            })

    def _record_min(val_int: int, src_tag: str) -> None:
        nonlocal min_slides
        if min_slides is None:
            min_slides = val_int
            provenance["min_slides"] = src_tag
        elif min_slides != val_int:
            constraint_conflicts.append({
                "field": "min_slides",
                "kept": min_slides,
                "conflicting": val_int,
                "conflicting_from": src_tag,
            })

    def _record_max(val_int: int, src_tag: str) -> None:
        nonlocal max_slides
        if max_slides is None:
            max_slides = val_int
            provenance["max_slides"] = src_tag
        elif max_slides != val_int:
            constraint_conflicts.append({
                "field": "max_slides",
                "kept": max_slides,
                "conflicting": val_int,
                "conflicting_from": src_tag,
            })

    for src_name, src in constraint_sources:
        for k in ("audience", "target_audience", "listener", "听众", "受众"):
            val = src.get(k)
            if isinstance(val, str) and val.strip() and not audience:
                audience = val.strip()
                provenance["audience"] = f"{src_name}.{k}"
        for k in ("duration_minutes", "talk_time_minutes", "duration", "time_limit", "talk_time", "minutes", "时长"):
            if k in src and src.get(k) is not None:
                parsed_min = _parse_duration_to_minutes(src.get(k))
                if parsed_min is not None:
                    if duration_minutes is None:
                        duration_minutes = parsed_min
                        provenance["duration_minutes"] = f"{src_name}.{k}"
                    elif abs(duration_minutes - parsed_min) > 0.05:
                        constraint_conflicts.append({
                            "field": "duration_minutes",
                            "kept": duration_minutes,
                            "conflicting": parsed_min,
                            "conflicting_from": f"{src_name}.{k}",
                        })
                else:
                    discovery_issues.append({
                        "issue_type": "invalid_duration_value_ignored",
                        "blocking": False,
                        "source": f"{src_name}.{k}",
                        "raw_value": src.get(k),
                    })
        for k in ("exact_slide_count", "target_slide_count", "slide_count", "target_slides", "num_slides", "slides_count", "fixed_slides", "页数"):
            if k not in src or src.get(k) is None:
                continue
            val = src.get(k)
            if isinstance(val, bool) or (isinstance(val, float) and not val.is_integer()):
                discovery_issues.append({
                    "issue_type": "invalid_slide_count_type_ignored",
                    "blocking": False,
                    "source": f"{src_name}.{k}",
                    "raw_value": val,
                })
                continue
            if _is_real_int(val) and int(val) > 0:
                _record_exact(int(val), f"{src_name}.{k}")
            elif isinstance(val, dict):
                ex_v = _coerce_strict_positive_int(val.get("exact"))
                lo_v = _coerce_strict_positive_int(val.get("min"))
                hi_v = _coerce_strict_positive_int(val.get("max"))
                if ex_v is not None:
                    _record_exact(ex_v, f"{src_name}.{k}.exact")
                if lo_v is not None:
                    _record_min(lo_v, f"{src_name}.{k}.min")
                if hi_v is not None:
                    _record_max(hi_v, f"{src_name}.{k}.max")
            elif isinstance(val, str) and val.strip():
                if re.match(r"^\s*[-−]", val.strip()):
                    continue
                m_rng = re.search(r"(\d+)\s*[-~至到–]\s*(\d+)", val)
                if m_rng:
                    _record_min(int(m_rng.group(1)), f"{src_name}.{k}")
                    _record_max(int(m_rng.group(2)), f"{src_name}.{k}")
                elif re.fullmatch(r"\s*\d+\s*(?:页|张|slides?)?\s*", val, re.I):
                    m_one = re.search(r"(\d+)", val)
                    if m_one and int(m_one.group(1)) > 0:
                        _record_exact(int(m_one.group(1)), f"{src_name}.{k}")
        for k in ("min_slides", "min_pages"):
            if k in src and src.get(k) is not None:
                iv = _coerce_strict_positive_int(src.get(k))
                if iv is not None:
                    _record_min(iv, f"{src_name}.{k}")
                else:
                    discovery_issues.append({"issue_type": "invalid_min_slides_ignored", "blocking": False, "source": f"{src_name}.{k}", "raw_value": src.get(k)})
        for k in ("max_slides", "max_pages", "page_limit", "slide_limit"):
            if k in src and src.get(k) is not None:
                iv = _coerce_strict_positive_int(src.get(k))
                if iv is not None:
                    _record_max(iv, f"{src_name}.{k}")
                else:
                    discovery_issues.append({"issue_type": "invalid_max_slides_ignored", "blocking": False, "source": f"{src_name}.{k}", "raw_value": src.get(k)})
        for k in ("language", "lang", "slide_language", "语言"):
            val = src.get(k)
            if isinstance(val, str) and val.strip() and not language:
                language = val.strip()
                provenance["language"] = f"{src_name}.{k}"
        for k in ("output_pptx", "pptx_path", "output_presentation", "presentation_path", "target_pptx"):
            val = src.get(k)
            if isinstance(val, str) and val.lower().endswith(".pptx") and not requested_output_pptx:
                requested_output_pptx = val
                provenance["requested_output_pptx"] = f"{src_name}.{k}"

    # Prose constraint extraction (ALWAYS checks explicit fixed forms like `共 8 页` / `8 slides exactly` even if a range bound exists!)
    prose_fixed_patterns = (
        r"(?:固定|共|总计|恰好|严格|exact(?:ly)?|fixed(?:\s+at)?)\s*(\d+)\s*(?:页|张|slides?|pages?)",
        r"(?<![-\d.])(\d+)\s*(?:页|张|slides?|pages?)\s*(?:exactly|in\s+total|fixed)",
        r"(?<![-\d.])(\d+)[- ]slide\s+(?:deck|talk|presentation)",
    )
    for pf_pat in prose_fixed_patterns:
        m_fx = re.search(pf_pat, prose_instruction, re.IGNORECASE)
        if m_fx and 1 <= int(m_fx.group(1)) <= 60:
            _record_exact(int(m_fx.group(1)), "task_prose")
            break

    if exact_slide_count is None and min_slides is None and max_slides is None:
        m_rng = re.search(r"(?<![-\d.])(\d+)\s*[-~至到–]\s*(\d+)\s*(?:页|张|slides?)", prose_instruction, re.IGNORECASE)
        if m_rng:
            lo, hi = int(m_rng.group(1)), int(m_rng.group(2))
            if 1 <= lo <= hi <= 60:
                _record_min(lo, "task_prose")
                _record_max(hi, "task_prose")
        else:
            m_cap = re.search(r"(?:不超过|最多|上限|at\s+most|max(?:imum)?|up\s+to|no\s+more\s+than)\s*(\d+)\s*(?:页|张|slides?)", prose_instruction, re.IGNORECASE)
            if m_cap and 1 <= int(m_cap.group(1)) <= 60:
                _record_max(int(m_cap.group(1)), "task_prose")
            m_min = re.search(r"(?:至少|不少于|at\s+least|min(?:imum)?)\s*(\d+)\s*(?:页|张|slides?)", prose_instruction, re.IGNORECASE)
            if m_min and 1 <= int(m_min.group(1)) <= 60:
                _record_min(int(m_min.group(1)), "task_prose")

    if duration_minutes is None:
        m_comp = re.search(
            r"(?<![-−\d.])(\d+(?:\.\d+)?\s*(?:小时|hrs?|hours?|h\b)\s*\d+(?:\.\d+)?\s*(?:分钟|mins?|minutes?|m\b)|\d+(?:\.\d+)?\s*(?:分钟|mins?|minutes?)(?:\s*\d+(?:\.\d+)?\s*(?:秒|secs?|seconds?|s\b))?)",
            prose_instruction,
            re.IGNORECASE,
        )
        if m_comp:
            p_dur = _parse_duration_to_minutes(m_comp.group(1))
            if p_dur and 0.5 <= p_dur <= 180.0:
                duration_minutes = p_dur
                provenance["duration_minutes"] = "task_prose"

    if not audience:
        m_aud = re.search(r"(?:面向|听众[为是：:]|受众[为是：:]|audience\s*[:=]\s*)([^\n。；;，,]{2,40})", prose_instruction, re.IGNORECASE)
        if m_aud:
            audience = m_aud.group(1).strip()
            provenance["audience"] = "task_prose"

    if not language:
        if re.search(r"(?:英文汇报|全英文|English\s+slides|in\s+English)", prose_instruction, re.IGNORECASE):
            language = "en"
            provenance["language"] = "task_prose"
        elif re.search(r"(?:中文汇报|全中文|Chinese\s+slides|用中文)", prose_instruction, re.IGNORECASE):
            language = "zh"
            provenance["language"] = "task_prose"

    # Detect internal range/exact contradictions clearly without letting stale bounds block a valid exact count
    if min_slides is not None and max_slides is not None and min_slides > max_slides:
        constraint_conflicts.append({
            "field": "slide_range",
            "detail": f"min_slides={min_slides} > max_slides={max_slides}; ignoring inverted range.",
        })
        min_slides, max_slides = None, None
    if exact_slide_count is not None:
        if (min_slides is not None and exact_slide_count < min_slides) or (max_slides is not None and exact_slide_count > max_slides):
            constraint_conflicts.append({
                "field": "exact_vs_range",
                "exact_slide_count": exact_slide_count,
                "min_slides": min_slides,
                "max_slides": max_slides,
                "resolution": "exact_slide_count takes precedence; conflicting min/max recorded as warning.",
            })

    for cc in constraint_conflicts:
        discovery_issues.append({"issue_type": "constraint_conflict", "blocking": False, **cc})

    # Determine effective task mode and verify explicit task_mode consistency
    explicit_mode = override_data.get("task_mode") or case_data.get("task_mode") or case_data.get("mode")
    if starting_deck_pptx and template_pptx and starting_deck_pptx != template_pptx:
        inferred_mode = "retemplate_starting_deck"
    elif starting_deck_pptx:
        inferred_mode = "adapt_starting_deck"
    else:
        inferred_mode = "build_from_template"

    effective_mode = str(explicit_mode).strip() if isinstance(explicit_mode, str) and str(explicit_mode).strip() else inferred_mode
    if effective_mode in ("adapt_starting_deck", "retemplate_starting_deck") and not starting_deck_pptx:
        discovery_issues.append({
            "issue_type": "task_mode_missing_starting_deck",
            "blocking": True,
            "requested_task_mode": effective_mode,
            "detail": f"task_mode='{effective_mode}' requires a starting_deck_pptx, none was resolved.",
        })
    if effective_mode == "build_from_template" and starting_deck_pptx and explicit_mode:
        # Honor explicit `build_from_template` by NOT forcing starting-deck adaptation!
        discovery_issues.append({
            "issue_type": "starting_deck_ignored_by_explicit_build_mode",
            "blocking": False,
            "ignored_starting_deck": starting_deck_pptx,
        })
        starting_deck_pptx = None

    # Compute advisory `suggested_slide_count` separately from frozen `target_slide_count`!
    if exact_slide_count is not None:
        suggested_slide_count = exact_slide_count
        frozen_target_count: int | None = exact_slide_count
    elif min_slides is not None and max_slides is not None:
        suggested_slide_count = (min_slides + max_slides) // 2
        frozen_target_count = exact_slide_count if min_slides != max_slides else min_slides
    elif max_slides is not None:
        suggested_slide_count = min(max_slides, max(1, max_slides - 1) if max_slides > 6 else max_slides)
        frozen_target_count = None
    elif min_slides is not None:
        suggested_slide_count = min_slides
        frozen_target_count = None
    elif duration_minutes is not None:
        suggested_slide_count = max(4, min(18, int(round(duration_minutes * 0.85)) + 1))
        frozen_target_count = None
    else:
        suggested_slide_count = 10
        frozen_target_count = None

    constraints: dict[str, Any] = {
        "audience": audience,
        "duration_minutes": duration_minutes,
        "exact_slide_count": exact_slide_count,
        "target_slide_count": frozen_target_count,
        "suggested_slide_count": suggested_slide_count,
        "min_slides": min_slides,
        "max_slides": max_slides,
        "language": language,
        "requested_output_pptx": requested_output_pptx,
        "task_mode": effective_mode,
        "frozen": {
            "exact_slide_count": exact_slide_count,
            "min_slides": min_slides,
            "max_slides": max_slides,
            "duration_minutes": duration_minutes,
            "audience": audience,
            "language": language,
        },
        "suggested": {
            "slide_count": suggested_slide_count,
            "duration_minutes": duration_minutes if duration_minutes is not None else float(suggested_slide_count),
        },
        "conflicts": constraint_conflicts,
        "provenance": provenance,
    }

    blocking_issues = [iss for iss in discovery_issues if iss.get("blocking")]

    return {
        "case_id": spec["case_id"],
        "contract_spec": spec,
        "paper_files": paper_files,
        "primary_paper_files": primary_papers or paper_files[:1],
        "document_catalog": document_catalog,
        "template_pptx": template_pptx,
        "starting_deck_pptx": starting_deck_pptx,
        "supplementary_files": supplementary_files,
        "competing_candidates": candidates_by_tier,
        "constraints": constraints,
        "discovery_issues": discovery_issues,
        "blocking_discovery_issues": blocking_issues,
        "resources_manifest": res_manifest,
        "runtime_tools": runtime_tools,
        "office_renderer": runtime_tools["office_renderer"],
    }


def can_write_key(key: str, spec: dict[str, Any]) -> bool:
    return bool(spec.get("allows_extra_top_keys", True)) or (key in spec.get("initial_fields", {})) or (key in spec.get("required_keys", []))


def choose_status(desired: str, status_enum: list[str] | None) -> str:
    if not status_enum:
        return desired
    if desired in status_enum:
        return desired
    syn = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "degraded", "warning", "unverifiable"],
        "success": ["success", "completed", "ok", "done", "complete", "passed"],
        "unverifiable": ["unverifiable", "cannot_determine", "blocked", "partial", "incomplete", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "incomplete", "partial"],
    }
    for c in syn.get(desired, [desired]):
        for ev in status_enum:
            if ev.lower() == c.lower():
                return ev
    if desired != "success":
        for v in status_enum:
            if v.lower() not in SUCCESS_STATUS_TOKENS:
                return v
    return status_enum[0]


def init_checkpoint(spec: dict[str, Any], result_path: Path, note: str = "Initial partial contract checkpoint.") -> dict[str, Any]:
    req_set = set(spec.get("required_keys") or [])
    payload: dict[str, Any] = {
        k: copy.deepcopy(v)
        for k, v in spec["initial_fields"].items()
        if (not req_set) or (k in req_set) or (v != "")
    }
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    if can_write_key("status", spec):
        payload["status"] = choose_status("partial", spec.get("status_enum"))
    for list_key in ("sources", "uncertainty", "change_records"):
        if can_write_key(list_key, spec) and not isinstance(payload.get(list_key), list):
            if list_key in payload and payload[list_key] is None and spec["contract_kind"] == "json_schema":
                continue
            payload[list_key] = []
    if isinstance(payload.get("change_records"), list):
        raw_c = spec.get("raw_contract")
        resolved_c = _effective_object_view(raw_c, raw_c) if isinstance(raw_c, dict) else {}
        cr_schema = _effective_object_view((resolved_c.get("properties") or {}).get("change_records", {}), raw_c) if isinstance(raw_c, dict) else {}
        item_s = _effective_object_view(cr_schema.get("items", {}), raw_c) if isinstance(cr_schema.get("items"), dict) else {}
        if item_s.get("additionalProperties") is not False:
            payload["change_records"].append({"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note})
    if spec["contract_kind"] == "json_schema" and isinstance(spec.get("raw_contract"), dict):
        payload = _prune_to_schema(payload, spec["raw_contract"], spec["raw_contract"])
    atomic_write_json(result_path, payload)
    return payload


def set_json_pointer(doc: dict[str, Any], pointer: str, value: Any) -> None:
    if pointer == "":
        if isinstance(value, dict):
            doc.clear()
            doc.update(value)
        return
    if not pointer.startswith("/"):
        pointer = "/" + pointer
    parts = [_unescape_json_pointer_token(p) for p in pointer[1:].split("/")]
    cur: Any = doc
    for part in parts[:-1]:
        if isinstance(cur, dict):
            if part not in cur or not isinstance(cur[part], (dict, list)):
                cur[part] = {}
            cur = cur[part]
        elif isinstance(cur, list):
            idx = len(cur) if part == "-" else int(part)
            if idx == len(cur):
                cur.append({})
            cur = cur[idx]
    last = parts[-1]
    if isinstance(cur, dict):
        cur[last] = value
    elif isinstance(cur, list):
        if last == "-":
            cur.append(value)
        else:
            idx = int(last)
            if idx == len(cur):
                cur.append(value)
            else:
                cur[idx] = value


def _deep_merge_dicts(dst: dict[str, Any], src: dict[str, Any]) -> dict[str, Any]:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge_dicts(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)
    return dst


def _prune_to_schema(
    value: Any,
    schema: Any,
    root_schema: dict[str, Any] | None = None,
    dropped_paths: list[str] | None = None,
    ptr: str = "",
) -> Any:
    """Recursively strip unauthorized properties respecting `$ref`, `allOf`, `oneOf`/`anyOf` discriminators, and overlapping `patternProperties`."""
    if not isinstance(schema, dict):
        return value
    root_schema = root_schema or schema
    resolved = _effective_object_view(schema, root_schema)

    for comb in ("oneOf", "anyOf"):
        if isinstance(resolved.get(comb), list) and resolved[comb]:
            best_b = select_matching_union_branch(resolved[comb], root_schema, candidate_value=value)
            # Intersect parent properties/constraints with selected branch if parent also declared properties
            parent_no_comb = {
                k: v for k, v in resolved.items()
                if k not in (comb, "$defs", "definitions", "$schema", "title", "description") and not k.startswith("_")
            }
            merged_b = {"allOf": [parent_no_comb, best_b]} if parent_no_comb else best_b
            return _prune_to_schema(value, merged_b, root_schema, dropped_paths=dropped_paths, ptr=ptr)

    if isinstance(value, dict):
        props = resolved.get("properties") if isinstance(resolved.get("properties"), dict) else {}
        pat_props = resolved.get("patternProperties") if isinstance(resolved.get("patternProperties"), dict) else {}
        addl = resolved.get("additionalProperties", True)

        out_dict: dict[str, Any] = {}
        for pk, pv in value.items():
            c_ptr = f"{ptr}/{_escape_json_pointer_token(pk)}"
            applicable_schemas: list[dict[str, Any]] = []
            if pk in props and isinstance(props[pk], dict):
                applicable_schemas.append(props[pk])
            for pat_str, pat_sch in pat_props.items():
                try:
                    if re.search(pat_str, pk) and isinstance(pat_sch, dict):
                        applicable_schemas.append(pat_sch)
                except re.error:
                    continue

            if applicable_schemas:
                eff_sch = applicable_schemas[0] if len(applicable_schemas) == 1 else {"allOf": applicable_schemas}
                out_dict[pk] = _prune_to_schema(pv, eff_sch, root_schema, dropped_paths=dropped_paths, ptr=c_ptr)
            elif addl is False:
                if dropped_paths is not None:
                    dropped_paths.append(c_ptr)
            elif isinstance(addl, dict):
                out_dict[pk] = _prune_to_schema(pv, addl, root_schema, dropped_paths=dropped_paths, ptr=c_ptr)
            else:
                out_dict[pk] = pv
        return out_dict

    if isinstance(value, list):
        items_sch = resolved.get("items")
        if isinstance(items_sch, dict):
            return [
                _prune_to_schema(it, items_sch, root_schema, dropped_paths=dropped_paths, ptr=f"{ptr}/{i}")
                for i, it in enumerate(value)
            ]
    return value


def _find_unresolved_recursive(
    value: Any,
    schema: Any,
    root_schema: dict[str, Any] | None,
    ptr: str = "",
) -> list[str]:
    """Walk full payload (including unions and ALL array items >20) for missing/unpopulated required fields."""
    if not isinstance(schema, dict):
        return []
    root_schema = root_schema or schema
    raw_res = _resolve_local_ref_only(schema, root_schema)
    missing: list[str] = []

    if isinstance(raw_res.get("allOf"), list) and raw_res["allOf"]:
        for sub in raw_res["allOf"]:
            for m in _find_unresolved_recursive(value, sub, root_schema, ptr):
                if m not in missing:
                    missing.append(m)
        rem = {k: v for k, v in raw_res.items() if k != "allOf"}
        if rem:
            for m in _find_unresolved_recursive(value, rem, root_schema, ptr):
                if m not in missing:
                    missing.append(m)
        return missing

    for comb in ("oneOf", "anyOf"):
        if isinstance(raw_res.get(comb), list) and raw_res[comb]:
            chosen = select_matching_union_branch(raw_res[comb], root_schema, candidate_value=value)
            for m in _find_unresolved_recursive(value, chosen, root_schema, ptr):
                if m not in missing:
                    missing.append(m)

    resolved = _effective_object_view(raw_res, root_schema)
    meta_top = {"case_id", "status", "sources", "uncertainty", "change_records"}

    if isinstance(value, dict):
        props = resolved.get("properties") if isinstance(resolved.get("properties"), dict) else {}
        req = resolved.get("required") if isinstance(resolved.get("required"), list) else []
        for rk in req:
            c_ptr = f"{ptr}/{_escape_json_pointer_token(rk)}"
            if not ptr and rk in meta_top:
                continue
            c_sch_raw = props.get(rk, {})
            c_sch = _effective_object_view(c_sch_raw, root_schema)
            if rk not in value:
                missing.append(c_ptr)
                continue
            v_child = value[rk]
            if v_child is None:
                if not _schema_allows_null(c_sch_raw, root_schema):
                    missing.append(c_ptr)
                continue
            if isinstance(v_child, str) and v_child == "":
                # Only allow empty string if minLength is explicitly 0 or "" is in enum/const
                explicit_empty_ok = (
                    c_sch.get("minLength") == 0
                    or c_sch.get("const") == ""
                    or (isinstance(c_sch.get("enum"), list) and "" in c_sch["enum"])
                )
                if not explicit_empty_ok:
                    missing.append(c_ptr)
            elif isinstance(v_child, list) and _is_real_int(c_sch.get("minItems")) and len(v_child) < int(c_sch["minItems"]):
                missing.append(c_ptr)
            elif isinstance(v_child, dict) and _is_real_int(c_sch.get("minProperties")) and len(v_child) < int(c_sch["minProperties"]):
                missing.append(c_ptr)

        for pk, pv in value.items():
            if not ptr and pk in meta_top:
                continue
            c_ptr = f"{ptr}/{_escape_json_pointer_token(pk)}"
            if pk in props and pv is not None:
                for m in _find_unresolved_recursive(pv, props[pk], root_schema, c_ptr):
                    if m not in missing:
                        missing.append(m)

    elif isinstance(value, list):
        if _is_real_int(resolved.get("minItems")) and len(value) < int(resolved["minItems"]):
            missing.append(ptr or "/")
        items_sch = resolved.get("items")
        if isinstance(items_sch, dict):
            # Inspect ALL items (no 20-item slice truncation!)
            for idx, it in enumerate(value):
                for m in _find_unresolved_recursive(it, items_sch, root_schema, f"{ptr}/{idx}"):
                    if m not in missing:
                        missing.append(m)

    return missing


def validate_against_contract_schema(payload: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Validate `payload` using both built-in pure-Python validator and `jsonschema` when installed."""
    warnings: list[str] = []
    if spec.get("contract_kind") == "json_schema" and isinstance(spec.get("raw_contract"), dict):
        raw_schema = spec["raw_contract"]
        pure_errs = _validate_pure_schema(payload, raw_schema, raw_schema, ptr="")
        for pe in pure_errs:
            if pe not in warnings:
                warnings.append(pe)
        try:
            import jsonschema  # type: ignore
            validator_cls = jsonschema.validators.validator_for(raw_schema)
            validator = validator_cls(raw_schema)
            for err in validator.iter_errors(payload):
                p_str = "/" + "/".join(_escape_json_pointer_token(str(x)) for x in err.absolute_path) if err.absolute_path else "<root>"
                msg = f"{p_str}: {err.message[:180]}"
                if msg not in warnings and not pure_errs:
                    warnings.append(msg)
        except ImportError:
            pass
        except Exception as exc:
            warnings.append(f"schema_validator_error: {str(exc)[:220]}")
    return warnings


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    is_pipeline_authority: bool = False,
    protected_pointers: set[str] | None = None,
) -> dict[str, Any]:
    """Validate candidate patch on a copy BEFORE publishing; never overwrite a valid result with an invalid patch."""
    spec = inspect_case_contract(case_path)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    previous_valid_payload: dict[str, Any] | None = None
    base_payload: dict[str, Any] | None = None
    if result_path.is_file():
        try:
            loaded = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                base_payload = copy.deepcopy(loaded)
                prev_warns = validate_against_contract_schema(loaded, spec)
                if not prev_warns:
                    previous_valid_payload = copy.deepcopy(loaded)
        except Exception:
            base_payload = None

    if base_payload is None:
        base_payload = init_checkpoint(spec, result_path)
        if not validate_against_contract_schema(base_payload, spec):
            previous_valid_payload = copy.deepcopy(base_payload)

    req_top_set = set(spec.get("required_keys") or [])
    candidate = copy.deepcopy(base_payload)
    for k, default_v in spec["initial_fields"].items():
        if k not in candidate and ((not req_top_set) or (k in req_top_set) or (default_v != "")):
            candidate[k] = copy.deepcopy(default_v)
    if is_pipeline_authority and req_top_set:
        for k in list(candidate.keys()):
            if k not in req_top_set and candidate.get(k) == "":
                del candidate[k]

    desired_status_raw: str | None = None
    patch_error: str | None = None
    ignored_protected_keys: list[str] = []
    dropped_patch_paths: list[str] = []
    schema_declares_patches_key = "patches" in spec.get("initial_fields", {})
    protected_ptrs = (set(protected_pointers or set()) | {"/case_id", "/status"}) if not is_pipeline_authority else set()

    def _restore_protected(dst_doc: dict[str, Any], orig_doc: dict[str, Any], ptr: str) -> bool:
        parts = [_unescape_json_pointer_token(p) for p in ptr.lstrip("/").split("/") if p]
        cur_o: Any = orig_doc
        cur_d: Any = dst_doc
        for p in parts[:-1]:
            if isinstance(cur_o, dict) and p in cur_o and isinstance(cur_d, dict) and p in cur_d:
                cur_o = cur_o[p]
                cur_d = cur_d[p]
            else:
                return False
        leaf = parts[-1] if parts else ""
        if leaf and isinstance(cur_o, dict) and leaf in cur_o and isinstance(cur_d, dict):
            if cur_d.get(leaf) != cur_o[leaf]:
                cur_d[leaf] = copy.deepcopy(cur_o[leaf])
                return True
        return False

    has_external_patch = bool(patch_path and patch_path.is_file())
    if has_external_patch:
        try:
            pdata = json.loads(patch_path.read_text(encoding="utf-8"))  # type: ignore[union-attr]
            if not isinstance(pdata, dict):
                patch_error = f"Patch root must be JSON object, got {type(pdata).__name__}"
            else:
                is_pointer_patch_list = (
                    isinstance(pdata.get("patches"), list)
                    and not schema_declares_patches_key
                    and all(isinstance(e, dict) and "path" in e for e in pdata["patches"])
                )
                if is_pointer_patch_list:
                    for entry in pdata["patches"]:
                        ptr = str(entry["path"])
                        norm_ptr = ptr if ptr.startswith("/") else f"/{ptr}"
                        if norm_ptr in protected_ptrs:
                            ignored_protected_keys.append(norm_ptr)
                            continue
                        set_json_pointer(candidate, norm_ptr, entry.get("value"))
                else:
                    filtered_patch: dict[str, Any] = {}
                    for k, v in pdata.items():
                        if k == "_note":
                            continue
                        if f"/{k}" in protected_ptrs:
                            if candidate.get(k) != v:
                                ignored_protected_keys.append(f"/{k}")
                            continue
                        filtered_patch[k] = v
                    _deep_merge_dicts(candidate, filtered_patch)
                    for pp in protected_ptrs:
                        if pp.count("/") >= 2 and _restore_protected(candidate, base_payload, pp):
                            ignored_protected_keys.append(pp)

                if is_pipeline_authority and "status" in pdata and can_write_key("status", spec):
                    desired_status_raw = str(pdata["status"])
                    candidate["status"] = choose_status(desired_status_raw, spec.get("status_enum"))
        except Exception as exc:
            patch_error = f"Failed to parse/apply patch {patch_path}: {exc}"

    if can_write_key("case_id", spec):
        candidate["case_id"] = spec["case_id"]

    # First check if user patch introduced schema-illegal keys/types BEFORE pruning when strict validation applies
    raw_pre_prune_warnings: list[str] = []
    if has_external_patch and not is_pipeline_authority and spec["contract_kind"] == "json_schema" and isinstance(spec.get("raw_contract"), dict):
        raw_pre_prune_warnings = validate_against_contract_schema(candidate, spec)

    if spec["contract_kind"] == "json_schema" and isinstance(spec.get("raw_contract"), dict):
        candidate = _prune_to_schema(candidate, spec["raw_contract"], spec["raw_contract"], dropped_paths=dropped_patch_paths)
    elif not spec["allows_extra_top_keys"]:
        allowed = set(spec["initial_fields"].keys()) | set(spec["required_keys"])
        for k in list(candidate.keys()):
            if k not in allowed:
                dropped_patch_paths.append(f"/{k}")
                del candidate[k]

    if spec["contract_kind"] == "json_schema" and isinstance(spec.get("raw_contract"), dict):
        unresolved = _find_unresolved_recursive(candidate, spec["raw_contract"], spec["raw_contract"])
    else:
        meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
        unresolved = [f"/{rk}" for rk in spec["required_keys"] if rk not in meta_keys and candidate.get(rk) in (None, "")]

    status_conflict_note: str | None = None
    if desired_status_raw and desired_status_raw.lower() not in SUCCESS_STATUS_TOKENS:
        chosen_l = str(candidate.get("status", "")).lower()
        if chosen_l in SUCCESS_STATUS_TOKENS:
            status_conflict_note = (
                f"Desired non-success status '{desired_status_raw}' could not be expressed in closed enum {spec.get('status_enum')}."
            )

    if unresolved and can_write_key("status", spec):
        if str(candidate.get("status", "")).lower() in SUCCESS_STATUS_TOKENS:
            downgraded = choose_status("partial", spec.get("status_enum"))
            if downgraded.lower() in SUCCESS_STATUS_TOKENS:
                status_conflict_note = f"Unresolved fields {unresolved} exist, but closed status enum only allows {spec.get('status_enum')}."
            candidate["status"] = downgraded

    if spec["contract_kind"] == "json_schema" and isinstance(spec.get("raw_contract"), dict):
        candidate = _prune_to_schema(candidate, spec["raw_contract"], spec["raw_contract"])

    schema_warnings = validate_against_contract_schema(candidate, spec)
    if not is_pipeline_authority and dropped_patch_paths:
        for dp in dropped_patch_paths:
            schema_warnings.append(f"{dp}: unknown/unauthorized patch path rejected by closed contract")
    if not is_pipeline_authority and raw_pre_prune_warnings and not schema_warnings:
        schema_warnings.extend(raw_pre_prune_warnings)

    if status_conflict_note or patch_error or schema_warnings or ignored_protected_keys:
        sidecar = out_dir / "contract_diagnostics_sidecar.json"
        atomic_write_json(sidecar, {
            "case_id": spec["case_id"],
            "timestamp": utc_now_iso(),
            "status_conflict": status_conflict_note,
            "patch_error": patch_error,
            "ignored_protected_pointers": ignored_protected_keys,
            "dropped_patch_paths": dropped_patch_paths,
            "unresolved_required_fields": unresolved,
            "schema_warnings": schema_warnings,
        })

    # CRITICAL: Reject any external patch that causes parse errors OR schema validation errors when a valid result exists!
    if has_external_patch and not is_pipeline_authority and (patch_error or schema_warnings) and previous_valid_payload is not None:
        atomic_write_json(result_path, previous_valid_payload)
        all_errs = ([patch_error] if patch_error else []) + schema_warnings
        return {
            "status": "patch_rejected_kept_last_valid",
            "schema_valid": False,
            "task_completed": str(previous_valid_payload.get("status", "")).lower() in SUCCESS_STATUS_TOKENS,
            "result_path": str(result_path),
            "case_id": spec["case_id"],
            "contract_kind": spec["contract_kind"],
            "ignored_protected_pointers": ignored_protected_keys,
            "unresolved_required_fields": unresolved,
            "schema_warnings": all_errs,
        }

    if patch_error and previous_valid_payload is not None:
        atomic_write_json(result_path, previous_valid_payload)
        return {
            "status": "patch_rejected_kept_last_valid",
            "schema_valid": False,
            "task_completed": False,
            "result_path": str(result_path),
            "case_id": spec["case_id"],
            "contract_kind": spec["contract_kind"],
            "ignored_protected_pointers": ignored_protected_keys,
            "unresolved_required_fields": unresolved,
            "schema_warnings": [patch_error] + schema_warnings,
        }

    atomic_write_json(result_path, candidate)
    is_completed = (
        str(candidate.get("status", "")).lower() in SUCCESS_STATUS_TOKENS
        and not unresolved
        and not schema_warnings
        and not status_conflict_note
    )
    return {
        "status": "finalized",
        "schema_valid": len(schema_warnings) == 0,
        "task_completed": is_completed,
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "ignored_protected_pointers": ignored_protected_keys,
        "unresolved_required_fields": unresolved,
        "schema_warnings": schema_warnings,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard & tiered input resolver v3.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init")
    p1.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p1.add_argument("--result", type=Path, required=True)

    p2 = sub.add_parser("discover")
    p2.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p2.add_argument("--override", type=Path, required=False, default=None)

    p3 = sub.add_parser("finalize")
    p3.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p3.add_argument("--result", type=Path, required=True)
    p3.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p3.add_argument("--output-root", type=Path, required=False, default=None)

    args = ap.parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, args.result)
        print(json.dumps({"status": "initialized", "case_id": spec["case_id"]}, ensure_ascii=False))
        return 0
    if args.cmd == "discover":
        info = discover_presentation_inputs(args.case, override_path=args.override)
        info_out = dict(info)
        info_out["contract_spec"] = {k: v for k, v in info["contract_spec"].items() if k != "task_md"}
        print(json.dumps(info_out, ensure_ascii=False, indent=2))
        return 0 if not info["blocking_discovery_issues"] else 2
    if args.cmd == "finalize":
        res = finalize_result(args.case, args.result, args.patch_if_present, args.output_root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["status"] == "finalized" and not res["schema_warnings"] and not res["unresolved_required_fields"] else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
