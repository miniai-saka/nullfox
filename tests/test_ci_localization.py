# SPDX-License-Identifier: MIT
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci'))
from localization import validate_plan


class LocalizationPlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = {'locales': ['en-US', 'de', 'ja'], 'revision': 'a' * 40}
        self.changes = {name: {'platforms': ['linux64', 'win64'], 'revision': 'a' * 40}
                        for name in ['de', 'ja']}
        self.changes['ja-JP-mac'] = {'platforms': ['macosx64'], 'revision': 'a' * 40}

    def test_supported_desktop_locales_exclude_mac_only_localizations(self):
        self.assertEqual(validate_plan(self.plan, self.changes), self.plan)

    def test_mismatched_translation_revision_is_rejected(self):
        self.changes['ja']['revision'] = 'b' * 40
        with self.assertRaisesRegex(RuntimeError, 'revisions differ'):
            validate_plan(self.plan, self.changes)

    def test_omitted_language_is_rejected(self):
        plan = copy.deepcopy(self.plan)
        plan['locales'].remove('ja')
        with self.assertRaisesRegex(RuntimeError, 'include Japanese'):
            validate_plan(plan, self.changes)
