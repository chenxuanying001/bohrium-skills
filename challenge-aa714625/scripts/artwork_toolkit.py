#!/usr/bin/env python3
"""Harbor & standalone orchestrator for S06 scientific artwork export and preflight verification.

Supports:
1. Single-case Harbor containers (`/input/case.json` + `<要求.json>` + `<作图脚本.py>`).
2. Multi-case Harbor containers (`cases`/`tasks` list in `case.json` or paired case subdirectories).
3. Automatic AST validation of `def make_figure()` scripts and schema-validated `<要求.json>`.
4. Automatic staging of runnable `/app/work/export_artwork.py` launcher.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path = [
    p for p in sys.path if Path(p or ".").resolve() not in (SKILL_ROOT.resolve(), SCRIPTS_DIR.resolve())
]
sys.path.insert(0, str(SKILL_ROOT))

from export_artwork import build_harbor_patch, run_export_pipeline
from scripts.contract_guard import (
    atomic_write_json,
    can_write_key,
    choose_status,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    load_resources_manifest,
)
from scripts.spec_parser import parse_spec_dict


def _is_skill_internal_file(p: Path) -> bool:
    try:
        rp = p.resolve()
        return rp == SKILL_ROOT.resolve() or SKILL_ROOT.resolve() in rp.parents
    except Exception:
        return False


def _score_requirements_json(p: Path) -> int:
    if not p.is_file() or p.suffix.lower() != ".json" or _is_skill_internal_file(p):
        return 0
    if p.name in ("case.json", "result.json", "preflight.json", "agent_patch.json"):
        return 0
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return 0
        if "case_id" in data and "output_contract" in data:
            return 0
        strong_keys = {"file_name", "filename", "output_file", "target_file"}
        spec_keys = {
            "format", "file_format", "output_format", "target_format",
            "dpi", "min_dpi", "resolution", "width_mm", "height_mm",
            "width_cm", "height_cm", "width_in", "height_in", "width_pt", "height_pt",
            "dimensions", "physical_size", "size_mm", "size_cm", "size_in",
            "color_mode", "colorspace", "compression", "tiff_compression",
            "min_linewidth_pt", "embed_fonts",
        }
        hits = len(spec_keys & set(data.keys()))
        has_fname = bool(strong_keys & set(data.keys()))
        if not has_fname and hits == 0:
            # Check nested sections
            for v in data.values():
                if isinstance(v, dict):
                    hits += len(spec_keys & set(v.keys()))
                    has_fname = has_fname or bool(strong_keys & set(v.keys()))
        if not has_fname and hits == 0:
            return 0
        parse_spec_dict(data)
        return (50 if has_fname else 0) + 10 * hits
    except Exception:
        return 0


def _score_plot_script(p: Path) -> int:
    if not p.is_file() or p.suffix.lower() != ".py" or _is_skill_internal_file(p):
        return 0
    if p.name in ("export_artwork.py", "artwork_toolkit.py", "contract_guard.py", "package_audit.py", "self_benchmark.py"):
        return 0
    try:
        src = p.read_text(encoding="utf-8-sig", errors="replace")
        tree = ast.parse(src, filename=str(p))
        fn_names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        if "make_figure" in fn_names:
            return 100
        if "create_figure" in fn_names or "plot" in fn_names:
            return 60
        if "matplotlib" in src or "plt." in src:
            return 20
    except Exception:
        pass
    return 0


def _resolve_path_hint(val: str, search_roots: list[Path], manifest_map: dict[str, str]) -> Path | None:
    s = val.strip()
    if not s:
        return None
    if s in manifest_map and Path(manifest_map[s]).is_file():
        return Path(manifest_map[s]).resolve()
    p = Path(s)
    if p.is_absolute() and p.is_file():
        return p.resolve()
    for root in search_roots:
        cand = root / p
        if cand.is_file():
            return cand.resolve()
        cand_base = root / p.name
        if cand_base.is_file():
            return cand_base.resolve()
    return None


def discover_case_tasks(case_path: Path, work_dir: Path, default_output_dir: Path) -> list[dict[str, Path]]:
    """Discover one or multiple (spec_path, script_path, target_out_dir) tasks for a Harbor run."""
    base_dir = case_path.parent if case_path.is_file() else Path("/input")
    search_roots = [base_dir, Path("/input"), Path("/app/input")]
    case_data: dict[str, Any] = {}
    if case_path.is_file():
        try:
            loaded = json.loads(case_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                case_data = loaded
        except Exception:
            pass

    res_manifest = load_resources_manifest([base_dir / "environment", base_dir])
    mmap = res_manifest.get("resolved_paths", {})

    def destination(raw):
        p=Path(raw)
        dest=(p if p.is_absolute() else default_output_dir/p).resolve()
        if dest.is_relative_to(default_output_dir.resolve()):
            return dest
        return default_output_dir
    explicit_global_out = default_output_dir
    for out_k in ("output_dir", "export_dir", "target_dir"):
        if isinstance(case_data.get(out_k), str) and case_data[out_k].strip():
            explicit_global_out = destination(case_data[out_k].strip())

    # 1. Check explicit multi-task array in case.json (`cases` / `tasks` / `items`)
    tasks: list[dict[str, Path]] = []
    for list_key in ("cases", "tasks", "subcases", "exports", "items"):
        raw_list = case_data.get(list_key)
        if isinstance(raw_list, list) and raw_list:
            for idx, entry in enumerate(raw_list):
                if not isinstance(entry, dict):
                    continue
                sp: Path | None = None
                py: Path | None = None
                for sk in ("requirements_json", "requirements", "spec", "spec_path", "config", "config_path", "req_json"):
                    v = entry.get(sk)
                    if isinstance(v, str):
                        sp = _resolve_path_hint(v, search_roots, mmap)
                        if sp:
                            break
                    elif isinstance(v, dict):
                        sp = work_dir / f"extracted_spec_{idx:02d}.json"
                        atomic_write_json(sp, v)
                        break
                for pk in ("plot_script", "plot_script_py", "script", "script_path", "figure_script", "py_path"):
                    v = entry.get(pk)
                    if isinstance(v, str):
                        py = _resolve_path_hint(v, search_roots, mmap)
                        if py:
                            break
                sub_out = explicit_global_out
                for ok in ("output_dir", "export_dir", "target_dir"):
                    if isinstance(entry.get(ok), str) and entry[ok].strip():
                        sub_out = destination(entry[ok].strip())
                if sp and py:
                    tasks.append({"spec_path": sp, "script_path": py, "output_dir": sub_out})
            if tasks:
                if len(tasks) != len(raw_list):
                    raise ValueError(f"Only {len(tasks)} of {len(raw_list)} requested exports resolve to an input pair. Review {list_key}.")
                return tasks

    # 2. Check explicit top-level role keys in case.json (and nested `input`/`inputs`/`materials` dicts)
    spec_role_keys = (
        "requirements_json", "requirements_path", "requirements_file",
        "spec_json", "spec_path", "spec_file", "config_json", "config_path", "req_json",
    )
    script_role_keys = (
        "plot_script_py", "plot_script", "plot_path", "script_path",
        "script_file", "figure_script", "plotting_script", "make_figure_script",
    )
    explicit_sp: Path | None = None
    explicit_py: Path | None = None

    for container in (case_data, case_data.get("input"), case_data.get("inputs"), case_data.get("materials")):
        if not isinstance(container, dict):
            continue
        if explicit_sp is None:
            for sk in spec_role_keys:
                if isinstance(container.get(sk), str):
                    cand = _resolve_path_hint(container[sk], search_roots, mmap)
                    if cand and _score_requirements_json(cand) > 0:
                        explicit_sp = cand
                        break
        if explicit_py is None:
            for pk in script_role_keys:
                if isinstance(container.get(pk), str):
                    cand = _resolve_path_hint(container[pk], search_roots, mmap)
                    if cand and _score_plot_script(cand) > 0:
                        explicit_py = cand
                        break

    # Embedded inline spec dict in case.json takes precedence before generic directory scan
    if explicit_sp is None:
        for part in (case_data,case_data.get("input"),case_data.get("inputs"),case_data.get("materials")):
            if not isinstance(part,dict):
                continue
            candidates = [part.get(k) for k in ("requirements","spec","export_spec","artwork_spec","config","requirements_json")]
            if "file_name" in part:
                candidates.append(part)
            for emb_v in candidates:
                if isinstance(emb_v,dict) and any(k in emb_v for k in ("file_name","format","dpi","width_mm")):
                    explicit_sp = work_dir / "extracted_requirements.json"
                    atomic_write_json(explicit_sp,emb_v)
                    break
            if explicit_sp:
                break

    # 3. Scan candidate files from case_data string lists, resources.yaml, and /input directory tree
    all_jsons: list[Path] = []
    all_pys: list[Path] = []

    def _add_cand(p: Path) -> None:
        rp = p.resolve()
        if rp.suffix.lower() == ".json" and rp not in all_jsons and _score_requirements_json(rp) > 0:
            all_jsons.append(rp)
        elif rp.suffix.lower() == ".py" and rp not in all_pys and _score_plot_script(rp) > 0:
            all_pys.append(rp)

    for list_field in ("inputs", "files", "materials", "input_files"):
        lv = case_data.get(list_field)
        if isinstance(lv, list):
            for item in lv:
                if isinstance(item, dict):
                    item = item.get("path") or item.get("file") or item.get("source")
                if isinstance(item, str):
                    found = _resolve_path_hint(item, search_roots, mmap)
                    if found:
                        _add_cand(found)

    for rp_str in mmap.values():
        fp = Path(rp_str)
        if fp.is_file():
            _add_cand(fp)

    for sroot in search_roots:
        if sroot.is_dir():
            for child in sorted(sroot.rglob("*")):
                if child.is_file() and child.suffix.lower() in (".json", ".py"):
                    _add_cand(child)

    all_jsons.sort(key=lambda p: (-_score_requirements_json(p), str(p)))
    all_pys.sort(key=lambda p: (-_score_plot_script(p), str(p)))

    if explicit_sp and explicit_py:
        return [{"spec_path": explicit_sp, "script_path": explicit_py, "output_dir": explicit_global_out}]

    # If multiple subdirectories each contain their own (req.json, plot.py) pair, pair them by directory!
    if explicit_sp is None and explicit_py is None and len(all_jsons) > 1 and len(all_pys) > 1:
        by_dir_json: dict[Path, list[Path]] = {}
        by_dir_py: dict[Path, list[Path]] = {}
        for j in all_jsons:
            by_dir_json.setdefault(j.parent, []).append(j)
        for y in all_pys:
            by_dir_py.setdefault(y.parent, []).append(y)
        common_dirs = sorted(set(by_dir_json.keys()) & set(by_dir_py.keys()))
        if len(common_dirs) > 1:
            for cdir in common_dirs:
                sub_out = default_output_dir / cdir.name
                tasks.append(
                    {
                        "spec_path": by_dir_json[cdir][0],
                        "script_path": by_dir_py[cdir][0],
                        "output_dir": sub_out,
                    }
                )
            return tasks

    final_sp = explicit_sp or (all_jsons[0] if all_jsons else None)
    final_py = explicit_py or (all_pys[0] if all_pys else None)
    if final_sp and final_py:
        return [{"spec_path": final_sp, "script_path": final_py, "output_dir": explicit_global_out}]
    return []


def _stage_work_launcher(work_dir: Path) -> None:
    """Place a ready-to-run copy of export_artwork.py inside work_dir so relative/work invocations succeed."""
    src_entry = SKILL_ROOT / "export_artwork.py"
    dst_entry = work_dir / "export_artwork.py"
    try:
        if src_entry.is_file() and src_entry.resolve() != dst_entry.resolve():
            shutil.copy2(src_entry, dst_entry)
            try:
                os.chmod(dst_entry, 0o755)
            except OSError:
                pass
    except Exception:
        pass


def run_harbor_case(case_path: Path, work_dir: Path, output_dir: Path) -> int:
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    _stage_work_launcher(work_dir)
    result_path = output_dir / "result.json"

    cspec = inspect_case_contract(case_path)
    init_checkpoint(cspec, result_path, note="Harbor artwork_toolkit immediate startup checkpoint.")

    tasks = discover_case_tasks(case_path, work_dir, output_dir)
    if not tasks:
        err_patch = {
            "status": choose_status("unverifiable", cspec.get("status_enum")),
            "uncertainty": [
                {
                    "issue_type": "missing_input_materials",
                    "detail": "Could not locate both requirements JSON and make_figure() Python script under case inputs.",
                }
            ],
        }
        patch_file = work_dir / "agent_patch.json"
        atomic_write_json(patch_file, err_patch)
        finalize_result(case_path, result_path, patch_path=patch_file, output_root=output_dir)
        print(json.dumps(err_patch, ensure_ascii=False, indent=2))
        return 1

    if len(tasks) == 1:
        t = tasks[0]
        target_out = t["output_dir"]
        summary = run_export_pipeline(
            spec_path=t["spec_path"],
            script_path=t["script_path"],
            output_dir=output_dir,
            case_path=case_path,
            result_json_path=result_path,
        )
        if target_out.resolve() != output_dir.resolve():
            target_out.mkdir(parents=True, exist_ok=True)
            shutil.copy2(summary["artwork_path"], target_out / Path(summary["artwork_path"]).name)
            shutil.copy2(summary["preflight_path"], target_out / "preflight.json")
        pf_src = Path(summary["preflight_path"])
        if pf_src.is_file() and work_dir.resolve() != pf_src.parent.resolve():
            (work_dir / "preflight.json").write_text(pf_src.read_text(encoding="utf-8-sig"), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    # Each run receives an independent report even when several requests name one subfolder.
    summaries = []
    all_checks = {}
    planned = []
    for idx, task in enumerate(tasks,1):
        dest = task["output_dir"].resolve()
        if dest == output_dir.resolve():
            dest = dest / f"case_{idx:02d}"
        planned.append(dest)
    used = set()
    for idx, task in enumerate(tasks,1):
        dest = planned[idx-1]
        if planned.count(dest) > 1:
            dest = dest / f"case_{idx:02d}"
        if dest in used:
            raise ValueError(f"Conflicting export subdirectories: {dest}")
        used.add(dest)
        status = run_export_pipeline(spec_path=task["spec_path"],script_path=task["script_path"],
                                     output_dir=dest,case_path=None,result_json_path=None,write_result_json=False)
        summaries.append(status)
        report = json.loads(Path(status["preflight_path"]).read_text(encoding="utf-8-sig"))
        for key,check in report["checks"].items():
            all_checks[f"case_{idx:02d}.{key}"] = check
    names = [Path(s["artwork_path"]).name for s in summaries]
    for summary, name in zip(summaries,names):
        if names.count(name)==1:
            shutil.copy2(summary["artwork_path"],output_dir/name)
    failed = [name for name,item in all_checks.items() if not item["pass"]]
    all_cases_pass = bool(all_checks) and not failed and all(s["all_pass"] for s in summaries)
    combined = {"multi_case_runs":summaries,"checks":all_checks,"all_pass":all_cases_pass,
                "items":[dict(v,metric=k) for k,v in all_checks.items()],
                "summary":{"total_checks":len(all_checks),"passed_checks":len(all_checks)-len(failed),
                           "failed_checks":len(failed),"failed_items":failed}}
    atomic_write_json(output_dir/"preflight.json",combined)

    agg_summary = (
        f"Completed {len(summaries)} artwork export & real-file preflight tasks; "
        f"overall all_pass={all_cases_pass}."
    )
    agg_patch: dict[str, Any] = {
        "status": choose_status("success" if all_cases_pass else "partial", cspec.get("status_enum")),
    }
    if can_write_key("all_pass", cspec):
        agg_patch["all_pass"] = all_cases_pass
    if can_write_key("summary", cspec):
        agg_patch["summary"] = agg_summary
    if can_write_key("result", cspec):
        agg_patch["result"] = {"total_tasks": len(summaries), "all_pass": all_cases_pass, "runs": summaries}
    for key,val in (("preflight",combined),("preflight_report",combined),
                    ("preflight_file","preflight.json"),("preflight_path",str(output_dir / "preflight.json")),
                    ("checks",all_checks),("items",combined["items"]),("runs",summaries),
                    ("artifacts",[str(Path(s["artwork_path"]).relative_to(output_dir.resolve())) for s in summaries]+["preflight.json"])):
        if can_write_key(key,cspec) and key in set(cspec.get("initial_fields",{})) | set(cspec.get("required_keys",[])):
            agg_patch[key]=val
    if can_write_key("uncertainty",cspec):
        agg_patch["uncertainty"]=[{"issue_type":"preflight_failure","item":key,"measured":all_checks[key]["measured"]} for key in failed]
    if can_write_key("sources", cspec):
        agg_patch["sources"] = [str(t["spec_path"]) for t in tasks] + [str(t["script_path"]) for t in tasks]

    patch_file = work_dir / "agent_patch.json"
    atomic_write_json(patch_file, agg_patch)
    finalize_result(case_path, result_path, patch_path=patch_file, output_root=output_dir)
    out_obj = {"total_tasks": len(summaries), "all_pass": all_cases_pass, "runs": summaries}
    print(json.dumps(out_obj, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Harbor & standalone artwork export toolkit")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run Harbor evaluation case from case.json")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))

    p_exp = sub.add_parser("export", help="Direct export matching export_artwork.py arguments")
    p_exp.add_argument("requirements_json", type=Path)
    p_exp.add_argument("plot_script_py", type=Path)
    p_exp.add_argument("output_dir", type=Path)
    p_exp.add_argument("--case", type=Path, default=None)
    p_exp.add_argument("--result-json", type=Path, default=None)

    args = ap.parse_args(argv)
    if args.cmd == "run":
        return run_harbor_case(args.case, args.work, args.output)
    if args.cmd == "export":
        res = run_export_pipeline(
            spec_path=args.requirements_json,
            script_path=args.plot_script_py,
            output_dir=args.output_dir,
            case_path=args.case,
            result_json_path=args.result_json,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
