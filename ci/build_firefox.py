#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
phase = sys.argv[1] if len(sys.argv) == 2 else 'all'
if phase not in {'all', 'prepare', 'configure', 'build', 'package'}:
    sys.exit('Expected prepare, configure, build, or package')
source = Path(os.environ['RUNNER_TEMP']) / 'nullfox-source'
upstream = json.loads((ROOT / 'upstream.json').read_text())
env = os.environ.copy()
# Taskcluster mode requires TASK_ID while generating toolchain definitions.
# GitHub Actions uses the regular bootstrap path instead.
env.pop('MOZ_AUTOMATION', None)
env.update(MOZBUILD_STATE_PATH=str(Path(os.environ['RUNNER_TEMP']) / 'mozbuild'),
           MOZ_CRASHREPORTER_DISABLE='1', MACH_HIDE_DEV_DRIVE_SUGGESTION='1')
if phase in {'all', 'prepare'}:
    subprocess.run(['git', '-c', 'core.autocrlf=false', 'clone', '--depth=1', '--single-branch', '--no-tags',
                    '--branch=FIREFOX_162_0_1_RELEASE', upstream['repository'] + '.git', str(source)], check=True)
    actual = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    if actual != upstream['commit']:
        sys.exit('Unexpected upstream commit')
    subprocess.run([sys.executable, str(ROOT / 'ci/apply_overlay.py'), str(source)], check=True)
    shutil.copyfile(ROOT / 'ci/mozconfig', source / '.mozconfig')
if os.name == 'nt':
    env['MOZILLABUILD'] = r'C:\mozilla-build'
    env['PATH'] = r'C:\mozilla-build\bin;C:\mozilla-build\msys2\usr\bin;' + env['PATH']
commands = {
    'prepare': ['bootstrap', '--application-choice=browser', '--no-system-changes', '--no-agentic-tools'],
    'configure': ['configure'],
    'build': ['build'],
    'package': ['package'],
}
for name, command in commands.items():
    if phase in {'all', name}:
        subprocess.run([sys.executable, 'mach', '--no-interactive', *command], cwd=source, env=env, check=True)
if phase not in {'all', 'package'}:
    sys.exit(0)
out = ROOT / 'build/application'
dist = source / 'obj-nullfox/dist'
staged = [p for p in dist.iterdir() if p.is_dir() and p.name != 'bin' and (p / 'application.ini').is_file()]
if len(staged) == 1:
    application = staged[0]
else:
    archives = [*dist.glob('*.tar.xz'), *dist.glob('*.tar.bz2'), *dist.glob('*.zip')]
    if len(archives) != 1:
        sys.exit('Cannot identify the packaged browser runtime')
    extracted = ROOT / 'build/unpacked'
    extracted.mkdir(parents=True, exist_ok=True)
    if archives[0].suffix == '.zip':
        with zipfile.ZipFile(archives[0]) as archive:
            archive.extractall(extracted)
    else:
        with tarfile.open(archives[0]) as archive:
            archive.extractall(extracted, filter='data')
    candidates = list(extracted.glob('*/application.ini'))
    if len(candidates) != 1:
        sys.exit('Invalid packaged browser layout')
    application = candidates[0].parent
# Ship the packager's runtime and dereference links into the build tree.
shutil.copytree(application, out, symlinks=False, dirs_exist_ok=True)
for file in (ROOT / 'build/native').iterdir():
    if file.is_dir(): shutil.copytree(file, out / file.name, dirs_exist_ok=True)
    else: shutil.copy2(file, out / file.name)
for name in ['LICENSE', 'LICENSE-MPL-2.0', 'THIRD_PARTY_NOTICES.md']:
    shutil.copy2(ROOT / name, out / ('Nullfox-' + name))
(out / 'Nullfox-Source.txt').write_text('Source: https://github.com/miniai-saka/nullfox\nFirefox upstream: ' + upstream['commit'] + '\n', encoding='utf-8')
