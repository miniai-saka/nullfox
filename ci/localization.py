# SPDX-License-Identifier: MIT
"""Validate the release-matched localization checkout and locale selection."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def validate_plan(plan, changes):
    common = sorted(name for name, entry in changes.items()
                    if {'linux64', 'win64'}.issubset(entry['platforms']))
    if plan['locales'] != ['en-US', *common] or 'ja' not in common:
        raise RuntimeError('Locale selection must include Japanese and match the supported desktop locales')
    if {changes[name]['revision'] for name in common} != {plan['revision']}:
        raise RuntimeError('Localization revisions differ from the pinned Firefox release')
    return plan


def release_plan(source):
    plan = json.loads((ROOT / 'ci/locales.json').read_text(encoding='utf-8'))
    data = (Path(source) / 'browser/locales/l10n-changesets.json').read_bytes()
    if hashlib.sha256(data).hexdigest() != plan['changesets_sha256']:
        raise RuntimeError('Unexpected Firefox localization changesets')
    return validate_plan(plan, json.loads(data))
