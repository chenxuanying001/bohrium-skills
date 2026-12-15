#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Evidence-Bound Projector & Transactional Finalizer (v4.0).

Key v4.0 upgrades:
1. Exact token/alias & task-mode-bound projection (`project_analysis_to_contract`):
   - Eliminates substring collisions (`"ci"` inside `"significance"`, `"diagnostic"` hijacking
     `"regression_diagnostics"`), `or` zero-discard bugs (`adjusted_p_value == 0.0`), and cross-test
     fallbacks (Concrete OLS model fields never receive a predictor correlation or mixed denominator).
   - Distinguishes `_UNMAPPED` vs computed `None` vs computed `[]`; leaves optional fields absent
     rather than materializing invalid placeholders; never marks `_default_for_schema` as answered.
   - Recursively projects 3+ level closed objects (`additionalProperties: false`), preserves nullable
     positional array bounds (`[null, null]`), and surfaces `maxItems` coverage conflicts.
2. Provenance-bound `.answered_leaves.json` sidecar keyed by `(case_id, run_id, pointer,
   value_digest, evidence_ids)` mirrored in both `work_dir` and `output_dir`, invalidating stale
   or tampered payloads automatically.
3. Transactional, repeatable `finalize_result`:
   - Requires explicit `"value"` and verified `"evidence_ids"` on patches when a ledger exists.
   - Retains the last valid `result.json` checkpoint on disk if a patch/schema validation fails.
   - Computes final `status` from `schema_valid` AND `task_complete` AFTER patches (automatically
     promoting repaired `partial -> success` while blocking `success` over failed required analyses).
   - Idempotent deduplication of `sources`, `uncertainty`, and `change_records` across repeated runs.
4. Type-exact `_json_exact_equal` (`True != 1`, `False != 0`) in `enum`/`const` checks and safe
   stringified error-path sorting on mixed array/object schemas.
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
import shutil
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_EXTS = {".db", ".sqlite", ".sqlite3", ".db3", ".s3db"}
TABULAR_EXTS = {".csv", ".tsv", ".tab", ".data", ".xlsx", ".xls", ".jsonl", ".parquet"}
DOC_EXTS = {".md", ".txt", ".yaml", ".yml", ".rst", ".names"}
SUCCESS_SYNONYMS = {"success", "completed", "ok", "done", "complete"}
META_TOP_KEYS = {"case_id", "status", "sources", "uncertainty", "change_records"}

_UNMAPPED = object()


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def file_sha256_prefix(path: Path, hex_chars: int = 16) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:hex_chars]


def _escape_ptr_token(tok: str) -> str:
    return tok.replace("~", "~0").replace("/", "~1")


def _json_exact_equal(a: Any, b: Any) -> bool:
    """Bool-safe JSON value equality (`True != 1`, `False != 0`)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and (a is b)
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if math.isnan(float(a)) or math.isnan(float(b)):
            return False
        return float(a) == float(b)
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_exact_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(_json_exact_equal(a[k], b[k]) for k in a)
    return a == b


def sanitize_for_json(obj: Any) -> Any:
    """Recursively convert scientific/date types and replace NaN/Inf with None for strict RFC 8259 JSON."""
    if obj is None or isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            return None
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (dt.datetime, dt.date, dt.time)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [sanitize_for_json(v) for v in obj]

    tmod = type(obj).__module__
    if tmod.startswith(("numpy", "pandas")):
        if hasattr(obj, "ndim") and getattr(obj, "ndim", 1) == 0 and hasattr(obj, "item"):
            try:
                val = obj.item()
                if type(val) is not type(obj):
                    return sanitize_for_json(val)
                return float(val)
            except Exception:
                return str(obj)
        if hasattr(obj, "tolist"):
            return sanitize_for_json(obj.tolist())
        if hasattr(obj, "item"):
            try:
                val = obj.item()
                if type(val) is not type(obj):
                    return sanitize_for_json(val)
            except Exception:
                pass
    if hasattr(obj, "isoformat"):
        try:
            return obj.isoformat()
        except Exception:
            pass
    return str(obj)


def canonical_value_digest(val: Any) -> str:
    """Compute type-distinguishing SHA-256 digest (`bool:true` != `int:1`) for provenance binding."""
    clean = sanitize_for_json(val)

    def _typed_tag(v: Any) -> Any:
        if isinstance(v, bool):
            return {"__t__": "bool", "v": v}
        if isinstance(v, int):
            return {"__t__": "int", "v": v}
        if isinstance(v, float):
            return {"__t__": "float", "v": 0.0 if v == 0.0 else v}
        if isinstance(v, list):
            return [_typed_tag(x) for x in v]
        if isinstance(v, dict):
            return {str(k): _typed_tag(v[k]) for k in sorted(v.keys())}
        return v

    blob = json.dumps(_typed_tag(clean), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


def dumps_strict_json(payload: Any) -> str:
    clean = sanitize_for_json(payload)
    text = json.dumps(clean, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    json.loads(text)
    return text


def atomic_write_json(target_path: Path, payload: Any) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = dumps_strict_json(payload)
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


def is_sqlite_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.suffix.lower() in SQLITE_EXTS:
        return True
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
        return header == SQLITE_MAGIC
    except OSError:
        return False


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Locate and parse environment/resources.yaml, resolving relative file paths."""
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
                    if isinstance(item, dict):
                        p_val = item.get("path") or item.get("file") or item.get("uri")
                        name_val = item.get("name") or p_val
                        if p_val and name_val:
                            p = Path(str(p_val))
                            full = p if p.is_absolute() else (base_dir / p)
                            resolved_files[str(name_val)] = str(full.resolve()) if full.exists() else str(full)
            return sanitize_for_json(
                {
                    "present": True,
                    "manifest_path": str(cand),
                    "data": data,
                    "resolved_paths": resolved_files,
                }
            )
    return {"present": False, "resolved_paths": {}}


def _extract_string_paths(node: Any, base_dirs: list[Path], found: list[tuple[Path, str]]) -> None:
    if isinstance(node, str):
        s = node.strip()
        if not s or len(s) > 400 or "\n" in s:
            return
        cand = Path(s)
        if cand.is_absolute() and cand.exists():
            found.append((cand, "case_json_explicit"))
            return
        if "/" in s or "\\" in s or Path(s).suffix.lower() in (SQLITE_EXTS | TABULAR_EXTS | DOC_EXTS | {".json"}):
            for b in base_dirs:
                full = b / s
                if full.exists():
                    found.append((full, "case_json_explicit"))
                    break
    elif isinstance(node, dict):
        for k, v in node.items():
            if k == "output_contract":
                continue
            _extract_string_paths(v, base_dirs, found)
    elif isinstance(node, list):
        for item in node:
            _extract_string_paths(item, base_dirs, found)


def discover_case_inputs(
    case_path: Path | None,
    extra_roots: list[Path] | None = None,
) -> dict[str, Any]:
    """Discover and fingerprint all SQLite databases, tabular files, and data dictionaries."""
    base_dirs: list[Path] = []
    if case_path and case_path.is_file():
        base_dirs.append(case_path.resolve().parent)
    for er in extra_roots or []:
        if er.exists():
            base_dirs.append(er.resolve() if er.is_dir() else er.resolve().parent)
    for std in (Path("/input"), Path("/app/environment"), Path("environment")):
        if std.is_dir() and std.resolve() not in base_dirs:
            base_dirs.append(std.resolve())

    manifest = load_resources_manifest(base_dirs)
    candidates: list[tuple[Path, str]] = []

    if case_path and case_path.is_file():
        try:
            cdata = json.loads(case_path.read_text(encoding="utf-8"))
            _extract_string_paths(cdata, base_dirs, candidates)
        except Exception:
            pass

    for p_str in manifest.get("resolved_paths", {}).values():
        p = Path(p_str)
        if p.exists():
            candidates.append((p, "resources_manifest"))

    for bdir in base_dirs:
        if not bdir.is_dir():
            continue
        for item in sorted(bdir.rglob("*")):
            try:
                rel_parts = item.relative_to(bdir).parts
            except ValueError:
                continue
            if len(rel_parts) > 4 or any(pt.startswith(".") or pt == "__pycache__" for pt in rel_parts):
                continue
            if item.is_file():
                candidates.append((item, "directory_scan"))

    sqlite_files: list[str] = []
    tabular_files: list[str] = []
    metadata_files: list[str] = []
    file_fingerprints: dict[str, dict[str, Any]] = {}
    seen_real: set[str] = set()
    case_real = str(case_path.resolve()) if (case_path and case_path.is_file()) else ""
    excluded_names = {
        "result.json",
        "agent_patch.json",
        "statistical_results.json",
        "preflight.json",
        "cleaning_rules.json",
        "environment_manifest.json",
        "discovered_inputs.json",
        "executed_plan.json",
        "outlier_and_duplicate_ledger.json",
        "contract_validation_report.json",
        "row_locator_map.json",
    }

    for cand, origin in candidates:
        if not cand.is_file():
            continue
        real = str(cand.resolve())
        if real in seen_real or real == case_real or cand.name in excluded_names:
            continue
        seen_real.add(real)
        ext = cand.suffix.lower()
        file_fingerprints[real] = {
            "name": cand.name,
            "discovery_origin": origin,
            "bytes": int(cand.stat().st_size),
            "sha256_16": file_sha256_prefix(cand),
        }
        if is_sqlite_file(cand):
            sqlite_files.append(real)
        elif ext in TABULAR_EXTS:
            tabular_files.append(real)
        elif ext == ".json":
            try:
                with cand.open("r", encoding="utf-8", errors="replace") as fh:
                    parsed = json.load(fh)
                if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    tabular_files.append(real)
                elif isinstance(parsed, dict) and any(
                    isinstance(parsed.get(k), list) and parsed.get(k) and isinstance(parsed[k][0], dict)
                    for k in ("data", "rows", "records")
                ):
                    tabular_files.append(real)
                else:
                    metadata_files.append(real)
            except Exception:
                metadata_files.append(real)
        elif ext in DOC_EXTS:
            if ext == ".txt":
                try:
                    with cand.open("rb") as fh:
                        head_chunk = fh.read(8192).decode("utf-8", errors="replace")
                    head_lines = [ln for ln in head_chunk.splitlines()[:10] if ln.strip()]
                    if len(head_lines) >= 4 and all(("," in ln or "\t" in ln) for ln in head_lines[:4]):
                        tabular_files.append(real)
                        continue
                except Exception:
                    pass
            metadata_files.append(real)

    return sanitize_for_json(
        {
            "resources_manifest": manifest,
            "sqlite_files": sqlite_files,
            "tabular_files": tabular_files,
            "metadata_files": metadata_files,
            "file_fingerprints": file_fingerprints,
        }
    )


def _schema_allows_null(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return True
    t = schema.get("type")
    if t == "null" or (isinstance(t, list) and "null" in t):
        return True
    if "enum" in schema and isinstance(schema["enum"], list) and any(e is None for e in schema["enum"]):
        return True
    for comb in ("anyOf", "oneOf"):
        if isinstance(schema.get(comb), list) and any(_schema_allows_null(s) for s in schema[comb]):
            return True
    return False


def _default_for_schema(prop_schema: Any) -> Any:
    """Synthesize a structurally valid checkpoint placeholder ONLY for required fields."""
    if not isinstance(prop_schema, dict):
        return None
    if "const" in prop_schema:
        return copy.deepcopy(prop_schema["const"])
    if "default" in prop_schema:
        return copy.deepcopy(prop_schema["default"])
    for comb in ("anyOf", "oneOf"):
        if isinstance(prop_schema.get(comb), list) and prop_schema[comb]:
            nullable = [s for s in prop_schema[comb] if isinstance(s, dict) and s.get("type") == "null"]
            if nullable:
                return None
            return _default_for_schema(prop_schema[comb][0])
    enum_vals = prop_schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "partially_completed", "pending", "incomplete", "unverifiable"):
            for ev in enum_vals:
                if isinstance(ev, str) and ev == pref:
                    return ev
        for ev in enum_vals:
            if not (isinstance(ev, str) and ev.lower() in SUCCESS_SYNONYMS):
                return copy.deepcopy(ev)
        return copy.deepcopy(enum_vals[0])
    t = prop_schema.get("type")
    if isinstance(t, list):
        if "null" in t:
            return None
        t = t[0] if t else "string"
    if t == "string":
        min_len = int(prop_schema.get("minLength", 0) or 0)
        if min_len > 0:
            base = "pending_statistical_projection_"
            return (base * ((min_len // len(base)) + 1))[:min_len]
        return ""
    if t == "array":
        min_items = int(prop_schema.get("minItems", 0) or 0)
        item_schema = prop_schema.get("items")
        if min_items > 0 and isinstance(item_schema, dict):
            return [_default_for_schema(item_schema) for _ in range(min_items)]
        return []
    if t == "object" or isinstance(prop_schema.get("properties"), dict):
        out: dict[str, Any] = {}
        props = prop_schema.get("properties", {})
        req = set(prop_schema.get("required", [])) if isinstance(prop_schema.get("required"), list) else set()
        if isinstance(props, dict):
            # Materialize ONLY required nested properties (never optional constrained properties!)
            for k, v in props.items():
                if k in req:
                    out[k] = _default_for_schema(v)
        return out
    if t == "boolean":
        return False
    if t == "integer":
        if isinstance(prop_schema.get("exclusiveMinimum"), (int, float)):
            return int(math.floor(prop_schema["exclusiveMinimum"])) + 1
        lo = prop_schema.get("minimum")
        return int(math.ceil(lo)) if isinstance(lo, (int, float)) and lo > 0 else 0
    if t == "number":
        if isinstance(prop_schema.get("exclusiveMinimum"), (int, float)):
            return float(prop_schema["exclusiveMinimum"]) + 1e-6
        lo = prop_schema.get("minimum")
        return float(lo) if isinstance(lo, (int, float)) and lo > 0 else 0.0
    return None


def collect_required_leaf_pointers(spec: dict[str, Any]) -> dict[str, Any]:
    """Return {json_pointer: leaf_schema_or_None} for every required non-metadata contract leaf (any depth)."""
    leaves: dict[str, Any] = {}

    def _walk_schema(schema: Any, prefix: str) -> None:
        if not isinstance(schema, dict):
            leaves[prefix] = None
            return
        for comb in ("anyOf", "oneOf"):
            branches = schema.get(comb)
            if isinstance(branches, list) and branches:
                non_null = [b for b in branches if isinstance(b, dict) and b.get("type") != "null"]
                if len(non_null) == 1 and not _schema_allows_null(schema):
                    _walk_schema(non_null[0], prefix)
                    return
        t = schema.get("type")
        props = schema.get("properties")
        req = schema.get("required")
        if (t == "object" or isinstance(props, dict)) and isinstance(req, list) and req:
            for rk in req:
                s_rk = str(rk)
                child_ptr = f"{prefix}/{_escape_ptr_token(s_rk)}"
                sub_s = props.get(s_rk) if isinstance(props, dict) else None
                _walk_schema(sub_s, child_ptr)
        else:
            leaves[prefix] = schema

    for rk in spec.get("required_keys", []):
        if rk in META_TOP_KEYS:
            continue
        ptr = f"/{_escape_ptr_token(rk)}"
        sub = spec.get("property_schemas", {}).get(rk)
        _walk_schema(sub, ptr)
    return leaves


def get_json_pointer(doc: Any, pointer: str) -> tuple[bool, Any]:
    if pointer == "":
        return True, doc
    if not pointer.startswith("/"):
        if isinstance(doc, dict) and pointer in doc:
            return True, doc[pointer]
        return False, None
    parts = [t.replace("~1", "/").replace("~0", "~") for t in pointer.split("/")[1:]]
    cur = doc
    for part in parts:
        if isinstance(cur, dict):
            if part not in cur:
                return False, None
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit():
                return False, None
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                return False, None
            cur = cur[idx]
        else:
            return False, None
    return True, cur


def inspect_case_contract(
    case_path: Path | None,
    explicit_case_id: str | None = None,
    include_task_md: bool = True,
) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    parse_err: str | None = None
    if case_path is not None:
        if not case_path.is_file():
            parse_err = f"case.json not found at {case_path}"
        else:
            try:
                loaded = json.loads(case_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    case_data = loaded
                else:
                    parse_err = f"case.json root must be object, got {type(loaded).__name__}"
            except Exception as exc:
                parse_err = f"Malformed case.json: {exc}"

    if "case_id" in case_data and case_data["case_id"] is not None:
        case_id: Any = case_data["case_id"]
    elif "id" in case_data and case_data["id"] is not None:
        case_id = case_data["id"]
    else:
        case_id = explicit_case_id or "standalone-case"

    raw_contract = case_data.get("output_contract")
    contract_kind = "unspecified"
    required_keys: list[str] = []
    declared_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    property_schemas: dict[str, Any] = {}
    pattern_property_schemas: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True

    if isinstance(raw_contract, dict):
        if (
            raw_contract.get("type") == "object"
            or "properties" in raw_contract
            or "additionalProperties" in raw_contract
            or "patternProperties" in raw_contract
        ):
            contract_kind = "json_schema"
            if isinstance(raw_contract.get("patternProperties"), dict):
                pattern_property_schemas = dict(raw_contract["patternProperties"])
            if raw_contract.get("additionalProperties") is False and not pattern_property_schemas:
                allows_extra = False
            elif raw_contract.get("additionalProperties") is False and pattern_property_schemas:
                allows_extra = False
            req = raw_contract.get("required", [])
            if isinstance(req, list):
                required_keys = [str(k) for k in req]
            req_set = set(required_keys)
            props = raw_contract.get("properties", {})
            if isinstance(props, dict):
                for k, sub in props.items():
                    sk = str(k)
                    declared_keys.append(sk)
                    property_schemas[sk] = sub
                    if sk == "status" and isinstance(sub, dict) and isinstance(sub.get("enum"), list):
                        status_enum = [x for x in sub["enum"] if isinstance(x, str)]
                    # Materialize ONLY required fields (never optional constrained fields!)
                    if sk in req_set:
                        initial_fields[sk] = _default_for_schema(sub)
            for rk in required_keys:
                if rk not in declared_keys:
                    declared_keys.append(rk)
                initial_fields.setdefault(rk, None)
        elif isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            if raw_contract.get("additionalProperties") is False:
                allows_extra = False
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fn = str(item["name"])
                    declared_keys.append(fn)
                    property_schemas[fn] = item
                    if fn == "status" and isinstance(item.get("enum"), list):
                        status_enum = [x for x in item["enum"] if isinstance(x, str)]
                    if item.get("required", True):
                        required_keys.append(fn)
                        initial_fields[fn] = _default_for_schema(item)
                elif isinstance(item, str):
                    declared_keys.append(item)
                    initial_fields[item] = None
                    required_keys.append(item)
        else:
            contract_kind = "field_map"
            for k, v in raw_contract.items():
                sk = str(k)
                declared_keys.append(sk)
                if isinstance(v, dict):
                    property_schemas[sk] = v
                    is_req = bool(v.get("required", True))
                    if is_req:
                        initial_fields[sk] = _default_for_schema(v)
                        required_keys.append(sk)
                elif isinstance(v, str):
                    tl = v.lower()
                    if "list" in tl or "array" in tl:
                        property_schemas[sk] = {"type": "array"}
                        initial_fields[sk] = []
                    elif "dict" in tl or "object" in tl:
                        property_schemas[sk] = {"type": "object"}
                        initial_fields[sk] = {}
                    elif "bool" in tl:
                        property_schemas[sk] = {"type": "boolean"}
                        initial_fields[sk] = False
                    elif "int" in tl:
                        property_schemas[sk] = {"type": "integer"}
                        initial_fields[sk] = 0
                    elif "num" in tl or "float" in tl:
                        property_schemas[sk] = {"type": "number"}
                        initial_fields[sk] = 0.0
                    else:
                        property_schemas[sk] = {"type": "string"}
                        initial_fields[sk] = ""
                    required_keys.append(sk)
                else:
                    initial_fields[sk] = copy.deepcopy(v)
                    required_keys.append(sk)
    elif isinstance(raw_contract, list):
        contract_kind = "key_list"
        for k in raw_contract:
            if isinstance(k, str):
                declared_keys.append(k)
                initial_fields[k] = None
                required_keys.append(k)
    elif isinstance(raw_contract, str) and raw_contract.strip():
        contract_kind = "prose"

    task_md = ""
    task_md_path: str | None = None
    if include_task_md:
        cands = ([case_path.parent / "task.md"] if case_path and case_path.is_file() else []) + [
            Path("/input/task.md"),
            Path("task.md"),
            Path("/app/work/task.md"),
        ]
        for tc in cands:
            if tc.is_file():
                task_md = tc.read_text(encoding="utf-8", errors="replace")
                task_md_path = str(tc.resolve())
                break

    spec: dict[str, Any] = {
        "case_data": case_data,
        "case_parse_error": parse_err,
        "case_id": case_id,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "required_keys": required_keys,
        "declared_keys": declared_keys,
        "initial_fields": initial_fields,
        "property_schemas": property_schemas,
        "pattern_property_schemas": pattern_property_schemas,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "task_md": task_md,
        "task_md_path": task_md_path,
    }
    spec["closed_schema_omits_case_id"] = not can_write_key("case_id", spec)
    spec["required_leaf_pointers"] = collect_required_leaf_pointers(spec)
    return spec


def can_write_key(key: str, spec: dict[str, Any]) -> bool:
    if bool(spec.get("allows_extra_top_keys", True)):
        return True
    if key in spec.get("declared_keys", []) or key in spec.get("property_schemas", {}) or key in spec.get("required_keys", []):
        return True
    pat_props = spec.get("pattern_property_schemas") or {}
    if isinstance(pat_props, dict) and pat_props:
        return any(re.search(pat, key) for pat in pat_props)
    return False


def choose_status(
    desired: str,
    status_enum: list[str] | None,
    warnings: list[str] | None = None,
) -> tuple[str, bool]:
    """Return (chosen_status, forced_success_enum_conflict)."""
    if not status_enum:
        return desired, False
    if desired in status_enum:
        return desired, False
    syn = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable"],
        "success": ["success", "completed", "ok", "done", "complete"],
        "unverifiable": ["unverifiable", "cannot_determine", "partial", "incomplete", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "partial", "incomplete"],
    }
    for c in syn.get(desired, [desired]):
        if c in status_enum:
            return c, False
    if desired.lower() not in SUCCESS_SYNONYMS:
        for v in status_enum:
            if v.lower() not in SUCCESS_SYNONYMS:
                if warnings is not None:
                    warnings.append(f"Mapped requested status '{desired}' to non-success enum '{v}'")
                return v, False
        if warnings is not None:
            warnings.append(
                f"Contract status enum {status_enum} has only success-like values; cannot represent '{desired}' in status field!"
            )
        return status_enum[0], True
    if warnings is not None:
        warnings.append(f"Requested status '{desired}' not found in enum {status_enum}")
    return status_enum[0], False


def _format_item_for_array_schema(item_obj: dict[str, Any], array_prop_schema: Any) -> Any:
    if not isinstance(array_prop_schema, dict):
        return item_obj
    items_schema = array_prop_schema.get("items")
    if not isinstance(items_schema, dict):
        return item_obj
    it_type = items_schema.get("type")
    if it_type == "string":
        if "evidence_id" in item_obj:
            return f"{item_obj['evidence_id']}: {item_obj.get('category', '')} ({item_obj.get('summary') or item_obj.get('dataset_id') or item_obj.get('source_path', '')})".strip()
        if "detail" in item_obj:
            return str(item_obj["detail"])
        return json.dumps(sanitize_for_json(item_obj), ensure_ascii=False)
    if it_type == "object":
        props = items_schema.get("properties")
        req = set(items_schema.get("required", [])) if isinstance(items_schema.get("required"), list) else set()
        if items_schema.get("additionalProperties") is False and isinstance(props, dict):
            shaped: dict[str, Any] = {}
            for pk, psub in props.items():
                if pk in item_obj:
                    shaped[pk] = item_obj[pk]
                elif pk in ("id", "source_id") and "evidence_id" in item_obj:
                    shaped[pk] = item_obj["evidence_id"]
                elif pk in ("message", "description", "note", "summary") and "detail" in item_obj:
                    shaped[pk] = item_obj["detail"]
                elif pk in req:
                    shaped[pk] = _default_for_schema(psub)
            return shaped
    return item_obj


def _list_item_dedup_key(val: Any, ignore_timestamp: bool = False) -> str:
    if isinstance(val, dict) and ignore_timestamp:
        filtered = {k: v for k, v in val.items() if k != "timestamp"}
        return canonical_value_digest(filtered)
    return canonical_value_digest(val)


def append_contract_list_item(
    payload: dict[str, Any],
    key: str,
    item_obj: dict[str, Any],
    spec: dict[str, Any],
    deduplicate: bool = True,
) -> None:
    if not can_write_key(key, spec):
        return
    prop_s = spec.get("property_schemas", {}).get(key)
    if key not in payload:
        if prop_s is not None and isinstance(prop_s, dict) and prop_s.get("type") not in (None, "array"):
            if not (isinstance(prop_s.get("type"), list) and "array" in prop_s["type"]):
                return
        payload[key] = []
    if not isinstance(payload.get(key), list):
        return
    formatted = _format_item_for_array_schema(item_obj, prop_s)
    if deduplicate:
        ignore_ts = key == "change_records"
        new_k = _list_item_dedup_key(formatted, ignore_timestamp=ignore_ts)
        if any(_list_item_dedup_key(ex, ignore_timestamp=ignore_ts) == new_k for ex in payload[key]):
            return
    if isinstance(prop_s, dict) and isinstance(prop_s.get("maxItems"), int):
        if len(payload[key]) >= prop_s["maxItems"]:
            return
    payload[key].append(formatted)


# ---------------------------------------------------------------------------
# Provenance-Bound Sidecar (.answered_leaves.json)
# ---------------------------------------------------------------------------

def _answered_sidecar_paths(work_dir: Path | None, result_path: Path) -> list[Path]:
    paths: list[Path] = []
    if work_dir and work_dir.is_dir():
        paths.append(work_dir / ".answered_leaves.json")
    out_p = result_path.parent / ".answered_leaves.json"
    if not paths or paths[0].resolve() != out_p.resolve():
        paths.append(out_p)
    return paths


def load_answer_provenance(
    work_dir: Path | None,
    result_path: Path,
    expected_case_id: Any = None,
) -> dict[str, dict[str, Any]]:
    """Load provenance map `{pointer: {value_digest, evidence_ids, origin}}` validated against `case_id`."""
    for p in _answered_sidecar_paths(work_dir, result_path):
        if not p.is_file():
            continue
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and obj.get("schema_version") == "4.0":
                if expected_case_id is not None and not _json_exact_equal(obj.get("case_id"), expected_case_id):
                    continue
                leaves = obj.get("leaves")
                if isinstance(leaves, dict):
                    return {
                        str(ptr): dict(meta)
                        for ptr, meta in leaves.items()
                        if isinstance(meta, dict) and isinstance(meta.get("value_digest"), str)
                    }
        except Exception:
            continue
    return {}


def save_answer_provenance(
    provenance_map: dict[str, dict[str, Any]],
    case_id: Any,
    work_dir: Path | None,
    result_path: Path,
    run_id: str | None = None,
) -> None:
    envelope = {
        "schema_version": "4.0",
        "case_id": case_id,
        "run_id": run_id or utc_now_iso(),
        "leaves": {k: provenance_map[k] for k in sorted(provenance_map.keys())},
    }
    for p in _answered_sidecar_paths(work_dir, result_path):
        try:
            atomic_write_json(p, envelope)
        except Exception:
            pass


def record_provenance_subtree(
    ptr_prefix: str,
    val: Any,
    evidence_ids: list[str],
    provenance_map: dict[str, dict[str, Any]],
    origin: str = "auto_projection",
) -> None:
    """Record type-safe value digests and evidence citations for `ptr_prefix` and every concrete descendant."""
    ev_clean = [str(e) for e in dict.fromkeys(evidence_ids) if str(e).strip()]
    if ptr_prefix:
        provenance_map[ptr_prefix] = {
            "value_digest": canonical_value_digest(val),
            "evidence_ids": ev_clean,
            "origin": origin,
        }
    if isinstance(val, dict):
        for k, v in val.items():
            child = f"{ptr_prefix}/{_escape_ptr_token(str(k))}"
            record_provenance_subtree(child, v, ev_clean, provenance_map, origin=origin)


def init_checkpoint(
    spec: dict[str, Any],
    result_path: Path,
    note: str = "Initial partial contract checkpoint before statistical analysis.",
    preserve_existing_valid: bool = True,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Write lightweight partial checkpoint without clobbering a genuinely verified result."""
    if preserve_existing_valid and result_path.is_file():
        try:
            existing = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and _json_exact_equal(existing.get("case_id"), spec["case_id"]):
                prov = load_answer_provenance(work_dir, result_path, expected_case_id=spec["case_id"])
                req_ptrs = set(spec.get("required_leaf_pointers", {}).keys())
                if str(existing.get("status", "")).lower() in SUCCESS_SYNONYMS and (not req_ptrs or req_ptrs <= set(prov.keys())):
                    return existing
        except Exception:
            pass

    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    if can_write_key("status", spec):
        st, _ = choose_status("partial", spec.get("status_enum"))
        payload["status"] = st
    for list_key in ("sources", "uncertainty", "change_records"):
        if can_write_key(list_key, spec) and (list_key in spec.get("required_keys", []) or spec.get("allows_extra_top_keys", True) or list_key in spec.get("property_schemas", {})):
            prop_s = spec.get("property_schemas", {}).get(list_key)
            if not isinstance(prop_s, dict) or prop_s.get("type") in (None, "array") or (
                isinstance(prop_s.get("type"), list) and "array" in prop_s["type"]
            ):
                if not isinstance(payload.get(list_key), list):
                    payload[list_key] = []
    append_contract_list_item(
        payload,
        "change_records",
        {"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note},
        spec,
    )
    # Clear stale provenance sidecars whenever resetting checkpoint!
    if not preserve_existing_valid:
        save_answer_provenance({}, spec["case_id"], work_dir, result_path, run_id="checkpoint_init")
    atomic_write_json(result_path, payload)
    return payload


def set_json_pointer(doc: dict[str, Any], pointer: str, value: Any) -> str:
    """RFC 6901 compliant JSON Pointer setter returning normalized pointer string."""
    if pointer == "":
        if not isinstance(value, dict):
            raise ValueError("Root JSON pointer '' requires an object value.")
        doc.update(value)
        return ""
    if not pointer.startswith("/"):
        doc[pointer] = value
        return f"/{_escape_ptr_token(pointer)}"

    raw_tokens = pointer.split("/")[1:]
    parts = [t.replace("~1", "/").replace("~0", "~") for t in raw_tokens]
    cur: Any = doc
    for depth, part in enumerate(parts[:-1]):
        if isinstance(cur, dict):
            if part not in cur or cur[part] is None:
                nxt = parts[depth + 1]
                cur[part] = [] if (nxt == "-" or nxt.isdigit()) else {}
            elif not isinstance(cur[part], (dict, list)):
                raise TypeError(f"Cannot traverse through scalar at '/{'/'.join(parts[:depth + 1])}'")
            cur = cur[part]
        elif isinstance(cur, list):
            if not part.isdigit():
                raise IndexError(f"Invalid non-integer list index '{part}' in pointer '{pointer}'")
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                raise IndexError(f"List index {idx} out of range (len={len(cur)}) in pointer '{pointer}'")
            if not isinstance(cur[idx], (dict, list)):
                raise TypeError(f"Cannot traverse through scalar list item at index {idx} in '{pointer}'")
            cur = cur[idx]
        else:
            raise TypeError(f"Cannot traverse non-container in pointer '{pointer}'")

    last = parts[-1]
    if isinstance(cur, dict):
        cur[last] = value
    elif isinstance(cur, list):
        if last == "-":
            cur.append(value)
        elif last.isdigit():
            idx = int(last)
            if idx < 0 or idx > len(cur):
                raise IndexError(f"List index {idx} out of bounds (len={len(cur)}) in pointer '{pointer}'")
            if idx == len(cur):
                cur.append(value)
            else:
                cur[idx] = value
        else:
            raise IndexError(f"Invalid list index '{last}' in pointer '{pointer}'")
    else:
        raise TypeError(f"Target parent for '{pointer}' is not a container.")
    return pointer


def _parse_exact_integer(val: Any) -> tuple[bool, int]:
    if isinstance(val, bool):
        return False, 0
    if isinstance(val, int):
        return True, val
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            return True, int(val)
        return False, 0
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return False, 0
        try:
            return True, int(s)
        except ValueError:
            try:
                d = Decimal(s)
                if d.is_finite() and d == d.to_integral_value():
                    return True, int(d)
            except InvalidOperation:
                pass
    return False, 0


def _coerce_value_to_schema(val: Any, schema: Any, path: str, warnings: list[str]) -> Any:
    """Bool-safe, precision-preserving coercion against JSON Schema types & combinators."""
    if not isinstance(schema, dict) or val is None:
        return val

    for comb in ("anyOf", "oneOf"):
        branches = schema.get(comb)
        if isinstance(branches, list) and branches:
            for br in branches:
                errs: list[str] = []
                _builtin_validate_schema(val, br, path, errs)
                if not errs:
                    return val
            non_null_b = [b for b in branches if isinstance(b, dict) and b.get("type") != "null"]
            if len(non_null_b) == 1:
                return _coerce_value_to_schema(val, non_null_b[0], path, warnings)
            return val

    expected = schema.get("type")
    if isinstance(expected, list):
        if "null" in expected and val is None:
            return None
        non_null = [t for t in expected if t != "null"]
        expected = non_null[0] if len(non_null) == 1 else None

    if expected == "string" and not isinstance(val, str):
        warnings.append(f"Coerced {path} from {type(val).__name__} to string")
        return json.dumps(sanitize_for_json(val), ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
    if expected == "number":
        if isinstance(val, bool):
            warnings.append(f"Field {path} expected number, got boolean {val!r} (refusing bool->number coercion)")
            return val
        if isinstance(val, str):
            try:
                f = float(val.strip())
                if math.isfinite(f):
                    return f
            except ValueError:
                pass
            warnings.append(f"Field {path} expected finite number, got '{val[:30]}'")
        return val
    if expected == "integer":
        if isinstance(val, bool):
            warnings.append(f"Field {path} expected integer, got boolean {val!r} (refusing bool->int coercion)")
            return val
        if not isinstance(val, int):
            ok, iv = _parse_exact_integer(val)
            if ok:
                return iv
            warnings.append(f"Field {path} expected exact integer, got {val!r}")
        return val
    if expected == "array":
        if not isinstance(val, list):
            warnings.append(f"Wrapped non-array at {path} into 1-element array")
            val = [val]
        if isinstance(schema.get("items"), dict):
            item_s = schema["items"]
            val = [_coerce_value_to_schema(v, item_s, f"{path}[{i}]", warnings) for i, v in enumerate(val)]
        if isinstance(schema.get("maxItems"), int) and len(val) > schema["maxItems"]:
            warnings.append(f"max_items_coverage_conflict at {path}: length {len(val)} truncated to maxItems={schema['maxItems']}")
            val = val[: schema["maxItems"]]
        return val
    if expected == "boolean" and isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes"):
            return True
        if low in ("false", "no"):
            return False
    if (expected == "object" or "properties" in schema or "patternProperties" in schema) and isinstance(val, dict):
        props = schema.get("properties", {})
        pat_props = schema.get("patternProperties", {})
        if isinstance(props, dict):
            for k, sub in props.items():
                if k in val:
                    val[k] = _coerce_value_to_schema(val[k], sub, f"{path}.{k}", warnings)
        if isinstance(pat_props, dict) and pat_props:
            for k in list(val.keys()):
                if not (isinstance(props, dict) and k in props):
                    for pat, psub in pat_props.items():
                        if re.search(pat, k):
                            val[k] = _coerce_value_to_schema(val[k], psub, f"{path}.{k}", warnings)
                            break
        if schema.get("additionalProperties") is False:
            p_dict = props if isinstance(props, dict) else {}
            for k in list(val.keys()):
                if k not in p_dict:
                    matched_pat = isinstance(pat_props, dict) and any(re.search(pat, k) for pat in pat_props)
                    if not matched_pat:
                        warnings.append(f"Stripped unauthorized nested key {path}.{k} (closed object schema)")
                        del val[k]
    return val


def _matches_json_type(val: Any, jtype: str) -> bool:
    if jtype == "null":
        return val is None
    if jtype == "boolean":
        return isinstance(val, bool)
    if jtype == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if jtype == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))
    if jtype == "string":
        return isinstance(val, str)
    if jtype == "array":
        return isinstance(val, list)
    if jtype == "object":
        return isinstance(val, dict)
    return True


def _builtin_validate_schema(instance: Any, schema: Any, path: str, errors: list[str]) -> None:
    if not isinstance(schema, dict):
        return
    for unsupported in ("$ref", "not", "if", "dependentRequired", "dependentSchemas"):
        if unsupported in schema:
            errors.append(f"{path}: schema construct '{unsupported}' requires full jsonschema validator")
            return

    if "const" in schema and not _json_exact_equal(instance, schema["const"]):
        errors.append(f"{path}: value {instance!r} != const {schema['const']!r}")
    if isinstance(schema.get("enum"), list) and not any(_json_exact_equal(instance, e) for e in schema["enum"]):
        errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    if isinstance(schema.get("allOf"), list):
        for sub in schema["allOf"]:
            _builtin_validate_schema(instance, sub, path, errors)

    for comb in ("anyOf", "oneOf"):
        subs = schema.get(comb)
        if isinstance(subs, list) and subs:
            matches = 0
            for sub in subs:
                sub_errs: list[str] = []
                _builtin_validate_schema(instance, sub, path, sub_errs)
                if not sub_errs:
                    matches += 1
            if comb == "anyOf" and matches == 0:
                errors.append(f"{path}: failed all branches of anyOf")
            elif comb == "oneOf" and matches != 1:
                errors.append(f"{path}: matched {matches} branches of oneOf (expected 1)")

    expected_t = schema.get("type")
    if isinstance(expected_t, str):
        if not _matches_json_type(instance, expected_t):
            errors.append(f"{path}: expected type '{expected_t}', got {type(instance).__name__} ({instance!r})")
            return
    elif isinstance(expected_t, list):
        if not any(_matches_json_type(instance, t) for t in expected_t if isinstance(t, str)):
            errors.append(f"{path}: expected types {expected_t}, got {type(instance).__name__}")
            return

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if isinstance(schema.get("minimum"), (int, float)) and instance < schema["minimum"]:
            errors.append(f"{path}: {instance} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), (int, float)) and instance > schema["maximum"]:
            errors.append(f"{path}: {instance} > maximum {schema['maximum']}")
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and instance <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: {instance} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and instance >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: {instance} >= exclusiveMaximum {schema['exclusiveMaximum']}")

    if isinstance(instance, str):
        if isinstance(schema.get("minLength"), int) and len(instance) < schema["minLength"]:
            errors.append(f"{path}: string length {len(instance)} < minLength {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: string length {len(instance)} > maxLength {schema['maxLength']}")
        if isinstance(schema.get("pattern"), str) and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: string does not match pattern {schema['pattern']!r}")

    if isinstance(instance, list):
        if isinstance(schema.get("minItems"), int) and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array length {len(instance)} < minItems {schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(instance)} > maxItems {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for idx, elem in enumerate(instance):
                _builtin_validate_schema(elem, schema["items"], f"{path}/{idx}", errors)

    if isinstance(instance, dict):
        req = schema.get("required")
        if isinstance(req, list):
            for rk in req:
                if rk not in instance:
                    errors.append(f"{path}: missing required property '{rk}'")
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        pat_props = schema.get("patternProperties") if isinstance(schema.get("patternProperties"), dict) else {}
        for k, v in instance.items():
            matched = False
            if k in props:
                _builtin_validate_schema(v, props[k], f"{path}/{k}", errors)
                matched = True
            for pat, psub in pat_props.items():
                if re.search(pat, k):
                    _builtin_validate_schema(v, psub, f"{path}/{k}", errors)
                    matched = True
            if not matched:
                if schema.get("additionalProperties") is False:
                    errors.append(f"{path}: additional property '{k}' is forbidden")
                elif isinstance(schema.get("additionalProperties"), dict):
                    _builtin_validate_schema(v, schema["additionalProperties"], f"{path}/{k}", errors)


def validate_against_contract(sanitized_payload: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Validate sanitized candidate payload against JSON Schema, descriptor, or field-map contract."""
    errors: list[str] = []
    if spec.get("case_parse_error"):
        errors.append(f"case_parse_error: {spec['case_parse_error']}")
    kind = spec["contract_kind"]
    raw = spec["raw_contract"]
    if kind == "json_schema" and isinstance(raw, dict):
        used_jsonschema = False
        try:
            from jsonschema import validators  # type: ignore

            cls = validators.validator_for(raw)
            cls.check_schema(raw)
            validator = cls(raw)
            # Safe stringified path sorting prevents int-vs-str TypeError on mixed array/object errors!
            for err in sorted(validator.iter_errors(sanitized_payload), key=lambda e: [str(x) for x in e.absolute_path]):
                p_str = "/" + "/".join(str(x) for x in err.absolute_path) if err.absolute_path else "/"
                errors.append(f"{p_str}: {err.message}")
            used_jsonschema = True
        except ImportError:
            used_jsonschema = False
        except Exception as exc:
            errors.append(f"schema_validator_error: {exc}")
            used_jsonschema = True
        if not used_jsonschema:
            _builtin_validate_schema(sanitized_payload, raw, "", errors)
    elif kind in ("field_descriptor_list", "field_map"):
        for rk in spec["required_keys"]:
            if rk not in sanitized_payload:
                errors.append(f"/{rk}: missing required field")
        for k, sub_s in spec.get("property_schemas", {}).items():
            if k in sanitized_payload:
                _builtin_validate_schema(sanitized_payload[k], sub_s, f"/{k}", errors)
    elif kind == "key_list":
        for rk in spec["required_keys"]:
            if rk not in sanitized_payload:
                errors.append(f"/{rk}: missing required key")
    return errors


# ---------------------------------------------------------------------------
# Evidence-Bound, Task-Mode-Aware Contract Projection (Zero Substring Hijacks!)
# ---------------------------------------------------------------------------

def _normalize_snake_key(key_name: str) -> tuple[str, tuple[str, ...]]:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key_name.strip())
    norm = re.sub(r"[^a-zA-Z0-9]+", "_", s1).strip("_").lower()
    tokens = tuple(t for t in norm.split("_") if t)
    return norm, tokens


def _pick_primary_record_and_evidence(
    dsa: dict[str, Any],
    ev_by_cat: dict[str, list[str]],
) -> tuple[dict[str, Any] | None, list[str]]:
    """Select the task-mode-aligned primary test/model record so Concrete OLS is never hijacked by correlation[0]!"""
    task_mode = str(dsa.get("task_mode") or "")
    reg = dsa.get("multiple_regression")
    reg_ok = isinstance(reg, dict) and reg.get("status") == "ok"

    if task_mode == "continuous_response" and reg_ok:
        return reg, ev_by_cat.get("multiple_linear_regression", [])[:1]

    order = (
        ("group_comparisons", "group_hypothesis_test"),
        ("paired_comparisons", "paired_hypothesis_test"),
        ("multiple_regression", "multiple_linear_regression"),
        ("bivariate_associations", "bivariate_association"),
        ("contingency_analyses", "contingency_analysis"),
    )
    for d_key, ev_cat in order:
        if d_key == "multiple_regression":
            if reg_ok:
                return reg, ev_by_cat.get(ev_cat, [])[:1]
            continue
        ok_items = [x for x in dsa.get(d_key, []) if isinstance(x, dict) and x.get("status") == "ok"]
        if ok_items:
            evs = ev_by_cat.get(ev_cat, [])
            return ok_items[0], (evs[:1] if evs else [])
    return None, []


def project_analysis_to_contract(
    payload: dict[str, Any],
    spec: dict[str, Any],
    full_results: dict[str, Any],
    report_md: str,
    evidence_ledger: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Project computed statistical results into `output_contract` with exact aliases & leaf provenance."""
    provenance_map: dict[str, dict[str, Any]] = {}
    projection_warnings: list[str] = []

    datasets = full_results.get("datasets", [])
    if not datasets:
        return provenance_map, projection_warnings

    primary_ds = next((d for d in datasets if d.get("is_authoritative_primary")), datasets[0])
    ds_id = primary_ds.get("dataset_id")

    ev_by_cat: dict[str, list[str]] = {}
    all_ev_ids: list[str] = []
    for ev in evidence_ledger:
        eid = str(ev.get("evidence_id") or "")
        if not eid:
            continue
        all_ev_ids.append(eid)
        cat = str(ev.get("category") or "")
        if ev.get("dataset_id") in (None, ds_id):
            ev_by_cat.setdefault(cat, []).append(eid)

    hygiene_evs = ev_by_cat.get("data_hygiene_and_duplicates", []) or all_ev_ids[:1]
    desc_evs = ev_by_cat.get("descriptive_statistics", []) or hygiene_evs
    db_evs = ev_by_cat.get("sqlite_database_schema", []) or hygiene_evs
    reconcile_evs = ev_by_cat.get("mirror_reconciliation", []) or hygiene_evs
    env_evs = ev_by_cat.get("runtime_environment", []) or all_ev_ids[:1]
    fig_evs = ev_by_cat.get("diagnostic_figure", []) or hygiene_evs

    primary_test, primary_evs = _pick_primary_record_and_evidence(primary_ds, ev_by_cat)
    if not primary_evs:
        primary_evs = hygiene_evs

    synthesis_text = (
        primary_ds.get("case_synthesis")
        or (primary_test.get("practical_interpretation") if primary_test else "")
        or report_md[:3000]
    )

    ok_gtests = [x for x in primary_ds.get("group_comparisons", []) if isinstance(x, dict) and x.get("status") == "ok"]
    ok_paired = [x for x in primary_ds.get("paired_comparisons", []) if isinstance(x, dict) and x.get("status") == "ok"]
    ok_assocs = [x for x in primary_ds.get("bivariate_associations", []) if isinstance(x, dict) and x.get("status") == "ok"]
    ok_cont = [x for x in primary_ds.get("contingency_analyses", []) if isinstance(x, dict) and x.get("status") == "ok"]
    reg = primary_ds.get("multiple_regression")
    reg_ok = isinstance(reg, dict) and reg.get("status") == "ok"

    all_tests: list[dict[str, Any]] = []
    all_test_evs: list[str] = []
    for items, cat in (
        (ok_gtests, "group_hypothesis_test"),
        (ok_paired, "paired_hypothesis_test"),
        (ok_assocs, "bivariate_association"),
        (ok_cont, "contingency_analysis"),
    ):
        all_tests.extend(items)
        all_test_evs.extend(ev_by_cat.get(cat, []))
    if reg_ok and reg is not None:
        all_tests.append(reg)
        all_test_evs.extend(ev_by_cat.get("multiple_linear_regression", []))
    if not all_test_evs:
        all_test_evs = primary_evs

    posthoc_all: list[dict[str, Any]] = []
    for gt in ok_gtests:
        for ph in gt.get("posthoc_pairwise") or []:
            posthoc_all.append({"target_col": gt.get("target_col"), "group_col": gt.get("group_col"), **ph})

    effects_bundle = [
        {
            "target": t.get("target_col") or (f"{t.get('x_col')}_vs_{t.get('y_col')}" if t.get("x_col") else t.get("row_col")),
            "test_name": t.get("test_name"),
            "n_valid": t.get("n_valid") or t.get("n_complete_pairs") or primary_ds.get("clean_shape", {}).get("rows"),
            "effect_size_name": t.get("effect_size_name") or ("Adjusted R^2" if "adj_r_squared" in t else None),
            "effect_size_value": t.get("effect_size_value") if "effect_size_value" in t else t.get("adj_r_squared"),
            "ci_95": t.get("ci_95"),
            "p_value": t.get("p_value") if "p_value" in t else t.get("exact_p_value"),
            "adjusted_p_value": t.get("adjusted_p_value"),
        }
        for t in all_tests
    ]

    assumptions_bundle = {
        "dataset_id": ds_id,
        "per_variable_normality": {
            col: ds.get("normality") for col, ds in primary_ds.get("descriptive_statistics", {}).items() if isinstance(ds, dict)
        },
        "test_assumption_checks": [
            {
                "target": t.get("target_col") or t.get("x_col") or t.get("row_col"),
                "test_name": t.get("test_name"),
                "why_selected": t.get("why_selected"),
                "assumption_checks": t.get("assumption_checks"),
            }
            for t in all_tests
        ],
    }

    hygiene_bundle = {
        "dataset_id": ds_id,
        "source_path": primary_ds.get("source_path"),
        "table_name": primary_ds.get("table_name"),
        "sql_query": primary_ds.get("sql_query"),
        "raw_shape": primary_ds.get("raw_shape"),
        "clean_shape": primary_ds.get("clean_shape"),
        "complete_case_rows": primary_ds.get("complete_case_rows"),
        "variant_verification": primary_ds.get("variant_verification"),
        "duplicate_audit": primary_ds.get("duplicate_audit"),
        "duplicate_sensitivity": primary_ds.get("duplicate_sensitivity"),
        "mirror_reconciliation": full_results.get("mirror_reconciliation", []),
        "cleaning_rules_applied": primary_ds.get("cleaning_rules_applied", []),
        "anomalies": primary_ds.get("anomalies", []),
        "needs_human_confirmation": primary_ds.get("needs_human_confirmation", []),
    }

    synthesis_evs = list(dict.fromkeys(hygiene_evs + primary_evs + (all_test_evs[:4]) + (fig_evs[:1])))

    def _lookup_exact_alias(
        key_name: str,
        prop_s: Any,
        ctx_rec: dict[str, Any] | None = None,
        ctx_evs: list[str] | None = None,
    ) -> tuple[Any, list[str]]:
        norm, tokens = _normalize_snake_key(key_name)
        tok_set = set(tokens)
        rec = ctx_rec if ctx_rec is not None else primary_test
        rec_evs = ctx_evs if ctx_evs is not None else primary_evs
        t_hint = prop_s.get("type") if isinstance(prop_s, dict) else None
        if isinstance(t_hint, list):
            non_null = [x for x in t_hint if x != "null"]
            t_hint = non_null[0] if len(non_null) == 1 else None

        # 1. Compound & Model-Specific Exact Aliases FIRST (never hijacked by generic words!)
        if norm in {
            "regression_diagnostics",
            "ols_diagnostics",
            "model_diagnostics",
            "linear_model_diagnostics",
        }:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            return (
                {
                    "assumption_checks": reg.get("assumption_checks"),
                    "influence_diagnostics": reg.get("influence_diagnostics"),
                    "cluster_inference": reg.get("cluster_inference"),
                    "age_curvature_companion": reg.get("age_curvature_companion"),
                },
                ev_by_cat.get("multiple_linear_regression", primary_evs),
            )

        if norm in {"age_curvature", "age_curvature_companion", "log_age_companion", "log_age_comparison", "curvature_analysis"}:
            if not reg_ok or reg is None or not reg.get("age_curvature_companion"):
                return _UNMAPPED, []
            return reg["age_curvature_companion"], ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {"cluster_inference", "cluster_robust_inference"}:
            if not reg_ok or reg is None or not reg.get("cluster_inference"):
                return _UNMAPPED, []
            return reg["cluster_inference"], ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {"influence_diagnostics", "cooks_distance", "leverage_diagnostics"}:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            return reg.get("influence_diagnostics"), ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {"vif", "vifs", "vif_by_predictor", "multicollinearity"}:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            ac = reg.get("assumption_checks") or {}
            val_v = ac.get("max_vif") if t_hint == "number" else ac.get("vif_by_predictor", ac)
            return val_v, ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {"coefficients", "regression_coefficients", "ols_coefficients", "slopes", "model_coefficients"}:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            return reg.get("coefficients", []), ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {
            "multiple_regression",
            "regression",
            "ols_regression",
            "ols_model",
            "regression_model",
            "linear_regression",
            "multivariable_regression",
        }:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            return reg, ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {"r_squared", "r2"}:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            return reg.get("r_squared"), ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {"adj_r_squared", "adjusted_r_squared", "adj_r2"}:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            return reg.get("adj_r_squared"), ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {"rmse", "root_mean_squared_error"}:
            if not reg_ok or reg is None:
                return _UNMAPPED, []
            return reg.get("rmse"), ev_by_cat.get("multiple_linear_regression", primary_evs)

        if norm in {
            "bivariate_associations",
            "correlations",
            "associations",
            "spearman_correlations",
            "predictor_correlations",
            "correlation_analysis",
            "correlation_results",
        }:
            if not ok_assocs:
                return _UNMAPPED, []
            return ok_assocs, ev_by_cat.get("bivariate_association", primary_evs)

        if norm in {"group_comparisons", "omnibus_tests", "omnibus_results", "anova_results", "group_tests"}:
            if not ok_gtests:
                return _UNMAPPED, []
            return ok_gtests, ev_by_cat.get("group_hypothesis_test", primary_evs)

        if norm in {
            "posthoc",
            "posthoc_pairwise",
            "pairwise_comparisons",
            "pairwise_contrasts",
            "post_hoc_comparisons",
            "post_hoc_contrasts",
            "multiple_comparisons",
            "contrasts",
        }:
            if not ok_gtests:
                return _UNMAPPED, []
            return posthoc_all, (ev_by_cat.get("pairwise_posthoc_contrast") or ev_by_cat.get("group_hypothesis_test", primary_evs))

        if norm in {"paired_comparisons", "paired_tests"}:
            if not ok_paired:
                return _UNMAPPED, []
            return ok_paired, ev_by_cat.get("paired_hypothesis_test", primary_evs)

        if norm in {"contingency_analyses", "contingency_tables", "categorical_tests", "chi_square_results"}:
            if not ok_cont:
                return _UNMAPPED, []
            return ok_cont, ev_by_cat.get("contingency_analysis", primary_evs)

        # 2. Primary / Context Record Scalar Fields (Denominator- & Estimand-Aligned!)
        if norm in {"selected_test", "primary_test", "test_name", "method", "statistical_test", "omnibus_test"}:
            return (rec.get("test_name"), rec_evs) if rec and rec.get("test_name") else (_UNMAPPED, [])

        if norm in {"why_selected", "method_rationale", "test_rationale", "selection_rationale"}:
            return (rec.get("why_selected"), rec_evs) if rec and rec.get("why_selected") else (_UNMAPPED, [])

        if norm in {"p_value", "pvalue", "exact_p_value", "raw_p_value", "model_p_value"}:
            if not rec:
                return _UNMAPPED, []
            pv = rec["p_value"] if "p_value" in rec else rec.get("exact_p_value", _UNMAPPED)
            if pv is None and not _schema_allows_null(prop_s):
                return _UNMAPPED, []
            return pv, rec_evs

        if norm in {"adjusted_p_value", "adj_p_value", "p_adj", "fdr_p_value", "q_value", "p_bh_fdr"}:
            if not rec:
                return _UNMAPPED, []
            if rec.get("adjusted_p_value") is not None:
                return rec["adjusted_p_value"], rec_evs
            if rec.get("family_p_bh_fdr") is not None:
                return rec["family_p_bh_fdr"], rec_evs
            if rec.get("planned_family_size_m") == 1 and rec.get("p_value") is not None:
                return rec["p_value"], rec_evs
            if _schema_allows_null(prop_s):
                return None, rec_evs
            return _UNMAPPED, []

        if norm in {"p_holm", "holm_p_value", "family_p_holm"}:
            if not rec:
                return _UNMAPPED, []
            if rec.get("family_p_holm") is not None:
                return rec["family_p_holm"], rec_evs
            if rec.get("planned_family_size_m") == 1 and rec.get("p_value") is not None:
                return rec["p_value"], rec_evs
            if _schema_allows_null(prop_s):
                return None, rec_evs
            return _UNMAPPED, []

        if norm in {"statistic", "test_statistic", "stat", "f_statistic"}:
            if not rec:
                return _UNMAPPED, []
            sv = rec.get("statistic") if rec.get("statistic") is not None else rec.get("f_statistic")
            if sv is None and not _schema_allows_null(prop_s):
                return _UNMAPPED, []
            return sv, rec_evs

        if norm in {"df", "degrees_of_freedom", "dof"}:
            if not rec:
                return _UNMAPPED, []
            dv = rec["df"] if "df" in rec else rec.get("df_residual", _UNMAPPED)
            if dv is None and not _schema_allows_null(prop_s):
                return _UNMAPPED, []
            return dv, rec_evs

        if norm in {"n_valid", "analytic_n", "analyzed_n", "denominator", "complete_cases", "complete_case_rows"}:
            if rec and rec.get("n_valid") is not None:
                return rec["n_valid"], rec_evs
            return primary_ds.get("complete_case_rows"), hygiene_evs

        if norm in {"n", "sample_size", "row_count", "n_rows", "n_clean", "clean_rows"}:
            if ctx_rec is not None and ctx_rec.get("n_valid") is not None:
                return ctx_rec["n_valid"], rec_evs
            if rec and rec.get("n_valid") is not None and norm in {"n", "sample_size"}:
                return rec["n_valid"], rec_evs
            return primary_ds.get("clean_shape", {}).get("rows"), hygiene_evs

        if norm == "effect_size_name":
            return (rec.get("effect_size_name"), rec_evs) if rec and rec.get("effect_size_name") else (_UNMAPPED, [])

        if norm == "effect_size_value":
            if rec and rec.get("effect_size_value") is not None:
                return rec["effect_size_value"], rec_evs
            return _UNMAPPED, []

        if norm in {"effect_size", "effect", "primary_effect_size"}:
            if not rec:
                return _UNMAPPED, []
            ev_val = rec.get("effect_size_value") if "effect_size_value" in rec else rec.get("adj_r_squared")
            if t_hint == "number":
                return (ev_val, rec_evs) if ev_val is not None else (_UNMAPPED, [])
            if t_hint == "string":
                return f"{rec.get('effect_size_name')} = {ev_val} (95% CI {rec.get('ci_95')})", rec_evs
            if t_hint == "array":
                return effects_bundle, all_test_evs
            return (
                {
                    "name": rec.get("effect_size_name", "Adjusted R^2"),
                    "value": ev_val,
                    "ci_95": rec.get("ci_95"),
                    "magnitude": rec.get("effect_magnitude"),
                },
                rec_evs,
            )

        if norm in {"effect_sizes", "all_effect_sizes", "effects_summary"}:
            return (effects_bundle, all_test_evs) if effects_bundle else (_UNMAPPED, [])

        # Exact token match for CI — NEVER substring `"ci"` inside `"significance"` / `"decision"`!
        if norm in {"ci_95", "ci95", "confidence_interval", "ci"} or (
            norm in {"confidence_intervals", "intervals_95"}
        ):
            if norm in {"confidence_intervals", "intervals_95"}:
                return (
                    [{"target": e["target"], "effect_size_name": e["effect_size_name"], "ci_95": e["ci_95"]} for e in effects_bundle],
                    all_test_evs,
                )
            if not rec:
                return _UNMAPPED, []
            ci_v = rec.get("ci_95")
            if ci_v is None:
                return _UNMAPPED, []
            if t_hint == "object":
                return {"lower": ci_v[0], "upper": ci_v[1], "confidence_level": 0.95}, rec_evs
            return ci_v, rec_evs

        # 3. Bundle & Narrative Exact Aliases
        if norm in {"descriptive_statistics", "descriptives", "summary_statistics", "summary_stats"}:
            return primary_ds.get("descriptive_statistics", {}), desc_evs

        if norm in {"assumption_checks", "assumptions", "statistical_assumptions", "normality_checks", "homoscedasticity_checks", "pretest_diagnostics"}:
            if ctx_rec is not None and ctx_rec.get("assumption_checks") is not None:
                return ctx_rec["assumption_checks"], rec_evs
            return assumptions_bundle, all_test_evs

        if norm in {
            "hypothesis_tests",
            "inferential_results",
            "statistical_tests",
            "statistical_results",
            "test_results",
            "inference_summary",
            "analysis_summary",
            "results",
        }:
            if t_hint == "array":
                return all_tests, all_test_evs
            return (
                {
                    "primary_test": rec.get("test_name") if rec else None,
                    "p_value": rec.get("p_value") if rec else None,
                    "adjusted_p_value": rec.get("adjusted_p_value") if rec else None,
                    "effect_size": rec.get("effect_size_value") if rec else None,
                    "effect_size_name": rec.get("effect_size_name") if rec else None,
                    "ci_95": rec.get("ci_95") if rec else None,
                    "n_valid": rec.get("n_valid") if rec else primary_ds.get("clean_shape", {}).get("rows"),
                    "group_comparisons": ok_gtests,
                    "posthoc_pairwise": posthoc_all,
                    "bivariate_associations": ok_assocs,
                    "multiple_regression": reg if reg_ok else None,
                    "paired_comparisons": ok_paired,
                    "contingency_analyses": ok_cont,
                },
                all_test_evs,
            )

        if norm in {
            "data_hygiene",
            "hygiene",
            "cleaning_summary",
            "data_cleaning",
            "cleaning_rules",
            "data_quality",
            "quality_audit",
            "duplicate_audit",
            "missing_values",
            "outliers",
            "anomalies",
        }:
            if norm == "anomalies" or t_hint == "array":
                return primary_ds.get("anomalies", []), hygiene_evs
            if norm == "duplicate_audit":
                return primary_ds.get("duplicate_audit", {}), hygiene_evs
            return hygiene_bundle, hygiene_evs

        if norm in {"sql_query", "executed_sql", "sql"}:
            return (primary_ds.get("sql_query") or "Direct tabular read"), (db_evs if primary_ds.get("sql_query") else hygiene_evs)

        if norm in {"sqlite_databases", "database_schema", "sqlite_schema", "db_profile", "schema_audit"}:
            return (full_results.get("sqlite_databases") or hygiene_bundle), db_evs

        if norm in {"mirror_reconciliation", "source_reconciliation", "authoritative_source"}:
            if t_hint == "string":
                return f"{primary_ds.get('source_path')}::{primary_ds.get('table_name')}", reconcile_evs
            return full_results.get("mirror_reconciliation", []), reconcile_evs

        if norm in {"column_profiles", "data_dictionary", "variable_dictionary", "units", "field_units"}:
            return primary_ds.get("column_profiles", []), hygiene_evs

        if norm in {"figures", "charts", "diagnostic_plots", "visualizations", "chart_selection", "chart_selection_rationale"}:
            return primary_ds.get("chart_selection_rationale", []), fig_evs

        if norm in {"sensitivity_analysis", "duplicate_sensitivity", "replicate_sensitivity", "grain_sensitivity"}:
            dsens = primary_ds.get("duplicate_sensitivity")
            if dsens is None:
                return ({"status": "not_triggered_no_replicates_or_conflicts"}, hygiene_evs) if t_hint != "array" else ([], hygiene_evs)
            return dsens, hygiene_evs

        if norm in {"environment", "environment_manifest", "reproducibility", "runtime_environment"}:
            return full_results.get("environment", {}), env_evs

        if norm in {"limitations", "caveats", "guardrails", "interpretation_boundaries"}:
            lims = (rec.get("limitations", []) if rec else []) or [
                "Observational data do not establish causality; p >= 0.05 never proves equivalence; 95% CIs bound population parameters."
            ]
            return ("\n".join(f"- {x}" for x in lims) if t_hint == "string" else lims), synthesis_evs

        if norm in {
            "interpretation",
            "practical_interpretation",
            "conclusion",
            "conclusions",
            "findings",
            "key_findings",
            "main_findings",
            "main_finding",
            "summary",
            "executive_summary",
            "answer",
            "final_answer",
            "report",
            "discussion",
        }:
            if t_hint == "array":
                items = [synthesis_text] + ([rec["practical_interpretation"]] if rec and rec.get("practical_interpretation") else [])
                return items, synthesis_evs
            if t_hint == "object":
                return (
                    {
                        "synthesis": synthesis_text,
                        "hygiene": hygiene_bundle,
                        "descriptive_statistics": primary_ds.get("descriptive_statistics", {}),
                        "effects_and_cis": effects_bundle,
                    },
                    synthesis_evs,
                )
            return synthesis_text, synthesis_evs

        # Check unambiguous exact token presence for compound snake_case names without substring risk
        if "posthoc" in tok_set or "pairwise" in tok_set:
            return (posthoc_all, ev_by_cat.get("pairwise_posthoc_contrast") or primary_evs) if ok_gtests else (_UNMAPPED, [])

        return _UNMAPPED, []

    def _context_for_parent_key(key_name: str) -> tuple[dict[str, Any] | None, list[str] | None]:
        norm, tok_set = _normalize_snake_key(key_name)
        if "regression" in tok_set or "ols" in tok_set or norm in {"model", "linear_model"}:
            return (reg, ev_by_cat.get("multiple_linear_regression", primary_evs)) if reg_ok else (None, None)
        if ("group" in tok_set or "omnibus" in tok_set or "anova" in tok_set) and ok_gtests:
            return ok_gtests[0], ev_by_cat.get("group_hypothesis_test", primary_evs)[:1]
        if ("correlation" in tok_set or "spearman" in tok_set) and ok_assocs:
            return ok_assocs[0], ev_by_cat.get("bivariate_association", primary_evs)[:1]
        return primary_test, primary_evs

    def _conform_and_project(
        ptr: str,
        key_name: str,
        prop_schema: Any,
        candidate: Any,
        cand_evs: list[str],
        ctx_rec: dict[str, Any] | None,
        ctx_evs: list[str] | None,
    ) -> tuple[Any, dict[str, list[str]]]:
        """Recursively project & conform values to `prop_schema`, tracking ONLY genuinely answered leaves!"""
        local_prov: dict[str, list[str]] = {}

        if isinstance(prop_schema, dict):
            for comb in ("anyOf", "oneOf"):
                branches = prop_schema.get(comb)
                if isinstance(branches, list) and branches:
                    if candidate is None and _schema_allows_null(prop_schema):
                        local_prov[ptr] = cand_evs
                        return None, local_prov
                    for br in branches:
                        if isinstance(br, dict) and br.get("type") == "null":
                            continue
                        val_b, prov_b = _conform_and_project(ptr, key_name, br, candidate, cand_evs, ctx_rec, ctx_evs)
                        if val_b is not _UNMAPPED:
                            errs_b: list[str] = []
                            _builtin_validate_schema(sanitize_for_json(val_b), br, ptr, errs_b)
                            if not errs_b:
                                return val_b, prov_b
                    return _UNMAPPED, {}

        # Object with declared properties: project child-by-child recursively (supports 3+ closed levels!)
        if isinstance(prop_schema, dict) and (
            prop_schema.get("type") == "object"
            or isinstance(prop_schema.get("properties"), dict)
            or isinstance(prop_schema.get("patternProperties"), dict)
        ):
            props = prop_schema.get("properties") if isinstance(prop_schema.get("properties"), dict) else {}
            pat_props = prop_schema.get("patternProperties") if isinstance(prop_schema.get("patternProperties"), dict) else {}
            req_children = set(prop_schema.get("required", [])) if isinstance(prop_schema.get("required"), list) else set()
            sub_ctx_rec, sub_ctx_evs = _context_for_parent_key(key_name)
            if sub_ctx_rec is None and ctx_rec is not None and not any(w in key_name.lower() for w in ("regress", "ols")):
                sub_ctx_rec, sub_ctx_evs = ctx_rec, ctx_evs

            if props:
                src_dict = candidate if isinstance(candidate, dict) else {}
                out_obj: dict[str, Any] = {}
                any_real_child = False
                for child_k, child_s in props.items():
                    child_ptr = f"{ptr}/{_escape_ptr_token(child_k)}"
                    candidates_to_try: list[tuple[Any, list[str]]] = []
                    if child_k in src_dict:
                        candidates_to_try.append((src_dict[child_k], cand_evs))
                    alias_cand, alias_evs = _lookup_exact_alias(child_k, child_s, sub_ctx_rec, sub_ctx_evs)
                    if alias_cand is not _UNMAPPED:
                        candidates_to_try.append((alias_cand, alias_evs))
                    if isinstance(child_s, dict) and (
                        isinstance(child_s.get("properties"), dict)
                        or isinstance(child_s.get("anyOf"), list)
                        or isinstance(child_s.get("oneOf"), list)
                    ):
                        candidates_to_try.append((_UNMAPPED, sub_ctx_evs or cand_evs))

                    child_projected = False
                    for c_cand, c_evs in candidates_to_try:
                        shaped_c, prov_c = _conform_and_project(child_ptr, child_k, child_s, c_cand, c_evs, sub_ctx_rec, sub_ctx_evs)
                        if shaped_c is not _UNMAPPED:
                            errs_c: list[str] = []
                            if isinstance(child_s, dict):
                                _builtin_validate_schema(sanitize_for_json(shaped_c), child_s, child_ptr, errs_c)
                            if not errs_c:
                                out_obj[child_k] = shaped_c
                                local_prov.update(prov_c)
                                any_real_child = True
                                child_projected = True
                                break
                    if child_projected:
                        continue
                    # Required child unmapped: keep structural placeholder for valid JSON checkpoint,
                    # BUT DO NOT record in `local_prov` so `unresolved_required_fields` flags it!
                    if child_k in req_children:
                        out_obj[child_k] = _default_for_schema(child_s)

                if prop_schema.get("additionalProperties") is not False and isinstance(candidate, dict):
                    for extra_k, extra_v in candidate.items():
                        if extra_k not in out_obj:
                            if not pat_props or any(re.search(pat, extra_k) for pat in pat_props):
                                out_obj[extra_k] = extra_v
                                local_prov[f"{ptr}/{_escape_ptr_token(extra_k)}"] = cand_evs
                                any_real_child = True

                if any_real_child:
                    return out_obj, local_prov
                return _UNMAPPED, {}

            # Open / pattern-only object without fixed `properties`
            if candidate is _UNMAPPED:
                return _UNMAPPED, {}
            if isinstance(candidate, dict):
                if pat_props and prop_schema.get("additionalProperties") is False:
                    filtered_d = {k: v for k, v in candidate.items() if any(re.search(p, k) for p in pat_props)}
                    if not filtered_d and candidate:
                        return _UNMAPPED, {}
                    local_prov[ptr] = cand_evs
                    return filtered_d, local_prov
                local_prov[ptr] = cand_evs
                return candidate, local_prov
            return _UNMAPPED, {}

        if candidate is _UNMAPPED:
            return _UNMAPPED, {}

        if not isinstance(prop_schema, dict):
            local_prov[ptr] = cand_evs
            return candidate, local_prov

        if "const" in prop_schema:
            if _json_exact_equal(candidate, prop_schema["const"]):
                local_prov[ptr] = cand_evs
                return candidate, local_prov
            return _UNMAPPED, {}

        if isinstance(prop_schema.get("enum"), list) and prop_schema["enum"]:
            if any(_json_exact_equal(candidate, e) for e in prop_schema["enum"]):
                local_prov[ptr] = cand_evs
                return candidate, local_prov
            return _UNMAPPED, {}

        if candidate is None:
            if _schema_allows_null(prop_schema):
                local_prov[ptr] = cand_evs
                return None, local_prov
            return _UNMAPPED, {}

        t = prop_schema.get("type")
        if isinstance(t, list):
            non_null_t = [x for x in t if x != "null"]
            t = non_null_t[0] if non_null_t else "null"

        if t == "string":
            if isinstance(candidate, str):
                s_out = candidate
            elif isinstance(candidate, (dict, list)):
                dumped = json.dumps(sanitize_for_json(candidate), ensure_ascii=False)
                s_out = synthesis_text if len(dumped) > 4000 else dumped
            else:
                s_out = str(candidate)
            errs_s: list[str] = []
            _builtin_validate_schema(s_out, prop_schema, ptr, errs_s)
            if errs_s:
                return _UNMAPPED, {}
            local_prov[ptr] = cand_evs
            return s_out, local_prov

        if t == "number":
            if isinstance(candidate, (int, float)) and not isinstance(candidate, bool) and math.isfinite(float(candidate)):
                fv = float(candidate)
                errs_n: list[str] = []
                _builtin_validate_schema(fv, prop_schema, ptr, errs_n)
                if not errs_n:
                    local_prov[ptr] = cand_evs
                    return fv, local_prov
            return _UNMAPPED, {}

        if t == "integer":
            if not isinstance(candidate, bool):
                ok_i, iv = _parse_exact_integer(candidate)
                if ok_i:
                    errs_i: list[str] = []
                    _builtin_validate_schema(iv, prop_schema, ptr, errs_i)
                    if not errs_i:
                        local_prov[ptr] = cand_evs
                        return iv, local_prov
            return _UNMAPPED, {}

        if t == "boolean":
            if isinstance(candidate, bool):
                local_prov[ptr] = cand_evs
                return candidate, local_prov
            return _UNMAPPED, {}

        if t == "array":
            if not isinstance(candidate, list):
                return _UNMAPPED, {}
            item_s = prop_schema.get("items")
            shaped_arr: list[Any] = []
            if isinstance(item_s, dict):
                item_allows_null = _schema_allows_null(item_s)
                for idx_el, elem in enumerate(candidate):
                    if elem is None and item_allows_null:
                        # Preserve positional nullable bounds (e.g. `[None, None]` CI)!
                        shaped_arr.append(None)
                        continue
                    ce, _ = _conform_and_project(f"{ptr}/{idx_el}", f"{key_name}_item", item_s, elem, cand_evs, ctx_rec, ctx_evs)
                    if ce is _UNMAPPED:
                        return _UNMAPPED, {}
                    shaped_arr.append(ce)
            else:
                shaped_arr = list(candidate)

            max_it = prop_schema.get("maxItems")
            if isinstance(max_it, int) and len(shaped_arr) > max_it:
                projection_warnings.append(
                    f"max_items_coverage_conflict at {ptr}: computed {len(shaped_arr)} items but schema caps maxItems={max_it} (full table in statistical_results.json)."
                )
                if isinstance(item_s, dict) and item_s.get("type") == "string" and max_it >= 2:
                    shaped_arr = shaped_arr[: max_it - 1] + [
                        f"[Truncated to maxItems={max_it}; complete {len(candidate)}-record table saved in statistical_results.json]"
                    ]
                else:
                    shaped_arr = shaped_arr[:max_it]

            errs_a: list[str] = []
            _builtin_validate_schema(sanitize_for_json(shaped_arr), prop_schema, ptr, errs_a)
            if errs_a:
                return _UNMAPPED, {}
            local_prov[ptr] = cand_evs
            return shaped_arr, local_prov

        local_prov[ptr] = cand_evs
        return candidate, local_prov

    req_set = set(spec.get("required_keys", []))
    target_keys = list(dict.fromkeys(list(spec.get("declared_keys", [])) + list(spec.get("required_keys", []))))

    for key in target_keys:
        if key in META_TOP_KEYS:
            continue
        prop_s = spec.get("property_schemas", {}).get(key)
        ptr = f"/{_escape_ptr_token(key)}"
        ctx_r, ctx_e = _context_for_parent_key(key)
        cand, evs = _lookup_exact_alias(key, prop_s, ctx_r, ctx_e)

        shaped, leaf_prov = _conform_and_project(ptr, key, prop_s, cand, evs, ctx_r, ctx_e)
        if shaped is not _UNMAPPED:
            payload[key] = shaped
            for l_ptr, l_evs in leaf_prov.items():
                ok_g, l_val = get_json_pointer(payload, l_ptr)
                if ok_g:
                    record_provenance_subtree(l_ptr, l_val, l_evs, provenance_map, origin="auto_projection")
        else:
            # Leave optional unmapped fields completely absent!
            if key not in req_set and key in payload:
                del payload[key]

    return provenance_map, projection_warnings


# ---------------------------------------------------------------------------
# Evidence Ledger, Scientific Completion Check & Transactional Finalize
# ---------------------------------------------------------------------------

def load_evidence_ledger(evidence_path: Path | None) -> tuple[bool, dict[str, dict[str, Any]]]:
    index: dict[str, dict[str, Any]] = {}
    if not evidence_path or not evidence_path.is_file():
        return False, index
    for line in evidence_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict) and obj.get("evidence_id"):
                index[str(obj["evidence_id"])] = obj
        except Exception:
            continue
    return True, index


def load_task_completion_status(work_dir: Path | None, output_root: Path) -> tuple[bool, dict[str, Any]]:
    """Verify scientific task completion from `statistical_results.json` when available."""
    for base in ([work_dir] if work_dir else []) + [output_root]:
        if not base or not base.is_dir():
            continue
        sr_path = base / "statistical_results.json"
        if sr_path.is_file():
            try:
                sr = json.loads(sr_path.read_text(encoding="utf-8"))
                if isinstance(sr, dict):
                    tc = sr.get("task_completion")
                    if isinstance(tc, dict) and "complete" in tc:
                        return bool(tc["complete"]), tc
                    datasets = sr.get("datasets", [])
                    failures = sr.get("ingestion_failures", [])
                    ok = bool(datasets) and not failures
                    return ok, {"complete": ok, "datasets_count": len(datasets), "ingestion_failures": len(failures)}
            except Exception as exc:
                return False, {"complete": False, "reason": f"corrupt_statistical_results_json:{exc}"}
    return True, {"complete": True, "source": "standalone_no_pipeline_manifest"}


def promote_work_artifacts(work_dir: Path | None, output_root: Path) -> list[str]:
    """Promote figures (PNG + SVG), CSV contrast tables, JSON stats, ledger & replay script into /app/output."""
    promoted: list[str] = []
    if not work_dir or not work_dir.is_dir():
        return promoted
    fig_src = work_dir / "figures"
    if fig_src.is_dir():
        fig_dst = output_root / "figures"
        fig_dst.mkdir(parents=True, exist_ok=True)
        for img in sorted(fig_src.glob("*")):
            if img.is_file() and img.suffix.lower() in {".png", ".svg", ".pdf"}:
                dst = fig_dst / img.name
                if not dst.exists() or img.resolve() != dst.resolve():
                    shutil.copy2(img, dst)
                promoted.append(str(dst))
    for pattern in (
        "cleaning_rules.json",
        "reproduce_analysis.py",
        "environment_manifest.json",
        "analysis_report.md",
        "statistical_results.json",
        "evidence_ledger.jsonl",
        "executed_plan.json",
        "outlier_and_duplicate_ledger.json",
        "row_locator_map.json",
        "omnibus_diagnostics_*.csv",
        "pairwise_contrasts_*.csv",
        "regression_coefficients_*.csv",
    ):
        for src in sorted(work_dir.glob(pattern)):
            if src.is_file():
                dst = output_root / src.name
                if not dst.exists() or src.resolve() != dst.resolve():
                    shutil.copy2(src, dst)
                    promoted.append(str(dst))
    return promoted


def _is_leaf_provenance_verified(
    ptr: str,
    cur_val: Any,
    provenance_map: dict[str, dict[str, Any]],
    ledger_present: bool,
    evidence_index: dict[str, dict[str, Any]],
) -> bool:
    meta = provenance_map.get(ptr)
    if not isinstance(meta, dict):
        return False
    if meta.get("value_digest") != canonical_value_digest(cur_val):
        return False
    ev_ids = meta.get("evidence_ids")
    if ledger_present:
        if not isinstance(ev_ids, list) or len(ev_ids) == 0:
            return False
        if any(str(e) not in evidence_index for e in ev_ids):
            return False
    return True


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    evidence_path: Path | None = None,
    work_dir: Path | None = None,
    output_root: Path | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Transactionally validate patches, citations, scientific completion & schema; preserve valid result on rejection."""
    spec = inspect_case_contract(case_path, include_task_md=True)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    schema_warnings: list[str] = []
    patch_errors: list[str] = []
    cited_evidence_ids: list[str] = []
    missing_evidence_ids: list[str] = []

    if spec.get("closed_schema_omits_case_id"):
        schema_warnings.append(
            "closed_schema_omits_case_id: output_contract sets additionalProperties=false without declaring 'case_id'."
        )
    if spec.get("case_parse_error"):
        patch_errors.append(str(spec["case_parse_error"]))

    if evidence_path is None:
        for cand_ev in ([work_dir / "evidence_ledger.jsonl"] if work_dir else []) + [out_dir / "evidence_ledger.jsonl"]:
            if cand_ev and cand_ev.is_file():
                evidence_path = cand_ev
                break
    ledger_present, evidence_index = load_evidence_ledger(evidence_path)
    task_complete, task_completion_detail = load_task_completion_status(work_dir, out_dir)

    previous_valid_payload: dict[str, Any] | None = None
    if result_path.is_file():
        try:
            loaded = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                payload = copy.deepcopy(loaded)
                prev_errs = validate_against_contract(sanitize_for_json(loaded), spec)
                if not prev_errs:
                    previous_valid_payload = loaded
            else:
                payload = init_checkpoint(spec, result_path, preserve_existing_valid=False, work_dir=work_dir)
        except Exception:
            payload = init_checkpoint(spec, result_path, preserve_existing_valid=False, work_dir=work_dir)
    else:
        payload = init_checkpoint(spec, result_path, preserve_existing_valid=False, work_dir=work_dir)

    provenance_map = load_answer_provenance(work_dir, result_path, expected_case_id=spec["case_id"])
    prov_candidate = copy.deepcopy(provenance_map)

    for k, default_v in spec["initial_fields"].items():
        if k not in payload:
            payload[k] = copy.deepcopy(default_v)

    patch_applied = False
    if patch_path is not None and patch_path.exists():
        try:
            pdata = json.loads(patch_path.read_text(encoding="utf-8"))
        except Exception as exc:
            pdata = None
            patch_errors.append(f"Failed to parse patch file {patch_path}: {exc}")

        if pdata is not None and not isinstance(pdata, dict):
            patch_errors.append(f"Patch root in {patch_path} must be a JSON object, got {type(pdata).__name__}")
        elif isinstance(pdata, dict):
            candidate = copy.deepcopy(payload)
            if "patches" in pdata:
                if not isinstance(pdata["patches"], list):
                    patch_errors.append("Field 'patches' in patch file must be a JSON array")
                else:
                    for idx_p, entry in enumerate(pdata["patches"]):
                        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].strip():
                            patch_errors.append(f"Patch[{idx_p}] must be an object with a non-empty string 'path'")
                            continue
                        if "value" not in entry:
                            patch_errors.append(f"Patch[{idx_p}] ('{entry['path']}') missing required 'value' key")
                            continue
                        ptr = entry["path"].strip()
                        top_tok = ptr.split("/")[1].replace("~1", "/").replace("~0", "~") if ptr.startswith("/") and len(ptr.split("/")) > 1 else ptr
                        is_meta_target = top_tok in META_TOP_KEYS

                        ev_ids_raw = entry.get("evidence_ids")
                        ev_list: list[str] = []
                        if isinstance(ev_ids_raw, list):
                            ev_list = [str(e).strip() for e in ev_ids_raw if str(e).strip()]
                        elif ev_ids_raw is not None:
                            patch_errors.append(f"Patch[{idx_p}] 'evidence_ids' must be a list of strings")

                        if ledger_present and not is_meta_target and not ev_list:
                            patch_errors.append(
                                f"Patch[{idx_p}] ('{ptr}') missing required non-empty 'evidence_ids' citation from evidence_ledger.jsonl"
                            )
                        for s_eid in ev_list:
                            cited_evidence_ids.append(s_eid)
                            if not ledger_present or s_eid not in evidence_index:
                                if s_eid not in missing_evidence_ids:
                                    missing_evidence_ids.append(s_eid)

                        if ptr not in ("/case_id", "case_id"):
                            try:
                                norm_ptr = set_json_pointer(candidate, ptr, copy.deepcopy(entry["value"]))
                                patch_applied = True
                                if not is_meta_target and (not ledger_present or (ev_list and all(e in evidence_index for e in ev_list))):
                                    record_provenance_subtree(norm_ptr, entry["value"], ev_list, prov_candidate, origin="agent_patch")
                            except Exception as exc:
                                patch_errors.append(f"Patch[{idx_p}] pointer '{ptr}' failed: {exc}")
            else:
                top_evs_raw = pdata.get("evidence_ids")
                top_evs = [str(e).strip() for e in top_evs_raw if str(e).strip()] if isinstance(top_evs_raw, list) else []
                for s_eid in top_evs:
                    cited_evidence_ids.append(s_eid)
                    if not ledger_present or s_eid not in evidence_index:
                        if s_eid not in missing_evidence_ids:
                            missing_evidence_ids.append(s_eid)

                substantive_keys = [k for k in pdata if k not in ("case_id", "_note", "patches", "evidence_ids") and k not in META_TOP_KEYS]
                if substantive_keys and ledger_present and not top_evs:
                    patch_errors.append("Flat patch object modifying contract fields must include top-level non-empty 'evidence_ids'.")

                for k in substantive_keys:
                    candidate[k] = copy.deepcopy(pdata[k])
                    patch_applied = True
                    if not ledger_present or (top_evs and all(e in evidence_index for e in top_evs)):
                        record_provenance_subtree(f"/{_escape_ptr_token(k)}", pdata[k], top_evs, prov_candidate, origin="agent_patch")
            payload = candidate

    # Coerce against declared property schemas AND re-sync provenance digests when lossless coercion applied
    for k, prop_schema in spec.get("property_schemas", {}).items():
        if k in payload and k != "case_id":
            ptr_k = f"/{_escape_ptr_token(k)}"
            before_val = copy.deepcopy(payload[k])
            coerced_val = _coerce_value_to_schema(payload[k], prop_schema, k, schema_warnings)
            payload[k] = coerced_val
            if ptr_k in prov_candidate and canonical_value_digest(before_val) == prov_candidate[ptr_k]["value_digest"]:
                record_provenance_subtree(
                    ptr_k,
                    coerced_val,
                    prov_candidate[ptr_k].get("evidence_ids", []),
                    prov_candidate,
                    origin=prov_candidate[ptr_k].get("origin", "coerced"),
                )

    if not spec["allows_extra_top_keys"]:
        for k in list(payload.keys()):
            if not can_write_key(k, spec):
                schema_warnings.append(f"Stripped unauthorized top-level key '{k}' (additionalProperties=false)")
                del payload[k]

    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]

    if isinstance(payload.get("sources"), list):
        for s_item in payload["sources"]:
            if isinstance(s_item, dict) and s_item.get("evidence_id"):
                s_eid = str(s_item["evidence_id"])
                if evidence_path is not None and (not ledger_present or s_eid not in evidence_index):
                    if s_eid not in missing_evidence_ids:
                        missing_evidence_ids.append(s_eid)

    if cited_evidence_ids and can_write_key("sources", spec):
        for eid in dict.fromkeys(cited_evidence_ids):
            if ledger_present and eid in evidence_index:
                append_contract_list_item(payload, "sources", evidence_index[eid], spec, deduplicate=True)

    promoted = promote_work_artifacts(work_dir, out_dir)

    # Check leaf-level required answer fulfillment via cryptographic digest + verified evidence!
    unresolved: list[str] = []
    for ptr, leaf_schema in spec["required_leaf_pointers"].items():
        present, cur_val = get_json_pointer(payload, ptr)
        if not present:
            unresolved.append(ptr)
            continue
        if cur_val is None and not _schema_allows_null(leaf_schema):
            unresolved.append(ptr)
            continue
        if not _is_leaf_provenance_verified(ptr, cur_val, prov_candidate, ledger_present, evidence_index):
            unresolved.append(ptr)

    # Remove stale uncertainty entries for resolved leaves when a repair patch succeeded!
    if isinstance(payload.get("uncertainty"), list) and not unresolved:
        payload["uncertainty"] = [
            u for u in payload["uncertainty"]
            if not (isinstance(u, dict) and u.get("issue_type") == "unresolved_required_leaves")
        ]

    if not task_complete:
        append_contract_list_item(
            payload,
            "uncertainty",
            {
                "issue_type": "incomplete_requested_statistical_analysis",
                "task_completion": task_completion_detail,
                "detail": f"Requested statistical analysis did not complete cleanly: {task_completion_detail}",
            },
            spec,
            deduplicate=True,
        )

    if unresolved:
        append_contract_list_item(
            payload,
            "uncertainty",
            {
                "issue_type": "unresolved_required_leaves",
                "pointers": unresolved,
                "detail": f"Required contract leaf paths still lack verified evidence-bound values: {unresolved}",
            },
            spec,
            deduplicate=True,
        )

    # Validate candidate schema BEFORE deciding final status and BEFORE touching disk!
    pre_sanitized = sanitize_for_json(payload)
    validation_errors = validate_against_contract(pre_sanitized, spec)
    schema_valid = len(validation_errors) == 0

    hard_rejection = bool(patch_errors or missing_evidence_ids or not schema_valid)
    all_gates_green = bool(schema_valid and task_complete and not unresolved and not patch_errors and not missing_evidence_ids)

    enum_status_conflict = False
    if can_write_key("status", spec):
        if all_gates_green:
            # Automatically promote repaired `partial -> success` when every required leaf, citation, schema & analysis gate passes!
            st, enum_status_conflict = choose_status("success", spec.get("status_enum"), schema_warnings)
            payload["status"] = st
        else:
            desired_non_ok = "partial" if task_complete else "failed"
            st, enum_status_conflict = choose_status(desired_non_ok, spec.get("status_enum"), schema_warnings)
            payload["status"] = st

    append_contract_list_item(
        payload,
        "change_records",
        {
            "timestamp": utc_now_iso(),
            "stage": "finalize",
            "detail": (
                f"Finalized result.json (contract={spec['contract_kind']}, patch_applied={patch_applied}, "
                f"task_complete={task_complete}, unresolved={unresolved}, schema_errors={len(validation_errors)})."
            ),
        },
        spec,
        deduplicate=True,
    )

    sanitized_candidate = sanitize_for_json(payload)
    validation_errors = validate_against_contract(sanitized_candidate, spec)
    schema_valid = len(validation_errors) == 0
    hard_rejection = bool(patch_errors or missing_evidence_ids or not schema_valid)

    committed = True
    retained_previous = False
    if hard_rejection and previous_valid_payload is not None:
        # Non-destructive transactional rollback: preserve last valid checkpoint on disk!
        committed = False
        retained_previous = True
        final_status_field = previous_valid_payload.get("status")
    else:
        atomic_write_json(result_path, sanitized_candidate)
        save_answer_provenance(prov_candidate, spec["case_id"], work_dir, result_path)
        final_status_field = sanitized_candidate.get("status")

    strict_passed = bool(
        committed
        and schema_valid
        and task_complete
        and len(patch_errors) == 0
        and len(missing_evidence_ids) == 0
        and len(unresolved) == 0
        and not enum_status_conflict
    )

    report = {
        "status": "finalized" if committed else "rejected_preserved_previous_checkpoint",
        "committed": committed,
        "retained_previous_valid_result": retained_previous,
        "strict_passed": strict_passed,
        "schema_valid": schema_valid,
        "task_complete": task_complete,
        "task_completion_detail": task_completion_detail,
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "final_status_field": final_status_field,
        "enum_status_conflict": enum_status_conflict,
        "validation_errors": validation_errors,
        "patch_errors": patch_errors,
        "unresolved_required_fields": unresolved,
        "missing_evidence_ids": missing_evidence_ids,
        "schema_warnings": schema_warnings,
        "promoted_artifacts": promoted,
    }
    if work_dir and work_dir.is_dir():
        atomic_write_json(work_dir / "contract_validation_report.json", report)
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard, evidence-bound projector & finalizer v4.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Write immediate lightweight partial checkpoint")
    p_init.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p_init.add_argument("--result", type=Path, required=True)
    p_init.add_argument("--work-dir", type=Path, required=False, default=None)

    p_disc = sub.add_parser("discover", help="Discover SQLite, tabular, and dictionary inputs")
    p_disc.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p_disc.add_argument("--extra-root", type=Path, action="append", default=[])

    p_fin = sub.add_parser("finalize", help="Transactionally finalize and validate result.json")
    p_fin.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p_fin.add_argument("--result", type=Path, required=True)
    p_fin.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p_fin.add_argument("--evidence", type=Path, required=False, default=None)
    p_fin.add_argument("--work-dir", type=Path, required=False, default=None)
    p_fin.add_argument("--output-root", type=Path, required=False, default=None)
    p_fin.add_argument("--strict", action="store_true")

    args = ap.parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case if args.case.exists() else None, include_task_md=False)
        init_checkpoint(spec, args.result, work_dir=args.work_dir)
        print(dumps_strict_json({"status": "initialized", "case_id": spec["case_id"]}).strip())
        return 0
    if args.cmd == "discover":
        info = discover_case_inputs(args.case if args.case.exists() else None, args.extra_root)
        print(dumps_strict_json(info).strip())
        return 0
    if args.cmd == "finalize":
        res = finalize_result(
            case_path=args.case if args.case.exists() else None,
            result_path=args.result,
            patch_path=args.patch_if_present,
            evidence_path=args.evidence,
            work_dir=args.work_dir,
            output_root=args.output_root,
            strict=args.strict,
        )
        print(dumps_strict_json(res).strip())
        if args.strict and not res["strict_passed"]:
            return 2
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
