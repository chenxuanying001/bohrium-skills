#!/usr/bin/env python3
"""Strict Harbor & Contest Compliance Auditor for `sci-figure-series-unifier`.

Verifies:
- UTF-8 text files ONLY (rejects binary extensions like `.png`/`.pdf`/`.pptx`/`.pyc`, NUL bytes, invalid UTF-8)
- No `__pycache__` directories and no symlinks
- <= 50 files total, each <= 500,000 bytes, total <= 2,000,000 bytes
- Required root files: `SKILL.md` (with `name` & `description` YAML frontmatter),
  `SUBMISSION.md` (covering 好任务 / 好作品 / 好效果), `README.md`
- Zero leaked credentials or API tokens (`asp_`, `sk-`, `hht_`, Bearer tokens)
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ALLOWED_TEXT_EXTENSIONS = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".tex",
    ".py", ".sh", ".js", ".html", ".css", ".svg",
}
FORBIDDEN_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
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
            errors.append(f"Forbidden binary file extension '{ext}': {rel}")
        elif ext not in ALLOWED_TEXT_EXTENSIONS and item.name != "LICENSE":
            errors.append(f"Non-allowlisted file extension '{ext or '(no ext)'}': {rel}")

        raw = item.read_bytes()
        fsize = len(raw)
        total_bytes += fsize
        if fsize > MAX_FILE_BYTES:
            errors.append(f"File exceeds 500KB limit ({fsize} bytes): {rel}")
        if b"\x00" in raw:
            errors.append(f"Binary NUL byte detected in file: {rel}")

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"Invalid UTF-8 encoding in {rel}: {exc}")
            continue

        for pat in SECRET_PATTERNS:
            m = pat.search(text)
            if m:
                errors.append(f"Potential credential/token leak in {rel}: '{m.group(0)[:12]}...'")

        files_checked.append({"path": rel, "bytes": fsize})

    if len(files_checked) > MAX_FILES:
        errors.append(f"File count {len(files_checked)} exceeds limit of {MAX_FILES}")
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Total size {total_bytes} bytes exceeds 2MB limit ({MAX_TOTAL_BYTES})")

    skill_md = pkg_dir / "SKILL.md"
    if not skill_md.is_file():
        errors.append("Missing required root file: SKILL.md")
    else:
        stext = skill_md.read_text(encoding="utf-8")
        if not stext.startswith("---\n") and not stext.startswith("---\r\n"):
            errors.append("SKILL.md must begin with YAML frontmatter '---'")
        else:
            parts = stext.split("---", 2)
            if len(parts) < 3:
                errors.append("SKILL.md YAML frontmatter closing '---' not found")
            else:
                fm = parts[1]
                try:
                    import yaml  # type: ignore

                    fm_obj = yaml.safe_load(fm)
                    if not isinstance(fm_obj, dict) or not str(fm_obj.get("name") or "").strip():
                        errors.append("SKILL.md frontmatter missing valid 'name'")
                    if not isinstance(fm_obj, dict) or not str(fm_obj.get("description") or "").strip():
                        errors.append("SKILL.md frontmatter missing valid 'description'")
                except Exception:
                    if not re.search(r"^name:\s*\S+", fm, re.MULTILINE):
                        errors.append("SKILL.md frontmatter missing 'name:'")
                    if not re.search(r"^description:\s*\S+", fm, re.MULTILINE):
                        errors.append("SKILL.md frontmatter missing 'description:'")

    sub_md = pkg_dir / "SUBMISSION.md"
    if not sub_md.is_file():
        errors.append("Missing required root file: SUBMISSION.md")
    else:
        sub_text = sub_md.read_text(encoding="utf-8")
        for sec in ("好任务", "好作品", "好效果"):
            if not re.search(rf"^#{{1,3}}\s+.*{sec}", sub_text, re.MULTILINE):
                errors.append(f"SUBMISSION.md missing required Markdown heading for section: '{sec}'")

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
    ap = argparse.ArgumentParser(description="Audit submission package for Harbor & contest compliance")
    ap.add_argument("pkg_dir", nargs="?", default=str(Path(__file__).resolve().parent.parent))
    args = ap.parse_args()
    res = audit_package(Path(args.pkg_dir))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
