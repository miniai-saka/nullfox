# SPDX-License-Identifier: MIT
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci'))
from windows_tools import select_sdk, select_toolset


class WindowsToolDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def touch(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def add_sdk(self, version, complete=True):
        for relative in ['Include/{v}/um/Windows.h', 'Include/{v}/shared/sdkddkver.h',
                         'Include/{v}/ucrt/stdio.h', 'Lib/{v}/um/x64/kernel32.lib',
                         'Lib/{v}/ucrt/x64/ucrt.lib']:
            if complete or 'Lib/' not in relative:
                self.touch(relative.format(v=version))

    def test_newest_complete_sdk_is_selected(self):
        self.add_sdk('10.0.26100.0')
        self.add_sdk('10.0.28000.0')
        self.add_sdk('10.0.99999.0', complete=False)
        sdk, version = select_sdk([self.root])
        self.assertEqual(sdk, self.root.resolve())
        self.assertEqual(version, '10.0.28000.0')

    def test_incomplete_sdk_fails_instead_of_falling_back_to_downloads(self):
        self.add_sdk('10.0.28000.0', complete=False)
        with self.assertRaisesRegex(RuntimeError, 'No complete installed'):
            select_sdk([self.root])

    def test_installed_default_toolset_is_preferred(self):
        for version in ['14.44.1', '14.50.1']:
            self.touch(f'VC/Tools/MSVC/{version}/include/vcruntime.h')
            self.touch(f'VC/Tools/MSVC/{version}/lib/x64/vcruntime.lib')
        default = self.root / 'VC/Auxiliary/Build/Microsoft.VCToolsVersion.default.txt'
        default.parent.mkdir(parents=True)
        default.write_text('14.44.1\n', encoding='utf-8')
        self.assertEqual(select_toolset(self.root).name, '14.44.1')


if __name__ == '__main__':
    unittest.main()
