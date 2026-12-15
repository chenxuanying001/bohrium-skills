#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Evidence-Backed Pointer Ownership & Unified Completion Gate (v5.0).

v5.0 upgrades from Round-2 (v3) forensic audit:
1. Evidence-backed JSON Pointer ownership (`contract_constant`, `computed`, `authored`) persisted in
   `/app/work/generation_state.json`: `_default_for_schema` skeleton placeholders (`0`, `false`, `""`,
   `[]`, nested empty objects) are NEVER treated as resolved unless explicitly populated with provenance,
   while genuine measured `0`, `false`, and empty anomaly lists with `computed`/`authored` ownership pass.
2. Recursive schema-aware projection (`project_value_to_schema`) & leaf-granular nested patching:
   projects rich deliverables (e.g. `figures` items) onto closed nested item schemas (`{format, path}`),
   merges nested dict patches at leaf granularity without exempting unpatched sibling fields, rejects
   malformed/empty/unauthorized patches without overwriting the last usable checkpoint, and respects
   `maxItems` bounds on `change_records`, `sources`, and `uncertainty`.
3. Path-semantic artifact containment (`Path.relative_to`): prevents sibling-prefix confusion
   (`/app/output` vs `/app/output-old`), verifies bare relative filenames (`"missing.png"`) and object
   path fields inside `output_root`, and checks deliverable digests and figure audit status.
4. Single shared completion gate (`evaluate_case_completion`) across `viz_toolkit.py run` and
   `contract_guard.py finalize`, with bug-free `jsonschema` error sorting (`[str(x) for x in path]`)
   and no silent exception swallowing.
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
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_EXTS = {".db", ".sqlite", ".sqlite3", ".db3", ".s3db"}
TABULAR_EXTS = {".csv", ".tsv", ".parquet", ".jsonl"}
DOC_EXTS = {".md", ".txt", ".yaml", ".yml", ".sql"}
SUCCESS_WORDS = {"success", "completed", "ok", "done", "complete", "passed"}
NON_SUCCESS_PREFS = ("partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable", "failed", "error")
ARTIFACT_CHECK_EXTS = {".pdf", ".svg", ".png", ".py", ".md", ".csv", ".tsv", ".json"}
INPUT_PROVENANCE_KEYS = {
    "sources", "source_provenance", "provenance", "companion_snapshot_verification",
    "dataset_source", "source_path", "snapshot_path", "snapshot_hint", "sql_jobs",
    "primary_data_source", "data_source_path", "manifest_path", "case_path", "dictionary_path",
}
PATH_SEMANTIC_KEYS = {
    "path", "rel_path", "file", "filename", "filepath", "uri", "figure", "figures",
    "figure_paths", "plot_paths", "charts", "chart_files", "artifacts", "deliverables",
    "reproducible_code_path", "script_path", "code_path", "cleaned_data_csv",
    "pdf", "svg", "png", "caption_markdown", "reproduce_script", "manifest",
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sanitize_for_strict_json(obj: Any) -> Any:
    """Convert NumPy scalars/containers and sanitize NaN/Infinity to None for strict RFC 8259 JSON."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): sanitize_for_strict_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [sanitize_for_strict_json(v) for v in obj]
    if hasattr(obj, "item") and callable(getattr(obj, "item")):
        try:
            return sanitize_for_strict_json(obj.item())
        except Exception:
            pass
    if hasattr(obj, "tolist") and callable(getattr(obj, "tolist")):
        try:
            return sanitize_for_strict_json(obj.tolist())
        except Exception:
            pass
    return str(obj)


def sha256_file(path: Path, max_bytes: int | None = None) -> str:
    h = hashlib.sha256()
    read_total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            if max_bytes is not None and read_total + len(chunk) > max_bytes:
                chunk = chunk[: max_bytes - read_total]
                h.update(chunk)
                break
            h.update(chunk)
            read_total += len(chunk)
    return h.hexdigest()


def sha256_json(obj: Any) -> str:
    clean = sanitize_for_strict_json(obj)
    raw = json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def is_sqlite_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_size < 100:
            return False
        with path.open("rb") as fh:
            return fh.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def connect_sqlite_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite strictly in read-only mode via RFC-escaped file URI."""
    uri = db_path.resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5.0)


def serialize_strict_json(payload: Any) -> str:
    clean_payload = sanitize_for_strict_json(payload)
    serialized = json.dumps(clean_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    json.loads(serialized)
    return serialized


def atomic_write_json(target_path: Path, payload: Any) -> None:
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


def escape_json_pointer_token(token: str) -> str:
    return str(token).replace("~", "~0").replace("/", "~1")


def unescape_json_pointer_token(token: str) -> str:
    return str(token).replace("~1", "/").replace("~0", "~")


def join_pointer(parent: str, token: str | int) -> str:
    esc = escape_json_pointer_token(str(token))
    if not parent or parent == "/":
        return f"/{esc}"
    return f"{parent.rstrip('/')}/{esc}"


def schema_validator_backend() -> str:
    try:
        import jsonschema  # type: ignore  # noqa: F401

        return "jsonschema"
    except ImportError:
        return "builtin_recursive"


def _parse_simple_yaml_paths(raw_text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for line in raw_text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("- "):
            if cur:
                items.append(cur)
                cur = {}
            s = s[2:].strip()
        m = re.match(r"^(name|path|kind)\s*:\s*(.+)$", s)
        if m:
            cur[m.group(1)] = m.group(2).strip().strip("'\"")
    if cur:
        items.append(cur)
    return items


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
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
            parse_warning: str | None = None
            try:
                import yaml  # type: ignore

                data = yaml.safe_load(raw)
            except Exception as exc:
                parse_warning = f"YAML parser fallback used: {exc}"
                data = {"resources": _parse_simple_yaml_paths(raw), "raw_text": raw}
            resolved_files: dict[str, str] = {}
            base_dir = cand.parent
            items = data.get("resources", []) if isinstance(data, dict) else []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("name") and item.get("path"):
                        p = Path(str(item["path"]))
                        full = p if p.is_absolute() else (base_dir / p)
                        resolved_files[str(item["name"])] = str(full.resolve()) if full.exists() else str(full)
            return {
                "present": True,
                "manifest_path": str(cand),
                "parse_warning": parse_warning,
                "data": data,
                "resolved_paths": resolved_files,
            }
    return {"present": False, "resolved_paths": {}}


def _default_for_schema(prop_schema: Any) -> Any:
    """Create a schema-shaped checkpoint skeleton. Unowned defaults are NEVER considered resolved."""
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
        for pref in NON_SUCCESS_PREFS:
            if pref in enum_vals:
                return pref
        for v in enum_vals:
            if str(v).lower() not in SUCCESS_WORDS:
                return v
        return enum_vals[0]
    t = prop_schema.get("type")
    if isinstance(t, list):
        if "null" in t:
            return None
        t = t[0] if t else "string"
    if t == "string":
        min_len = int(prop_schema.get("minLength", 0) or 0)
        return "" if min_len <= 0 else ("pending"[:min_len].ljust(min_len, "."))
    if t == "array":
        min_items = int(prop_schema.get("minItems", 0) or 0)
        if min_items > 0 and isinstance(prop_schema.get("items"), dict):
            return [_default_for_schema(prop_schema["items"]) for _ in range(min_items)]
        return []
    if t == "object":
        out: dict[str, Any] = {}
        props = prop_schema.get("properties", {})
        if isinstance(props, dict):
            for k, v in props.items():
                out[k] = _default_for_schema(v)
        req = prop_schema.get("required", [])
        if isinstance(req, list):
            for rk in req:
                out.setdefault(str(rk), None)
        return out
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        if isinstance(prop_schema.get("minimum"), (int, float)):
            return prop_schema["minimum"]
        if isinstance(prop_schema.get("exclusiveMinimum"), (int, float)):
            base = prop_schema["exclusiveMinimum"] + 1
            return int(base) if t == "integer" else float(base)
        return 0
    return None


def _matches_json_type(val: Any, expected_type: str) -> bool:
    if expected_type == "null":
        return val is None
    if expected_type == "boolean":
        return isinstance(val, bool)
    if expected_type == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected_type == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))
    if expected_type == "string":
        return isinstance(val, str)
    if expected_type == "array":
        return isinstance(val, list)
    if expected_type == "object":
        return isinstance(val, dict)
    return True


def _validate_recursive_fallback(instance: Any, schema: Any, path: str = "$") -> list[str]:
    if not isinstance(schema, dict):
        return []
    errors: list[str] = []
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: value {instance!r} != const {schema['const']!r}")
    if isinstance(schema.get("enum"), list) and instance not in schema["enum"]:
        errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if isinstance(schema.get("allOf"), list):
        for sub in schema["allOf"]:
            errors.extend(_validate_recursive_fallback(instance, sub, path))

    for comb in ("anyOf", "oneOf"):
        sub_list = schema.get(comb)
        if isinstance(sub_list, list) and sub_list:
            matches = sum(1 for sub in sub_list if not _validate_recursive_fallback(instance, sub, path))
            if comb == "anyOf" and matches == 0:
                errors.append(f"{path}: failed all branches of anyOf")
            elif comb == "oneOf" and matches != 1:
                errors.append(f"{path}: matched {matches} branches of oneOf (expected 1)")

    if isinstance(schema.get("not"), dict):
        if not _validate_recursive_fallback(instance, schema["not"], path):
            errors.append(f"{path}: matched forbidden 'not' schema")

    t = schema.get("type")
    if isinstance(t, str):
        if not _matches_json_type(instance, t):
            errors.append(f"{path}: expected type '{t}', got {type(instance).__name__}")
            return errors
    elif isinstance(t, list) and t:
        if not any(_matches_json_type(instance, sub_t) for sub_t in t if isinstance(sub_t, str)):
            errors.append(f"{path}: expected one of {t}, got {type(instance).__name__}")
            return errors

    if isinstance(instance, str):
        if isinstance(schema.get("minLength"), int) and len(instance) < int(schema["minLength"]):
            errors.append(f"{path}: string shorter than minLength={schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(instance) > int(schema["maxLength"]):
            errors.append(f"{path}: string longer than maxLength={schema['maxLength']}")
        if isinstance(schema.get("pattern"), str):
            try:
                if not re.search(schema["pattern"], instance):
                    errors.append(f"{path}: string does not match pattern {schema['pattern']!r}")
            except re.error as exc:
                errors.append(f"{path}: invalid schema regex {schema['pattern']!r}: {exc}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if isinstance(schema.get("minimum"), (int, float)) and instance < float(schema["minimum"]):
            errors.append(f"{path}: {instance} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), (int, float)) and instance > float(schema["maximum"]):
            errors.append(f"{path}: {instance} > maximum {schema['maximum']}")
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and instance <= float(schema["exclusiveMinimum"]):
            errors.append(f"{path}: {instance} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and instance >= float(schema["exclusiveMaximum"]):
            errors.append(f"{path}: {instance} >= exclusiveMaximum {schema['exclusiveMaximum']}")

    if isinstance(instance, list):
        if isinstance(schema.get("minItems"), int) and len(instance) < int(schema["minItems"]):
            errors.append(f"{path}: array has {len(instance)} items < minItems={schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(instance) > int(schema["maxItems"]):
            errors.append(f"{path}: array has {len(instance)} items > maxItems={schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            seen_ser: set[str] = set()
            for elem in instance:
                ser = json.dumps(sanitize_for_strict_json(elem), sort_keys=True)
                if ser in seen_ser:
                    errors.append(f"{path}: duplicate array items violate uniqueItems=true")
                    break
                seen_ser.add(ser)
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, elem in enumerate(instance):
                errors.extend(_validate_recursive_fallback(elem, item_schema, f"{path}[{idx}]"))

    if isinstance(instance, dict):
        if isinstance(schema.get("minProperties"), int) and len(instance) < int(schema["minProperties"]):
            errors.append(f"{path}: object has {len(instance)} properties < minProperties={schema['minProperties']}")
        if isinstance(schema.get("maxProperties"), int) and len(instance) > int(schema["maxProperties"]):
            errors.append(f"{path}: object has {len(instance)} properties > maxProperties={schema['maxProperties']}")
        req = schema.get("required")
        if isinstance(req, list):
            for rk in req:
                if rk not in instance:
                    errors.append(f"{path}: missing required key '{rk}'")
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        addl = schema.get("additionalProperties", True)
        for k, v in instance.items():
            if k in props:
                errors.extend(_validate_recursive_fallback(v, props[k], f"{path}.{k}"))
            elif addl is False:
                errors.append(f"{path}: unauthorized additional key '{k}'")
            elif isinstance(addl, dict):
                errors.extend(_validate_recursive_fallback(v, addl, f"{path}.{k}"))
    return errors


def validate_against_json_schema(instance: Any, schema: Any, path: str = "$") -> list[str]:
    """Validate against Harbor output_contract JSON Schema without swallowing validator bugs."""
    if not isinstance(schema, dict):
        return []
    try:
        import jsonschema  # type: ignore

        validator_cls = jsonschema.validators.validator_for(schema)
        validator_cls.check_schema(schema)
        validator = validator_cls(schema)
        errs: list[str] = []
        for err in sorted(validator.iter_errors(instance), key=lambda e: [str(p) for p in e.absolute_path]):
            loc = "$." + ".".join(str(p) for p in err.absolute_path) if err.absolute_path else "$"
            errs.append(f"{loc}: {err.message}")
        return errs
    except ImportError:
        return _validate_recursive_fallback(instance, schema, path)
    except Exception as exc:
        return [f"{path}: Schema validator error ({type(exc).__name__}): {exc}"]


FIELD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "path": ("path", "file", "filepath", "uri", "rel_path", "filename"),
    "rel_path": ("rel_path", "filename", "path", "file"),
    "file": ("path", "file", "rel_path", "filename"),
    "filename": ("rel_path", "filename", "path"),
    "format": ("format", "ext", "kind", "type", "mime"),
    "ext": ("format", "ext"),
    "stem": ("stem", "figure_stem", "id", "name"),
    "title": ("title", "figure_title", "caption", "label"),
    "caption": ("caption", "caption_markdown", "markdown", "figure_caption"),
    "script": ("script", "reproduce_script", "code_path", "reproducible_code_path"),
    "width_mm": ("width_mm", "target_width_mm"),
    "dpi": ("dpi", "target_dpi"),
    "sha256": ("sha256", "digest", "source_sha256"),
    "sql": ("executed_sql", "sql", "sql_query", "query"),
    "sql_query": ("executed_sql", "sql", "sql_query"),
    "row_count": ("row_count_cleaned", "row_count", "rows_cleaned", "n_rows", "row_count_raw"),
    "row_count_raw": ("row_count_raw", "rows_raw"),
    "row_count_cleaned": ("row_count_cleaned", "rows_cleaned", "row_count"),
    "group_counts": ("group_counts", "category_counts"),
    "duplicate_count": ("excess_duplicate_rows_excluding_id", "duplicate_count", "full_row_duplicate_count"),
    "excess_duplicates": ("excess_duplicate_rows_excluding_id", "feature_vector_duplicate_count"),
    "participating_duplicate_rows": ("total_rows_in_duplicate_clusters_excluding_id",),
    "duplicate_clusters": ("duplicate_clusters", "duplicate_cluster_count"),
    "rows": ("sample_rows", "rows", "records"),
    "passed": ("passed", "audit_passed", "figure_audit_passed"),
}


def project_value_to_schema(value: Any, prop_schema: Any) -> tuple[Any, bool]:
    """Recursively project a rich candidate value onto a target JSON Schema (handling closed nested objects/arrays)."""
    clean_val = sanitize_for_strict_json(value)
    if not isinstance(prop_schema, dict):
        return clean_val, True

    if "const" in prop_schema:
        return copy.deepcopy(prop_schema["const"]), True

    for comb in ("anyOf", "oneOf"):
        branches = prop_schema.get(comb)
        if isinstance(branches, list) and branches:
            for br in branches:
                proj, ok = project_value_to_schema(clean_val, br)
                if ok and not validate_against_json_schema(proj, br):
                    if not validate_against_json_schema(proj, prop_schema):
                        return proj, True
            return clean_val, False

    if not validate_against_json_schema(clean_val, prop_schema):
        return clean_val, True

    t = prop_schema.get("type")
    if isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        t = non_null[0] if non_null else "null"

    if (t == "array" or isinstance(prop_schema.get("items"), dict)) and isinstance(clean_val, list):
        item_sch = prop_schema.get("items")
        projected_list: list[Any] = []
        for elem in clean_val:
            if isinstance(item_sch, dict):
                p_elem, ok = project_value_to_schema(elem, item_sch)
                if not ok:
                    return clean_val, False
                projected_list.append(p_elem)
            else:
                projected_list.append(elem)
        max_it = prop_schema.get("maxItems")
        if isinstance(max_it, int) and max_it >= 0 and len(projected_list) > max_it:
            projected_list = projected_list[:max_it]
        if not validate_against_json_schema(projected_list, prop_schema):
            return projected_list, True
        return projected_list, False

    if (t == "object" or "properties" in prop_schema) and isinstance(clean_val, dict):
        props = prop_schema.get("properties") if isinstance(schema_props := prop_schema.get("properties"), dict) else {}
        addl = prop_schema.get("additionalProperties", True)
        out_obj: dict[str, Any] = {}
        for pk, p_sub in props.items():
            found = False
            raw_child: Any = None
            if pk in clean_val:
                raw_child = clean_val[pk]
                found = True
            else:
                for syn in FIELD_SYNONYMS.get(pk.lower(), ()):
                    if syn in clean_val and clean_val[syn] is not None:
                        raw_child = clean_val[syn]
                        found = True
                        break
            if found:
                proj_child, ok = project_value_to_schema(raw_child, p_sub)
                if ok:
                    out_obj[pk] = proj_child
        if addl is not False:
            for k_extra, v_extra in clean_val.items():
                if k_extra not in out_obj:
                    if isinstance(addl, dict):
                        pe, ok = project_value_to_schema(v_extra, addl)
                        if ok:
                            out_obj[k_extra] = pe
                    else:
                        out_obj[k_extra] = v_extra
        if not validate_against_json_schema(out_obj, prop_schema):
            return out_obj, True
        return out_obj, False

    return clean_val, (len(validate_against_json_schema(clean_val, prop_schema)) == 0)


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

    case_id: Any = case_data["case_id"] if "case_id" in case_data else case_data.get("id", explicit_case_id or "standalone-case")
    raw_contract = case_data.get("output_contract")
    contract_kind = "unspecified"
    required_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    property_schemas: dict[str, Any] = {}
    field_descriptions: dict[str, str] = {}
    constant_pointers: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True

    def _collect_constants(sch: Any, ptr: str) -> None:
        if not isinstance(sch, dict):
            return
        if "const" in sch:
            constant_pointers[ptr] = copy.deepcopy(sch["const"])
        props_c = sch.get("properties")
        if isinstance(props_c, dict):
            for ck, cv in props_c.items():
                _collect_constants(cv, join_pointer(ptr, ck))

    if isinstance(raw_contract, dict):
        if (
            raw_contract.get("type") == "object"
            or "properties" in raw_contract
            or "additionalProperties" in raw_contract
        ):
            contract_kind = "json_schema"
            if raw_contract.get("additionalProperties") is False:
                allows_extra = False
            props = raw_contract.get("properties", {})
            if isinstance(props, dict):
                for k, sub in props.items():
                    property_schemas[str(k)] = sub
                    initial_fields[k] = _default_for_schema(sub)
                    _collect_constants(sub, join_pointer("", str(k)))
                    if isinstance(sub, dict) and sub.get("description"):
                        field_descriptions[k] = str(sub["description"])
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
                    _collect_constants(item, join_pointer("", fn))
                    if item.get("description"):
                        field_descriptions[fn] = str(item["description"])
                    if item.get("required", True):
                        required_keys.append(fn)
                elif isinstance(item, str):
                    initial_fields[item] = None
                    required_keys.append(item)
        else:
            contract_kind = "field_map"
            for k, v in raw_contract.items():
                if isinstance(v, dict):
                    property_schemas[str(k)] = v
                    initial_fields[k] = _default_for_schema(v)
                    _collect_constants(v, join_pointer("", str(k)))
                    if v.get("description"):
                        field_descriptions[str(k)] = str(v["description"])
                elif isinstance(v, str):
                    field_descriptions[str(k)] = v
                    tl = v.lower()
                    initial_fields[k] = (
                        []
                        if ("list" in tl or "array" in tl)
                        else (
                            {}
                            if ("dict" in tl or "object" in tl)
                            else (
                                False
                                if "bool" in tl
                                else (0 if ("int" in tl or "num" in tl or "float" in tl) else "")
                            )
                        )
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
    else:
        if isinstance(raw_contract, str) and raw_contract.strip():
            contract_kind = "prose"
        initial_fields = {
            "case_id": case_id,
            "status": "partial",
            "summary": "",
            "sql_query": "",
            "query_results": {},
            "chart_selection": {},
            "statistical_results": {},
            "figures": [],
            "reproducible_code_path": "",
            "figure_caption": "",
            "quality_audit": {},
            "anomalies_and_limits": [],
            "sources": [],
            "uncertainty": [],
            "change_records": [],
        }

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

    contract_conflicts: list[str] = []
    if not allows_extra and "case_id" not in initial_fields and "case_id" not in required_keys:
        contract_conflicts.append("closed_schema_omits_case_id")
    if status_enum and all(str(v).lower() in SUCCESS_WORDS for v in status_enum):
        contract_conflicts.append("success_only_status_enum")

    return {
        "case_data": case_data,
        "case_parse_error": parse_err,
        "case_id": case_id,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "required_keys": required_keys,
        "initial_fields": initial_fields,
        "property_schemas": property_schemas,
        "field_descriptions": field_descriptions,
        "constant_pointers": constant_pointers,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "closed_schema_omits_case_id": "closed_schema_omits_case_id" in contract_conflicts,
        "contract_conflicts": contract_conflicts,
        "validator_backend": schema_validator_backend(),
        "task_md": task_md,
    }


def _collect_string_paths(obj: Any, base_dirs: list[Path]) -> list[Path]:
    found: list[Path] = []
    if isinstance(obj, str):
        s = obj.strip()
        if s and len(s) < 400 and ("\n" not in s):
            p = Path(s)
            if p.is_absolute() and p.exists():
                found.append(p)
            else:
                for bd in base_dirs:
                    cand = bd / s
                    if cand.exists():
                        found.append(cand)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k == "output_contract":
                continue
            found.extend(_collect_string_paths(v, base_dirs))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_collect_string_paths(item, base_dirs))
    return found


def _quick_sqlite_tables(db_path: Path) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    try:
        conn = connect_sqlite_readonly(db_path)
        try:
            cur = conn.cursor()
            rows = cur.execute(
                "SELECT name, type FROM sqlite_master WHERE type IN ('table', 'view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
            ).fetchall()
            for tname, ttype in rows:
                safe_name = str(tname).replace('"', '""')
                entry: dict[str, Any] = {"name": str(tname), "type": str(ttype)}
                try:
                    tinfo = cur.execute(f'PRAGMA table_info("{safe_name}")').fetchall()
                    entry["columns"] = [str(r[1]) for r in tinfo]
                    entry["primary_key_columns"] = [
                        str(r[1]) for r in sorted([r for r in tinfo if int(r[5]) > 0], key=lambda x: int(x[5]))
                    ]
                    entry["row_count"] = int(cur.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0])
                    if str(ttype) == "table":
                        fk_rows = cur.execute(f'PRAGMA foreign_key_list("{safe_name}")').fetchall()
                        entry["foreign_keys"] = [
                            {
                                "id": int(fk[0]),
                                "seq": int(fk[1]),
                                "ref_table": str(fk[2]),
                                "from_col": str(fk[3]),
                                "to_col": str(fk[4]) if fk[4] is not None else "",
                            }
                            for fk in fk_rows
                        ]
                    else:
                        entry["foreign_keys"] = []
                except sqlite3.Error as t_err:
                    entry["row_count"] = 0
                    entry["columns"] = []
                    entry["primary_key_columns"] = []
                    entry["foreign_keys"] = []
                    entry["relation_error"] = str(t_err)
                tables.append(entry)
        finally:
            conn.close()
    except Exception as exc:
        tables.append({"error": str(exc)})
    return tables


def discover_case_assets(case_path: Path | None, extra_dirs: list[Path] | None = None) -> dict[str, Any]:
    """Discover SQLite DBs, CSV/TSV/JSON data snapshots, and data dictionaries with origin & FK details."""
    spec = inspect_case_contract(case_path)
    base_dirs: list[Path] = []
    if case_path and case_path.parent.exists():
        base_dirs.append(case_path.parent)
    for d in (extra_dirs or []) + [Path("/input"), Path("environment"), Path("/app/environment")]:
        if d.exists() and d not in base_dirs:
            base_dirs.append(d)

    manifest = load_resources_manifest(base_dirs)
    candidates: list[tuple[Path, str]] = []
    seen_resolved: set[str] = set()

    def _add_candidate(p: Path, origin: str) -> None:
        if not p.is_file():
            return
        try:
            key = str(p.resolve())
        except OSError:
            key = str(p)
        if key not in seen_resolved:
            seen_resolved.add(key)
            candidates.append((p, origin))

    for p in _collect_string_paths(spec["case_data"], base_dirs):
        if p.is_file():
            _add_candidate(p, "case_json")
        elif p.is_dir():
            for sub in sorted(p.rglob("*")):
                _add_candidate(sub, "case_json")

    for rp in manifest.get("resolved_paths", {}).values():
        _add_candidate(Path(rp), "resources_yaml")

    for bd in base_dirs:
        if bd.is_dir():
            for sub in sorted(bd.rglob("*")):
                _add_candidate(sub, "directory_scan")

    sqlite_dbs: list[dict[str, Any]] = []
    tabular_files: list[dict[str, Any]] = []
    doc_files: list[dict[str, Any]] = []
    corrupt_files: list[dict[str, Any]] = []
    case_resolved = str(case_path.resolve()) if (case_path and case_path.is_file()) else ""

    for f, origin in candidates:
        f_res = str(f.resolve()) if f.exists() else str(f)
        if f_res == case_resolved:
            continue
        ext = f.suffix.lower()
        fsize = f.stat().st_size
        if is_sqlite_file(f):
            tbls = _quick_sqlite_tables(f)
            if tbls and len(tbls) == 1 and "error" in tbls[0]:
                corrupt_files.append({"path": str(f), "origin": origin, "reason": tbls[0]["error"]})
            else:
                sqlite_dbs.append({
                    "path": str(f),
                    "origin": origin,
                    "bytes": fsize,
                    "sha256": sha256_file(f),
                    "tables": tbls,
                })
        elif ext in SQLITE_EXTS:
            corrupt_files.append({
                "path": str(f),
                "origin": origin,
                "bytes": fsize,
                "reason": "File has SQLite extension but invalid or empty 16-byte SQLite3 magic header.",
            })
        elif ext in TABULAR_EXTS:
            tabular_files.append({
                "path": str(f),
                "origin": origin,
                "format": ext.lstrip("."),
                "bytes": fsize,
                "sha256": sha256_file(f),
            })
        elif ext == ".json" and f.name not in ("case.json", "result.json"):
            try:
                sample = json.loads(f.read_text(encoding="utf-8", errors="replace"))
                is_wrapped = isinstance(sample, dict) and any(
                    isinstance(sample.get(wk), list) and sample.get(wk) and isinstance(sample[wk][0], dict)
                    for wk in ("data", "records", "rows", "items")
                )
                if (isinstance(sample, list) and sample and isinstance(sample[0], dict)) or is_wrapped:
                    row_hint = len(sample) if isinstance(sample, list) else max(
                        len(sample[wk]) for wk in ("data", "records", "rows", "items") if isinstance(sample.get(wk), list)
                    )
                    tabular_files.append({
                        "path": str(f),
                        "origin": origin,
                        "format": "json_records",
                        "bytes": fsize,
                        "row_count_hint": row_hint,
                        "sha256": sha256_file(f),
                    })
                else:
                    doc_files.append({"path": str(f), "origin": origin, "bytes": fsize})
            except Exception:
                doc_files.append({"path": str(f), "origin": origin, "bytes": fsize})
        elif ext in DOC_EXTS:
            doc_files.append({"path": str(f), "origin": origin, "bytes": fsize})

    return {
        "case_id": spec["case_id"],
        "case_parse_error": spec["case_parse_error"],
        "contract_kind": spec["contract_kind"],
        "validator_backend": spec["validator_backend"],
        "required_keys": spec["required_keys"],
        "allows_extra_top_keys": spec["allows_extra_top_keys"],
        "closed_schema_omits_case_id": spec["closed_schema_omits_case_id"],
        "contract_conflicts": spec["contract_conflicts"],
        "status_enum": spec["status_enum"],
        "field_descriptions": spec["field_descriptions"],
        "resources_manifest": manifest,
        "sqlite_databases": sqlite_dbs,
        "tabular_files": tabular_files,
        "documentation_and_dictionaries": doc_files,
        "corrupt_or_unreadable_files": corrupt_files,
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
        "success": ["completed", "success", "ok", "done", "complete", "passed"],
        "completed": ["completed", "success", "ok", "done", "complete", "passed"],
        "unverifiable": ["unverifiable", "cannot_determine", "unknown", "partial", "incomplete", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "cannot_determine", "partial", "incomplete"],
    }
    for c in syn.get(desired, [desired]):
        if c in status_enum:
            return c
    if desired.lower() not in SUCCESS_WORDS:
        for v in status_enum:
            if str(v).lower() not in SUCCESS_WORDS:
                return v
    return status_enum[0]


def append_schema_safe_list_item(
    payload: dict[str, Any],
    key: str,
    spec: dict[str, Any],
    obj_item: dict[str, Any],
    str_item: str,
) -> bool:
    """Append an item to `payload[key]` strictly respecting item schema AND `maxItems` bound."""
    if not can_write_key(key, spec) or not isinstance(payload.get(key), list):
        return False
    prop_sch = spec.get("property_schemas", {}).get(key)
    max_items: int | None = None
    chosen_item: Any = obj_item
    if isinstance(prop_sch, dict):
        if isinstance(prop_sch.get("maxItems"), int):
            max_items = int(prop_sch["maxItems"])
        item_sch = prop_sch.get("items")
        if isinstance(item_sch, dict):
            matched = False
            for cand in (obj_item, str_item):
                proj, ok = project_value_to_schema(cand, item_sch)
                if ok and not validate_against_json_schema(proj, item_sch):
                    chosen_item = proj
                    matched = True
                    break
            if not matched:
                return False

    if max_items is not None and max_items <= 0:
        return False

    cur_list: list[Any] = payload[key]
    if max_items is not None and len(cur_list) >= max_items:
        if max_items == 1:
            cur_list[0] = chosen_item
        else:
            # Preserve the earliest record (e.g. init_checkpoint) and slide trailing history within maxItems
            del cur_list[1 : len(cur_list) - max_items + 2]
            cur_list.append(chosen_item)
        return True

    cur_list.append(chosen_item)
    return True


def resolve_work_dir(
    work_dir: Path | None,
    output_dir: Path,
    patch_path: Path | None = None,
) -> Path:
    """Locate or establish `/app/work` without polluting `output_dir`."""
    if work_dir is not None:
        return work_dir
    if patch_path is not None and patch_path.parent.exists() and patch_path.parent.resolve() != output_dir.resolve():
        return patch_path.parent
    sibling_work = output_dir.resolve().parent / "work"
    if sibling_work.exists() or output_dir.resolve().parent != output_dir.resolve():
        return sibling_work
    return Path(tempfile.gettempdir()) / f"sci_dataviz_work_{sha256_json(str(output_dir))[:12]}"


def load_generation_state(work_dir: Path | None, output_dir: Path, case_id: Any) -> dict[str, Any]:
    wdir = resolve_work_dir(work_dir, output_dir)
    spath = wdir / "generation_state.json"
    if spath.is_file():
        try:
            loaded = json.loads(spath.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and loaded.get("case_id") == case_id:
                loaded.setdefault("ownership", {})
                loaded.setdefault("revision_context", {})
                loaded.setdefault("deliverable_registry", {})
                loaded.setdefault("planned_figure_stems", [])
                loaded.setdefault("unresolved_custom_questions", [])
                return loaded
        except Exception:
            pass
    return {
        "state_version": "5.0",
        "case_id": case_id,
        "updated_at": utc_now_iso(),
        "revision_context": {
            "source_sha256": None,
            "sql_digest": None,
            "plan_digest": None,
            "figure_manifest_digests": {},
        },
        "planned_figure_stems": [],
        "deliverable_registry": {},
        "ownership": {},
        "unresolved_custom_questions": [],
    }


def save_generation_state(work_dir: Path | None, output_dir: Path, state: dict[str, Any]) -> Path:
    wdir = resolve_work_dir(work_dir, output_dir)
    wdir.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = utc_now_iso()
    spath = wdir / "generation_state.json"
    atomic_write_json(spath, state)
    return spath


def clear_computed_ownership_under(state: dict[str, Any], root_pointer: str) -> None:
    """Clear previous `computed` ownership entries under `root_pointer` before rebuilding from fresh evidence."""
    own = state.setdefault("ownership", {})
    prefix = root_pointer.rstrip("/") + "/"
    for ptr in list(own.keys()):
        if (ptr == root_pointer or ptr.startswith(prefix)) and own[ptr].get("owner") == "computed":
            del own[ptr]


def has_authored_descendant(state: dict[str, Any], pointer: str) -> bool:
    own = state.get("ownership", {})
    prefix = pointer.rstrip("/") + "/"
    return any(
        (p == pointer or p.startswith(prefix)) and meta.get("owner") == "authored"
        for p, meta in own.items()
    )


def is_pointer_authored(state: dict[str, Any], pointer: str) -> bool:
    meta = state.get("ownership", {}).get(pointer)
    return bool(isinstance(meta, dict) and meta.get("owner") == "authored")


def record_pointer_ownership(
    state: dict[str, Any],
    pointer: str,
    value: Any,
    owner: str,
    stage: str,
    revision: str = "",
) -> None:
    """Recursively register ownership on container AND leaf pointers so nested sibling checks stay exact."""
    if owner not in ("contract_constant", "computed", "authored"):
        raise ValueError(f"Invalid pointer owner: {owner}")
    own = state.setdefault("ownership", {})
    rec = {"owner": owner, "stage": stage, "revision": revision, "timestamp": utc_now_iso()}
    own[pointer] = rec
    if isinstance(value, dict):
        for k, v in value.items():
            record_pointer_ownership(state, join_pointer(pointer, str(k)), v, owner, stage, revision)
    elif isinstance(value, list):
        for idx, elem in enumerate(value):
            record_pointer_ownership(state, join_pointer(pointer, idx), elem, owner, stage, revision)


def current_revision_token(state: dict[str, Any]) -> str:
    return sha256_json(state.get("revision_context", {}))[:16]


def init_checkpoint(
    spec: dict[str, Any],
    result_path: Path,
    work_dir: Path | None = None,
    note: str = "Initial partial contract checkpoint created before analysis.",
    preserve_existing: bool = True,
) -> dict[str, Any]:
    out_dir = result_path.parent
    state = load_generation_state(work_dir, out_dir, spec["case_id"])
    for c_ptr, c_val in spec.get("constant_pointers", {}).items():
        record_pointer_ownership(state, c_ptr, c_val, "contract_constant", "init_checkpoint")
    if can_write_key("case_id", spec):
        record_pointer_ownership(state, "/case_id", spec["case_id"], "contract_constant", "init_checkpoint")

    if preserve_existing and result_path.is_file():
        try:
            existing = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and (
                existing.get("case_id") == spec["case_id"] or spec.get("closed_schema_omits_case_id")
            ):
                save_generation_state(work_dir, out_dir, state)
                return existing
        except Exception:
            pass

    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    if can_write_key("status", spec):
        payload["status"] = choose_status("partial", spec.get("status_enum"))
    for list_key in ("sources", "uncertainty", "change_records"):
        if can_write_key(list_key, spec) and payload.get(list_key) is None:
            prop_sch = spec.get("property_schemas", {}).get(list_key)
            if not isinstance(prop_sch, dict) or prop_sch.get("type") in (None, "array"):
                payload[list_key] = []
    append_schema_safe_list_item(
        payload,
        "change_records",
        spec,
        {"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note},
        f"{utc_now_iso()} [init_checkpoint] {note}",
    )
    save_generation_state(work_dir, out_dir, state)
    atomic_write_json(result_path, payload)
    return payload


def _lookup_schema_for_pointer(spec: dict[str, Any], pointer: str) -> tuple[Any, bool]:
    """Return `(sub_schema_or_None, is_allowed_by_contract)` for a JSON Pointer."""
    parts = [unescape_json_pointer_token(p) for p in pointer.lstrip("/").split("/") if p != ""]
    if not parts:
        return spec.get("raw_contract"), True
    top = parts[0]
    if not can_write_key(top, spec):
        return None, False

    cur_sch = spec.get("property_schemas", {}).get(top)
    if cur_sch is None:
        return None, True

    for part in parts[1:]:
        if not isinstance(cur_sch, dict):
            return None, True
        for comb in ("anyOf", "oneOf"):
            if isinstance(cur_sch.get(comb), list) and cur_sch[comb]:
                non_null = [b for b in cur_sch[comb] if isinstance(b, dict) and b.get("type") != "null"]
                cur_sch = non_null[0] if non_null else cur_sch[comb][0]
        t = cur_sch.get("type")
        if t == "array" or "items" in cur_sch:
            if part != "-":
                try:
                    idx = int(part)
                    if idx < 0:
                        return None, False
                except ValueError:
                    return None, False
            cur_sch = cur_sch.get("items")
        elif t == "object" or "properties" in cur_sch or "additionalProperties" in cur_sch:
            props = cur_sch.get("properties") if isinstance(cur_sch.get("properties"), dict) else {}
            addl = cur_sch.get("additionalProperties", True)
            if part in props:
                cur_sch = props[part]
            elif addl is False:
                return None, False
            elif isinstance(addl, dict):
                cur_sch = addl
            else:
                cur_sch = None
        else:
            return None, False
    return cur_sch, True


def set_json_pointer(doc: dict[str, Any], pointer: str, value: Any, op: str = "set") -> tuple[str | None, str]:
    """Apply `set` / `replace` / `append` at `pointer`; return `(error_or_None, realized_pointer)`."""
    if not pointer or not pointer.startswith("/") or pointer == "/":
        return f"Patch pointer '{pointer}' must start with '/' and address a non-root field", pointer
    parts = [unescape_json_pointer_token(p) for p in pointer.lstrip("/").split("/")]
    cur: Any = doc
    for part in parts[:-1]:
        if isinstance(cur, dict):
            if part not in cur or not isinstance(cur[part], (dict, list)):
                if op == "replace":
                    return f"Pointer '{pointer}' missing intermediate object '{part}' for replace op", pointer
                cur[part] = {}
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                idx = int(part)
                if idx < 0 or idx >= len(cur):
                    return f"Pointer '{pointer}' list index {idx} out of range (len={len(cur)})", pointer
                cur = cur[idx]
            except ValueError:
                return f"Pointer '{pointer}' expected integer list index, got '{part}'", pointer
        else:
            return f"Pointer '{pointer}' traversed scalar node at '{part}'", pointer

    last = parts[-1]
    parent_ptr = "/" + "/".join(escape_json_pointer_token(p) for p in parts[:-1]) if len(parts) > 1 else ""
    if isinstance(cur, dict):
        if op == "append":
            if last not in cur or not isinstance(cur[last], list):
                return f"Pointer '{pointer}' append target must be an existing array", pointer
            new_idx = len(cur[last])
            cur[last].append(value)
            return None, join_pointer(pointer, new_idx)
        if op == "replace" and last not in cur:
            return f"Pointer '{pointer}' target key '{last}' does not exist for replace op", pointer
        cur[last] = value
        return None, pointer
    if isinstance(cur, list):
        if last == "-" or op == "append":
            new_idx = len(cur)
            cur.append(value)
            return None, join_pointer(parent_ptr, new_idx)
        try:
            idx = int(last)
            if idx == len(cur) and op != "replace":
                cur.append(value)
            elif 0 <= idx < len(cur):
                cur[idx] = value
            else:
                return f"Pointer '{pointer}' final index {idx} out of range (len={len(cur)})", pointer
            return None, join_pointer(parent_ptr, idx)
        except ValueError:
            return f"Pointer '{pointer}' expected integer index at leaf, got '{last}'", pointer
    return f"Pointer '{pointer}' target parent is not container", pointer


def _flatten_dict_patch_to_leaf_ops(
    node: dict[str, Any],
    base_ptr: str = "",
) -> list[tuple[str, Any]]:
    """Expand nested dict patches into leaf operations so sibling unpatched fields are NOT falsely marked authored."""
    ops: list[tuple[str, Any]] = []
    for k, v in node.items():
        if base_ptr == "" and k == "_note":
            continue
        k_str = str(k)
        ptr = k_str if (base_ptr == "" and k_str.startswith("/")) else join_pointer(base_ptr, k_str)
        if isinstance(v, dict) and v:
            ops.extend(_flatten_dict_patch_to_leaf_ops(v, ptr))
        else:
            ops.append((ptr, v))
    return ops


def _is_pointer_required_string(spec: dict[str, Any], pointer: str) -> bool:
    parts = [unescape_json_pointer_token(p) for p in pointer.lstrip("/").split("/") if p != ""]
    if not parts:
        return False
    if len(parts) == 1 and parts[0] in spec.get("required_keys", []):
        sub_sch = spec.get("property_schemas", {}).get(parts[0])
        if not isinstance(sub_sch, dict):
            return True
        return sub_sch.get("type") in (None, "string") and sub_sch.get("const") != ""
    parent_ptr = "/" + "/".join(escape_json_pointer_token(p) for p in parts[:-1])
    parent_sch, _ = _lookup_schema_for_pointer(spec, parent_ptr)
    leaf_sch, _ = _lookup_schema_for_pointer(spec, pointer)
    if isinstance(parent_sch, dict) and parts[-1] in (parent_sch.get("required") or []):
        if not isinstance(leaf_sch, dict) or (leaf_sch.get("type") in (None, "string") and leaf_sch.get("const") != ""):
            return True
    return False


def apply_validated_patch(
    payload: dict[str, Any],
    patch_path: Path,
    spec: dict[str, Any],
    state: dict[str, Any],
    current_revision: str,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Validate and apply an authored patch onto a copy of `payload`. Never mutates `payload` on error."""
    errors: list[str] = []
    applied_pointers: list[str] = []
    try:
        raw_txt = patch_path.read_text(encoding="utf-8")
        pdata = json.loads(raw_txt)
    except Exception as exc:
        return payload, [f"Malformed JSON in patch file '{patch_path}': {type(exc).__name__}: {exc}"], []

    if not isinstance(pdata, dict):
        return payload, [f"Patch root must be a JSON object, got {type(pdata).__name__}"], []

    raw_ops: list[tuple[str, Any, str]] = []
    if "patches" in pdata:
        p_list = pdata.get("patches")
        if not isinstance(p_list, list) or len(p_list) == 0:
            return payload, ["Patch file 'patches' array must be a non-empty list of patch operations"], []
        for idx, entry in enumerate(p_list):
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or "value" not in entry:
                errors.append(f"Patch entry [{idx}] must be an object with string 'path' and 'value'")
                continue
            op_name = str(entry.get("op", "set")).lower()
            if op_name not in ("set", "replace", "append"):
                errors.append(f"Patch entry [{idx}] unsupported op '{op_name}' (use set/replace/append)")
                continue
            ptr = entry["path"] if entry["path"].startswith("/") else f"/{entry['path']}"
            raw_ops.append((ptr, entry["value"], op_name))
    else:
        leaf_ops = _flatten_dict_patch_to_leaf_ops(pdata)
        if not leaf_ops:
            return payload, ["Patch file contains zero actionable field entries"], []
        for ptr, val in leaf_ops:
            raw_ops.append((ptr, val, "set"))

    if errors:
        return payload, errors, []

    cand_payload = copy.deepcopy(payload)
    cand_state_ops: list[tuple[str, Any]] = []

    for ptr, val, op_name in raw_ops:
        if ptr in ("/case_id", "case_id"):
            if val != spec["case_id"]:
                errors.append(f"Immutable case_id cannot be modified (attempted {val!r} != {spec['case_id']!r})")
            continue

        sub_sch, allowed = _lookup_schema_for_pointer(spec, ptr)
        if not allowed:
            errors.append(f"Patch pointer '{ptr}' is not permitted by output_contract (unauthorized property or invalid path)")
            continue

        if isinstance(val, str) and val.strip() == "" and _is_pointer_required_string(spec, ptr):
            errors.append(f"Patch pointer '{ptr}' cannot satisfy a required string field with an empty/whitespace string")
            continue
        if isinstance(val, str) and re.fullmatch(r"pending\.*", val.strip(), flags=re.IGNORECASE):
            errors.append(f"Patch pointer '{ptr}' contains placeholder text '{val}'")
            continue

        clean_val = sanitize_for_strict_json(val)
        if ptr == "/status" and isinstance(clean_val, str):
            clean_val = choose_status(clean_val, spec.get("status_enum"))

        if isinstance(sub_sch, dict) and op_name != "append":
            proj_val, ok = project_value_to_schema(clean_val, sub_sch)
            if not ok:
                sch_errs = validate_against_json_schema(clean_val, sub_sch, ptr)
                errors.append(f"Patch at '{ptr}' failed schema check: {'; '.join(sch_errs[:3])}")
                continue
            clean_val = proj_val

        set_err, realized_ptr = set_json_pointer(cand_payload, ptr, clean_val, op=op_name)
        if set_err:
            errors.append(set_err)
            continue

        cand_state_ops.append((realized_ptr, clean_val))
        applied_pointers.append(realized_ptr)

    if errors:
        return payload, errors, []

    for r_ptr, r_val in cand_state_ops:
        record_pointer_ownership(state, r_ptr, r_val, "authored", "agent_patch", revision=current_revision)
    return cand_payload, [], applied_pointers


def _is_within_directory(target: Path, root: Path) -> bool:
    """True path-semantic containment check (never confuses `/app/output` with `/app/output-old`)."""
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def verify_referenced_output_artifacts(
    payload: Any,
    out_dir: Path,
    state: dict[str, Any] | None = None,
) -> list[str]:
    """Verify all output artifact references in `payload` AND `deliverable_registry` using strict path semantics."""
    issues: list[str] = []
    out_res = out_dir.resolve()

    def _check_artifact_str(s: str, parent_key: str, pointer: str) -> None:
        s_clean = s.strip()
        if not s_clean or "\n" in s_clean or len(s_clean) > 400 or "://" in s_clean:
            return
        # Ignore SQL statements or multi-sentence prose that happens to end in `.db` or `.csv`
        if re.match(r"^(SELECT|WITH)\b", s_clean, flags=re.IGNORECASE) or (" " in s_clean and not Path(s_clean).is_absolute() and parent_key.lower() not in PATH_SEMANTIC_KEYS):
            return
        p = Path(s_clean)
        ext = p.suffix.lower()
        key_low = parent_key.lower()
        is_path_field = key_low in PATH_SEMANTIC_KEYS or key_low.endswith(("_path", "_file", "_csv", "_pdf", "_svg", "_png"))
        if ext not in ARTIFACT_CHECK_EXTS and not is_path_field:
            return
        if ext not in ARTIFACT_CHECK_EXTS and (" " in s_clean or "." not in p.name):
            return

        if p.is_absolute():
            if not _is_within_directory(p, out_res):
                issues.append(f"outside_output_root:{pointer}:{s_clean}")
                return
            cand = p.resolve()
        else:
            cand = (out_res / p).resolve()
            if not _is_within_directory(cand, out_res):
                issues.append(f"path_traversal_outside_output_root:{pointer}:{s_clean}")
                return

        if not cand.is_file() or cand.stat().st_size == 0:
            issues.append(f"missing_or_empty_artifact:{pointer}:{s_clean}")

    def _walk(node: Any, parent_key: str = "", ptr: str = "") -> None:
        if parent_key.lower() in INPUT_PROVENANCE_KEYS:
            return
        if isinstance(node, str):
            _check_artifact_str(node, parent_key, ptr or "/")
        elif isinstance(node, dict):
            for k, v in node.items():
                if str(k).lower() in INPUT_PROVENANCE_KEYS:
                    continue
                _walk(v, str(k), join_pointer(ptr, str(k)))
        elif isinstance(node, list):
            for idx, elem in enumerate(node):
                _walk(elem, parent_key, join_pointer(ptr, idx))

    _walk(payload)

    if state and isinstance(state.get("deliverable_registry"), dict):
        for stem, reg in state["deliverable_registry"].items():
            if not isinstance(reg, dict):
                continue
            for fk, fpath_str in (reg.get("exported_files") or {}).items():
                fp = Path(str(fpath_str))
                if not _is_within_directory(fp, out_res):
                    issues.append(f"registry_outside_output_root:{stem}.{fk}:{fpath_str}")
                elif not fp.is_file() or fp.stat().st_size == 0:
                    issues.append(f"registry_missing_artifact:{stem}.{fk}:{fpath_str}")
            man_path_str = (reg.get("exported_files") or {}).get("manifest")
            rec_sha = reg.get("manifest_sha256")
            if man_path_str and rec_sha and Path(man_path_str).is_file():
                actual_sha = sha256_file(Path(man_path_str))
                if actual_sha != rec_sha:
                    issues.append(f"registry_manifest_digest_drift:{stem}:{man_path_str}")

    return sorted(set(issues))


def _get_pointer_value(doc: Any, pointer: str) -> tuple[bool, Any]:
    if not pointer or pointer == "/":
        return True, doc
    cur = doc
    for raw_part in pointer.lstrip("/").split("/"):
        part = unescape_json_pointer_token(raw_part)
        if isinstance(cur, dict):
            if part not in cur:
                return False, None
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                idx = int(part)
                if idx < 0 or idx >= len(cur):
                    return False, None
                cur = cur[idx]
            except ValueError:
                return False, None
        else:
            return False, None
    return True, cur


def compute_unresolved_pointers(
    payload: dict[str, Any],
    spec: dict[str, Any],
    state: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Identify every required pointer lacking valid evidence-backed ownership, plus stale authored pointers."""
    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    ownership: dict[str, dict[str, Any]] = state.get("ownership", {})
    cur_rev = current_revision_token(state)
    unresolved: list[dict[str, Any]] = []
    stale_authored: list[str] = []

    for ptr, meta in ownership.items():
        if meta.get("owner") == "authored" and meta.get("revision") and cur_rev and meta.get("revision") != cur_rev:
            # Only flag if revision_context actually has a loaded source_sha256
            if (state.get("revision_context") or {}).get("source_sha256"):
                stale_authored.append(ptr)

    def _expected_type_str(sch: Any) -> str:
        if not isinstance(sch, dict):
            return "any"
        t = sch.get("type")
        if isinstance(t, list):
            return "|".join(str(x) for x in t)
        return str(t or "any")

    def _check_node(ptr: str, val: Any, sch: Any, desc: str = "") -> None:
        if isinstance(sch, dict):
            for comb in ("anyOf", "oneOf"):
                if isinstance(sch.get(comb), list) and sch[comb]:
                    non_null = [b for b in sch[comb] if isinstance(b, dict) and b.get("type") != "null"]
                    sch = non_null[0] if non_null else sch[comb][0]

        t = sch.get("type") if isinstance(sch, dict) else None
        props = sch.get("properties") if (isinstance(sch, dict) and isinstance(sch.get("properties"), dict)) else None
        req_children = sch.get("required") if (isinstance(sch, dict) and isinstance(sch.get("required"), list)) else None

        def _has_owned_self_or_descendant(p_check: str) -> bool:
            if p_check in ownership:
                return True
            pref = p_check.rstrip("/") + "/"
            return any(op.startswith(pref) for op in ownership)

        # Object with explicit required sub-properties: verify each required child leaf!
        if isinstance(val, dict) and (props or req_children):
            children_to_check = [str(rk) for rk in (req_children or [])]
            if not children_to_check and not _has_owned_self_or_descendant(ptr):
                unresolved.append({
                    "pointer": ptr,
                    "expected_type": "object",
                    "description": desc or (sch.get("description", "") if isinstance(sch, dict) else ""),
                    "reason": "unowned_object_container",
                })
                return
            for ck in children_to_check:
                c_ptr = join_pointer(ptr, ck)
                c_sch = (props or {}).get(ck)
                if ck not in val:
                    unresolved.append({
                        "pointer": c_ptr,
                        "expected_type": _expected_type_str(c_sch),
                        "description": c_sch.get("description", "") if isinstance(c_sch, dict) else "",
                        "reason": "missing_required_property",
                    })
                else:
                    _check_node(c_ptr, val[ck], c_sch)
            return

        # Array node: must be owned AND meet minItems (and each required element's children must be owned!)
        if isinstance(val, list) or t == "array":
            min_it = int(sch.get("minItems", 0) or 0) if isinstance(sch, dict) else 0
            if not _has_owned_self_or_descendant(ptr):
                unresolved.append({
                    "pointer": ptr,
                    "expected_type": "array",
                    "description": desc or (sch.get("description", "") if isinstance(sch, dict) else ""),
                    "reason": "unowned_default_array",
                })
                return
            if not isinstance(val, list) or len(val) < min_it:
                unresolved.append({
                    "pointer": ptr,
                    "expected_type": f"array(minItems={min_it})",
                    "description": desc or (sch.get("description", "") if isinstance(sch, dict) else ""),
                    "reason": f"array_length_{len(val) if isinstance(val, list) else 0}_below_minItems_{min_it}",
                })
                return
            item_sch = sch.get("items") if isinstance(sch, dict) else None
            if isinstance(item_sch, dict):
                for idx, elem in enumerate(val):
                    _check_node(join_pointer(ptr, idx), elem, item_sch)
            return

        # Generic dict without fixed child schema (e.g. open `query_results: {"type": "object"}`)
        if isinstance(val, dict):
            if not _has_owned_self_or_descendant(ptr) or len(val) == 0:
                unresolved.append({
                    "pointer": ptr,
                    "expected_type": "object",
                    "description": desc or (sch.get("description", "") if isinstance(sch, dict) else ""),
                    "reason": "unowned_or_empty_object",
                })
            return

        # Scalar leaf (`string`, `number`, `integer`, `boolean`, `null`): MUST have explicit pointer ownership!
        meta = ownership.get(ptr)
        if not meta or meta.get("owner") not in ("contract_constant", "computed", "authored"):
            unresolved.append({
                "pointer": ptr,
                "expected_type": _expected_type_str(sch),
                "description": desc or (sch.get("description", "") if isinstance(sch, dict) else ""),
                "reason": "unowned_default_placeholder",
            })
            return

        if val is None:
            allows_null = isinstance(sch, dict) and (
                sch.get("type") == "null" or (isinstance(sch.get("type"), list) and "null" in sch["type"])
            )
            if not allows_null:
                unresolved.append({
                    "pointer": ptr,
                    "expected_type": _expected_type_str(sch),
                    "description": desc,
                    "reason": "null_value_for_non_nullable_field",
                })
            return

        if isinstance(val, str):
            allows_empty = isinstance(sch, dict) and (sch.get("const") == "" or (isinstance(sch.get("enum"), list) and "" in sch["enum"]))
            if not allows_empty and (val.strip() == "" or re.fullmatch(r"pending\.*", val.strip(), flags=re.IGNORECASE)):
                unresolved.append({
                    "pointer": ptr,
                    "expected_type": "string",
                    "description": desc,
                    "reason": "empty_or_pending_string",
                })

    for rk in spec.get("required_keys", []):
        if rk in meta_keys:
            continue
        ptr = join_pointer("", rk)
        sub_sch = spec.get("property_schemas", {}).get(rk)
        desc = spec.get("field_descriptions", {}).get(rk, "")
        exists, val = _get_pointer_value(payload, ptr)
        if not exists:
            unresolved.append({
                "pointer": ptr,
                "expected_type": _expected_type_str(sub_sch),
                "description": desc,
                "reason": "missing_required_top_key",
            })
        else:
            _check_node(ptr, val, sub_sch, desc=desc)

    for q_item in state.get("unresolved_custom_questions", []):
        if isinstance(q_item, dict) and q_item.get("pointer"):
            q_ptr = str(q_item["pointer"])
            if not is_pointer_authored(state, q_ptr):
                unresolved.append({
                    "pointer": q_ptr,
                    "expected_type": str(q_item.get("expected_type", "string")),
                    "description": str(q_item.get("question", "")),
                    "reason": "requires_authored_task_answer",
                })

    # Deduplicate by pointer preserving first failure reason
    dedup_unres: list[dict[str, Any]] = []
    seen_ptrs: set[str] = set()
    for item in unresolved:
        if item["pointer"] not in seen_ptrs:
            seen_ptrs.add(item["pointer"])
            dedup_unres.append(item)
    return dedup_unres, sorted(set(stale_authored))


def _check_figure_readiness(out_dir: Path, work_dir: Path | None, state: dict[str, Any]) -> tuple[bool, list[str]]:
    """Verify every planned and rendered figure has passed its full post-render audit."""
    failures: list[str] = []
    registry: dict[str, Any] = state.get("deliverable_registry") or {}
    planned_stems: list[str] = list(state.get("planned_figure_stems") or [])

    wdir = resolve_work_dir(work_dir, out_dir)
    plan_path = wdir / "analysis_plan.json"
    if plan_path.is_file():
        try:
            plan_obj = json.loads(plan_path.read_text(encoding="utf-8"))
            plan_stems = [
                str(job.get("figure_stem") or "figure_main")
                for job in (plan_obj.get("figure_jobs") or [])
                if isinstance(job, dict)
            ]
            for st in plan_stems:
                if st not in planned_stems:
                    planned_stems.append(st)
        except Exception as exc:
            failures.append(f"invalid_analysis_plan_json:{exc}")

    for st in planned_stems:
        reg = registry.get(st)
        if not isinstance(reg, dict):
            failures.append(f"planned_figure_not_rendered:{st}")
            continue
        if not reg.get("audit_passed"):
            failures.append(f"planned_figure_audit_failed:{st}:{reg.get('failed_gates', [])}")

    for st, reg in registry.items():
        if isinstance(reg, dict) and not reg.get("audit_passed"):
            msg = f"registered_figure_audit_failed:{st}:{reg.get('failed_gates', [])}"
            if msg not in failures:
                failures.append(msg)

    # Also check any standalone `figure_audit.json` / `*_audit.json` in `out_dir` (for modular CLI calls)
    for aud_file in sorted(out_dir.glob("*audit.json")):
        if aud_file.name in ("data_audit_report.json",):
            continue
        try:
            aud_obj = json.loads(aud_file.read_text(encoding="utf-8"))
            if isinstance(aud_obj, dict) and "passed" in aud_obj and "gates" in aud_obj:
                if not bool(aud_obj.get("passed")):
                    failures.append(f"output_figure_audit_failed:{aud_file.name}:{aud_obj.get('failed_gates', [])}")
        except Exception as exc:
            failures.append(f"unreadable_figure_audit:{aud_file.name}:{exc}")

    return (len(failures) == 0), failures


def evaluate_case_completion(
    spec: dict[str, Any],
    candidate_payload: dict[str, Any],
    out_dir: Path,
    work_dir: Path | None = None,
    state: dict[str, Any] | None = None,
    patch_errors: list[str] | None = None,
    stage_label: str = "finalize",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """THE single authoritative completion gate shared by `viz_toolkit.py run` and `contract_guard.py finalize`."""
    active_state = state if state is not None else load_generation_state(work_dir, out_dir, spec["case_id"])
    p_errors = list(patch_errors or [])
    payload = copy.deepcopy(candidate_payload)

    for k, default_v in spec["initial_fields"].items():
        if k not in payload:
            payload[k] = copy.deepcopy(default_v)

    if not spec["allows_extra_top_keys"]:
        allowed = set(spec["initial_fields"].keys()) | set(spec["required_keys"])
        for k in list(payload.keys()):
            if k not in allowed:
                del payload[k]

    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
        record_pointer_ownership(active_state, "/case_id", spec["case_id"], "contract_constant", stage_label)

    unresolved_details, stale_authored = compute_unresolved_pointers(payload, spec, active_state)
    unresolved_ptrs = [u["pointer"] for u in unresolved_details]
    artifact_issues = verify_referenced_output_artifacts(payload, out_dir, state=active_state)
    figures_ok, figure_failures = _check_figure_readiness(out_dir, work_dir, active_state)

    prelim_blocking = bool(
        spec.get("case_parse_error")
        or p_errors
        or unresolved_ptrs
        or stale_authored
        or artifact_issues
        or not figures_ok
    )

    conflicts = list(spec.get("contract_conflicts", []))
    if prelim_blocking and "success_only_status_enum" in conflicts:
        if "cannot_represent_partial_status_in_contract_enum" not in conflicts:
            conflicts.append("cannot_represent_partial_status_in_contract_enum")

    if can_write_key("status", spec):
        cur_status = str(payload.get("status") or "")
        if prelim_blocking:
            desired_st = cur_status if (cur_status in ("failed", "unverifiable")) else "partial"
            payload["status"] = choose_status(desired_st, spec.get("status_enum"))
        else:
            # All evidence, audits, pointers, and artifacts are ready -> set completed/success status!
            payload["status"] = choose_status("completed", spec.get("status_enum"))
        record_pointer_ownership(active_state, "/status", payload["status"], "computed", stage_label)

    if prelim_blocking:
        if unresolved_ptrs:
            append_schema_safe_list_item(
                payload,
                "uncertainty",
                spec,
                {"issue_type": "unresolved_required_pointers", "pointers": unresolved_ptrs},
                f"Unresolved required pointers: {unresolved_ptrs}",
            )
        if artifact_issues:
            append_schema_safe_list_item(
                payload,
                "uncertainty",
                spec,
                {"issue_type": "artifact_verification_issues", "issues": artifact_issues},
                f"Artifact verification issues: {artifact_issues}",
            )
        if figure_failures:
            append_schema_safe_list_item(
                payload,
                "uncertainty",
                spec,
                {"issue_type": "figure_audit_failures", "failures": figure_failures},
                f"Figure audit failures: {figure_failures}",
            )

    append_schema_safe_list_item(
        payload,
        "change_records",
        spec,
        {
            "timestamp": utc_now_iso(),
            "stage": stage_label,
            "detail": (
                f"Evaluated completion (unresolved={len(unresolved_ptrs)}, artifacts={len(artifact_issues)}, "
                f"figures_ok={figures_ok}, patch_errors={len(p_errors)})."
            ),
        },
        f"{utc_now_iso()} [{stage_label}] unresolved={len(unresolved_ptrs)}, artifacts={len(artifact_issues)}, figures_ok={figures_ok}",
    )

    # Validate the EXACT FINAL serialized JSON payload against the contract schema!
    serialized = serialize_strict_json(payload)
    final_deserialized = json.loads(serialized)
    schema_errors: list[str] = []
    if spec["contract_kind"] == "json_schema" and isinstance(spec["raw_contract"], dict):
        schema_errors = validate_against_json_schema(final_deserialized, spec["raw_contract"])

    # If schema errors appeared while status was set to completed, downgrade status to partial if possible and revalidate
    if schema_errors and not prelim_blocking and can_write_key("status", spec):
        payload["status"] = choose_status("partial", spec.get("status_enum"))
        serialized = serialize_strict_json(payload)
        final_deserialized = json.loads(serialized)
        if spec["contract_kind"] == "json_schema" and isinstance(spec["raw_contract"], dict):
            schema_errors = validate_against_json_schema(final_deserialized, spec["raw_contract"])

    reason_codes: list[str] = []
    if spec.get("case_parse_error"):
        reason_codes.append("INPUT_CASE_JSON_INVALID")
    if p_errors:
        reason_codes.append("PATCH_VALIDATION_FAILED")
    if not figures_ok:
        reason_codes.append("FIGURE_AUDIT_OR_PLAN_INCOMPLETE")
    if artifact_issues:
        reason_codes.append("REFERENCED_ARTIFACT_INVALID")
    if unresolved_ptrs:
        reason_codes.append("REQUIRED_POINTERS_UNRESOLVED")
    if stale_authored:
        reason_codes.append("AUTHORED_CLAIMS_STALE_REVISION")
    if schema_errors:
        reason_codes.append("JSON_SCHEMA_VALIDATION_FAILED")

    case_complete = bool(
        not prelim_blocking
        and not schema_errors
        and "cannot_represent_partial_status_in_contract_enum" not in conflicts
    )

    diag = {
        "timestamp": utc_now_iso(),
        "status": "complete" if case_complete else "incomplete",
        "case_complete": case_complete,
        "figures_ready": figures_ok,
        "reason_codes": reason_codes,
        "validator_backend": spec["validator_backend"],
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "contract_conflicts": conflicts,
        "closed_schema_omits_case_id": spec["closed_schema_omits_case_id"],
        "unresolved_required_fields": unresolved_ptrs,
        "unresolved_pointer_details": unresolved_details,
        "stale_authored_pointers": stale_authored,
        "figure_readiness_failures": figure_failures,
        "schema_validation_errors": schema_errors,
        "missing_referenced_artifacts": artifact_issues,
        "patch_valid": len(p_errors) == 0,
        "patch_errors": p_errors,
        "patch_warnings": p_errors,
    }
    return final_deserialized, diag


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate patch in workspace, run unified completion gate, and preserve last checkpoint on rejection."""
    spec = inspect_case_contract(case_path)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    wdir = resolve_work_dir(work_dir, out_dir, patch_path=patch_path)
    wdir.mkdir(parents=True, exist_ok=True)

    had_existing_checkpoint = result_path.is_file()
    if had_existing_checkpoint:
        try:
            loaded = json.loads(result_path.read_text(encoding="utf-8"))
            base_payload = loaded if isinstance(loaded, dict) else init_checkpoint(spec, result_path, work_dir=wdir, preserve_existing=False)
        except Exception:
            base_payload = init_checkpoint(spec, result_path, work_dir=wdir, preserve_existing=False)
    else:
        base_payload = init_checkpoint(spec, result_path, work_dir=wdir, preserve_existing=False)

    state = load_generation_state(wdir, out_dir, spec["case_id"])
    cur_rev = current_revision_token(state)
    patch_errors: list[str] = []
    applied_ptrs: list[str] = []
    working_payload = copy.deepcopy(base_payload)

    if patch_path is not None and patch_path.is_file():
        working_payload, patch_errors, applied_ptrs = apply_validated_patch(
            working_payload, patch_path, spec, state, current_revision=cur_rev
        )

    final_payload, diag = evaluate_case_completion(
        spec=spec,
        candidate_payload=working_payload,
        out_dir=out_dir,
        work_dir=wdir,
        state=state,
        patch_errors=patch_errors,
        stage_label="finalize",
    )
    diag["result_path"] = str(result_path)
    diag["applied_patch_pointers"] = applied_ptrs

    # Stage candidate in workspace first; if a patch was rejected or broke schema on an existing checkpoint, preserve checkpoint!
    atomic_write_json(wdir / "candidate_result.json", final_payload)
    preserve_prior = bool(had_existing_checkpoint and (patch_errors or (applied_ptrs and diag["schema_validation_errors"])))
    diag["preserved_previous_checkpoint"] = preserve_prior

    if not preserve_prior:
        save_generation_state(wdir, out_dir, state)
        atomic_write_json(result_path, final_payload)

    atomic_write_json(wdir / "contract_diagnostics.json", diag)
    return diag


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard & pointer ownership engine v5")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Write immediate atomic checkpoint to result.json")
    p_init.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p_init.add_argument("--result", type=Path, required=True)
    p_init.add_argument("--work", type=Path, required=False, default=None)
    p_init.add_argument("--overwrite", action="store_true")

    p_disc = sub.add_parser("discover", help="Inspect output_contract and discover SQLite/CSV/dictionary assets")
    p_disc.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p_disc.add_argument("--extra-dir", type=Path, action="append", default=[])
    p_disc.add_argument("--out", type=Path, required=False, default=None)

    p_fin = sub.add_parser("finalize", help="Validate patch, check schema/artifacts/audits, and finalize result.json")
    p_fin.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p_fin.add_argument("--result", type=Path, required=True)
    p_fin.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p_fin.add_argument("--output-root", type=Path, required=False, default=None)
    p_fin.add_argument("--work", type=Path, required=False, default=None)

    args = ap.parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, args.result, work_dir=args.work, preserve_existing=not args.overwrite)
        print(json.dumps({
            "status": "initialized",
            "case_id": spec["case_id"],
            "contract_kind": spec["contract_kind"],
            "validator_backend": spec["validator_backend"],
            "required_keys": spec["required_keys"],
            "contract_conflicts": spec["contract_conflicts"],
        }, ensure_ascii=False))
        return 0
    if args.cmd == "discover":
        report = discover_case_assets(args.case, args.extra_dir)
        if args.out:
            atomic_write_json(args.out, report)
        print(json.dumps(sanitize_for_strict_json(report), ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    if args.cmd == "finalize":
        res = finalize_result(args.case, args.result, args.patch_if_present, args.output_root, work_dir=args.work)
        print(json.dumps(sanitize_for_strict_json(res), ensure_ascii=False, indent=2, allow_nan=False))
        return 0 if res["case_complete"] else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
