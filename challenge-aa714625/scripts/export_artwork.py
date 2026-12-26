#!/usr/bin/env python3
"""Forwarding CLI wrapper so both `$SKILL_ROOT/export_artwork.py` and `$SKILL_ROOT/scripts/export_artwork.py` work identically."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
ROOT_ENTRY = SKILL_ROOT / "export_artwork.py"

# Always place SKILL_ROOT at sys.path[0] ahead of scripts/ to prevent recursive self-import
sys.path = [p for p in sys.path if Path(p or ".").resolve() != SKILL_ROOT.resolve()]
sys.path.insert(0, str(SKILL_ROOT))

_spec = importlib.util.spec_from_file_location("_root_export_artwork", str(ROOT_ENTRY))
if _spec is None or _spec.loader is None:
    raise RuntimeError(f"Cannot load root export_artwork.py at {ROOT_ENTRY}")
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

if __name__ == "__main__":
    raise SystemExit(_mod.main())

