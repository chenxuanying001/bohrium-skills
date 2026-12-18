#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Typed Resources Manifest & Recursive Schema Projector (v3).

Upgrades over v2:
1. Typed capability normalization in `load_resources_manifest()`: parses transport (`cli`, `http`,
   `native_harness`, `file`), supported operations (`generate`, `edit`, `inpaint`, `vectorize`),
   typed reference attachment roles (`target_panel`, `style_reference`, `canonical_asset`, `edit_mask`),
   response format, timeout, and verbatim `provider_config`, reporting ambiguous/unsupported descriptors.
2. Unified recursive contract normalization & projection (`project_deliverables_to_contract`) supporting
   `$ref`, `allOf`, `anyOf`, `oneOf`, nullable types (`["null", "string"]`), closed nested objects,
   schema-valued `additionalProperties`, `uniqueItems`, and `field_map` / `field_descriptor_list` schemas.
3. Explicit `populated_pointers` ledger separating evidence-populated `0`, `false`, `[]`, `{}` from
   unpopulated checkpoint placeholders.
4. Candidate-copy patch application preserving last committed `result.json` on malformed patches,
   schema-gated diagnostics before closed-object stripping, audit-gated completion status, and
   containment-checked artifact verification supporting spaces in filenames.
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

ARTIFACT_SUFFIXES = {".svg", ".png", ".json", ".yaml", ".yml", ".pdf", ".jpg", ".jpeg", ".webp"}
SUCCESS_TOKENS = {"success", "completed", "ok", "done", "complete", "passed"}

PY_TYPE_TO_SCHEMA_TYPE = {
    "list": "array",
    "dict": "object",
    "bool": "boolean",
    "int": "integer",
    "float": "number",
    "str": "string",
    "NoneType": "null",
}

PROVENANCE_AND_PROSE_KEYS = {
    "sources",
    "input_files",
    "reference_figure",
    "reference_figures_found",
    "source_provenance",
    "provenance",
    "original_path",
    "source_path",
    "source_svg",
    "source_raster",
    "old_source",
    "replacement_source",
    "replaces_svg",
    "style_config_ref",
    "manifest_path",
    "summary",
    "description",
    "message",
    "notes",
    "detail",
    "how_to_extend",
    "how_to_add_or_replace_stage",
    "uncertainty",
    "change_records",
    "scientific_meaning",
    "meaning",
    "svg_symbol_xml",
    "title",
    "caption",
    "label",
    "sublabel",
    "preserved_labels",
    "preserve_labels",
    "asset_catalog",
    "token_sources",
    "reuse_protocol",
}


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
        # Windows indexing can hold a transient open handle on a just-published JSON.
        import time
        for retry in range(6):
            try:
                os.replace(tmp_name, target_path)
                break
            except PermissionError:
                if retry == 5:
                    raise
                time.sleep(.035 * (retry+1))
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _populated_ledger_path(result_path: Path) -> Path:
    return result_path.parent / f".{result_path.stem}_populated.json"


def _load_populated_pointers(result_path: Path) -> set[str]:
    lp = _populated_ledger_path(result_path)
    if lp.is_file():
        try:
            obj = json.loads(lp.read_text(encoding="utf-8"))
            if isinstance(obj, list):
                return {str(x) for x in obj}
        except Exception:
            pass
    return set()


def _save_populated_pointers(result_path: Path, pointers: set[str]) -> None:
    try:
        lp = _populated_ledger_path(result_path)
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps(sorted(pointers), ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Indentation-Aware Fallback YAML Parser & Typed `resources.yaml` Capability Normalizer
# ---------------------------------------------------------------------------


def _parse_yaml_scalar(raw_val: str) -> Any:
    s = raw_val.strip()
    if not s:
        return ""
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(tok) for tok in inner.split(",")]
    sl = s.lower()
    if sl in {"true", "yes"}:
        return True
    if sl in {"false", "no"}:
        return False
    if sl in {"null", "none", "~"}:
        return None
    if re.match(r"^[+-]?[0-9]+$", s):
        return int(s)
    if re.match(r"^[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+)$", s):
        return float(s)
    return s


def _fallback_parse_nested_yaml(raw: str) -> dict[str, Any]:
    if raw.lstrip().startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    """Dependency-free indentation-aware YAML subset parser for nested dicts and lists."""
    lines: list[tuple[int, str]] = []
    for raw_line in raw.splitlines():
        no_comment = re.sub(r"\s+#.*$", "", raw_line) if not raw_line.lstrip().startswith("#") else ""
        stripped = no_comment.strip()
        if not stripped:
            continue
        indent = len(no_comment) - len(no_comment.lstrip(" "))
        lines.append((indent, stripped))
    if not lines:
        return {}

    def _parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(lines):
            return {}, idx
        first_indent, first_text = lines[idx]
        if first_indent < min_indent:
            return {}, idx
        is_list = first_text.startswith("- ") or first_text == "-"
        if is_list:
            arr: list[Any] = []
            while idx < len(lines):
                ind, txt = lines[idx]
                if ind < first_indent or not (txt.startswith("- ") or txt == "-"):
                    break
                if ind > first_indent:
                    break
                rest = txt[1:].strip()
                idx += 1
                if not rest:
                    sub_val, idx = _parse_block(idx, first_indent + 1)
                    arr.append(sub_val)
                elif ":" in rest and not rest.startswith(("http://", "https://", '"', "'")):
                    k, v_part = rest.split(":", 1)
                    item_dict: dict[str, Any] = {}
                    v_trim = v_part.strip()
                    if v_trim:
                        item_dict[k.strip()] = _parse_yaml_scalar(v_trim)
                    else:
                        sub_val, idx = _parse_block(idx, first_indent + 1)
                        item_dict[k.strip()] = sub_val
                    while idx < len(lines) and lines[idx][0] > first_indent:
                        cind, ctxt = lines[idx]
                        if ctxt.startswith("- "):
                            break
                        if ":" in ctxt:
                            ck, cv = ctxt.split(":", 1)
                            cv_t = cv.strip()
                            idx += 1
                            if cv_t:
                                item_dict[ck.strip()] = _parse_yaml_scalar(cv_t)
                            else:
                                sub_v, idx = _parse_block(idx, cind + 1)
                                item_dict[ck.strip()] = sub_v
                        else:
                            idx += 1
                    arr.append(item_dict)
                else:
                    arr.append(_parse_yaml_scalar(rest))
            return arr, idx
        else:
            mapping: dict[str, Any] = {}
            while idx < len(lines):
                ind, txt = lines[idx]
                if ind < first_indent or txt.startswith("- "):
                    break
                if ind > first_indent:
                    idx += 1
                    continue
                if ":" not in txt:
                    idx += 1
                    continue
                k, v_part = txt.split(":", 1)
                k_clean = k.strip()
                v_trim = v_part.strip()
                idx += 1
                if v_trim:
                    mapping[k_clean] = _parse_yaml_scalar(v_trim)
                else:
                    sub_val, idx = _parse_block(idx, first_indent + 1)
                    mapping[k_clean] = sub_val
            return mapping, idx

    parsed, _ = _parse_block(0, 0)
    return parsed if isinstance(parsed, dict) else {"resources": parsed}


IMAGE_TOOL_SECTIONS = {"image_gen", "image_generator", "image_model", "image_editor", "image_tools"}
EXPLICIT_IMAGE_CAP_TOKENS = {
    "image_gen",
    "image-gen",
    "image_generation",
    "image-generation",
    "text_to_image",
    "text-to-image",
    "image_edit",
    "image-edit",
    "image_editing",
    "inpaint",
    "inpainting",
    "img2img",
    "svg_gen",
    "figure_painter",
    "figure-painter",
    "illustrator",
}
EXPLICIT_IMAGE_ENDPOINT_PATHS = ("/images/generations", "/images/edits", "/v1/images", "/generate-image", "/edit-image")


def _normalize_capability_record(
    item: dict[str, Any],
    base_dir: Path,
    section_hint: str = "",
    default_name: str = "",
) -> dict[str, Any]:
    name = str(item.get("name") or item.get("id") or default_name or "").strip()
    kind = str(item.get("kind") or item.get("type") or section_hint or "").strip().lower()
    role = str(item.get("role") or section_hint or kind or "resource").strip().lower()

    raw_caps = item.get("capabilities") or item.get("capability") or item.get("operations") or item.get("supported_operations") or []
    if isinstance(raw_caps, str):
        cap_list = [t.strip().lower() for t in re.split(r"[,;\s]+", raw_caps) if t.strip()]
    elif isinstance(raw_caps, list):
        cap_list = [str(t).strip().lower() for t in raw_caps if str(t).strip()]
    else:
        cap_list = []

    endpoint = item.get("endpoint") or item.get("url") or item.get("base_url")
    command = item.get("command") or item.get("cli") or item.get("argv")
    harness_tool = item.get("harness_tool") or item.get("mcp_tool") or item.get("native_tool")

    rpath: str | None = None
    if item.get("path"):
        p = Path(str(item["path"]))
        full = p if p.is_absolute() else (base_dir / p)
        rpath = str(full.resolve()) if full.exists() else str(full)

    # Determine transport unambiguously
    active_transports: list[str] = []
    if command:
        active_transports.append("cli")
    if endpoint:
        active_transports.append("http")
    if harness_tool or kind in {"native_harness", "harness_tool", "mcp"}:
        active_transports.append("native_harness")

    if len(active_transports) == 1:
        transport = active_transports[0]
    elif len(active_transports) > 1:
        transport = str(item.get("transport") or active_transports[0]).lower()
    elif rpath:
        transport = "file"
    else:
        transport = "unsupported"

    # Determine whether this record advertises image generation/editing without fragile short substrings
    ep_lower = str(endpoint or "").lower()
    token_bag = set(cap_list) | {
        tok
        for src in (name, kind, role, str(item.get("model") or ""))
        for tok in re.split(r"[^a-zA-Z0-9_-]+", src.lower())
        if tok
    }
    has_explicit_img_cap = (
        bool(token_bag & EXPLICIT_IMAGE_CAP_TOKENS)
        or section_hint.lower() in IMAGE_TOOL_SECTIONS
        or any(ep_p in ep_lower for ep_p in EXPLICIT_IMAGE_ENDPOINT_PATHS)
        or any(m in str(item.get("model") or "").lower() for m in ("flux", "dalle", "dall-e", "imagen", "seedream", "wanx", "kolors", "illustrator"))
    )

    supported_ops: list[str] = []
    for op_tok in cap_list:
        if op_tok in {"generate", "text_to_image", "text-to-image", "image_gen", "image-gen", "image_generation"} and "generate" not in supported_ops:
            supported_ops.append("generate")
        if op_tok in {"edit", "image_edit", "image-edit", "image_editing", "img2img"} and "edit" not in supported_ops:
            supported_ops.append("edit")
        if op_tok in {"inpaint", "inpainting", "mask_edit"} and "inpaint" not in supported_ops:
            supported_ops.append("inpaint")
        if op_tok in {"vectorize", "svg_gen"} and "vectorize" not in supported_ops:
            supported_ops.append("vectorize")
    if not supported_ops and has_explicit_img_cap:
        if "/edits" in ep_lower or "edit" in token_bag:
            supported_ops = ["edit", "generate"]
        else:
            supported_ops = ["generate"]
            if item.get("accepts_reference_images") or item.get("reference_inputs") or item.get("accepted_inputs"):
                supported_ops.append("edit")

    # Normalize typed reference attachment capabilities
    raw_inputs = item.get("accepted_inputs") or item.get("reference_inputs") or item.get("inputs") or {}
    if isinstance(raw_inputs, list):
        input_roles = [str(x).strip().lower() for x in raw_inputs if x]
        raster_only = True
        max_att: int | None = None
    elif isinstance(raw_inputs, dict):
        input_roles = [str(x).strip().lower() for x in (raw_inputs.get("roles") or raw_inputs.get("types") or []) if x]
        raster_only = bool(raw_inputs.get("raster_only", True))
        max_att = int(raw_inputs["max_attachments"]) if raw_inputs.get("max_attachments") is not None else None
    else:
        input_roles = []
        raster_only = bool(item.get("raster_only", True))
        max_att = int(item["max_attachments"]) if item.get("max_attachments") is not None else None

    if not input_roles and has_explicit_img_cap:
        input_roles = ["style_reference", "canonical_asset"]
        if "edit" in supported_ops or "inpaint" in supported_ops or transport in {"cli", "http", "native_harness"}:
            input_roles.append("target_panel")
        if "inpaint" in supported_ops or item.get("accepts_mask"):
            input_roles.append("edit_mask")

    accepted_inputs = {
        "roles": input_roles,
        "raster_only": raster_only,
        "max_attachments": max_att,
        "accepts_target_panel": "target_panel" in input_roles,
        "accepts_style_reference": "style_reference" in input_roles,
        "accepts_canonical_asset": "canonical_asset" in input_roles,
        "accepts_edit_mask": "edit_mask" in input_roles,
    }

    response_format = str(item.get("response_format") or item.get("output_format") or "auto").strip().lower()
    timeout_sec = max(5, min(180, int(item.get("timeout_sec") or item.get("timeout") or 45)))

    status = "ready"
    diagnostic: str | None = None
    if has_explicit_img_cap and transport in {"unsupported", "file"}:
        status = "unsupported"
        diagnostic = f"Resource '{name or kind}' advertises image capability without executable cli/http/native_harness interface."
    elif len(active_transports) > 1 and not item.get("transport"):
        status = "ambiguous_transport_resolved_first"
        diagnostic = f"Resource '{name}' declared multiple transports {active_transports}; defaulting to '{transport}'."

    # Preserve ALL provider-specific fields verbatim
    reserved = {"name", "id", "kind", "type", "role", "path"}
    provider_config = {k: copy.deepcopy(v) for k, v in item.items() if k not in reserved}

    return {
        "name": name or (Path(rpath).name if rpath else "resource"),
        "kind": kind or "resource",
        "role": role,
        "path": rpath,
        "transport": transport,
        "command": command,
        "endpoint": endpoint,
        "harness_tool": harness_tool,
        "model": item.get("model"),
        "is_image_tool": has_explicit_img_cap,
        "supported_operations": supported_ops,
        "accepted_inputs": accepted_inputs,
        "response_format": response_format,
        "timeout_sec": timeout_sec,
        "status": status,
        "diagnostic": diagnostic,
        "provider_config": provider_config,
    }


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Locate and parse environment/resources.yaml into typed capability records."""
    expanded_roots: list[Path] = []
    for sr in list(search_roots or []):
        expanded_roots.append(sr)
        if sr.name != "environment":
            expanded_roots.append(sr / "environment")
    roots = expanded_roots + [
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
                data = _fallback_parse_nested_yaml(raw)

            resolved_files: dict[str, str] = {}
            typed_records: list[dict[str, Any]] = []
            image_gen_tools: list[dict[str, Any]] = []
            unsupported_descriptors: list[dict[str, Any]] = []
            base_dir = cand.parent

            def _register(item: dict[str, Any], sec_hint: str = "", def_name: str = "") -> None:
                rec = _normalize_capability_record(item, base_dir, section_hint=sec_hint, default_name=def_name)
                typed_records.append(rec)
                if rec["path"]:
                    resolved_files[rec["name"]] = rec["path"]
                if rec["is_image_tool"]:
                    if rec["status"] == "unsupported":
                        unsupported_descriptors.append(rec)
                    else:
                        image_gen_tools.append(rec)

            if isinstance(data, dict):
                for k in ("resources", "tools", "models", "assets", "references", "services", "files", "mcp_servers"):
                    sec = data.get(k)
                    if isinstance(sec, list):
                        for it in sec:
                            if isinstance(it, dict):
                                _register(it, sec_hint=k.rstrip("s"))
                    elif isinstance(sec, dict):
                        for sub_k, sub_v in sec.items():
                            if isinstance(sub_v, dict):
                                _register(sub_v, sec_hint=k.rstrip("s"), def_name=str(sub_k))
                            elif isinstance(sub_v, str):
                                _register({"name": str(sub_k), "path": sub_v}, sec_hint=k.rstrip("s"))
                for ig_k in IMAGE_TOOL_SECTIONS:
                    sec_ig = data.get(ig_k)
                    if isinstance(sec_ig, dict):
                        _register(sec_ig, sec_hint=ig_k, def_name=ig_k)
                    elif isinstance(sec_ig, list):
                        for it in sec_ig:
                            if isinstance(it, dict):
                                _register(it, sec_hint=ig_k)

            # Select recommended image execution route
            selected_route = "deterministic_svg_only"
            if any(t["transport"] in {"cli", "http"} for t in image_gen_tools):
                selected_route = "declared_cli_or_http_adapter"
            elif any(t["transport"] == "native_harness" for t in image_gen_tools):
                selected_route = "native_harness_tool_handoff"

            return {
                "present": True,
                "manifest_path": str(cand),
                "parse_error": parse_error,
                "data": data,
                "records": typed_records,
                "resolved_paths": resolved_files,
                "image_gen_tools": image_gen_tools,
                "unsupported_descriptors": unsupported_descriptors,
                "selected_image_route": selected_route,
            }
    return {
        "present": False,
        "records": [],
        "resolved_paths": {},
        "image_gen_tools": [],
        "unsupported_descriptors": [],
        "selected_image_route": "deterministic_svg_only",
    }


# ---------------------------------------------------------------------------
# Schema Dereferencing (`$ref`, Combinators, Nullable) & Typed Contract Normalization
# ---------------------------------------------------------------------------


def _resolve_local_ref(ref: str, root_schema: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    cur: Any = root_schema
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur if isinstance(cur, dict) else None


def resolve_effective_schema(
    schema: Any,
    root_schema: dict[str, Any] | None = None,
    prefer_non_null: bool = True,
    _seen_refs: set[str] | None = None,
) -> dict[str, Any]:
    """Dereference `$ref`, merge `allOf`, and select primary non-null branch of `anyOf`/`oneOf` for projection."""
    if not isinstance(schema, dict):
        return {}
    rschema = root_schema if root_schema is not None else schema
    seen = set(_seen_refs or set())

    cur = copy.deepcopy(schema)
    if isinstance(cur.get("$ref"), str):
        ref_str = cur["$ref"]
        if ref_str not in seen:
            seen.add(ref_str)
            target = _resolve_local_ref(ref_str, rschema)
            if isinstance(target, dict):
                merged = copy.deepcopy(target)
                for k, v in cur.items():
                    if k != "$ref":
                        merged[k] = v
                cur = resolve_effective_schema(merged, rschema, prefer_non_null=prefer_non_null, _seen_refs=seen)

    if isinstance(cur.get("allOf"), list):
        merged_props: dict[str, Any] = copy.deepcopy(cur.get("properties") or {})
        merged_req: list[str] = list(cur.get("required") or [])
        base_merged = {k: v for k, v in cur.items() if k != "allOf"}
        for branch in cur["allOf"]:
            rb = resolve_effective_schema(branch, rschema, prefer_non_null=prefer_non_null, _seen_refs=seen)
            for bk, bv in rb.items():
                if bk == "properties" and isinstance(bv, dict):
                    merged_props.update(bv)
                elif bk == "required" and isinstance(bv, list):
                    for r_item in bv:
                        if r_item not in merged_req:
                            merged_req.append(r_item)
                elif bk == "additionalProperties" and bv is False:
                    base_merged["additionalProperties"] = False
                elif bk not in base_merged:
                    base_merged[bk] = bv
        if merged_props:
            base_merged["properties"] = merged_props
        if merged_req:
            base_merged["required"] = merged_req
        cur = base_merged

    for comb in ("oneOf", "anyOf"):
        branches = cur.get(comb)
        if isinstance(branches, list) and branches:
            resolved_branches = [
                resolve_effective_schema(b, rschema, prefer_non_null=prefer_non_null, _seen_refs=seen)
                for b in branches
                if isinstance(b, dict)
            ]
            if prefer_non_null:
                non_null = [b for b in resolved_branches if b.get("type") != "null"]
                if non_null:
                    chosen = copy.deepcopy(non_null[0])
                    chosen["_nullable"] = any(b.get("type") == "null" for b in resolved_branches)
                    return chosen
            if resolved_branches:
                return resolved_branches[0]

    raw_t = cur.get("type")
    if isinstance(raw_t, list):
        non_null_t = [t for t in raw_t if t != "null"]
        cur["_nullable"] = "null" in raw_t
        if prefer_non_null and non_null_t:
            cur["type"] = non_null_t[0]
        elif raw_t:
            cur["type"] = raw_t[0]
    return cur


def _parse_type_descriptor_str(desc: str) -> dict[str, Any]:
    tl = desc.strip().lower()
    nullable = "optional" in tl or "none" in tl or "null" in tl or tl.endswith("?")
    if any(w in tl for w in ("list", "array", "[]")):
        item_t = "object" if ("dict" in tl or "obj" in tl) else ("integer" if "int" in tl else "string")
        s: dict[str, Any] = {"type": "array", "items": {"type": item_t}}
    elif any(w in tl for w in ("dict", "object", "map", "mapping", "json")):
        s = {"type": "object"}
    elif "bool" in tl:
        s = {"type": "boolean"}
    elif "int" in tl:
        s = {"type": "integer"}
    elif any(w in tl for w in ("float", "num", "double")):
        s = {"type": "number"}
    else:
        s = {"type": "string"}
    if nullable:
        s["type"] = ["null", s["type"]]
    return s


def _default_for_schema(prop_schema: Any, root_schema: dict[str, Any] | None = None) -> Any:
    if not isinstance(prop_schema, dict):
        return None
    if "default" in prop_schema:
        return copy.deepcopy(prop_schema["default"])
    if "const" in prop_schema:
        return copy.deepcopy(prop_schema["const"])

    # Check if nullable before resolving `prefer_non_null=True`
    raw_t = prop_schema.get("type")
    if isinstance(raw_t, list) and "null" in raw_t:
        return None
    for comb in ("anyOf", "oneOf"):
        if isinstance(prop_schema.get(comb), list):
            if any(isinstance(b, dict) and b.get("type") == "null" for b in prop_schema[comb]):
                return None

    eff = resolve_effective_schema(prop_schema, root_schema, prefer_non_null=True)
    if "const" in eff:
        return copy.deepcopy(eff["const"])
    enum_vals = eff.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "partially_completed", "pending", "incomplete", "unverifiable"):
            if pref in enum_vals:
                return pref
        return enum_vals[0]
    t = eff.get("type")
    if t == "string":
        return ""
    if t == "array":
        return []
    if t == "object":
        out: dict[str, Any] = {}
        props = eff.get("properties", {})
        req = set(eff.get("required") or [])
        if isinstance(props, dict):
            for k, v in props.items():
                if k in req or eff.get("additionalProperties") is not False:
                    out[k] = _default_for_schema(v, root_schema)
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

    case_id: Any = case_data.get("case_id", case_data.get("id", explicit_case_id or "standalone-series-case"))
    raw_contract = case_data.get("output_contract")
    contract_kind = "unspecified"
    required_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True
    normalized_schema: dict[str, Any] = {"type": "object", "properties": {}, "required": [], "additionalProperties": True}

    if isinstance(raw_contract, dict):
        if (
            raw_contract.get("type") == "object"
            or "properties" in raw_contract
            or "additionalProperties" in raw_contract
            or "$ref" in raw_contract
            or "allOf" in raw_contract
            or "oneOf" in raw_contract
            or "anyOf" in raw_contract
        ):
            contract_kind = "json_schema"
            eff_root = resolve_effective_schema(raw_contract, raw_contract, prefer_non_null=True)
            normalized_schema = copy.deepcopy(raw_contract)
            if eff_root.get("additionalProperties") is False:
                allows_extra = False
            props = eff_root.get("properties", {})
            if isinstance(props, dict):
                for k, sub in props.items():
                    initial_fields[k] = _default_for_schema(sub, raw_contract)
                    sub_eff = resolve_effective_schema(sub, raw_contract, prefer_non_null=True)
                    if k == "status" and isinstance(sub_eff.get("enum"), list):
                        status_enum = [str(x) for x in sub_eff["enum"]]
            req = eff_root.get("required", [])
            if isinstance(req, list):
                required_keys = [str(k) for k in req]
                for rk in required_keys:
                    initial_fields.setdefault(rk, None)
        elif isinstance(raw_contract.get("fields"), list):
            contract_kind = "field_descriptor_list"
            allows_extra = bool(raw_contract.get("additionalProperties", True))
            n_props: dict[str, Any] = {}
            for item in raw_contract["fields"]:
                if isinstance(item, dict) and "name" in item:
                    fn = str(item["name"])
                    f_schema = copy.deepcopy(item)
                    if isinstance(f_schema.get("type"), str) and f_schema["type"].lower() not in {
                        "string", "array", "object", "boolean", "integer", "number", "null"
                    }:
                        f_schema.update(_parse_type_descriptor_str(f_schema["type"]))
                    elif isinstance(f_schema.get("type"), str):
                        f_schema["type"] = PY_TYPE_TO_SCHEMA_TYPE.get(f_schema["type"], f_schema["type"].lower())
                    n_props[fn] = f_schema
                    initial_fields[fn] = _default_for_schema(f_schema, f_schema)
                    if item.get("required", True):
                        required_keys.append(fn)
                    if fn == "status" and isinstance(item.get("enum"), list):
                        status_enum = [str(x) for x in item["enum"]]
                elif isinstance(item, str):
                    n_props[item] = {}
                    initial_fields[item] = None
                    required_keys.append(item)
            normalized_schema = {
                "type": "object",
                "properties": n_props,
                "required": list(required_keys),
                "additionalProperties": allows_extra,
            }
        else:
            contract_kind = "field_map"
            n_props = {}
            for k, v in raw_contract.items():
                sk = str(k)
                if isinstance(v, dict):
                    f_schema = copy.deepcopy(v)
                    if isinstance(f_schema.get("type"), str):
                        f_schema["type"] = PY_TYPE_TO_SCHEMA_TYPE.get(f_schema["type"], f_schema["type"].lower())
                    n_props[sk] = f_schema
                    initial_fields[sk] = _default_for_schema(f_schema, raw_contract)
                    if sk == "status" and isinstance(v.get("enum"), list):
                        status_enum = [str(x) for x in v["enum"]]
                    if v.get("required", True):
                        required_keys.append(sk)
                elif isinstance(v, str):
                    f_schema = _parse_type_descriptor_str(v)
                    n_props[sk] = f_schema
                    initial_fields[sk] = _default_for_schema(f_schema)
                    required_keys.append(sk)
                else:
                    n_props[sk] = {"type": PY_TYPE_TO_SCHEMA_TYPE.get(type(v).__name__, "string")}
                    initial_fields[sk] = copy.deepcopy(v)
                    required_keys.append(sk)
            normalized_schema = {
                "type": "object",
                "properties": n_props,
                "required": list(required_keys),
                "additionalProperties": True,
            }
    elif isinstance(raw_contract, list):
        contract_kind = "key_list"
        n_props = {}
        for k in raw_contract:
            if isinstance(k, str):
                n_props[k] = {}
                initial_fields[k] = None
                required_keys.append(k)
        normalized_schema = {
            "type": "object",
            "properties": n_props,
            "required": list(required_keys),
            "additionalProperties": True,
        }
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
        "normalized_schema": normalized_schema,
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


def _can_append_diagnostic_array(key: str, spec: dict[str, Any]) -> bool:
    if not can_write_key(key, spec):
        return False
    n_schema = spec.get("normalized_schema")
    if not isinstance(n_schema, dict):
        return True
    eff = resolve_effective_schema(n_schema, n_schema, prefer_non_null=True)
    props = eff.get("properties")
    if isinstance(props, dict) and key in props:
        p_eff = resolve_effective_schema(props[key], n_schema, prefer_non_null=True)
        if p_eff.get("type") and p_eff.get("type") != "array":
            return False
        items_s = p_eff.get("items")
        if isinstance(items_s, dict):
            i_eff = resolve_effective_schema(items_s, n_schema, prefer_non_null=True)
            if i_eff.get("type") and i_eff.get("type") != "object":
                return False
            if i_eff.get("additionalProperties") is False or i_eff.get("required"):
                return False
    elif eff.get("additionalProperties") is False:
        return False
    elif isinstance(eff.get("additionalProperties"), dict):
        ap_eff = resolve_effective_schema(eff["additionalProperties"], n_schema, prefer_non_null=True)
        if ap_eff.get("type") and ap_eff.get("type") != "array":
            return False
    return True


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
        if c in status_enum:
            return c
    if desired != "success":
        for v in status_enum:
            if v.lower() not in SUCCESS_TOKENS:
                return v
        return desired
    return status_enum[0]


def init_checkpoint(
    spec: dict[str, Any], result_path: Path, note: str = "Initial partial contract checkpoint."
) -> dict[str, Any]:
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    populated: set[str] = set()
    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
        populated.add("/case_id")
    if can_write_key("status", spec):
        payload["status"] = choose_status("partial", spec.get("status_enum"))
        populated.add("/status")
    if _can_append_diagnostic_array("change_records", spec):
        if not isinstance(payload.get("change_records"), list):
            payload["change_records"] = []
        payload["change_records"].append({"timestamp": utc_now_iso(), "stage": "init_checkpoint", "detail": note})
        populated.add("/change_records")
    atomic_write_json(result_path, payload)
    _save_populated_pointers(result_path, populated)
    return payload


def set_json_pointer(doc: dict[str, Any], pointer: str, value: Any) -> None:
    if not pointer or pointer == "/":
        if not isinstance(value, dict):
            raise ValueError("Root pointer '/' requires an object value")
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
                raise IndexError(f"JSON pointer '{pointer}' array index {idx} out of range (len={len(cur)})")
            cur = cur[idx]
        else:
            raise ValueError(f"Cannot traverse non-container at '{part}' in pointer '{pointer}'")
    last = parts[-1]
    if isinstance(cur, dict):
        cur[last] = value
    elif isinstance(cur, list):
        if last == "-":
            cur.append(value)
        else:
            idx = int(last)
            if idx < 0 or idx > len(cur):
                raise IndexError(f"JSON pointer '{pointer}' target index {idx} out of bounds (len={len(cur)})")
            if idx == len(cur):
                cur.append(value)
            else:
                cur[idx] = value
    else:
        raise ValueError(f"Cannot set property '{last}' on scalar in pointer '{pointer}'")


# ---------------------------------------------------------------------------
# Recursive Schema Validator & `$ref` / Combinator Closed-Object Stripper
# ---------------------------------------------------------------------------


def _validate_json_schema_node(
    val: Any,
    schema: Any,
    path: str,
    errors: list[str],
    root_schema: dict[str, Any] | None = None,
) -> None:
    if not isinstance(schema, dict):
        return
    rschema = root_schema if root_schema is not None else schema
    if isinstance(schema.get("$ref"), str):
        target = _resolve_local_ref(schema["$ref"], rschema)
        if target is None:
            errors.append(f"{path}: unresolved $ref {schema['$ref']!r}")
            return
        _validate_json_schema_node(val, target, path, errors, rschema)
        # Validate sibling keywords alongside $ref (Draft 2019-09 / 2020-12)
        sib = {k: v for k, v in schema.items() if k != "$ref"}
        if sib:
            _validate_json_schema_node(val, sib, path, errors, rschema)
        return

    if "const" in schema and val != schema["const"]:
        errors.append(f"{path}: value {val!r} != const {schema['const']!r}")
    if "enum" in schema and isinstance(schema["enum"], list) and val not in schema["enum"]:
        errors.append(f"{path}: value {val!r} not in enum {schema['enum']}")

    if isinstance(schema.get("allOf"), list):
        for sub in schema["allOf"]:
            _validate_json_schema_node(val, sub, path, errors, rschema)
    if isinstance(schema.get("anyOf"), list) and schema["anyOf"]:
        matched = 0
        for sub in schema["anyOf"]:
            sub_errs: list[str] = []
            _validate_json_schema_node(val, sub, path, sub_errs, rschema)
            if not sub_errs:
                matched += 1
        if matched == 0:
            errors.append(f"{path}: value did not match any branch in anyOf")
    if isinstance(schema.get("oneOf"), list) and schema["oneOf"]:
        matched = 0
        for sub in schema["oneOf"]:
            sub_errs = []
            _validate_json_schema_node(val, sub, path, sub_errs, rschema)
            if not sub_errs:
                matched += 1
        if matched != 1:
            errors.append(f"{path}: value matched {matched} branches in oneOf (expected exactly 1)")

    expected_t = schema.get("type")
    if expected_t:
        types = expected_t if isinstance(expected_t, list) else [expected_t]
        norm_types = [PY_TYPE_TO_SCHEMA_TYPE.get(str(t), str(t).lower()) for t in types]
        ok = False
        for t in norm_types:
            if t == "null" and val is None:
                ok = True
            elif t == "string" and isinstance(val, str):
                ok = True
            elif t == "boolean" and isinstance(val, bool):
                ok = True
            elif t == "integer" and isinstance(val, int) and not isinstance(val, bool):
                ok = True
            elif t == "number" and isinstance(val, (int, float)) and not isinstance(val, bool):
                ok = True
            elif t == "array" and isinstance(val, list):
                ok = True
            elif t == "object" and isinstance(val, dict):
                ok = True
        if not ok:
            errors.append(f"{path}: expected type {expected_t}, got {type(val).__name__}")
            return

    if isinstance(val, str):
        if isinstance(schema.get("minLength"), int) and len(val) < schema["minLength"]:
            errors.append(f"{path}: string length {len(val)} < minLength {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(val) > schema["maxLength"]:
            errors.append(f"{path}: string length {len(val)} > maxLength {schema['maxLength']}")
        if isinstance(schema.get("pattern"), str):
            try:
                if re.search(schema["pattern"], val) is None:
                    errors.append(f"{path}: string {val!r} does not match pattern {schema['pattern']!r}")
            except re.error:
                pass
    elif isinstance(val, (int, float)) and not isinstance(val, bool):
        if isinstance(schema.get("minimum"), (int, float)) and val < schema["minimum"]:
            errors.append(f"{path}: value {val} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), (int, float)) and val > schema["maximum"]:
            errors.append(f"{path}: value {val} > maximum {schema['maximum']}")
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and val <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: value {val} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and val >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: value {val} >= exclusiveMaximum {schema['exclusiveMaximum']}")
    elif isinstance(val, dict):
        if isinstance(schema.get("minProperties"), int) and len(val) < schema["minProperties"]:
            errors.append(f"{path}: object properties {len(val)} < minProperties {schema['minProperties']}")
        if isinstance(schema.get("maxProperties"), int) and len(val) > schema["maxProperties"]:
            errors.append(f"{path}: object properties {len(val)} > maxProperties {schema['maxProperties']}")
        req = schema.get("required", [])
        if isinstance(req, list):
            for rk in req:
                if rk not in val:
                    errors.append(f"{path}: missing required key '{rk}'")
        props = schema.get("properties", {}) if isinstance(schema.get("properties"), dict) else {}
        add_props = schema.get("additionalProperties", True)
        if add_props is False:
            for k in list(val.keys()):
                if k not in props:
                    errors.append(f"{path}: unauthorized additional key '{k}'")
        elif isinstance(add_props, dict):
            for k, kv in val.items():
                if k not in props:
                    _validate_json_schema_node(kv, add_props, f"{path}/{k}", errors, rschema)
        for k, sub in props.items():
            if k in val:
                _validate_json_schema_node(val[k], sub, f"{path}/{k}", errors, rschema)
    elif isinstance(val, list):
        if isinstance(schema.get("minItems"), int) and len(val) < schema["minItems"]:
            errors.append(f"{path}: array length {len(val)} < minItems {schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(val) > schema["maxItems"]:
            errors.append(f"{path}: array length {len(val)} > maxItems {schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            seen_ser: set[str] = set()
            for idx, item in enumerate(val):
                ser = json.dumps(item, sort_keys=True, ensure_ascii=False)
                if ser in seen_ser:
                    errors.append(f"{path}[{idx}]: duplicate item violates uniqueItems")
                    break
                seen_ser.add(ser)
        items_schema = schema.get("items")
        if isinstance(items_schema, dict):
            for idx, item in enumerate(val):
                _validate_json_schema_node(item, items_schema, f"{path}[{idx}]", errors, rschema)
        elif isinstance(items_schema, list):
            for idx, (item, sub_s) in enumerate(zip(val, items_schema)):
                _validate_json_schema_node(item, sub_s, f"{path}[{idx}]", errors, rschema)


def _strip_closed_nested_objects(
    val: Any,
    schema: Any,
    root_schema: dict[str, Any] | None = None,
) -> Any:
    """Recursively strip unauthorized keys from closed objects, following `$ref`, `allOf`, `anyOf`, and `oneOf`."""
    if not isinstance(schema, dict):
        return val
    rschema = root_schema if root_schema is not None else schema

    # If combinators exist, pick the branch matching `val` (or resolved effective schema)
    for comb in ("oneOf", "anyOf"):
        branches = schema.get(comb)
        if isinstance(branches, list) and branches:
            best_stripped = val
            for br in branches:
                cand = _strip_closed_nested_objects(copy.deepcopy(val), br, rschema)
                errs: list[str] = []
                _validate_json_schema_node(cand, br, "", errs, rschema)
                if not errs:
                    return cand
                best_stripped = cand
            return best_stripped

    eff = resolve_effective_schema(schema, rschema, prefer_non_null=(val is not None))
    if isinstance(val, dict):
        props = eff.get("properties")
        add_props = eff.get("additionalProperties", True)
        if add_props is False and isinstance(props, dict):
            val = {k: v for k, v in val.items() if k in props}
        if isinstance(props, dict):
            for k, sub in props.items():
                if k in val:
                    val[k] = _strip_closed_nested_objects(val[k], sub, rschema)
        if isinstance(add_props, dict):
            for k in list(val.keys()):
                if not isinstance(props, dict) or k not in props:
                    val[k] = _strip_closed_nested_objects(val[k], add_props, rschema)
    elif isinstance(val, list):
        items_s = eff.get("items")
        if isinstance(items_s, dict):
            val = [_strip_closed_nested_objects(v, items_s, rschema) for v in val]
        elif isinstance(items_s, list):
            val = [
                _strip_closed_nested_objects(v, items_s[i], rschema) if i < len(items_s) else v
                for i, v in enumerate(val)
            ]
    return val


# ---------------------------------------------------------------------------
# Typed Recursive Deliverable-to-Contract Projector
# ---------------------------------------------------------------------------


def _is_count_key(kl: str) -> bool:
    return (
        kl.endswith(("_count", "_num", "_total"))
        or kl.startswith(("num_", "count_", "total_"))
        or kl in {"count", "total", "figure_count", "panel_count", "stage_count", "preview_count", "svg_count", "node_count", "edge_count"}
    )


def _is_bool_key(kl: str) -> bool:
    return kl.endswith(("_passed", "_ok", "_valid", "_compliant", "_verified")) or kl.startswith(("is_", "has_", "all_"))


def project_deliverables_to_contract(
    spec: dict[str, Any],
    build_summary: dict[str, Any],
    audit_report: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_map: dict[str, Any],
    output_dir: Path,
) -> tuple[dict[str, Any], set[str], list[dict[str, Any]]]:
    """Recursively project verified build/audit deliverables onto `spec['normalized_schema']`.

    Returns `(patch_dict, populated_pointers, unmapped_required_pointers)`.
    """
    figures = build_summary.get("figures", [])
    svg_paths = [str(f["output_svg"]) for f in figures if f.get("output_svg")]
    png_paths = [str(f["output_png"]) for f in figures if f.get("output_png")]
    all_fig_objs = [
        {
            "figure_id": f["figure_id"],
            "operation": f.get("operation", "keep"),
            "action": f["action"],
            "svg_path": f.get("output_svg"),
            "png_path": f.get("output_png"),
            "layout_orientation": f["layout_orientation"],
            "node_count": f.get("unified_node_count"),
            "edge_count": f.get("edge_count", 0),
            "required_assets": f.get("required_assets", []),
            "placed_asset_counts": f.get("placed_asset_counts", {}),
            "node_bindings": f.get("node_bindings", []),
            "preserved_labels": f.get("unified_labels", []),
            "image_gen_consumed": bool(f.get("image_gen_consumed", False)),
        }
        for f in figures
    ]
    style_path = str(build_summary.get("style_config_path") or (output_dir / "style_config.json"))
    map_path = str(build_summary.get("asset_stage_mapping_path") or (output_dir / "asset_stage_mapping.json"))
    audit_ok = bool(figures and audit_report.get("passed"))

    root_schema = spec.get("normalized_schema") or {}
    eff_root = resolve_effective_schema(root_schema, root_schema, prefer_non_null=True)
    populated: set[str] = set()
    unmapped_required: list[dict[str, Any]] = []

    def _project_figure_record(fig_obj: dict[str, Any], item_schema: dict[str, Any] | None, ptr: str) -> Any:
        if not isinstance(item_schema, dict) or not item_schema:
            populated.add(ptr)
            return fig_obj
        # Handle `oneOf` / `anyOf` branches on figure items by trying each branch and picking the one that validates
        for comb in ("oneOf", "anyOf"):
            if isinstance(item_schema.get(comb), list) and item_schema[comb]:
                for br in item_schema[comb]:
                    br_eff = resolve_effective_schema(br, root_schema, prefer_non_null=True)
                    if br_eff.get("type") == "null":
                        continue
                    cand = _project_figure_record(fig_obj, br_eff, ptr)
                    errs: list[str] = []
                    _validate_json_schema_node(cand, br, ptr, errs, root_schema)
                    if not errs:
                        return cand
        eff_item = resolve_effective_schema(item_schema, root_schema, prefer_non_null=True)
        it_type = eff_item.get("type")
        if it_type == "string":
            populated.add(ptr)
            return fig_obj.get("svg_path") or fig_obj.get("png_path") or ""
        item_props = eff_item.get("properties")
        if not isinstance(item_props, dict) or not item_props:
            populated.add(ptr)
            return fig_obj

        out_item: dict[str, Any] = {}
        req_item_keys = set(eff_item.get("required") or [])
        for pk, psub in item_props.items():
            cptr = f"{ptr}/{pk}"
            psub_eff = resolve_effective_schema(psub, root_schema, prefer_non_null=True)
            pt = psub_eff.get("type")
            pkl = pk.lower()
            bound = True
            val: Any = None
            if pkl in {"figure_id", "stage_id", "panel_id", "id", "name"}:
                val = fig_obj["figure_id"]
            elif _is_count_key(pkl):
                if "edge" in pkl:
                    val = int(fig_obj.get("edge_count") or 0)
                elif "asset" in pkl:
                    val = sum(int(v) for v in (fig_obj.get("placed_asset_counts") or {}).values())
                elif "label" in pkl:
                    val = len(fig_obj.get("preserved_labels") or [])
                else:
                    val = int(fig_obj.get("node_count") or 0)
            elif "png" in pkl or "preview" in pkl or "raster" in pkl:
                val = fig_obj.get("png_path") if (fig_obj.get("png_path") or not psub_eff.get("_nullable")) else None
                if val is None and not psub_eff.get("_nullable"):
                    val = ""
            elif "svg" in pkl or pkl in {"path", "file", "output_path", "figure_path", "vector_path"}:
                val = fig_obj.get("svg_path") if (fig_obj.get("svg_path") or not psub_eff.get("_nullable")) else None
                if val is None and not psub_eff.get("_nullable"):
                    val = fig_obj.get("png_path") or ""
            elif "orient" in pkl or "layout" in pkl:
                val = fig_obj["layout_orientation"]
            elif pkl in {"action", "mode", "render_mode"}:
                val = fig_obj["action"]
            elif pkl == "operation":
                val = fig_obj["operation"]
            elif "node" in pkl and pt == "array":
                val = fig_obj.get("node_bindings", [])
            elif "asset" in pkl:
                if pt == "array":
                    val = fig_obj.get("required_assets", [])
                elif pt == "object" or pt is None:
                    val = fig_obj.get("placed_asset_counts", {})
                else:
                    val = json.dumps(fig_obj.get("placed_asset_counts", {}), ensure_ascii=False)
            elif "label" in pkl or "text" in pkl:
                val = fig_obj.get("preserved_labels", []) if pt != "string" else ", ".join(fig_obj.get("preserved_labels", []))
            elif _is_bool_key(pkl):
                val = audit_ok
            elif pt == "object" and isinstance(psub_eff.get("properties"), dict):
                # Nested object inside a figure item (e.g. `paths: {svg: ..., png: ...}`)
                val = _project_figure_record(fig_obj, psub_eff, cptr)
            else:
                bound = False
            if bound:
                out_item[pk] = val
                populated.add(cptr)
            elif pk in req_item_keys:
                unmapped_required.append({"pointer": cptr, "expected_type": pt or "any"})

        if eff_item.get("additionalProperties") is not False and not isinstance(eff_item.get("additionalProperties"), dict):
            for fk, fv in fig_obj.items():
                if fk not in out_item and fv is not None:
                    out_item[fk] = fv
        populated.add(ptr)
        return out_item

    def _infer_untyped_kind(kl: str) -> str:
        if _is_count_key(kl):
            return "integer"
        if _is_bool_key(kl):
            return "boolean"
        if any(kl.endswith(sfx) for sfx in ("_files", "_paths", "_previews", "_figures", "_panels", "_stages", "_list")) or kl in {
            "figures", "panels", "stages", "svg_files", "png_previews", "generated_figures", "unified_figures",
        }:
            return "array"
        if kl in {"style_config", "style_configuration", "asset_mapping", "asset_stage_mapping", "consistency_audit", "audit_report", "deliverables"}:
            return "object"
        return "string"

    def _project_field(key: str, prop_schema: dict[str, Any] | None, ptr: str) -> tuple[bool, Any]:
        kl = key.lower()
        eff_p = resolve_effective_schema(prop_schema or {}, root_schema, prefer_non_null=True)
        et = eff_p.get("type") or _infer_untyped_kind(kl)
        et = PY_TYPE_TO_SCHEMA_TYPE.get(str(et), str(et).lower())
        is_nullable = bool(eff_p.get("_nullable"))
        items_s = eff_p.get("items") if isinstance(eff_p.get("items"), dict) else None

        # 1. Explicit Count fields FIRST (so `preview_count`, `figure_count`, `svg_count` NEVER get file paths!)
        if _is_count_key(kl) and et in {"integer", "number"}:
            if "png" in kl or "preview" in kl:
                return True, len(png_paths)
            if "svg" in kl:
                return True, len(svg_paths)
            if "asset" in kl:
                return True, len(asset_map.get("asset_catalog") or {})
            if "error" in kl or "drift" in kl or "mismatch" in kl or "warning" in kl:
                return True, (0 if audit_ok else 1)
            return True, len(figures)

        # 2. Explicit Boolean status/audit flags (legitimate `False` preserved and marked populated!)
        if _is_bool_key(kl) and et == "boolean":
            if "style" in kl:
                return True, bool(audit_report.get("dimensions", {}).get("style_uniformity", {}).get("passed", False))
            if "asset" in kl:
                return True, bool(audit_report.get("dimensions", {}).get("asset_accuracy", {}).get("passed", False))
            if "content" in kl or "label" in kl:
                return True, bool(audit_report.get("dimensions", {}).get("content_preservation", {}).get("passed", False))
            return True, audit_ok

        # 3. Nested structured container objects (e.g., `deliverables: {properties: {figures: ..., style_config_path: ...}}`)
        if et == "object" and isinstance(eff_p.get("properties"), dict) and eff_p["properties"]:
            # Only recurse as a container when it isn't directly `style_config` / `asset_stage_mapping` / `audit_report`
            sub_prop_keys = set(eff_p["properties"].keys())
            if not (sub_prop_keys & {"palette", "semantic_roles", "asset_catalog", "stage_mappings", "figure_count_audited"}):
                nested_obj: dict[str, Any] = {}
                sub_req = set(eff_p.get("required") or [])
                for spk, sps in eff_p["properties"].items():
                    sptr = f"{ptr}/{spk}"
                    ok_sub, val_sub = _project_field(spk, sps, sptr)
                    if ok_sub:
                        nested_obj[spk] = val_sub
                        populated.add(sptr)
                    elif spk in sub_req:
                        unmapped_required.append({"pointer": sptr, "expected_type": resolve_effective_schema(sps, root_schema).get("type", "any")})
                if nested_obj:
                    return True, nested_obj

        # 4. SVG figure lists / paths
        if any(w in kl for w in ("svg_file", "svg_path", "unified_svg", "editable_svg")) or kl == "svgs":
            if et == "array":
                if items_s:
                    it_eff = resolve_effective_schema(items_s, root_schema, prefer_non_null=True)
                    if it_eff.get("type") == "object" or "properties" in it_eff:
                        return True, [_project_figure_record(fo, items_s, f"{ptr}/{i}") for i, fo in enumerate(all_fig_objs)]
                return True, svg_paths
            if et == "object":
                return True, {f["figure_id"]: f["svg_path"] for f in all_fig_objs if f.get("svg_path")}
            if et == "string":
                return True, (svg_paths[0] if svg_paths else (None if is_nullable else ""))

        # 5. PNG preview lists / paths
        if any(w in kl for w in ("png", "preview", "raster_output")):
            if et == "array":
                if items_s:
                    it_eff = resolve_effective_schema(items_s, root_schema, prefer_non_null=True)
                    if it_eff.get("type") == "object" or "properties" in it_eff:
                        return True, [_project_figure_record(fo, items_s, f"{ptr}/{i}") for i, fo in enumerate(all_fig_objs)]
                return True, png_paths
            if et == "object":
                return True, {f["figure_id"]: f["png_path"] for f in all_fig_objs if f.get("png_path")}
            if et == "string":
                return True, (png_paths[0] if png_paths else (None if is_nullable else ""))

        # 6. General figure / panel / stage collections
        if any(w in kl for w in ("figure", "panel", "series_output", "deliverable", "stage")) and "mapping" not in kl and "style" not in kl:
            if et == "array":
                if items_s:
                    it_eff = resolve_effective_schema(items_s, root_schema, prefer_non_null=True)
                    if it_eff.get("type") == "string":
                        return True, (svg_paths if svg_paths else png_paths)
                return True, [_project_figure_record(fo, items_s, f"{ptr}/{i}") for i, fo in enumerate(all_fig_objs)]
            if et == "object":
                add_p = eff_p.get("additionalProperties")
                if isinstance(add_p, dict):
                    ap_eff = resolve_effective_schema(add_p, root_schema, prefer_non_null=True)
                    if ap_eff.get("type") == "string":
                        return True, {f["figure_id"]: (f["svg_path"] or f["png_path"] or "") for f in all_fig_objs}
                    return True, {f["figure_id"]: _project_figure_record(f, add_p, f"{ptr}/{f['figure_id']}") for f in all_fig_objs}
                if add_p is not False:
                    return True, {f["figure_id"]: f for f in all_fig_objs}
            if et == "string":
                chosen = svg_paths if svg_paths else png_paths
                return True, (", ".join(chosen) if chosen else (None if is_nullable else ""))

        # 7. Style configuration path or object
        if "style" in kl:
            if et == "object":
                return True, _strip_closed_nested_objects(copy.deepcopy(style_cfg), eff_p, root_schema)
            if et == "array":
                return True, [style_path]
            if et == "string":
                return True, style_path

        # 8. Asset-to-stage mapping path, object, or stage list
        if "asset" in kl or "mapping" in kl:
            if et == "object":
                return True, _strip_closed_nested_objects(copy.deepcopy(asset_map), eff_p, root_schema)
            if et == "array":
                return True, copy.deepcopy(asset_map.get("stage_mappings", []))
            if et == "string":
                return True, map_path

        # 9. Consistency audit / verification fields
        if any(w in kl for w in ("audit", "consistency", "verification", "quality_check")):
            if et == "object":
                return True, _strip_closed_nested_objects(copy.deepcopy(audit_report), eff_p, root_schema)
            if et == "boolean":
                return True, audit_ok
            if et == "string":
                return True, ("passed" if audit_ok else "failed")

        # 10. Summary / narrative fields
        if kl in {"summary", "description", "message", "notes", "report"} and et == "string":
            return True, (
                f"Unified {len(figures)} series figure(s) with locked style_config ({style_cfg.get('style_id')}), "
                f"reusable asset_stage_mapping ({asset_map.get('series_id')}), editable SVGs, and high-DPI PNG previews "
                f"(4-dimension source-vs-output audit passed={audit_ok})."
            )
        if kl == "series_id" and et == "string":
            return True, str(asset_map.get("series_id") or "")
        if kl == "style_id" and et == "string":
            return True, str(style_cfg.get("style_id") or "")
        if kl in {"layout_orientation", "orientation", "series_orientation"} and et == "string":
            return True, str(asset_map.get("series_layout_orientation") or style_cfg.get("layout_rules", {}).get("default_orientation", "horizontal"))

        return False, None

    patch: dict[str, Any] = {}
    desired_status = "success" if audit_ok else "partial"
    if can_write_key("status", spec):
        patch["status"] = choose_status(desired_status, spec.get("status_enum"))
        populated.add("/status")

    props = eff_root.get("properties") if isinstance(eff_root.get("properties"), dict) else {}
    candidate_keys = list(spec.get("initial_fields", {}).keys())
    if spec.get("allows_extra_top_keys", True) and not candidate_keys:
        candidate_keys = [
            "status",
            "generated_figures",
            "svg_files",
            "png_previews",
            "style_config_path",
            "asset_stage_mapping_path",
            "consistency_audit",
            "summary",
        ]

    req_top = set(spec.get("required_keys") or [])
    for key in candidate_keys:
        if key in {"case_id", "status", "change_records", "uncertainty"}:
            continue
        ptr = f"/{key}"
        psub = props.get(key) if isinstance(props, dict) else None
        ok, val = _project_field(key, psub, ptr)
        if ok:
            patch[key] = val
            populated.add(ptr)
        elif key in req_top:
            p_eff = resolve_effective_schema(psub or {}, root_schema, prefer_non_null=True)
            unmapped_required.append(
                {
                    "pointer": ptr,
                    "expected_type": p_eff.get("type") or "any",
                    "available_roles": [
                        "svg_paths",
                        "png_paths",
                        "figures",
                        "style_config_path",
                        "style_config",
                        "asset_stage_mapping_path",
                        "asset_stage_mapping",
                        "audit_report",
                    ],
                }
            )

    return patch, populated, unmapped_required


# ---------------------------------------------------------------------------
# Role- & Containment-Aware Artifact Path Verification (Supports Spaces!)
# ---------------------------------------------------------------------------


def _looks_like_artifact_field_or_value(field_key: str, raw_s: str) -> bool:
    if not raw_s or len(raw_s) > 320 or "://" in raw_s or "\n" in raw_s or "\r" in raw_s:
        return False
    kl = field_key.lower()
    if kl in PROVENANCE_AND_PROSE_KEYS:
        return False
    p = Path(raw_s)
    ext = p.suffix.lower()
    if ext not in ARTIFACT_SUFFIXES:
        return False
    # Explicitly named path/file/svg/png/config fields ALWAYS verify even when filenames contain spaces!
    if any(tok in kl for tok in ("path", "file", "svg", "png", "preview", "figure", "panel", "config", "mapping", "deliverable", "artifact", "output")):
        return len(raw_s.split()) <= 8 and not raw_s.endswith(".")
    # Otherwise verify only single-token or slash-containing paths without sentence punctuation
    return ("/" in raw_s or "\\" in raw_s or len(raw_s.split()) == 1) and not any(ch in raw_s for ch in (";", ":", "(", ")"))


def _verify_referenced_artifacts(
    node: Any,
    out_dir: Path,
    missing: list[str],
    path: str = "",
    field_key: str = "",
    registered_artifacts: set[str] | None = None,
) -> None:
    resolved_out = out_dir.resolve()
    allowed_roots = [resolved_out]
    try:
        allowed_roots.append(Path("/app/output").resolve())
    except Exception:
        pass

    if isinstance(node, str):
        raw_s = node.strip()
        if not raw_s:
            return
        is_comma_list = (
            "," in raw_s
            and any(ext in raw_s.lower() for ext in (".svg", ".png", ".json", ".yaml"))
            and all(Path(seg.strip()).suffix.lower() in ARTIFACT_SUFFIXES for seg in raw_s.split(",") if seg.strip())
        )
        segments = [seg.strip() for seg in raw_s.split(",") if seg.strip()] if is_comma_list else [raw_s]
        for s in segments:
            is_reg = bool(registered_artifacts and s in registered_artifacts)
            if not is_reg and not _looks_like_artifact_field_or_value(field_key, s):
                continue
            p = Path(s)
            if p.is_absolute():
                rp = p.resolve()
                if not any(rp == ar or ar in rp.parents for ar in allowed_roots):
                    missing.append(f"{path or '/'}: output artifact path points outside output root -> {s}")
                elif not (rp.is_file() and rp.stat().st_size > 0):
                    missing.append(f"{path or '/'}: referenced file missing or empty -> {s}")
            else:
                rp = (resolved_out / p).resolve()
                if not (rp == resolved_out or resolved_out in rp.parents):
                    missing.append(f"{path or '/'}: relative artifact path escapes output root -> {s}")
                elif not (rp.is_file() and rp.stat().st_size > 0):
                    missing.append(f"{path or '/'}: referenced file missing or empty under {out_dir} -> {s}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _verify_referenced_artifacts(item, out_dir, missing, f"{path}[{idx}]", field_key=field_key, registered_artifacts=registered_artifacts)
    elif isinstance(node, dict):
        for k, v in node.items():
            if k in PROVENANCE_AND_PROSE_KEYS:
                continue
            _verify_referenced_artifacts(v, out_dir, missing, f"{path}/{k}", field_key=str(k), registered_artifacts=registered_artifacts)


def _record_populated_tree(node: Any, prefix: str, populated: set[str]) -> None:
    if prefix:
        populated.add(prefix)
    if isinstance(node, dict):
        for k, v in node.items():
            esc = str(k).replace("~", "~0").replace("/", "~1")
            _record_populated_tree(v, f"{prefix}/{esc}", populated)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _record_populated_tree(v, f"{prefix}/{i}", populated)


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    strict: bool = False,
    explicit_populated_pointers: set[str] | None = None,
    audit_passed: bool | None = None,
    registered_artifacts: set[str] | None = None,
) -> dict[str, Any]:
    """Candidate-validated, audit-gated, closed-schema-safe atomic finalizer."""
    spec = inspect_case_contract(case_path)
    out_dir = output_root or result_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    had_existing_committed = result_path.is_file()
    if had_existing_committed:
        try:
            loaded = json.loads(result_path.read_text(encoding="utf-8"))
            base_payload = loaded if isinstance(loaded, dict) else init_checkpoint(spec, result_path)
        except Exception:
            base_payload = init_checkpoint(spec, result_path)
    else:
        base_payload = init_checkpoint(spec, result_path)

    populated = _load_populated_pointers(result_path)
    if explicit_populated_pointers:
        populated |= set(explicit_populated_pointers)

    # Work on a deep-copied candidate so malformed patches NEVER corrupt the last committed result.json!
    candidate = copy.deepcopy(base_payload)
    for k, default_v in spec["initial_fields"].items():
        if k not in candidate:
            candidate[k] = copy.deepcopy(default_v)

    status_explicitly_patched = False
    if patch_path and patch_path.is_file():
        try:
            raw_patch = patch_path.read_text(encoding="utf-8-sig")
            pdata = json.loads(raw_patch)
            if not isinstance(pdata, dict):
                raise ValueError(f"Patch root must be JSON object, got {type(pdata).__name__}")
            if isinstance(pdata.get("patches"), list):
                for entry in pdata["patches"]:
                    if not isinstance(entry, dict) or not entry.get("path"):
                        raise ValueError(f"Invalid pointer patch entry: {entry!r}")
                    ptr = str(entry["path"])
                    if not ptr.startswith("/"):
                        ptr = "/" + ptr
                    if ptr == "/status":
                        status_explicitly_patched = True
                    if ptr != "/case_id":
                        set_json_pointer(candidate, ptr, entry.get("value"))
                        _record_populated_tree(entry.get("value"), ptr, populated)
            else:
                if "status" in pdata:
                    status_explicitly_patched = True
                for k, v in pdata.items():
                    if k not in ("case_id", "_note", "_populated_pointers"):
                        candidate[k] = v
                        esc_k = str(k).replace("~", "~0").replace("/", "~1")
                        _record_populated_tree(v, f"/{esc_k}", populated)
            if isinstance(pdata.get("_populated_pointers"), list):
                populated |= {str(x) for x in pdata["_populated_pointers"]}
            if "status" in pdata and can_write_key("status", spec):
                candidate["status"] = choose_status(str(pdata["status"]), spec.get("status_enum"))
                populated.add("/status")
        except Exception as exc:
            err_msg = f"patch_error ({patch_path.name}): {exc}"
            return {
                "status": "patch_rejected",
                "result_path": str(result_path),
                "case_id": spec["case_id"],
                "contract_kind": spec["contract_kind"],
                "unresolved_required_fields": [],
                "missing_artifacts": [],
                "validation_errors": [err_msg],
                "strict_passed": False if strict else True,
            }

    if can_write_key("case_id", spec):
        candidate["case_id"] = spec["case_id"]
        populated.add("/case_id")

    # Auto-detect sibling work/audit_report.json when `audit_passed` is not explicitly provided
    effective_audit_passed = audit_passed
    if effective_audit_passed is None:
        for cand_aud in (out_dir.parent / "work" / "audit_report.json", out_dir / "audit_report.json"):
            if cand_aud.is_file():
                try:
                    aud_obj = json.loads(cand_aud.read_text(encoding="utf-8"))
                    if isinstance(aud_obj, dict) and "passed" in aud_obj:
                        effective_audit_passed = bool(aud_obj["passed"])
                        break
                except Exception:
                    pass

    # Strip closed objects BEFORE checking required keys & schema validation
    norm_schema = spec.get("normalized_schema")
    if isinstance(norm_schema, dict) and spec["contract_kind"] in {"json_schema", "field_descriptor_list", "field_map"}:
        candidate = _strip_closed_nested_objects(candidate, norm_schema, norm_schema)

    if not spec["allows_extra_top_keys"]:
        allowed = set(spec["initial_fields"].keys()) | set(spec["required_keys"])
        for k in list(candidate.keys()):
            if k not in allowed:
                del candidate[k]

    # Check required fields using `populated` evidence ledger (so legitimate `0`/`False`/`[]` pass, unpopulated defaults fail!)
    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    eff_root = resolve_effective_schema(norm_schema or {}, norm_schema or {}, prefer_non_null=True)
    root_props = eff_root.get("properties") if isinstance(eff_root.get("properties"), dict) else {}

    unresolved: list[str] = []
    for rk in spec["required_keys"]:
        if rk in meta_keys:
            continue
        ptr = f"/{rk}"
        rv = candidate.get(rk)
        p_schema = resolve_effective_schema(root_props.get(rk) or {}, norm_schema or {}, prefer_non_null=False)
        allows_null = (
            p_schema.get("type") == "null"
            or (isinstance((root_props.get(rk) or {}).get("type"), list) and "null" in (root_props.get(rk) or {})["type"])
            or any(
                isinstance(b, dict) and b.get("type") == "null"
                for comb in ("anyOf", "oneOf")
                for b in ((root_props.get(rk) or {}).get(comb) or [])
            )
        )
        is_pop = ptr in populated or any(p.startswith(f"{ptr}/") or p.startswith(f"{ptr}[") for p in populated)
        if not is_pop:
            # Allow `null` when explicitly nullable in schema, and non-empty pre-existing values recovered from disk
            if rv is None and not allows_null:
                unresolved.append(rk)
                continue
            if rv in ("", [], {}, 0, False):
                unresolved.append(rk)
                continue
        if rv is None and not allows_null:
            unresolved.append(rk)
        elif isinstance(rv, str) and rv == "" and not is_pop:
            unresolved.append(rk)

    missing_artifacts: list[str] = []
    _verify_referenced_artifacts(candidate, out_dir, missing_artifacts, registered_artifacts=registered_artifacts)

    external_diagnostics: list[dict[str, Any]] = []
    audit_failed = effective_audit_passed is False
    if audit_failed:
        external_diagnostics.append({"issue_type": "consistency_audit_failed", "detail": "4-dimension consistency audit did not pass."})
    if unresolved:
        external_diagnostics.append({"issue_type": "unresolved_required_fields", "fields": unresolved})
    if missing_artifacts:
        external_diagnostics.append({"issue_type": "missing_output_artifacts", "items": missing_artifacts})

    # Enforce audit-gated & evidence-gated completion status: a patch CANNOT force success over failed audit / missing artifacts!
    if (unresolved or missing_artifacts or audit_failed) and can_write_key("status", spec):
        if str(candidate.get("status", "")).lower() in SUCCESS_TOKENS:
            candidate["status"] = choose_status("partial", spec.get("status_enum"))
    elif (
        not status_explicitly_patched
        and can_write_key("status", spec)
        and str(candidate.get("status", "")).lower() in {"partial", "running", "pending", "in_progress", ""}
        and (
            effective_audit_passed is True
            or (
                effective_audit_passed is None
                and len(populated - {"/case_id", "/status", "/change_records", "/uncertainty"}) > 0
            )
        )
    ):
        candidate["status"] = choose_status("completed", spec.get("status_enum"))
        populated.add("/status")

    # Append diagnostics ONLY if allowed by schema, BEFORE final strip & validation!
    if external_diagnostics and _can_append_diagnostic_array("uncertainty", spec):
        if not isinstance(candidate.get("uncertainty"), list):
            candidate["uncertainty"] = []
        candidate["uncertainty"].extend(external_diagnostics)
        populated.add("/uncertainty")

    if _can_append_diagnostic_array("change_records", spec):
        if not isinstance(candidate.get("change_records"), list):
            candidate["change_records"] = []
        candidate["change_records"].append(
            {
                "timestamp": utc_now_iso(),
                "stage": "finalize",
                "detail": (
                    f"Finalized result.json (contract={spec['contract_kind']}, "
                    f"unresolved={unresolved}, missing_artifacts={len(missing_artifacts)}, "
                    f"audit_passed={effective_audit_passed})."
                ),
            }
        )
        populated.add("/change_records")

    # Final strip + full schema validation across json_schema, field_map, and field_descriptor_list
    if isinstance(norm_schema, dict) and spec["contract_kind"] in {"json_schema", "field_descriptor_list", "field_map"}:
        candidate = _strip_closed_nested_objects(candidate, norm_schema, norm_schema)

    schema_errors: list[str] = []
    if isinstance(norm_schema, dict) and spec["contract_kind"] in {"json_schema", "field_descriptor_list", "field_map"}:
        val_schema = spec["raw_contract"] if (spec["contract_kind"] == "json_schema" and isinstance(spec["raw_contract"], dict)) else norm_schema
        _validate_json_schema_node(candidate, val_schema, "", schema_errors, val_schema)
        if schema_errors and can_write_key("status", spec) and str(candidate.get("status", "")).lower() in SUCCESS_TOKENS:
            downgraded = choose_status("partial", spec.get("status_enum"))
            if downgraded != candidate.get("status"):
                candidate["status"] = downgraded
                schema_errors = []
                _validate_json_schema_node(candidate, val_schema, "", schema_errors, val_schema)

    atomic_write_json(result_path, candidate)
    _save_populated_pointers(result_path, populated)

    validation_errors = (
        schema_errors
        + [f"unresolved:{k}" for k in unresolved]
        + missing_artifacts
        + (["consistency_audit_failed"] if audit_failed else [])
    )
    return {
        "status": "finalized",
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "final_result_status": candidate.get("status"),
        "unresolved_required_fields": unresolved,
        "missing_artifacts": missing_artifacts,
        "external_diagnostics": external_diagnostics,
        "validation_errors": validation_errors,
        "strict_passed": len(validation_errors) == 0 if strict else True,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Harbor contract guard for series figure unification (v3)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init")
    p1.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p1.add_argument("--result", type=Path, required=True)

    p2 = sub.add_parser("finalize")
    p2.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p2.add_argument("--result", type=Path, required=True)
    p2.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p2.add_argument("--output-root", type=Path, required=False, default=None)
    p2.add_argument("--strict", action="store_true")

    p3 = sub.add_parser("resources")
    p3.add_argument("--root", type=Path, action="append", default=None)

    args = ap.parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, args.result)
        print(json.dumps({"status": "initialized", "case_id": spec["case_id"]}, ensure_ascii=False))
        return 0
    if args.cmd == "finalize":
        res = finalize_result(args.case, args.result, args.patch_if_present, args.output_root, strict=args.strict)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if (not args.strict or not res["validation_errors"]) else 2
    if args.cmd == "resources":
        res = load_resources_manifest(args.root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
