#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Evidence-Pointer Binder & Schema Validator (v3.0).

Guarantees:
1. Immediate non-destructive checkpoint preserving exact `case_id` value & type while materializing
   ONLY required properties (never pre-populating optional path fields like `chart_png: ""`).
2. Strict RFC-6901 JSON Pointer semantics (`""` = root, `"/"` = empty property name `""`, `~0`/`~1` escaping)
   and strict JSON parsing rejecting `NaN`, `Infinity`, and float-overflow literals like `1e400`.
3. Active-branch JSON Schema traversal (`$ref`, `allOf`, `anyOf`, `oneOf`, `if`/`then`/`else`, array `items`,
   `const: null`, integral `1.0` under `integer`) for both required-leaf enumeration and validation.
4. Pointer- and scope-bound evidence verification:
   - Supports `{path, evidence_file, evidence_pointer, scope}` bindings alongside explicit literal patches.
   - Tracks `(case_id, pointer, value_digest, evidence_digest)` in work-side state so reverting a value
     to checkpoint `0` invalidates prior supplied markers.
   - Validates table- and query-scoped row counts against `evidence_index.json`, `table_coverage.json`,
     and SQLite `.provenance.json` instead of forcing one global count onto nested scopes.
5. Final serialized JSON validation AFTER all status decisions, returning distinct `schema_valid`,
   `evidence_complete`, `published_status_field`, `contract_conflicts`, and `task_complete` fields
   (a `"partial"` result or unrecognized/conflicting Harbor contract NEVER exits `0` under `--strict`).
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
import tempfile
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def strict_loads_json(raw_text: str) -> Any:
    """Parse JSON while strictly rejecting NaN, Infinity, -Infinity, and float-overflow literals like 1e400."""
    def _reject_nonfinite(const_str: str) -> Any:
        raise ValueError(f"Non-finite JSON constant '{const_str}' is forbidden in strict contract artifacts")

    def _strict_float(num_str: str) -> float:
        val = float(num_str)
        if not math.isfinite(val):
            raise ValueError(f"Numeric JSON literal '{num_str}' overflows to non-finite float")
        return val

    return json.loads(raw_text, parse_constant=_reject_nonfinite, parse_float=_strict_float)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_value_digest(val: Any) -> str:
    """Compute type-tagged canonical SHA-256 digest so `False != 0`, `1` vs `"1"`, and `null` never collide."""
    def _type_wrap(node: Any) -> Any:
        tag = json_type_tag(node)
        if tag == "dict":
            return {"__t": "dict", "v": {str(k): _type_wrap(node[k]) for k in sorted(node.keys())}}
        if tag == "list":
            return {"__t": "list", "v": [_type_wrap(x) for x in node]}
        if tag in ("int", "float"):
            if isinstance(node, float) and math.isfinite(node) and node.is_integer():
                return {"__t": "num", "v": int(node)}
            return {"__t": "num", "v": node}
        return {"__t": tag, "v": node}

    raw = json.dumps(_type_wrap(val), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return _sha256_bytes(raw.encode("utf-8"))


def json_type_tag(val: Any) -> str:
    """Return distinct JSON type tag with bool checked BEFORE int (`False != 0`, `True != 1`)."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "dict"
    return type(val).__name__


def _is_json_integer_value(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if isinstance(val, int):
        return True
    if isinstance(val, float) and math.isfinite(val) and val.is_integer():
        return True
    return False


def json_values_equal(a: Any, b: Any) -> bool:
    """JSON-type-aware equality (`True != 1`, `False != 0`, while `1 == 1.0` for finite numbers)."""
    ta, tb = json_type_tag(a), json_type_tag(b)
    if ta in ("int", "float") and tb in ("int", "float"):
        if isinstance(a, float) and not math.isfinite(a):
            return False
        if isinstance(b, float) and not math.isfinite(b):
            return False
        return a == b
    if ta != tb:
        return False
    if ta == "list":
        return len(a) == len(b) and all(json_values_equal(x, y) for x, y in zip(a, b))
    if ta == "dict":
        return set(a.keys()) == set(b.keys()) and all(json_values_equal(a[k], b[k]) for k in a)
    return a == b


def json_enum_contains(enum_vals: list[Any], candidate: Any) -> bool:
    return any(json_values_equal(ev, candidate) for ev in enum_vals)


def _escape_ptr_token(tok: str) -> str:
    return tok.replace("~", "~0").replace("/", "~1")


def _unescape_ptr_token(tok: str) -> str:
    if re.search(r"~(?![01])", tok):
        raise ValueError(f"Invalid RFC-6901 tilde escape in JSON Pointer token '{tok}'")
    return tok.replace("~1", "/").replace("~0", "~")


def parse_rfc6901_pointer(pointer: str) -> list[str]:
    """Parse RFC-6901 JSON Pointer: `""` is root `[]`, `"/"` is `[""]` (empty key), `"/a/b"` is `["a", "b"]`."""
    if pointer == "":
        return []
    if pointer.startswith("/"):
        return [_unescape_ptr_token(raw_p) for raw_p in pointer[1:].split("/")]
    return [_unescape_ptr_token(pointer)]


def format_rfc6901_pointer(parts: list[str]) -> str:
    if not parts:
        return ""
    return "/" + "/".join(_escape_ptr_token(p) for p in parts)


def normalize_pointer_str(pointer: str) -> str:
    return format_rfc6901_pointer(parse_rfc6901_pointer(pointer))


def _format_req_field_label(ptr: str) -> str:
    """Format simple top-level pointer `/foo` as `foo`, while keeping RFC-6901 `/`, `/~1`, `/a/b` unambiguous."""
    parts = parse_rfc6901_pointer(ptr)
    if len(parts) == 1 and parts[0] != "" and "/" not in parts[0] and "~" not in parts[0]:
        return parts[0]
    return format_rfc6901_pointer(parts)


def get_json_pointer(doc: Any, pointer: str) -> tuple[bool, Any]:
    try:
        parts = parse_rfc6901_pointer(pointer)
    except ValueError:
        return False, None
    cur = doc
    for part in parts:
        if isinstance(cur, dict):
            if part not in cur:
                return False, None
            cur = cur[part]
        elif isinstance(cur, list):
            if not (part.isdigit() and (len(part) == 1 or not part.startswith("0"))):
                return False, None
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                return False, None
            cur = cur[idx]
        else:
            return False, None
    return True, cur


def serialize_strict_json(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    strict_loads_json(serialized)
    return serialized


def atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = serialize_strict_json(payload)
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
    """Locate and parse environment/resources.yaml, resolving relative paths."""
    roots = list(search_roots or []) + [
        Path("environment"),
        Path("/app/environment"),
        Path("/environment"),
        Path("/input/environment"),
        Path("/input"),
    ]
    seen: set[str] = set()
    for r in roots:
        cand = r / "resources.yaml" if r.name != "resources.yaml" else r
        key = str(cand)
        if key in seen:
            continue
        seen.add(key)
        if cand.is_file():
            raw = cand.read_text(encoding="utf-8", errors="replace")
            data: Any = None
            parse_error: str | None = None
            try:
                import yaml  # type: ignore

                data = yaml.safe_load(raw)
            except Exception as exc:
                parse_error = str(exc)
                data = {"raw_text": raw}
            resolved_files: dict[str, str] = {}
            tools_declared: list[str] = []
            base_dir = cand.parent
            items = data.get("resources", []) if isinstance(data, dict) else []
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or "")
                    kind = str(item.get("kind") or "")
                    if kind == "tool" and name:
                        tools_declared.append(name)
                    if name and item.get("path"):
                        p = Path(str(item["path"]))
                        full = p if p.is_absolute() else (base_dir / p)
                        resolved_files[name] = str(full.resolve()) if full.exists() else str(full)
            return {
                "present": True,
                "manifest_path": str(cand),
                "parse_error": parse_error,
                "data": data,
                "resolved_paths": resolved_files,
                "declared_tools": tools_declared,
            }
    return {"present": False, "resolved_paths": {}, "declared_tools": []}


def _resolve_local_ref(schema: Any, root_schema: dict[str, Any] | None, depth: int = 0) -> Any:
    if not isinstance(schema, dict) or "$ref" not in schema or not isinstance(root_schema, dict) or depth > 24:
        return schema
    ref = str(schema["$ref"])
    if ref == "#":
        target: Any = root_schema
    elif ref.startswith("#/"):
        ok, target = get_json_pointer(root_schema, ref[1:])
        if not ok:
            return schema
    else:
        return schema
    if not isinstance(target, dict):
        return schema
    merged = copy.deepcopy(target)
    for k, v in schema.items():
        if k != "$ref":
            if k == "required" and isinstance(merged.get("required"), list) and isinstance(v, list):
                merged["required"] = list(dict.fromkeys([str(x) for x in merged["required"]] + [str(x) for x in v]))
            elif k == "properties" and isinstance(merged.get("properties"), dict) and isinstance(v, dict):
                mp = dict(merged["properties"])
                mp.update(v)
                merged["properties"] = mp
            else:
                merged[k] = v
    return _resolve_local_ref(merged, root_schema, depth + 1)


def _default_for_schema(prop_schema: Any, root_schema: dict[str, Any] | None = None, depth: int = 0) -> Any:
    """Synthesize minimal placeholder ONLY for required structures — NEVER materializing optional properties!"""
    if depth > 20:
        return None
    prop_schema = _resolve_local_ref(prop_schema, root_schema)
    if not isinstance(prop_schema, dict):
        return None
    if "const" in prop_schema:
        return copy.deepcopy(prop_schema["const"])
    if "default" in prop_schema:
        return copy.deepcopy(prop_schema["default"])
    if isinstance(prop_schema.get("allOf"), list) and prop_schema["allOf"]:
        merged_obj: dict[str, Any] = {}
        any_obj = False
        for br in prop_schema["allOf"]:
            r_br = _resolve_local_ref(br, root_schema)
            if isinstance(r_br, dict) and (r_br.get("type") == "object" or "properties" in r_br or "required" in r_br):
                any_obj = True
                d_br = _default_for_schema(r_br, root_schema, depth + 1)
                if isinstance(d_br, dict):
                    merged_obj.update(d_br)
        if any_obj:
            return merged_obj
        return _default_for_schema(prop_schema["allOf"][0], root_schema, depth + 1)
    for comb in ("anyOf", "oneOf"):
        if isinstance(prop_schema.get(comb), list) and prop_schema[comb]:
            resolved_branches = [_resolve_local_ref(s, root_schema) for s in prop_schema[comb]]
            if any(_schema_allows_null(s, root_schema) for s in resolved_branches):
                return None
            non_null = [s for s in resolved_branches if isinstance(s, dict) and s.get("type") != "null"]
            return _default_for_schema(non_null[0] if non_null else resolved_branches[0], root_schema, depth + 1)
    enum_vals = prop_schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "partially_completed", "pending", "incomplete", "unverifiable"):
            if json_enum_contains(enum_vals, pref):
                return pref
        return copy.deepcopy(enum_vals[0])
    t = prop_schema.get("type")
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
    if t == "object" or isinstance(prop_schema.get("properties"), dict) or isinstance(prop_schema.get("required"), list):
        out: dict[str, Any] = {}
        props = prop_schema.get("properties", {}) if isinstance(prop_schema.get("properties"), dict) else {}
        req_keys = [str(k) for k in prop_schema.get("required", [])] if isinstance(prop_schema.get("required"), list) else []
        # ONLY populate required keys — never materialize optional properties like `chart_png: ""`!
        for rk in req_keys:
            if rk in props:
                out[rk] = _default_for_schema(props[rk], root_schema, depth + 1)
            else:
                out[rk] = None
        return out
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        return 0
    return None


SUPPORTED_SCHEMA_KEYWORDS = {
    "$schema", "$id", "$ref", "$defs", "definitions", "title", "description", "default", "examples", "$comment",
    "type", "const", "enum", "allOf", "anyOf", "oneOf", "not", "if", "then", "else",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "pattern", "format",
    "properties", "required", "additionalProperties", "patternProperties", "propertyNames",
    "minProperties", "maxProperties", "dependentRequired", "dependencies",
    "items", "prefixItems", "additionalItems", "minItems", "maxItems", "uniqueItems", "contains",
    "nullable",
}


def _validate_exact_document_against_schema(
    val: Any,
    schema: Any,
    root_schema: dict[str, Any] | None,
    path: str,
    warnings: list[str],
    depth: int = 0,
) -> None:
    """Strictly validate exact document against JSON Schema WITHOUT mutating `val` or early-skipping siblings."""
    if depth > 40:
        return
    if isinstance(val, float) and not math.isfinite(val):
        warnings.append(f"{path}: non-finite float {val!r} is invalid JSON")
        return
    if schema is False:
        warnings.append(f"{path}: schema is boolean 'false' (always invalid)")
        return
    if schema is True or schema is None:
        return

    resolved = _resolve_local_ref(schema, root_schema)
    if not isinstance(resolved, dict):
        return

    if "$ref" in resolved:
        warnings.append(f"{path}: unresolved or external JSON Schema $ref '{resolved['$ref']}'")

    unsupported_kws = sorted(set(resolved.keys()) - SUPPORTED_SCHEMA_KEYWORDS)
    for ukw in unsupported_kws:
        warnings.append(f"{path}: unsupported JSON Schema keyword '{ukw}'")

    # 1. Combinators & Conditionals (all sibling keywords on the same schema object also execute!)
    if isinstance(resolved.get("allOf"), list):
        for sub_s in resolved["allOf"]:
            _validate_exact_document_against_schema(val, sub_s, root_schema, path, warnings, depth + 1)

    for comb in ("anyOf", "oneOf"):
        variants = resolved.get(comb)
        if isinstance(variants, list) and variants:
            match_count = 0
            best_trial_w: list[str] | None = None
            for v in variants:
                trial_w: list[str] = []
                _validate_exact_document_against_schema(val, v, root_schema, path, trial_w, depth + 1)
                if not trial_w:
                    match_count += 1
                elif best_trial_w is None or len(trial_w) < len(best_trial_w):
                    best_trial_w = trial_w
            if comb == "oneOf" and match_count != 1:
                if match_count == 0:
                    warnings.extend(best_trial_w or [f"{path}: value matched 0 schemas in oneOf"])
                else:
                    warnings.append(f"{path}: value matched {match_count} schemas in oneOf (expected exactly 1)")
            elif comb == "anyOf" and match_count == 0:
                warnings.extend(best_trial_w or [f"{path}: value did not match any variant in anyOf"])

    if "not" in resolved:
        not_w: list[str] = []
        _validate_exact_document_against_schema(val, resolved["not"], root_schema, path, not_w, depth + 1)
        if not not_w:
            warnings.append(f"{path}: value matched forbidden 'not' schema")

    if "if" in resolved and resolved["if"] is not None:
        cond_w: list[str] = []
        _validate_exact_document_against_schema(val, resolved["if"], root_schema, path, cond_w, depth + 1)
        if not cond_w:
            if "then" in resolved:
                _validate_exact_document_against_schema(val, resolved["then"], root_schema, path, warnings, depth + 1)
        else:
            if "else" in resolved:
                _validate_exact_document_against_schema(val, resolved["else"], root_schema, path, warnings, depth + 1)

    # 2. const & enum (strict JSON-type-aware comparison: False != 0, True != 1, 1 == 1.0, null == null)
    if "const" in resolved and not json_values_equal(val, resolved["const"]):
        warnings.append(f"{path}: value {val!r} != const {resolved['const']!r}")

    enum_vals = resolved.get("enum")
    if isinstance(enum_vals, list) and enum_vals and not json_enum_contains(enum_vals, val):
        warnings.append(f"{path}: value {val!r} not in enum {enum_vals!r}")

    # 3. type check (with nullable support & integral float `1.0` accepted as JSON integer!)
    expected = resolved.get("type")
    allowed_types = list(expected) if isinstance(expected, list) else ([expected] if expected else [])
    if resolved.get("nullable") is True and allowed_types and "null" not in allowed_types:
        allowed_types.append("null")
    if allowed_types:
        type_ok = False
        for t in allowed_types:
            if t == "null" and val is None:
                type_ok = True
            elif t == "boolean" and isinstance(val, bool):
                type_ok = True
            elif t == "integer" and _is_json_integer_value(val):
                type_ok = True
            elif t == "number" and isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                type_ok = True
            elif t == "string" and isinstance(val, str):
                type_ok = True
            elif t == "array" and isinstance(val, list):
                type_ok = True
            elif t == "object" and isinstance(val, dict):
                type_ok = True
        if not type_ok:
            warnings.append(f"{path}: type {json_type_tag(val)} ({val!r}) does not match expected {allowed_types}")
            return

    # 4. Type-specific constraints
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if isinstance(resolved.get("minimum"), (int, float)) and not isinstance(resolved.get("minimum"), bool):
            if val < resolved["minimum"]:
                warnings.append(f"{path}: value {val} < minimum {resolved['minimum']}")
        if isinstance(resolved.get("maximum"), (int, float)) and not isinstance(resolved.get("maximum"), bool):
            if val > resolved["maximum"]:
                warnings.append(f"{path}: value {val} > maximum {resolved['maximum']}")
        if isinstance(resolved.get("exclusiveMinimum"), (int, float)) and not isinstance(resolved.get("exclusiveMinimum"), bool):
            if val <= resolved["exclusiveMinimum"]:
                warnings.append(f"{path}: value {val} <= exclusiveMinimum {resolved['exclusiveMinimum']}")
        elif resolved.get("exclusiveMinimum") is True and isinstance(resolved.get("minimum"), (int, float)):
            if val <= resolved["minimum"]:
                warnings.append(f"{path}: value {val} <= exclusive minimum {resolved['minimum']}")
        if isinstance(resolved.get("exclusiveMaximum"), (int, float)) and not isinstance(resolved.get("exclusiveMaximum"), bool):
            if val >= resolved["exclusiveMaximum"]:
                warnings.append(f"{path}: value {val} >= exclusiveMaximum {resolved['exclusiveMaximum']}")
        elif resolved.get("exclusiveMaximum") is True and isinstance(resolved.get("maximum"), (int, float)):
            if val >= resolved["maximum"]:
                warnings.append(f"{path}: value {val} >= exclusive maximum {resolved['maximum']}")
        if isinstance(resolved.get("multipleOf"), (int, float)) and not isinstance(resolved.get("multipleOf"), bool):
            m_of = resolved["multipleOf"]
            if m_of > 0:
                quot = val / m_of
                if abs(quot - round(quot)) > 1e-9:
                    warnings.append(f"{path}: value {val} is not a multipleOf {m_of}")
    elif isinstance(val, str):
        if isinstance(resolved.get("minLength"), int) and len(val) < resolved["minLength"]:
            warnings.append(f"{path}: string length {len(val)} < minLength {resolved['minLength']}")
        if isinstance(resolved.get("maxLength"), int) and len(val) > resolved["maxLength"]:
            warnings.append(f"{path}: string length {len(val)} > maxLength {resolved['maxLength']}")
        if isinstance(resolved.get("pattern"), str):
            try:
                if re.search(resolved["pattern"], val) is None:
                    warnings.append(f"{path}: string {val!r} does not match pattern {resolved['pattern']!r}")
            except re.error as exc:
                warnings.append(f"{path}: invalid regex pattern {resolved['pattern']!r}: {exc}")
    elif isinstance(val, dict):
        if isinstance(resolved.get("minProperties"), int) and len(val) < resolved["minProperties"]:
            warnings.append(f"{path}: property count {len(val)} < minProperties {resolved['minProperties']}")
        if isinstance(resolved.get("maxProperties"), int) and len(val) > resolved["maxProperties"]:
            warnings.append(f"{path}: property count {len(val)} > maxProperties {resolved['maxProperties']}")
        props = resolved.get("properties") if isinstance(resolved.get("properties"), dict) else {}
        pat_props = resolved.get("patternProperties") if isinstance(resolved.get("patternProperties"), dict) else {}
        req = resolved.get("required") if isinstance(resolved.get("required"), list) else []
        for rk in req:
            if str(rk) not in val:
                warnings.append(f"{path}: missing required key '{rk}'")
        dep_req = resolved.get("dependentRequired")
        if isinstance(dep_req, dict):
            for dk, dlist in dep_req.items():
                if dk in val and isinstance(dlist, list):
                    for req_d in dlist:
                        if str(req_d) not in val:
                            warnings.append(f"{path}: key '{dk}' requires dependent key '{req_d}'")
        deps = resolved.get("dependencies")
        if isinstance(deps, dict):
            for dk, dspec in deps.items():
                if dk in val:
                    if isinstance(dspec, list):
                        for req_d in dspec:
                            if str(req_d) not in val:
                                warnings.append(f"{path}: key '{dk}' requires dependent key '{req_d}'")
                    elif isinstance(dspec, dict):
                        _validate_exact_document_against_schema(val, dspec, root_schema, path, warnings, depth + 1)
        if isinstance(resolved.get("propertyNames"), dict):
            for k in val.keys():
                _validate_exact_document_against_schema(k, resolved["propertyNames"], root_schema, f"{path}.<key:{k}>", warnings, depth + 1)

        add_p = resolved.get("additionalProperties", True)
        for k, sub_v in val.items():
            matched_prop_or_pat = False
            if k in props:
                matched_prop_or_pat = True
                _validate_exact_document_against_schema(sub_v, props[k], root_schema, f"{path}.{k}", warnings, depth + 1)
            for pat_str, pat_s in pat_props.items():
                try:
                    if re.search(pat_str, k) is not None:
                        matched_prop_or_pat = True
                        _validate_exact_document_against_schema(sub_v, pat_s, root_schema, f"{path}.{k}", warnings, depth + 1)
                except re.error:
                    pass
            if not matched_prop_or_pat:
                if add_p is False:
                    warnings.append(f"{path}: unauthorized additional property '{k}'")
                elif isinstance(add_p, dict):
                    _validate_exact_document_against_schema(sub_v, add_p, root_schema, f"{path}.{k}", warnings, depth + 1)
    elif isinstance(val, list):
        if isinstance(resolved.get("minItems"), int) and len(val) < resolved["minItems"]:
            warnings.append(f"{path}: array length {len(val)} < minItems {resolved['minItems']}")
        if isinstance(resolved.get("maxItems"), int) and len(val) > resolved["maxItems"]:
            warnings.append(f"{path}: array length {len(val)} > maxItems {resolved['maxItems']}")
        if resolved.get("uniqueItems") is True:
            for i_u in range(len(val)):
                if any(json_values_equal(val[i_u], val[j_u]) for j_u in range(i_u + 1, len(val))):
                    warnings.append(f"{path}: duplicate items violate uniqueItems=true")
                    break
        prefix_items = resolved.get("prefixItems") if isinstance(resolved.get("prefixItems"), list) else (
            resolved.get("items") if isinstance(resolved.get("items"), list) else None
        )
        if prefix_items is not None:
            for idx, item in enumerate(val):
                if idx < len(prefix_items):
                    _validate_exact_document_against_schema(item, prefix_items[idx], root_schema, f"{path}[{idx}]", warnings, depth + 1)
                else:
                    tail_s = resolved.get("items") if isinstance(resolved.get("prefixItems"), list) else resolved.get("additionalItems", True)
                    if tail_s is False:
                        warnings.append(f"{path}[{idx}]: additional array item beyond tuple schema length {len(prefix_items)}")
                    elif isinstance(tail_s, dict):
                        _validate_exact_document_against_schema(item, tail_s, root_schema, f"{path}[{idx}]", warnings, depth + 1)
        elif isinstance(resolved.get("items"), dict):
            item_s = resolved["items"]
            for idx, item in enumerate(val):
                _validate_exact_document_against_schema(item, item_s, root_schema, f"{path}[{idx}]", warnings, depth + 1)
        elif resolved.get("items") is False and len(val) > 0:
            warnings.append(f"{path}: non-empty array violates items=false")

        if isinstance(resolved.get("contains"), dict):
            matched_contains = 0
            for idx, item in enumerate(val):
                cw: list[str] = []
                _validate_exact_document_against_schema(item, resolved["contains"], root_schema, f"{path}[{idx}]", cw, depth + 1)
                if not cw:
                    matched_contains += 1
            if matched_contains == 0:
                warnings.append(f"{path}: array contains 0 items matching 'contains' schema")


def _schema_allows_null(sub_schema: Any, root_schema: dict[str, Any] | None = None) -> bool:
    """Strictly determine whether `None` (`null`) is valid against `sub_schema` (including `const: null` & `allOf`)."""
    if sub_schema is None or sub_schema is True:
        return True
    if sub_schema is False:
        return False
    if not isinstance(sub_schema, dict):
        return True
    trial_w: list[str] = []
    _validate_exact_document_against_schema(None, sub_schema, root_schema, "$", trial_w)
    return len(trial_w) == 0


def _select_active_union_branches(
    variants: list[Any],
    cur_val: Any,
    val_present: bool,
    root_schema: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    resolved_vars = [_resolve_local_ref(v, root_schema) for v in variants if isinstance(_resolve_local_ref(v, root_schema), dict)]
    if not resolved_vars:
        return []
    if not val_present:
        non_null = [v for v in resolved_vars if v.get("type") != "null" and v.get("const") is not None]
        return [non_null[0]] if len(non_null) == 1 else []

    exact_matches: list[dict[str, Any]] = []
    discriminator_matches: list[dict[str, Any]] = []
    for rv in resolved_vars:
        tw: list[str] = []
        _validate_exact_document_against_schema(cur_val, rv, root_schema, "$", tw)
        if not tw:
            exact_matches.append(rv)
        elif isinstance(cur_val, dict) and isinstance(rv.get("properties"), dict):
            # Check discriminator const/enum properties already populated on cur_val
            disc_seen = False
            disc_ok = True
            for pk, ps in rv["properties"].items():
                rps = _resolve_local_ref(ps, root_schema)
                if isinstance(rps, dict) and ("const" in rps or "enum" in rps) and pk in cur_val:
                    disc_seen = True
                    if "const" in rps and not json_values_equal(cur_val[pk], rps["const"]):
                        disc_ok = False
                        break
                    if isinstance(rps.get("enum"), list) and not json_enum_contains(rps["enum"], cur_val[pk]):
                        disc_ok = False
                        break
            if disc_seen and disc_ok:
                discriminator_matches.append(rv)

    if len(exact_matches) == 1:
        return exact_matches
    if len(discriminator_matches) == 1:
        return discriminator_matches
    if exact_matches:
        return [exact_matches[0]]
    non_null = [v for v in resolved_vars if v.get("type") != "null"]
    if len(non_null) == 1 and cur_val is not None:
        return non_null
    return []


def _collect_active_subschemas_for_node(
    schema: Any,
    root_schema: dict[str, Any] | None,
    cur_val: Any,
    val_present: bool,
    depth: int = 0,
) -> list[dict[str, Any]]:
    if depth > 24:
        return []
    resolved = _resolve_local_ref(schema, root_schema)
    if not isinstance(resolved, dict):
        return []
    active: list[dict[str, Any]] = [resolved]
    if isinstance(resolved.get("allOf"), list):
        for br in resolved["allOf"]:
            active.extend(_collect_active_subschemas_for_node(br, root_schema, cur_val, val_present, depth + 1))
    if "if" in resolved and resolved["if"] is not None and val_present:
        cw: list[str] = []
        _validate_exact_document_against_schema(cur_val, resolved["if"], root_schema, "$", cw)
        branch = resolved.get("then") if not cw else resolved.get("else")
        if isinstance(branch, dict):
            active.extend(_collect_active_subschemas_for_node(branch, root_schema, cur_val, val_present, depth + 1))
    for comb in ("oneOf", "anyOf"):
        if isinstance(resolved.get(comb), list) and resolved[comb]:
            chosen = _select_active_union_branches(resolved[comb], cur_val, val_present, root_schema)
            for ch in chosen:
                active.extend(_collect_active_subschemas_for_node(ch, root_schema, cur_val, val_present, depth + 1))
    return active


def _schema_at_pointer(
    root_schema: dict[str, Any] | None,
    pointer: str,
    doc: Any = None,
) -> dict[str, Any] | None:
    """Resolve effective schema(s) at RFC-6901 `pointer`, traversing `$ref`, compositions, conditionals & array items."""
    if not isinstance(root_schema, dict):
        return None
    try:
        parts = parse_rfc6901_pointer(pointer)
    except ValueError:
        return None

    cur_schemas = _collect_active_subschemas_for_node(root_schema, root_schema, doc, doc is not None)
    cur_val = doc
    cur_present = doc is not None

    for part in parts:
        next_val: Any = None
        next_present = False
        if cur_present:
            if isinstance(cur_val, dict) and part in cur_val:
                next_val = cur_val[part]
                next_present = True
            elif isinstance(cur_val, list) and part.isdigit() and 0 <= int(part) < len(cur_val):
                next_val = cur_val[int(part)]
                next_present = True

        child_candidates: list[dict[str, Any]] = []
        is_arr_idx = part.isdigit() and (len(part) == 1 or not part.startswith("0"))
        for sc in cur_schemas:
            if is_arr_idx:
                idx = int(part)
                p_items = sc.get("prefixItems") if isinstance(sc.get("prefixItems"), list) else (
                    sc.get("items") if isinstance(sc.get("items"), list) else None
                )
                if p_items is not None:
                    if idx < len(p_items):
                        child_candidates.extend(_collect_active_subschemas_for_node(p_items[idx], root_schema, next_val, next_present))
                    else:
                        tail_s = sc.get("items") if isinstance(sc.get("prefixItems"), list) else sc.get("additionalItems")
                        if isinstance(tail_s, dict):
                            child_candidates.extend(_collect_active_subschemas_for_node(tail_s, root_schema, next_val, next_present))
                elif isinstance(sc.get("items"), dict):
                    child_candidates.extend(_collect_active_subschemas_for_node(sc["items"], root_schema, next_val, next_present))
            props = sc.get("properties")
            if isinstance(props, dict) and part in props:
                child_candidates.extend(_collect_active_subschemas_for_node(props[part], root_schema, next_val, next_present))
            pat_props = sc.get("patternProperties")
            if isinstance(pat_props, dict):
                for pat_s, pat_sub in pat_props.items():
                    try:
                        if re.search(pat_s, part) is not None:
                            child_candidates.extend(_collect_active_subschemas_for_node(pat_sub, root_schema, next_val, next_present))
                    except re.error:
                        pass
            if not (isinstance(props, dict) and part in props) and isinstance(sc.get("additionalProperties"), dict):
                child_candidates.extend(
                    _collect_active_subschemas_for_node(sc["additionalProperties"], root_schema, next_val, next_present)
                )

        if not child_candidates:
            return None
        cur_schemas = child_candidates
        cur_val = next_val
        cur_present = next_present

    if len(cur_schemas) == 1:
        return cur_schemas[0]
    return {"allOf": cur_schemas}


def _enumerate_active_required_leaf_pointers(
    schema: Any,
    root_schema: dict[str, Any] | None,
    doc: Any = None,
    prefix_parts: list[str] | None = None,
    depth: int = 0,
) -> list[str]:
    """Enumerate required RFC-6901 leaf pointers across active compositions, conditionals, nested objects & arrays."""
    p_parts = list(prefix_parts or [])
    cur_ptr = format_rfc6901_pointer(p_parts)
    if depth > 20:
        return [cur_ptr] if cur_ptr else []

    val_present, cur_val = get_json_pointer(doc, cur_ptr) if doc is not None else (False, None)
    active_schemas = _collect_active_subschemas_for_node(schema, root_schema, cur_val, val_present)
    if not active_schemas:
        return [cur_ptr] if cur_ptr else []

    req_keys: list[str] = []
    merged_props: dict[str, list[Any]] = {}
    array_item_schemas: list[Any] = []
    prefix_item_schemas: list[list[Any]] = []

    for sc in active_schemas:
        if isinstance(sc.get("required"), list):
            for rk in sc["required"]:
                rk_s = str(rk)
                if rk_s not in req_keys:
                    req_keys.append(rk_s)
        if isinstance(sc.get("dependentRequired"), dict) and val_present and isinstance(cur_val, dict):
            for dk, dlist in sc["dependentRequired"].items():
                if dk in cur_val and isinstance(dlist, list):
                    for rk in dlist:
                        rk_s = str(rk)
                        if rk_s not in req_keys:
                            req_keys.append(rk_s)
        if isinstance(sc.get("properties"), dict):
            for pk, ps in sc["properties"].items():
                merged_props.setdefault(str(pk), []).append(ps)
        if isinstance(sc.get("prefixItems"), list):
            prefix_item_schemas.append(sc["prefixItems"])
        elif isinstance(sc.get("items"), list):
            prefix_item_schemas.append(sc["items"])
        elif isinstance(sc.get("items"), dict):
            array_item_schemas.append(sc["items"])

    out: list[str] = []
    if req_keys:
        for rk in req_keys:
            child_parts = p_parts + [rk]
            child_ptr = format_rfc6901_pointer(child_parts)
            sub_list = merged_props.get(rk, [])
            comb_sub: Any = sub_list[0] if len(sub_list) == 1 else ({"allOf": sub_list} if sub_list else None)
            if comb_sub is not None:
                nested = _enumerate_active_required_leaf_pointers(comb_sub, root_schema, doc, child_parts, depth + 1)
                for np in (nested or [child_ptr]):
                    if np not in out:
                        out.append(np)
            else:
                if child_ptr not in out:
                    out.append(child_ptr)

    # Also inspect populated optional objects or array elements so branch-specific required leaves inside arrays are checked!
    if val_present and isinstance(cur_val, dict):
        for pk, p_val in cur_val.items():
            if pk in req_keys:
                continue
            if pk in merged_props and isinstance(p_val, (dict, list)):
                sub_list = merged_props[pk]
                comb_sub = sub_list[0] if len(sub_list) == 1 else {"allOf": sub_list}
                sub_leaves = _enumerate_active_required_leaf_pointers(comb_sub, root_schema, doc, p_parts + [str(pk)], depth + 1)
                # Only add nested required leaves INSIDE an optional object/array (not the optional container itself)
                opt_ptr = format_rfc6901_pointer(p_parts + [str(pk)])
                for sl in sub_leaves:
                    if sl != opt_ptr and sl not in out:
                        out.append(sl)
    elif val_present and isinstance(cur_val, list):
        for idx in range(len(cur_val)):
            elem_parts = p_parts + [str(idx)]
            elem_ptr = format_rfc6901_pointer(elem_parts)
            elem_schemas: list[Any] = list(array_item_schemas)
            for p_arr in prefix_item_schemas:
                if idx < len(p_arr):
                    elem_schemas.append(p_arr[idx])
            if elem_schemas:
                comb_elem = elem_schemas[0] if len(elem_schemas) == 1 else {"allOf": elem_schemas}
                sub_leaves = _enumerate_active_required_leaf_pointers(comb_elem, root_schema, doc, elem_parts, depth + 1)
                for sl in sub_leaves:
                    if sl != elem_ptr and sl not in out:
                        out.append(sl)

    if out:
        return out
    return [cur_ptr] if cur_ptr else []


def inspect_case_contract(case_path: Path | None, explicit_case_id: str | None = None) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    parse_err: str | None = None
    case_file_present = bool(case_path and case_path.exists())
    if case_file_present and case_path and case_path.is_file():
        try:
            loaded = strict_loads_json(case_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                case_data = loaded
            else:
                parse_err = f"case.json root must be object, got {type(loaded).__name__}"
        except Exception as exc:
            parse_err = str(exc)

    has_harbor_case_id = ("case_id" in case_data) or ("id" in case_data)
    if "case_id" in case_data:
        case_id: Any = case_data["case_id"]
    elif "id" in case_data:
        case_id = case_data["id"]
    else:
        case_id = explicit_case_id if explicit_case_id is not None else "standalone-case"

    raw_contract = (
        case_data.get("output_contract")
        or case_data.get("output_schema")
        or case_data.get("result_schema")
        or case_data.get("json_schema")
    )
    contract_kind = "unspecified"
    required_keys: list[str] = []
    declared_fields: dict[str, Any] = {}
    initial_fields: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True
    json_schema_props: dict[str, Any] = {}
    compiled_schema: dict[str, Any] | None = None

    if isinstance(raw_contract, dict):
        if (
            raw_contract.get("type") == "object"
            or "properties" in raw_contract
            or "additionalProperties" in raw_contract
            or "allOf" in raw_contract
            or "anyOf" in raw_contract
            or "oneOf" in raw_contract
            or "if" in raw_contract
            or "$ref" in raw_contract
        ):
            contract_kind = "json_schema"
            compiled_schema = raw_contract
            root_resolved = _resolve_local_ref(raw_contract, raw_contract)
            active_roots = _collect_active_subschemas_for_node(root_resolved, raw_contract, None, False)
            merged_root_props: dict[str, Any] = {}
            merged_req: list[str] = []
            for ar in active_roots:
                if ar.get("additionalProperties") is False:
                    allows_extra = False
                if isinstance(ar.get("properties"), dict):
                    merged_root_props.update(ar["properties"])
                if isinstance(ar.get("required"), list):
                    for rk in ar["required"]:
                        if str(rk) not in merged_req:
                            merged_req.append(str(rk))
            json_schema_props = merged_root_props
            required_keys = merged_req
            for k, sub in merged_root_props.items():
                resolved_sub = _resolve_local_ref(sub, raw_contract)
                declared_fields[k] = resolved_sub
                if k == "status" and isinstance(resolved_sub, dict) and isinstance(resolved_sub.get("enum"), list):
                    status_enum = [str(x) for x in resolved_sub["enum"]]
            # ONLY materialize required top-level properties in initial_fields!
            for rk in required_keys:
                if rk in merged_root_props:
                    initial_fields[rk] = _default_for_schema(merged_root_props[rk], raw_contract)
                else:
                    initial_fields[rk] = None
        elif isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            synth_props: dict[str, Any] = {}
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fn = str(item["name"])
                    f_schema = {k: v for k, v in item.items() if k not in ("name", "required")}
                    synth_props[fn] = f_schema
                    declared_fields[fn] = f_schema
                    if item.get("required", True):
                        required_keys.append(fn)
                        initial_fields[fn] = _default_for_schema(f_schema)
                    if fn == "status" and isinstance(item.get("enum"), list):
                        status_enum = [str(x) for x in item["enum"]]
                elif isinstance(item, str):
                    synth_props[item] = {}
                    declared_fields[item] = {}
                    initial_fields[item] = None
                    required_keys.append(item)
            json_schema_props = synth_props
            if raw_contract.get("additionalProperties") is False:
                allows_extra = False
            compiled_schema = {
                "type": "object",
                "properties": synth_props,
                "required": list(required_keys),
                "additionalProperties": allows_extra,
            }
        else:
            contract_kind = "field_map"
            synth_props = {}
            for k, v in raw_contract.items():
                ks = str(k)
                if isinstance(v, dict):
                    synth_props[ks] = v
                    declared_fields[ks] = v
                    is_req = bool(v.get("required", True))
                    if is_req:
                        required_keys.append(ks)
                        initial_fields[ks] = _default_for_schema(v)
                    if ks == "status" and isinstance(v.get("enum"), list):
                        status_enum = [str(x) for x in v["enum"]]
                elif isinstance(v, str):
                    tl = v.lower()
                    is_opt = "optional" in tl
                    if "list" in tl or "array" in tl:
                        def_v: Any = []
                        synth_props[ks] = {"type": "array"}
                    elif "dict" in tl or "object" in tl or "map" in tl:
                        def_v = {}
                        synth_props[ks] = {"type": "object"}
                    elif "bool" in tl:
                        def_v = False
                        synth_props[ks] = {"type": "boolean"}
                    elif "int" in tl:
                        def_v = 0
                        synth_props[ks] = {"type": "integer"}
                    elif "num" in tl or "float" in tl:
                        def_v = 0
                        synth_props[ks] = {"type": "number"}
                    else:
                        def_v = ""
                        synth_props[ks] = {"type": "string"}
                    declared_fields[ks] = synth_props[ks]
                    if not is_opt:
                        required_keys.append(ks)
                        initial_fields[ks] = def_v
                else:
                    synth_props[ks] = {}
                    declared_fields[ks] = {}
                    required_keys.append(ks)
                    initial_fields[ks] = copy.deepcopy(v)
            json_schema_props = synth_props
            compiled_schema = {"type": "object", "properties": synth_props, "required": list(required_keys)}
    elif isinstance(raw_contract, list):
        contract_kind = "key_list"
        synth_props = {}
        for k in raw_contract:
            if isinstance(k, str):
                declared_fields[k] = {}
                initial_fields[k] = None
                required_keys.append(k)
                synth_props[k] = {}
        json_schema_props = synth_props
        compiled_schema = {"type": "object", "properties": synth_props, "required": list(required_keys)}
    elif isinstance(raw_contract, str) and raw_contract.strip():
        contract_kind = "prose"

    required_leaf_pointers: list[str] = []
    if compiled_schema is not None:
        required_leaf_pointers = _enumerate_active_required_leaf_pointers(compiled_schema, compiled_schema, None)
    else:
        required_leaf_pointers = [format_rfc6901_pointer([rk]) for rk in required_keys]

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
        "case_file_present": case_file_present,
        "has_harbor_case_id": has_harbor_case_id,
        "case_parse_error": parse_err,
        "case_id": case_id,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "compiled_schema": compiled_schema,
        "json_schema_props": json_schema_props,
        "declared_fields": declared_fields,
        "required_keys": required_keys,
        "required_leaf_pointers": required_leaf_pointers,
        "initial_fields": initial_fields,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "task_md": task_md,
    }


SUCCESS_STATUS_SYNONYMS = {"success", "completed", "ok", "done", "complete"}
PARTIAL_OR_NONSUCCESS_SYNONYMS = {
    "partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable", "cannot_determine", "failed", "error"
}


def can_write_key(key: str, spec: dict[str, Any]) -> bool:
    return (
        bool(spec.get("allows_extra_top_keys", True))
        or (key in spec.get("declared_fields", {}))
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
            if v.lower() not in SUCCESS_STATUS_SYNONYMS:
                return v
    return status_enum[0]


def _build_checkpoint_template(spec: dict[str, Any]) -> dict[str, Any]:
    """Build minimal valid checkpoint template containing ONLY required fields + allowed `case_id` & `status`."""
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    if can_write_key("case_id", spec):
        payload["case_id"] = copy.deepcopy(spec["case_id"])
    if "status" in spec["required_keys"] or "status" in spec.get("declared_fields", {}) or spec.get("allows_extra_top_keys", True):
        if can_write_key("status", spec):
            payload["status"] = choose_status("partial", spec.get("status_enum"))
    return payload


def _try_append_schema_safe_diagnostic(
    payload: dict[str, Any],
    list_key: str,
    obj_item: dict[str, Any],
    str_item: str,
    spec: dict[str, Any],
) -> bool:
    """Append diagnostic item to `payload[list_key]` ONLY if the resulting array validates with 0 schema warnings."""
    if not can_write_key(list_key, spec):
        return False
    root_schema = spec.get("compiled_schema")
    list_schema = _schema_at_pointer(root_schema, format_rfc6901_pointer([list_key]), payload) if root_schema else None
    cur_list = payload.get(list_key)
    was_absent = list_key not in payload
    base_arr = list(cur_list) if isinstance(cur_list, list) else []

    for candidate_item in (obj_item, str_item):
        trial_arr = base_arr + [candidate_item]
        if root_schema is not None and list_schema is not None:
            tw: list[str] = []
            _validate_exact_document_against_schema(trial_arr, list_schema, root_schema, f"$.{list_key}", tw)
            if tw:
                continue
        payload[list_key] = trial_arr
        if root_schema is not None:
            # Verify root schema doesn't forbid this property under active conditional branch
            rw_before: list[str] = []
            saved_payload = copy.deepcopy(payload)
            if was_absent:
                del saved_payload[list_key]
            else:
                saved_payload[list_key] = cur_list
            _validate_exact_document_against_schema(saved_payload, root_schema, root_schema, "$", rw_before)
            rw_after: list[str] = []
            _validate_exact_document_against_schema(payload, root_schema, root_schema, "$", rw_after)
            new_errs = [w for w in rw_after if w not in rw_before]
            if new_errs:
                if was_absent:
                    payload.pop(list_key, None)
                else:
                    payload[list_key] = cur_list
                continue
        return True
    return False


def init_checkpoint(
    spec: dict[str, Any],
    result_path: Path,
    note: str = "Initial partial contract checkpoint before data ingestion.",
    overwrite_existing: bool = True,
) -> dict[str, Any]:
    if not overwrite_existing and result_path.is_file():
        try:
            existing = strict_loads_json(result_path.read_text(encoding="utf-8-sig"))
            if isinstance(existing, dict) and (
                not can_write_key("case_id", spec) or json_values_equal(existing.get("case_id"), spec["case_id"])
            ):
                return existing
        except Exception:
            pass

    payload = _build_checkpoint_template(spec)
    if "change_records" in payload or spec.get("allows_extra_top_keys", True):
        _try_append_schema_safe_diagnostic(
            payload,
            "change_records",
            {"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note},
            f"[{utc_now_iso()}] init_checkpoint: {note}",
            spec,
        )
    atomic_write_json(result_path, payload)
    return payload


def _collect_supplied_pointers(base_ptr: str, val: Any) -> set[str]:
    """Collect normalized RFC-6901 JSON Pointers explicitly supplied by `val` (recursing into BOTH dicts & lists!)."""
    base_parts = parse_rfc6901_pointer(base_ptr)
    norm_base = format_rfc6901_pointer(base_parts)
    out: set[str] = set()
    if norm_base:
        out.add(norm_base)
    if isinstance(val, dict):
        for k, sub_v in val.items():
            child_ptr = format_rfc6901_pointer(base_parts + [str(k)])
            out.update(_collect_supplied_pointers(child_ptr, sub_v))
    elif isinstance(val, list):
        for idx, item in enumerate(val):
            child_ptr = format_rfc6901_pointer(base_parts + [str(idx)])
            out.update(_collect_supplied_pointers(child_ptr, item))
    return out


def _deep_merge_patch_dict(target: dict[str, Any], patch_obj: dict[str, Any]) -> None:
    for k, v in patch_obj.items():
        if isinstance(v, dict) and isinstance(target.get(k), dict):
            _deep_merge_patch_dict(target[k], v)
        else:
            target[k] = copy.deepcopy(v)


def set_json_pointer(
    doc: dict[str, Any],
    pointer: str,
    value: Any,
    root_schema: dict[str, Any] | None = None,
) -> set[str]:
    """Set value at strict RFC-6901 JSON Pointer (`""` = root object merge, `"/"` = empty key `""`)."""
    if pointer is None:
        raise ValueError("JSON Pointer cannot be None")
    parts = parse_rfc6901_pointer(pointer)
    if not parts:
        if not isinstance(value, dict):
            raise ValueError("Root JSON Pointer '' requires an object value")
        _deep_merge_patch_dict(doc, value)
        return _collect_supplied_pointers("", value)

    cur: Any = doc
    cur_parts: list[str] = []
    for idx_p, part in enumerate(parts[:-1]):
        next_part = parts[idx_p + 1]
        cur_parts.append(part)
        cur_ptr = format_rfc6901_pointer(cur_parts)
        if isinstance(cur, dict):
            if part not in cur or not isinstance(cur[part], (dict, list)):
                sub_s = _schema_at_pointer(root_schema, cur_ptr, doc)
                wants_list = (
                    (isinstance(sub_s, dict) and sub_s.get("type") == "array")
                    or (sub_s is None and next_part in ("0", "-"))
                )
                cur[part] = [] if wants_list else {}
            cur = cur[part]
        elif isinstance(cur, list):
            if not (part.isdigit() and (len(part) == 1 or not part.startswith("0"))):
                raise ValueError(f"Invalid non-integer array index '{part}' in JSON Pointer '{pointer}'")
            arr_i = int(part)
            if arr_i < 0 or arr_i >= len(cur):
                raise ValueError(f"Array index {arr_i} out of bounds (len={len(cur)}) in JSON Pointer '{pointer}'")
            cur = cur[arr_i]
        else:
            raise ValueError(f"Cannot traverse into scalar at '{cur_ptr}' for JSON Pointer '{pointer}'")

    last = parts[-1]
    if isinstance(cur, dict):
        if isinstance(value, dict) and isinstance(cur.get(last), dict):
            _deep_merge_patch_dict(cur[last], value)
        else:
            cur[last] = copy.deepcopy(value)
        return _collect_supplied_pointers(format_rfc6901_pointer(parts), value)
    if isinstance(cur, list):
        if last == "-":
            cur.append(copy.deepcopy(value))
            actual_ptr = format_rfc6901_pointer(cur_parts + [str(len(cur) - 1)])
            return _collect_supplied_pointers(actual_ptr, value)
        if not (last.isdigit() and (len(last) == 1 or not last.startswith("0"))):
            raise ValueError(f"Invalid non-integer array index '{last}' in JSON Pointer '{pointer}'")
        arr_i = int(last)
        if arr_i == len(cur):
            cur.append(copy.deepcopy(value))
        elif 0 <= arr_i < len(cur):
            cur[arr_i] = copy.deepcopy(value)
        else:
            raise ValueError(f"Array index {arr_i} out of bounds (len={len(cur)}) in JSON Pointer '{pointer}'")
        return _collect_supplied_pointers(format_rfc6901_pointer(parts), value)
    raise ValueError(f"Cannot assign property '{last}' on scalar in JSON Pointer '{pointer}'")


def _gentle_upstream_coerce(
    val: Any,
    schema: Any,
    root_schema: dict[str, Any] | None,
) -> Any:
    """Perform unambiguous scalar coercion (including `1.0 -> 1` for integer) without masking union ambiguity."""
    resolved = _resolve_local_ref(schema, root_schema)
    if not isinstance(resolved, dict):
        return val

    if any(isinstance(resolved.get(c), list) for c in ("oneOf", "anyOf")):
        variants = resolved.get("oneOf") or resolved.get("anyOf") or []
        non_null_v = [_resolve_local_ref(v, root_schema) for v in variants if isinstance(v, dict) and v.get("type") != "null"]
        if len(non_null_v) == 1 and val is not None:
            return _gentle_upstream_coerce(val, non_null_v[0], root_schema)
        return val

    expected = resolved.get("type")
    allowed_types = expected if isinstance(expected, list) else ([expected] if expected else [])

    if val is not None and "string" not in allowed_types:
        if "integer" in allowed_types and isinstance(val, str):
            s = val.strip()
            if s.lstrip("+-").isdigit() and not (len(s.lstrip("+-")) > 1 and s.lstrip("+-").startswith("0")):
                val = int(s)
            elif s in ("0", "+0", "-0"):
                val = 0
        elif "integer" in allowed_types and isinstance(val, float) and not isinstance(val, bool) and math.isfinite(val) and val.is_integer() and "number" not in allowed_types:
            val = int(val)
        elif "number" in allowed_types and isinstance(val, str):
            try:
                f_v = float(val.strip())
                if math.isfinite(f_v):
                    val = f_v
            except ValueError:
                pass
    elif val is not None and "string" in allowed_types and isinstance(val, (int, float)) and not isinstance(val, bool) and not any(
        t in allowed_types for t in ("integer", "number")
    ):
        if not isinstance(val, float) or math.isfinite(val):
            val = str(val)

    if isinstance(val, dict):
        props = resolved.get("properties") if isinstance(resolved.get("properties"), dict) else {}
        pat_props = resolved.get("patternProperties") if isinstance(resolved.get("patternProperties"), dict) else {}
        req = resolved.get("required") if isinstance(resolved.get("required"), list) else []
        out_d = dict(val)
        if resolved.get("additionalProperties") is False and props and not pat_props and not any(
            k in resolved for k in ("allOf", "anyOf", "oneOf", "if")
        ):
            allowed_nested = set(props.keys()) | {str(x) for x in req}
            for k in list(out_d.keys()):
                if k not in allowed_nested:
                    del out_d[k]
        for k in list(out_d.keys()):
            if k in props:
                out_d[k] = _gentle_upstream_coerce(out_d[k], props[k], root_schema)
            elif isinstance(resolved.get("additionalProperties"), dict):
                out_d[k] = _gentle_upstream_coerce(out_d[k], resolved["additionalProperties"], root_schema)
        return out_d

    if isinstance(val, list) and isinstance(resolved.get("items"), dict):
        item_s = resolved["items"]
        return [_gentle_upstream_coerce(item, item_s, root_schema) for item in val]

    return val


def _is_path_like_key(key_hint: str) -> bool:
    low = key_hint.lower()
    if any(low.endswith(suf) for suf in ("_count", "_rows", "_rate", "_status", "_id", "_name", "_type", "_mode", "_sha256", "_digest")):
        return False
    return any(
        tok in low
        for tok in ("_path", ".path", "/path", "_csv", "_tsv", "_file", "_json", "_jsonl", "_md", "_png", "_svg", "_pdf", "_xlsx", "artifact_path")
    )


def _check_referenced_output_artifacts(
    payload: dict[str, Any],
    out_dir: Path,
    root_schema: dict[str, Any] | None,
    required_ptr_set: set[str],
) -> list[str]:
    """Verify supplied path-valued output fields resolve to regular files inside `out_dir`."""
    missing: list[str] = []
    out_resolved = out_dir.resolve()

    def _is_regular_file_in_out(cand: Path) -> bool:
        try:
            if not cand.is_file():
                return False
            rp = cand.resolve()
            return out_resolved in rp.parents or rp.parent == out_resolved
        except OSError:
            return False

    def _walk(node: Any, ptr_parts: list[str]) -> None:
        cur_ptr = format_rfc6901_pointer(ptr_parts)
        key_hint = ".".join(ptr_parts)
        if node is None:
            return
        if isinstance(node, str):
            s = node.strip()
            looks_like_path_key = _is_path_like_key(key_hint)
            starts_in_output = s.startswith("/app/output/") or s == "/app/output"
            has_artifact_ext = s.lower().endswith(
                (".csv", ".tsv", ".json", ".jsonl", ".md", ".png", ".svg", ".pdf", ".xlsx", ".txt", ".html", ".sqlite", ".db")
            )
            if looks_like_path_key and not s:
                sub_s = _schema_at_pointer(root_schema, cur_ptr, payload)
                allows_empty_opt = (cur_ptr not in required_ptr_set) and isinstance(sub_s, dict) and sub_s.get("minLength", 0) == 0 and (
                    "enum" in sub_s and "" in (sub_s.get("enum") or [])
                )
                if not allows_empty_opt:
                    missing.append(f"{cur_ptr}: empty path on artifact field")
                return
            if s and (looks_like_path_key or (starts_in_output and has_artifact_ext)):
                p = Path(s)
                if _is_regular_file_in_out(p):
                    return
                if not p.is_absolute() and _is_regular_file_in_out(out_resolved / p):
                    return
                if s.startswith("/app/output/") and _is_regular_file_in_out(out_resolved / s[len("/app/output/") :]):
                    return
                missing.append(f"{cur_ptr}: referenced output artifact '{s}' is not a regular file under {out_resolved}")
        elif isinstance(node, dict):
            for k, v in node.items():
                if not ptr_parts and k in ("sources", "uncertainty", "change_records"):
                    continue
                _walk(v, ptr_parts + [str(k)])
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, ptr_parts + [str(idx)])

    _walk(payload, [])
    return missing


def _collect_edited_pointers_vs_template(cur_doc: Any, tmpl_doc: Any, prefix_parts: list[str] | None = None) -> set[str]:
    p_parts = list(prefix_parts or [])
    edited: set[str] = set()
    if isinstance(cur_doc, dict) and isinstance(tmpl_doc, dict):
        for k, cur_v in cur_doc.items():
            if not p_parts and k in ("case_id", "status", "change_records"):
                continue
            c_parts = p_parts + [str(k)]
            c_ptr = format_rfc6901_pointer(c_parts)
            if k not in tmpl_doc:
                edited.update(_collect_supplied_pointers(c_ptr, cur_v))
            elif isinstance(cur_v, dict) and isinstance(tmpl_doc.get(k), dict):
                sub_e = _collect_edited_pointers_vs_template(cur_v, tmpl_doc[k], c_parts)
                if sub_e:
                    edited.add(c_ptr)
                    edited.update(sub_e)
            elif not json_values_equal(cur_v, tmpl_doc[k]):
                edited.update(_collect_supplied_pointers(c_ptr, cur_v))
    elif not json_values_equal(cur_doc, tmpl_doc) and p_parts:
        edited.update(_collect_supplied_pointers(format_rfc6901_pointer(p_parts), cur_doc))
    return edited


def _load_scoped_evidence_counts(
    out_dir: Path,
    work_dir: Path | None,
    evidence_index_path: Path | None,
    warnings: list[str],
) -> tuple[dict[str, set[int]], dict[str, Any]]:
    """Collect valid global, table-scoped, and SQLite-query-scoped row counts from verified disk artifacts."""
    scope_counts: dict[str, set[int]] = {}
    ev_index: dict[str, Any] = {}

    cand_ev_idx = [p for p in (evidence_index_path, (work_dir / "evidence_index.json") if work_dir else None) if p and p.is_file()]
    for eip in cand_ev_idx[:1]:
        try:
            loaded_ei = strict_loads_json(eip.read_text(encoding="utf-8-sig"))
            if isinstance(loaded_ei, dict):
                ev_index = loaded_ei
                for sc_name, sc_obj in (loaded_ei.get("scopes") or {}).items():
                    if isinstance(sc_obj, dict):
                        for ck in ("published_output_rows", "analytical_detail_rows", "cleaned_detail_rows", "row_count", "raw_rows"):
                            cv = sc_obj.get(ck)
                            if isinstance(cv, int) and not isinstance(cv, bool):
                                scope_counts.setdefault(str(sc_name), set()).add(cv)
        except Exception as exc:
            warnings.append(f"evidence_index_parse_error ({eip.name}): {exc}")

    qr_path = out_dir / "quality_report.json"
    if qr_path.is_file():
        try:
            qr_doc = strict_loads_json(qr_path.read_text(encoding="utf-8-sig"))
            if not isinstance(qr_doc, dict) or not isinstance(qr_doc.get("row_accounting"), dict):
                warnings.append("quality_report_corrupt: missing 'row_accounting' object in quality_report.json")
            else:
                ra = qr_doc["row_accounting"]
                g_set: set[int] = set()
                for gk in ("published_output_rows", "analytical_detail_rows", "cleaned_detail_rows"):
                    gv = ra.get(gk)
                    if isinstance(gv, int) and not isinstance(gv, bool):
                        g_set.add(gv)
                if g_set:
                    scope_counts["global"] = g_set
                else:
                    warnings.append("quality_report_corrupt: no integer cleaned row count in quality_report.json")
        except Exception as exc:
            warnings.append(f"quality_report_parse_error: {exc}")

    tc_path = out_dir / "table_coverage.json"
    if tc_path.is_file():
        try:
            tc_doc = strict_loads_json(tc_path.read_text(encoding="utf-8-sig"))
            if isinstance(tc_doc, dict) and isinstance(tc_doc.get("tables"), list):
                for t_rec in tc_doc["tables"]:
                    if isinstance(t_rec, dict) and t_rec.get("table_id"):
                        tid = str(t_rec["table_id"])
                        t_set: set[int] = set()
                        for tk in ("published_output_rows", "analytical_detail_rows", "retained_rows", "ingested_rows", "matched_right_rows"):
                            tv = t_rec.get(tk)
                            if isinstance(tv, int) and not isinstance(tv, bool):
                                t_set.add(tv)
                        if t_set:
                            scope_counts.setdefault(f"table:{tid}", set()).update(t_set)
                            scope_counts.setdefault(tid, set()).update(t_set)
        except Exception as exc:
            warnings.append(f"table_coverage_parse_error: {exc}")

    for prov_p in sorted(out_dir.rglob("*.provenance.json")):
        try:
            pdoc = strict_loads_json(prov_p.read_text(encoding="utf-8-sig"))
            if isinstance(pdoc, dict) and pdoc.get("latest_query_succeeded") is True:
                rc = pdoc.get("row_count")
                if isinstance(rc, int) and not isinstance(rc, bool):
                    out_csv_name = Path(str(pdoc.get("output_csv") or prov_p.stem)).name
                    scope_counts.setdefault(f"sqlite_query:{out_csv_name}", set()).add(rc)
                    scope_counts.setdefault(out_csv_name, set()).add(rc)
        except Exception as exc:
            warnings.append(f"query_provenance_parse_error ({prov_p.name}): {exc}")

    return scope_counts, ev_index


def _crosscheck_scoped_row_counts(
    payload: Any,
    scope_counts: dict[str, set[int]],
    pointer_scopes: dict[str, str],
    ptr_parts: list[str],
    warnings: list[str],
) -> None:
    if not scope_counts:
        return
    if isinstance(payload, dict):
        # Infer sibling table/file scope hint if present inside nested descriptor object
        sibling_scope_hint: str | None = None
        for hk in ("scope", "table_id", "table", "dataset", "source_table", "name", "file", "path"):
            hv = payload.get(hk)
            if isinstance(hv, str) and hv.strip():
                hs = hv.strip()
                for cand_sc in (hs, f"table:{hs}", f"sqlite_query:{Path(hs).name}", Path(hs).name, Path(hs).stem):
                    if cand_sc in scope_counts:
                        sibling_scope_hint = cand_sc
                        break
            if sibling_scope_hint:
                break

        for k, v in payload.items():
            c_parts = ptr_parts + [str(k)]
            c_ptr = format_rfc6901_pointer(c_parts)
            if k in ("cleaned_row_count", "cleaned_detail_rows", "published_output_rows", "analytical_detail_rows") and v not in (None, ""):
                if not _is_json_integer_value(v):
                    warnings.append(f"{c_ptr}: expected integer row count, got {v!r} ({json_type_tag(v)})")
                    continue
                int_v = int(v)
                explicit_sc = pointer_scopes.get(c_ptr)
                if explicit_sc:
                    allowed = scope_counts.get(explicit_sc) or scope_counts.get(f"table:{explicit_sc}")
                    if not allowed:
                        warnings.append(f"{c_ptr}: declared evidence scope '{explicit_sc}' not found in verified artifacts")
                    elif int_v not in allowed:
                        warnings.append(f"{c_ptr}: count {int_v} contradicts scope '{explicit_sc}' verified counts {sorted(allowed)}")
                elif not ptr_parts:
                    # Top-level count checks global scope when global report exists
                    if "global" in scope_counts and int_v not in scope_counts["global"]:
                        warnings.append(f"{c_ptr}: top-level count {int_v} contradicts global quality_report counts {sorted(scope_counts['global'])}")
                elif sibling_scope_hint and sibling_scope_hint in scope_counts:
                    if int_v not in scope_counts[sibling_scope_hint]:
                        warnings.append(
                            f"{c_ptr}: nested count {int_v} contradicts sibling scope '{sibling_scope_hint}' verified counts {sorted(scope_counts[sibling_scope_hint])}"
                        )
                else:
                    all_valid_counts = {cnt for sset in scope_counts.values() for cnt in sset}
                    if all_valid_counts and int_v not in all_valid_counts:
                        warnings.append(f"{c_ptr}: nested count {int_v} does not match any verified table/query/global count {sorted(all_valid_counts)}")
            elif isinstance(v, (dict, list)):
                _crosscheck_scoped_row_counts(v, scope_counts, pointer_scopes, c_parts, warnings)
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            if isinstance(item, (dict, list)):
                _crosscheck_scoped_row_counts(item, scope_counts, pointer_scopes, ptr_parts + [str(idx)], warnings)


def _resolve_evidence_file_value(
    entry: dict[str, Any],
    out_dir: Path,
    work_dir: Path | None,
    ev_index: dict[str, Any],
) -> tuple[Any, str, str]:
    """Resolve `{evidence_file, evidence_pointer}` from verified disk artifact and return `(value, file_sha256, resolved_path)`."""
    raw_ef = str(entry.get("evidence_file") or "").strip()
    ev_ptr = str(entry.get("evidence_pointer") if entry.get("evidence_pointer") is not None else "")
    if not raw_ef:
        raise ValueError("evidence binding requires non-empty 'evidence_file'")

    ef_cand = Path(raw_ef)
    search_cands: list[Path] = []
    if ef_cand.is_absolute():
        search_cands.append(ef_cand)
        if raw_ef.startswith("/app/output/"):
            search_cands.append(out_dir / raw_ef[len("/app/output/") :])
        elif work_dir and raw_ef.startswith("/app/work/"):
            search_cands.append(work_dir / raw_ef[len("/app/work/") :])
    else:
        search_cands.append(out_dir / ef_cand)
        if work_dir:
            search_cands.append(work_dir / ef_cand)

    found_p = next((p for p in search_cands if p.is_file()), None)
    if found_p is None:
        raise FileNotFoundError(f"Evidence file '{raw_ef}' not found under output/work directories")

    # Never bind from a failed SQLite query when `.error.json` exists or `.provenance.json` is absent/failed!
    if found_p.suffix.lower() in {".csv", ".tsv"} and found_p.with_suffix(".error.json").is_file():
        raise ValueError(f"Cannot bind stale SQLite CSV '{found_p.name}': latest query failed ({found_p.with_suffix('.error.json').name} present)")

    actual_sha = _sha256_file(found_p)
    indexed_arts = ev_index.get("artifacts") if isinstance(ev_index.get("artifacts"), dict) else {}
    idx_rec = indexed_arts.get(found_p.name) or indexed_arts.get(raw_ef)
    if isinstance(idx_rec, dict) and idx_rec.get("sha256") and idx_rec["sha256"] != actual_sha:
        raise ValueError(
            f"Evidence file '{found_p.name}' SHA-256 ({actual_sha[:12]}...) mismatches evidence_index ({str(idx_rec['sha256'])[:12]}...)"
        )

    if found_p.suffix.lower() == ".json":
        ev_doc = strict_loads_json(found_p.read_text(encoding="utf-8-sig"))
        ok, val = get_json_pointer(ev_doc, ev_ptr)
        if not ok:
            raise KeyError(f"Pointer '{ev_ptr}' not found in evidence file '{found_p.name}'")
        return val, actual_sha, str(found_p.resolve())

    if ev_ptr in ("", "/path", "/artifact_path"):
        return str(found_p), actual_sha, str(found_p.resolve())
    if ev_ptr == "/sha256":
        return actual_sha, actual_sha, str(found_p.resolve())
    raise ValueError(f"Unsupported evidence_pointer '{ev_ptr}' for non-JSON evidence file '{found_p.name}'")


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    provenance_path: Path | None = None,
    evidence_index_path: Path | None = None,
    requested_status: str | None = None,
    allow_uncontracted: bool = False,
) -> dict[str, Any]:
    """Bind evidence & patches by pointer and scope, validate final serialized bytes post-status, and save."""
    spec = inspect_case_contract(case_path)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir: Path | None = None
    if patch_path and patch_path.parent.resolve() != out_dir.resolve() and patch_path.parent.is_dir():
        work_dir = patch_path.parent
    elif evidence_index_path and evidence_index_path.parent.resolve() != out_dir.resolve() and evidence_index_path.parent.is_dir():
        work_dir = evidence_index_path.parent

    root_schema = spec.get("compiled_schema")
    ckpt_template = _build_checkpoint_template(spec)

    schema_warnings: list[str] = []
    evidence_binding_errors: list[str] = []
    contract_conflicts: list[str] = []

    if spec.get("case_file_present") and spec.get("case_parse_error"):
        schema_warnings.append(f"case_contract_parse_error: {spec['case_parse_error']}")

    contract_recognized = spec["contract_kind"] not in ("unspecified", "prose") or allow_uncontracted
    if not contract_recognized:
        evidence_binding_errors.append(
            f"unrecognized_or_missing_output_contract: contract_kind='{spec['contract_kind']}' (case_file_present={spec['case_file_present']})"
        )

    scope_counts, ev_index = _load_scoped_evidence_counts(out_dir, work_dir, evidence_index_path, schema_warnings)
    sidecar_state_path = (work_dir / ".contract_guard_state.json") if work_dir else None
    sidecar_diag_path = (work_dir / "contract_diagnostics.json") if work_dir else None

    if result_path.is_file():
        try:
            loaded = strict_loads_json(result_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                payload = loaded
            else:
                payload = init_checkpoint(spec, result_path)
        except Exception as exc:
            schema_warnings.append(f"existing_result_parse_error: {exc}")
            payload = init_checkpoint(spec, result_path)
    else:
        payload = init_checkpoint(spec, result_path)

    # Ensure ONLY required top-level fields exist (never materialize optional properties!)
    for rk, default_v in spec["initial_fields"].items():
        if rk not in payload:
            payload[rk] = copy.deepcopy(default_v)

    # Restore prior bindings ONLY when case_id, current value_digest in result.json, AND evidence_digest still match!
    verified_bindings: dict[str, dict[str, Any]] = {}
    pointer_scopes: dict[str, str] = {}
    explicitly_supplied_this_or_prior: set[str] = set()

    if sidecar_state_path and sidecar_state_path.is_file():
        try:
            st_doc = strict_loads_json(sidecar_state_path.read_text(encoding="utf-8-sig"))
            if isinstance(st_doc, dict) and json_values_equal(st_doc.get("case_id"), spec["case_id"]):
                raw_b = st_doc.get("bindings")
                if isinstance(raw_b, dict):
                    for b_ptr, b_meta in raw_b.items():
                        if not isinstance(b_meta, dict):
                            continue
                        ok_cur, cur_v = get_json_pointer(payload, b_ptr)
                        if not ok_cur:
                            continue
                        if canonical_value_digest(cur_v) != b_meta.get("value_digest"):
                            # Value changed or reverted to checkpoint 0 outside contract_guard -> invalidate!
                            continue
                        ev_f = b_meta.get("evidence_resolved_path")
                        ev_d = b_meta.get("evidence_digest")
                        if ev_f and ev_d:
                            ef_p = Path(str(ev_f))
                            if not ef_p.is_file() or _sha256_file(ef_p) != ev_d:
                                continue
                        verified_bindings[b_ptr] = dict(b_meta)
                        explicitly_supplied_this_or_prior.add(b_ptr)
                        if b_meta.get("scope"):
                            pointer_scopes[b_ptr] = str(b_meta["scope"])
        except Exception:
            pass

    # Pointers whose current value genuinely differs from the initial checkpoint template also count as edited
    for diff_ptr in _collect_edited_pointers_vs_template(payload, ckpt_template):
        ok_d, d_val = get_json_pointer(payload, diff_ptr)
        if ok_d and diff_ptr not in verified_bindings:
            verified_bindings[diff_ptr] = {"value_digest": canonical_value_digest(d_val), "source": "direct_result_edit"}
            explicitly_supplied_this_or_prior.add(diff_ptr)

    patch_requested_status: str | None = requested_status

    # Apply agent_patch.json transactionally (supporting BOTH literal values and `{evidence_file, evidence_pointer, scope}`!)
    if patch_path and patch_path.is_file():
        try:
            pdata = strict_loads_json(patch_path.read_text(encoding="utf-8-sig"))
            if isinstance(pdata, dict):
                trial_payload = copy.deepcopy(payload)
                trial_bindings = copy.deepcopy(verified_bindings)
                trial_scopes = dict(pointer_scopes)
                trial_supplied = set(explicitly_supplied_this_or_prior)

                # 1. Apply top-level contract keys first (allowing combined use with `patches` & `bindings`!)
                for k, v in pdata.items():
                    if k in ("case_id", "_note", "status", "patches", "bindings"):
                        continue
                    c_ptr = format_rfc6901_pointer([str(k)])
                    if isinstance(v, dict) and isinstance(trial_payload.get(k), dict):
                        _deep_merge_patch_dict(trial_payload[k], v)
                    else:
                        trial_payload[k] = copy.deepcopy(v)
                    for ap in _collect_supplied_pointers(c_ptr, v):
                        ok_ap, ap_v = get_json_pointer(trial_payload, ap)
                        if ok_ap:
                            trial_bindings[ap] = {
                                "value_digest": canonical_value_digest(ap_v),
                                "evidence_digest": None,
                                "evidence_resolved_path": None,
                                "scope": None,
                                "source": "top_level_patch",
                            }
                            trial_supplied.add(ap)

                # 2. Apply `patches` and `bindings` pointer entries sequentially
                for list_key in ("patches", "bindings"):
                    entries_list = pdata.get(list_key)
                    if not isinstance(entries_list, list):
                        continue
                    for idx_e, entry in enumerate(entries_list):
                        if not isinstance(entry, dict) or "path" not in entry or entry["path"] is None:
                            raise ValueError(f"{list_key}[{idx_e}] must be an object with 'path'")
                        raw_ptr = str(entry["path"])
                        norm_ptr = normalize_pointer_str(raw_ptr)
                        if norm_ptr == "/case_id":
                            continue

                        ev_sha: str | None = None
                        ev_res_path: str | None = None
                        if entry.get("evidence_file"):
                            bound_val, ev_sha, ev_res_path = _resolve_evidence_file_value(entry, out_dir, work_dir, ev_index)
                        elif "value" in entry:
                            bound_val = entry["value"]
                        else:
                            raise ValueError(f"{list_key}[{idx_e}] ('{raw_ptr}') must provide either 'value' or 'evidence_file'")

                        added_ptrs = set_json_pointer(trial_payload, raw_ptr, bound_val, root_schema=root_schema)
                        sc_tag = str(entry["scope"]).strip() if entry.get("scope") else None
                        if sc_tag and norm_ptr:
                            trial_scopes[norm_ptr] = sc_tag
                        for ap in added_ptrs:
                            ok_ap, ap_v = get_json_pointer(trial_payload, ap)
                            if ok_ap:
                                trial_bindings[ap] = {
                                    "value_digest": canonical_value_digest(ap_v),
                                    "evidence_digest": ev_sha,
                                    "evidence_resolved_path": ev_res_path,
                                    "scope": sc_tag if ap == norm_ptr else trial_scopes.get(ap),
                                    "source": "evidence_binding" if ev_sha else "literal_patch",
                                }
                                trial_supplied.add(ap)
                        if norm_ptr == "/status":
                            patch_requested_status = str(bound_val)

                if "status" in pdata:
                    patch_requested_status = str(pdata["status"])
                    if can_write_key("status", spec):
                        trial_payload["status"] = choose_status(str(pdata["status"]), spec.get("status_enum"))
                        trial_supplied.add("/status")

                payload = trial_payload
                verified_bindings = trial_bindings
                pointer_scopes = trial_scopes
                explicitly_supplied_this_or_prior = trial_supplied
            else:
                evidence_binding_errors.append(f"patch_error: patch root must be object, got {type(pdata).__name__}")
        except Exception as exc:
            evidence_binding_errors.append(f"patch_error: failed to parse or apply {patch_path.name}: {exc}")

    if requested_status and can_write_key("status", spec):
        payload["status"] = choose_status(requested_status, spec.get("status_enum"))

    # Enrich `sources` from provenance ONLY when `/sources` was NOT explicitly supplied (preserving explicit `[]`!)
    if (
        provenance_path
        and provenance_path.is_file()
        and can_write_key("sources", spec)
        and ("/sources" not in explicitly_supplied_this_or_prior)
    ):
        cur_sources = payload.get("sources")
        if cur_sources is None or (isinstance(cur_sources, list) and len(cur_sources) == 0):
            try:
                prov = strict_loads_json(provenance_path.read_text(encoding="utf-8-sig"))
                raw_inputs = prov.get("inputs", []) if isinstance(prov, dict) else []
                for inp in raw_inputs:
                    if not isinstance(inp, dict) or inp.get("role") == "harbor_case_contract":
                        continue
                    _try_append_schema_safe_diagnostic(
                        payload,
                        "sources",
                        {
                            "name": inp.get("name"),
                            "path": inp.get("path"),
                            "sha256": inp.get("sha256"),
                            "encoding": inp.get("encoding"),
                        },
                        str(inp.get("path") or inp.get("name") or ""),
                        spec,
                    )
                if isinstance(payload.get("sources"), list) and len(payload["sources"]) > 0:
                    verified_bindings["/sources"] = {
                        "value_digest": canonical_value_digest(payload["sources"]),
                        "evidence_digest": _sha256_file(provenance_path),
                        "evidence_resolved_path": str(provenance_path.resolve()),
                        "scope": "global",
                        "source": "provenance_auto_enrichment",
                    }
                    explicitly_supplied_this_or_prior.add("/sources")
            except Exception as exc:
                schema_warnings.append(f"provenance_parse_error: {exc}")

    # Check closed-schema vs Harbor `case_id` unsatisfiable conflict explicitly!
    if not spec["allows_extra_top_keys"]:
        allowed_top = set(spec.get("declared_fields", {}).keys()) | set(spec["required_keys"])
        if spec.get("has_harbor_case_id") and "case_id" not in allowed_top:
            contract_conflicts.append(
                "unsatisfiable_contract_conflict: Harbor case defines 'case_id', but closed output_contract "
                "(additionalProperties=false) omits 'case_id' from root properties."
            )
        for k in list(payload.keys()):
            if k not in allowed_top:
                del payload[k]

    if root_schema is not None:
        coerced_root = _gentle_upstream_coerce(payload, root_schema, root_schema)
        if isinstance(coerced_root, dict):
            payload = coerced_root
            # Refresh binding digests after gentle type coercion (e.g. `1.0 -> 1` or `"42" -> 42`)
            for b_ptr in list(verified_bindings.keys()):
                ok_b, b_val = get_json_pointer(payload, b_ptr)
                if ok_b:
                    verified_bindings[b_ptr]["value_digest"] = canonical_value_digest(b_val)

    if can_write_key("case_id", spec):
        payload["case_id"] = copy.deepcopy(spec["case_id"])

    # Scoped row-count crosscheck against verified artifacts
    _crosscheck_scoped_row_counts(payload, scope_counts, pointer_scopes, [], schema_warnings)

    def _compute_unresolved_for_doc(doc_obj: dict[str, Any]) -> tuple[list[str], list[str]]:
        active_req_ptrs = (
            _enumerate_active_required_leaf_pointers(root_schema, root_schema, doc_obj)
            if root_schema is not None
            else list(spec["required_leaf_pointers"])
        )
        system_managed_ptrs = {"/case_id", "/status"}
        unres: list[str] = []
        for req_ptr in active_req_ptrs:
            if req_ptr in system_managed_ptrs:
                continue
            present, cur_v = get_json_pointer(doc_obj, req_ptr)
            label = _format_req_field_label(req_ptr)
            if not present:
                unres.append(label)
                continue
            sub_s = _schema_at_pointer(root_schema, req_ptr, doc_obj)
            has_fixed_const = isinstance(sub_s, dict) and ("const" in sub_s)
            ptr_was_supplied = (
                has_fixed_const
                or (req_ptr in explicitly_supplied_this_or_prior)
                or any(p.startswith(req_ptr + "/") for p in explicitly_supplied_this_or_prior)
            )
            if not ptr_was_supplied:
                unres.append(label)
                continue
            if cur_v is None and not _schema_allows_null(sub_s, root_schema):
                unres.append(label)
            elif cur_v == "" and _is_path_like_key(req_ptr):
                unres.append(label)
        return active_req_ptrs, unres

    active_required_pointers, unresolved = _compute_unresolved_for_doc(payload)
    missing_artifacts = _check_referenced_output_artifacts(payload, out_dir, root_schema, set(active_required_pointers))

    pre_schema_warnings: list[str] = []
    if root_schema is not None:
        _validate_exact_document_against_schema(payload, root_schema, root_schema, "$", pre_schema_warnings)
    all_pre_warnings = list(dict.fromkeys(schema_warnings + pre_schema_warnings))

    requested_is_partial = bool(
        patch_requested_status and patch_requested_status.strip().lower() not in SUCCESS_STATUS_SYNONYMS
    )
    has_blocking_issues = bool(
        unresolved or missing_artifacts or evidence_binding_errors or all_pre_warnings or contract_conflicts or not contract_recognized
    )

    # Finalize status BEFORE final byte serialization & validation
    if can_write_key("status", spec) and ("status" in payload or requested_is_partial or has_blocking_issues):
        if has_blocking_issues or requested_is_partial:
            desired_st = patch_requested_status if requested_is_partial and patch_requested_status else "partial"
            chosen_non_succ = choose_status(desired_st, spec.get("status_enum"))
            payload["status"] = chosen_non_succ
            if has_blocking_issues and str(chosen_non_succ).lower() in SUCCESS_STATUS_SYNONYMS:
                contract_conflicts.append(
                    f"$.status: contract status enum {spec.get('status_enum')} lacks a non-success/partial option for incomplete deliverable"
                )
        elif not patch_requested_status and str(payload.get("status", "")).lower() in PARTIAL_OR_NONSUCCESS_SYNONYMS:
            # Auto-promote checkpoint 'partial' -> 'success' ONLY when 100% of required leaves & schema checks pass!
            payload["status"] = choose_status("success", spec.get("status_enum"))

    # Re-evaluate active required leaves AFTER status decision (status-conditional `if/then/else` may change required set!)
    active_required_pointers, unresolved = _compute_unresolved_for_doc(payload)
    missing_artifacts = _check_referenced_output_artifacts(payload, out_dir, root_schema, set(active_required_pointers))

    # Idempotently clean old contract_guard inline notes, then insert ONLY if 100% schema-safe; always write work sidecar
    if isinstance(payload.get("uncertainty"), list):
        payload["uncertainty"] = [
            u for u in payload["uncertainty"]
            if not (
                (isinstance(u, dict) and u.get("issue_type") == "validation_or_deliverable_incomplete")
                or (isinstance(u, str) and u.startswith("[contract_guard]"))
            )
        ]
    if isinstance(payload.get("change_records"), list):
        payload["change_records"] = [
            c for c in payload["change_records"]
            if not (
                (isinstance(c, dict) and c.get("stage") == "finalize")
                or (isinstance(c, str) and "] finalize: Finalized result.json" in c)
            )
        ]

    if unresolved or missing_artifacts or evidence_binding_errors or all_pre_warnings or contract_conflicts:
        note_msg = (
            f"[contract_guard] unresolved={unresolved}; missing_artifacts={missing_artifacts}; "
            f"binding_errors={evidence_binding_errors}; schema_warnings={all_pre_warnings}; conflicts={contract_conflicts}"
        )
        if "uncertainty" in payload:
            _try_append_schema_safe_diagnostic(
                payload,
                "uncertainty",
                {
                    "issue_type": "validation_or_deliverable_incomplete",
                    "unresolved_fields": unresolved,
                    "missing_artifacts": missing_artifacts,
                    "evidence_binding_errors": evidence_binding_errors,
                    "schema_warnings": all_pre_warnings,
                    "contract_conflicts": contract_conflicts,
                    "detail": note_msg,
                },
                note_msg,
                spec,
            )

    if "change_records" in payload:
        fin_msg = f"Finalized result.json (contract={spec['contract_kind']}, unresolved={unresolved})."
        _try_append_schema_safe_diagnostic(
            payload,
            "change_records",
            {"timestamp": utc_now_iso(), "stage": "finalize", "detail": fin_msg},
            f"[{utc_now_iso()}] finalize: {fin_msg}",
            spec,
        )

    # Serialize the EXACT final JSON bytes, re-parse strictly, and validate the exact serialized document!
    final_serialized_bytes = serialize_strict_json(payload)
    final_parsed_doc = strict_loads_json(final_serialized_bytes)

    final_schema_warnings: list[str] = list(schema_warnings)
    if root_schema is not None:
        post_w: list[str] = []
        _validate_exact_document_against_schema(final_parsed_doc, root_schema, root_schema, "$", post_w)
        for pw in post_w:
            if pw not in final_schema_warnings:
                final_schema_warnings.append(pw)

    # Persist exact final bytes atomically to result.json
    result_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_res = tempfile.mkstemp(prefix=".tmp_res_", suffix=".json", dir=str(result_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(final_serialized_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_res, result_path)
    except Exception:
        if os.path.exists(tmp_res):
            try:
                os.unlink(tmp_res)
            except OSError:
                pass
        raise

    if sidecar_state_path is not None:
        try:
            clean_saved_bindings: dict[str, Any] = {}
            for ptr_k, meta_v in verified_bindings.items():
                ok_f, fv = get_json_pointer(final_parsed_doc, ptr_k)
                if ok_f:
                    rec_b = dict(meta_v)
                    rec_b["value_digest"] = canonical_value_digest(fv)
                    clean_saved_bindings[ptr_k] = rec_b
            atomic_write_json(
                sidecar_state_path,
                {"case_id": spec["case_id"], "bindings": clean_saved_bindings},
            )
        except Exception:
            pass

    pub_status = final_parsed_doc.get("status")
    is_partial_status = bool(
        requested_is_partial
        or (pub_status is not None and str(pub_status).strip().lower() not in SUCCESS_STATUS_SYNONYMS)
    )
    schema_valid = len(final_schema_warnings) == 0
    evidence_complete = (
        contract_recognized
        and len(unresolved) == 0
        and len(missing_artifacts) == 0
        and len(evidence_binding_errors) == 0
    )
    task_complete = bool(schema_valid and evidence_complete and (len(contract_conflicts) == 0) and (not is_partial_status))

    diag_report = {
        "status": "finalized",
        "schema_valid": schema_valid,
        "evidence_complete": evidence_complete,
        "contract_recognized": contract_recognized,
        "is_partial_status": is_partial_status,
        "task_complete": task_complete,
        "partial_saved": not task_complete,
        "published_status_field": pub_status,
        "result_path": str(result_path),
        "result_sha256": _sha256_bytes(final_serialized_bytes.encode("utf-8")),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "required_leaf_pointers": active_required_pointers,
        "unresolved_required_fields": unresolved,
        "missing_referenced_artifacts": missing_artifacts,
        "evidence_binding_errors": evidence_binding_errors,
        "contract_conflicts": contract_conflicts,
        "schema_warnings": final_schema_warnings,
    }
    if sidecar_diag_path is not None:
        try:
            atomic_write_json(sidecar_diag_path, diag_report)
        except Exception:
            pass
    return diag_report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard for sci-data-cleaning-auditor (v3.0)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init")
    p1.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p1.add_argument("--result", type=Path, required=True)

    p2 = sub.add_parser("finalize")
    p2.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p2.add_argument("--result", type=Path, required=True)
    p2.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p2.add_argument("--output-root", type=Path, required=False, default=None)
    p2.add_argument("--provenance", type=Path, required=False, default=None)
    p2.add_argument("--evidence", type=Path, required=False, default=None)
    p2.add_argument("--evidence-index", type=Path, required=False, default=None)
    p2.add_argument("--status", type=str, required=False, default=None)
    p2.add_argument("--allow-uncontracted", action="store_true")
    p2.add_argument(
        "--strict",
        action="store_true",
        help="Exit nonzero (after saving result.json) unless schema_valid, evidence_complete, zero conflicts, and non-partial status",
    )

    p3 = sub.add_parser("inspect")
    p3.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))

    args = ap.parse_args(argv)
    if args.cmd == "init":
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, args.result)
        print(json.dumps({"status": "initialized", "case_id": spec["case_id"]}, ensure_ascii=False))
        return 0
    if args.cmd == "finalize":
        res = finalize_result(
            args.case,
            args.result,
            args.patch_if_present,
            args.output_root,
            args.provenance or args.evidence,
            evidence_index_path=args.evidence_index,
            requested_status=args.status,
            allow_uncontracted=args.allow_uncontracted,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if args.strict and not res["task_complete"]:
            return 1
        return 0
    if args.cmd == "inspect":
        spec = inspect_case_contract(args.case)
        resources = load_resources_manifest([args.case.parent] if args.case else None)
        out = {
            "case_id": spec["case_id"],
            "case_parse_error": spec["case_parse_error"],
            "contract_kind": spec["contract_kind"],
            "required_keys": spec["required_keys"],
            "required_leaf_pointers": spec["required_leaf_pointers"],
            "allows_extra_top_keys": spec["allows_extra_top_keys"],
            "status_enum": spec["status_enum"],
            "resources_manifest_present": resources["present"],
            "resolved_resource_paths": resources["resolved_paths"],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
