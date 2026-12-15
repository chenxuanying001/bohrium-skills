#!/usr/bin/env python3
"""Strict contest compliance auditor for `sci-data-cleaning-auditor` submission package.

Verifies Harbor & Playground Product Arena packaging constraints:
- UTF-8 text files ONLY (rejects binary extensions, NUL bytes, and invalid UTF-8 sequences)
- No symlinks and no `__pycache__` artifacts
- <= 50 regular files total (counting every regular file before encoding validation)
- Each file <= 500,000 bytes (under 500 KB)
- Total package size <= 2,000,000 bytes (under 2 MB)
- Required root files present: `SKILL.md` (parsed YAML frontmatter with `name` & `description`),
  `SUBMISSION.md` (covering 好任务 / 好作品 / 好效果), `README.md`
- Heuristic scan for common credential/token formats (`asp_`, `sk-`, `hht_`, `ghp_`, `github_pat_`,
  `AKIA`, `xox[baprs]-`, `PRIVATE KEY`, `Bearer`)
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

FORBIDDEN_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".zip", ".tar", ".gz", ".7z", ".whl", ".so", ".dll", ".exe", ".pyc", ".pyd",
    ".db", ".sqlite", ".sqlite3", ".parquet", ".feather", ".pkl", ".pickle",
}
SECRET_PATTERNS = [
    re.compile(r"\basp_[0-9a-fA-F]{24,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\bhht_[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{20,}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE),
]
MAX_FILES = 50
MAX_FILE_BYTES = 500_000
MAX_TOTAL_BYTES = 2_000_000


def _safe_read_utf8(path: Path) -> tuple[str | None, str | None]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, f"OSError reading {path.name}: {exc}"
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, f"Invalid UTF-8 in {path.name}: {exc}"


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

        try:
            raw = item.read_bytes()
        except OSError as exc:
            errors.append(f"Unreadable file {rel}: {exc}")
            files_checked.append({"path": rel, "bytes": 0, "utf8_valid": False})
            continue

        fsize = len(raw)
        total_bytes += fsize
        if fsize > MAX_FILE_BYTES:
            errors.append(f"File exceeds 500KB limit ({fsize} bytes): {rel}")
        if b"\x00" in raw:
            errors.append(f"Binary NUL byte detected in file: {rel}")

        try:
            text = raw.decode("utf-8")
            utf8_ok = True
        except UnicodeDecodeError as exc:
            errors.append(f"Invalid UTF-8 encoding in {rel}: {exc}")
            files_checked.append({"path": rel, "bytes": fsize, "utf8_valid": False})
            continue

        for pat in SECRET_PATTERNS:
            m = pat.search(text)
            if m:
                errors.append(f"Potential credential/token leak in {rel}: '{m.group(0)[:12]}...'")

        files_checked.append({"path": rel, "bytes": fsize, "utf8_valid": utf8_ok})

    if len(files_checked) > MAX_FILES:
        errors.append(f"File count {len(files_checked)} exceeds limit of {MAX_FILES}")
    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Total size {total_bytes} bytes exceeds 2MB limit ({MAX_TOTAL_BYTES})")

    skill_md = pkg_dir / "SKILL.md"
    if not skill_md.is_file():
        errors.append("Missing required root file: SKILL.md")
    else:
        stext, serr = _safe_read_utf8(skill_md)
        if serr:
            errors.append(serr)
        elif stext is not None:
            norm_s = stext.replace("\r\n", "\n")
            if not norm_s.startswith("---\n"):
                errors.append("SKILL.md must begin with YAML frontmatter '---'")
            else:
                end_idx = norm_s.find("\n---\n", 4)
                if end_idx < 0:
                    errors.append("SKILL.md YAML frontmatter closing '---' line not found")
                else:
                    fm_str = norm_s[4:end_idx]
                    try:
                        import yaml  # type: ignore

                        fm_obj = yaml.safe_load(fm_str)
                        if not isinstance(fm_obj, dict):
                            errors.append("SKILL.md YAML frontmatter did not parse to a mapping")
                        else:
                            nm = fm_obj.get("name")
                            desc = fm_obj.get("description")
                            if not isinstance(nm, str) or not re.match(r"^[a-z0-9][a-z0-9\-]*$", nm.strip()):
                                errors.append("SKILL.md frontmatter 'name' must be a non-empty kebab-case string")
                            if not isinstance(desc, str) or not desc.strip():
                                errors.append("SKILL.md frontmatter 'description' must be a non-empty string")
                    except ImportError:
                        if not re.search(r"^name:\s*[a-z0-9][a-z0-9\-]*\s*$", fm_str, re.MULTILINE):
                            errors.append("SKILL.md frontmatter missing valid kebab-case 'name:'")
                        if not re.search(r"^description:\s*\S+", fm_str, re.MULTILINE):
                            errors.append("SKILL.md frontmatter missing 'description:'")
                    except Exception as exc:
                        errors.append(f"Invalid YAML syntax in SKILL.md frontmatter: {exc}")

    sub_md = pkg_dir / "SUBMISSION.md"
    if not sub_md.is_file():
        errors.append("Missing required root file: SUBMISSION.md")
    else:
        sub_text, sub_err = _safe_read_utf8(sub_md)
        if sub_err:
            errors.append(sub_err)
        elif sub_text is not None:
            for sec in ("好任务", "好作品", "好效果"):
                if not re.search(rf"^#{{1,4}}\s+.*{sec}", sub_text, re.MULTILINE):
                    errors.append(f"SUBMISSION.md missing required Markdown heading for '{sec}'")

    if not (pkg_dir / "README.md").is_file():
        warnings.append("Recommended root file README.md not found")

    gh_file = pkg_dir / "GITHUB_URL.txt"
    if not gh_file.is_file():
        warnings.append("Optional GITHUB_URL.txt not present (omit if no public GitHub repository URL is published yet)")
    else:
        gh_text, gh_err = _safe_read_utf8(gh_file)
        if gh_err:
            errors.append(gh_err)
        elif gh_text is not None:
            first_ln = gh_text.splitlines()[0].strip() if gh_text.splitlines() else ""
            if not re.match(r"^https://github\.com/[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+(?:/.*)?$", first_ln):
                errors.append(f"GITHUB_URL.txt first line must be a valid https://github.com/<owner>/<repo> URL, got: {first_ln!r}")

    return {
        "passed": len(errors) == 0,
        "file_count": len(files_checked),
        "total_bytes": total_bytes,
        "errors": errors,
        "warnings": warnings,
        "files": files_checked,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit sci-data-cleaning-auditor package for contest compliance")
    ap.add_argument("pkg_dir", nargs="?", default=str(Path(__file__).resolve().parent.parent))
    args = ap.parse_args()
    res = audit_package(Path(args.pkg_dir))
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
