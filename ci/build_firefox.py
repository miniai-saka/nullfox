#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import zipfile

from process_runner import run_logged

ROOT = Path(__file__).resolve().parents[1]
PHASES = ('checkout', 'patch', 'configure', 'export', 'build', 'package')


def stage_application(source):
    out = ROOT / 'build/application'
    dist = source / 'obj-nullfox/dist'
    staged = [p for p in dist.iterdir() if p.is_dir() and p.name != 'bin' and (p / 'application.ini').is_file()]
    if len(staged) == 1:
        application = staged[0]
    else:
        archives = [*dist.glob('*.tar.xz'), *dist.glob('*.tar.bz2'), *dist.glob('*.zip')]
        if len(archives) != 1:
            raise RuntimeError('Cannot identify the packaged browser runtime')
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
            raise RuntimeError('Invalid packaged browser layout')
        application = candidates[0].parent
    print(f'Staging packaged runtime from {application}', flush=True)
    shutil.copytree(application, out, symlinks=False, dirs_exist_ok=True)
    for file in (ROOT / 'build/native').iterdir():
        if file.is_dir():
            shutil.copytree(file, out / file.name, dirs_exist_ok=True)
        else:
            shutil.copy2(file, out / file.name)
    for name in ['LICENSE', 'LICENSE-MPL-2.0', 'THIRD_PARTY_NOTICES.md']:
        shutil.copy2(ROOT / name, out / ('Nullfox-' + name))
    upstream = json.loads((ROOT / 'upstream.json').read_text())
    (out / 'Nullfox-Source.txt').write_text(
        'Source: https://github.com/miniai-saka/nullfox\nFirefox upstream: ' + upstream['commit'] + '\n', encoding='utf-8')
    print(f'Packaged runtime staged in {out}', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=('all', 'prepare', *PHASES), default='all', nargs='?')
    args = parser.parse_args()
    phases = PHASES if args.phase == 'all' else ('checkout', 'patch') if args.phase == 'prepare' else (args.phase,)
    source = Path(os.environ['RUNNER_TEMP']) / 'nullfox-source'
    upstream = json.loads((ROOT / 'upstream.json').read_text())
    env = os.environ.copy()
    # Taskcluster-specific mode prevents local toolchain graph generation.
    env.pop('MOZ_AUTOMATION', None)
    env.pop('WINSYSROOT', None)
    env.update(MOZBUILD_STATE_PATH=str(Path(os.environ['RUNNER_TEMP']) / 'mozbuild'),
               MOZ_CRASHREPORTER_DISABLE='1', MACH_HIDE_DEV_DRIVE_SUGGESTION='1',
               PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8', GIT_TERMINAL_PROMPT='0')
    if os.name == 'nt':
        env['MOZILLABUILD'] = r'C:\mozilla-build'
        env['PATH'] = r'C:\mozilla-build\bin;C:\mozilla-build\msys2\usr\bin;' + env['PATH']

    def run(command, label, directory, total=1800, idle=600):
        run_logged(command, label=label, cwd=directory, env=env,
                   log_dir=ROOT / 'build/ci-logs', timeout_s=total, idle_timeout_s=idle)

    for phase in phases:
        print(f'PHASE {phase}', flush=True)
        if phase == 'checkout':
            tag = 'FIREFOX_' + upstream['version'].replace('.', '_') + '_RELEASE'
            run(['git', '-c', 'core.autocrlf=false', '-c', 'http.lowSpeedLimit=1024',
                 '-c', 'http.lowSpeedTime=120', 'clone', '--progress', '--depth=1',
                 '--single-branch', '--no-tags', '--branch=' + tag,
                 upstream['repository'] + '.git', str(source)], 'checkout', ROOT, 1200, 300)
            actual = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'],
                                             text=True, timeout=30).strip()
            if actual != upstream['commit']:
                raise RuntimeError('Unexpected upstream commit')
            print(f'Pinned upstream commit verified: {actual}', flush=True)
        elif phase == 'patch':
            run([sys.executable, '-u', str(ROOT / 'ci/apply_overlay.py'), str(source)], 'apply-overlay', ROOT, 180, 120)
            config = (ROOT / 'ci/mozconfig').read_text(encoding='utf-8')
            if os.name == 'nt':
                # MSVC and the Windows SDK come from the hosted runner.
                config = config.replace('--enable-bootstrap\n', '--enable-bootstrap=-vs\n')
            (source / '.mozconfig').write_text(config, encoding='utf-8', newline='\n')
            run([sys.executable, '-u', str(ROOT / 'ci/check_overlay.py'), str(source)], 'check-overlay', ROOT, 120, 60)
            print('Required Mozilla compiler tools will be fetched during configure.', flush=True)
        else:
            if os.name == 'nt' and (not env.get('VC_PATH') or not env.get('WINDOWSSDKDIR')):
                raise RuntimeError('Run the installed Windows toolchain discovery step first')
            command = [sys.executable, '-u', 'mach', '--no-interactive']
            if phase == 'configure':
                run(command + ['configure'], phase, source, 2700, 900)
            elif phase == 'export':
                run(command + ['build', 'export'], phase, source, 1800, 600)
                generated = source / 'obj-nullfox/dist/include/mozilla/StaticPrefs_nullfox.h'
                if not generated.is_file():
                    raise RuntimeError('StaticPrefs_nullfox.h was not exported')
                content = generated.read_text(encoding='utf-8')
                for getter in ('nullfox_vpn_armed', 'nullfox_vpn_broker_port'):
                    if getter not in content:
                        raise RuntimeError(f'Missing generated preference getter: {getter}')
                print(f'Generated preference getters verified: {generated}', flush=True)
            elif phase == 'build':
                run(command + ['build'], phase, source, 18000, 1800)
            elif phase == 'package':
                run(command + ['package'], phase, source, 1800, 600)
                stage_application(source)


if __name__ == '__main__':
    main()
