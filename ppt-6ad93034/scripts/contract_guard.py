#!/usr/bin/env python3
"""Harbor Runtime Contract Guard, Frozen Case Context Resolver & Direct Schema Projector (v4.0).

Key v4.0 upgrades (closing Codex v3 P0.2 audit findings):
1. Authoritative Role & Constraint Resolution:
   - Includes exact `starting_deck_pptx` in `STARTING_KEYS`, detects conflicting role declarations,
     isolates `task.md` filename role disambiguation to clause boundaries and nearest filename,
     and only enables `rebind_template_required` when both roles are explicitly established.
   - Extracts fallback `slide_count`, `duration_minutes`, `audience`, and `language` from `task.md`.
   - Surfaces `case_file_present`, `case_parse_error`, and top-level `tools` immediately in `context.json`.
   - Parses `resources.yaml` tool commands with `shlex.split` so quoted paths and flags survive intact.
2. Standards-Conforming Recursive JSON Schema Validator:
   - Supports boolean schemas (`true`/`false`), root `$ref` and combinator-only contracts (`allOf`/`anyOf`/`oneOf`/`not`),
     explicit failure on unresolved or external `$ref`, strict `oneOf` exclusivity (`valid_cnt == 1`),
     type-strict JSON equality (`True` never matches `1` in `enum`/`const`/`uniqueItems`), and implicit object/array keywords.
3. Single-Pass Path-Aware Canonical Projection & Blocker-Derived Status:
   - Automatically loads persisted `run_manifest.json` on standalone `finalize`.
   - Projects canonical values directly into declared schema paths once (supporting closed artifact objects,
     slide item aliases like `headline`/`points`/`notes`, and authoritative `0`/`False`/`[]` tracking via JSON Pointers)
     without stale-field retention across retries or unbounded `change_records` growth.
   - Derives `status` strictly from active revision blockers + unresolved required JSON Pointers.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

_UNRESOLVED_REF = object()

JSON_SCHEMA_KEYWORDS = {
    "$schema",
    "$id",
    "$ref",
    "$defs",
    "definitions",
    "type",
    "properties",
    "additionalProperties",
    "required",
    "allOf",
    "anyOf",
    "oneOf",
    "not",
    "enum",
    "const",
    "items",
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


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


def _split_command_string(cmd_str: str) -> list[str]:
    cleaned = cmd_str.strip()
    if not cleaned:
        return []
    try:
        parts = shlex.split(cleaned, posix=(os.name != "nt"))
        if os.name == "nt":
            parts = [p.strip('"').strip("'") for p in parts]
        return [p for p in parts if p]
    except ValueError:
        return cleaned.split()


def load_resources_manifest(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Locate and parse environment/resources.yaml, preserving quoted tool commands and arguments."""
    roots = list(search_roots or []) + [
        Path("environment"),
        Path("/app/environment"),
        Path("/environment"),
        Path("/input/environment"),
        Path("/input"),
    ]
    tools: dict[str, str] = {}
    tool_argvs: dict[str, list[str]] = {}
    for bin_name in ("soffice", "libreoffice", "pdftoppm", "pdftotext", "tesseract", "fc-list", "xelatex"):
        found = shutil.which(bin_name)
        if found:
            tools[bin_name] = found
            tool_argvs[bin_name] = [found]

    manifest_info: dict[str, Any] = {
        "present": False,
        "resolved_paths": {},
        "declared_tools": {},
        "declared_tool_commands": {},
        "tools": tools,
        "tool_commands": tool_argvs,
    }

    def _register_declared_cmd(name: str, raw_cmd: str, extra_args: list[str], base_dir: Path) -> None:
        argv = _split_command_string(raw_cmd)
        if not argv:
            return
        exe_tok = argv[0]
        cand_rel = (base_dir / exe_tok).resolve() if not Path(exe_tok).is_absolute() else Path(exe_tok)
        if Path(exe_tok).is_file():
            resolved_exe = str(Path(exe_tok).resolve())
        elif cand_rel.is_file():
            resolved_exe = str(cand_rel)
        else:
            resolved_exe = shutil.which(exe_tok) or exe_tok
        full_argv = [resolved_exe] + argv[1:] + [str(a) for a in extra_args]
        manifest_info["declared_tools"][name] = resolved_exe if len(full_argv) == 1 else shlex.join(full_argv)
        manifest_info["declared_tool_commands"][name] = full_argv

    def _ingest_entry(name: str, entry: Any, base_dir: Path) -> None:
        if isinstance(entry, str):
            p = Path(entry.strip().strip('"').strip("'"))
            full = p if p.is_absolute() else (base_dir / p)
            if full.exists() and not full.is_dir():
                if os.access(full, os.X_OK) and full.suffix.lower() in {"", ".sh", ".exe", ".cmd", ".bat"}:
                    _register_declared_cmd(name, str(full.resolve()), [], base_dir)
                else:
                    manifest_info["resolved_paths"][name] = str(full.resolve())
            else:
                _register_declared_cmd(name, entry, [], base_dir)
            return
        if not isinstance(entry, dict):
            return
        extra_args = entry.get("args") if isinstance(entry.get("args"), list) else []
        for cmd_key in ("executable", "binary", "bin", "command", "cmd"):
            val = entry.get(cmd_key)
            if isinstance(val, list) and val:
                _register_declared_cmd(name, str(val[0]), [str(x) for x in val[1:]] + list(extra_args), base_dir)
                break
            if isinstance(val, str) and val.strip():
                _register_declared_cmd(name, val, list(extra_args), base_dir)
                break
        if entry.get("path"):
            p = Path(str(entry["path"]))
            full = p if p.is_absolute() else (base_dir / p)
            resolved_str = str(full.resolve()) if full.exists() else str(full)
            if str(entry.get("kind", "")).lower() == "tool" or (
                full.is_file() and os.access(full, os.X_OK) and full.suffix.lower() in {"", ".sh", ".exe", ".cmd", ".bat"}
            ):
                _register_declared_cmd(name, resolved_str, list(extra_args), base_dir)
            else:
                manifest_info["resolved_paths"][name] = resolved_str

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
            base_dir = cand.parent
            if isinstance(data, dict):
                for section_key in ("resources", "tools", "files", "datasets", "artifacts"):
                    sec = data.get(section_key)
                    if isinstance(sec, list):
                        for item in sec:
                            if isinstance(item, dict) and item.get("name"):
                                _ingest_entry(str(item["name"]), item, base_dir)
                    elif isinstance(sec, dict):
                        for k, v in sec.items():
                            _ingest_entry(str(k), v, base_dir)
            manifest_info["present"] = True
            manifest_info["manifest_path"] = str(cand)
            manifest_info["data"] = data
            break

    dt_map = manifest_info["declared_tools"]
    dt_cmds = manifest_info["declared_tool_commands"]
    for alias, fallbacks in (
        ("office-renderer", ("soffice", "libreoffice")),
        ("pdf-render-tool", ("pdftoppm",)),
        ("pdf-text-tool", ("pdftotext",)),
        ("ocr-tool", ("tesseract",)),
    ):
        if alias in dt_map:
            tools[alias] = dt_map[alias]
            tool_argvs[alias] = dt_cmds.get(alias, _split_command_string(dt_map[alias]))
        else:
            for fb in fallbacks:
                if fb in tools:
                    tools[alias] = tools[fb]
                    tool_argvs[alias] = tool_argvs[fb]
                    break

    return manifest_info


def _resolve_candidate_path(raw_val: str, search_dirs: list[Path]) -> str | None:
    if not raw_val or not isinstance(raw_val, str):
        return None
    cleaned = raw_val.strip().strip("`'\"")
    if not cleaned or cleaned.startswith(("http://", "https://", "wenyon://")):
        return None
    p = Path(cleaned)
    if p.is_absolute() and p.is_file():
        return str(p.resolve())
    for d in search_dirs:
        cand = d / p
        if cand.is_file():
            return str(cand.resolve())
        cand_name = d / p.name
        if cand_name.is_file():
            return str(cand_name.resolve())
    return None


def _extract_task_fallback_constraints(task_md: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "slide_count": None,
        "duration_minutes": None,
        "audience": None,
        "language": None,
    }
    if not task_md:
        return out

    # Slide count patterns
    sl_patterns = [
        r"(?:共|固定(?:为)?|恰好|限制为|控制在|压缩(?:至|为)|扩充(?:至|为)|调整为|exact(?:ly)?|target(?:ing)?|fixed\s+at|limit(?:ed)?\s+to|into|produce|build|create)\s*(\d{1,2})\s*[-]?\s*(?:页|张(?:幻灯片)?|slides?\b)",
        r"(?:slide[_\s-]*count|页数|幻灯片数(?:量)?)\s*[:：=]\s*(\d{1,2})\b",
        r"\b(\d{1,2})[- ]slide\s+(?:deck|talk|presentation)\b",
    ]
    for pat in sl_patterns:
        m = re.search(pat, task_md, re.IGNORECASE)
        if m and int(m.group(1)) > 0:
            out["slide_count"] = int(m.group(1))
            break

    # Duration patterns
    dur_patterns = [
        r"(?:时长|时间|汇报时间|演讲时长|限时|duration|time[_\s-]*budget|talk\s+length)\s*[:：=约为]?\s*(\d{1,3}(?:\.\d+)?)\s*(?:分钟|min(?:ute)?s?\b)",
        r"\b(\d{1,3}(?:\.\d+)?)\s*[-]?\s*(?:分钟|min(?:ute)?s?)\s*(?:的)?(?:汇报|演讲|答辩|报告|组会|talk|presentation|defense|review)\b",
        r"(\d{1,3}(?:\.\d+)?)\s*(?:分钟|min(?:ute)?s?\b)",
    ]
    for pat in dur_patterns:
        m = re.search(pat, task_md, re.IGNORECASE)
        if m and float(m.group(1)) > 0:
            out["duration_minutes"] = float(m.group(1))
            break

    # Audience patterns
    aud_explicit = re.search(r"(?:受众|听众|面向|场景|audience|target[_\s-]*audience|occasion)\s*[:：=]\s*([^\n。；;，,]{2,40})", task_md, re.IGNORECASE)
    if aud_explicit:
        out["audience"] = aud_explicit.group(1).strip()
    else:
        aud_rules = [
            (r"(?:基金评审|项目评审|grant\s+review|funding\s+panel)", "grant_review"),
            (r"(?:学位论文答辩|毕业答辩|博士答辩|硕士答辩|thesis\s+defense|dissertation\s+defense)", "thesis_defense"),
            (r"(?:课题组组会|组会汇报|实验室组会|group\s+meeting|lab\s+meeting)", "lab_group_meeting"),
            (r"(?:学术会议|国际会议|口头报告|conference\s+talk|oral\s+presentation)", "conference_talk"),
            (r"(?:跨学科讲座|学术讲座|seminar|colloquium|keynote)", "academic_seminar"),
        ]
        for pat, label in aud_rules:
            if re.search(pat, task_md, re.IGNORECASE):
                out["audience"] = label
                break

    # Language patterns
    lang_explicit = re.search(r"(?:语言|输出语言|language|output[_\s-]*language)\s*[:：=]\s*([^\n。；;，,]{2,24})", task_md, re.IGNORECASE)
    if lang_explicit:
        lv = lang_explicit.group(1).strip().lower()
        if any(k in lv for k in ("双语", "bilingual")):
            out["language"] = "bilingual"
        elif any(k in lv for k in ("英", "en", "english")):
            out["language"] = "en"
        elif any(k in lv for k in ("中", "zh", "chinese")):
            out["language"] = "zh"
    else:
        if re.search(r"(?:改写为英文|切换为英文|全英文|用英文|in\s+english|switch\s+to\s+english|english\s+slides)", task_md, re.IGNORECASE):
            out["language"] = "en"
        elif re.search(r"(?:改写为中文|切换为中文|全中文|用中文|in\s+chinese|switch\s+to\s+chinese|中文演示稿|中文汇报)", task_md, re.IGNORECASE):
            out["language"] = "zh"

    return out


def _disambiguate_pptx_roles_from_task_md(
    task_md: str,
    pptx_files: list[str],
    existing_tpl: str | None,
    existing_start: str | None,
) -> tuple[str | None, str | None, dict[str, str], list[str]]:
    """Clause-bounded, nearest-keyword disambiguation of `.pptx` roles inside `task.md`."""
    tpl = existing_tpl
    start = existing_start
    sources: dict[str, str] = {}
    conflicts: list[str] = []
    if not task_md or not pptx_files:
        return tpl, start, sources, conflicts

    tpl_cue_re = re.compile(r"(?:模板|母版|样式模板|template|master|theme)", re.IGNORECASE)
    start_cue_re = re.compile(
        r"(?:初稿|原稿|已有|现有|原演示稿|现有演示稿|待修改|修改|改写|starting|existing|initial|draft|base\s+deck|deck\s+to\s+edit)",
        re.IGNORECASE,
    )

    name_to_path = {Path(pp).name.lower(): pp for pp in pptx_files}
    clauses = re.split(r"[\r\n。！？；;]+|(?<!\w\.\w.)(?<![A-Z][a-z]\.)(?<=\.)\s+", task_md)

    for clause in clauses:
        cl = clause.strip()
        if not cl:
            continue
        mentions: list[tuple[int, int, str]] = []
        for lname, full_pp in name_to_path.items():
            for m in re.finditer(re.escape(lname), cl, re.IGNORECASE):
                mentions.append((m.start(), m.end(), full_pp))
        if not mentions:
            continue
        mentions.sort(key=lambda x: x[0])

        # Partition each mention's local sub-span around midpoint to neighboring filename mentions
        for idx, (ms, me, full_pp) in enumerate(mentions):
            left_bound = (mentions[idx - 1][1] + ms) // 2 if idx > 0 else max(0, ms - 60)
            right_bound = (me + mentions[idx + 1][0]) // 2 if idx + 1 < len(mentions) else min(len(cl), me + 60)
            local_seg = cl[left_bound:right_bound]
            has_tpl = bool(tpl_cue_re.search(local_seg))
            has_start = bool(start_cue_re.search(local_seg))
            if has_tpl and not has_start:
                if tpl is None and full_pp != start:
                    tpl = full_pp
                    sources["template_pptx"] = "task.md_clause"
                elif tpl is not None and tpl != full_pp:
                    conflicts.append(f"Conflicting template_pptx mention in task.md: {Path(tpl).name} vs {Path(full_pp).name}")
            elif has_start and not has_tpl:
                if start is None and full_pp != tpl:
                    start = full_pp
                    sources["starting_deck_pptx"] = "task.md_clause"
                elif start is not None and start != full_pp:
                    conflicts.append(f"Conflicting starting_deck_pptx mention in task.md: {Path(start).name} vs {Path(full_pp).name}")

    return tpl, start, sources, conflicts


def resolve_frozen_case_context(
    case_data: dict[str, Any],
    task_md: str,
    case_path: Path | None,
    resources_info: dict[str, Any],
) -> dict[str, Any]:
    """Resolve PPTX roles, source files, and frozen constraints with explicit conflict & ambiguity tracking."""
    search_dirs: list[Path] = []
    if case_path and case_path.is_file():
        search_dirs.append(case_path.parent)
    for extra in (Path("/input"), Path("/app/input"), Path(".")):
        if extra.is_dir() and extra not in search_dirs:
            search_dirs.append(extra)

    all_files: list[Path] = []
    seen_files: set[str] = set()
    scan_roots = search_dirs[:1] if (case_path and case_path.is_file()) else ([Path("/input")] if Path("/input").is_dir() else [])
    for root in scan_roots:
        for item in sorted(root.rglob("*")):
            if not item.is_file() or item.name in {"case.json", "resources.yaml"}:
                continue
            rp = str(item.resolve())
            if rp not in seen_files:
                seen_files.add(rp)
                all_files.append(item)
    for m_path in resources_info.get("resolved_paths", {}).values():
        mp = Path(m_path)
        if mp.is_file() and str(mp.resolve()) not in seen_files:
            seen_files.add(str(mp.resolve()))
            all_files.append(mp)

    template_pptx: str | None = None
    starting_deck_pptx: str | None = None
    role_sources: dict[str, str] = {}
    role_conflicts: list[str] = []
    warnings: list[str] = []

    TEMPLATE_KEYS = {
        "template",
        "template_pptx",
        "template_path",
        "template_file",
        "master_template",
        "slide_template",
        "ppt_template",
        "target_template",
        "target_template_pptx",
    }
    STARTING_KEYS = {
        "starting_deck",
        "starting_deck_pptx",
        "starting_pptx",
        "starting_deck_path",
        "input_pptx",
        "input_deck",
        "base_deck",
        "base_pptx",
        "initial_deck",
        "initial_pptx",
        "draft_pptx",
        "draft_deck",
        "source_pptx",
        "source_deck",
        "existing_deck",
        "existing_pptx",
        "deck_to_edit",
    }

    def _assign_role(role_key: str, resolved_path: str, source_tag: str) -> None:
        nonlocal template_pptx, starting_deck_pptx
        if role_key == "template_pptx":
            if starting_deck_pptx == resolved_path:
                role_conflicts.append(
                    f"Same PPTX '{Path(resolved_path).name}' declared as both starting_deck_pptx and template_pptx ({source_tag})."
                )
                return
            if template_pptx is None:
                template_pptx = resolved_path
                role_sources["template_pptx"] = source_tag
            elif template_pptx != resolved_path:
                role_conflicts.append(
                    f"Conflicting template_pptx declarations: '{Path(template_pptx).name}' vs '{Path(resolved_path).name}' ({source_tag})."
                )
        elif role_key == "starting_deck_pptx":
            if template_pptx == resolved_path:
                role_conflicts.append(
                    f"Same PPTX '{Path(resolved_path).name}' declared as both template_pptx and starting_deck_pptx ({source_tag})."
                )
                return
            if starting_deck_pptx is None:
                starting_deck_pptx = resolved_path
                role_sources["starting_deck_pptx"] = source_tag
            elif starting_deck_pptx != resolved_path:
                role_conflicts.append(
                    f"Conflicting starting_deck_pptx declarations: '{Path(starting_deck_pptx).name}' vs '{Path(resolved_path).name}' ({source_tag})."
                )

    # Pass 1: exact canonical keys & explicit role descriptors in case.json
    def _walk_case_exact(node: Any) -> None:
        if isinstance(node, dict):
            role_val = str(node.get("role") or node.get("kind") or node.get("type") or "").lower().strip()
            path_val = node.get("path") or node.get("file") or node.get("uri")
            if isinstance(path_val, str) and path_val.lower().endswith(".pptx"):
                resolved = _resolve_candidate_path(path_val, search_dirs)
                if resolved:
                    if role_val in {"template", "template_pptx", "master", "theme", "slide_template"}:
                        _assign_role("template_pptx", resolved, f"case.json(role={role_val})")
                    elif role_val in {"starting_deck", "starting_deck_pptx", "initial_deck", "draft", "base_deck", "input_deck", "existing_deck"}:
                        _assign_role("starting_deck_pptx", resolved, f"case.json(role={role_val})")
            for k, v in node.items():
                kl = str(k).lower().strip()
                if isinstance(v, str) and v.lower().endswith(".pptx"):
                    resolved = _resolve_candidate_path(v, search_dirs)
                    if resolved:
                        if kl in TEMPLATE_KEYS:
                            _assign_role("template_pptx", resolved, f"case.json({k})")
                        elif kl in STARTING_KEYS:
                            _assign_role("starting_deck_pptx", resolved, f"case.json({k})")
                elif isinstance(v, (dict, list)):
                    _walk_case_exact(v)
        elif isinstance(node, list):
            for elem in node:
                _walk_case_exact(elem)

    _walk_case_exact(case_data)

    # Pass 2: fuzzy key-name match in case.json only for roles still unresolved
    def _walk_case_fuzzy(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                kl = str(k).lower().strip()
                if isinstance(v, str) and v.lower().endswith(".pptx"):
                    resolved = _resolve_candidate_path(v, search_dirs)
                    if resolved and resolved not in {template_pptx, starting_deck_pptx}:
                        if template_pptx is None and ("template" in kl or "master" in kl):
                            _assign_role("template_pptx", resolved, f"case.json_fuzzy({k})")
                        elif starting_deck_pptx is None and any(w in kl for w in ("start", "draft", "base", "initial", "edit", "existing")):
                            _assign_role("starting_deck_pptx", resolved, f"case.json_fuzzy({k})")
                elif isinstance(v, (dict, list)):
                    _walk_case_fuzzy(v)
        elif isinstance(node, list):
            for elem in node:
                _walk_case_fuzzy(elem)

    if template_pptx is None or starting_deck_pptx is None:
        _walk_case_fuzzy(case_data)

    # Pass 3: clause-bounded task.md filename mentions
    pptx_files = [str(p.resolve()) for p in all_files if p.suffix.lower() == ".pptx"]
    if task_md and pptx_files:
        template_pptx, starting_deck_pptx, md_sources, md_conflicts = _disambiguate_pptx_roles_from_task_md(
            task_md, pptx_files, template_pptx, starting_deck_pptx
        )
        for rk, rv in md_sources.items():
            role_sources.setdefault(rk, rv)
        role_conflicts.extend(md_conflicts)

    # Pass 4: canonical template filenames (never loose 'layout' substring!)
    unassigned_pptx = [pp for pp in pptx_files if pp not in {template_pptx, starting_deck_pptx}]
    CANONICAL_TPL_NAMES = {"template.pptx", "master.pptx", "theme.pptx", "slide_template.pptx", "academic_template.pptx"}
    for pp in list(unassigned_pptx):
        lname = Path(pp).name.lower()
        if template_pptx is None and (lname in CANONICAL_TPL_NAMES or lname.endswith(("_template.pptx", "-template.pptx"))):
            template_pptx = pp
            role_sources["template_pptx"] = "canonical_filename"
            unassigned_pptx.remove(pp)

    edit_cues = bool(
        re.search(
            r"(?:starting\s+deck|existing\s+deck|initial\s+deck|初稿|现有演示稿|原演示稿|在此基础上修改|压缩至|扩写至|rebind|套用.*模板|迁移到.*模板)",
            task_md,
            re.IGNORECASE,
        )
    )
    rebind_cues = bool(
        re.search(
            r"(?:rebind|apply.*template|adapt.*onto.*template|migrate.*template|套用.*模板|迁移(?:至|到).*模板|换用.*模板|统一到.*模板)",
            task_md,
            re.IGNORECASE,
        )
    ) or bool(case_data.get("rebind_template") or case_data.get("apply_template"))

    if len(unassigned_pptx) == 1:
        rem = unassigned_pptx[0]
        if starting_deck_pptx is None and edit_cues and (template_pptx is None or rebind_cues or role_sources.get("template_pptx", "").startswith("case.json")):
            starting_deck_pptx = rem
            role_sources["starting_deck_pptx"] = "remaining_pptx_with_edit_cue"
            unassigned_pptx.remove(rem)
        elif template_pptx is None and not edit_cues and any(k in Path(rem).name.lower() for k in ("template", "tpl", "master")):
            template_pptx = rem
            role_sources["template_pptx"] = "filename_template_token"
            unassigned_pptx.remove(rem)
        elif starting_deck_pptx is None and template_pptx is None:
            starting_deck_pptx = rem
            role_sources["starting_deck_pptx"] = "single_unassigned_pptx_as_starting_deck"
            unassigned_pptx.remove(rem)
            warnings.append(
                f"Ambiguous single .pptx '{Path(rem).name}' defaulted to starting_deck_pptx; verify slide count in compact_inventory.json."
            )
        else:
            warnings.append(
                f"Unassigned extra .pptx '{Path(rem).name}' left in unassigned_pptx because role is ambiguous without explicit rebind/edit declaration."
            )
    elif len(unassigned_pptx) >= 2:
        warnings.append(
            f"Multiple unassigned .pptx files {[Path(x).name for x in unassigned_pptx]}; explicit role selection required."
        )

    warnings.extend(role_conflicts)

    buckets: dict[str, list[str]] = {
        "papers": [],
        "tables": [],
        "pptx_templates": [template_pptx] if template_pptx else [],
        "starting_decks": [starting_deck_pptx] if starting_deck_pptx else [],
        "unassigned_pptx": [p for p in unassigned_pptx if p not in {template_pptx, starting_deck_pptx}],
        "images": [],
        "other": [],
    }
    input_hashes: dict[str, str] = {}
    for item in all_files:
        rp = str(item.resolve())
        input_hashes[rp] = sha256_file(item)
        ext = item.suffix.lower()
        if ext == ".pptx":
            continue
        if ext in {".pdf", ".tex", ".md", ".txt"} and item.name != "task.md":
            buckets["papers"].append(rp)
        elif ext in {".csv", ".tsv", ".xlsx", ".json"}:
            buckets["tables"].append(rp)
        elif ext in {".png", ".jpg", ".jpeg", ".svg", ".webp", ".bmp", ".tif", ".tiff"}:
            buckets["images"].append(rp)
        else:
            buckets["other"].append(rp)

    def _find_key_recursive(obj: Any, candidates: tuple[str, ...]) -> Any:
        if isinstance(obj, dict):
            for ck in candidates:
                if ck in obj and obj[ck] not in (None, ""):
                    return obj[ck]
            for sub_k in ("constraints", "parameters", "requirements", "presentation", "config", "meta", "task"):
                if isinstance(obj.get(sub_k), dict):
                    hit = _find_key_recursive(obj[sub_k], candidates)
                    if hit is not None:
                        return hit
        return None

    raw_slides = _find_key_recursive(case_data, ("slide_count", "target_slide_count", "target_slides", "num_slides", "slides_count", "page_count"))
    raw_dur = _find_key_recursive(case_data, ("duration_minutes", "duration_min", "time_minutes", "talk_minutes", "duration", "time_budget_minutes"))
    raw_aud = _find_key_recursive(case_data, ("audience", "target_audience", "presentation_type", "occasion", "scenario"))
    raw_lang = _find_key_recursive(case_data, ("language", "lang", "output_language", "locale"))
    task_fallbacks = _extract_task_fallback_constraints(task_md)

    slide_count: int | None = None
    if isinstance(raw_slides, (int, float)) and not isinstance(raw_slides, bool) and int(raw_slides) > 0:
        slide_count = int(raw_slides)
    elif isinstance(raw_slides, str) and raw_slides.strip().isdigit():
        slide_count = int(raw_slides.strip())
    else:
        slide_count = task_fallbacks["slide_count"]

    duration_minutes: float | None = None
    if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and float(raw_dur) > 0:
        duration_minutes = float(raw_dur)
    elif isinstance(raw_dur, str):
        m_d = re.search(r"(\d+(?:\.\d+)?)", raw_dur)
        if m_d:
            duration_minutes = float(m_d.group(1))
    if duration_minutes is None:
        duration_minutes = task_fallbacks["duration_minutes"]

    audience = str(raw_aud).strip() if raw_aud not in (None, "") else task_fallbacks["audience"]
    language = str(raw_lang).strip() if raw_lang not in (None, "") else task_fallbacks["language"]

    explicit_roles = (
        starting_deck_pptx is not None
        and template_pptx is not None
        and starting_deck_pptx != template_pptx
        and role_sources.get("starting_deck_pptx") != "single_unassigned_pptx_as_starting_deck"
        and not role_conflicts
    )
    explicit_both_in_case_or_task = explicit_roles and (
        rebind_cues
        or (
            role_sources.get("template_pptx", "").startswith(("case.json", "task.md"))
            and role_sources.get("starting_deck_pptx", "").startswith(("case.json", "task.md", "remaining_pptx_with_edit_cue"))
        )
    )

    mode = "edit" if starting_deck_pptx else "build"
    return {
        "mode": mode,
        "rebind_template_required": bool(explicit_both_in_case_or_task),
        "template_pptx": template_pptx,
        "starting_deck_pptx": starting_deck_pptx,
        "role_resolution_sources": role_sources,
        "role_conflicts": role_conflicts,
        "frozen_constraints": {
            "slide_count": slide_count,
            "duration_minutes": duration_minutes,
            "audience": audience,
            "language": language,
        },
        "discovered_assets": buckets,
        "input_hashes": input_hashes,
        "warnings": warnings,
    }


def _json_strict_equal(a: Any, b: Any) -> bool:
    """JSON Schema equality where boolean `True`/`False` NEVER equals numeric `1`/`0`."""
    if isinstance(a, bool) or isinstance(b, bool):
        return (type(a) is type(b)) and (a is b)
    if a is None or b is None:
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_strict_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return set(a.keys()) == set(b.keys()) and all(_json_strict_equal(a[k], b[k]) for k in a)
    return a == b


def _json_strict_in(item: Any, candidates: list[Any]) -> bool:
    return any(_json_strict_equal(item, c) for c in candidates)


def _resolve_json_ref(ref: str, root_schema: Any) -> Any:
    if not isinstance(ref, str) or not isinstance(root_schema, dict):
        return _UNRESOLVED_REF
    if ref == "#":
        return root_schema
    if not ref.startswith("#/"):
        return _UNRESOLVED_REF
    cur: Any = root_schema
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return _UNRESOLVED_REF
    return cur if isinstance(cur, (dict, bool)) else _UNRESOLVED_REF


def _is_object_like_schema(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    t = schema.get("type")
    if t == "object" or (isinstance(t, list) and "object" in t):
        return True
    if t is None and any(k in schema for k in ("properties", "additionalProperties", "required", "minProperties", "maxProperties")):
        return True
    return False


def _is_array_like_schema(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    t = schema.get("type")
    if t == "array" or (isinstance(t, list) and "array" in t):
        return True
    if t is None and any(k in schema for k in ("items", "minItems", "maxItems", "uniqueItems")):
        return True
    return False


def _deref_schema(schema: Any, root_schema: Any, depth: int = 0) -> Any:
    if depth > 24 or not isinstance(schema, dict) or "$ref" not in schema:
        return schema
    target = _resolve_json_ref(str(schema["$ref"]), root_schema)
    if target is _UNRESOLVED_REF or isinstance(target, bool):
        return target
    siblings = {k: v for k, v in schema.items() if k != "$ref"}
    if not siblings:
        return _deref_schema(target, root_schema, depth + 1)
    resolved_target = _deref_schema(target, root_schema, depth + 1)
    if isinstance(resolved_target, dict):
        merged = copy.deepcopy(resolved_target)
        for sk, sv in siblings.items():
            if sk == "properties" and isinstance(merged.get("properties"), dict) and isinstance(sv, dict):
                merged["properties"] = {**merged["properties"], **sv}
            elif sk == "required" and isinstance(merged.get("required"), list) and isinstance(sv, list):
                merged["required"] = list(dict.fromkeys(merged["required"] + sv))
            else:
                merged[sk] = copy.deepcopy(sv)
        return merged
    return resolved_target


def _effective_object_view(schema: Any, root_schema: Any, depth: int = 0) -> dict[str, Any]:
    """Merge `$ref` and `allOf` (plus primary object branch of `anyOf`/`oneOf`) into an effective object descriptor."""
    out: dict[str, Any] = {"properties": {}, "required": [], "allows_extra": True, "unresolved_refs": []}
    if depth > 20:
        return out
    deref = _deref_schema(schema, root_schema)
    if deref is _UNRESOLVED_REF:
        out["unresolved_refs"].append(str(schema.get("$ref") if isinstance(schema, dict) else schema))
        return out
    if isinstance(deref, bool) or not isinstance(deref, dict):
        if deref is False:
            out["allows_extra"] = False
        return out

    if isinstance(deref.get("properties"), dict):
        out["properties"].update(deref["properties"])
    if isinstance(deref.get("required"), list):
        for rk in deref["required"]:
            if str(rk) not in out["required"]:
                out["required"].append(str(rk))
    if deref.get("additionalProperties") is False:
        out["allows_extra"] = False

    if isinstance(deref.get("allOf"), list):
        for sub in deref["allOf"]:
            sub_view = _effective_object_view(sub, root_schema, depth + 1)
            out["properties"].update(sub_view["properties"])
            for rk in sub_view["required"]:
                if rk not in out["required"]:
                    out["required"].append(rk)
            if not sub_view["allows_extra"]:
                out["allows_extra"] = False
            out["unresolved_refs"].extend(sub_view["unresolved_refs"])

    if not out["properties"]:
        for comb in ("oneOf", "anyOf"):
            if isinstance(deref.get(comb), list) and deref[comb]:
                for branch in deref[comb]:
                    b_view = _effective_object_view(branch, root_schema, depth + 1)
                    out["unresolved_refs"].extend(b_view["unresolved_refs"])
                    if b_view["properties"] or b_view["required"]:
                        out["properties"].update(b_view["properties"])
                        for rk in b_view["required"]:
                            if rk not in out["required"]:
                                out["required"].append(rk)
                        if not b_view["allows_extra"]:
                            out["allows_extra"] = False
                        break
    return out


def validate_against_schema(
    instance: Any,
    schema: Any,
    root_schema: Any = None,
    path: str = "$",
    _depth: int = 0,
) -> list[str]:
    """Standards-conforming recursive JSON Schema validator (boolean schemas, $ref, strict oneOf, bool!=int)."""
    if _depth > 40:
        return [f"{path}: maximum schema recursion depth exceeded"]
    if isinstance(schema, bool):
        return [] if schema is True else [f"{path}: schema is false (value forbidden)"]
    if not isinstance(schema, dict):
        return []

    root = root_schema if root_schema is not None else schema
    errs: list[str] = []

    if "$ref" in schema:
        ref_val = schema["$ref"]
        target = _resolve_json_ref(ref_val, root) if isinstance(ref_val, str) else _UNRESOLVED_REF
        if target is _UNRESOLVED_REF:
            return [f"{path}: unresolved or unsupported $ref {ref_val!r}"]
        errs.extend(validate_against_schema(instance, target, root, path, _depth + 1))
        siblings = {k: v for k, v in schema.items() if k != "$ref"}
        if not siblings:
            return errs
        schema = siblings

    if "not" in schema:
        not_errs = validate_against_schema(instance, schema["not"], root, path, _depth + 1)
        if len(not_errs) == 0:
            errs.append(f"{path}: matched forbidden 'not' sub-schema")

    if "allOf" in schema and isinstance(schema["allOf"], list):
        for sub in schema["allOf"]:
            errs.extend(validate_against_schema(instance, sub, root, path, _depth + 1))

    if "anyOf" in schema and isinstance(schema["anyOf"], list) and schema["anyOf"]:
        branch_errs = [validate_against_schema(instance, sub, root, path, _depth + 1) for sub in schema["anyOf"]]
        if not any(len(be) == 0 for be in branch_errs):
            errs.append(f"{path}: failed all anyOf branches ({branch_errs[0][:1]})")
            return errs

    if "oneOf" in schema and isinstance(schema["oneOf"], list) and schema["oneOf"]:
        branch_errs = [validate_against_schema(instance, sub, root, path, _depth + 1) for sub in schema["oneOf"]]
        valid_cnt = sum(1 for be in branch_errs if len(be) == 0)
        if valid_cnt == 0:
            errs.append(f"{path}: failed all oneOf branches ({branch_errs[0][:1]})")
            return errs
        if valid_cnt > 1:
            errs.append(f"{path}: matched {valid_cnt} oneOf branches, expected exactly 1")
            return errs

    if "const" in schema and not _json_strict_equal(instance, schema["const"]):
        errs.append(f"{path}: expected const {schema['const']!r}, got {instance!r}")

    if "enum" in schema and isinstance(schema["enum"], list) and not _json_strict_in(instance, schema["enum"]):
        errs.append(f"{path}: value {instance!r} not in enum {schema['enum']!r}")

    t = schema.get("type")
    if t is not None:
        allowed_types = t if isinstance(t, list) else [t]
        type_ok = False
        for at in allowed_types:
            if at == "null" and instance is None:
                type_ok = True
            elif at == "boolean" and isinstance(instance, bool):
                type_ok = True
            elif at == "integer" and isinstance(instance, int) and not isinstance(instance, bool):
                type_ok = True
            elif at == "number" and isinstance(instance, (int, float)) and not isinstance(instance, bool):
                type_ok = True
            elif at == "string" and isinstance(instance, str):
                type_ok = True
            elif at == "array" and isinstance(instance, list):
                type_ok = True
            elif at == "object" and isinstance(instance, dict):
                type_ok = True
        if not type_ok:
            errs.append(f"{path}: expected type {allowed_types}, got {type(instance).__name__}")
            return errs

    if isinstance(instance, str):
        if isinstance(schema.get("minLength"), int) and len(instance) < schema["minLength"]:
            errs.append(f"{path}: string length {len(instance)} < minLength {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(instance) > schema["maxLength"]:
            errs.append(f"{path}: string length {len(instance)} > maxLength {schema['maxLength']}")
        if isinstance(schema.get("pattern"), str):
            try:
                if re.search(schema["pattern"], instance) is None:
                    errs.append(f"{path}: string does not match pattern {schema['pattern']!r}")
            except re.error:
                errs.append(f"{path}: invalid regex pattern {schema['pattern']!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if isinstance(schema.get("minimum"), (int, float)) and instance < schema["minimum"]:
            errs.append(f"{path}: {instance} < minimum {schema['minimum']}")
        if isinstance(schema.get("maximum"), (int, float)) and instance > schema["maximum"]:
            errs.append(f"{path}: {instance} > maximum {schema['maximum']}")
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and instance <= schema["exclusiveMinimum"]:
            errs.append(f"{path}: {instance} <= exclusiveMinimum {schema['exclusiveMinimum']}")
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and instance >= schema["exclusiveMaximum"]:
            errs.append(f"{path}: {instance} >= exclusiveMaximum {schema['exclusiveMaximum']}")

    if isinstance(instance, list):
        if isinstance(schema.get("minItems"), int) and len(instance) < schema["minItems"]:
            errs.append(f"{path}: array length {len(instance)} < minItems {schema['minItems']}")
        if isinstance(schema.get("maxItems"), int) and len(instance) > schema["maxItems"]:
            errs.append(f"{path}: array length {len(instance)} > maxItems {schema['maxItems']}")
        if schema.get("uniqueItems") is True:
            for i in range(len(instance)):
                if any(_json_strict_equal(instance[i], instance[j]) for j in range(i)):
                    errs.append(f"{path}: duplicate array items violate uniqueItems at index {i}")
                    break
        if "items" in schema and isinstance(schema["items"], (dict, bool)):
            for idx, elem in enumerate(instance):
                errs.extend(validate_against_schema(elem, schema["items"], root, f"{path}[{idx}]", _depth + 1))

    if isinstance(instance, dict):
        if isinstance(schema.get("minProperties"), int) and len(instance) < schema["minProperties"]:
            errs.append(f"{path}: object size {len(instance)} < minProperties {schema['minProperties']}")
        if isinstance(schema.get("maxProperties"), int) and len(instance) > schema["maxProperties"]:
            errs.append(f"{path}: object size {len(instance)} > maxProperties {schema['maxProperties']}")
        req = schema.get("required")
        if isinstance(req, list):
            for rk in req:
                if rk not in instance:
                    errs.append(f"{path}: missing required property '{rk}'")
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        add_props = schema.get("additionalProperties", True)
        for k, v in instance.items():
            if k in props:
                errs.extend(validate_against_schema(v, props[k], root, f"{path}/{k}", _depth + 1))
            elif add_props is False:
                errs.append(f"{path}: additional property '{k}' is forbidden")
            elif isinstance(add_props, (dict, bool)):
                errs.extend(validate_against_schema(v, add_props, root, f"{path}/{k}", _depth + 1))

    return errs


def _default_for_schema(prop_schema: Any, root_schema: Any = None, _depth: int = 0) -> Any:
    if _depth > 20 or not isinstance(prop_schema, dict):
        return None
    root = root_schema if root_schema is not None else prop_schema
    deref = _deref_schema(prop_schema, root)
    if deref is _UNRESOLVED_REF or isinstance(deref, bool) or not isinstance(deref, dict):
        return None
    if "const" in deref:
        return copy.deepcopy(deref["const"])
    if "default" in deref:
        return copy.deepcopy(deref["default"])
    if isinstance(deref.get("allOf"), list) and deref["allOf"]:
        view = _effective_object_view(deref, root)
        if view["properties"] or view["required"]:
            out_all: dict[str, Any] = {}
            for k, v in view["properties"].items():
                out_all[k] = _default_for_schema(v, root, _depth + 1)
            return out_all
        return _default_for_schema(deref["allOf"][0], root, _depth + 1)
    for comb in ("oneOf", "anyOf"):
        branches = deref.get(comb)
        if isinstance(branches, list) and branches:
            non_null = [b for b in branches if not (isinstance(b, dict) and b.get("type") == "null")]
            for b in non_null + list(branches):
                cand = _default_for_schema(b, root, _depth + 1)
                if not validate_against_schema(cand, deref, root):
                    return cand
            return _default_for_schema(non_null[0] if non_null else branches[0], root, _depth + 1)
    enum_vals = deref.get("enum")
    if isinstance(enum_vals, list) and enum_vals:
        for pref in ("partial", "partially_completed", "pending", "incomplete", "unverifiable"):
            if _json_strict_in(pref, enum_vals):
                return pref
        return copy.deepcopy(enum_vals[0])

    if _is_object_like_schema(deref):
        out: dict[str, Any] = {}
        props = deref.get("properties", {})
        req = set(deref.get("required") or [])
        if isinstance(props, dict):
            keys_to_init = req if (deref.get("additionalProperties") is False and req) else set(props.keys()) | req
            for k in props:
                if k in keys_to_init:
                    out[k] = _default_for_schema(props[k], root, _depth + 1)
        return out
    if _is_array_like_schema(deref):
        return []

    t = deref.get("type")
    if isinstance(t, list):
        if "null" in t:
            return None
        t = t[0] if t else "string"
    if t == "string":
        return ""
    if t == "boolean":
        return False
    if t in ("integer", "number"):
        if isinstance(deref.get("minimum"), (int, float)):
            return deref["minimum"]
        if isinstance(deref.get("exclusiveMinimum"), (int, float)):
            return deref["exclusiveMinimum"] + 1
        return 0
    return None


def _escape_ptr_token(tok: str) -> str:
    return str(tok).replace("~", "~0").replace("/", "~1")


def _mark_tree_authoritative(val: Any, ptr: str, auth_set: set[str]) -> None:
    auth_set.add(ptr)
    if isinstance(val, dict):
        for k, v in val.items():
            _mark_tree_authoritative(v, f"{ptr}/{_escape_ptr_token(k)}", auth_set)
    elif isinstance(val, list):
        for idx, item in enumerate(val):
            _mark_tree_authoritative(item, f"{ptr}/{idx}", auth_set)


def _project_slide_item_to_schema(
    slide_item: dict[str, Any],
    item_schema: Any,
    root_schema: Any,
    ptr: str,
    auth_set: set[str],
) -> Any:
    deref = _deref_schema(item_schema, root_schema)
    if not isinstance(deref, dict):
        auth_set.add(ptr)
        return copy.deepcopy(slide_item)
    if deref.get("type") == "string":
        auth_set.add(ptr)
        s_num = slide_item.get("slide_number", "")
        s_title = slide_item.get("title") or slide_item.get("claim") or ""
        return f"Slide {s_num}: {s_title}".strip(": ")
    if not _is_object_like_schema(deref):
        auth_set.add(ptr)
        return _coerce_value_to_schema(slide_item, deref, root_schema)

    view = _effective_object_view(deref, root_schema)
    props = view["properties"]
    allows_extra = view["allows_extra"]

    SLIDE_ITEM_ALIASES: dict[str, Any] = {
        "slide_number": slide_item.get("slide_number"),
        "slide": slide_item.get("slide_number"),
        "page": slide_item.get("slide_number"),
        "page_number": slide_item.get("slide_number"),
        "index": slide_item.get("slide_number"),
        "number": slide_item.get("slide_number"),
        "slide_id": slide_item.get("slide_id"),
        "id": slide_item.get("slide_id") if slide_item.get("slide_id") is not None else slide_item.get("slide_number"),
        "title": slide_item.get("title"),
        "headline": slide_item.get("title") or slide_item.get("claim"),
        "heading": slide_item.get("title"),
        "assertion": slide_item.get("claim") or slide_item.get("title"),
        "claim": slide_item.get("claim") or slide_item.get("title"),
        "key_claim": slide_item.get("claim") or slide_item.get("title"),
        "takeaway": slide_item.get("claim") or slide_item.get("title"),
        "message": slide_item.get("claim") or slide_item.get("title"),
        "role": slide_item.get("role") or slide_item.get("narrative_role") or "content",
        "narrative_role": slide_item.get("narrative_role") or slide_item.get("role") or "content",
        "section": slide_item.get("role") or slide_item.get("narrative_role") or "content",
        "layout": slide_item.get("layout") or slide_item.get("layout_name") or "",
        "layout_name": slide_item.get("layout_name") or slide_item.get("layout") or "",
        "bullets": slide_item.get("bullets", []),
        "points": slide_item.get("bullets", []),
        "key_points": slide_item.get("bullets", []),
        "body": "\n".join(slide_item.get("bullets", [])) if isinstance(slide_item.get("bullets"), list) else "",
        "bullet_count": slide_item.get("bullet_count", len(slide_item.get("bullets", []))),
        "has_visual": slide_item.get("has_visual", False),
        "has_figure": slide_item.get("has_figure", bool(slide_item.get("image_count", 0))),
        "has_table": slide_item.get("has_table", bool(slide_item.get("table_count", 0))),
        "speaker_notes": slide_item.get("speaker_notes", ""),
        "notes": slide_item.get("speaker_notes", ""),
        "script": slide_item.get("speaker_notes", ""),
        "speaking_seconds": slide_item.get("speaking_seconds"),
        "duration_seconds": slide_item.get("speaking_seconds"),
        "time_budget_sec": slide_item.get("speaking_seconds"),
        "evidence_links": slide_item.get("evidence_links", []),
        "evidence": slide_item.get("evidence_links", []),
        "sources": slide_item.get("sources") or [
            str(e.get("source_file", "")) for e in (slide_item.get("evidence_links") or []) if isinstance(e, dict) and e.get("source_file")
        ],
        "citations": slide_item.get("sources") or [
            f"{e.get('source_file', '')}#{e.get('locator', '')}".strip("#")
            for e in (slide_item.get("evidence_links") or [])
            if isinstance(e, dict) and e.get("source_file")
        ],
    }

    if not props and allows_extra:
        out_free = copy.deepcopy(slide_item)
        _mark_tree_authoritative(out_free, ptr, auth_set)
        return out_free

    out_obj: dict[str, Any] = {}
    auth_set.add(ptr)
    for pk, psub in props.items():
        c_ptr = f"{ptr}/{_escape_ptr_token(pk)}"
        pkl = pk.lower()
        sub_deref = _deref_schema(psub, root_schema)
        if isinstance(sub_deref, dict) and "const" in sub_deref:
            out_obj[pk] = copy.deepcopy(sub_deref["const"])
            auth_set.add(c_ptr)
        elif pk in slide_item and slide_item[pk] is not None:
            coerced = _coerce_value_to_schema(slide_item[pk], psub, root_schema)
            out_obj[pk] = coerced
            _mark_tree_authoritative(coerced, c_ptr, auth_set)
        elif pkl in SLIDE_ITEM_ALIASES and SLIDE_ITEM_ALIASES[pkl] is not None:
            coerced = _coerce_value_to_schema(SLIDE_ITEM_ALIASES[pkl], psub, root_schema)
            out_obj[pk] = coerced
            _mark_tree_authoritative(coerced, c_ptr, auth_set)
        elif pk in view["required"]:
            out_obj[pk] = _default_for_schema(psub, root_schema)
    return out_obj


def _build_artifact_descriptor_map(canonical: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Construct rich structured descriptors for every deliverable so closed object OR string leaves project cleanly."""
    def _file_desc(path_val: Any, fmt: str, extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
        if not path_val or not isinstance(path_val, str):
            return None
        p = Path(path_val)
        exists = p.is_file()
        rec: dict[str, Any] = {
            "path": path_val,
            "file": path_val,
            "file_path": path_val,
            "uri": path_val,
            "filename": p.name,
            "name": p.name,
            "format": fmt,
            "exists": exists,
            "sha256": sha256_file(p) if exists else canonical.get(f"{fmt}_sha256", ""),
        }
        if extra:
            rec.update(extra)
        return rec

    pptx_desc = _file_desc(
        canonical.get("presentation_pptx"),
        "pptx",
        {
            "slide_count": canonical.get("slide_count"),
            "count": canonical.get("slide_count"),
            "editable": True,
            "template_used": canonical.get("template_used"),
        },
    )
    pdf_desc = _file_desc(
        canonical.get("presentation_pdf"),
        "pdf",
        {
            "page_count": canonical.get("pdf_page_count", canonical.get("slide_count")),
            "renderer": canonical.get("renderer_used", ""),
            "native_verified": canonical.get("native_office_render_verified", False),
            "verified": canonical.get("native_office_render_verified", False),
        },
    )
    ev_desc = _file_desc(
        canonical.get("slide_evidence_map"),
        "json",
        {
            "coverage_ratio": canonical.get("evidence_coverage_ratio"),
            "coverage": canonical.get("evidence_coverage_ratio"),
            "slide_count": canonical.get("slide_count"),
            "slides": canonical.get("evidence_slides", []),
            "entries": canonical.get("evidence_slides", []),
            "unmapped_slides": canonical.get("unmapped_slides", []),
        },
    )
    diff_desc = _file_desc(
        canonical.get("slide_diff_report_json"),
        "json",
        {
            "markdown_path": canonical.get("slide_diff_report_md") or "",
            "md_path": canonical.get("slide_diff_report_md") or "",
            "summary": canonical.get("diff_summary") or {},
            "added": (canonical.get("diff_summary") or {}).get("added", 0),
            "removed": (canonical.get("diff_summary") or {}).get("removed", 0),
            "modified": (canonical.get("diff_summary") or {}).get("modified", 0),
            "reordered": (canonical.get("diff_summary") or {}).get("reordered", 0),
            "untouched": (canonical.get("diff_summary") or {}).get("untouched", 0),
        },
    )
    ledger_desc = _file_desc(
        canonical.get("version_ledger_json"),
        "json",
        {"active_version": canonical.get("active_version", "")},
    )
    audit_desc = _file_desc(
        canonical.get("audit_report_path"),
        "json",
        canonical.get("audit_report") if isinstance(canonical.get("audit_report"), dict) else {},
    )
    contact_desc = _file_desc(canonical.get("contact_sheet_png"), "png", {})

    out: dict[str, dict[str, Any]] = {}
    for names, desc in (
        (("editable_pptx", "pptx_path", "output_pptx", "presentation_pptx", "deck_path", "slide_deck", "pptx_file", "pptx"), pptx_desc),
        (("rendered_pdf", "pdf_path", "preview_pdf", "exported_pdf", "presentation_pdf", "pdf_file", "pdf"), pdf_desc),
        (("slide_evidence_map", "evidence_map", "evidence_map_path", "evidence_ledger"), ev_desc),
        (("slide_diff_report", "slide_diff_report_json", "diff_report", "diff_report_path"), diff_desc),
        (("version_ledger", "version_ledger_json", "version_history"), ledger_desc),
        (("audit_report", "quality_audit", "verification_report"), audit_desc),
        (("contact_sheet", "contact_sheet_png"), contact_desc),
    ):
        if desc is not None:
            for n in names:
                out[n] = desc
    return out


def _coerce_value_to_schema(val: Any, prop_schema: Any, root_schema: Any = None, _depth: int = 0) -> Any:
    """Align a value to `prop_schema`, validating combinator selections against the FULL enclosing `prop_schema`."""
    if _depth > 24 or not isinstance(prop_schema, dict):
        return val
    root = root_schema if root_schema is not None else prop_schema
    deref = _deref_schema(prop_schema, root)
    if deref is _UNRESOLVED_REF or isinstance(deref, bool) or not isinstance(deref, dict):
        return val

    if "const" in deref:
        return copy.deepcopy(deref["const"])

    for comb in ("oneOf", "anyOf"):
        branches = deref.get(comb)
        if isinstance(branches, list) and branches:
            if not validate_against_schema(val, deref, root):
                return val
            non_null = [b for b in branches if not (isinstance(b, dict) and b.get("type") == "null")]
            for b in non_null + list(branches):
                cand = _coerce_value_to_schema(val, b, root, _depth + 1)
                if not validate_against_schema(cand, deref, root):
                    return cand
            return val

    if _is_array_like_schema(deref) and isinstance(val, list):
        max_items = deref.get("maxItems")
        trimmed = list(val[-max_items:]) if (isinstance(max_items, int) and max_items >= 0 and len(val) > max_items) else list(val)
        item_schema = deref.get("items")
        if not isinstance(item_schema, dict):
            return trimmed
        res_item = _deref_schema(item_schema, root)
        if not isinstance(res_item, dict):
            return trimmed
        coerced_list = []
        for elem in trimmed:
            if _is_object_like_schema(res_item) and isinstance(elem, str):
                iview = _effective_object_view(res_item, root)
                iprops = iview["properties"]
                ireq = set(iview["required"])
                str_keys = [
                    k for k in iprops
                    if k.lower() in ("path", "file", "source", "source_file", "uri", "name", "locator", "id", "detail", "message", "summary")
                ]
                # Avoid inventing required non-string sibling fields from a bare string; only wrap when single-field or optional siblings
                primary_k = str_keys[0] if str_keys else (next(iter(iprops.keys())) if iprops else "source")
                other_unmet_req = [rk for rk in ireq if rk != primary_k and "const" not in (_deref_schema(iprops.get(rk, {}), root) or {})]
                if not other_unmet_req:
                    obj_cand = {primary_k: elem}
                    for k, ksub in iprops.items():
                        kd = _deref_schema(ksub, root)
                        if isinstance(kd, dict) and "const" in kd:
                            obj_cand[k] = copy.deepcopy(kd["const"])
                    coerced_list.append(_coerce_value_to_schema(obj_cand, res_item, root, _depth + 1))
                else:
                    coerced_list.append(elem)
            elif res_item.get("type") == "string" and isinstance(elem, dict):
                str_v = (
                    elem.get("path")
                    or elem.get("source_file")
                    or elem.get("detail")
                    or elem.get("title")
                    or json.dumps(elem, ensure_ascii=False)
                )
                coerced_list.append(str(str_v))
            else:
                coerced_list.append(_coerce_value_to_schema(elem, res_item, root, _depth + 1))
        return coerced_list

    if _is_object_like_schema(deref) and isinstance(val, dict):
        view = _effective_object_view(deref, root)
        props = view["properties"]
        out = copy.deepcopy(val)
        for pk, psub in props.items():
            if pk in out:
                out[pk] = _coerce_value_to_schema(out[pk], psub, root, _depth + 1)
            elif pk in view["required"]:
                out[pk] = _default_for_schema(psub, root)
        if not view["allows_extra"] and (props or view["required"]):
            allowed = set(props.keys()) | set(view["required"])
            for k in list(out.keys()):
                if k not in allowed:
                    del out[k]
        return out

    t = deref.get("type")
    if isinstance(t, list):
        if val is None and "null" in t:
            return None
        t = next((x for x in t if x != "null"), t[0] if t else None)

    if t == "string" and val is not None and not isinstance(val, str):
        if isinstance(val, dict) and isinstance(val.get("path"), str):
            return val["path"]
        return json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)

    return val


def project_canonical_to_contract(
    canonical: dict[str, Any],
    spec: dict[str, Any],
) -> tuple[dict[str, Any], set[str]]:
    """Directly project canonical run outputs into `spec` ONCE, returning `(payload, authoritative_pointers)`."""
    root_schema = spec.get("raw_contract") if isinstance(spec.get("raw_contract"), dict) else {}
    prop_schemas = spec.get("property_schemas", {})
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    auth_ptrs: set[str] = {"$"}

    artifact_descs = _build_artifact_descriptor_map(canonical)
    audit_rep = canonical.get("audit_report") if isinstance(canonical.get("audit_report"), dict) else {}
    audit_metrics = audit_rep.get("metrics") if isinstance(audit_rep.get("metrics"), dict) else {}

    SCALAR_AND_LIST_SYNONYMS: dict[str, Any] = {
        "slide_previews_png": canonical.get("preview_pngs"),
        "preview_pngs": canonical.get("preview_pngs"),
        "preview_images": canonical.get("preview_pngs"),
        "png_previews": canonical.get("preview_pngs"),
        "rendered_pngs": canonical.get("preview_pngs"),
        "slide_images": canonical.get("preview_pngs"),
        "slide_diff_report_md": canonical.get("slide_diff_report_md"),
        "diff_report_md": canonical.get("slide_diff_report_md"),
        "evidence_mapping": canonical.get("evidence_slides"),
        "evidence_entries": canonical.get("evidence_slides"),
        "claim_coverage": canonical.get("evidence_coverage_ratio"),
        "evidence_coverage_ratio": canonical.get("evidence_coverage_ratio"),
        "source_coverage_ratio": canonical.get("evidence_coverage_ratio"),
        "slide_count": canonical.get("slide_count"),
        "total_slides": canonical.get("slide_count"),
        "num_slides": canonical.get("slide_count"),
        "duration_minutes": canonical.get("duration_minutes"),
        "audience": canonical.get("audience"),
        "language": canonical.get("language"),
        "mode": canonical.get("mode"),
        "renderer_used": canonical.get("renderer_used"),
        "renderer": canonical.get("renderer_used"),
        "native_office_render_verified": canonical.get("native_office_render_verified"),
        "native_render_verified": canonical.get("native_office_render_verified"),
        "template_preserved": audit_metrics.get("master_fingerprint_preserved"),
        "master_preserved": audit_metrics.get("master_fingerprint_preserved"),
        "min_font_pt": audit_metrics.get("min_observed_body_font_pt"),
        "max_overlap_ratio": audit_metrics.get("max_shape_overlap_ratio"),
        "summary": canonical.get("summary_text"),
        "executive_summary": canonical.get("summary_text"),
        "presentation_title": canonical.get("deck_title"),
        "deck_title": canonical.get("deck_title"),
        "title": canonical.get("deck_title"),
        "sources": canonical.get("sources"),
        "uncertainty": canonical.get("uncertainty"),
        "uncertainties": canonical.get("uncertainty"),
    }

    SLIDE_ARRAY_KEYS = {"slides", "slide_outline", "outline", "slide_summaries", "slides_summary", "deck_outline"}
    CONTAINER_KEYS = {
        "deliverables",
        "artifacts",
        "outputs",
        "files",
        "presentation_summary",
        "deck_summary",
        "presentation",
        "metrics",
        "quality_metrics",
        "audit_summary",
        "verification",
        "diff_summary",
        "edit_summary",
    }

    def _project_artifact_into_schema(desc: dict[str, Any], target_schema: Any, ptr: str) -> Any:
        deref = _deref_schema(target_schema, root_schema)
        if not isinstance(deref, dict):
            auth_ptrs.add(ptr)
            return desc["path"]
        for comb in ("oneOf", "anyOf"):
            branches = deref.get(comb)
            if isinstance(branches, list) and branches:
                for b in branches:
                    if isinstance(b, dict) and b.get("type") == "null":
                        continue
                    cand = _project_artifact_into_schema(desc, b, ptr)
                    if not validate_against_schema(cand, deref, root_schema):
                        _mark_tree_authoritative(cand, ptr, auth_ptrs)
                        return cand
        if _is_object_like_schema(deref):
            view = _effective_object_view(deref, root_schema)
            props = view["properties"]
            if not props and view["allows_extra"]:
                out_d = {"path": desc["path"], "sha256": desc.get("sha256", "")}
                _mark_tree_authoritative(out_d, ptr, auth_ptrs)
                return out_d
            out_obj: dict[str, Any] = {}
            auth_ptrs.add(ptr)
            for pk, psub in props.items():
                c_ptr = f"{ptr}/{_escape_ptr_token(pk)}"
                pkl = pk.lower()
                sub_d = _deref_schema(psub, root_schema)
                if isinstance(sub_d, dict) and "const" in sub_d:
                    out_obj[pk] = copy.deepcopy(sub_d["const"])
                    auth_ptrs.add(c_ptr)
                elif pkl in desc and desc[pkl] is not None:
                    val_c = _coerce_value_to_schema(desc[pkl], psub, root_schema)
                    out_obj[pk] = val_c
                    _mark_tree_authoritative(val_c, c_ptr, auth_ptrs)
                elif pk in desc and desc[pk] is not None:
                    val_c = _coerce_value_to_schema(desc[pk], psub, root_schema)
                    out_obj[pk] = val_c
                    _mark_tree_authoritative(val_c, c_ptr, auth_ptrs)
                elif pk in view["required"]:
                    out_obj[pk] = _default_for_schema(psub, root_schema)
            return out_obj
        if _is_array_like_schema(deref) and isinstance(desc.get("slides"), list):
            val_arr = _coerce_value_to_schema(desc["slides"], deref, root_schema)
            _mark_tree_authoritative(val_arr, ptr, auth_ptrs)
            return val_arr
        auth_ptrs.add(ptr)
        return str(desc["path"])

    def _project_object_fields(target: dict[str, Any], schemas_map: dict[str, Any], base_ptr: str) -> None:
        for k, psub in schemas_map.items():
            ptr = f"{base_ptr}/{_escape_ptr_token(k)}"
            kl = k.lower()
            deref = _deref_schema(psub, root_schema)

            if isinstance(deref, dict) and "const" in deref:
                target[k] = copy.deepcopy(deref["const"])
                auth_ptrs.add(ptr)
                continue

            if kl == "case_id":
                target[k] = spec["case_id"]
                auth_ptrs.add(ptr)
                continue

            if kl in artifact_descs:
                target[k] = _project_artifact_into_schema(artifact_descs[kl], psub, ptr)
                continue

            if kl in SLIDE_ARRAY_KEYS and isinstance(canonical.get("slides_outline"), list):
                deref_arr = deref if isinstance(deref, dict) else {}
                item_sch = deref_arr.get("items") if _is_array_like_schema(deref_arr) else None
                projected_slides = []
                auth_ptrs.add(ptr)
                for idx, s_item in enumerate(canonical["slides_outline"]):
                    if isinstance(s_item, dict) and item_sch is not None:
                        projected_slides.append(_project_slide_item_to_schema(s_item, item_sch, root_schema, f"{ptr}/{idx}", auth_ptrs))
                    else:
                        projected_slides.append(copy.deepcopy(s_item))
                        _mark_tree_authoritative(s_item, f"{ptr}/{idx}", auth_ptrs)
                target[k] = _coerce_value_to_schema(projected_slides, psub, root_schema)
                continue

            if kl in SCALAR_AND_LIST_SYNONYMS and SCALAR_AND_LIST_SYNONYMS[kl] is not None:
                raw_v = SCALAR_AND_LIST_SYNONYMS[kl]
                if raw_v != "" or (isinstance(deref, dict) and deref.get("minLength", 0) == 0 and kl in {"summary", "audience", "language"}):
                    coerced_v = _coerce_value_to_schema(raw_v, psub, root_schema)
                    if not validate_against_schema(coerced_v, psub, root_schema):
                        target[k] = coerced_v
                        _mark_tree_authoritative(coerced_v, ptr, auth_ptrs)
                        continue

            # Recurse into nested object schemas (containers like deliverables, metrics, presentation_summary, etc.)
            if isinstance(deref, dict) and (_is_object_like_schema(deref) or kl in CONTAINER_KEYS or "allOf" in deref):
                view = _effective_object_view(deref, root_schema)
                if view["properties"]:
                    sub_dict = target.get(k) if isinstance(target.get(k), dict) else _default_for_schema(psub, root_schema)
                    if not isinstance(sub_dict, dict):
                        sub_dict = {}
                    auth_ptrs.add(ptr)
                    _project_object_fields(sub_dict, view["properties"], ptr)
                    target[k] = _coerce_value_to_schema(sub_dict, psub, root_schema)
                    continue
                elif view["allows_extra"] and kl in {"deliverables", "artifacts", "outputs"}:
                    open_deliv = {
                        "editable_pptx": canonical.get("presentation_pptx"),
                        "rendered_pdf": canonical.get("presentation_pdf"),
                        "slide_previews_png": canonical.get("preview_pngs", []),
                        "contact_sheet_png": canonical.get("contact_sheet_png"),
                        "slide_evidence_map": canonical.get("slide_evidence_map"),
                    }
                    if canonical.get("slide_diff_report_json"):
                        open_deliv["slide_diff_report_json"] = canonical["slide_diff_report_json"]
                        open_deliv["slide_diff_report_md"] = canonical.get("slide_diff_report_md")
                    if canonical.get("version_ledger_json"):
                        open_deliv["version_ledger_json"] = canonical["version_ledger_json"]
                    target[k] = {dk: dv for dk, dv in open_deliv.items() if dv is not None}
                    _mark_tree_authoritative(target[k], ptr, auth_ptrs)
                    continue
                elif view["allows_extra"] and kl in {"presentation_summary", "deck_summary"}:
                    open_sum = {
                        "mode": canonical.get("mode", "build"),
                        "slide_count": canonical.get("slide_count", 0),
                        "renderer_used": canonical.get("renderer_used", ""),
                        "native_office_render_verified": canonical.get("native_office_render_verified", False),
                        "evidence_coverage_ratio": canonical.get("evidence_coverage_ratio", 0.0),
                        "slides": canonical.get("slides_outline", []),
                    }
                    target[k] = open_sum
                    _mark_tree_authoritative(open_sum, ptr, auth_ptrs)
                    continue

    if prop_schemas:
        _project_object_fields(payload, prop_schemas, "$")
    elif spec.get("allows_extra_top_keys", True):
        # Unspecified or prose contract: populate clean standard deliverables & presentation_summary
        payload["case_id"] = spec["case_id"]
        payload["deliverables"] = {
            k: v
            for k, v in {
                "editable_pptx": canonical.get("presentation_pptx"),
                "rendered_pdf": canonical.get("presentation_pdf"),
                "slide_previews_png": canonical.get("preview_pngs", []),
                "contact_sheet_png": canonical.get("contact_sheet_png"),
                "slide_evidence_map": canonical.get("slide_evidence_map"),
                "slide_diff_report_json": canonical.get("slide_diff_report_json"),
                "slide_diff_report_md": canonical.get("slide_diff_report_md"),
                "version_ledger_json": canonical.get("version_ledger_json"),
            }.items()
            if v not in (None, "")
        }
        payload["presentation_summary"] = {
            "mode": canonical.get("mode", "build"),
            "slide_count": canonical.get("slide_count", 0),
            "audience": canonical.get("audience"),
            "duration_minutes": canonical.get("duration_minutes"),
            "language": canonical.get("language"),
            "renderer_used": canonical.get("renderer_used", ""),
            "native_office_render_verified": canonical.get("native_office_render_verified", False),
            "evidence_coverage_ratio": canonical.get("evidence_coverage_ratio", 0.0),
            "slides": canonical.get("slides_outline", []),
        }
        if isinstance(canonical.get("sources"), list):
            payload["sources"] = canonical["sources"]
        if isinstance(canonical.get("uncertainty"), list):
            payload["uncertainty"] = canonical["uncertainty"]
        _mark_tree_authoritative(payload, "$", auth_ptrs)

    return payload, auth_ptrs


def inspect_case_contract(case_path: Path | None, explicit_case_id: str | None = None) -> dict[str, Any]:
    case_data: dict[str, Any] = {}
    parse_err: str | None = None
    case_file_present = bool(case_path and case_path.is_file())
    if case_file_present and case_path is not None:
        try:
            loaded = json.loads(case_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                case_data = loaded
            else:
                parse_err = f"case.json root must be JSON object, got {type(loaded).__name__}"
        except Exception as exc:
            parse_err = f"Invalid JSON in {case_path}: {exc}"
    elif case_path is not None and str(case_path) not in {"/input/case.json", "\\input\\case.json"} and not case_path.exists():
        parse_err = f"Explicitly requested case file not found: {case_path}"

    case_id: Any = case_data.get("case_id", case_data.get("id", explicit_case_id or "standalone-ppt-case"))
    raw_contract = case_data.get("output_contract")
    contract_kind = "unspecified"
    required_keys: list[str] = []
    initial_fields: dict[str, Any] = {}
    property_schemas: dict[str, Any] = {}
    status_enum: list[str] | None = None
    allows_extra = True
    contract_schema_errors: list[str] = []

    if isinstance(raw_contract, bool):
        contract_kind = "json_schema"
        allows_extra = bool(raw_contract)
        if raw_contract is False:
            contract_schema_errors.append("Root output_contract is boolean false (unsatisfiable schema).")
    elif isinstance(raw_contract, dict):
        has_schema_kw = any(k in raw_contract for k in JSON_SCHEMA_KEYWORDS)
        if has_schema_kw:
            contract_kind = "json_schema"
            obj_view = _effective_object_view(raw_contract, raw_contract)
            contract_schema_errors.extend(
                [f"Unresolved $ref in output_contract: {r}" for r in obj_view["unresolved_refs"]]
            )
            allows_extra = obj_view["allows_extra"]
            property_schemas = obj_view["properties"]
            for k, sub in property_schemas.items():
                initial_fields[k] = _default_for_schema(sub, raw_contract)
                sub_d = _deref_schema(sub, raw_contract)
                if k == "status" and isinstance(sub_d, dict) and isinstance(sub_d.get("enum"), list):
                    status_enum = [x for x in sub_d["enum"] if isinstance(x, str)]
            required_keys = list(obj_view["required"])
            for rk in required_keys:
                if rk not in initial_fields:
                    initial_fields[rk] = _default_for_schema(property_schemas.get(rk, {}), raw_contract)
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
                        []
                        if ("list" in tl or "array" in tl)
                        else (
                            {}
                            if ("dict" in tl or "object" in tl)
                            else (False if "bool" in tl else (0 if ("int" in tl or "num" in tl or "float" in tl) else ""))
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
    elif isinstance(raw_contract, str) and raw_contract.strip():
        contract_kind = "prose"

    task_md = ""
    cands = ([case_path.parent / "task.md"] if case_file_present and case_path is not None else []) + [
        Path("/input/task.md"),
        Path("task.md"),
        Path("/app/work/task.md"),
    ]
    for tc in cands:
        if tc.is_file():
            task_md = tc.read_text(encoding="utf-8", errors="replace")
            break

    resources_info = load_resources_manifest([case_path.parent] if case_file_present and case_path is not None else None)
    resolved_ctx = resolve_frozen_case_context(case_data, task_md, case_path if case_file_present else None, resources_info)
    if parse_err:
        resolved_ctx["warnings"].insert(0, parse_err)

    return {
        "case_file_present": case_file_present,
        "case_data": case_data,
        "case_parse_error": parse_err,
        "contract_schema_errors": contract_schema_errors,
        "case_id": case_id,
        "contract_kind": contract_kind,
        "raw_contract": raw_contract,
        "required_keys": required_keys,
        "initial_fields": initial_fields,
        "property_schemas": property_schemas,
        "status_enum": status_enum,
        "allows_extra_top_keys": allows_extra,
        "task_md": task_md,
        "resources": resources_info,
        "tools": resources_info.get("tools", {}),
        "discovered_assets": resolved_ctx["discovered_assets"],
        "resolved_context": resolved_ctx,
    }


def can_write_key(key: str, spec: dict[str, Any]) -> bool:
    return (
        bool(spec.get("allows_extra_top_keys", True))
        or (key in spec.get("initial_fields", {}))
        or (key in spec.get("required_keys", []))
    )


def choose_status(desired: str, status_enum: list[str] | None) -> tuple[str, bool]:
    """Return `(chosen_status, unrepresentable_non_success)`."""
    success_tokens = {"success", "completed", "ok", "done", "complete", "passed"}
    if not status_enum:
        return desired, False
    if desired in status_enum:
        return desired, False
    syn = {
        "partial": ["partial", "partially_completed", "incomplete", "in_progress", "pending", "warning", "needs_review", "unverifiable"],
        "success": ["success", "completed", "ok", "done", "complete", "passed"],
        "unverifiable": ["unverifiable", "cannot_determine", "partial", "incomplete", "failed", "error"],
        "failed": ["failed", "error", "unverifiable", "partial", "incomplete"],
    }
    for c in syn.get(desired, [desired]):
        if c in status_enum:
            return c, False
    if desired.lower() not in success_tokens:
        for v in status_enum:
            if v.lower() not in success_tokens:
                return v, False
        return status_enum[0], True
    return status_enum[0], False


def _find_unresolved_fields(
    payload: dict[str, Any],
    spec: dict[str, Any],
    authoritative_ptrs: set[str] | None = None,
) -> list[str]:
    """Recursively locate required JSON Pointers that lack authoritative values or fail emptiness/minItems."""
    meta_keys = {"case_id", "status", "sources", "uncertainty", "change_records"}
    prop_schemas = spec.get("property_schemas", {})
    root_schema = spec.get("raw_contract") if isinstance(spec.get("raw_contract"), dict) else {}
    unresolved: list[str] = []

    def _check_node(val: Any, schema: Any, ptr: str, key_name: str, is_required: bool) -> None:
        if key_name in meta_keys and ptr.count("/") == 1:
            return
        deref = _deref_schema(schema, root_schema) if isinstance(schema, dict) else {}
        if isinstance(deref, dict) and "const" in deref:
            return

        is_auth = True if authoritative_ptrs is None else (ptr in authoritative_ptrs)

        if val is None:
            allows_null = isinstance(deref, dict) and (
                deref.get("type") == "null" or (isinstance(deref.get("type"), list) and "null" in deref["type"])
            )
            if is_required and not (allows_null and is_auth):
                unresolved.append(ptr)
            return

        if isinstance(val, str):
            min_len = deref.get("minLength", 1) if isinstance(deref, dict) else 1
            if is_required and (not is_auth or (val.strip() == "" and min_len > 0)):
                unresolved.append(ptr)
            return

        if isinstance(val, (bool, int, float)):
            if is_required and not is_auth:
                unresolved.append(ptr)
            return

        if isinstance(val, list):
            min_items = deref.get("minItems", 0) if isinstance(deref, dict) else 0
            if is_required and not is_auth and len(val) == 0:
                unresolved.append(ptr)
                return
            if isinstance(min_items, int) and len(val) < min_items:
                unresolved.append(f"{ptr}(minItems={min_items})")
                return
            item_sch = deref.get("items") if isinstance(deref, dict) else None
            if isinstance(item_sch, dict):
                for idx, elem in enumerate(val):
                    _check_node(elem, item_sch, f"{ptr}/{idx}", f"{idx}", True)
            return

        if isinstance(val, dict):
            if isinstance(deref, dict) and (_is_object_like_schema(deref) or "allOf" in deref or "oneOf" in deref or "anyOf" in deref):
                view = _effective_object_view(deref, root_schema)
                req_sub = set(view["required"])
                sub_props = view["properties"]
                if is_required and not req_sub and not sub_props and len(val) == 0 and not is_auth:
                    unresolved.append(ptr)
                    return
                for srk in view["required"]:
                    c_ptr = f"{ptr}/{_escape_ptr_token(srk)}"
                    if srk not in val:
                        unresolved.append(c_ptr)
                    else:
                        _check_node(val[srk], sub_props.get(srk, {}), c_ptr, srk, True)
                for ok, ov in val.items():
                    if ok not in req_sub and ok in sub_props and isinstance(ov, (dict, list)):
                        _check_node(ov, sub_props[ok], f"{ptr}/{_escape_ptr_token(ok)}", ok, False)
            elif is_required and len(val) == 0 and not is_auth:
                unresolved.append(ptr)

    for rk in spec["required_keys"]:
        ptr = f"$/{_escape_ptr_token(rk)}"
        if rk not in payload:
            unresolved.append(ptr)
        else:
            _check_node(payload[rk], prop_schemas.get(rk, {}), ptr, rk, True)

    return list(dict.fromkeys(unresolved))


def _append_bounded_change_record(
    existing_records: Any,
    stage: str,
    detail: str,
    prop_schema: Any,
    root_schema: Any,
) -> Any:
    recs = list(existing_records) if isinstance(existing_records, list) else []
    new_rec = {"timestamp": utc_now_iso(), "stage": stage, "detail": detail}
    # Idempotence on repeated finalize: update trailing record of same stage instead of unbounded growth
    if recs and isinstance(recs[-1], dict) and recs[-1].get("stage") == stage and stage == "finalize":
        recs[-1] = new_rec
    elif recs and isinstance(recs[-1], str) and stage == "finalize" and recs[-1].startswith("[finalize]"):
        recs[-1] = f"[finalize] {detail}"
    else:
        recs.append(new_rec)
    return _coerce_value_to_schema(recs, prop_schema, root_schema)


def init_checkpoint(
    spec: dict[str, Any],
    result_path: Path,
    note: str = "Initial partial contract checkpoint.",
) -> dict[str, Any]:
    payload: dict[str, Any] = copy.deepcopy(spec["initial_fields"])
    prop_schemas = spec.get("property_schemas", {})
    root_schema = spec.get("raw_contract") if isinstance(spec.get("raw_contract"), dict) else {}

    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
    elif not spec.get("allows_extra_top_keys", True):
        print("WARNING: Closed output_contract omits 'case_id' property.", file=sys.stderr)

    unrep_partial = False
    if can_write_key("status", spec):
        chosen, unrep_partial = choose_status("partial", spec.get("status_enum"))
        payload["status"] = chosen

    for list_key in ("sources", "uncertainty", "change_records"):
        if not can_write_key(list_key, spec):
            continue
        k_schema = _deref_schema(prop_schemas.get(list_key), root_schema)
        declared_type = k_schema.get("type") if isinstance(k_schema, dict) else "array"
        if declared_type in ("array", None) and not isinstance(payload.get(list_key), list):
            payload[list_key] = []

    init_uncertainties: list[dict[str, Any]] = []
    if spec.get("case_parse_error"):
        init_uncertainties.append({"issue_type": "invalid_case_json", "detail": str(spec["case_parse_error"])})
    for r_conf in spec["resolved_context"].get("role_conflicts", []):
        init_uncertainties.append({"issue_type": "role_declaration_conflict", "detail": str(r_conf)})

    if unrep_partial:
        # Never write a misleading `success` result.json on an unrepresentable partial checkpoint; save recovery checkpoint instead
        rec_path = (
            Path("/app/work/recovery_checkpoint.json")
            if Path("/app/work").is_dir()
            else (result_path.parent / ".recovery_checkpoint.json")
        )
        init_uncertainties.append({
            "issue_type": "status_enum_unrepresentable_partial",
            "detail": f"Closed status enum {spec.get('status_enum')} cannot represent partial initialization.",
        })
        atomic_write_json(rec_path, {"stage": "init_checkpoint", "uncertainties": init_uncertainties, "candidate_payload": payload})
        return payload

    if init_uncertainties and can_write_key("uncertainty", spec):
        payload["uncertainty"] = _coerce_value_to_schema(init_uncertainties, prop_schemas.get("uncertainty"), root_schema)

    if can_write_key("change_records", spec):
        payload["change_records"] = _append_bounded_change_record([], "init_checkpoint", note, prop_schemas.get("change_records"), root_schema)

    atomic_write_json(result_path, payload)
    return payload


def set_json_pointer(doc: dict[str, Any], pointer: str, value: Any) -> str:
    """Set JSON Pointer `/a/b/0` on `doc` and return normalized `$/a/b/0` pointer."""
    clean_ptr = pointer[1:] if pointer.startswith("$") else pointer
    if not clean_ptr or clean_ptr == "/":
        if isinstance(value, dict):
            doc.update(value)
        return "$"
    parts = [p.replace("~1", "/").replace("~0", "~") for p in clean_ptr.lstrip("/").split("/")]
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
    return "$/" + "/".join(_escape_ptr_token(p) for p in parts)


def load_persisted_run_manifest(output_root: Path, explicit_manifest: Path | None = None) -> dict[str, Any] | None:
    candidates: list[Path] = []
    if explicit_manifest is not None:
        candidates.append(explicit_manifest)
    candidates.extend([
        output_root / ".run_manifest.json",
        output_root.parent / "work" / "run_manifest.json",
        output_root.parent / ".run_manifest.json",
        Path("/app/work/run_manifest.json"),
    ])
    for cand in candidates:
        if cand.is_file():
            try:
                loaded = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
            except Exception:
                continue
    return None


def finalize_result(
    case_path: Path | None,
    result_path: Path,
    patch_path: Path | None = None,
    output_root: Path | None = None,
    canonical_run: dict[str, Any] | None = None,
    recovery_checkpoint_path: Path | None = None,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Project canonical run + human patches ONCE into contract schema, derive honest status, and persist."""
    spec = inspect_case_contract(case_path)
    out_dir = (output_root or result_path.parent).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    root_schema = spec.get("raw_contract")
    prop_schemas = spec.get("property_schemas", {})
    state_sidecar = out_dir / ".contract_state.json"

    # 1. Resolve authoritative canonical_run (passed directly or persisted in run_manifest.json)
    persisted_manifest = load_persisted_run_manifest(out_dir, manifest_path)
    active_canonical = canonical_run
    if active_canonical is None and isinstance(persisted_manifest, dict) and isinstance(persisted_manifest.get("canonical_run"), dict):
        active_canonical = copy.deepcopy(persisted_manifest["canonical_run"])

    # Load prior sidecar state (authoritative pointers + change_records history + human patches from same revision)
    prior_state: dict[str, Any] = {}
    if state_sidecar.is_file():
        try:
            prior_state = json.loads(state_sidecar.read_text(encoding="utf-8"))
        except Exception:
            prior_state = {}

    cur_rev_id = (
        str(active_canonical.get("revision_id") or active_canonical.get("pptx_sha256") or "")
        if isinstance(active_canonical, dict)
        else str(prior_state.get("revision_id") or "")
    )
    same_revision = bool(cur_rev_id and cur_rev_id == prior_state.get("revision_id"))

    # Read existing result.json ONLY if no canonical_run exists, or to carry change_records history on same revision
    existing_disk_payload: dict[str, Any] | None = None
    previous_valid_same_rev: dict[str, Any] | None = None
    if result_path.is_file():
        try:
            loaded_disk = json.loads(result_path.read_text(encoding="utf-8"))
            if isinstance(loaded_disk, dict):
                existing_disk_payload = loaded_disk
                if (
                    same_revision
                    and spec["contract_kind"] == "json_schema"
                    and not validate_against_schema(loaded_disk, root_schema, root_schema)
                ):
                    previous_valid_same_rev = copy.deepcopy(loaded_disk)
        except Exception:
            existing_disk_payload = None

    # 2. Direct single-pass projection from canonical_run (never polluted by stale previous builds!)
    if isinstance(active_canonical, dict):
        payload, auth_ptrs = project_canonical_to_contract(active_canonical, spec)
        # Re-apply persisted human patches if finalizing the exact same revision again
        if same_revision and isinstance(prior_state.get("human_patches"), list):
            for hp in prior_state["human_patches"]:
                if isinstance(hp, dict) and hp.get("path"):
                    norm_p = set_json_pointer(payload, str(hp["path"]), copy.deepcopy(hp["value"]))
                    _mark_tree_authoritative(hp["value"], norm_p, auth_ptrs)
    else:
        payload = copy.deepcopy(existing_disk_payload) if isinstance(existing_disk_payload, dict) else copy.deepcopy(spec["initial_fields"])
        for k, dv in spec["initial_fields"].items():
            if k not in payload:
                payload[k] = copy.deepcopy(dv)
        auth_ptrs = set(prior_state.get("authoritative_pointers", ["$"]))

    # Carry existing change_records array from disk/sidecar before bounded update
    prior_change_records = (
        existing_disk_payload.get("change_records", [])
        if isinstance(existing_disk_payload, dict) and isinstance(existing_disk_payload.get("change_records"), list)
        else []
    )

    # 3. Apply human patch file (`--patch-if-present`)
    requested_patch_status: str | None = None
    recorded_human_patches: list[dict[str, Any]] = list(prior_state.get("human_patches", [])) if same_revision else []

    if patch_path and patch_path.is_file():
        pdata = json.loads(patch_path.read_text(encoding="utf-8"))
        if isinstance(pdata, dict):
            if isinstance(pdata.get("canonical_run"), dict):
                active_canonical = copy.deepcopy(pdata["canonical_run"])
                payload, auth_ptrs = project_canonical_to_contract(active_canonical, spec)
                cur_rev_id = str(active_canonical.get("revision_id") or active_canonical.get("pptx_sha256") or "")
            if isinstance(pdata.get("patches"), list):
                for entry in pdata["patches"]:
                    if isinstance(entry, dict) and entry.get("path"):
                        ptr = str(entry["path"])
                        if ptr in ("/status", "status", "$/status"):
                            requested_patch_status = str(entry.get("value", ""))
                        elif ptr not in ("/case_id", "case_id", "$/case_id"):
                            norm_p = set_json_pointer(payload, ptr, entry.get("value"))
                            _mark_tree_authoritative(entry.get("value"), norm_p, auth_ptrs)
                            recorded_human_patches.append({"path": ptr, "value": entry.get("value")})
            else:
                for k, v in pdata.items():
                    if k in ("case_id", "_note", "canonical_run"):
                        continue
                    if k == "status":
                        requested_patch_status = str(v)
                        continue
                    if can_write_key(k, spec):
                        ptr = f"$/{_escape_ptr_token(k)}"
                        if isinstance(payload.get(k), dict) and isinstance(v, dict):
                            merged_sub = copy.deepcopy(payload[k])
                            for sk, sv in v.items():
                                merged_sub[sk] = sv
                                _mark_tree_authoritative(sv, f"{ptr}/{_escape_ptr_token(sk)}", auth_ptrs)
                            payload[k] = merged_sub
                            auth_ptrs.add(ptr)
                        else:
                            payload[k] = v
                            _mark_tree_authoritative(v, ptr, auth_ptrs)
                        recorded_human_patches.append({"path": f"/{_escape_ptr_token(k)}", "value": v})

    # 4. Coerce all declared properties to target schema & prune disallowed extra top-level keys
    for pk, psub in prop_schemas.items():
        if pk in payload:
            payload[pk] = _coerce_value_to_schema(payload[pk], psub, root_schema)

    if not spec["allows_extra_top_keys"]:
        allowed = set(spec["initial_fields"].keys()) | set(spec["required_keys"])
        for k in list(payload.keys()):
            if k not in allowed:
                del payload[k]

    if can_write_key("case_id", spec):
        payload["case_id"] = spec["case_id"]
        auth_ptrs.add("$/case_id")

    # 5. Compute unresolved required JSON Pointers & active blockers
    unresolved = _find_unresolved_fields(payload, spec, auth_ptrs)

    active_blockers: list[str] = []
    if spec.get("case_parse_error"):
        active_blockers.append(f"case_parse_error: {spec['case_parse_error']}")
    for c_err in spec.get("contract_schema_errors", []):
        active_blockers.append(f"contract_schema_error: {c_err}")
    for r_conf in spec["resolved_context"].get("role_conflicts", []):
        active_blockers.append(f"role_conflict: {r_conf}")
    if isinstance(active_canonical, dict):
        for blk in active_canonical.get("blockers", []) or []:
            if str(blk).strip():
                active_blockers.append(str(blk).strip())
    if unresolved:
        active_blockers.append(f"unresolved_required_fields: {unresolved}")

    # 6. Derive authoritative status from active_blockers (never allowing patch to force false success, and upgrading resolved retries!)
    success_tokens = {"success", "completed", "ok", "done", "complete", "passed"}
    if active_blockers:
        if requested_patch_status and requested_patch_status.lower() in {"failed", "error", "unverifiable"}:
            derived_desired_status = requested_patch_status.lower()
        elif isinstance(active_canonical, dict) and str(active_canonical.get("status", "")).lower() in {"failed", "error"}:
            derived_desired_status = "failed"
        else:
            derived_desired_status = "partial"
    else:
        if requested_patch_status and requested_patch_status.lower() not in success_tokens:
            derived_desired_status = requested_patch_status
        else:
            derived_desired_status = "success"

    extra_uncertainties: list[dict[str, Any]] = []
    if requested_patch_status and requested_patch_status.lower() in success_tokens and active_blockers:
        extra_uncertainties.append({
            "issue_type": "blocked_status_override",
            "detail": f"Ignored requested '{requested_patch_status}' status because active blockers remain: {active_blockers}",
        })
    if unresolved:
        extra_uncertainties.append({
            "issue_type": "unresolved_required_fields",
            "fields": unresolved,
            "detail": f"Required contract JSON Pointers unresolved: {unresolved}",
        })

    unrepresentable_status = False
    if can_write_key("status", spec):
        chosen_st, unrepresentable_status = choose_status(derived_desired_status, spec.get("status_enum"))
        payload["status"] = chosen_st
        auth_ptrs.add("$/status")
        if unrepresentable_status:
            active_blockers.append(
                f"unrepresentable_status: '{derived_desired_status}' cannot be represented in enum {spec.get('status_enum')}"
            )

    if extra_uncertainties and can_write_key("uncertainty", spec):
        cur_unc = list(payload.get("uncertainty")) if isinstance(payload.get("uncertainty"), list) else []
        existing_types = {u.get("issue_type") for u in cur_unc if isinstance(u, dict)}
        for eu in extra_uncertainties:
            if eu["issue_type"] in existing_types:
                cur_unc = [eu if (isinstance(u, dict) and u.get("issue_type") == eu["issue_type"]) else u for u in cur_unc]
            else:
                cur_unc.append(eu)
        payload["uncertainty"] = _coerce_value_to_schema(cur_unc, prop_schemas.get("uncertainty"), root_schema)
        _mark_tree_authoritative(payload["uncertainty"], "$/uncertainty", auth_ptrs)

    if can_write_key("change_records", spec):
        detail_msg = f"Finalized result.json (contract={spec['contract_kind']}, status={payload.get('status', derived_desired_status)}, blockers={len(active_blockers)})."
        payload["change_records"] = _append_bounded_change_record(
            prior_change_records,
            "finalize",
            detail_msg,
            prop_schemas.get("change_records"),
            root_schema,
        )
        _mark_tree_authoritative(payload["change_records"], "$/change_records", auth_ptrs)

    # 7. Final schema validation & coherent publication
    schema_errors: list[str] = list(spec.get("contract_schema_errors", []))
    if spec["contract_kind"] == "json_schema":
        schema_errors.extend(validate_against_schema(payload, root_schema, root_schema))

    rec_path = recovery_checkpoint_path or (
        Path("/app/work/recovery_checkpoint.json")
        if Path("/app/work").is_dir()
        else (out_dir / ".recovery_checkpoint.json")
    )

    if schema_errors or unrepresentable_status:
        atomic_write_json(
            rec_path,
            {
                "timestamp": utc_now_iso(),
                "revision_id": cur_rev_id,
                "active_blockers": active_blockers,
                "unresolved_required_fields": unresolved,
                "schema_errors": schema_errors,
                "unrepresentable_status": unrepresentable_status,
                "candidate_payload": payload,
            },
        )
        if previous_valid_same_rev is not None and not unrepresentable_status:
            atomic_write_json(result_path, previous_valid_same_rev)
            return {
                "status": "schema_conflict_kept_same_revision_valid",
                "published_status": previous_valid_same_rev.get("status"),
                "result_path": str(result_path),
                "recovery_checkpoint": str(rec_path),
                "case_id": spec["case_id"],
                "revision_id": cur_rev_id,
                "contract_kind": spec["contract_kind"],
                "active_blockers": active_blockers,
                "unresolved_required_fields": unresolved,
                "schema_errors": schema_errors,
            }
        return {
            "status": "unrepresentable_partial_checkpointed" if unrepresentable_status else "schema_validation_failed",
            "published_status": None,
            "result_path": str(result_path),
            "recovery_checkpoint": str(rec_path),
            "case_id": spec["case_id"],
            "revision_id": cur_rev_id,
            "contract_kind": spec["contract_kind"],
            "active_blockers": active_blockers,
            "unresolved_required_fields": unresolved,
            "schema_errors": schema_errors,
        }

    atomic_write_json(result_path, payload)
    atomic_write_json(
        state_sidecar,
        {
            "revision_id": cur_rev_id,
            "authoritative_pointers": sorted(auth_ptrs),
            "human_patches": recorded_human_patches,
            "updated_at": utc_now_iso(),
        },
    )
    return {
        "status": "finalized" if not active_blockers else "saved_partial_with_blockers",
        "published_status": payload.get("status", derived_desired_status),
        "result_path": str(result_path),
        "case_id": spec["case_id"],
        "revision_id": cur_rev_id,
        "contract_kind": spec["contract_kind"],
        "active_blockers": active_blockers,
        "unresolved_required_fields": unresolved,
        "schema_errors": schema_errors,
    }


def dump_frozen_context(spec: dict[str, Any], dump_path: Path | None = None) -> dict[str, Any]:
    rctx = spec["resolved_context"]
    ctx_payload = {
        "case_id": spec["case_id"],
        "case_file_present": spec["case_file_present"],
        "case_parse_error": spec["case_parse_error"],
        "contract_schema_errors": spec["contract_schema_errors"],
        "mode": rctx["mode"],
        "rebind_template_required": rctx["rebind_template_required"],
        "template_pptx": rctx["template_pptx"],
        "starting_deck_pptx": rctx["starting_deck_pptx"],
        "role_resolution_sources": rctx["role_resolution_sources"],
        "role_conflicts": rctx["role_conflicts"],
        "frozen_constraints": rctx["frozen_constraints"],
        "contract_kind": spec["contract_kind"],
        "required_keys": spec["required_keys"],
        "allows_extra_top_keys": spec["allows_extra_top_keys"],
        "raw_output_contract": spec["raw_contract"],
        "tools": spec["tools"],
        "resources": spec["resources"],
        "discovered_assets": spec["discovered_assets"],
        "input_hashes": rctx["input_hashes"],
        "warnings": rctx["warnings"],
    }
    if dump_path is not None:
        atomic_write_json(dump_path, ctx_payload)
    return ctx_payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Academic PPT Harbor contract guard v4.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("init")
    p1.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p1.add_argument("--result", type=Path, required=True)
    p1.add_argument("--dump-context", type=Path, required=False, default=None)

    p2 = sub.add_parser("finalize")
    p2.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p2.add_argument("--result", type=Path, required=True)
    p2.add_argument("--patch-if-present", type=Path, required=False, default=None)
    p2.add_argument("--output-root", type=Path, required=False, default=None)
    p2.add_argument("--manifest", type=Path, required=False, default=None)
    p2.add_argument("--strict-exit", action="store_true", help="Return non-zero if blockers, unresolved fields, or schema errors remain")

    args = ap.parse_args()
    if args.cmd == "init":
        spec = inspect_case_contract(args.case)
        init_checkpoint(spec, args.result)
        ctx_payload = dump_frozen_context(spec, args.dump_context)
        has_fatal = bool(spec["case_parse_error"] or spec["contract_schema_errors"] or ctx_payload["role_conflicts"])
        print(
            json.dumps(
                {
                    "status": "error" if has_fatal else "initialized",
                    "case_id": spec["case_id"],
                    "case_file_present": spec["case_file_present"],
                    "case_parse_error": spec["case_parse_error"],
                    "mode": ctx_payload["mode"],
                    "rebind_template_required": ctx_payload["rebind_template_required"],
                    "template_pptx": ctx_payload["template_pptx"],
                    "starting_deck_pptx": ctx_payload["starting_deck_pptx"],
                    "role_conflicts": ctx_payload["role_conflicts"],
                    "frozen_constraints": ctx_payload["frozen_constraints"],
                    "discovered_assets": ctx_payload["discovered_assets"],
                    "tools": ctx_payload["tools"],
                    "warnings": ctx_payload["warnings"],
                },
                ensure_ascii=False,
            )
        )
        return 1 if has_fatal else 0

    if args.cmd == "finalize":
        res = finalize_result(
            args.case,
            args.result,
            args.patch_if_present,
            args.output_root,
            manifest_path=args.manifest,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if args.strict_exit and (res["active_blockers"] or res["unresolved_required_fields"] or res["schema_errors"]):
            return 1
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
