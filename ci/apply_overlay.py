#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import urllib.request

ROOT = Path(__file__).resolve().parents[1]

def apply(source, fetch=False):
    manifest = json.loads((ROOT / 'ci/patches.json').read_text(encoding='utf-8'))
    upstream = json.loads((ROOT / 'upstream.json').read_text())
    for path, item in manifest.items():
        target = source / path
        if fetch:
            target.parent.mkdir(parents=True, exist_ok=True)
            with urllib.request.urlopen(f"https://raw.githubusercontent.com/mozilla-firefox/firefox/{upstream['commit']}/{path}", timeout=90) as response:
                target.write_bytes(response.read())
        data = target.read_bytes()
        if hashlib.sha256(data).hexdigest() != item['sha256']:
            raise RuntimeError(f'Upstream source mismatch: {path}')
        content = data.decode('utf-8')
        for edit in item['edits']:
            if content.count(edit['before']) != edit['count']:
                raise RuntimeError(f'Patch anchor mismatch: {path}')
            content = content.replace(edit['before'], edit['after'], edit['count'])
        target.write_text(content, encoding='utf-8', newline='\n')
        print(f'Verified and patched: {path}', flush=True)
    shutil.copytree(ROOT / 'firefox', source / 'browser/components/nullfox', dirs_exist_ok=True)
    print(f"Applied checked overlays to Firefox {upstream['version']}")

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('--fetch', action='store_true')
    args = parser.parse_args()
    apply(args.source.resolve(), args.fetch)
