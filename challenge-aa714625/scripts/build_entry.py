#!/usr/bin/env python3
"""Rebuild the standalone CLI by concatenating the named, readable in-package source modules."""
from pathlib import Path
import ast
base = Path(__file__).resolve().parent

def build():
    parts = ['#!/usr/bin/env python3\n"""Self-contained exporter. Edit scripts/ sources and run scripts/build_entry.py to rebuild."""\nfrom __future__ import annotations']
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
    (base.parent/'export_artwork.py').write_text(output,encoding='utf8')
if __name__=='__main__':build()
