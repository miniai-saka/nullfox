#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import ast
import json
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
for file in [*ROOT.rglob('*.py'), *ROOT.rglob('*.conf'), *ROOT.rglob('moz.build')]:
    if 'build' not in file.relative_to(ROOT).parts:
        tree = ast.parse(file.read_text(encoding='utf-8'), str(file))
        if file.name == 'moz.build':
            for node in ast.walk(tree):
                if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id in {
                    'EXTRA_JS_MODULES', 'JAR_MANIFESTS', 'XPCOM_MANIFESTS'
                }:
                    values = ast.literal_eval(node.value)
                    if values != sorted(values, key=str.lower):
                        sys.exit(f'{file.relative_to(ROOT)}: {node.target.id} must be sorted')
for file in (ROOT / 'firefox').glob('*.mjs'):
    subprocess.run(['node', '--check', str(file)], check=True)
for file in (ROOT / 'native').rglob('*.csproj'):
    ET.parse(file)
ET.parse(ROOT / 'firefox/settings.xhtml')
subprocess.run(['node', '--experimental-vm-modules', '--test',
                *map(str, sorted((ROOT / 'tests').glob('*.test.mjs')))], check=True)
json.loads((ROOT / 'ci/patches.json').read_text(encoding='utf-8'))
for workflow in (ROOT / '.github/workflows').glob('*.yml'):
    if re.search(r'\$\{\{\s*secrets\.', workflow.read_text()):
        sys.exit('The build must not receive credentials from GitHub Secrets')
for file in ROOT.rglob('*'):
    if not file.is_file() or any(part in {'.git', 'build', 'dist', 'bin', 'obj', '__pycache__'} for part in file.relative_to(ROOT).parts): continue
    content = file.read_text(encoding='utf-8', errors='ignore')
    if re.search(r'(?:BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY|gh[pousr]_[A-Za-z0-9]{30}|C:[/\\]Users[/\\])', content):
        sys.exit(f'Private material or local absolute path found in {file.relative_to(ROOT)}')
print('Syntax, policy, XML, and public source checks passed')
