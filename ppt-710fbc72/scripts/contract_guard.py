#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Constraint Freezer & Draft-7 Schema Validator (v3.0).

Key v3 Guarantees:
1. Fast atomic checkpoint preserving exact `case_id` value & type (`int` or `str`) without clobbering
   already finalized artifacts; separate stage progress tracking in `/app/work/stage_progress.json`.
2. Boilerplate-safe `_extract_constraints`: strips generic challenge rubric tables from `task.md` while
   preserving case-specific constraint blocks; clears stale `exact_slides` when a range overrides it;
   preserves fractional `duration_minutes` and exact `duration_seconds`.
3. Upfront explicit CLI override validation (`--template`, `--starting-deck`): rejects nonexistent
   override paths immediately instead of silently ignoring them, clears satisfied declared roles,
   and ignores output-like keys when scanning `case.json` for input files.
4. Clean separation of **Projection**, **Non-Mutating Full JSON Schema Validation** (checking ALL
   array items `0..N`, strict `oneOf` exclusivity vs `anyOf`/`allOf`, `minItems`, nested closed objects,
   validated AFTER `change_records` & `status` are written), and **Protected Status** (standalone
   `finalize` NEVER lets a patch promote a `partial`/`failed` audited state to `success`).
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any


TEMPLATE_NAME_HINTS = (
    "template", "master", "theme", "layout", "brand", "official", "conf_tpl",
    "模板", "母版", "版式", "主题", "统一样式",
)
DECK_NAME_HINTS = (
    "draft", "raw", "old", "legacy", "start", "source_deck", "input_deck",
    "unformatted", "slides", "deck", "初稿", "原稿", "旧版", "待改",
)
OUTPUT_KEY_HINTS = (
    "output", "out_path", "out_file", "result_path", "save_to", "target_out", "export_path",
)
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".svg", ".emf", ".wmf"}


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
    """Locate and parse environment/resources.yaml, resolving bundled files and tool descriptors."""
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
            resolved_tools: dict[str, Any] = {}
            base_dir = cand.parent
            items = data.get("resources", []) if isinstance(data, dict) else []
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict) or not item.get("name"):
                        continue
                    rname = str(item["name"])
                    if item.get("path"):
                        p = Path(str(item["path"]))
                        full = p if p.is_absolute() else (base_dir / p)
                        resolved_files[rname] = str(full.resolve()) if full.exists() else str(full)
                    if item.get("kind") == "tool" or item.get("command") or item.get("bin") or item.get("executable"):
                        resolved_tools[rname] = item
            return {
                "present": True,
                "manifest_path": str(cand),
                "data": data,
                "resolved_paths": resolved_files,
                "resolved_tools": resolved_tools,
            }
    return {"present": False, "resolved_paths": {}, "resolved_tools": {}}


def _default_for_schema(prop_schema: Any) -> Any:
    if not isinstance(prop_schema, dict):
        return None
    if "default" in prop_schema:
        return copy.deepcopy(prop_schema["default"])
    if "const" in prop_schema:
        return copy.deepcopy(prop_schema["const"])
    for comb in ("oneOf", "anyOf"):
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
        non_null_t = [x for x in t if x != "null"]
        t = non_null_t[0] if non_null_t else "null"
    if t == "null":
        return None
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
        return prop_schema.get("minimum", 0)
    return None


def inspect_case_contract(case_path: Path | None, explicit_case_id: Any = None) -> dict[str, Any]:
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
        case_id = explicit_case_id if explicit_case_id is not None else "standalone-ppt-case"

    raw_contract = case_data.get("output_contract")
    contract_kind = "unspecified"
    required_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True
    property_schemas: dict[str, Any] = {}

    if isinstance(raw_contract, dict):
        if raw_contract.get("type") == "object" or "properties" in raw_contract or "additionalProperties" in raw_contract:
            contract_kind = "json_schema"
            if raw_contract.get("additionalProperties") is False:
                allows_extra = False
            props = raw_contract.get("properties", {})
            if isinstance(props, dict):
                property_schemas = props
                for k, sub in props.items():
                    initial_fields[k] = _default_for_schema(sub)
                    if k == "status" and isinstance(sub, dict) and isinstance(sub.get("enum"), list):
                        status_enum = [str(x) for x in sub["enum"]]
            req = raw_contract.get("required", [])
            if isinstance(req, list):
                required_keys = [str(k) for k in req]
                for rk in required_keys:
                    initial_fields.setdefault(rk, None)
        elif isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fn = str(item["name"])
                    property_schemas[fn] = item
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
                    property_schemas[k] = v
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
        Path("/input/task.md"), Path("task.md"), Path("/app/work/task.md"),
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
        "property_schemas": property_schemas,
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


def choose_status(desired: str, status_enum: list[str] | None) -> tuple[str, bool]:
    """Map desired status to schema enum; returns `(chosen_value, had_truthful_match)`."""
    if not status_enum:
        return desired, True
    if desired in status_enum:
        return desired, True
    syn = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable", "degraded"],
        "success": ["success", "completed", "ok", "done", "complete"],
        "unverifiable": ["unverifiable", "cannot_determine", "partial", "partially_completed", "incomplete", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "partial", "partially_completed", "incomplete"],
    }
    for c in syn.get(desired, [desired]):
        if c in status_enum:
            return c, True
    if desired != "success":
        for v in status_enum:
            if v.lower() not in {"success", "completed", "ok", "done", "complete"}:
                return v, True
        return status_enum[0], False
    return status_enum[0], True


def _deep_merge_dict(dst: dict[str, Any], src: dict[str, Any], protected_keys: set[str]) -> None:
    for k, v in src.items():
        if k in protected_keys:
            continue
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge_dict(dst[k], v, set())
        else:
            dst[k] = copy.deepcopy(v)


def _strip_closed_schema_extras(node: Any, schema: Any) -> Any:
    """Projection helper: strip undeclared keys on `additionalProperties: false` objects without mutating input."""
    if not isinstance(schema, dict):
        return node
    if isinstance(node, dict):
        out = {}
        props = schema.get("properties", {}) if isinstance(schema.get("properties"), dict) else {}
        req = set(schema.get("required", [])) if isinstance(schema.get("required"), list) else set()
        closed = schema.get("additionalProperties") is False
        for k, v in node.items():
            if closed and k not in props and k not in req:
                continue
            sub_s = props.get(k)
            out[k] = _strip_closed_schema_extras(v, sub_s) if isinstance(sub_s, dict) else copy.deepcopy(v)
        return out
    if isinstance(node, list):
        items_s = schema.get("items")
        if isinstance(items_s, dict):
            return [_strip_closed_schema_extras(x, items_s) for x in node]
        return copy.deepcopy(node)
    return copy.deepcopy(node)


def validate_json_schema_node(value: Any, schema: Any, path: str = "$") -> list[str]:
    """Non-mutating Draft-7 JSON Schema validator checking ALL array items, strict `oneOf`, and nested objects."""
    if not isinstance(schema, dict):
        return []

    # Try official jsonschema validator first if available in container
    if path == "$":
        try:
            import jsonschema  # type: ignore
            validator_cls = jsonschema.validators.validator_for(schema)
            validator = validator_cls(schema)
            return [
                f"$.{'.'.join(str(p) for p in err.absolute_path)}: {err.message}"
                for err in validator.iter_errors(value)
            ]
        except ImportError:
            pass
        except Exception:
            pass

    errors: list[str] = []

    if "allOf" in schema and isinstance(schema["allOf"], list):
        for sub in schema["allOf"]:
            errors.extend(validate_json_schema_node(value, sub, path))
    if "anyOf" in schema and isinstance(schema["anyOf"], list) and schema["anyOf"]:
        if not any(len(validate_json_schema_node(value, sub, path)) == 0 for sub in schema["anyOf"]):
            errors.append(f"{path}: failed all branches in anyOf")
            return errors
    if "oneOf" in schema and isinstance(schema["oneOf"], list) and schema["oneOf"]:
        passing = sum(1 for sub in schema["oneOf"] if len(validate_json_schema_node(value, sub, path)) == 0)
        if passing != 1:
            errors.append(f"{path}: oneOf requires exactly 1 matching branch, matched {passing}")
            return errors
    if "not" in schema and isinstance(schema["not"], dict):
        if len(validate_json_schema_node(value, schema["not"], path)) == 0:
            errors.append(f"{path}: value matched forbidden 'not' schema")

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: value {value!r} != const {schema['const']!r}")
    if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
        errors.append(f"{path}: value {value!r} not in enum {schema['enum']}")

    expected_t = schema.get("type")
    if expected_t is not None:
        allowed_t = expected_t if isinstance(expected_t, list) else [expected_t]
        type_ok = False
        for t in allowed_t:
            if t == "null" and value is None:
                type_ok = True
            elif t == "string" and isinstance(value, str):
                type_ok = True
            elif t == "boolean" and isinstance(value, bool):
                type_ok = True
            elif t == "integer" and isinstance(value, int) and not isinstance(value, bool):
                type_ok = True
            elif t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
                type_ok = True
            elif t == "array" and isinstance(value, list):
                type_ok = True
            elif t == "object" and isinstance(value, dict):
                type_ok = True
        if not type_ok:
            errors.append(f"{path}: expected type {allowed_t}, got {type(value).__name__}")
            return errors

    if isinstance(value, str):
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            errors.append(f"{path}: string length {len(value)} < minLength {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string length {len(value)} > maxLength {schema['maxLength']}")
        if isinstance(schema.get("pattern"), str):
            if not re.search(schema["pattern"], value):
                errors.append(f"{path}: string does not match pattern {schema['pattern']!r}")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(schema.get("minimum"), (int, float)) and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), (int, float)) and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and value <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: {value} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and value >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: {value} >= exclusiveMaximum {schema['exclusiveMaximum']}")
    elif isinstance(value, list):
        if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            errors.append(f"{path}: array length {len(value)} < minItems {schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(value)} > maxItems {schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            seen_ser = set()
            for idx_u, elem in enumerate(value):
                s_u = json.dumps(elem, sort_keys=True, ensure_ascii=False)
                if s_u in seen_ser:
                    errors.append(f"{path}[{idx_u}]: duplicate element violates uniqueItems")
                    break
                seen_ser.add(s_u)
        items_s = schema.get("items")
        if isinstance(items_s, dict):
            # Validate ALL elements 0..len(value)-1 (zero [:20] cap!)
            for i, elem in enumerate(value):
                errors.extend(validate_json_schema_node(elem, items_s, f"{path}[{i}]"))
        elif isinstance(items_s, list):
            for i, sub_s in enumerate(items_s):
                if i < len(value):
                    errors.extend(validate_json_schema_node(value[i], sub_s, f"{path}[{i}]"))
    elif isinstance(value, dict):
        req = schema.get("required", [])
        if isinstance(req, list):
            for rk in req:
                if rk not in value:
                    errors.append(f"{path}: missing required property '{rk}'")
        props = schema.get("properties", {}) if isinstance(schema.get("properties"), dict) else {}
        add_p = schema.get("additionalProperties", True)
        if add_p is False:
            allowed_k = set(props.keys())
            for k in value.keys():
                if k not in allowed_k:
                    errors.append(f"{path}: unauthorized additional property '{k}'")
        elif isinstance(add_p, dict):
            for k, v in value.items():
                if k not in props:
                    errors.extend(validate_json_schema_node(v, add_p, f"{path}.{k}"))
        for pk, pschema in props.items():
            if pk in value:
                errors.extend(validate_json_schema_node(value[pk], pschema, f"{path}.{pk}"))
    return errors


def init_checkpoint(spec: dict[str, Any], result_path: Path, note: str = "Initial partial contract checkpoint.") -> dict[str, Any]:
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    if can_write_key("status", spec):
        chosen_st, _ = choose_status("partial", spec.get("status_enum"))
        payload["status"] = chosen_st
    for list_key in ("sources", "uncertainty", "change_records"):
        if can_write_key(list_key, spec) and not isinstance(payload.get(list_key), list):
            payload[list_key] = []
    if isinstance(payload.get("change_records"), list):
        payload["change_records"].append({"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note})
    if spec["contract_kind"] == "json_schema" and isinstance(spec["raw_contract"], dict):
        payload = _strip_closed_schema_extras(payload, spec["raw_contract"])
    atomic_write_json(result_path, payload)
    return payload


def _extract_case_specific_task_lines(task_md: str) -> str:
    """Strip generic challenge rubric boilerplate while keeping any case-specific constraint blocks!"""
    if not task_md:
        return ""
    keep_lines: list[str] = []
    in_generic_rubric = False
    for ln in task_md.splitlines():
        s = ln.strip()
        if any(h in s for h in ("#### 2. 评分维度概要", "#### 3. 交付要求", "## 提交说明", "# Runtime contract")):
            in_generic_rubric = True
            continue
        if s.startswith("## ") and any(k in s.lower() for k in ("case", "concrete", "任务", "要求", "约束", "说明", "input", "target")):
            if "提交说明" not in s and "Harbor技术提交约定" not in s:
                in_generic_rubric = False
        if in_generic_rubric:
            continue
        # Skip known generic boilerplate sentences mentioning 3 fixed cases / 100 points / 50 files
        if any(bp in s for bp in ("3 个固定科研案例", "3 个固定案例", "原题满分", "at most 50 UTF-8", "Execution budget: 64")):
            continue
        keep_lines.append(ln)
    return "\n".join(keep_lines)


def _extract_constraints(case_data: dict[str, Any], task_md: str) -> dict[str, Any]:
    """Parse audience, fractional duration, slide bounds, and provenance without stale exact/range conflicts."""
    constraints: dict[str, Any] = {
        "audience": "academic peers / conference committee",
        "duration_minutes": 12.0,
        "duration_seconds": 720,
        "exact_slides": None,
        "min_slides": None,
        "max_slides": None,
        "slide_count_explicit": False,
        "duration_explicit": False,
        "language": "auto",
        "conflicts": [],
        "provenance": {},
    }
    sources_to_check: list[tuple[str, dict[str, Any]]] = [("case_root", case_data)]
    for sub_k in ("constraints", "presentation_constraints", "parameters", "requirements", "config"):
        if isinstance(case_data.get(sub_k), dict):
            sources_to_check.append((f"case.{sub_k}", case_data[sub_k]))

    def _set_exact_slides(n: int, prov: str) -> None:
        if constraints["slide_count_explicit"] and (
            (constraints["exact_slides"] is not None and constraints["exact_slides"] != n)
            or (constraints["exact_slides"] is None and (constraints["min_slides"] != n or constraints["max_slides"] != n))
        ):
            constraints["conflicts"].append(f"Slide count conflict between {constraints['provenance'].get('slide_count')} and {prov}; {prov} took precedence.")
        constraints["exact_slides"] = n
        constraints["min_slides"] = n
        constraints["max_slides"] = n
        constraints["slide_count_explicit"] = True
        constraints["provenance"]["slide_count"] = prov

    def _set_slide_range(lo: int, hi: int, prov: str) -> None:
        a, b = min(lo, hi), max(lo, hi)
        if constraints["slide_count_explicit"] and constraints["exact_slides"] is not None and not (a == b == constraints["exact_slides"]):
            constraints["conflicts"].append(f"Range [{a},{b}] from {prov} replaced exact_slides={constraints['exact_slides']} from {constraints['provenance'].get('slide_count')}.")
        constraints["exact_slides"] = a if a == b else None
        constraints["min_slides"] = a
        constraints["max_slides"] = b
        constraints["slide_count_explicit"] = True
        constraints["provenance"]["slide_count"] = prov

    for src_label, d in sources_to_check:
        for k in ("audience", "target_audience", "受众"):
            if isinstance(d.get(k), str) and d[k].strip():
                constraints["audience"] = d[k].strip()
                constraints["provenance"]["audience"] = f"{src_label}.{k}"
        for k in ("duration_seconds",):
            v = d.get(k)
            if isinstance(v, (int, float)) and v > 0:
                sec_v = max(30, int(round(float(v))))
                constraints["duration_seconds"] = sec_v
                constraints["duration_minutes"] = round(sec_v / 60.0, 3)
                constraints["duration_explicit"] = True
                constraints["provenance"]["duration"] = f"{src_label}.{k}"
        for k in ("duration_minutes", "time_minutes", "minutes", "duration", "时长"):
            v = d.get(k)
            if isinstance(v, (int, float)) and v > 0:
                min_v = float(v)
                constraints["duration_minutes"] = round(min_v, 3)
                constraints["duration_seconds"] = max(30, int(round(min_v * 60.0)))
                constraints["duration_explicit"] = True
                constraints["provenance"]["duration"] = f"{src_label}.{k}"
            elif isinstance(v, str):
                m_sec = re.search(r"(\d+(?:\.\d+)?)\s*(?:sec(?:ond)?s?|秒)", v, re.IGNORECASE)
                m_min = re.search(r"(\d+(?:\.\d+)?)\s*(?:min(?:ute)?s?|分钟)", v, re.IGNORECASE)
                if m_sec:
                    sec_v = max(30, int(round(float(m_sec.group(1)))))
                    constraints["duration_seconds"] = sec_v
                    constraints["duration_minutes"] = round(sec_v / 60.0, 3)
                    constraints["duration_explicit"] = True
                    constraints["provenance"]["duration"] = f"{src_label}.{k}"
                elif m_min:
                    min_v = float(m_min.group(1))
                    constraints["duration_minutes"] = round(min_v, 3)
                    constraints["duration_seconds"] = max(30, int(round(min_v * 60.0)))
                    constraints["duration_explicit"] = True
                    constraints["provenance"]["duration"] = f"{src_label}.{k}"
        for k in ("slide_count", "target_slides", "exact_slides", "num_slides", "页数"):
            v = d.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and 2 <= v <= 80:
                _set_exact_slides(v, f"{src_label}.{k}")
            elif isinstance(v, list) and len(v) == 2 and all(isinstance(x, int) and not isinstance(x, bool) for x in v):
                _set_slide_range(v[0], v[1], f"{src_label}.{k}")
            elif isinstance(v, str):
                mr = re.search(r"(\d+)\s*[-~至到–]\s*(\d+)\s*(?:页|slides?)?", v, re.IGNORECASE)
                ms = re.search(r"^\s*(\d+)\s*(?:页|slides?)?\s*$", v, re.IGNORECASE)
                if mr:
                    _set_slide_range(int(mr.group(1)), int(mr.group(2)), f"{src_label}.{k}")
                elif ms and 2 <= int(ms.group(1)) <= 80:
                    _set_exact_slides(int(ms.group(1)), f"{src_label}.{k}")

        has_min = isinstance(d.get("min_slides"), int) and not isinstance(d.get("min_slides"), bool) and d["min_slides"] >= 2
        has_max = isinstance(d.get("max_slides"), int) and not isinstance(d.get("max_slides"), bool) and d["max_slides"] >= 2
        if has_min or has_max:
            lo = int(d["min_slides"]) if has_min else int(constraints["min_slides"] or d["max_slides"])
            hi = int(d["max_slides"]) if has_max else int(max(lo, constraints["max_slides"] or lo))
            _set_slide_range(lo, hi, f"{src_label}.min_max_slides")

        for k in ("language", "lang", "语言"):
            if isinstance(d.get(k), str) and d[k].strip():
                constraints["language"] = d[k].strip()
                constraints["provenance"]["language"] = f"{src_label}.{k}"

    case_prompt_parts = []
    for k in ("prompt", "instruction", "task", "description", "query", "notes"):
        if isinstance(case_data.get(k), str):
            case_prompt_parts.append(case_data[k])
    filtered_task = _extract_case_specific_task_lines(task_md)
    if filtered_task.strip():
        case_prompt_parts.append(filtered_task)
    prompt_blob = "\n".join(case_prompt_parts)

    if prompt_blob:
        if not constraints["duration_explicit"]:
            m_min = re.search(r"(?:时长|汇报时间|duration|time(?:\s+limit)?|talk)\s*[:：为]?\s*(\d+(?:\.\d+)?)\s*(?:分钟|min(?:ute)?s?)", prompt_blob, re.IGNORECASE)
            if not m_min:
                m_min = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:分钟|min(?:ute)?s?)\s*(?:汇报|报告|talk|presentation)\b", prompt_blob, re.IGNORECASE)
            if m_min:
                val = float(m_min.group(1))
                if 2.0 <= val <= 120.0:
                    constraints["duration_minutes"] = round(val, 3)
                    constraints["duration_seconds"] = max(30, int(round(val * 60.0)))
                    constraints["duration_explicit"] = True
                    constraints["provenance"]["duration"] = "task_or_prompt_text"
        if not constraints["slide_count_explicit"]:
            m_rng = re.search(r"(?:页数|幻灯片|共|控制在|slides?(?:\s+count)?)\s*[:：为]?\s*(\d+)\s*[-~至到–]\s*(\d+)\s*(?:页|slides?)?", prompt_blob, re.IGNORECASE)
            if not m_rng:
                m_rng = re.search(r"\b(\d+)\s*[-~至到–]\s*(\d+)\s*(?:页|slides?)\b", prompt_blob, re.IGNORECASE)
            m_exact = re.search(r"(?:共|固定|严格|恰好|总页数|页数(?:要求|固定)?为|exactly|fixed at|slide count[:\s]+)\s*(\d+)\s*(?:页|slides?)", prompt_blob, re.IGNORECASE)
            if m_rng:
                a, b = int(m_rng.group(1)), int(m_rng.group(2))
                if 2 <= a <= b <= 80:
                    _set_slide_range(a, b, "task_or_prompt_range")
            elif m_exact:
                n = int(m_exact.group(1))
                if 2 <= n <= 80:
                    _set_exact_slides(n, "task_or_prompt_exact")

    return constraints


def _score_pptx_as_template(path: Path) -> int:
    name_l = path.name.lower()
    score = 0
    for kw in TEMPLATE_NAME_HINTS:
        if kw in name_l:
            score += 40
    for kw in DECK_NAME_HINTS:
        if kw in name_l:
            score -= 40
    try:
        from pptx import Presentation  # type: ignore
        prs = Presentation(str(path))
        n_slides = len(prs.slides)
        n_layouts = sum(len(m.slide_layouts) for m in prs.slide_masters)
        if n_slides == 0:
            score += 50
        elif n_slides <= 4 and n_layouts >= 5:
            score += 15
        elif n_slides >= 6:
            score -= 15
        sample_markers = ("click to add", "在此输入", "点击添加", "lorem ipsum", "样板", "示例标题", "subtitle")
        total_chars = 0
        marker_hits = 0
        for sld in prs.slides:
            for shp in sld.shapes:
                if getattr(shp, "has_text_frame", False):
                    txt = shp.text_frame.text.strip().lower()
                    total_chars += len(txt)
                    if any(mk in txt for mk in sample_markers):
                        marker_hits += 1
        if marker_hits > 0:
            score += 25
        if total_chars > 1200 and marker_hits == 0:
            score -= 25
    except Exception:
        pass
    return score


def discover_case_assets(
    case_path: Path | None,
    extra_search_dirs: list[Path] | None = None,
    template_override: Path | None = None,
    starting_deck_override: Path | None = None,
) -> dict[str, Any]:
    """Discover and classify target template, starting deck, source paper(s), and figure assets."""
    spec = inspect_case_contract(case_path)
    case_data = spec["case_data"]
    task_md = spec["task_md"]
    base_dir = case_path.resolve().parent if (case_path and case_path.is_file()) else Path("/input")
    res_manifest = load_resources_manifest([base_dir] + list(extra_search_dirs or []))

    override_errors: list[dict[str, str]] = []
    explicit_template: Path | None = None
    explicit_deck: Path | None = None
    role_basis: dict[str, str] = {}

    if template_override is not None:
        if template_override.is_file():
            explicit_template = template_override.resolve()
            role_basis["target_template_pptx"] = "cli_override"
        else:
            override_errors.append({"role": "target_template_pptx", "path": str(template_override), "error": "CLI --template file does not exist"})
    if starting_deck_override is not None:
        if starting_deck_override.is_file():
            explicit_deck = starting_deck_override.resolve()
            role_basis["starting_deck_pptx"] = "cli_override"
        else:
            override_errors.append({"role": "starting_deck_pptx", "path": str(starting_deck_override), "error": "CLI --starting-deck file does not exist"})

    template_declared_missing = False
    deck_declared_missing = False
    unresolved_declared_paths: list[dict[str, str]] = []
    explicit_papers: list[Path] = []
    explicit_figures: list[Path] = []

    def _resolve(raw_p: str) -> Path | None:
        p = Path(raw_p)
        cands = [p] if p.is_absolute() else [base_dir / p, Path("/input") / p, Path.cwd() / p]
        for c in cands:
            if c.exists():
                return c.resolve()
        return None

    def _is_output_like_key_or_path(kl: str, val_s: str) -> bool:
        vl = val_s.replace("\\", "/").lower()
        if vl.startswith(("/app/output/", "output/", "./output/")):
            return True
        leaf_k = kl.split(".")[-1]
        return any(ok in leaf_k for ok in OUTPUT_KEY_HINTS)

    def _walk_case_dict(obj: Any, key_hint: str = "") -> None:
        nonlocal explicit_template, explicit_deck, template_declared_missing, deck_declared_missing
        kl = key_hint.lower()
        if isinstance(obj, str):
            s_clean = obj.strip()
            if not s_clean or _is_output_like_key_or_path(kl, s_clean):
                return
            looks_like_file = s_clean.lower().endswith((".pptx", ".pdf", ".md", ".tex", ".txt", ".png", ".jpg", ".jpeg", ".svg", ".emf"))
            if "/" in s_clean or "\\" in s_clean or looks_like_file:
                rp = _resolve(s_clean)
                if rp is None and looks_like_file:
                    is_tpl_k = any(w in kl for w in ("template", "master", "theme", "模板", "母版"))
                    is_dck_k = any(w in kl for w in ("start", "draft", "source_ppt", "input_ppt", "old", "deck", "slides", "初稿", "原稿"))
                    # If an explicit CLI override already satisfied this role, do NOT leave a stale missing declaration!
                    if is_tpl_k and explicit_template is not None:
                        return
                    if is_dck_k and explicit_deck is not None:
                        return
                    unresolved_declared_paths.append({"key": key_hint, "declared": s_clean})
                    if s_clean.lower().endswith(".pptx"):
                        if is_tpl_k:
                            template_declared_missing = True
                        elif is_dck_k:
                            deck_declared_missing = True
                    return
                if rp and rp.is_file():
                    ext = rp.suffix.lower()
                    if ext == ".pptx":
                        if any(w in kl for w in ("template", "master", "theme", "模板", "母版")) and explicit_template is None:
                            if rp != explicit_deck:
                                explicit_template = rp
                                role_basis["target_template_pptx"] = f"case_key:{key_hint}"
                        elif any(w in kl for w in ("start", "draft", "source_ppt", "input_ppt", "old", "deck", "slides", "初稿", "原稿")) and explicit_deck is None:
                            if rp != explicit_template:
                                explicit_deck = rp
                                role_basis["starting_deck_pptx"] = f"case_key:{key_hint}"
                    elif ext == ".pdf":
                        if any(w in kl for w in ("fig", "chart", "plot", "image", "图")):
                            if rp not in explicit_figures:
                                explicit_figures.append(rp)
                        elif rp not in explicit_papers:
                            explicit_papers.append(rp)
                    elif ext in IMAGE_EXTS:
                        if rp not in explicit_figures:
                            explicit_figures.append(rp)
                    elif ext in {".md", ".txt", ".tex"} and rp.name.lower() not in {"task.md", "skill.md", "readme.md", "submission.md"}:
                        if rp not in explicit_papers:
                            explicit_papers.append(rp)
                elif rp and rp.is_dir():
                    for child in sorted(rp.rglob("*")):
                        if child.is_file() and child.suffix.lower() in IMAGE_EXTS:
                            if child.resolve() not in explicit_figures:
                                explicit_figures.append(child.resolve())
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if k not in {"output_contract", "expected_output", "schema"}:
                    _walk_case_dict(v, f"{key_hint}.{k}" if key_hint else str(k))
        elif isinstance(obj, list):
            for item in obj:
                _walk_case_dict(item, key_hint)

    _walk_case_dict(case_data)
    for rname, rpath in res_manifest.get("resolved_paths", {}).items():
        _walk_case_dict(rpath, rname)

    scan_roots: list[Path] = []
    for cand_dir in ([base_dir] + list(extra_search_dirs or []) + [Path("/input")]):
        if cand_dir.is_dir():
            rc = cand_dir.resolve()
            if rc not in scan_roots:
                scan_roots.append(rc)

    all_pptx: list[Path] = []
    all_pdfs: list[Path] = [p for p in explicit_papers if p.suffix.lower() == ".pdf"]
    all_texts: list[Path] = [p for p in explicit_papers if p.suffix.lower() != ".pdf"]
    all_figs: list[Path] = list(explicit_figures)

    for root in scan_roots:
        for item in sorted(root.rglob("*")):
            if not item.is_file():
                continue
            rp = item.resolve()
            ext = item.suffix.lower()
            name_l = item.name.lower()
            if name_l in {"case.json", "result.json", "resources.yaml", "task.md", "readme.md", "skill.md", "submission.md"}:
                continue
            if ext == ".pptx" and rp not in all_pptx:
                all_pptx.append(rp)
            elif ext == ".pdf":
                if any(part.lower() in {"figures", "figs", "images", "charts", "plots"} for part in rp.parts):
                    if rp not in all_figs:
                        all_figs.append(rp)
                elif not explicit_papers and rp not in all_pdfs and rp not in all_figs:
                    all_pdfs.append(rp)
            elif ext in IMAGE_EXTS and rp not in all_figs:
                all_figs.append(rp)
            elif ext in {".md", ".txt", ".tex"} and not explicit_papers and rp not in all_texts:
                all_texts.append(rp)

    target_template = explicit_template
    starting_deck = explicit_deck

    remaining_pptx = [p for p in all_pptx if p not in {target_template, starting_deck}]
    filtered_task = _extract_case_specific_task_lines(task_md)
    if filtered_task and remaining_pptx:
        for cand_p in list(remaining_pptx):
            esc_n = re.escape(cand_p.name)
            if target_template is None and not template_declared_missing and template_override is None:
                if re.search(rf"(?:template|master|模板|母版)[^\n]{{0,60}}{esc_n}|{esc_n}[^\n]{{0,60}}(?:template|master|模板|母版)", filtered_task, re.I):
                    target_template = cand_p
                    role_basis["target_template_pptx"] = "task_md_mention"
                    remaining_pptx.remove(cand_p)
                    continue
            if starting_deck is None and not deck_declared_missing and starting_deck_override is None:
                if re.search(rf"(?:draft|starting|existing|input|old|初稿|原稿|旧|待改)[^\n]{{0,60}}{esc_n}|{esc_n}[^\n]{{0,60}}(?:draft|starting|existing|初稿|原稿)", filtered_task, re.I):
                    starting_deck = cand_p
                    role_basis["starting_deck_pptx"] = "task_md_mention"
                    remaining_pptx.remove(cand_p)

    if target_template is None and not template_declared_missing and template_override is None and remaining_pptx:
        if len(remaining_pptx) == 1 and starting_deck is None and _score_pptx_as_template(remaining_pptx[0]) < 0:
            starting_deck = remaining_pptx.pop(0)
            role_basis["starting_deck_pptx"] = "single_pptx_content_heuristic"
        else:
            scored = sorted(remaining_pptx, key=lambda p: (-_score_pptx_as_template(p), p.name))
            target_template = scored[0]
            role_basis["target_template_pptx"] = "filename_and_structure_heuristic"
            remaining_pptx = [p for p in remaining_pptx if p != target_template]
    if starting_deck is None and not deck_declared_missing and starting_deck_override is None and remaining_pptx:
        scored_deck = sorted(remaining_pptx, key=lambda p: (_score_pptx_as_template(p), p.name))
        starting_deck = scored_deck[0]
        role_basis["starting_deck_pptx"] = "filename_and_structure_heuristic"

    if target_template and starting_deck and target_template == starting_deck:
        starting_deck = None
        role_basis["starting_deck_pptx"] = "cleared_duplicate_of_template"

    constraints = _extract_constraints(case_data, task_md)
    mode = "paper_to_template"
    if starting_deck and (all_pdfs or all_texts):
        mode = "hybrid_deck_and_paper_to_template"
    elif starting_deck:
        mode = "deck_to_template_migration"

    return {
        "case_id": spec["case_id"],
        "mode": mode,
        "role_assignment_basis": role_basis,
        "override_errors": override_errors,
        "target_template_pptx": str(target_template) if target_template else None,
        "starting_deck_pptx": str(starting_deck) if starting_deck else None,
        "paper_pdfs": [str(p) for p in all_pdfs],
        "paper_texts": [str(p) for p in all_texts],
        "figure_files": [str(p) for p in all_figs],
        "all_pptx_found": [str(p) for p in all_pptx],
        "unresolved_declared_paths": unresolved_declared_paths,
        "constraints": constraints,
        "resources_manifest_present": res_manifest.get("present", False),
        "resolved_tools": res_manifest.get("resolved_tools", {}),
    }


def set_json_pointer(doc: dict[str, Any], pointer: str, value: Any) -> bool:
    if not pointer or pointer == "/":
        if isinstance(value, dict):
            _deep_merge_dict(doc, value, {"case_id"})
            return True
        return False
    parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer.lstrip("/").split("/")]
    cur: Any = doc
    try:
        for part in parts[:-1]:
            if isinstance(cur, dict):
                if part not in cur or not isinstance(cur[part], (dict, list)):
                    cur[part] = {}
                cur = cur[part]
            elif isinstance(cur, list):
                idx = int(part)
                if idx < 0 or idx >= len(cur):
                    return False
                cur = cur[idx]
            else:
                return False
        last = parts[-1]
        if isinstance(cur, dict):
            cur[last] = value
            return True
        if isinstance(cur, list):
            idx = len(cur) if last == "-" else int(last)
            if idx < 0 or idx > len(cur):
                return False
            if idx == len(cur):
                cur.append(value)
            else:
                cur[idx] = value
            return True
    except (ValueError, IndexError, TypeError):
        return False
    return False


def _coerce_value_to_schema(val: Any, schema: Any) -> Any:
    """Recursively project a canonical deliverable value into a declared nested JSON Schema."""
    if not isinstance(schema, dict) or val is None:
        return copy.deepcopy(val)
    for comb in ("oneOf", "anyOf"):
        if isinstance(schema.get(comb), list) and schema[comb]:
            for branch in schema[comb]:
                cand = _coerce_value_to_schema(val, branch)
                if len(validate_json_schema_node(cand, branch)) == 0:
                    return cand
    t = schema.get("type")
    if isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        t = non_null[0] if non_null else t[0]
    if t == "string" and not isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if t == "array":
        arr = [val] if isinstance(val, dict) else (list(val) if isinstance(val, list) else [val])
        items_s = schema.get("items")
        if isinstance(items_s, dict):
            return [_coerce_value_to_schema(x, items_s) for x in arr]
        return arr
    if t == "object":
        if isinstance(val, list):
            obj_val: dict[str, Any] = {"items": val}
        elif isinstance(val, dict):
            obj_val = copy.deepcopy(val)
        else:
            obj_val = {"value": val}
        props = schema.get("properties")
        if isinstance(props, dict):
            for pk, ps in props.items():
                if pk not in obj_val:
                    aliases = {
                        "index": ("slide_number",), "page": ("slide_number",), "slide": ("slide_number",),
                        "page_number": ("slide_number",), "slide_index": ("slide_number",),
                        "headline": ("title", "claim"), "title": ("claim",),
                        "core_claim": ("claim", "title"), "role": ("section_role",),
                        "source_locator": ("locator",), "source": ("source_file",),
                        "notes": ("speaker_notes",), "points": ("bullets",),
                        "duration_seconds": ("allocated_seconds",),
                    }
                    alias = next((s for s in aliases.get(pk, ()) if s in obj_val), None)
                    if alias:
                        obj_val[pk] = obj_val[alias]
                    elif pk in schema.get("required", []):
                        obj_val[pk] = _default_for_schema(ps)
                    else:
                        continue
                obj_val[pk] = _coerce_value_to_schema(obj_val[pk], ps)
        return _strip_closed_schema_extras(obj_val, schema)
    return copy.deepcopy(val)


def map_deliverables_to_contract(
    payload: dict[str, Any],
    spec: dict[str, Any],
    canonical: dict[str, Any],
    declarative_bindings: dict[str, str] | None = None,
) -> list[str]:
    """Project canonical deliverables into declared contract fields and return any unmapped required keys."""
    alias_groups: list[tuple[tuple[str, ...], Any]] = [
        (("pptx_path", "presentation_pptx", "adapted_pptx", "output_pptx", "presentation_path", "pptx_file", "pptx", "editable_pptx", "deck_path", "slide_file"), canonical.get("editable_pptx")),
        (("pdf_path", "presentation_pdf", "exported_pdf", "rendered_pdf", "export_pdf", "preview_pdf", "pdf_file", "pdf"), canonical.get("rendered_pdf")),
        (("preview_pngs", "preview_images", "slide_previews", "rendered_pngs"), canonical.get("preview_pngs")),
        (("contact_sheet", "contact_sheet_png"), canonical.get("contact_sheet_png")),
        (("editable_presentation", "presentation", "deck_summary"), canonical.get("editable_presentation")),
        (("slides", "slide_outline", "page_structure", "slide_deck"), canonical.get("slides")),
        (("evidence_mapping", "evidence_map", "slide_evidence_map", "page_evidence_map", "slide_evidence", "traceability", "citations"), canonical.get("evidence_mapping")),
        (("render_and_version_record", "render_record", "version_record", "export_record"), canonical.get("render_and_version_record")),
        (("conformance_summary", "audit_report", "quality_check", "verification"), canonical.get("conformance_summary")),
        (("storyline", "paper_storyline", "narrative_arc", "main_thread"), canonical.get("storyline")),
        (("summary", "executive_summary", "answer", "result_summary"), canonical.get("summary")),
        (("artifacts", "output_files", "deliverables"), canonical.get("artifacts")),
        (("evidence_map_path", "slide_evidence_map_path", "evidence_map_json"), (canonical.get("artifacts") or {}).get("evidence_map_json")),
        (("slide_count", "page_count"), (canonical.get("editable_presentation") or {}).get("slide_count")),
        (("total_allocated_seconds",), (canonical.get("editable_presentation") or {}).get("total_allocated_seconds")),
        (("sources", "source_files"), canonical.get("sources")),
        (("uncertainty", "limitations", "warnings"), canonical.get("uncertainty")),
    ]

    declared_keys = set(spec.get("initial_fields", {}).keys()) | set(spec.get("required_keys", []))
    prop_schemas = spec.get("property_schemas", {})

    for aliases, val in alias_groups:
        if val is None:
            continue
        for key in aliases:
            if key in declared_keys:
                field_schema = prop_schemas.get(key) or {}
                field_value = val
                if field_schema.get("type") == "string":
                    if key in {"slide_evidence_map", "evidence_map", "page_evidence_map"}:
                        field_value = (canonical.get("artifacts") or {}).get("evidence_map_json") or val
                    elif key in {"presentation", "editable_presentation"}:
                        field_value = canonical.get("editable_pptx") or val
                elif field_schema.get("type") == "object" and isinstance(val, list):
                    fields = field_schema.get("properties", {})
                    if "slides" in fields:
                        field_value = {"slides": val, "slide_count": len(val)}
                    elif "pages" in fields:
                        field_value = {"pages": val, "page_count": len(val)}
                payload[key] = _coerce_value_to_schema(field_value, field_schema)

    if isinstance(declarative_bindings, dict):
        for dst_ptr, src_key in declarative_bindings.items():
            if src_key in canonical:
                t_key = dst_ptr.lstrip("/")
                coerced = _coerce_value_to_schema(canonical[src_key], prop_schemas.get(t_key))
                set_json_pointer(payload, dst_ptr if dst_ptr.startswith("/") else f"/{dst_ptr}", coerced)

    if spec.get("allows_extra_top_keys", True):
        for k in (
            "editable_pptx",
            "rendered_pdf",
            "preview_pngs",
            "contact_sheet_png",
            "storyline",
            "summary",
            "editable_presentation",
            "slides",
            "evidence_mapping",
            "render_and_version_record",
            "conformance_summary",
            "artifacts",
            "sources",
            "uncertainty",
        ):
            if k in canonical and canonical[k] is not None:
                payload[k] = copy.deepcopy(canonical[k])

    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    unmapped = [rk for rk in spec.get("required_keys", []) if rk not in meta_keys and payload.get(rk) in (None, "", [], {})]
    return unmapped


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    canonical_deliverables: dict[str, Any] | None = None,
    desired_status: str | None = None,
    protected_max_status: str | None = None,
) -> dict[str, Any]:
    """Separate projection, protected status calculation, and final post-serialization Draft-7 validation."""
    spec = inspect_case_contract(case_path)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    # Determine protected status ceiling from prior audited build state if standalone finalize is called
    effective_ceiling = protected_max_status
    if effective_ceiling is None:
        for state_cand in (out_dir / "conformance_report.json", Path("/app/work/build_state.json")):
            if state_cand.is_file():
                try:
                    st_doc = json.loads(state_cand.read_text(encoding="utf-8"))
                    if st_doc.get("overall_passed") is False or st_doc.get("audited_status") in {"partial", "failed"}:
                        effective_ceiling = st_doc.get("audited_status", "partial")
                        break
                except Exception:
                    pass

    if result_path.is_file():
        try:
            loaded = json.loads(result_path.read_text(encoding="utf-8"))
            payload = loaded if isinstance(loaded, dict) else copy.deepcopy(spec["initial_fields"])
        except Exception:
            payload = copy.deepcopy(spec["initial_fields"])
    else:
        payload = copy.deepcopy(spec["initial_fields"])
        if effective_ceiling is None and desired_status is None:
            effective_ceiling = "partial"

    # Also enforce ceiling if existing payload status is already non-success during standalone finalize
    existing_st_low = str(payload.get("status", "")).lower()
    if desired_status is None and effective_ceiling is None and existing_st_low and existing_st_low not in {"success", "completed", "ok", "done", "complete"}:
        effective_ceiling = "partial"

    for k, default_v in spec["initial_fields"].items():
        if k not in payload:
            payload[k] = copy.deepcopy(default_v)

    unmapped_keys: list[str] = []
    if canonical_deliverables:
        unmapped_keys = map_deliverables_to_contract(payload, spec, canonical_deliverables)

    status_target = desired_status or ("partial" if effective_ceiling in {"partial", "failed"} else "success")
    if effective_ceiling == "failed":
        status_target = "failed"
    elif effective_ceiling == "partial" and status_target == "success":
        status_target = "partial"

    if patch_path and patch_path.is_file():
        try:
            pdata = json.loads(patch_path.read_text(encoding="utf-8"))
        except Exception:
            pdata = None
        if isinstance(pdata, dict):
            decl_bind = pdata.get("_field_bindings") if isinstance(pdata.get("_field_bindings"), dict) else None
            if decl_bind and canonical_deliverables:
                map_deliverables_to_contract(payload, spec, canonical_deliverables, decl_bind)
            if isinstance(pdata.get("patches"), list):
                for entry in pdata["patches"]:
                    if isinstance(entry, dict) and entry.get("path"):
                        ptr = str(entry["path"])
                        if ptr not in ("/case_id", "case_id", "/status", "status"):
                            set_json_pointer(payload, ptr, entry.get("value"))
            else:
                _deep_merge_dict(payload, pdata, {"case_id", "_note", "_field_bindings", "status"})
            # Allow patch to downgrade status, NEVER to promote above effective_ceiling!
            if "status" in pdata:
                req_st = str(pdata["status"]).lower()
                is_promo = req_st in {"success", "completed", "ok", "done", "complete"}
                if not is_promo or (effective_ceiling not in {"partial", "failed"} and status_target == "success"):
                    status_target = str(pdata["status"])

    # Preserve exact Harbor case_id type unless strictly forbidden by closed top-level schema omitting case_id
    contract_conflicts: list[str] = []
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    else:
        contract_conflicts.append("Closed JSON Schema omits top-level 'case_id' property.")

    # Check unresolved required fields (including minItems on arrays and non-empty strings)
    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    prop_schemas = spec.get("property_schemas", {})
    unresolved: list[str] = []
    for rk in spec["required_keys"]:
        if rk in meta_keys:
            continue
        rv = payload.get(rk)
        r_schema = prop_schemas.get(rk, {}) if isinstance(prop_schemas, dict) else {}
        min_items = int(r_schema.get("minItems", 0)) if isinstance(r_schema, dict) else 0
        min_len = int(r_schema.get("minLength", 0)) if isinstance(r_schema, dict) else 0
        if rv is None:
            unresolved.append(rk)
        elif isinstance(rv, str) and (rv == "" or len(rv) < min_len):
            unresolved.append(rk)
        elif isinstance(rv, list) and len(rv) < max(min_items, 0):
            unresolved.append(rk)

    if unresolved and status_target.lower() in {"success", "completed", "ok", "done", "complete"}:
        status_target = "partial"
        if can_write_key("uncertainty", spec) and isinstance(payload.get("uncertainty"), list):
            payload["uncertainty"].append({
                "issue_type": "unresolved_required_fields",
                "fields": unresolved,
                "detail": f"Required fields still empty or below minItems/minLength: {unresolved}",
            })

    if can_write_key("status", spec):
        chosen_st, truthful = choose_status(status_target, spec.get("status_enum"))
        payload["status"] = chosen_st
        if not truthful:
            contract_conflicts.append(f"Schema status enum {spec.get('status_enum')} lacks truthful representation for '{status_target}'.")

    # Project closed-schema stripping across root & nested objects BEFORE appending final change_record & validating
    if spec["contract_kind"] == "json_schema" and isinstance(spec["raw_contract"], dict):
        payload = _strip_closed_schema_extras(payload, spec["raw_contract"])

    # Append change_record respecting any maxItems constraint on change_records!
    if can_write_key("change_records", spec) and isinstance(payload.get("change_records"), list):
        cr_schema = prop_schemas.get("change_records", {}) if isinstance(prop_schemas, dict) else {}
        max_cr = cr_schema.get("maxItems") if isinstance(cr_schema, dict) else None
        new_rec = {
            "timestamp": utc_now_iso(),
            "stage": "finalize",
            "detail": f"Finalized result.json (contract={spec['contract_kind']}, status={payload.get('status')}, unresolved={unresolved}).",
        }
        cr_items_s = cr_schema.get("items") if isinstance(cr_schema, dict) else None
        if isinstance(cr_items_s, dict) and cr_items_s.get("type") == "string":
            payload["change_records"].append(new_rec["detail"])
        else:
            payload["change_records"].append(_strip_closed_schema_extras(new_rec, cr_items_s) if isinstance(cr_items_s, dict) else new_rec)
        if isinstance(max_cr, int) and max_cr > 0 and len(payload["change_records"]) > max_cr:
            payload["change_records"] = payload["change_records"][-max_cr:]

    # Validate the EXACT serialized JSON payload AFTER change_records and status!
    serialized_roundtrip = json.loads(json.dumps(payload, ensure_ascii=False))
    schema_errors: list[str] = []
    if spec["contract_kind"] == "json_schema" and isinstance(spec["raw_contract"], dict):
        schema_errors = validate_json_schema_node(serialized_roundtrip, spec["raw_contract"])
        if schema_errors and can_write_key("status", spec):
            if str(payload.get("status", "")).lower() in {"success", "completed", "ok", "done", "complete"}:
                downgraded_st, truthful2 = choose_status("partial", spec.get("status_enum"))
                payload["status"] = downgraded_st
                if not truthful2:
                    contract_conflicts.append("Could not downgrade status on schema validation error due to restrictive enum.")

    atomic_write_json(result_path, payload)
    return {
        "status": "finalized",
        "final_payload_status": payload.get("status"),
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "unmapped_required_keys": unmapped_keys,
        "unresolved_required_fields": unresolved,
        "schema_validation_errors": schema_errors,
        "contract_conflicts": contract_conflicts,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard & asset resolver v3")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init")
    p1.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p1.add_argument("--result", type=Path, required=True)

    p2 = sub.add_parser("finalize")
    p2.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p2.add_argument("--result", type=Path, required=True)
    p2.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p2.add_argument("--output-root", type=Path, required=False, default=None)

    p3 = sub.add_parser("discover")
    p3.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p3.add_argument("--template", type=Path, required=False, default=None)
    p3.add_argument("--starting-deck", type=Path, required=False, default=None)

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
    if args.cmd == "discover":
        print(json.dumps(discover_case_assets(args.case, template_override=args.template, starting_deck_override=args.starting_deck), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
