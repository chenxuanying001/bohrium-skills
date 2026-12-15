#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Strict JSON Schema Validator & Evidence Projector (v5.0).

v5.0 upgrades addressing Codex v3 P0/P1 audit:
1. Unified contract normalization across `json_schema`, `field_descriptor_list`, `field_map`, and `key_list`.
2. Full JSON Schema validation: local `$ref` (`#/$defs/...`, `#/definitions/...`), `allOf`, `anyOf`,
   exclusive `oneOf` (rejecting >=2 matching branches) WITH sibling-constraint evaluation, `const`
   (strict bool vs int equality), `not`, `enum`, `pattern`, `minimum`/`maximum`/`exclusiveMinimum`/
   `exclusiveMaximum`, `minLength`/`maxLength`, `minItems`/`maxItems`, `additionalProperties`, and
   explicit unsupported-reference/keyword diagnostics.
3. Strict type handling: never coerces string `"false"` to `True`, never rounds fractional `1.7` to `2`,
   and never silently strips misspelled patch pointers on closed objects.
4. Parent-evidence-first projection + distinct `_UNMAPPED` sentinel: resolves nested properties from
   their actual parent evidence object first (`source_reconciliation.primary_rows`,
   `duplicate_analysis.exact_observation_excess_rows`, `artifacts.analysis_report_md`, scoped
   `ols_regression.analyzed_n`), distinguishes unmapped defaults from evidence-backed `0`/`[]`/`null`
   (such as singleton `null` CIs), and emits residual pointer diagnostics.
5. Non-silent transactional patch validation with typed evidence bindings (`{"$metric": ...}`,
   `{"$metric_formatted": ...}`, `{"$evidence": ...}`, `{{metric:...}}`), strict RFC-6901 pointer
   parsing (`"/"` targets property `""`, negative array indices rejected), and unified Stage 5 sealing.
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

_UNMAPPED = object()

SUPPORTED_SCHEMA_DIALECT_FRAGMENTS = (
    "json-schema.org/draft-04",
    "json-schema.org/draft-06",
    "json-schema.org/draft-07",
    "json-schema.org/draft/2019-09",
    "json-schema.org/draft/2020-12",
)

UNSUPPORTED_SCHEMA_KEYWORDS = {
    "dependentSchemas",
    "unevaluatedProperties",
    "unevaluatedItems",
}

INLINE_METRIC_TEMPLATE_RE = re.compile(r"\{\{\s*\$?metric:([A-Za-z0-9_.\-]+)\s*\}\}")
PROSE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_/.])([+-]?(?:\d+\.\d+|\d+\.|\.\d+|\d+)(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_/.])"
)

# Domain-specific parent keys whose children MUST NOT fall back to unrelated global scalar candidates
DOMAIN_SCOPED_CONTAINERS = {
    "source_reconciliation",
    "reconciliation",
    "duplicate_analysis",
    "duplicates",
    "replicate_summary",
    "duplicate_grain_analysis",
    "ols_regression",
    "regression",
    "ols_regression_summary",
    "age_strata",
    "curing_age_strata",
    "strata_summary",
    "age_strata_summary",
    "cleaning_summary",
    "cleaning_rules",
    "artifacts",
    "quality_evidence",
    "anomaly_report",
    "field_alignment",
    "field_alignment_summary",
    "query_results",
    "sql_results",
    "verification",
    "verification_summary",
    "standardized_profiles",
    "z_score_profiles",
    "model_comparison",
}

PARENT_SCOPED_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "source_reconciliation": {
        "primary_row_count": ("primary_rows",),
        "companion_row_count": ("companion_rows",),
        "exact_match": ("exact_value_parity", "numeric_multiset_exact_match"),
        "multiset_match": ("numeric_multiset_exact_match",),
        "discrepancy_rows": ("discrepancy_rows_1based",),
        "analyzed_n": ("primary_rows",),
    },
    "duplicate_analysis": {
        "excess_duplicate_rows": ("exact_observation_excess_rows",),
        "excess_rows": ("exact_observation_excess_rows",),
        "duplicate_clusters": ("exact_observation_clusters",),
        "cluster_count": ("exact_observation_clusters",),
        "member_rows": ("exact_observation_member_rows",),
    },
    "ols_regression": {
        "analyzed_n": ("n",),
        "sample_size": ("n",),
        "valid_n": ("n",),
        "f_stat": ("classical_f_stat", "f_stat"),
        "statistic": ("classical_f_stat", "f_stat"),
        "f_pval": ("classical_f_pval", "f_pval"),
        "p_value": ("classical_f_pval", "f_pval"),
        "pval": ("classical_f_pval", "f_pval"),
        "rmse": ("in_sample_rmse", "rmse"),
        "mae": ("in_sample_mae", "mae"),
        "bp_p": ("bp_heteroskedasticity_p", "bp_lm_pval"),
        "shapiro_p": ("residual_shapiro_p",),
    },
    "age_strata": {
        "analyzed_n": ("total_n",),
        "n": ("total_n",),
        "sample_size": ("total_n",),
        "trend_rho": ("spearman_trend_rho",),
        "trend_p": ("spearman_trend_p",),
    },
    "cleaning_summary": {
        "raw_n": ("raw_row_count",),
        "dropped_n": ("total_dropped_n",),
        "cleaned_n": ("cleaned_row_count",),
        "analyzed_n": ("cleaned_row_count",),
    },
    "artifacts": {
        "report_path": ("analysis_report_md",),
        "report_md": ("analysis_report_md",),
        "cleaned_csv": ("cleaned_dataset_csv",),
        "cleaned_dataset_path": ("cleaned_dataset_csv",),
        "raw_snapshot_csv": ("aligned_raw_snapshot_csv",),
        "sql_log_json": ("sql_execution_log_json",),
    },
}
# Share alias tables across synonym parent names
PARENT_SCOPED_ALIASES["reconciliation"] = PARENT_SCOPED_ALIASES["source_reconciliation"]
PARENT_SCOPED_ALIASES["duplicates"] = PARENT_SCOPED_ALIASES["duplicate_analysis"]
PARENT_SCOPED_ALIASES["replicate_summary"] = PARENT_SCOPED_ALIASES["duplicate_analysis"]
PARENT_SCOPED_ALIASES["duplicate_grain_analysis"] = PARENT_SCOPED_ALIASES["duplicate_analysis"]
PARENT_SCOPED_ALIASES["regression"] = PARENT_SCOPED_ALIASES["ols_regression"]
PARENT_SCOPED_ALIASES["ols_regression_summary"] = PARENT_SCOPED_ALIASES["ols_regression"]
PARENT_SCOPED_ALIASES["curing_age_strata"] = PARENT_SCOPED_ALIASES["age_strata"]
PARENT_SCOPED_ALIASES["strata_summary"] = PARENT_SCOPED_ALIASES["age_strata"]
PARENT_SCOPED_ALIASES["age_strata_summary"] = PARENT_SCOPED_ALIASES["age_strata"]
PARENT_SCOPED_ALIASES["cleaning_rules"] = PARENT_SCOPED_ALIASES["cleaning_summary"]


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256_bytes_of_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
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


def sanitize_json_value(obj: Any) -> Any:
    """Recursively convert NaN/Inf/numpy scalars into strict RFC-8259 JSON values."""
    if obj is _UNMAPPED:
        return None
    if obj is None or isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return float(obj)
    if hasattr(obj, "item") and callable(getattr(obj, "item")):
        try:
            return sanitize_json_value(obj.item())
        except Exception:
            return str(obj)
    if isinstance(obj, dict):
        return {str(k): sanitize_json_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json_value(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


def _json_strict_equal(a: Any, b: Any) -> bool:
    """RFC-8259 JSON value equality where `True != 1` and `False != 0`."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_strict_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(_json_strict_equal(a[k], b[k]) for k in a)
    return a == b


def escape_json_pointer_token(token: str) -> str:
    return str(token).replace("~", "~0").replace("/", "~1")


def parse_json_pointer(pointer: str) -> list[str]:
    """Strict RFC-6901 JSON Pointer parser. `""` -> `[]` (root); `"/"` -> `[""]` (empty-string key)."""
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise ValueError(f"Invalid JSON Pointer {pointer!r}: must start with '/' or be empty string ''.")
    raw_tokens = pointer[1:].split("/")
    out: list[str] = []
    for tok in raw_tokens:
        if "~" in tok:
            # Verify only ~0 and ~1 appear
            i = 0
            while i < len(tok):
                if tok[i] == "~":
                    if i + 1 >= len(tok) or tok[i + 1] not in ("0", "1"):
                        raise ValueError(f"Invalid JSON Pointer escape in token {tok!r} of {pointer!r}.")
                    i += 2
                else:
                    i += 1
        out.append(tok.replace("~1", "/").replace("~0", "~"))
    return out


def resolve_json_pointer(doc: Any, pointer: str) -> tuple[bool, Any]:
    """Resolve an RFC-6901 JSON Pointer against `doc`, returning `(found, value)`."""
    try:
        tokens = parse_json_pointer(pointer)
    except ValueError:
        return False, None
    cur = doc
    for tok in tokens:
        if isinstance(cur, dict):
            if tok not in cur:
                return False, None
            cur = cur[tok]
        elif isinstance(cur, list):
            if not (tok == "0" or (tok.isdigit() and not tok.startswith("0"))):
                return False, None
            idx = int(tok)
            if idx < 0 or idx >= len(cur):
                return False, None
            cur = cur[idx]
        else:
            return False, None
    return True, cur


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Locate and parse environment/resources.yaml, resolving relative file paths and reporting parse issues."""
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
            items: list[Any] = []
            if isinstance(data, dict):
                for list_field in ("resources", "datasets", "files", "tools", "items"):
                    val = data.get(list_field)
                    if isinstance(val, list):
                        items.extend(val)
            elif isinstance(data, list):
                items = data
            for item in items:
                if isinstance(item, dict):
                    name = str(item.get("name") or item.get("id") or "")
                    kind = str(item.get("kind") or item.get("type") or "")
                    raw_p = item.get("path") or item.get("file") or item.get("uri")
                    if raw_p:
                        p = Path(str(raw_p))
                        full = p if p.is_absolute() else (base_dir / p)
                        if not full.exists() and not p.is_absolute():
                            alt = base_dir.parent / p
                            if alt.exists():
                                full = alt
                        resolved_files[name or str(raw_p)] = str(full.resolve()) if full.exists() else str(full)
                    elif kind.lower() == "tool" and name:
                        tools_declared.append(name)
                elif isinstance(item, str):
                    tools_declared.append(item)
            return {
                "present": True,
                "manifest_path": str(cand),
                "sha256": sha256_bytes_of_file(cand),
                "parse_error": parse_error,
                "data": sanitize_json_value(data),
                "resolved_paths": resolved_files,
                "declared_tools": tools_declared,
            }
    return {"present": False, "parse_error": None, "resolved_paths": {}, "declared_tools": []}


def _resolve_schema_ref(
    ref_str: str, root_schema: dict[str, Any] | None
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(ref_str, str) or not ref_str:
        return None, "Empty $ref string"
    if not root_schema or not isinstance(root_schema, dict):
        return None, f"Cannot resolve $ref {ref_str!r} without root schema"
    if ref_str == "#":
        return root_schema, None
    if not ref_str.startswith("#/"):
        return None, f"Unsupported external $ref {ref_str!r}"
    found, target = resolve_json_pointer(root_schema, ref_str[1:])
    if not found or not isinstance(target, dict):
        return None, f"Unresolvable local $ref {ref_str!r}"
    return target, None


def _deref_schema(
    prop_schema: Any, root_schema: dict[str, Any] | None, seen_refs: set[str] | None = None
) -> tuple[Any, str | None]:
    if not isinstance(prop_schema, dict) or "$ref" not in prop_schema:
        return prop_schema, None
    seen = set(seen_refs or set())
    ref_str = str(prop_schema["$ref"])
    if ref_str in seen:
        return None, f"Cyclic $ref detected: {ref_str!r}"
    seen.add(ref_str)
    target, err = _resolve_schema_ref(ref_str, root_schema)
    if err or target is None:
        return None, err
    merged = dict(target)
    for k, v in prop_schema.items():
        if k != "$ref":
            merged[k] = v
    if "$ref" in merged:
        return _deref_schema(merged, root_schema, seen)
    return merged, None


def _default_for_schema(prop_schema: Any, root_schema: dict[str, Any] | None = None) -> Any:
    if isinstance(prop_schema, dict) and "$ref" in prop_schema:
        deref, err = _deref_schema(prop_schema, root_schema)
        if not err and isinstance(deref, dict):
            prop_schema = deref
    if not isinstance(prop_schema, dict):
        return None
    if "const" in prop_schema:
        return copy.deepcopy(prop_schema["const"])
    if "default" in prop_schema:
        return copy.deepcopy(prop_schema["default"])
    if isinstance(prop_schema.get("allOf"), list) and prop_schema["allOf"]:
        merged_props: dict[str, Any] = {}
        for sub in prop_schema["allOf"]:
            d = _default_for_schema(sub, root_schema)
            if isinstance(d, dict):
                merged_props.update(d)
        if merged_props:
            return merged_props
    for comb in ("anyOf", "oneOf"):
        if isinstance(prop_schema.get(comb), list) and prop_schema[comb]:
            non_null = [s for s in prop_schema[comb] if isinstance(s, dict) and s.get("type") != "null"]
            return _default_for_schema(non_null[0] if non_null else prop_schema[comb][0], root_schema)
    enum_vals = prop_schema.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "partially_completed", "pending", "incomplete", "unverifiable"):
            for ev in enum_vals:
                if isinstance(ev, str) and ev == pref:
                    return ev
        return copy.deepcopy(enum_vals[0])
    t = prop_schema.get("type")
    if isinstance(t, list):
        if "null" in t:
            return None
        t = t[0] if t else "string"
    if t == "string":
        return ""
    if t == "array":
        return []
    if t == "object" or "properties" in prop_schema:
        out: dict[str, Any] = {}
        props = prop_schema.get("properties", {})
        if isinstance(props, dict):
            for k, v in props.items():
                out[k] = _default_for_schema(v, root_schema)
        return out
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        return 0
    return None


def _expected_schema_type(prop_schema: Any, root_schema: dict[str, Any] | None = None) -> str | None:
    if isinstance(prop_schema, dict) and "$ref" in prop_schema:
        deref, err = _deref_schema(prop_schema, root_schema)
        if not err and isinstance(deref, dict):
            prop_schema = deref
    if not isinstance(prop_schema, dict):
        return None
    if "const" in prop_schema:
        cv = prop_schema["const"]
        if cv is None:
            return "null"
        if isinstance(cv, bool):
            return "boolean"
        if isinstance(cv, int):
            return "integer"
        if isinstance(cv, float):
            return "number"
        if isinstance(cv, str):
            return "string"
        if isinstance(cv, list):
            return "array"
        if isinstance(cv, dict):
            return "object"
    for comb in ("anyOf", "oneOf", "allOf"):
        if isinstance(prop_schema.get(comb), list):
            for s in prop_schema[comb]:
                et = _expected_schema_type(s, root_schema)
                if et and et != "null":
                    return et
    t = prop_schema.get("type")
    if isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        return str(non_null[0]) if non_null else "null"
    if t:
        return str(t)
    if "properties" in prop_schema:
        return "object"
    if "items" in prop_schema:
        return "array"
    return None


def _allows_null_schema(prop_schema: Any, root_schema: dict[str, Any] | None = None) -> bool:
    if isinstance(prop_schema, dict) and "$ref" in prop_schema:
        deref, err = _deref_schema(prop_schema, root_schema)
        if not err and isinstance(deref, dict):
            prop_schema = deref
    if not isinstance(prop_schema, dict):
        return True
    t = prop_schema.get("type")
    if t == "null" or (isinstance(t, list) and "null" in t):
        return True
    if "const" in prop_schema and prop_schema["const"] is None:
        return True
    if isinstance(prop_schema.get("enum"), list) and any(x is None for x in prop_schema["enum"]):
        return True
    for comb in ("anyOf", "oneOf"):
        if isinstance(prop_schema.get(comb), list):
            if any(_allows_null_schema(sub, root_schema) for sub in prop_schema[comb]):
                return True
    if not any(k in prop_schema for k in ("type", "properties", "items", "enum", "const", "anyOf", "oneOf", "allOf")):
        return True
    return False


def _matches_single_type(val: Any, t: str) -> bool:
    if t == "null":
        return val is None
    if t == "boolean":
        return isinstance(val, bool)
    if t == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if t == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))
    if t == "string":
        return isinstance(val, str)
    if t == "array":
        return isinstance(val, list)
    if t == "object":
        return isinstance(val, dict)
    return True


def validate_json_schema(
    instance: Any,
    schema: Any,
    path: str = "$",
    root_schema: dict[str, Any] | None = None,
    _seen_refs: set[str] | None = None,
) -> list[str]:
    """Strict recursive JSON Schema validator supporting `$ref`, `allOf`, `anyOf`, exclusive `oneOf` + siblings, `const`."""
    if isinstance(schema, bool):
        return [] if schema else [f"{path}: schema is boolean false (all values forbidden)"]
    if not isinstance(schema, dict):
        return []
    if root_schema is None:
        root_schema = schema

    errors: list[str] = []

    # Check declared $schema dialect at root
    if path == "$" and isinstance(schema.get("$schema"), str):
        decl_dialect = schema["$schema"].lower()
        if not any(frag in decl_dialect for frag in SUPPORTED_SCHEMA_DIALECT_FRAGMENTS):
            errors.append(f"{path}: unsupported $schema dialect {schema['$schema']!r}")

    for unsup_kw in UNSUPPORTED_SCHEMA_KEYWORDS:
        if unsup_kw in schema:
            errors.append(f"{path}: unsupported JSON Schema keyword {unsup_kw!r}")

    if "$ref" in schema:
        ref_str = str(schema["$ref"])
        seen = set(_seen_refs or set())
        if ref_str in seen:
            errors.append(f"{path}: cyclic $ref {ref_str!r}")
            return errors
        seen.add(ref_str)
        target, ref_err = _resolve_schema_ref(ref_str, root_schema)
        if ref_err or target is None:
            errors.append(f"{path}: {ref_err}")
            return errors
        errors.extend(validate_json_schema(instance, target, path, root_schema, seen))
        # Continue evaluating sibling keywords (Draft 2019-09 / 2020-12 compatibility)
        sibling_schema = {k: v for k, v in schema.items() if k != "$ref"}
        if sibling_schema:
            errors.extend(validate_json_schema(instance, sibling_schema, path, root_schema, seen))
        return errors

    # Combinators MUST NOT return early before sibling constraints on the same schema node!
    if isinstance(schema.get("allOf"), list) and schema["allOf"]:
        for idx_b, sub in enumerate(schema["allOf"]):
            sub_errs = validate_json_schema(instance, sub, path, root_schema, _seen_refs)
            if sub_errs:
                errors.append(f"{path}: failed allOf[{idx_b}]: {sub_errs[0]}")

    if isinstance(schema.get("anyOf"), list) and schema["anyOf"]:
        any_ok = any(len(validate_json_schema(instance, sub, path, root_schema, _seen_refs)) == 0 for sub in schema["anyOf"])
        if not any_ok:
            errors.append(f"{path}: value did not satisfy any anyOf branch")

    if isinstance(schema.get("oneOf"), list) and schema["oneOf"]:
        matching_branches = [
            idx_b
            for idx_b, sub in enumerate(schema["oneOf"])
            if len(validate_json_schema(instance, sub, path, root_schema, _seen_refs)) == 0
        ]
        if len(matching_branches) == 0:
            errors.append(f"{path}: value matched 0 oneOf branches (expected exactly 1)")
        elif len(matching_branches) > 1:
            errors.append(f"{path}: value matched multiple oneOf branches {matching_branches} (expected exactly 1)")

    if "not" in schema and isinstance(schema["not"], (dict, bool)):
        if len(validate_json_schema(instance, schema["not"], path, root_schema, _seen_refs)) == 0:
            errors.append(f"{path}: value matched forbidden 'not' schema")

    if "const" in schema:
        if not _json_strict_equal(instance, schema["const"]):
            errors.append(f"{path}: value {instance!r} != const {schema['const']!r}")

    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(_json_strict_equal(instance, ev) for ev in schema["enum"]):
            errors.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    decl_type = schema.get("type")
    if decl_type is not None:
        allowed_types = [str(x) for x in decl_type] if isinstance(decl_type, list) else [str(decl_type)]
        if not any(_matches_single_type(instance, t) for t in allowed_types):
            errors.append(f"{path}: expected type {allowed_types}, got {type(instance).__name__} ({instance!r})")
            return errors

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        fval = float(instance)
        if isinstance(schema.get("minimum"), (int, float)) and fval < float(schema["minimum"]):
            errors.append(f"{path}: value {fval} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), (int, float)) and fval > float(schema["maximum"]):
            errors.append(f"{path}: value {fval} > maximum {schema['maximum']}")
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and fval <= float(schema["exclusiveMinimum"]):
            errors.append(f"{path}: value {fval} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and fval >= float(schema["exclusiveMaximum"]):
            errors.append(f"{path}: value {fval} >= exclusiveMaximum {schema['exclusiveMaximum']}")

    if isinstance(instance, dict):
        req = schema.get("required", [])
        if isinstance(req, list):
            for rk in req:
                if rk not in instance:
                    errors.append(f"{path}: missing required property '{rk}'")
        props = schema.get("properties", {})
        pprops = schema.get("patternProperties", {})
        compiled_pprops: list[tuple[re.Pattern[str], Any]] = []
        if isinstance(pprops, dict):
            for pat_s, pat_sub in pprops.items():
                try:
                    compiled_pprops.append((re.compile(str(pat_s)), pat_sub))
                except re.error as exc:
                    errors.append(f"{path}: invalid patternProperties regex {pat_s!r}: {exc}")

        addl = schema.get("additionalProperties", True)
        for k, v in instance.items():
            matched_prop = False
            if isinstance(props, dict) and k in props:
                matched_prop = True
                errors.extend(validate_json_schema(v, props[k], f"{path}.{k}", root_schema, _seen_refs))
            for cre, psub in compiled_pprops:
                if cre.search(k):
                    matched_prop = True
                    errors.extend(validate_json_schema(v, psub, f"{path}.{k}", root_schema, _seen_refs))
            if not matched_prop:
                if addl is False:
                    errors.append(f"{path}: unauthorized additionalProperty '{k}'")
                elif isinstance(addl, (dict, bool)) and addl is not True:
                    errors.extend(validate_json_schema(v, addl, f"{path}.{k}", root_schema, _seen_refs))

    if isinstance(instance, str):
        if isinstance(schema.get("minLength"), int) and len(instance) < int(schema["minLength"]):
            errors.append(f"{path}: string length {len(instance)} < minLength {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(instance) > int(schema["maxLength"]):
            errors.append(f"{path}: string length {len(instance)} > maxLength {schema['maxLength']}")
        if isinstance(schema.get("pattern"), str):
            try:
                if re.search(schema["pattern"], instance) is None:
                    errors.append(f"{path}: string did not match pattern {schema['pattern']!r}")
            except re.error as exc:
                errors.append(f"{path}: invalid schema pattern {schema['pattern']!r}: {exc}")

    if isinstance(instance, list):
        if isinstance(schema.get("minItems"), int) and len(instance) < int(schema["minItems"]):
            errors.append(f"{path}: array length {len(instance)} < minItems {schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(instance) > int(schema["maxItems"]):
            errors.append(f"{path}: array length {len(instance)} > maxItems {schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            for i in range(len(instance)):
                for j in range(i + 1, len(instance)):
                    if _json_strict_equal(instance[i], instance[j]):
                        errors.append(f"{path}: duplicate array items at [{i}] and [{j}]")
                        break
        if isinstance(schema.get("items"), (dict, bool)):
            item_schema = schema["items"]
            for idx, elem in enumerate(instance):
                errors.extend(validate_json_schema(elem, item_schema, f"{path}[{idx}]", root_schema, _seen_refs))

    return errors


def inspect_case_contract(case_path: Path | None, explicit_case_id: str | None = None) -> dict[str, Any]:
    """Parse case.json + full task.md and normalize ALL structured contract forms into a single schema."""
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
    property_schemas: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True
    normalized_schema: dict[str, Any] | None = None

    if isinstance(raw_contract, dict):
        is_schema = (
            raw_contract.get("type") == "object"
            or "properties" in raw_contract
            or "additionalProperties" in raw_contract
            or "allOf" in raw_contract
            or "oneOf" in raw_contract
            or "anyOf" in raw_contract
            or "$ref" in raw_contract
        )
        if is_schema:
            contract_kind = "json_schema"
            normalized_schema = raw_contract
            eff_root, _ = _deref_schema(raw_contract, raw_contract)
            eff_obj = eff_root if isinstance(eff_root, dict) else raw_contract
            if eff_obj.get("additionalProperties") is False:
                allows_extra = False
            props = eff_obj.get("properties", {})
            if isinstance(props, dict):
                for k, sub in props.items():
                    property_schemas[str(k)] = sub
                    initial_fields[str(k)] = _default_for_schema(sub, raw_contract)
                    deref_sub, _ = _deref_schema(sub, raw_contract)
                    sub_d = deref_sub if isinstance(deref_sub, dict) else sub
                    if k == "status" and isinstance(sub_d, dict) and isinstance(sub_d.get("enum"), list):
                        status_enum = [str(x) for x in sub_d["enum"]]
            req = eff_obj.get("required", [])
            if isinstance(req, list):
                required_keys = [str(k) for k in req]
                for rk in required_keys:
                    initial_fields.setdefault(rk, _default_for_schema(property_schemas.get(rk), raw_contract))
        elif isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            allows_extra = bool(raw_contract.get("additionalProperties", True))
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fn = str(item["name"])
                    ps = {k: v for k, v in item.items() if k not in ("name", "required")}
                    property_schemas[fn] = ps
                    initial_fields[fn] = _default_for_schema(ps)
                    if item.get("required", True):
                        required_keys.append(fn)
                    if fn == "status" and isinstance(ps.get("enum"), list):
                        status_enum = [str(x) for x in ps["enum"]]
                elif isinstance(item, str):
                    property_schemas[item] = {}
                    initial_fields[item] = None
                    required_keys.append(item)
            normalized_schema = {
                "type": "object",
                "properties": property_schemas,
                "required": required_keys,
                "additionalProperties": allows_extra,
            }
        else:
            contract_kind = "field_map"
            allows_extra = False
            for k, v in raw_contract.items():
                sk = str(k)
                if isinstance(v, dict):
                    property_schemas[sk] = v
                    initial_fields[sk] = _default_for_schema(v)
                    if sk == "status" and isinstance(v.get("enum"), list):
                        status_enum = [str(x) for x in v["enum"]]
                elif isinstance(v, str):
                    tl = v.lower()
                    if "list" in tl or "array" in tl:
                        initial_fields[sk] = []
                        property_schemas[sk] = {"type": "array"}
                    elif "dict" in tl or "object" in tl:
                        initial_fields[sk] = {}
                        property_schemas[sk] = {"type": "object"}
                    elif "bool" in tl:
                        initial_fields[sk] = False
                        property_schemas[sk] = {"type": "boolean"}
                    elif "int" in tl:
                        initial_fields[sk] = 0
                        property_schemas[sk] = {"type": "integer"}
                    elif "num" in tl or "float" in tl:
                        initial_fields[sk] = 0.0
                        property_schemas[sk] = {"type": "number"}
                    else:
                        initial_fields[sk] = ""
                        property_schemas[sk] = {"type": "string"}
                else:
                    initial_fields[sk] = copy.deepcopy(v)
                    property_schemas[sk] = {}
                required_keys.append(sk)
            normalized_schema = {
                "type": "object",
                "properties": property_schemas,
                "required": required_keys,
                "additionalProperties": False,
            }
    elif isinstance(raw_contract, list):
        contract_kind = "key_list"
        allows_extra = False
        for k in raw_contract:
            if isinstance(k, str):
                property_schemas[k] = {}
                initial_fields[k] = None
                required_keys.append(k)
        normalized_schema = {
            "type": "object",
            "properties": property_schemas,
            "required": required_keys,
            "additionalProperties": False,
        }
    elif isinstance(raw_contract, str) and raw_contract.strip():
        contract_kind = "prose"

    task_md = ""
    task_md_path: str | None = None
    cands = ([case_path.parent / "task.md"] if case_path and case_path.is_file() else []) + [
        Path("/input/task.md"),
        Path("task.md"),
        Path("/app/work/task.md"),
    ]
    for tc in cands:
        if tc.is_file():
            task_md = tc.read_text(encoding="utf-8", errors="replace")
            task_md_path = str(tc)
            break

    return {
        "case_data": case_data,
        "case_parse_error": parse_err,
        "case_id": case_id,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "json_schema": normalized_schema,
        "required_keys": required_keys,
        "initial_fields": initial_fields,
        "property_schemas": property_schemas,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "task_md": task_md,
        "task_md_path": task_md_path,
    }


def can_write_key(key: str, spec: dict[str, Any]) -> bool:
    return (
        bool(spec.get("allows_extra_top_keys", True))
        or (key in spec.get("initial_fields", {}))
        or (key in spec.get("required_keys", []))
    )


def choose_status(desired: str, status_enum: list[str] | None) -> tuple[str, bool]:
    """Return `(selected_status, forced_conflict)` where `forced_conflict` flags enum misrepresentation."""
    if not status_enum:
        return desired, False
    if desired in status_enum:
        return desired, False
    syn = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "unverifiable", "degraded"],
        "success": ["success", "completed", "ok", "done", "complete", "passed"],
        "unverifiable": ["unverifiable", "cannot_determine", "partial", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "partial"],
    }
    for c in syn.get(desired, [desired]):
        if c in status_enum:
            return c, False
    if desired != "success":
        for v in status_enum:
            if v.lower() not in {"success", "completed", "ok", "done", "complete", "passed"}:
                return v, False
        return status_enum[0], True
    return status_enum[0], False


def _coerce_for_schema(
    value: Any,
    prop_schema: Any,
    root_schema: dict[str, Any] | None = None,
    from_user_patch: bool = False,
) -> Any:
    """Safe, lossless type adaptation. NEVER coerces `'false'->True` or `1.7->2` or strips patch keys."""
    value = sanitize_json_value(value)
    if isinstance(prop_schema, dict) and "$ref" in prop_schema:
        deref, err = _deref_schema(prop_schema, root_schema)
        if not err and isinstance(deref, dict):
            prop_schema = deref
    if not isinstance(prop_schema, dict):
        return value
    if value is None and _allows_null_schema(prop_schema, root_schema):
        return None

    for comb in ("oneOf", "anyOf"):
        if isinstance(prop_schema.get(comb), list):
            # If value already satisfies a branch as-is, keep it untouched
            matching_raw = [
                b for b in prop_schema[comb] if len(validate_json_schema(value, b, "$", root_schema)) == 0
            ]
            if len(matching_raw) == 1 or (comb == "anyOf" and len(matching_raw) >= 1):
                return value
            if not from_user_patch:
                for branch in prop_schema[comb]:
                    if isinstance(branch, dict) and branch.get("type") != "null":
                        cand = _coerce_for_schema(value, branch, root_schema, from_user_patch=from_user_patch)
                        if len(validate_json_schema(cand, branch, "$", root_schema)) == 0:
                            return cand
            return value

    exp = _expected_schema_type(prop_schema, root_schema)
    if exp is None or value is None:
        return value

    if exp == "boolean":
        # NEVER coerce strings like "false" or numbers like 0/1 to bool!
        return value

    if exp == "integer":
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return int(value)
        return value

    if exp == "number":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            return float(value) if isinstance(value, float) else int(value)
        return value

    if exp == "string":
        if isinstance(value, str):
            return value
        if not from_user_patch:
            if isinstance(value, (dict, list)):
                return json.dumps(value, ensure_ascii=False)
            return str(value)
        return value

    if exp == "array":
        if not isinstance(value, list):
            return value if from_user_patch else [value]
        item_schema = prop_schema.get("items")
        if isinstance(item_schema, dict):
            return [_coerce_for_schema(el, item_schema, root_schema, from_user_patch=from_user_patch) for el in value]
        return value

    if exp == "object":
        if not isinstance(value, dict):
            return value
        props = prop_schema.get("properties")
        out_d = dict(value)
        if isinstance(props, dict):
            for pk, psub in props.items():
                if pk in out_d:
                    out_d[pk] = _coerce_for_schema(out_d[pk], psub, root_schema, from_user_patch=from_user_patch)
            # Only prune extra keys from internal wide evidence dicts, NEVER from user patches!
            if not from_user_patch and prop_schema.get("additionalProperties") is False:
                out_d = {k: v for k, v in out_d.items() if k in props}
        return out_d

    return value


def _build_semantic_candidates(bundle: dict[str, Any]) -> dict[str, Any]:
    main_res = bundle.get("main_result", {}) if isinstance(bundle.get("main_result"), dict) else {}
    row_acc = main_res.get("row_accounting", {}) if isinstance(main_res.get("row_accounting"), dict) else {}
    top_gc = main_res.get("top_group_comparison") if isinstance(main_res.get("top_group_comparison"), dict) else {}
    ols_sum = main_res.get("ols_regression_summary") if isinstance(main_res.get("ols_regression_summary"), dict) else {}
    dup_info = bundle.get("duplicate_analysis", {}) if isinstance(bundle.get("duplicate_analysis"), dict) else {}
    fig_paths_all: list[str] = []
    for fg in bundle.get("figures", []):
        if isinstance(fg, dict):
            for fk in ("png_path", "pdf_path", "svg_path"):
                fp = fg.get(fk)
                if isinstance(fp, str) and fp and fp not in fig_paths_all:
                    fig_paths_all.append(fp)

    out: dict[str, Any] = {
        "summary": bundle.get("executive_summary"),
        "executive_summary": bundle.get("executive_summary"),
        "main_result": main_res,
        "result": main_res,
        "answer": bundle.get("executive_summary"),
        "conclusion": bundle.get("executive_summary"),
        "findings": bundle.get("executive_summary"),
        "sql_query": bundle.get("sql_query"),
        "executed_sql": bundle.get("sql_query"),
        "sql": bundle.get("sql_query"),
        "query_results": bundle.get("query_results"),
        "sql_results": bundle.get("query_results"),
        "source_reconciliation": bundle.get("source_reconciliation"),
        "reconciliation": bundle.get("source_reconciliation"),
        "duplicate_analysis": dup_info,
        "duplicates": dup_info,
        "replicate_summary": dup_info,
        "duplicate_grain_analysis": dup_info,
        "excess_duplicate_rows": dup_info.get("exact_observation_excess_rows"),
        "exact_observation_excess_rows": dup_info.get("exact_observation_excess_rows"),
        "duplicate_clusters_count": dup_info.get("exact_observation_clusters"),
        "exact_observation_clusters": dup_info.get("exact_observation_clusters"),
        "standardized_profiles": bundle.get("standardized_profiles"),
        "z_score_profiles": bundle.get("standardized_profiles"),
        "age_strata": bundle.get("age_strata"),
        "curing_age_strata": bundle.get("age_strata"),
        "strata_summary": bundle.get("age_strata"),
        "age_strata_summary": bundle.get("age_strata"),
        "analysis_results": bundle.get("analysis_results"),
        "statistics": bundle.get("statistical_summary"),
        "statistical_summary": bundle.get("statistical_summary"),
        "statistical_results": bundle.get("statistical_summary"),
        "group_comparisons": bundle.get("group_comparisons"),
        "correlations": bundle.get("correlations"),
        "within_group_correlations": bundle.get("within_group_correlations"),
        "ols_regression": bundle.get("ols_regression"),
        "regression": bundle.get("ols_regression"),
        "model_comparison": (bundle.get("ols_regression") or {}).get("model_comparison") if isinstance(bundle.get("ols_regression"), dict) else None,
        "sensitivity": bundle.get("sensitivity_checks"),
        "sensitivity_checks": bundle.get("sensitivity_checks"),
        "cleaning_rules": bundle.get("cleaning_summary"),
        "cleaning_summary": bundle.get("cleaning_summary"),
        "field_alignment": bundle.get("field_alignment_summary"),
        "field_alignment_summary": bundle.get("field_alignment_summary"),
        "quality_evidence": bundle.get("quality_evidence"),
        "anomaly_report": bundle.get("anomaly_report"),
        "anomalies": bundle.get("anomaly_list"),
        "figures": bundle.get("figures"),
        "figure_paths": fig_paths_all,
        "artifacts": bundle.get("artifacts"),
        "report_path": bundle.get("report_path"),
        "analysis_report_md": (bundle.get("artifacts") or {}).get("analysis_report_md"),
        "cleaned_dataset_path": (bundle.get("artifacts") or {}).get("cleaned_dataset_csv"),
        "verification": bundle.get("verification_summary"),
        "verification_passed": (bundle.get("verification_summary") or {}).get("passed") if isinstance(bundle.get("verification_summary"), dict) else None,
        "raw_n": row_acc.get("raw_n"),
        "raw_row_count": row_acc.get("raw_n"),
        "dropped_n": row_acc.get("dropped_n"),
        "total_dropped_n": row_acc.get("dropped_n"),
        "cleaned_n": row_acc.get("cleaned_n"),
        "cleaned_row_count": row_acc.get("cleaned_n"),
        "analyzed_n": row_acc.get("cleaned_n"),
        "sources": bundle.get("sources"),
        "uncertainty": bundle.get("uncertainty"),
        "change_records": bundle.get("change_records"),
    }
    if top_gc:
        out["top_feature"] = top_gc.get("feature")
        out["primary_test"] = top_gc.get("selected_test")
        out["p_value"] = top_gc.get("adj_p_bh")
        out["effect_size"] = top_gc.get("effect_size")
    elif ols_sum:
        out["top_feature"] = ols_sum.get("target")
        out["primary_test"] = "Multivariable_OLS"
        out["p_value"] = ols_sum.get("f_pval")
        out["effect_size"] = ols_sum.get("r2")
    if ols_sum:
        out["r2"] = ols_sum.get("r2")
        out["adj_r2"] = ols_sum.get("adj_r2")
        out["rmse"] = ols_sum.get("rmse")
        out["bp_heteroskedasticity_p"] = ols_sum.get("bp_lm_pval")
        out["residual_shapiro_p"] = ols_sum.get("residual_shapiro_p")
    return out


def _lookup_in_parent_evidence(key: str, parent_evidence: dict[str, Any], parent_domain: str) -> tuple[bool, Any]:
    if key in parent_evidence:
        return True, parent_evidence[key]
    kl = key.lower()
    for pk, pv in parent_evidence.items():
        if str(pk).lower() == kl:
            return True, pv
    alias_table = PARENT_SCOPED_ALIASES.get(parent_domain.lower(), {})
    for target_field in alias_table.get(kl, ()):
        if target_field in parent_evidence:
            return True, parent_evidence[target_field]
    return False, _UNMAPPED


def _adapt_typed_collection(key: str, val: Any, prop_schema: Any, root_schema: dict[str, Any] | None, candidates: dict[str, Any]) -> Any:
    exp_t = _expected_schema_type(prop_schema, root_schema)
    kl = key.lower()
    if exp_t == "array" and isinstance(prop_schema, dict):
        deref_p, _ = _deref_schema(prop_schema, root_schema)
        ps = deref_p if isinstance(deref_p, dict) else prop_schema
        item_t = _expected_schema_type(ps.get("items"), root_schema)
        if item_t == "string":
            if ("fig" in kl or "plot" in kl or "chart" in kl) and isinstance(candidates.get("figure_paths"), list):
                return candidates["figure_paths"]
            if "source" in kl and isinstance(val, list):
                return [str(s.get("path", s)) if isinstance(s, dict) else str(s) for s in val]
            if ("uncertain" in kl or "anomal" in kl) and isinstance(val, list):
                return [
                    f"{u.get('code', u.get('issue_type', 'ISSUE'))}: {u.get('detail', '')}" if isinstance(u, dict) else str(u)
                    for u in val
                ]
            if "change_record" in kl and isinstance(val, list):
                return [
                    f"{c.get('timestamp', '')} [{c.get('stage', '')}] {c.get('detail', '')}" if isinstance(c, dict) else str(c)
                    for c in val
                ]
    return val


def _mark_subtree_evidence_backed(val: Any, pointer: str, evidence_backed: set[str]) -> None:
    evidence_backed.add(pointer)
    if isinstance(val, dict):
        for k, v in val.items():
            child_ptr = f"{pointer}/{escape_json_pointer_token(str(k))}"
            _mark_subtree_evidence_backed(v, child_ptr, evidence_backed)
    elif isinstance(val, list):
        for idx, elem in enumerate(val):
            _mark_subtree_evidence_backed(elem, f"{pointer}/{idx}", evidence_backed)


def _project_contract_value(
    key: str,
    prop_schema: Any,
    candidates: dict[str, Any],
    bundle: dict[str, Any],
    pointer: str,
    root_schema: dict[str, Any] | None,
    evidence_backed: set[str],
    parent_evidence: dict[str, Any] | None = None,
    parent_domain: str = "",
    domain_scoped: bool = False,
) -> Any:
    """Resolve contract pointer from ACTUAL parent evidence object FIRST, returning `_UNMAPPED` when unmapped."""
    eff_schema = prop_schema
    if isinstance(prop_schema, dict) and "$ref" in prop_schema:
        deref, err = _deref_schema(prop_schema, root_schema)
        if not err and isinstance(deref, dict):
            eff_schema = deref

    exp_t = _expected_schema_type(eff_schema, root_schema)
    kl = key.lower()

    # 1. Look up in actual parent evidence object FIRST!
    found_in_parent = False
    raw_match: Any = _UNMAPPED
    if isinstance(parent_evidence, dict):
        found_in_parent, raw_match = _lookup_in_parent_evidence(key, parent_evidence, parent_domain)

    # 2. If not in parent evidence, only consult top-level semantic candidates if NOT locked inside a specific domain object!
    if not found_in_parent and not domain_scoped:
        if key in candidates and (key in bundle or candidates[key] is not None):
            found_in_parent = True
            raw_match = candidates[key]
        elif kl in candidates and (kl in bundle or candidates[kl] is not None):
            found_in_parent = True
            raw_match = candidates[kl]
        else:
            # Conservative top-level container keyword routing ONLY when type matches
            if kl in ("sql_query", "executed_sql") and exp_t in (None, "string"):
                found_in_parent, raw_match = True, bundle.get("sql_query", "")
            elif kl in ("report_path",) and exp_t in (None, "string"):
                found_in_parent, raw_match = True, bundle.get("report_path", "")
            elif kl in ("executive_summary", "summary", "conclusion", "answer") and exp_t in (None, "string"):
                if "executive_summary" in bundle:
                    found_in_parent, raw_match = True, bundle.get("executive_summary", "")

    # 3. Handle structured object schemas with declared `properties`
    has_sub_props = isinstance(eff_schema, dict) and isinstance(eff_schema.get("properties"), dict) and len(eff_schema["properties"]) > 0
    if has_sub_props:
        child_parent_ev: dict[str, Any] | None = raw_match if (found_in_parent and isinstance(raw_match, dict)) else None
        is_generic_wrapper = kl in {"result", "main_result", "output", "response", "data", "analysis_results", "payload"}
        next_domain = kl if (kl in DOMAIN_SCOPED_CONTAINERS or (child_parent_ev is not None and not is_generic_wrapper)) else parent_domain
        next_scoped = bool(domain_scoped or (kl in DOMAIN_SCOPED_CONTAINERS) or (child_parent_ev is not None and not is_generic_wrapper))

        sub_out: dict[str, Any] = {}
        any_child_mapped = False
        req_sub = set(eff_schema.get("required", [])) if isinstance(eff_schema.get("required"), list) else set()
        for sub_k, sub_s in eff_schema["properties"].items():
            sub_ptr = f"{pointer}/{escape_json_pointer_token(str(sub_k))}"
            sub_val = _project_contract_value(
                key=str(sub_k),
                prop_schema=sub_s,
                candidates=candidates,
                bundle=bundle,
                pointer=sub_ptr,
                root_schema=root_schema,
                evidence_backed=evidence_backed,
                parent_evidence=child_parent_ev,
                parent_domain=next_domain,
                domain_scoped=next_scoped,
            )
            if sub_val is not _UNMAPPED:
                any_child_mapped = True
                sub_out[str(sub_k)] = sub_val
            elif sub_k in req_sub:
                sub_out[str(sub_k)] = _UNMAPPED

        # Preserve extra keys if schema allows additionalProperties and we matched a concrete evidence dict
        if child_parent_ev is not None and eff_schema.get("additionalProperties") is not False:
            for extra_k, extra_v in child_parent_ev.items():
                if extra_k not in sub_out:
                    extra_ptr = f"{pointer}/{escape_json_pointer_token(str(extra_k))}"
                    sub_out[str(extra_k)] = sanitize_json_value(extra_v)
                    _mark_subtree_evidence_backed(sub_out[str(extra_k)], extra_ptr, evidence_backed)
                    any_child_mapped = True

        if any_child_mapped or (found_in_parent and isinstance(raw_match, dict) and len(raw_match) == 0):
            evidence_backed.add(pointer)
            return sub_out
        return _UNMAPPED

    # 4. Leaf or open-object value
    if not found_in_parent or raw_match is _UNMAPPED:
        return _UNMAPPED

    if raw_match is None and not _allows_null_schema(eff_schema, root_schema):
        return _UNMAPPED

    adapted = _adapt_typed_collection(key, raw_match, eff_schema, root_schema, candidates)
    coerced = _coerce_for_schema(adapted, eff_schema, root_schema, from_user_patch=False)
    # Verify leaf satisfies its own sub-schema before claiming it is evidence-backed!
    if isinstance(eff_schema, dict) and validate_json_schema(coerced, eff_schema, pointer, root_schema):
        return _UNMAPPED

    _mark_subtree_evidence_backed(coerced, pointer, evidence_backed)
    return coerced


def _materialize_and_collect_unmapped(
    node: Any,
    prop_schema: Any,
    pointer: str,
    root_schema: dict[str, Any] | None,
    evidence_backed: set[str],
    unmapped_diagnostics: list[dict[str, Any]],
    is_required: bool = True,
) -> Any:
    """Replace `_UNMAPPED` sentinels with JSON-safe placeholders while recording exact unmapped required pointers."""
    eff_schema = prop_schema
    if isinstance(prop_schema, dict) and "$ref" in prop_schema:
        deref, err = _deref_schema(prop_schema, root_schema)
        if not err and isinstance(deref, dict):
            eff_schema = deref

    if node is _UNMAPPED:
        if is_required:
            unmapped_diagnostics.append(
                {
                    "pointer": pointer,
                    "expected_type": _expected_schema_type(eff_schema, root_schema) or "any",
                    "reason": "unmapped_required_field_needs_agent_patch",
                }
            )
        return _default_for_schema(eff_schema, root_schema)

    if isinstance(node, dict):
        props = eff_schema.get("properties", {}) if isinstance(eff_schema, dict) and isinstance(eff_schema.get("properties"), dict) else {}
        req_set = set(eff_schema.get("required", [])) if isinstance(eff_schema, dict) and isinstance(eff_schema.get("required"), list) else set()
        out: dict[str, Any] = {}
        for k, v in node.items():
            c_ptr = f"{pointer}/{escape_json_pointer_token(str(k))}" if pointer != "" else f"/{escape_json_pointer_token(str(k))}"
            out[k] = _materialize_and_collect_unmapped(
                v,
                props.get(k),
                c_ptr,
                root_schema,
                evidence_backed,
                unmapped_diagnostics,
                is_required=(is_required and (k in req_set or not props)),
            )
        for rk in req_set:
            if rk not in out:
                c_ptr = f"{pointer}/{escape_json_pointer_token(str(rk))}" if pointer != "" else f"/{escape_json_pointer_token(str(rk))}"
                unmapped_diagnostics.append(
                    {
                        "pointer": c_ptr,
                        "expected_type": _expected_schema_type(props.get(rk), root_schema) or "any",
                        "reason": "missing_required_nested_property",
                    }
                )
                out[rk] = _default_for_schema(props.get(rk), root_schema)
        return out

    if isinstance(node, list):
        item_s = eff_schema.get("items") if isinstance(eff_schema, dict) else None
        return [
            _materialize_and_collect_unmapped(
                el, item_s, f"{pointer}/{idx}", root_schema, evidence_backed, unmapped_diagnostics, is_required=is_required
            )
            for idx, el in enumerate(node)
        ]

    # Check non-evidence-backed empty strings on required fields
    if is_required and pointer not in evidence_backed:
        if node is None and not _allows_null_schema(eff_schema, root_schema):
            unmapped_diagnostics.append(
                {
                    "pointer": pointer,
                    "expected_type": _expected_schema_type(eff_schema, root_schema) or "any",
                    "reason": "null_value_not_evidence_backed",
                }
            )
        elif node == "":
            unmapped_diagnostics.append(
                {
                    "pointer": pointer,
                    "expected_type": "string",
                    "reason": "empty_string_not_evidence_backed",
                }
            )
    return node


def collect_required_coverage(
    doc: dict[str, Any],
    spec: dict[str, Any],
    evidence_backed: set[str],
) -> list[dict[str, Any]]:
    """Evaluate required-answer coverage across top-level and nested required pointers."""
    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    root_schema = spec.get("json_schema")
    prop_schemas = spec.get("property_schemas", {})
    unresolved: list[dict[str, Any]] = []

    def _walk_req(cur_val: Any, cur_schema: Any, ptr: str) -> None:
        eff_s = cur_schema
        if isinstance(cur_schema, dict) and "$ref" in cur_schema:
            deref, err = _deref_schema(cur_schema, root_schema)
            if not err and isinstance(deref, dict):
                eff_s = deref

        if isinstance(eff_s, dict) and isinstance(eff_s.get("properties"), dict):
            if not isinstance(cur_val, dict):
                unresolved.append({"pointer": ptr, "expected_type": "object", "reason": "expected_object"})
                return
            req_sub = eff_s.get("required", [])
            props = eff_s["properties"]
            if isinstance(req_sub, list) and req_sub:
                for rk in req_sub:
                    c_ptr = f"{ptr}/{escape_json_pointer_token(str(rk))}"
                    if rk not in cur_val:
                        unresolved.append(
                            {"pointer": c_ptr, "expected_type": _expected_schema_type(props.get(rk), root_schema) or "any", "reason": "missing_required_key"}
                        )
                    else:
                        _walk_req(cur_val[rk], props.get(rk), c_ptr)
            elif ptr not in evidence_backed and len(cur_val) == 0:
                unresolved.append({"pointer": ptr, "expected_type": "object", "reason": "empty_unmapped_object"})
            return

        if ptr in evidence_backed:
            # Even if evidence-backed, empty string on a required prose/SQL field is unresolved if minLength > 0 or non-empty expected
            if cur_val == "" and isinstance(eff_s, dict) and int(eff_s.get("minLength", 0)) > 0:
                unresolved.append({"pointer": ptr, "expected_type": "string", "reason": "violates_min_length"})
            return

        # Not in evidence_backed (neither projected from real evidence nor supplied by an accepted patch)
        unresolved.append(
            {
                "pointer": ptr,
                "expected_type": _expected_schema_type(eff_s, root_schema) or "any",
                "reason": "unmapped_default_requires_evidence_or_agent_patch",
            }
        )

    for rk in spec.get("required_keys", []):
        if rk in meta_keys:
            continue
        ptr = f"/{escape_json_pointer_token(str(rk))}"
        if rk not in doc:
            unresolved.append(
                {
                    "pointer": ptr,
                    "expected_type": _expected_schema_type(prop_schemas.get(rk), root_schema) or "any",
                    "reason": "missing_required_top_key",
                }
            )
        else:
            _walk_req(doc[rk], prop_schemas.get(rk), ptr)

    return unresolved


def _expand_patch_bindings(
    obj: Any,
    metrics_map: dict[str, Any],
    evidence_sources: list[dict[str, Any]],
    bindings_log: list[dict[str, Any]],
    pointer_ctx: str = "",
) -> Any:
    """Resolve `{'$metric': id}`, `{'$metric_formatted': id}`, `{'$evidence': ptr}`, and `{{metric:id}}` strictly."""
    if isinstance(obj, dict):
        if set(obj.keys()) == {"$metric"} or (len(obj) == 2 and "$metric" in obj and "round" in obj):
            mid = str(obj["$metric"]).strip()
            entry = metrics_map.get(mid)
            if not isinstance(entry, dict) or "value" not in entry:
                raise KeyError(f"Patch at {pointer_ctx or '/'} referenced unknown $metric ID {mid!r}.")
            val = entry["value"]
            if "round" in obj and isinstance(obj["round"], int) and isinstance(val, float):
                val = round(val, int(obj["round"]))
            bindings_log.append({"pointer": pointer_ctx, "binding": "$metric", "target": mid, "resolved": val})
            return val
        if set(obj.keys()) == {"$metric_formatted"}:
            mid = str(obj["$metric_formatted"]).strip()
            entry = metrics_map.get(mid)
            if not isinstance(entry, dict) or "formatted" not in entry:
                raise KeyError(f"Patch at {pointer_ctx or '/'} referenced unknown $metric_formatted ID {mid!r}.")
            val_s = str(entry["formatted"])
            bindings_log.append({"pointer": pointer_ctx, "binding": "$metric_formatted", "target": mid, "resolved": val_s})
            return val_s
        if set(obj.keys()) == {"$evidence"}:
            eptr = str(obj["$evidence"]).strip()
            for src_doc in evidence_sources:
                if isinstance(src_doc, dict):
                    ok, resolved_v = resolve_json_pointer(src_doc, eptr)
                    if ok:
                        bindings_log.append({"pointer": pointer_ctx, "binding": "$evidence", "target": eptr})
                        return copy.deepcopy(resolved_v)
            raise KeyError(f"Patch at {pointer_ctx or '/'} referenced unresolvable $evidence pointer {eptr!r}.")
        return {
            k: _expand_patch_bindings(
                v, metrics_map, evidence_sources, bindings_log, f"{pointer_ctx}/{escape_json_pointer_token(str(k))}"
            )
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            _expand_patch_bindings(el, metrics_map, evidence_sources, bindings_log, f"{pointer_ctx}/{idx}")
            for idx, el in enumerate(obj)
        ]
    if isinstance(obj, str) and "metric:" in obj:
        def _repl(match: re.Match[str]) -> str:
            mid = match.group(1)
            entry = metrics_map.get(mid)
            if not isinstance(entry, dict):
                raise KeyError(f"Patch string at {pointer_ctx or '/'} referenced unknown inline metric {mid!r}.")
            bindings_log.append({"pointer": pointer_ctx, "binding": "inline_metric", "target": mid, "resolved": entry.get("formatted")})
            return str(entry.get("formatted", entry.get("value", "")))

        return INLINE_METRIC_TEMPLATE_RE.sub(_repl, obj)
    return obj


def _resolve_pointer_subschema(tokens: list[str], spec: dict[str, Any]) -> Any:
    root_schema = spec.get("json_schema")
    if not tokens:
        return root_schema
    cur_s: Any = spec.get("property_schemas", {}).get(tokens[0])
    for tok in tokens[1:]:
        if isinstance(cur_s, dict) and "$ref" in cur_s:
            deref, err = _deref_schema(cur_s, root_schema)
            if not err and isinstance(deref, dict):
                cur_s = deref
        if not isinstance(cur_s, dict):
            return None
        if isinstance(cur_s.get("properties"), dict) and tok in cur_s["properties"]:
            cur_s = cur_s["properties"][tok]
        elif "items" in cur_s:
            cur_s = cur_s.get("items")
        else:
            return None
    return cur_s


def _safe_append_schema_item(arr: list[Any], item_candidates: list[Any], list_prop_schema: Any, root_schema: dict[str, Any] | None) -> None:
    deref_l, _ = _deref_schema(list_prop_schema, root_schema) if isinstance(list_prop_schema, dict) else (list_prop_schema, None)
    ls = deref_l if isinstance(deref_l, dict) else list_prop_schema
    item_s = ls.get("items") if isinstance(ls, dict) else None
    if not isinstance(item_s, (dict, bool)):
        arr.append(item_candidates[0])
        return
    for cand in item_candidates:
        if len(validate_json_schema(cand, item_s, "$", root_schema)) == 0:
            arr.append(cand)
            return


def _validate_pointer_against_schema(
    tokens: list[str],
    spec: dict[str, Any],
) -> str | None:
    """Reject unknown pointers in closed schemas and protected fields BEFORE mutating candidate."""
    if not tokens:
        return "Root empty pointer '' is not allowed in patch entries; target explicit properties."
    if tokens[0] == "case_id":
        return "Protected field '/case_id' cannot be overwritten by agent_patch.json."
    if not spec.get("allows_extra_top_keys", True):
        allowed_top = set(spec.get("initial_fields", {}).keys()) | set(spec.get("required_keys", []))
        if tokens[0] not in allowed_top:
            return f"Pointer '/{escape_json_pointer_token(tokens[0])}' is not declared in closed output_contract (allowed: {sorted(allowed_top)})."

    root_schema = spec.get("json_schema")
    cur_schema: Any = spec.get("property_schemas", {}).get(tokens[0])
    cur_ptr = f"/{escape_json_pointer_token(tokens[0])}"

    for tok in tokens[1:]:
        if isinstance(cur_schema, dict) and "$ref" in cur_schema:
            deref, err = _deref_schema(cur_schema, root_schema)
            if not err and isinstance(deref, dict):
                cur_schema = deref
        if not isinstance(cur_schema, dict):
            break
        exp_t = _expected_schema_type(cur_schema, root_schema)
        if exp_t == "object" or "properties" in cur_schema:
            props = cur_schema.get("properties", {})
            if cur_schema.get("additionalProperties") is False and isinstance(props, dict):
                if tok not in props:
                    return f"Unknown property {tok!r} under closed schema object at {cur_ptr} (allowed: {sorted(props.keys())})."
            cur_schema = props.get(tok) if isinstance(props, dict) else None
            cur_ptr = f"{cur_ptr}/{escape_json_pointer_token(tok)}"
        elif exp_t == "array" or "items" in cur_schema:
            if tok != "-" and not (tok == "0" or (tok.isdigit() and not tok.startswith("0"))):
                return f"Invalid array index {tok!r} at {cur_ptr} (negative or non-integer indices forbidden)."
            cur_schema = cur_schema.get("items")
            cur_ptr = f"{cur_ptr}/{tok}"
        else:
            return f"Cannot traverse into primitive schema type {exp_t!r} at {cur_ptr} with segment {tok!r}."
    return None


def set_json_pointer_strict(doc: dict[str, Any], pointer: str, value: Any) -> None:
    """Strict RFC-6901 mutator: `'/'` targets key `''`, rejects negative/non-integer/out-of-bounds array indices."""
    tokens = parse_json_pointer(pointer)
    if not tokens:
        raise ValueError("Empty root pointer '' is not allowed; specify a property pointer starting with '/'.")
    cur: Any = doc
    for idx_t, part in enumerate(tokens[:-1]):
        if isinstance(cur, dict):
            if part not in cur or cur[part] is None:
                # Look ahead to see if next token is `'0'` or `'-'`? Default to object; invalid array creation fails if schema expects array
                cur[part] = {}
            elif not isinstance(cur[part], (dict, list)):
                raise ValueError(f"Cannot traverse through scalar at '/{'/'.join(tokens[:idx_t + 1])}'.")
            cur = cur[part]
        elif isinstance(cur, list):
            if not (part == "0" or (part.isdigit() and not part.startswith("0"))):
                raise ValueError(f"Invalid array index {part!r} in pointer {pointer!r}.")
            arr_idx = int(part)
            if arr_idx < 0 or arr_idx >= len(cur):
                raise ValueError(f"Array index {arr_idx} out of bounds (len={len(cur)}) in pointer {pointer!r}.")
            cur = cur[arr_idx]
        else:
            raise ValueError(f"Cannot traverse non-container in pointer {pointer!r}.")

    last = tokens[-1]
    if isinstance(cur, dict):
        cur[last] = value
    elif isinstance(cur, list):
        if last == "-":
            cur.append(value)
            return
        if not (last == "0" or (last.isdigit() and not last.startswith("0"))):
            raise ValueError(f"Invalid array index {last!r} in pointer {pointer!r} (negative/non-integer indices forbidden).")
        arr_idx = int(last)
        if arr_idx < 0 or arr_idx > len(cur):
            raise ValueError(f"Array index {arr_idx} out of bounds (len={len(cur)}) in pointer {pointer!r}.")
        if arr_idx == len(cur):
            cur.append(value)
        else:
            cur[arr_idx] = value
    else:
        raise ValueError(f"Target parent for {pointer!r} is not a dict or list.")


def audit_patch_numbers_against_canonical(
     raw_patch_data: dict[str, Any],
    metrics_map: dict[str, Any],
) -> list[str]:
    """Audit unbound literal numbers (including integers & scientific p-values, skipping `$metric`/`$evidence` bindings)."""
    if not metrics_map:
        return []
    known_vals: list[float] = []
    for entry in metrics_map.values():
        if isinstance(entry, dict) and isinstance(entry.get("value"), (int, float)) and not isinstance(entry.get("value"), bool):
            fv = float(entry["value"])
            if math.isfinite(fv):
                known_vals.append(fv)
    if not known_vals:
        return []

    literal_nums: list[tuple[str, float]] = []

    def _collect_unbound(node: Any, ptr: str) -> None:
        if isinstance(node, bool) or node is None:
            return
        if isinstance(node, dict):
            if any(bk in node for bk in ("$metric", "$metric_formatted", "$evidence")):
                return
            for k, v in node.items():
                if k not in ("path", "status", "case_id", "_note", "evidence_ids"):
                    _collect_unbound(v, f"{ptr}/{k}")
            return
        if isinstance(node, list):
            for idx, v in enumerate(node):
                _collect_unbound(v, f"{ptr}/{idx}")
            return
        if isinstance(node, (int, float)):
            fv = float(node)
            if math.isfinite(fv):
                literal_nums.append((ptr, fv))
            return
        if isinstance(node, str):
            # Strip inline {{metric:...}} templates and file/stage tags like Fig 1, Stage 2, 95% CI, alpha=0.05 before scanning
            cleaned = INLINE_METRIC_TEMPLATE_RE.sub(" ", node)
            cleaned = re.sub(r"\b(?:Stage|Step|Figure|Fig\.?|Panel|Table|Cultivar_|Group_|B\d+|SP_\d+)\s*\d*\b", " ", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"/[A-Za-z0-9_./\-]+", " ", cleaned)
            for m in PROSE_NUMBER_RE.finditer(cleaned):
                tok = m.group(1)
                try:
                    fv = float(tok)
                    if math.isfinite(fv):
                        literal_nums.append((ptr, fv))
                except ValueError:
                    pass

    _collect_unbound(raw_patch_data, "")

    exempt_constants = {0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 0.05, 0.01, 0.001, 0.95, 1.5, 3.5, 95.0, 100.0, 300.0}
    warnings: list[str] = []
    for ptr, pf in literal_nums:
        if pf in exempt_constants:
            continue
        # Use relative tolerance for small p-values so 1e-9 NEVER falsely matches 1e-4!
        matched = False
        for kv in known_vals:
            if kv == 0.0:
                if abs(pf) <= 1e-12:
                    matched = True
                    break
            elif abs(kv) < 1e-2:
                if abs(pf - kv) <= max(1e-12, abs(kv) * 0.05):
                    matched = True
                    break
            else:
                if abs(pf - kv) <= max(1e-2, abs(kv) * 2e-3) or abs(pf / 100.0 - kv) <= max(1e-4, abs(kv) * 2e-3):
                    matched = True
                    break
        if not matched:
            warnings.append(
                f"Unbound literal number {pf} at {ptr or '/'} did not match any registered metric in canonical_metrics.json (prefer {{'$metric': '<id>'}} or '{{{{metric:<id>}}}}')."
            )
    return warnings


def init_checkpoint(
    spec: dict[str, Any], result_path: Path, note: str = "Initial partial contract checkpoint."
) -> dict[str, Any]:
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    if can_write_key("status", spec):
        st_val, _ = choose_status("partial", spec.get("status_enum"))
        payload["status"] = st_val
    for list_key in ("sources", "uncertainty", "change_records"):
        if can_write_key(list_key, spec) and not isinstance(payload.get(list_key), list):
            exp = _expected_schema_type(spec.get("property_schemas", {}).get(list_key), spec.get("json_schema"))
            if exp in (None, "array"):
                payload[list_key] = []
    if isinstance(payload.get("change_records"), list):
        item_t = _expected_schema_type(
            (spec.get("property_schemas", {}).get("change_records") or {}).get("items")
            if isinstance(spec.get("property_schemas", {}).get("change_records"), dict)
            else None,
            spec.get("json_schema"),
        )
        rec_entry: Any = (
            f"{utc_now_iso()} [init_checkpoint] {note}"
            if item_t == "string"
            else {"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note}
        )
        payload["change_records"].append(rec_entry)
    payload = sanitize_json_value(payload)
    atomic_write_json(result_path, payload)
    return payload


def build_and_seal_contract_result(
    case_path: Path | None,
    result_path: Path,
    bundle: dict[str, Any],
    patch_path: Path | None = None,
    canonical_metrics_path: Path | None = None,
    extra_evidence_docs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Single authoritative contract projection, patch validation & schema verification engine.

    Returns a complete sealing report with `payload`, `schema_errors`, `status_enum_conflict`,
    `unresolved_required_pointers`, `patch_disposition`, `provenance_warnings`, `contract_validity`,
    and `required_answer_coverage`. NEVER silently discards a rejected patch!
    """
    spec = inspect_case_contract(case_path, explicit_case_id=bundle.get("case_id"))
    root_schema = spec.get("json_schema")
    prop_schemas = spec.get("property_schemas", {})

    prior_init_records: list[Any] = []
    if result_path.is_file():
        try:
            old_doc = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(old_doc, dict) and old_doc.get("case_id") == spec["case_id"]:
                old_cr = old_doc.get("change_records")
                if isinstance(old_cr, list):
                    prior_init_records = [
                        r
                        for r in old_cr
                        if (isinstance(r, dict) and r.get("stage") == "init_checkpoint")
                        or (isinstance(r, str) and "[init_checkpoint]" in r)
                    ][:1]
        except Exception:
            pass

    candidates = _build_semantic_candidates(bundle)
    evidence_backed: set[str] = set()

    desired_status = str(bundle.get("status", "success"))
    has_blocking_error = bool(bundle.get("has_blocking_error", desired_status != "success"))
    selected_status, status_enum_conflict = choose_status(desired_status, spec.get("status_enum"))

    if status_enum_conflict and isinstance(candidates.get("uncertainty"), list):
        candidates["uncertainty"] = list(candidates["uncertainty"]) + [
            {
                "stage": "report_verify",
                "code": "SCHEMA_STATUS_ENUM_CONFLICT",
                "severity": "error",
                "detail": f"Execution required status '{desired_status}', but contract enum only allows {spec.get('status_enum')}.",
            }
        ]

    projected_tree: dict[str, Any] = {}
    if can_write_key("case_id", spec):
        projected_tree["case_id"] = spec["case_id"]
        evidence_backed.add("/case_id")
    if can_write_key("status", spec):
        projected_tree["status"] = selected_status
        evidence_backed.add("/status")

    if spec["allows_extra_top_keys"]:
        core_open_keys = (
            "summary",
            "main_result",
            "sql_query",
            "query_results",
            "source_reconciliation",
            "duplicate_analysis",
            "analysis_results",
            "quality_evidence",
            "anomaly_report",
            "artifacts",
            "verification",
            "sources",
            "uncertainty",
            "change_records",
        )
        for k in core_open_keys:
            ptr = f"/{escape_json_pointer_token(k)}"
            val = _project_contract_value(
                key=k,
                prop_schema=prop_schemas.get(k),
                candidates=candidates,
                bundle=bundle,
                pointer=ptr,
                root_schema=root_schema,
                evidence_backed=evidence_backed,
                parent_evidence=None,
                parent_domain=k if k in DOMAIN_SCOPED_CONTAINERS else "",
                domain_scoped=False,
            )
            if k == "change_records" and isinstance(val, list):
                val = prior_init_records + val
            projected_tree[k] = val

    declared_all = list(dict.fromkeys(list(spec["initial_fields"].keys()) + list(spec["required_keys"])))
    for declared_k in declared_all:
        if declared_k in ("case_id", "status"):
            continue
        ptr = f"/{escape_json_pointer_token(declared_k)}"
        pschema = prop_schemas.get(declared_k)
        chosen = _project_contract_value(
            key=declared_k,
            prop_schema=pschema,
            candidates=candidates,
            bundle=bundle,
            pointer=ptr,
            root_schema=root_schema,
            evidence_backed=evidence_backed,
            parent_evidence=None,
            parent_domain=declared_k if declared_k in DOMAIN_SCOPED_CONTAINERS else "",
            domain_scoped=False,
        )
        if declared_k == "change_records" and isinstance(chosen, list):
            chosen = prior_init_records + chosen
        projected_tree[declared_k] = chosen

    if not spec["allows_extra_top_keys"]:
        allowed = set(spec["initial_fields"].keys()) | set(spec["required_keys"])
        for k in list(projected_tree.keys()):
            if k not in allowed:
                del projected_tree[k]

    pre_patch_unmapped: list[dict[str, Any]] = []
    base_payload: dict[str, Any] = _materialize_and_collect_unmapped(
        projected_tree,
        root_schema or {"type": "object", "properties": prop_schemas, "required": spec["required_keys"]},
        "",
        root_schema,
        evidence_backed,
        pre_patch_unmapped,
        is_required=True,
    )
    base_payload = sanitize_json_value(base_payload)

    # Load canonical_metrics.json for patch binding expansion & number provenance audit
    metrics_map: dict[str, Any] = {}
    if canonical_metrics_path and canonical_metrics_path.is_file():
        try:
            cm_doc = json.loads(canonical_metrics_path.read_text(encoding="utf-8"))
            if isinstance(cm_doc, dict) and isinstance(cm_doc.get("metrics"), dict):
                metrics_map = cm_doc["metrics"]
        except Exception:
            pass

    evidence_sources = [bundle] + list(extra_evidence_docs or [])
    patch_disposition: dict[str, Any] = {
        "present": bool(patch_path and patch_path.is_file()),
        "patch_path": str(patch_path) if patch_path else None,
        "applied": False,
        "rejected": False,
        "reason": None,
        "bindings_resolved": [],
        "patched_pointers": [],
    }
    provenance_warnings: list[str] = []

    candidate = copy.deepcopy(base_payload)
    candidate_evidence_backed = set(evidence_backed)

    if patch_path and patch_path.is_file():
        try:
            raw_patch_txt = patch_path.read_text(encoding="utf-8")
            pdata = json.loads(raw_patch_txt)
            if not isinstance(pdata, dict):
                raise ValueError("agent_patch.json root must be a JSON object.")
            if "case_id" in pdata and pdata["case_id"] != spec["case_id"]:
                raise ValueError(f"Patch case_id {pdata['case_id']!r} mismatches active case_id {spec['case_id']!r}.")

            provenance_warnings = audit_patch_numbers_against_canonical(pdata, metrics_map)
            bindings_log: list[dict[str, Any]] = []
            patched_ptrs: list[str] = []

            # Normalize patch entries into explicit (pointer, raw_value) pairs
            patch_ops: list[tuple[str, Any]] = []
            if "patches" in pdata:
                if not isinstance(pdata["patches"], list):
                    raise ValueError("'patches' in agent_patch.json must be a JSON array.")
                for idx_op, entry in enumerate(pdata["patches"]):
                    if not isinstance(entry, dict) or "path" not in entry or "value" not in entry:
                        raise ValueError(f"Patch entry [{idx_op}] must be an object with 'path' and 'value'.")
                    ptr_s = str(entry["path"])
                    patch_ops.append((ptr_s, entry["value"]))
            else:
                for k, v in pdata.items():
                    if k in ("case_id", "_note", "status"):
                        continue
                    ptr_s = k if str(k).startswith("/") else f"/{escape_json_pointer_token(str(k))}"
                    patch_ops.append((ptr_s, v))

            for ptr_s, raw_val in patch_ops:
                tokens = parse_json_pointer(ptr_s)
                ptr_err = _validate_pointer_against_schema(tokens, spec)
                if ptr_err:
                    raise ValueError(ptr_err)
                expanded_val = _expand_patch_bindings(raw_val, metrics_map, evidence_sources, bindings_log, ptr_s)
                target_ps = _resolve_pointer_subschema(tokens, spec)
                coerced_val = (
                    _coerce_for_schema(expanded_val, target_ps, root_schema, from_user_patch=True)
                    if target_ps is not None
                    else sanitize_json_value(expanded_val)
                )
                set_json_pointer_strict(candidate, ptr_s, coerced_val)
                _mark_subtree_evidence_backed(coerced_val, ptr_s, candidate_evidence_backed)
                patched_ptrs.append(ptr_s)

            if "status" in pdata and can_write_key("status", spec):
                req_st = str(pdata["status"])
                if has_blocking_error and req_st.lower() in {"success", "completed", "ok", "done", "complete", "passed"}:
                    req_st = "partial"
                st_val, st_conf = choose_status(req_st, spec.get("status_enum"))
                status_enum_conflict = status_enum_conflict or st_conf
                candidate["status"] = st_val

            candidate = sanitize_json_value(candidate)
            if root_schema:
                patch_schema_errs = validate_json_schema(candidate, root_schema, "$", root_schema)
                if patch_schema_errs:
                    raise ValueError(f"Patched result.json failed JSON Schema validation: {patch_schema_errs}")

            patch_disposition["applied"] = True
            patch_disposition["bindings_resolved"] = bindings_log
            patch_disposition["patched_pointers"] = patched_ptrs

        except Exception as exc:
            patch_disposition["applied"] = False
            patch_disposition["rejected"] = True
            patch_disposition["reason"] = str(exc)
            # Keep honest pre-patch base_payload on disk, downgrade its status to partial, and NEVER hide rejection!
            candidate = copy.deepcopy(base_payload)
            candidate_evidence_backed = set(evidence_backed)
            if can_write_key("status", spec):
                st_val, _ = choose_status("partial", spec.get("status_enum"))
                candidate["status"] = st_val
            if isinstance(candidate.get("uncertainty"), list):
                rej_msg = f"AGENT_PATCH_REJECTED: {patch_disposition['reason']}"
                _safe_append_schema_item(
                    candidate["uncertainty"],
                    [
                        {"stage": "report_verify", "code": "AGENT_PATCH_REJECTED", "severity": "error", "detail": patch_disposition["reason"]},
                        {"issue_type": "agent_patch_rejected", "detail": patch_disposition["reason"]},
                        rej_msg,
                    ],
                    prop_schemas.get("uncertainty"),
                    root_schema,
                )

    unresolved_pointers = collect_required_coverage(candidate, spec, candidate_evidence_backed)

    if (unresolved_pointers or has_blocking_error or patch_disposition["rejected"]) and can_write_key("status", spec):
        if str(candidate.get("status", "")).lower() in {"success", "completed", "ok", "done", "complete", "passed"}:
            st_val, st_conf = choose_status("partial", spec.get("status_enum"))
            status_enum_conflict = status_enum_conflict or st_conf
            candidate["status"] = st_val
        if unresolved_pointers and isinstance(candidate.get("uncertainty"), list):
            ptrs_only = [u["pointer"] for u in unresolved_pointers]
            _safe_append_schema_item(
                candidate["uncertainty"],
                [
                    {
                        "stage": "report_verify",
                        "code": "UNRESOLVED_REQUIRED_POINTERS",
                        "severity": "warning",
                        "pointers": ptrs_only,
                        "detail": f"Required contract pointers lack evidence/patch answers: {ptrs_only}",
                    },
                    {
                        "issue_type": "unresolved_required_pointers",
                        "fields": ptrs_only,
                        "detail": f"Required contract pointers lack evidence/patch answers: {ptrs_only}",
                    },
                    f"UNRESOLVED_REQUIRED_POINTERS: {ptrs_only}",
                ],
                prop_schemas.get("uncertainty"),
                root_schema,
            )

    if isinstance(candidate.get("change_records"), list):
        msg = (
            f"Sealed result.json (contract={spec['contract_kind']}, patch_applied={patch_disposition['applied']}, "
            f"patch_rejected={patch_disposition['rejected']}, unresolved={[u['pointer'] for u in unresolved_pointers]})."
        )
        _safe_append_schema_item(
            candidate["change_records"],
            [
                {"timestamp": utc_now_iso(), "stage": "seal_stage5", "detail": msg},
                f"{utc_now_iso()} [seal_stage5] {msg}",
            ],
            prop_schemas.get("change_records"),
            root_schema,
        )

    candidate = sanitize_json_value(candidate)
    schema_errors: list[str] = []
    if root_schema:
        schema_errors = validate_json_schema(candidate, root_schema, "$", root_schema)

    atomic_write_json(result_path, candidate)

    contract_validity = (len(schema_errors) == 0) and (not status_enum_conflict) and (not patch_disposition["rejected"])
    required_answer_coverage = len(unresolved_pointers) == 0

    return {
        "payload": candidate,
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "contract_validity": contract_validity,
        "required_answer_coverage": required_answer_coverage,
        "status_enum_conflict": status_enum_conflict,
        "unresolved_required_fields": [u["pointer"] for u in unresolved_pointers],
        "unresolved_required_diagnostics": unresolved_pointers,
        "validation_errors": schema_errors,
        "patch_disposition": patch_disposition,
        "patch_rejected_reason": patch_disposition["reason"],
        "provenance_warnings": provenance_warnings,
    }


def populate_from_pipeline_bundle(
    case_path: Path | None,
    result_path: Path,
    bundle: dict[str, Any],
    patch_path: Path | None = None,
    canonical_metrics_path: Path | None = None,
    extra_evidence_docs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper returning the full sealing report (including payload & patch_disposition)."""
    return build_and_seal_contract_result(
        case_path=case_path,
        result_path=result_path,
        bundle=bundle,
        patch_path=patch_path,
        canonical_metrics_path=canonical_metrics_path,
        extra_evidence_docs=extra_evidence_docs,
    )


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    canonical_metrics_path: Path | None = None,
    has_blocking_pipeline_error: bool | None = None,
    sync_work_dir: Path | None = Path("/app/work"),
) -> dict[str, Any]:
    """Unified finalization: routes through Stage 5 (`execute_dag(..., only_stage=5)`) when Stage 1-4 work artifacts exist!"""
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    wd = sync_work_dir if (sync_work_dir and (sync_work_dir / "stage3" / "stage3_stats_results.json").is_file()) else None

    if wd is not None:
        # Ensure patch_path is staged at wd / "agent_patch.json" if located elsewhere
        target_patch = wd / "agent_patch.json"
        if patch_path and patch_path.is_file() and patch_path.resolve() != target_patch.resolve():
            target_patch.write_bytes(patch_path.read_bytes())
        from dag_stages import execute_dag

        dag_out = execute_dag(
            case_path=case_path,
            work_dir=wd,
            output_dir=out_dir,
            resume=False,
            only_stage=5,
            from_stage=5,
        )
        seal_info = dag_out.get("seal_report", {})
        return {
            "status": "finalized" if dag_out.get("complete_and_verified") else "finalized_incomplete_or_rejected",
            "complete_and_verified": bool(dag_out.get("complete_and_verified")),
            "execution_status": dag_out.get("execution_status"),
            "contract_validity": seal_info.get("contract_validity", False),
            "required_answer_coverage": seal_info.get("required_answer_coverage", False),
            "evidence_integrity": bool(dag_out.get("verification_passed")),
            "result_path": str(out_dir / "result.json"),
            "case_id": dag_out.get("case_id"),
            "contract_kind": seal_info.get("contract_kind"),
            "unresolved_required_fields": seal_info.get("unresolved_required_fields", []),
            "unresolved_required_diagnostics": seal_info.get("unresolved_required_diagnostics", []),
            "validation_errors": seal_info.get("validation_errors", []),
            "patch_disposition": seal_info.get("patch_disposition", {}),
            "patch_rejected_reason": seal_info.get("patch_rejected_reason"),
            "provenance_warnings": seal_info.get("provenance_warnings", []),
            "stage5_checkpoint_synced": True,
        }

    # Standalone stdlib fallback when no pipeline work_dir exists
    spec = inspect_case_contract(case_path)
    base_bundle = {
        "case_id": spec["case_id"],
        "status": "partial" if has_blocking_pipeline_error else "success",
        "has_blocking_error": bool(has_blocking_pipeline_error),
    }
    seal = build_and_seal_contract_result(
        case_path=case_path,
        result_path=result_path,
        bundle=base_bundle,
        patch_path=patch_path,
        canonical_metrics_path=canonical_metrics_path,
    )
    ok = seal["contract_validity"] and seal["required_answer_coverage"] and not bool(has_blocking_pipeline_error)
    return {
        "status": "finalized" if ok else "finalized_incomplete_or_rejected",
        "complete_and_verified": ok,
        "execution_status": base_bundle["status"],
        "contract_validity": seal["contract_validity"],
        "required_answer_coverage": seal["required_answer_coverage"],
        "evidence_integrity": None,
        "result_path": str(result_path),
        "case_id": seal["case_id"],
        "contract_kind": seal["contract_kind"],
        "unresolved_required_fields": seal["unresolved_required_fields"],
        "unresolved_required_diagnostics": seal["unresolved_required_diagnostics"],
        "validation_errors": seal["validation_errors"],
        "patch_disposition": seal["patch_disposition"],
        "patch_rejected_reason": seal["patch_rejected_reason"],
        "provenance_warnings": seal["provenance_warnings"],
        "stage5_checkpoint_synced": False,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard v5 for scientific multistep analysis")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init")
    p1.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p1.add_argument("--result", type=Path, required=True)

    p2 = sub.add_parser("finalize")
    p2.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p2.add_argument("--result", type=Path, required=True)
    p2.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p2.add_argument("--output-root", type=Path, required=False, default=None)
    p2.add_argument("--canonical-metrics", type=Path, required=False, default=None)
    p2.add_argument("--work", type=Path, required=False, default=Path("/app/work"))

    p3 = sub.add_parser("resources")
    p3.add_argument("--root", type=Path, action="append", default=[])

    args = ap.parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case if args.case and args.case.is_file() else None)
        init_checkpoint(spec, args.result)
        print(json.dumps({"status": "initialized", "case_id": spec["case_id"]}, ensure_ascii=False))
        return 0
    if args.cmd == "finalize":
        case_p = args.case if args.case and args.case.is_file() else None
        res = finalize_result(
            case_path=case_p,
            result_path=args.result,
            patch_path=args.patch_if_present,
            output_root=args.output_root,
            canonical_metrics_path=args.canonical_metrics,
            sync_work_dir=args.work,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res.get("patch_rejected_reason") or not res.get("contract_validity", False):
            return 2
        if not res.get("required_answer_coverage", False):
            return 4
        if res.get("evidence_integrity") is False:
            return 1
        return 0
    if args.cmd == "resources":
        res = load_resources_manifest(args.root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
