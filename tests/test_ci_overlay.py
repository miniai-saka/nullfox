# SPDX-License-Identifier: MIT
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci'))
from check_overlay import check_generated_preferences


class GeneratedPreferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name)
        self.include = self.source / 'obj-nullfox/dist/include/mozilla'
        self.include.mkdir(parents=True)
        (self.include / 'StaticPrefs_nullfox.h').write_text(
            '#include "mozilla/StaticPrefListBegin.h"\n'
            '#include "mozilla/StaticPrefList_nullfox.h"\n'
            '#include "mozilla/StaticPrefListEnd.h"\n', encoding='utf-8')
        self.definitions = self.include / 'StaticPrefList_nullfox.h'
        self.definitions.write_text(
            'ALWAYS_PREF("nullfox.vpn.armed", nullfox_vpn_armed, nullfox_vpn_armed, RelaxedAtomicBool, false)\n'
            'ALWAYS_PREF("nullfox.vpn.broker_port", nullfox_vpn_broker_port, nullfox_vpn_broker_port, RelaxedAtomicUint32, 0)\n',
            encoding='utf-8')

    def test_wrapper_and_separate_macro_definitions_are_accepted(self):
        check_generated_preferences(self.source)

    def test_missing_definition_is_rejected_even_when_wrapper_exists(self):
        self.definitions.write_text('nullfox_vpn_broker_port\n', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, 'Missing generated preference getter: nullfox_vpn_armed'):
            check_generated_preferences(self.source)

    def test_missing_exported_definition_header_is_rejected(self):
        self.definitions.unlink()
        with self.assertRaisesRegex(RuntimeError, 'StaticPrefList_nullfox.h was not exported'):
            check_generated_preferences(self.source)


if __name__ == '__main__':
    unittest.main()
