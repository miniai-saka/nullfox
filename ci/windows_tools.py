#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Locate the runner's installed MSVC and SDK instead of downloading another SDK."""
import json
import os
from pathlib import Path
import subprocess


def version_key(value):
    try:
        return tuple(int(part) for part in value.split('.'))
    except ValueError:
        return ()


def select_toolset(installation):
    installation = Path(installation).resolve()
    base = installation / 'VC/Tools/MSVC'
    if not base.is_dir():
        raise RuntimeError('The installed Visual Studio does not contain MSVC tools')
    default_file = installation / 'VC/Auxiliary/Build/Microsoft.VCToolsVersion.default.txt'
    preferred = default_file.read_text(encoding='utf-8-sig').strip() if default_file.exists() else ''
    candidates = sorted(base.iterdir(), key=lambda path: version_key(path.name), reverse=True)
    if preferred:
        candidates = [base / preferred] + candidates
    for path in candidates:
        if not path.resolve().is_relative_to(base.resolve()):
            continue
        if (path / 'include/vcruntime.h').is_file() and (path / 'lib/x64/vcruntime.lib').is_file():
            return path.resolve()
    raise RuntimeError('No complete x64 MSVC headers and libraries were found')


def select_sdk(roots):
    found = []
    for root in roots:
        root = Path(root).resolve()
        include = root / 'Include'
        if not include.is_dir():
            continue
        for version in include.iterdir():
            key = version_key(version.name)
            if not key:
                continue
            files = [version / 'um/Windows.h', version / 'shared/sdkddkver.h', version / 'ucrt/stdio.h',
                     root / 'Lib' / version.name / 'um/x64/kernel32.lib',
                     root / 'Lib' / version.name / 'ucrt/x64/ucrt.lib']
            if all(path.is_file() for path in files):
                found.append((key, root, version.name))
    if not found:
        raise RuntimeError('No complete installed x64 Windows SDK was found')
    _, root, version = max(found, key=lambda value: value[0])
    return root, version


def discover():
    import winreg
    vswhere = Path(os.environ['ProgramFiles(x86)']) / 'Microsoft Visual Studio/Installer/vswhere.exe'
    if not vswhere.is_file():
        raise RuntimeError('vswhere.exe was not found on the Windows runner')
    result = subprocess.run([str(vswhere), '-latest', '-products', '*', '-requires',
                             'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-format', 'json', '-utf8'],
                            capture_output=True, text=True, encoding='utf-8-sig', check=True, timeout=30,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    installations = json.loads(result.stdout)
    if not installations:
        raise RuntimeError('The Windows runner has no supported Visual Studio C++ installation')
    toolset = select_toolset(installations[0]['installationPath'])
    roots = []
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows Kits\Installed Roots',
                                0, winreg.KEY_READ | view) as key:
                roots.append(winreg.QueryValueEx(key, 'KitsRoot10')[0])
        except OSError:
            pass
    sdk, version = select_sdk(roots)
    print(f'Using installed MSVC {toolset.name}: {toolset}', flush=True)
    print(f'Using installed Windows SDK {version}: {sdk}', flush=True)
    return {'VC_PATH': str(toolset), 'WINDOWSSDKDIR': str(sdk)}


if __name__ == '__main__':
    if os.name != 'nt':
        raise SystemExit('This command is only supported on Windows')
    values = discover()
    with Path(os.environ['GITHUB_ENV']).open('a', encoding='utf-8') as target:
        for key, value in values.items():
            if '\n' in value or '\r' in value:
                raise RuntimeError('Invalid tool path')
            target.write(f'{key}={value}\n')
