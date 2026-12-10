"""Tiny stdlib subprocesses exercise progress transport; no Modal/audio/remote jobs."""
import ast
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PREFIX = 'BALAG_PROGRESS='


def load_runner():
    # Extract this stdlib-only helper without importing the Modal application/image.
    tree = ast.parse((ROOT / 'scripts/modal_music_pack.py').read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == '_run_stage')
    module = ast.Module(body=[function], type_ignores=[])
    namespace = {'Path': Path, 'json': json, 'os': os, 'subprocess': subprocess}
    exec(compile(module, '<bounded-progress-helper>', 'exec'), namespace)
    return namespace['_run_stage']


def reports(output):
    return [json.loads(line[len(PREFIX):]) for line in output.splitlines() if line.startswith(PREFIX)]


def running(pid):
    try:
        state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
        return state not in ('Z', 'X')
    except FileNotFoundError:
        return False


class ModalProgressSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.run_stage = load_runner()
        self.env = {key: value for key, value in os.environ.items()
                    if key in ('PATH', 'HOME', 'LANG', 'LC_ALL')}

    def run_code(self, code, *, timeout=3, stage='music-preparation', sink=None):
        sink = sink or io.StringIO()
        with contextlib.redirect_stdout(sink):
            self.run_stage([sys.executable, '-u', '-c', code], self.root, self.env, stage, timeout)
        return sink.getvalue()

    def test_failed_dependency_setup_retains_bounded_diagnostics_without_urls_or_secrets(self):
        self.env['FIXTURE_SECRET_KEY'] = 'synthetic-boundary-token'
        sink = io.StringIO()
        code = "print('padding'*500); print('error: wheel download failed https://user:pass@example.invalid/pkg synthetic-boundary-token'); print('  ╰─ nested build cause: backend unavailable https://example.invalid/backend synthetic-boundary-token'); raise SystemExit(2)"
        with self.assertRaisesRegex(RuntimeError, 'dependency-sync failed with exit 2'):
            self.run_code(code, stage='dependency-sync', sink=sink)
        row = next(json.loads(line) for line in sink.getvalue().splitlines()
                   if line.startswith('{') and 'diagnostic_tail' in line)
        self.assertIn('wheel download failed', row['diagnostic_tail'])
        self.assertIn('nested build cause: backend unavailable', row['diagnostic_tail'])
        self.assertNotIn('synthetic-boundary-token', row['diagnostic_tail'])
        self.assertNotIn('example.invalid', row['diagnostic_tail'])
        self.assertLessEqual(len(row['diagnostic_tail']), 8192)

    def test_fixed_cache_guard_errors_are_available_without_forwarding_arbitrary_output(self):
        for message in ('Raw render cache belongs to a different job or runtime.',
                        'Resolved worker runtime differs from retained audio; use its pinned worker or a new job.'):
            code = 'import json;print(json.dumps('+repr({'ok':False,'type':'BalagError','error':message})+'));raise SystemExit(2)'
            sink = io.StringIO()
            with self.subTest(message=message),self.assertRaises(RuntimeError):
                self.run_code(code,stage='job-work',sink=sink)
            self.assertEqual(json.loads(sink.getvalue().splitlines()[-1]),{'stage':'job-work','error':message})
        code = 'import json;print(json.dumps('+repr({'ok':False,'type':'BalagError','error':'private source /private/synthetic-secret'})+'));raise SystemExit(2)'
        sink = io.StringIO()
        with self.assertRaises(RuntimeError):
            self.run_code(code,stage='job-work',sink=sink)
        self.assertNotIn('private',sink.getvalue())

    def test_progress_is_forwarded_before_child_exit_and_silent_helpers_get_stage_timing(self):
        done = self.root / 'child-done'
        observed = []
        class ObservingSink(io.StringIO):
            def write(sink, value):
                result = super().write(value)
                if value.startswith(PREFIX) and 'unit-work' in value:
                    observed.append(not done.exists())
                return result
        report = {'schema_version': 1, 'phase': 'unit-work', 'state': 'complete',
                  'item': 'track:bass', 'current': 1, 'total': 3, 'elapsed_seconds': 0.01}
        code = ('import time\nfrom pathlib import Path\n'
                f'print({(PREFIX + json.dumps(report))!r},flush=True)\n'
                'time.sleep(0.2)\n'
                'Path("child-done").write_text("finished")\n')
        output = self.run_code(code, sink=ObservingSink())
        self.assertEqual(observed, [True])
        self.assertTrue(done.exists())
        events = reports(output)
        self.assertEqual(events[0], {'schema_version': 1, 'phase': 'music-preparation',
                                     'state': 'started', 'elapsed_seconds': 0})
        self.assertEqual(events[1], report)
        self.assertEqual(events[-1]['state'], 'complete')
        self.assertGreaterEqual(events[-1]['elapsed_seconds'], 0.2)
        silent = reports(self.run_code('pass', stage='dependency-sync'))
        self.assertEqual([event['state'] for event in silent], ['started', 'complete'])
        self.assertEqual([event['phase'] for event in silent], ['dependency-sync'] * 2)

    def test_only_exact_safe_prefixed_schema_is_forwarded_and_large_lines_do_not_accumulate(self):
        valid = {'schema_version': 1, 'phase': 'cache', 'state': 'cache_hit',
                 'item': 'bus:near', 'current': 0, 'total': 1}
        invalid = [{**valid, 'path': '/home/private/file'}, {**valid, 'schema_version': True},
                   {**valid, 'state': 'running'}, {**valid, 'phase': '/private/stage'},
                   {**valid, 'phase': 'user@example.com'}, {**valid, 'item': '../secret'},
                   {**valid, 'item': 'private/file'}, {**valid, 'item': 'private.env'},
                   {**valid, 'current': True}, {**valid, 'current': -1}, {**valid, 'current': 2},
                   {**valid, 'total': 1.0}, {**valid, 'elapsed_seconds': float('nan')},
                   {**valid, 'elapsed_seconds': float('inf')}, {**valid, 'elapsed_seconds': -1},
                   {**valid, 'elapsed_seconds': True}, {**valid, 'elapsed_seconds': 10**400},
                   {key: value for key, value in valid.items() if key != 'state'}]
        lines = ['secret provider key never forwarded', json.dumps(valid)]
        lines += [PREFIX + json.dumps(report) for report in invalid]
        lines += [PREFIX + '{"schema_version":1,"phase":"cache","phase":"other","state":"complete"}',
                  PREFIX + '[' * 1500 + '0' + ']' * 1500,
                  PREFIX + 'x' * 100000]
        code = 'import os\n'
        for line in lines:
            code += f'print({line!r},flush=True)\n'
        code += 'os.write(1,b"BALAG_PROGRESS=\\xff\\xfe\\n")\n'
        code += f'os.write(1,{(PREFIX + json.dumps(valid)).encode()!r})\n'  # EOF without newline
        output = self.run_code(code)
        self.assertEqual(reports(output)[1:-1], [valid])
        self.assertNotIn('secret', output)
        self.assertNotIn('private', output)
        self.assertNotIn('provider', output)
        self.assertLess(len(output), 1000)

    def test_silent_timeout_kills_the_session_group_including_term_resistant_descendants(self):
        code = '''
import os, signal, subprocess, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, '-c',
    'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)'])
Path('pids').write_text(str(os.getpid()) + ' ' + str(child.pid))
time.sleep(60)
'''
        started = time.monotonic()
        sink = io.StringIO()
        with self.assertRaisesRegex(RuntimeError, 'exceeded its time limit'):
            self.run_code(code, timeout=1, sink=sink)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 4)
        self.assertTrue((self.root / 'pids').exists())
        pids = [int(value) for value in (self.root / 'pids').read_text().split()]
        try:
            for _ in range(100):
                if not any(running(pid) for pid in pids):
                    break
                time.sleep(0.01)
            self.assertFalse(any(running(pid) for pid in pids))
        finally:
            for pid in pids:
                if running(pid):
                    os.kill(pid, 9)
        self.assertEqual([event['state'] for event in reports(sink.getvalue())], ['started'])

    def test_reader_failure_reaps_the_leader_and_does_not_expose_the_original_error(self):
        actual_popen, processes = subprocess.Popen, []
        def spawn(*args, **kwargs):
            process = actual_popen(*args, **kwargs)
            processes.append(process)
            return process
        class FailingSink(io.StringIO):
            def write(sink, value):
                if value.startswith(PREFIX) and 'reader-probe' in value:
                    raise OSError('private stdout destination path')
                return super().write(value)
        report = {'schema_version': 1, 'phase': 'reader-probe', 'state': 'started'}
        code = ('import time\n' + f'print({(PREFIX + json.dumps(report))!r},flush=True)\n'
                + 'time.sleep(60)\n')
        with patch.object(subprocess, 'Popen', side_effect=spawn):
            with self.assertRaisesRegex(RuntimeError, 'output reader failed') as error:
                self.run_code(code, sink=FailingSink())
        self.assertNotIn('private', str(error.exception))
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].poll())

    def test_controlled_balag_error_is_latest_bounded_and_dependency_logs_stay_private(self):
        first = json.dumps({'ok': False, 'type': 'BalagError', 'error': 'older error'})
        last = json.dumps({'ok': False, 'type': 'BalagError', 'error': 'bounded diagnostic ' * 100})
        code = (f'print({first!r})\nprint("unapproved log and private path")\n'
                f'print({last!r})\nraise SystemExit(7)\n')
        sink = io.StringIO()
        with self.assertRaisesRegex(RuntimeError, 'failed with exit 7'):
            self.run_code(code, sink=sink)
        lines = sink.getvalue().splitlines()
        diagnostic = json.loads(lines[-1])
        self.assertEqual(diagnostic, {'stage': 'music-preparation',
                                     'error': ('bounded diagnostic ' * 100)[:1200]})
        self.assertNotIn('older error', sink.getvalue())
        self.assertNotIn('private path', sink.getvalue())
        dependency = io.StringIO()
        with self.assertRaisesRegex(RuntimeError, 'failed with exit 7'):
            self.run_code(code, stage='dependency-sync', sink=dependency)
        self.assertEqual(len(dependency.getvalue().splitlines()), 1)
        self.assertNotIn('diagnostic', dependency.getvalue())

    def test_job_work_forwards_only_fixed_native_host_refusal(self):
        known = 'Native host/ABI differs from retained runtime; use its matching worker, not a rebuild.'
        rows = [json.dumps({'ok': False, 'type': 'BalagError', 'error': message})
                for message in (known, 'untrusted helper diagnostic with private path')]
        code = '\n'.join('print('+repr(row)+')' for row in rows)+'\nraise SystemExit(2)'
        sink = io.StringIO()
        with self.assertRaisesRegex(RuntimeError, 'job-work failed with exit 2'):
            self.run_code(code, stage='job-work', sink=sink)
        self.assertEqual(json.loads(sink.getvalue().splitlines()[-1]), {'stage': 'job-work', 'error': known})
        self.assertNotIn('untrusted', sink.getvalue())

    def test_invalid_stage_timeouts_fail_before_spawning_and_helper_imports_no_modal_audio(self):
        with patch.object(subprocess, 'Popen', side_effect=AssertionError('Unexpected subprocess')):
            for stage, timeout in (('../private', 1), ('stage', 0), ('stage', -1),
                                   ('stage', True), ('stage', float('inf'))):
                with self.subTest(stage=stage, timeout=timeout), self.assertRaises(ValueError):
                    self.run_stage([], self.root, self.env, stage, timeout)
        script = '''
import ast,json,os,subprocess,sys
from pathlib import Path
source=ast.parse(Path('scripts/modal_music_pack.py').read_text())
function=next(x for x in source.body if isinstance(x,ast.FunctionDef) and x.name=='_run_stage')
namespace={'Path':Path,'json':json,'os':os,'subprocess':subprocess}
exec(compile(ast.Module(body=[function],type_ignores=[]),'<helper>','exec'),namespace)
assert not ({'numpy','scipy','soundfile','supriya','matplotlib','modal'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
