#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Update runtime modules only when the retained compiled inputs are unchanged."""
import ast
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from browser_tests import apply_test_overlay, restore_portable

ROOT = Path(__file__).resolve().parents[1]
COMPILED_INPUTS = (
    'upstream.json', 'ci/patches.json', 'ci/mozconfig', 'ci/locales.json',
    'ci/build_firefox.py', 'ci/localization.py', 'firefox/components.conf', 'firefox/jar.mn',
)


def module_manifest(data):
    tree = ast.parse(data)
    modules = []
    retained = []
    for node in tree.body:
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == 'EXTRA_JS_MODULES':
            values = ast.literal_eval(node.value)
            if not isinstance(node.op, ast.Add) or not isinstance(values, list) or any(
                    not isinstance(name, str) or not re.fullmatch(r'Nullfox\w+\.sys\.mjs', name) for name in values):
                raise RuntimeError('Unsupported JavaScript module manifest')
            modules.extend(values)
        else:
            retained.append(ast.dump(node, include_attributes=False))
    if not modules or len(set(modules)) != len(modules):
        raise RuntimeError('Invalid JavaScript module registration')
    return modules, retained


def verify_compiled_inputs(previous, current):
    for name in COMPILED_INPUTS:
        if previous(name) != current(name):
            raise RuntimeError(f'Compiled input changed; run a full browser build: {name}')
    _, old_manifest = module_manifest(previous('firefox/moz.build'))
    _, new_manifest = module_manifest(current('firefox/moz.build'))
    if old_manifest != new_manifest:
        raise RuntimeError('Browser component registration changed; run a full browser build')


def git_bytes(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, timeout=90)


def load_run(value):
    if not value.isdecimal() or len(value) > 20:
        raise RuntimeError('Expected a numeric build run ID')
    repo = os.environ['GITHUB_REPOSITORY']
    data = json.loads(subprocess.check_output(
        ['gh', 'api', f'repos/{repo}/actions/runs/{value}'], cwd=ROOT, timeout=60))
    if data['repository']['full_name'] != repo or data['status'] != 'completed' or data['conclusion'] != 'success':
        raise RuntimeError('The source build must be a successful run in this repository')
    revision = data['head_sha']
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise RuntimeError('Invalid source revision')
    subprocess.run(['git', 'fetch', '--depth=1', '--no-tags', 'origin', revision], cwd=ROOT, timeout=120, check=True)
    return {'run': value, 'revision': revision}


def validate():
    base = load_run(os.environ['BASE_BUILD_RUN_ID'])
    native = load_run(os.environ['NATIVE_BUILD_RUN_ID'])
    current = git_bytes('rev-parse', 'HEAD').decode().strip()
    verify_compiled_inputs(lambda path: git_bytes('show', base['revision'] + ':' + path),
                           lambda path: git_bytes('show', 'HEAD:' + path))
    if git_bytes('rev-parse', native['revision'] + ':native') != git_bytes('rev-parse', 'HEAD:native'):
        raise RuntimeError('Native sources changed since the helper build')
    modules, _ = module_manifest(git_bytes('show', 'HEAD:firefox/moz.build'))
    if set(modules) != {p.name for p in (ROOT / 'firefox').glob('Nullfox*.sys.mjs')}:
        raise RuntimeError('Module registration differs from packaged sources')
    (ROOT / 'build').mkdir(exist_ok=True)
    (ROOT / 'build/reuse-source.json').write_text(json.dumps(
        {'browser': base, 'native': native, 'current': current}), encoding='utf-8')
    print('Retained browser compiled inputs and fresh native source revision verified', flush=True)


def stage():
    provenance = json.loads((ROOT / 'build/reuse-source.json').read_text(encoding='utf-8'))
    runtime = restore_portable()
    out = ROOT / 'build/application'
    if out.exists():
        raise RuntimeError('Application staging directory must be empty')
    shutil.copytree(runtime, out)
    apply_test_overlay(out)
    for path in (ROOT / 'build/native').iterdir():
        if path.is_dir():
            shutil.copytree(path, out / path.name, dirs_exist_ok=True)
        else:
            shutil.copy2(path, out / path.name)
    for name in ('LICENSE', 'LICENSE-MPL-2.0', 'THIRD_PARTY_NOTICES.md'):
        shutil.copy2(ROOT / name, out / ('Nullfox-' + name))
    with (out / 'Nullfox-Source.txt').open('a', encoding='utf-8') as source:
        source.write('\nNullfox revision: ' + provenance['current'] +
                     '\nCompiled browser revision: ' + provenance['browser']['revision'] +
                     '\nNative source revision: ' + provenance['native']['revision'] + '\n')
    platform = 'windows-x64' if os.name == 'nt' else 'linux-x64'
    (ROOT / 'dist' / f'nullfox-{platform}.7z').unlink()
    print('Current modules, settings, native helpers, and license texts staged for portable packaging', flush=True)


if __name__ == '__main__':
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise RuntimeError('Packaging runs only in GitHub Actions')
    import sys
    {'validate': validate, 'stage': stage}[sys.argv[1]]()
