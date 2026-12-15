#!/usr/bin/env python3
"""Strict Harbor & Playground compliance auditor for `sci-dataviz-publication-skill`.

Verifies all submission constraints:
- Pure UTF-8 text files ONLY (rejects binary/pre-rendered/database extensions, NUL bytes, invalid UTF-8)
- No symlinks and no `__pycache__`
- <= 50 files total
- Each file <= 500,000 bytes (< 500 KB)
- Total package size <= 2,000,000 bytes (< 2 MB)
- Required root files: `SKILL.md` (parsed YAML frontmatter with `name` & `description`),
  `SUBMISSION.md` (covering 好任务 / 好作品 / 好效果), `README.md`
- Pattern-based scan for common API credential/token prefixes
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

# Note: SVG is also excluded inside the Skill submission directory to guarantee zero pre-rendered plots are bundled.
FORBIDDEN_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svg", ".tif", ".tiff",
    ".db", ".sqlite", ".sqlite3", ".db3", ".s3db",
    ".npy", ".npz", ".pkl", ".pickle", ".parquet", ".feather", ".h5", ".hdf5",
    ".zip", ".tar", ".gz", ".7z", ".whl", ".so", ".dll", ".exe", ".pyc", ".pyd",
}
SECRET_PATTERNS = [
    re.compile(r"\basp_[0-9a-fA-F]{24,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bhht_[A-Za-z0-9]{20,}\b"),
    re.compile(r"Authorization:\s*Bearer\s+asp_[0-9a-fA-F]+", re.IGNORECASE),
]
MAX_FILES = 50
MAX_FILE_BYTES = 500_000
MAX_TOTAL_BYTES = 2_000_000


def _read_utf8_safe(path: Path) -> tuple[str | None, str | None]:
    try:
        return path.read_bytes().decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, str(exc)


def audit_package(pkg_dir: Path) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    files_checked: list[dict] = []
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
            errors.append(f"Forbidden binary/pre-rendered/database extension '{ext}': {rel}")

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
        except UnicodeDecodeError as exc:
            errors.append(f"Invalid UTF-8 encoding in {rel}: {exc}")
            continue

        for pat in SECRET_PATTERNS:
            m = pat.search(text)
            if m:
                errors.append(f"Pattern-matched credential/token prefix in {rel}: '{m.group(0)[:12]}...'")

    if len(files_checked) > MAX_FILES:
        errors.append(f"File count {len(files_checked)} exceeds limit of {MAX_FILES}")
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Total size {total_bytes} bytes exceeds 2MB limit ({MAX_TOTAL_BYTES})")

    skill_md = pkg_dir / "SKILL.md"
    if not skill_md.is_file():
        errors.append("Missing required root file: SKILL.md")
    else:
        stext, uerr = _read_utf8_safe(skill_md)
        if uerr or stext is None:
            errors.append(f"SKILL.md is not valid UTF-8: {uerr}")
        elif not stext.startswith("---\n") and not stext.startswith("---\r\n"):
            errors.append("SKILL.md must begin with YAML frontmatter '---'")
        else:
            parts = stext.split("---", 2)
            if len(parts) < 3:
                errors.append("SKILL.md YAML frontmatter closing '---' not found")
            else:
                fm_raw = parts[1]
                try:
                    import yaml  # type: ignore

                    fm_obj = yaml.safe_load(fm_raw)
                    if not isinstance(fm_obj, dict):
                        errors.append("SKILL.md YAML frontmatter must parse to a mapping")
                    else:
                        if not isinstance(fm_obj.get("name"), str) or not fm_obj["name"].strip():
                            errors.append("SKILL.md frontmatter missing non-empty string 'name'")
                        if not isinstance(fm_obj.get("description"), str) or not fm_obj["description"].strip():
                            errors.append("SKILL.md frontmatter missing non-empty string 'description'")
                except ImportError:
                    if not re.search(r"^name:\s*\S+", fm_raw, re.MULTILINE):
                        errors.append("SKILL.md frontmatter missing 'name:'")
                    if not re.search(r"^description:\s*\S+", fm_raw, re.MULTILINE):
                        errors.append("SKILL.md frontmatter missing 'description:'")
                except Exception as exc:
                    errors.append(f"SKILL.md YAML frontmatter syntax error: {exc}")

    sub_md = pkg_dir / "SUBMISSION.md"
    if not sub_md.is_file():
        errors.append("Missing required root file: SUBMISSION.md")
    else:
        sub_text, uerr = _read_utf8_safe(sub_md)
        if uerr or sub_text is None:
            errors.append(f"SUBMISSION.md is not valid UTF-8: {uerr}")
        else:
            for sec in ("好任务", "好作品", "好效果"):
                if sec not in sub_text:
                    errors.append(f"SUBMISSION.md missing required section keyword: '{sec}'")

    if not (pkg_dir / "README.md").is_file():
        errors.append("Missing required root file: README.md")

    return {
        "passed": len(errors) == 0,
        "file_count": len(files_checked),
        "total_bytes": total_bytes,
        "errors": errors,
        "warnings": warnings,
        "files": files_checked,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit submission package for contest compliance")
    ap.add_argument("pkg_dir", nargs="?", default=str(Path(__file__).resolve().parent.parent))
    args = ap.parse_args()
    res = audit_package(Path(args.pkg_dir))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
