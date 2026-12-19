#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
source = Path(os.environ['RUNNER_TEMP']) / 'nullfox-source'
upstream = json.loads((ROOT / 'upstream.json').read_text())
env = os.environ.copy()
env.update(MOZBUILD_STATE_PATH=str(Path(os.environ['RUNNER_TEMP']) / 'mozbuild'),
           MOZ_AUTOMATION='1', MOZ_CRASHREPORTER_DISABLE='1', MACH_HIDE_DEV_DRIVE_SUGGESTION='1')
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
commands = [ ['bootstrap', '--application-choice=browser', '--no-system-changes', '--no-agentic-tools'], ['build'], ['package'] ]
for command in commands:
    subprocess.run([sys.executable, 'mach', '--no-interactive', *command], cwd=source, env=env, check=True)
out = ROOT / 'build/application'
shutil.copytree(source / 'obj-nullfox/dist/bin', out, symlinks=True, dirs_exist_ok=True)
for file in (ROOT / 'build/native').iterdir():
    if file.is_dir(): shutil.copytree(file, out / file.name, dirs_exist_ok=True)
    else: shutil.copy2(file, out / file.name)
for name in ['LICENSE', 'LICENSE-MPL-2.0', 'THIRD_PARTY_NOTICES.md']:
    shutil.copy2(ROOT / name, out / ('Nullfox-' + name))
(out / 'Nullfox-Source.txt').write_text('Source: https://github.com/miniai-saka/nullfox\nFirefox upstream: ' + upstream['commit'] + '\n', encoding='utf-8')
