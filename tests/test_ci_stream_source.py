"""CI streaming retains diagnostics and reaps timed-out children; no DSP/provider."""
from contextlib import redirect_stdout
import io
import os
import subprocess
import sys
import unittest

from scripts.ci_stream import run_checked


class CIStreamSourceTests(unittest.TestCase):
    def run_child(self, code, timeout=5):
        run_checked([sys.executable, '-c', code], cwd='.', env=os.environ.copy(),
                    timeout=timeout, phase='test-ci-stream')

    def test_success_streams_bounded_lines_and_completion(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.run_child("print('first',flush=True);print('x'*70000);print('last',flush=True)")
        lines = output.getvalue().splitlines()
        self.assertIn('first', lines)
        self.assertIn('last', lines)
        self.assertTrue(any('[continued]' in line for line in lines))
        self.assertLessEqual(max(map(len, lines)), 16400)
        self.assertIn('"state": "complete"', lines[-1])

    def test_nonzero_exit_preserves_diagnostic_and_never_claims_completion(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaisesRegex(RuntimeError, 'exit 7'):
            self.run_child("import sys;print('retained failure',flush=True);sys.exit(7)")
        self.assertIn('retained failure', output.getvalue())
        self.assertNotIn('"state": "complete"', output.getvalue())

    def test_deadline_retains_partial_output_and_reaps_child(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(subprocess.TimeoutExpired):
            self.run_child("import os,time;print('CHILD_PID='+str(os.getpid()),flush=True);time.sleep(10)", timeout=1)
        pid = int(next(line.split('=', 1)[1] for line in output.getvalue().splitlines() if line.startswith('CHILD_PID=')))
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertNotIn('"state": "complete"', output.getvalue())
