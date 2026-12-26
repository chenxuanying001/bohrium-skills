"""Offline, synthetic reader compatibility tests. Run with python -B examples/check_backends.py."""
from __future__ import annotations
import json
import logging
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preflight as pf


def make_pdf(path):
    """A text-only two-page PDF, including a short page. No PDF writer needed."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>"]
    for n in (5, 6):
        objects.append((f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 360 410] "
                        "/Resources << /Font << /F1 7 0 R >> >> "
                        f"/Contents {n} 0 R >>").encode())
    for text in ("Two independent observations were recorded.", "Appendix"):
        ops = f"BT /F1 11 Tf 24 300 Td ({text}) Tj ET".encode()
        objects.append(f"<< /Length {len(ops)} >>\nstream\n".encode() + ops + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    buf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(buf))
        buf.extend(f"{n} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(buf)
    buf.extend(b"xref\n0 8\n0000000000 65535 f \n")
    for start in offsets:
        buf.extend(f"{start:010d} 00000 n \n".encode())
    buf.extend(f"trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(buf)


def exercise(folder):
    sample = folder / "paper example.pdf"
    bad = folder / "broken.pdf"
    make_pdf(sample)
    bad.write_bytes(b"not a PDF")
    original = sample.read_bytes()
    report = {"tested_readers": [], "skipped": []}
    caps = pf.probe_environment()
    names = ("pymupdf", "pdfplumber", "pypdf")
    installed = [name for name in names if caps["python_modules"].get(name)]
    fitz = pf.get_pymupdf()

    def probe(path, modules=(), **commands):
        profile = pf.inspect_pdf(path, {"python_modules": {n: n in modules for n in names},
                                        "cli_tools": commands})
        json.dumps(profile, allow_nan=False)
        for entry in profile["backend_attempts"]:
            assert str(folder) not in entry["reason"]
        return profile

    assert probe(sample)["status"] == "no_pdf_backend"
    assert probe(folder/"missing.pdf")["status"] == "missing_file"
    assert probe(sample, pdftotext=str(folder/"not-installed"))["status"] == "no_pdf_backend"
    with patch.object(pf, "_has_module", return_value=False), patch.object(pf.shutil, "which", return_value=None):
        isolated = pf.probe_environment()
        assert isolated["preferred_text_backend"] == "none"
        assert not isolated["available_text_backends"]
    # Imported but unrelated fitz package and broken binary module must not win selection.
    legacy = SimpleNamespace(open=lambda: None, Rect=object, Document=object, __name__="fitz")
    def fake_import(name):
        if name == "pymupdf":
            raise OSError("synthetic broken shared library")
        if name == "fitz":
            return legacy
        raise ImportError("missing optional library")
    with patch.object(pf, "_has_module", return_value=True), patch.object(
            pf.importlib, "import_module", side_effect=fake_import):
        assert pf.get_pymupdf() is legacy
        assert pf.get_pymupdf({"backend": "pdfplumber"}) is None
        env = pf.probe_environment()
        assert env["preferred_text_backend"] == "pymupdf"
        assert "pymupdf" in env["import_failures"] and not env["python_modules"]["pdfplumber"]
    with patch.object(pf, "_has_module", return_value=True), patch.object(
            pf.importlib, "import_module", return_value=SimpleNamespace(open=lambda: None)):
        assert pf.get_pymupdf() is None
    report["import_and_no_reader"] = "passed"
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=FutureWarning, message=r".*fitz.*deprecated.*")
        installed_alias = pf._usable("fitz", ("open", "Document", "Rect"), {})
    if installed_alias is not None:
        has_module = pf._has_module
        with patch.object(pf, "_has_module", side_effect=lambda n: n != "pymupdf" and has_module(n)):
            assert pf.get_pymupdf() is installed_alias
            assert probe(sample, ["pymupdf"])["page_count"] == 2
        report["real_legacy_alias"] = "passed"
    else:
        report["skipped"].append("installed fitz alias")
    info = caps["cli_tools"]["pdfinfo"]
    if info:
        assert probe(sample, pdfinfo=info)["status"] == "no_pdf_backend"
        assert probe(bad, pdfinfo=info)["status"] == "corrupt_or_unreadable_pdf"
        report["real_pdfinfo_only"] = "passed"
    else:
        report["skipped"].append("installed pdfinfo")
    for name in names:
        if name not in installed:
            report["skipped"].append(name)
            continue
        p = probe(sample, [name])
        assert p["status"] == "ok" and p["backend"] == name, p
        assert p["page_count"] == 2 and p["classification_counts"] == {"digital": 2}, p
        assert all(page["width"] == 360 and page["height"] == 410 for page in p["pages"])
        assert probe(bad, [name])["status"] == "corrupt_or_unreadable_pdf"
        report["tested_readers"].append(name)
    backup = [n for n in installed if n != "pymupdf"]
    if backup:
        fake = SimpleNamespace(open=lambda path: (_ for _ in ()).throw(OSError(str(path))))
        with patch.object(pf, "get_pymupdf", return_value=fake):
            switched = probe(sample, ["pymupdf", *backup])
        assert switched["backend"] == backup[0] and switched["status"] == "ok", switched
        assert len(switched["backend_attempts"]) == 2
        report["document_fallback"] = "passed"
    else:
        report["skipped"].append("secondary reader fallback")
    if fitz is not None and hasattr(fitz, "PDF_ENCRYPT_AES_128"):
        protected = folder/"protected.pdf"
        with fitz.open(str(sample)) as doc:
            doc.save(str(protected), encryption=fitz.PDF_ENCRYPT_AES_128,
                     owner_pw="synthetic-owner", user_pw="synthetic-reader")
        for name in installed:
            locked = probe(protected, [name])
            assert locked["status"] == "rejected_encrypted" and locked["locked"], locked
        assert len(probe(protected, installed)["backend_attempts"]) == 1
        if info:
            assert probe(protected, pdfinfo=info)["locked"]
        report["protected_pdf"] = installed
    else:
        report["skipped"].append("encrypted fixture writer")
    # CLI responses are simulated. A metadata-only installation cannot supply a text layer.
    def answer(text, status=0, error=""):
        return subprocess.CompletedProcess([], status, text, error)
    xml = '<doc><page width="360" height="410"><word>First</word></page><page width="320" height="410"><word>Second</word></page></doc>'
    with patch.object(pf.subprocess, "run", return_value=answer("Pages: 2\n")):
        assert probe(sample, pdfinfo="info")["status"] == "no_pdf_backend"
    for name, result in (("pdftotext", xml), ("pdftohtml", xml.replace("word", "text"))):
        with patch.object(pf.subprocess, "run", return_value=answer(result)):
            p = probe(sample, **{name:name})
        assert p["poppler_tool"] == name and p["page_count"] == 2
        assert p["pages"][1]["width"] == 320 and p["pages"][1]["char_count"] == 6
    with patch.object(pf.subprocess, "run", side_effect=[answer("", 2), answer("First\fSecond\f")]):
        p = probe(sample, pdftotext="text")
        assert p["page_count"] == 2 and not p["pages"][0]["geometry_verified"]
    with patch.object(pf.subprocess, "run", return_value=answer("", 1, "Incorrect password")):
        assert probe(sample, pdftotext="text")["status"] == "rejected_encrypted"
    with patch.object(pf.subprocess, "run", side_effect=subprocess.TimeoutExpired("info",30)):
        assert probe(sample, pdfinfo="info")["status"] == "no_pdf_backend"
    assert sample.read_bytes() == original
    report["mock_poppler"] = "passed"
    return report


if __name__ == "__main__":
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory() as root:
        print(json.dumps(exercise(Path(root)), ensure_ascii=False))

