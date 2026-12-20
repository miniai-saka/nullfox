#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Prepare an isolated WebDriver environment and test the portable artifact."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tarfile
import time
import urllib.request
import zipfile

from process_runner import run_logged

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'build/webdriver'
LOGS = ROOT / 'build/ci-logs'
ASSETS = {
    'nt': ('geckodriver-v0.37.1-win64.zip', 'dfed9315abe8d2fbc1b6161a2ee8002452e79cf05ee92fdc653a4e26bc35edd8'),
    'posix': ('geckodriver-v0.37.1-linux64.tar.gz', 'e815130ea95983e162ae91843b48d3a3ce991735635fce83a647afde21e09f7e'),
}


def python_path():
    return TOOLS / 'venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def run(command, label, total=300, idle=120):
    env = os.environ.copy()
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    env.update(PYTHONNOUSERSITE='1', MOZ_HEADLESS='1')
    run_logged([str(arg) for arg in command], label=label, cwd=ROOT, env=env,
               log_dir=LOGS, timeout_s=total, idle_timeout_s=idle)


def fetch_driver():
    name, expected = ASSETS[os.name]
    archive = TOOLS / name
    url = 'https://github.com/mozilla/geckodriver/releases/download/v0.37.1/' + name
    for attempt in range(3):
        try:
            print(f'Downloading {name}, attempt {attempt + 1}/3', flush=True)
            digest = hashlib.sha256()
            size = 0
            with urllib.request.urlopen(url, timeout=30) as response, archive.open('wb') as output:
                while chunk := response.read(256 * 1024):
                    size += len(chunk)
                    if size > 32 * 1024**2:
                        raise RuntimeError('Unexpectedly large geckodriver archive')
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != expected:
                raise RuntimeError('Geckodriver archive checksum differs from the pinned release')
            break
        except (OSError, RuntimeError) as error:
            archive.unlink(missing_ok=True)
            if attempt == 2:
                raise
            print(f'Driver download failed: {error}', flush=True)
            time.sleep(2 ** attempt)
    executable = TOOLS / ('geckodriver.exe' if os.name == 'nt' else 'geckodriver')
    if os.name == 'nt':
        with zipfile.ZipFile(archive) as zipped, zipped.open(executable.name) as source, executable.open('wb') as output:
            shutil.copyfileobj(source, output)
    else:
        with tarfile.open(archive) as tar, tar.extractfile(executable.name) as source, executable.open('wb') as output:
            shutil.copyfileobj(source, output)
    executable.chmod(0o755)
    run([executable, '--version'], 'geckodriver-version', 30, 20)
    run([executable, '--help'], 'geckodriver-help', 30, 20)
    if '--allow-system-access' not in (LOGS / 'geckodriver-help.log').read_text(encoding='utf-8'):
        raise RuntimeError('Geckodriver does not support browser UI testing')


def prepare():
    TOOLS.mkdir(parents=True, exist_ok=True)
    run([sys.executable, '-m', 'venv', TOOLS / 'venv'], 'webdriver-venv', 180, 120)
    run([python_path(), '-I', '-m', 'pip', 'install', '--no-input', '--disable-pip-version-check',
         '--retries', '2', '--timeout', '30', '-r', ROOT / 'ci/browser-requirements.txt'],
        'webdriver-dependencies', 300, 120)
    fetch_driver()
    # Import in a fresh interpreter after installation, including on Linux.
    run([python_path(), '-I', '-u', ROOT / 'ci/verify_browser.py', '--check-tools'],
        'webdriver-preflight', 60, 45)


def restore_portable():
    platform = 'windows-x64' if os.name == 'nt' else 'linux-x64'
    archive = ROOT / 'dist' / f'nullfox-{platform}.7z'
    if not archive.is_file():
        raise RuntimeError(f'Missing portable build artifact: {archive.name}')
    sevenzip = shutil.which('7zz') or shutil.which('7z')
    if not sevenzip:
        raise RuntimeError('7-Zip is required to test the portable artifact')
    portable = ROOT / 'build/portable-tests'
    portable.mkdir(parents=True, exist_ok=True)
    run([sevenzip, 'x', '-y', '-o' + str(portable), archive], 'portable-unpack', 300, 120)
    suffix = '.exe' if os.name == 'nt' else ''
    executable = portable / f'nullfox-portable-{platform}{suffix}'
    executable.chmod(0o755)
    # Exercise the actual launcher, checksum validation, and runtime extraction.
    run([executable, '-headless', '--version'], 'portable-launch', 180, 120)
    runtimes = [path.parent for path in (portable / '.nullfox-runtime').glob('*/.complete')]
    if len(runtimes) != 1:
        raise RuntimeError('The portable launcher did not produce exactly one runtime')
    return runtimes[0]


def apply_test_overlay(application):
    """Exercise browser-only changes on an existing runtime before recompiling."""
    archive = application / 'browser/omni.ja'
    updated = archive.with_suffix('.updated')
    replacements = {'modules/' + path.name: path for path in (ROOT / 'firefox').glob('Nullfox*.sys.mjs')}
    replacements.update({'chrome/nullfox/content/' + name: ROOT / 'firefox' / name
                         for name in ('settings.xhtml', 'settings.css', 'settings.mjs')})
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(updated, 'w') as target:
        names = set(source.namelist())
        if 'modules/NullfoxService.sys.mjs' not in names or 'modules/NullfoxDownloads.sys.mjs' not in names:
            raise RuntimeError('The artifact does not contain the Nullfox browser modules')
        for info in source.infolist():
            if info.filename.startswith(('jsloader/', 'jssubloader/')):
                continue
            if info.filename in replacements:
                target.writestr(info, replacements[info.filename].read_bytes())
            else:
                with source.open(info) as entry, target.open(info, 'w') as output:
                    shutil.copyfileobj(entry, output)
        for name in replacements.keys() - names:
            target.writestr(name, replacements[name].read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    updated.replace(archive)
    print('Testing current JavaScript modules on the retained compiled runtime; no binary is published by this test.', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=('prepare', 'run'))
    parser.add_argument('--overlay-current-sources', action='store_true')
    args = parser.parse_args()
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise RuntimeError('Browser tests and tool installation run only in Actions')
    if args.phase == 'prepare':
        prepare()
    else:
        application = restore_portable()
        command = [python_path(), '-I', '-u', ROOT / 'ci/verify_browser.py', '--application', application]
        if args.overlay_current_sources:
            apply_test_overlay(application)
        run(command,
            'browser-integration', 900, 240)


if __name__ == '__main__':
    main()
