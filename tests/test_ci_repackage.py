# SPDX-License-Identifier: MIT
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ci'))
from repackage import COMPILED_INPUTS, verify_compiled_inputs


class RuntimeUpdateProvenance(unittest.TestCase):
    def setUp(self):
        self.base = {name: (ROOT / name).read_bytes() for name in COMPILED_INPUTS}
        self.base['firefox/moz.build'] = (ROOT / 'firefox/moz.build').read_bytes()

    def test_native_socket_guard_or_upstream_change_requires_full_build(self):
        for name in ('ci/patches.json', 'upstream.json', 'ci/locales.json'):
            updated = self.base | {name: self.base[name] + b' '}
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'full browser build'):
                verify_compiled_inputs(self.base.__getitem__, updated.__getitem__)

    def test_module_addition_is_allowed_but_component_registration_change_is_not(self):
        updated = self.base.copy()
        updated['firefox/moz.build'] = updated['firefox/moz.build'].replace(
            b'EXTRA_JS_MODULES += [', b'EXTRA_JS_MODULES += ["NullfoxFixture.sys.mjs",')
        verify_compiled_inputs(self.base.__getitem__, updated.__getitem__)
        updated['firefox/moz.build'] += b'\nSOURCES += ["unexpected.cpp"]\n'
        with self.assertRaisesRegex(RuntimeError, 'registration changed'):
            verify_compiled_inputs(self.base.__getitem__, updated.__getitem__)


if __name__ == '__main__':
    unittest.main()
