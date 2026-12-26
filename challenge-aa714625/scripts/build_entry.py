#!/usr/bin/env python3
"""Rebuild the standalone CLI by concatenating the named, readable in-package source modules."""
from pathlib import Path
import ast
base = Path(__file__).resolve().parent

def build():
    parts = ['#!/usr/bin/env python3\n"""Self-contained exporter. Edit scripts/ sources and run scripts/build_entry.py to rebuild."""\nfrom __future__ import annotations']
    parts.append("""if __name__ == '__main__':
    # Headless Linux runners can mount both HOME and the entire input tree read-only.
    import os, sys, tempfile, atexit
    sys.dont_write_bytecode = True
    os.environ['MPLBACKEND'] = 'Agg'
    _cache_path = os.environ.get('MPLCONFIGDIR')
    if not _cache_path or not os.path.isdir(_cache_path) or not os.access(_cache_path, os.W_OK | os.X_OK):
        _artwork_cache = tempfile.TemporaryDirectory(prefix='artwork-')
        atexit.register(_artwork_cache.cleanup)
        os.environ['MPLCONFIGDIR'] = _artwork_cache.name
        os.environ['XDG_CACHE_HOME'] = _artwork_cache.name
    if hasattr(sys.stdout, 'reconfigure') and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
""")
    for name in ('spec_parser','contract_guard','outline','figure_adapter','pdf_compat','exporters','preflight_inspector','journal_report','export_core'):
        lines = (base / (name+'.py')).read_text(encoding='utf8').splitlines()
        for node in ast.parse('\n'.join(lines)).body:
            skip = (isinstance(node,ast.ImportFrom) and (node.level or node.module.startswith('scripts.') or node.module=='__future__'))
            if name=='contract_guard':
                skip |= isinstance(node,ast.FunctionDef) and node.name=='main'
                skip |= isinstance(node,ast.If) and ast.unparse(node.test).startswith('__name__')
            if name=='export_core':
                skip |= isinstance(node,ast.FunctionDef) and node.name=='_resolve_skill_root'
                skip |= isinstance(node,(ast.If,ast.Assign)) and 'SKILL_ROOT' in ast.unparse(node)
            if skip:
                for i in range(node.lineno-1,node.end_lineno):lines[i]=''
        parts.append('# ===== '+name+' =====\n'+'\n'.join(lines[1:]).strip())
    output = '\n\n'.join(parts)+'\n'
    compile(output,'export_artwork.py','exec')
    (base.parent/'export_artwork.py').write_bytes(output.encode('utf8'))
if __name__=='__main__':build()
