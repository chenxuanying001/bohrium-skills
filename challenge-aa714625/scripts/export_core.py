#!/usr/bin/env python3
"""Primary CLI entrypoint for scientific artwork export and real-file preflight inspection.

Required CLI invocation:
    python3 export_artwork.py <要求.json> <作图脚本.py> <输出目录>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def _resolve_skill_root() -> Path:
    here = Path(__file__).resolve().parent
    env_root = os.environ.get("SKILL_ROOT")
    candidates = [here, here.parent]
    if env_root:
        candidates.append(Path(env_root))
    candidates.extend([Path("/skills/weekly-skill"), Path("/app/submission"), Path.cwd()])
    for cand in candidates:
        try:
            if (cand / "scripts" / "spec_parser.py").is_file():
                return cand.resolve()
        except Exception:
            continue
    return here


SKILL_ROOT = _resolve_skill_root()
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from scripts.contract_guard import (
    atomic_write_json,
    can_write_key,
    choose_status,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
)
from scripts.exporters import export_figure_to_target
from scripts.figure_adapter import prepare_figure
from scripts.preflight_inspector import run_preflight_inspection
from scripts.spec_parser import parse_spec_file
from scripts.journal_report import journal_contract, journal_readback


def build_harbor_patch(
    case_path: Path | None,
    spec_path: Path,
    script_path: Path,
    artwork_path: Path,
    preflight_path: Path,
    preflight: dict[str, Any],
    provenance: dict[str, Any],
    execution_error: str | None = None,
) -> dict[str, Any]:
    """Construct a schema-aware result.json payload matching Harbor output_contract."""
    cspec = inspect_case_contract(case_path)
    init_fields = cspec.get("initial_fields", {})
    all_pass = bool(preflight.get("all_pass", False))
    target_fmt = str(preflight.get("target_format") or preflight.get("checks", {}).get("format", {}).get("measured") or "")
    failed_items = preflight.get("summary", {}).get("failed_items", [])

    if execution_error:
        summary_text = f"Export pipeline encountered error for '{spec_path.name}': {execution_error}"
        desired_status = "failed"
    else:
        summary_text = (
            f"Exported '{artwork_path.name}' ({target_fmt}) and verified real file on disk via "
            f"'{preflight_path.name}': all_pass={all_pass} "
            f"({preflight.get('summary', {}).get('passed_checks', 0)}/{preflight.get('summary', {}).get('total_checks', 0)} checks passed"
            + (f"; failed: {', '.join(failed_items)}" if failed_items else "")
            + ")."
        )
        desired_status = "success" if all_pass else "partial"

    patch: dict[str, Any] = {
        "status": choose_status(desired_status, cspec.get("status_enum")),
    }

    uncertainty_entries: list[dict[str, Any]] = []
    if execution_error:
        uncertainty_entries.append({"issue_type": "export_execution_error", "detail": execution_error})
    for fk in failed_items:
        chk = preflight.get("checks", {}).get(fk, {})
        uncertainty_entries.append(
            {
                "issue_type": f"preflight_check_failed:{fk}",
                "required": chk.get("required"),
                "measured": chk.get("measured"),
                "detail": chk.get("note", f"Real-file preflight check '{fk}' did not meet requirement."),
            }
        )
    font_subs = provenance.get("font_preparation", {}).get("substitutions", {})
    if font_subs:
        uncertainty_entries.append(
            {
                "issue_type": "host_font_substitution",
                "substitutions": font_subs,
                "detail": "Requested font family was not installed on host OS; metric-compatible installed font was used and truthfully reported.",
            }
        )

    if can_write_key("sources", cspec):
        patch["sources"] = [str(spec_path), str(script_path)]
    if can_write_key("uncertainty", cspec):
        patch["uncertainty"] = uncertainty_entries

    candidate_values: dict[str, Any] = {
        "file_name": artwork_path.name,
        "filename": artwork_path.name,
        "output_file": str(artwork_path),
        "artwork_file": artwork_path.name,
        "artwork_path": str(artwork_path),
        "exported_file": str(artwork_path),
        "preflight_file": preflight_path.name,
        "preflight_path": str(preflight_path),
        "report_path": str(preflight_path),
        "format": target_fmt,
        "target_format": target_fmt,
        "all_pass": all_pass,
        "passed": all_pass,
        "preflight": preflight,
        "preflight_report": preflight,
        "checks": preflight.get("checks", {}),
        "items": preflight.get("items", []),
        "summary": summary_text,
        "answer": summary_text,
        "conclusion": summary_text,
        "artifacts": [artwork_path.name, preflight_path.name],
        "files": [str(artwork_path), str(preflight_path)],
        "outputs": [str(artwork_path), str(preflight_path)],
    }

    for key, val in candidate_values.items():
        if key in init_fields:
            default_v = init_fields[key]
            if isinstance(default_v, dict) and not isinstance(val, dict):
                continue
            if isinstance(default_v, list) and not isinstance(val, list):
                continue
            if isinstance(default_v, bool) and not isinstance(val, bool):
                continue
            if isinstance(default_v, str) and not isinstance(val, str):
                continue
            patch[key] = val

    result_obj = {
        "file_name": artwork_path.name,
        "artwork_path": str(artwork_path),
        "preflight_path": str(preflight_path),
        "format": target_fmt,
        "all_pass": all_pass,
        "summary": summary_text,
        "preflight_summary": preflight.get("summary", {}),
        "checks": preflight.get("checks", {}),
        "inspection_scope_and_honesty": preflight.get("inspection_scope_and_honesty", {}),
    }
    if "result" in init_fields:
        if isinstance(init_fields["result"], dict) and init_fields["result"]:
            sub = dict(init_fields["result"])
            for sk in list(sub.keys()):
                if sk in candidate_values:
                    sub[sk] = candidate_values[sk]
                elif sk in result_obj:
                    sub[sk] = result_obj[sk]
            patch["result"] = sub
        elif isinstance(init_fields["result"], str):
            patch["result"] = summary_text
        else:
            patch["result"] = result_obj
    elif cspec.get("allows_extra_top_keys", True):
        patch["result"] = result_obj
        patch["file_name"] = artwork_path.name
        patch["preflight_path"] = str(preflight_path)
        patch["all_pass"] = all_pass

    # Interpret a path, an inline report and a list of files according to the declared field type.
    # Do not guess values for scientific observations that were never supplied.
    known_files=[] if execution_error else [artwork_path]
    known_files.append(preflight_path)
    candidate_values.update({
        "case_id": cspec["case_id"], "status":patch["status"],
        "artwork": artwork_path.name, "figure":artwork_path.name, "image":artwork_path.name,
        "output_filename":artwork_path.name, "exported_filename":artwork_path.name,
        "file":artwork_path.name, "figure_file":artwork_path.name,
        "output_path":str(artwork_path), "figure_path":str(artwork_path), "image_path":str(artwork_path),
        "artwork_file_path":str(artwork_path), "exported_file_path":str(artwork_path),
        "preflight_json":preflight_path.name, "report":preflight_path.name, "report_file":preflight_path.name,
        "preflight_report_path":str(preflight_path), "preflight_json_path":str(preflight_path),
        "artifacts":[p.name for p in known_files], "output_files":[p.name for p in known_files],
        "files":[str(p) for p in known_files], "outputs":[str(p) for p in known_files],
        "failed_items":failed_items, "failed_checks":failed_items,
        "preflight_summary":preflight.get("summary",{}), "preflight_passed":all_pass,
        "limitations":[item["detail"] for item in uncertainty_entries],
        "source_script":script_path.name, "requirements_file":spec_path.name,
        "sources":[str(spec_path),str(script_path)],"uncertainty":uncertainty_entries,
        "result":result_obj, "exported":not bool(execution_error)
    })
    if execution_error:
        for k,v in list(candidate_values.items()):
            if isinstance(v,str) and v in (artwork_path.name,str(artwork_path)):candidate_values[k]=None
        for key in ("artwork_path","file_name"): result_obj.pop(key,None)
    contract=cspec["raw_contract"]
    props=(contract.get("properties") or contract) if isinstance(contract,dict) else {}
    def project(key,desc,default,base=None):
        if not isinstance(desc,dict):desc={}
        val=candidate_values.get(key,default) if base is None else base
        tp=desc.get("type")
        if isinstance(tp,list):tp=next((x for x in tp if x!="null"),None)
        if tp=="object" or isinstance(default,dict) or "properties" in desc:
            fields=desc.get("properties") or {}
            if not fields:
                if isinstance(val,dict):return val
                if key in ("files","outputs","artifacts","deliverables"):
                    return {"artwork":artwork_path.name,"preflight":preflight_path.name} if not execution_error else {"preflight":preflight_path.name}
                return default
            value_map=val if isinstance(val,dict) else {}
            projected={}
            for subkey,subdesc in fields.items():
                d=default.get(subkey) if isinstance(default,dict) else None
                if subkey not in value_map and subkey not in candidate_values and subkey not in desc.get("required",[]):continue
                projected[subkey]=project(subkey,subdesc,d,value_map.get(subkey))
            return projected
        if tp=="string" or isinstance(default,str):
            if key in ("preflight","preflight_report","checks"):return preflight_path.name
            if key in ("summary","result","answer"):return summary_text
            if key in ("artifacts","outputs","files"):return ", ".join(p.name for p in known_files)
            if key=="uncertainty":return " ".join(i["detail"] for i in uncertainty_entries)
            if key=="sources":return ", ".join([spec_path.name,script_path.name])
        if tp=="array":
            item=desc.get("items") or {}
            if key in ("artifacts","outputs","files","deliverables","output_files"):
                if isinstance(item,dict) and item.get("type")=="object":
                    return [project("artifact",item,{},{"path":p.name,"file":p.name,"file_name":p.name,"filename":p.name,
                             "name":p.name,"role":"preflight" if p==preflight_path else "artwork",
                             "bytes":p.stat().st_size}) for p in known_files]
                return [p.name for p in known_files]
            if key=="uncertainty" and isinstance(item,dict) and item.get("type")=="string":
                return [i["detail"] for i in uncertainty_entries]
        return val
    for key,default in init_fields.items():
        if key in ("case_id","change_records"):continue
        if key in candidate_values or isinstance(default,dict):
            patch[key]=project(key,props.get(key,{}),default)
    return patch


def _write_finalized_result(
    eff_case: Path | None,
    eff_result: Path,
    patch_data: dict[str, Any],
) -> None:
    eff_result.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_patch_", suffix=".json", dir=str(eff_result.parent))
    os.close(fd)
    tmp_patch = Path(tmp_name)
    try:
        atomic_write_json(tmp_patch, patch_data)
        finalize_result(eff_case, eff_result, patch_path=tmp_patch, output_root=eff_result.parent)
    finally:
        if tmp_patch.exists():
            try:
                tmp_patch.unlink()
            except OSError:
                pass


def run_export_pipeline(
    spec_path: Path,
    script_path: Path,
    output_dir: Path,
    case_path: Path | None = None,
    result_json_path: Path | None = None,
    write_result_json: bool = True,
) -> dict[str, Any]:
    """Execute full specification parsing, figure adaptation, file export, and real-file preflight check."""
    spec_path = spec_path.resolve()
    script_path = script_path.resolve()
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    eff_case = case_path.resolve() if case_path is not None else None
    if eff_case is None and Path("/input/case.json").is_file():
        eff_case = Path("/input/case.json")

    eff_result = result_json_path.resolve() if result_json_path is not None else None
    if eff_result is None and write_result_json:
        eff_result = output_dir / "result.json"

    if eff_result is not None and not eff_result.is_file():
        cspec = inspect_case_contract(eff_case)
        init_checkpoint(cspec, eff_result, note="Initialized checkpoint prior to artwork export.")

    preflight_path = output_dir / "preflight.json"
    provenance: dict[str, Any] = {}
    exec_err: str | None = None
    serial_report = None

    try:
        spec = parse_spec_file(spec_path)
        artwork_path = output_dir / spec.file_name
        fig = None
        try:
            with matplotlib.rc_context():
                fig, provenance = prepare_figure(script_path, spec)
                export_info = export_figure_to_target(fig, spec, artwork_path)
        finally:
            if fig is not None:
                plt.close(fig)
            plt.close("all")

        preflight = run_preflight_inspection(
            output_path=artwork_path,
            spec=spec,
            export_info=export_info,
            provenance=provenance,
        )
        if journal_contract(spec):
            serial_report=journal_readback(artwork_path,spec,preflight)
            checks=serial_report["checks"]
            fails=[key for key,check in checks.items() if not check["pass"]]
            preflight={**serial_report,"file_name":artwork_path.name,"target_format":spec.target_format,
                 "items":[dict(metric=k,**v) for k,v in checks.items()],
                 "summary":{"total_checks":len(checks),"passed_checks":len(checks)-len(fails),
                            "failed_checks":len(fails),"failed_items":fails}}
    except Exception as exc:
        exec_err = f"{type(exc).__name__}: {exc}"
        fallback_name = "failed_export"
        try:
            raw_sp = json.loads(spec_path.read_text(encoding="utf-8"))
            if isinstance(raw_sp, dict) and isinstance(raw_sp.get("file_name"), str):
                fallback_name = Path(raw_sp["file_name"]).name
        except Exception:
            pass
        artwork_path = output_dir / fallback_name
        err_chk = {"required": "clean_execution", "measured": exec_err, "pass": False}
        preflight = {
            "file_name": fallback_name,
            "file_path": str(artwork_path),
            "target_format": "UNKNOWN",
            "all_pass": False,
            "summary": {
                "total_checks": 1,
                "passed_checks": 0,
                "failed_checks": 1,
                "failed_items": ["execution"],
            },
            "checks": {"execution": err_chk},
            "items": [{"metric": "execution", **err_chk}],
            "execution": err_chk,
        }

    atomic_write_json(preflight_path, serial_report if serial_report is not None and not exec_err else preflight)

    if eff_result is not None:
        patch_data = build_harbor_patch(
            case_path=eff_case,
            spec_path=spec_path,
            script_path=script_path,
            artwork_path=artwork_path,
            preflight_path=preflight_path,
            preflight=preflight,
            provenance=provenance,
            execution_error=exec_err,
        )
        _write_finalized_result(eff_case, eff_result, patch_data)

    if exec_err is not None:
        raise RuntimeError(exec_err)

    return {
        "artwork_path": str(artwork_path),
        "preflight_path": str(preflight_path),
        "result_json_path": str(eff_result) if eff_result is not None else None,
        "format": preflight.get("target_format"),
        "all_pass": preflight["all_pass"],
        "summary": preflight["summary"],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="export_artwork.py",
        description="Export Matplotlib scientific figure according to JSON spec and run real-file preflight checks.",
    )
    ap.add_argument("requirements_json", type=Path, help="Path to technical requirements JSON (<要求.json>)")
    ap.add_argument("plot_script_py", type=Path, help="Path to Python plotting script providing make_figure() (<作图脚本.py>)")
    ap.add_argument("output_dir", type=Path, help="Target output directory (<输出目录>)")
    ap.add_argument("--case", type=Path, default=None, help="Optional Harbor case.json path")
    ap.add_argument("--result-json", type=Path, default=None, help="Optional Harbor result.json output path")
    args = ap.parse_args(argv)

    summary = run_export_pipeline(
        spec_path=args.requirements_json,
        script_path=args.plot_script_py,
        output_dir=args.output_dir,
        case_path=args.case,
        result_json_path=args.result_json,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
