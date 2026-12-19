#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
suffix = '.exe' if os.name == 'nt' else ''
platform = 'windows-x64' if os.name == 'nt' else 'linux-x64'
dist = ROOT / 'dist'
dist.mkdir(exist_ok=True)
payload = ROOT / 'build/payload.tar'
with tarfile.open(payload, 'w') as tar:
    for path in sorted((ROOT / 'build/application').iterdir()):
        tar.add(path, arcname=path.name)
binary = ROOT / 'build/native' / ('nullfox-portable' + suffix)
output = dist / ('nullfox-portable-' + platform + suffix)
shutil.copyfile(binary, output)
digest = hashlib.sha256()
with payload.open('rb') as source, output.open('ab') as target:
    while chunk := source.read(1024 * 1024): digest.update(chunk); target.write(chunk)
    target.write(struct.pack('<Q', payload.stat().st_size) + digest.digest() + b'NULLFOX1')
output.chmod(0o755)
archive = dist / ('nullfox-' + platform + '.7z')
sevenzip = shutil.which('7zz') or shutil.which('7z')
if not sevenzip: raise RuntimeError('7-Zip is required')
subprocess.run([sevenzip, 'a', '-t7z', '-mx=9', '-m0=lzma2', '-md=256m', '-mfb=273', '-ms=on', '-mmt=2', str(archive), output.name], cwd=dist, check=True)
subprocess.run([sevenzip, 't', str(archive)], check=True)
output.unlink()
payload.unlink()
print(f'Packaged {archive.name} ({archive.stat().st_size / 1024**2:.1f} MiB)')
