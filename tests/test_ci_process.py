# SPDX-License-Identifier: MIT
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ci'))
from process_runner import BuildCommandError, run_logged


class ProcessSupervisionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def run_child(self, code, *, total=10, idle=5):
        captured = io.StringIO()
        environment = os.environ.copy()
        environment['UNUSED_TEST_SECRET'] = 'private-test-environment-value'
        with contextlib.redirect_stdout(captured):
            run_logged([sys.executable, '-u', '-c', code], label='fixture', cwd=self.root,
                       env=environment, log_dir=self.root, timeout_s=total, idle_timeout_s=idle,
                       heartbeat_s=0.1, snapshots=False)
        return captured.getvalue()

    def test_child_output_and_exit_are_saved_without_dumping_environment(self):
        output = self.run_child('print("fixture output")')
        self.assertIn('fixture output', output)
        self.assertNotIn('private-test-environment-value', output)
        summary = json.loads((self.root / 'fixture.json').read_text())
        self.assertEqual(summary['exit_code'], 0)
        self.assertIsNone(summary['timeout'])
        self.assertIn('fixture output', (self.root / 'fixture.log').read_text())

    def test_silent_process_produces_heartbeats_and_is_stopped(self):
        with self.assertRaisesRegex(BuildCommandError, 'no-output timeout'):
            self.run_child('import time; time.sleep(20)', idle=0.4)
        self.assertIn('HEARTBEAT', (self.root / 'fixture.log').read_text())
        self.assertEqual(json.loads((self.root / 'fixture.json').read_text())['timeout'], 'no-output timeout')

    def test_total_timeout_still_applies_to_a_noisy_child(self):
        with self.assertRaisesRegex(BuildCommandError, 'total timeout'):
            self.run_child('import time\nwhile True:\n print("alive",flush=True); time.sleep(.03)', total=0.5)
        self.assertEqual(json.loads((self.root / 'fixture.json').read_text())['timeout'], 'total timeout')

    def test_timeout_terminates_grandchildren(self):
        marker = self.root / 'surviving-child'
        child_code = 'import time,pathlib; time.sleep(3); pathlib.Path(' + repr(str(marker)) + ').touch()'
        code = 'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",' + repr(child_code) + ']); print("spawned",flush=True); time.sleep(30)'
        with self.assertRaises(BuildCommandError):
            self.run_child(code, idle=0.6)
        time.sleep(3.2)
        self.assertFalse(marker.exists(), 'A grandchild survived the build timeout')

    def test_nonzero_exit_is_a_failure(self):
        with self.assertRaisesRegex(BuildCommandError, 'exit 7'):
            self.run_child('raise SystemExit(7)')


if __name__ == '__main__':
    unittest.main()
