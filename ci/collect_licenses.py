#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import json
from pathlib import Path
import shutil
import subprocess
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
out = ROOT / 'build/native/third-party-licenses'
out.mkdir(parents=True, exist_ok=True)
raw = subprocess.check_output(['go', 'list', '-m', '-json', 'all'], cwd=ROOT / 'native/netstack', text=True)
decoder = json.JSONDecoder()
while raw.strip():
    value, index = decoder.raw_decode(raw.lstrip()); raw = raw.lstrip()[index:]
    if 'Dir' not in value or value.get('Main'): continue
    source = Path(value['Dir'])
    for name in ['LICENSE', 'COPYING', 'LICENSE.txt', 'NOTICE']:
        if (source / name).is_file():
            target = out / value['Path'].replace('/', '_')
            target.mkdir(exist_ok=True)
            shutil.copyfile(source / name, target / name)
with urllib.request.urlopen('https://raw.githubusercontent.com/bcgit/bc-csharp/release-2.7.0/LICENSE.md', timeout=60) as response:
    (out / 'BouncyCastle-LICENSE.md').write_bytes(response.read())
