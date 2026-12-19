#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check cross-file build requirements of the applied Firefox overlay."""
import ast
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]


def check(source):
    source = Path(source)
    tree = ast.parse((source / 'modules/libpref/moz.build').read_text(encoding='utf-8'))
    groups = set()
    for node in ast.walk(tree):
        value = None
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'pref_groups' for target in node.targets):
            value = node.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == 'pref_groups':
            value = node.value
        if isinstance(value, (ast.List, ast.Tuple)):
            groups.update(ast.literal_eval(value))
    manifest = json.loads((ROOT / 'ci/patches.json').read_text(encoding='utf-8'))
    for path in manifest:
        if Path(path).suffix not in {'.cpp', '.h'}:
            continue
        text = (source / path).read_text(encoding='utf-8')
        for group in re.findall(r'#include "mozilla/StaticPrefs_(\w+)\.h"', text):
            if group not in groups:
                raise RuntimeError(f'{path}: StaticPrefs_{group}.h is not registered in pref_groups')
    prefs = (source / 'modules/libpref/init/StaticPrefList.yaml').read_text(encoding='utf-8')
    for group in re.findall(r'^- name: (nullfox)\.', prefs, flags=re.MULTILINE):
        if group not in groups:
            raise RuntimeError(f'{group}: missing generated preference header group')
    print('Applied overlay preference headers are registered')


if __name__ == '__main__':
    check(Path(sys.argv[1]))
