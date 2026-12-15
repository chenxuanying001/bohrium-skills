#!/usr/bin/env python3
"""Strict contest compliance auditor for `sci-stats-assumption-interpreter` (v3.0).

Verifies Harbor & Bohrium Playground package constraints:
- UTF-8 text files ONLY (rejects binary extensions including `.db`/`.sqlite`/`.png`/`.pdf`,
  NUL bytes, and invalid UTF-8 sequences without re-reading malformed files)
- No symlinks and no `__pycache__`
- <= 50 files total, <= 500,000 bytes per file, <= 2,000,000 bytes total
- Required root files: `SKILL.md` (validated YAML mapping frontmatter with non-empty string
  `name` and `description`), `SUBMISSION.md` (covering 好任务 / 好作品 / 好效果), `README.md`
- Heuristic credential/token scan reporting pattern name & line number without echoing secret bytes
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

FORBIDDEN_EXTENSIONS = {
    ".db", ".sqlite", ".sqlite3", ".db3", ".s3db",
    ".parquet", ".feather", ".pkl", ".pickle", ".npy", ".npz", ".h5", ".hdf5",
    ".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".zip", ".tar", ".gz", ".7z", ".whl", ".so", ".dll", ".exe", ".pyc", ".pyd",
}

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("playground_asp_token", re.compile(r"\basp_[0-9a-fA-F]{24,}\b")),
    ("openai_style_sk_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("hht_token", re.compile(r"\bhht_[A-Za-z0-9]{20,}\b")),
    ("bearer_auth_header", re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE)),
]

MAX_FILES = 50
MAX_FILE_BYTES = 500_000
MAX_TOTAL_BYTES = 2_000_000


def _validate_skill_frontmatter(stext: str) -> list[str]:
    errs: list[str] = []
    lines = stext.splitlines()
    if not lines or lines[0].strip() != "---":
        return ["SKILL.md line 1 must be exact YAML frontmatter delimiter '---'"]
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return ["SKILL.md YAML frontmatter closing delimiter line '---' not found"]

    fm_text = "\n".join(lines[1:end_idx])
    parsed: Any = None
    used_yaml = False
    try:
        import yaml  # type: ignore

        parsed = yaml.safe_load(fm_text)
        used_yaml = True
    except ImportError:
        used_yaml = False
    except Exception as exc:
        return [f"SKILL.md YAML frontmatter parse error: {exc}"]

    if used_yaml:
        if not isinstance(parsed, dict):
            errs.append("SKILL.md YAML frontmatter must parse to a mapping/object")
        else:
            for req_k in ("name", "description"):
                val = parsed.get(req_k)
                if not isinstance(val, str) or not val.strip():
                    errs.append(f"SKILL.md frontmatter '{req_k}' must be a non-empty string")
    else:
        if not re.search(r"^name:\s*\S+", fm_text, re.MULTILINE):
            errs.append("SKILL.md frontmatter missing non-empty 'name:'")
        if not re.search(r"^description:\s*\S+", fm_text, re.MULTILINE):
            errs.append("SKILL.md frontmatter missing non-empty 'description:'")
    return errs


def audit_package(pkg_dir: Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    files_checked: list[dict[str, Any]] = []
    decoded_texts: dict[str, str] = {}
    total_bytes = 0

    if not pkg_dir.is_dir():
        return {"passed": False, "errors": [f"Directory not found: {pkg_dir}"], "file_count": 0, "total_bytes": 0}

    for item in sorted(pkg_dir.rglob("*")):
        rel = item.relative_to(pkg_dir).as_posix()
        if "__pycache__" in item.parts:
            errors.append(f"Forbidden __pycache__ artifact inside package: {rel}")
            continue
        if item.is_symlink():
            errors.append(f"Symlink is forbidden: {rel}")
            continue
        if item.is_dir():
            continue

        ext = item.suffix.lower()
        if ext in FORBIDDEN_EXTENSIONS:
            errors.append(f"Forbidden binary file extension '{ext}': {rel}")

        raw = item.read_bytes()
        fsize = len(raw)
        total_bytes += fsize
        if fsize > MAX_FILE_BYTES:
            errors.append(f"File exceeds 500KB limit ({fsize} bytes): {rel}")
        if b"\x00" in raw:
            errors.append(f"Binary NUL byte detected in file: {rel}")

        files_checked.append({"path": rel, "bytes": fsize})

        try:
            text = raw.decode("utf-8")
            decoded_texts[rel] = text
        except UnicodeDecodeError as exc:
            errors.append(f"Invalid UTF-8 encoding in {rel}: {exc}")
            continue

        for pat_name, pat in SECRET_PATTERNS:
            m = pat.search(text)
            if m:
                line_no = text.count("\n", 0, m.start()) + 1
                errors.append(f"Heuristic credential/token pattern '{pat_name}' matched in {rel} at line {line_no}")

    if len(files_checked) > MAX_FILES:
        errors.append(f"File count {len(files_checked)} exceeds limit of {MAX_FILES}")
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Total size {total_bytes} bytes exceeds 2MB limit ({MAX_TOTAL_BYTES})")

    if "SKILL.md" not in decoded_texts:
        if not (pkg_dir / "SKILL.md").is_file():
            errors.append("Missing required root file: SKILL.md")
    else:
        errors.extend(_validate_skill_frontmatter(decoded_texts["SKILL.md"]))

    if "SUBMISSION.md" not in decoded_texts:
        if not (pkg_dir / "SUBMISSION.md").is_file():
            errors.append("Missing required root file: SUBMISSION.md")
    else:
        sub_text = decoded_texts["SUBMISSION.md"]
        for sec in ("好任务", "好作品", "好效果"):
            if sec not in sub_text:
                errors.append(f"SUBMISSION.md missing required section keyword: '{sec}'")

    if not (pkg_dir / "README.md").is_file():
        warnings.append("Recommended root file README.md not found")

    return {
        "passed": len(errors) == 0,
        "file_count": len(files_checked),
        "total_bytes": total_bytes,
        "errors": errors,
        "warnings": warnings,
        "files": files_checked,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit submission package for Harbor & Playground compliance")
    ap.add_argument("pkg_dir", nargs="?", default=str(Path(__file__).resolve().parent.parent))
    args = ap.parse_args()
    res = audit_package(Path(args.pkg_dir))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
