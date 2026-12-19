#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import os
from pathlib import Path
import shutil
import sys

if os.environ.get('GITHUB_ACTIONS') != 'true':
    sys.exit('Cleanup is restricted to disposable GitHub-hosted runners.')
if os.name == 'nt':
    targets = [r'C:\hostedtoolcache\windows\CodeQL', r'C:\Program Files\Android',
               r'C:\SeleniumWebDrivers', r'C:\Program Files\Microsoft SDKs\Azure',
               r'C:\Program Files\dotnet', r'C:\hostedtoolcache\windows\Java_Temurin-Hotspot_jdk']
else:
    targets = ['/usr/share/dotnet', '/usr/local/lib/android', '/usr/local/.ghcup',
               '/usr/share/swift', '/opt/ghc', '/opt/hostedtoolcache/CodeQL', '/opt/az']
for value in targets:
    path = Path(value)
    # Refuse symlinks and verify the resolved absolute deletion target exactly.
    if path.is_symlink() or str(path.resolve()).casefold() != str(path.absolute()).casefold():
        continue
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
free = shutil.disk_usage(os.environ['GITHUB_WORKSPACE']).free / 1024**3
print(f'Free build disk: {free:.1f} GiB')
if free < 40:
    sys.exit('At least 40 GiB free disk is required before downloading Firefox.')
