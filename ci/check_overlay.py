#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check cross-file build requirements of the applied Firefox overlay."""
import ast
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]


def check_generated_preferences(source):
    include = Path(source) / 'obj-nullfox/dist/include/mozilla'
    wrapper = include / 'StaticPrefs_nullfox.h'
    definitions = include / 'StaticPrefList_nullfox.h'
    for header in (wrapper, definitions):
        if not header.is_file():
            raise RuntimeError(f'{header.name} was not exported')
    if '#include "mozilla/StaticPrefList_nullfox.h"' not in wrapper.read_text(encoding='utf-8'):
        raise RuntimeError('StaticPrefs_nullfox.h does not include its preference definitions')
    content = definitions.read_text(encoding='utf-8')
    for getter in ('nullfox_vpn_armed', 'nullfox_vpn_broker_port'):
        if not re.search(r'\b' + re.escape(getter) + r'\b', content):
            raise RuntimeError(f'Missing generated preference getter: {getter}')
    print(f'Generated preference wrapper and definitions verified: {include}')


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
    package = (source / 'browser/installer/package-manifest.in').read_text(encoding='utf-8')
    for entry in ('@RESPATH@/browser/chrome/nullfox@JAREXT@', '@RESPATH@/browser/chrome/nullfox.manifest'):
        if entry not in package:
            raise RuntimeError(f'Missing packaged settings resource: {entry}')
    print('Applied overlay preference headers and packaged settings resources are registered')


if __name__ == '__main__':
    check(Path(sys.argv[1]))
