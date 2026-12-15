#!/usr/bin/env python3
"""Unified CLI for the Scientific Multi-Step Data Analysis Orchestrator (v5.0).

v5.0 upgrades addressing Codex v3 P0 & P1 audit:
1. Sub-15ms stdlib-only `/app/output/result.json` checkpoint creation BEFORE importing `numpy`/`pandas`,
   and zero `matplotlib` import on `inspect` or `run-stage 5`.
2. Residual-work loop output: `inspect` emits `required_answer_inventory` + `plan_proposal`; `run` and
   `run-stage 5` emit 4 orthogonal dimensions (`execution_status`, `contract_validity`,
   `required_answer_coverage`, `evidence_integrity`), `patch_disposition`, and ONLY the residual
   `unresolved_required_pointers`.
3. Distinct machine-readable exit codes:
   - `0`: Verification passed and contract valid (or complete when `--require-complete-answers` set)
   - `1`: Execution or cross-stage evidence integrity failure
   - `2`: Contract schema invalid, status-enum conflict, or `agent_patch.json` REJECTED
   - `3`: Stale upstream checkpoint detected during `run-stage` (prints exact `--from-stage` command)
   - `4`: Missing required contract answers when `--require-complete-answers` is requested
"""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from contract_guard import init_checkpoint, inspect_case_contract, load_resources_manifest

STAGE_NAME_TO_ID = {
    "1": 1,
    "ingest": 1,
    "ingest_align": 1,
    "2": 2,
    "clean": 2,
    "clean_audit": 2,
    "3": 3,
    "stats": 3,
    "stats_infer": 3,
    "4": 4,
    "visualize": 4,
    "plot": 4,
    "5": 5,
    "report": 5,
    "report_verify": 5,
}


def cmd_self_check() -> dict[str, Any]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import pandas as pd
    import scipy
    from scipy import stats

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (id TEXT PRIMARY KEY, v REAL);")
    conn.execute("INSERT INTO t VALUES ('001', 1.5), ('002', 2.5);")
    rows = conn.execute("SELECT COUNT(*) FROM t;").fetchone()[0]
    conn.close()

    df = pd.DataFrame({"id": ["001", "002", "003", "004"], "x": [1.0, 2.0, 3.0, 4.0], "y": [2.1, 3.9, 6.2, 8.0]})
    df.loc[df["x"] > 2.0, "y"] = df["y"] * 1.0
    beta, _, _, _ = np.linalg.lstsq(np.column_stack([np.ones(4), df["x"].to_numpy()]), df["y"].to_numpy(), rcond=None)
    _ = stats.shapiro(df["y"].to_numpy())

    fig, ax = plt.subplots(figsize=(3, 2), dpi=100)
    ax.boxplot(df["y"].to_numpy())
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    png_ok = buf.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"

    res = load_resources_manifest()
    return {
        "status": "ok" if (rows == 2 and len(beta) == 2 and png_ok) else "degraded",
        "python": sys.version.split()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scipy": scipy.__version__,
        "matplotlib": matplotlib.__version__,
        "api_smoke_passed": bool(rows == 2 and len(beta) == 2 and png_ok),
        "resources_manifest_detected": res.get("present", False),
    }


def _compute_exit_code(out: dict[str, Any], require_complete: bool = False) -> int:
    pdisp = out.get("patch_disposition") or {}
    if pdisp.get("rejected") or out.get("contract_validity") is False:
        return 2
    if out.get("verification_passed") is not True or out.get("evidence_integrity") is False:
        return 1
    if require_complete and out.get("required_answer_coverage") is False:
        return 4
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Scientific Multi-Step Data Analysis Pipeline Toolkit (v5)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_insp = sub.add_parser("inspect", help="Init <15ms checkpoint and emit compact plan proposal + required answer inventory")
    p_insp.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_insp.add_argument("--work", type=Path, default=Path("/app/work"))
    p_insp.add_argument("--output", type=Path, default=Path("/app/output"))
    p_insp.add_argument("--plan", type=Path, default=None)
    p_insp.add_argument("--data-path", type=Path, action="append", default=[])

    p_run = sub.add_parser("run", help="Execute full 5-stage checkpointed scientific analysis DAG")
    p_run.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))
    p_run.add_argument("--plan", type=Path, default=None, help="Optional analysis_plan.json path")
    p_run.add_argument("--data-path", type=Path, action="append", default=[], help="Explicit input DB/CSV/JSON path(s)")
    p_run.add_argument("--no-resume", action="store_true", help="Force full re-execution ignoring checkpoints")
    p_run.add_argument("--from-stage", type=int, default=1, choices=[1, 2, 3, 4, 5])
    p_run.add_argument("--require-complete-answers", action="store_true", help="Exit 4 if required contract pointers remain unmapped")

    p_stage = sub.add_parser("run-stage", help="Execute a single stage (1..5 or name) with full upstream lineage validation")
    p_stage.add_argument("--stage", type=str, required=True)
    p_stage.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_stage.add_argument("--work", type=Path, default=Path("/app/work"))
    p_stage.add_argument("--output", type=Path, default=Path("/app/output"))
    p_stage.add_argument("--plan", type=Path, default=None)
    p_stage.add_argument("--data-path", type=Path, action="append", default=[])
    p_stage.add_argument("--require-complete-answers", action="store_true")

    p_ver = sub.add_parser("verify", help="Verify cross-stage row accounting, facet cohorts, SQL replay, claims & contract")
    p_ver.add_argument("--work", type=Path, default=Path("/app/work"))
    p_ver.add_argument("--output", type=Path, default=Path("/app/output"))
    p_ver.add_argument("--case", type=Path, default=Path("/input/case.json"))
    p_ver.add_argument("--require-complete-answers", action="store_true")

    sub.add_parser("self-check", help="Check installed scientific Python & SQLite dependencies")

    args = ap.parse_args()

    if args.cmd == "self-check":
        info = cmd_self_check()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info["status"] == "ok" else 1

    if args.cmd == "inspect":
        t0 = time.perf_counter()
        case_p = args.case if args.case and args.case.is_file() else None
        result_p = args.output / "result.json"
        if not result_p.is_file():
            spec = inspect_case_contract(case_p)
            init_checkpoint(spec, result_p, note="Immediate stdlib partial checkpoint initialized during case inspection.")
        ckpt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        from dag_stages import inspect_case_environment

        rep = inspect_case_environment(
            case_path=case_p,
            work_dir=args.work,
            plan_path=args.plan,
            explicit_data_paths=args.data_path,
            output_dir=args.output,
        )
        rep["initial_checkpoint_ms"] = ckpt_ms
        rep["total_inspect_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "run":
        t0 = time.perf_counter()
        case_p = args.case if args.case and args.case.is_file() else None
        result_p = args.output / "result.json"
        if not result_p.is_file():
            spec = inspect_case_contract(case_p)
            init_checkpoint(spec, result_p, note="Immediate stdlib partial checkpoint initialized prior to DAG imports.")
        ckpt_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        from dag_stages import execute_dag

        out = execute_dag(
            case_path=case_p,
            work_dir=args.work,
            output_dir=args.output,
            plan_path=args.plan,
            explicit_data_paths=args.data_path,
            resume=not args.no_resume,
            only_stage=None,
            from_stage=args.from_stage,
        )
        # Emit compact CLI summary without verbose nested seal_report duplication
        cli_out = {k: v for k, v in out.items() if k != "seal_report"}
        cli_out["initial_checkpoint_ms"] = ckpt_ms
        cli_out["total_elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        print(json.dumps(cli_out, ensure_ascii=False, indent=2))
        return _compute_exit_code(out, require_complete=args.require_complete_answers)

    if args.cmd == "run-stage":
        key = args.stage.strip().lower()
        if key not in STAGE_NAME_TO_ID:
            print(json.dumps({"error": f"Unknown stage '{args.stage}'. Valid: {list(STAGE_NAME_TO_ID)}"}, indent=2))
            return 2
        st_id = STAGE_NAME_TO_ID[key]
        case_p = args.case if args.case and args.case.is_file() else None
        from dag_stages import StaleUpstreamCheckpointError, execute_dag

        try:
            out = execute_dag(
                case_path=case_p,
                work_dir=args.work,
                output_dir=args.output,
                plan_path=args.plan,
                explicit_data_paths=args.data_path,
                resume=False,
                only_stage=st_id,
                from_stage=st_id,
            )
        except StaleUpstreamCheckpointError as stale_exc:
            print(
                json.dumps(
                    {
                        "status": "stale_upstream_checkpoint",
                        "target_stage": stale_exc.target_stage,
                        "earliest_dirty_stage": stale_exc.earliest_dirty_stage,
                        "dirty_stage_name": stale_exc.dirty_stage_name,
                        "reason": stale_exc.reason,
                        "resume_command": stale_exc.resume_command,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 3
        except Exception as exc:
            print(json.dumps({"status": "stage_execution_error", "error": str(exc), "stage_id": st_id}, ensure_ascii=False, indent=2))
            return 1

        cli_out = {k: v for k, v in out.items() if k != "seal_report"}
        print(json.dumps(cli_out, ensure_ascii=False, indent=2))
        if st_id == 5:
            return _compute_exit_code(out, require_complete=args.require_complete_answers)
        return 0

    if args.cmd == "verify":
        from consistency_verifier import verify_pipeline_consistency

        case_p = args.case if args.case and args.case.is_file() else None
        ver = verify_pipeline_consistency(args.work, args.output, require_stage5_checkpoint=True, case_path=case_p)
        print(json.dumps(ver, ensure_ascii=False, indent=2))
        dims = ver.get("dimensions", {})
        if not dims.get("contract_validity", False):
            return 2
        if not ver["passed"]:
            return 1
        if args.require_complete_answers and not dims.get("required_answer_coverage", False):
            return 4
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
