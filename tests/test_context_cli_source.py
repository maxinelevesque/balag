"""CLI budget framing and stdlib-only context/authoring integration."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ContextCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'
        shutil.copytree(ROOT / 'examples/techno', self.project,
                        ignore=shutil.ignore_patterns('.balag-cache', 'refs-cache'))

    def run_cli(self, *args, successful=True):
        code = '''
import builtins, sys
original = builtins.__import__
def guard(name, *args, **kwargs):
    if name.split('.')[0] in {'numpy','scipy','librosa','soundfile','supriya','matplotlib'}:
        raise AssertionError('Context command imported audio stack: ' + name)
    return original(name, *args, **kwargs)
builtins.__import__ = guard
from balag.cli import main
raise SystemExit(main())
'''
        result = subprocess.run([sys.executable, '-c', code, '--project', str(self.project), *args, '--json'],
                                capture_output=True, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')}, timeout=30)
        if successful:
            self.assertEqual(result.returncode, 0, result.stderr.decode() + result.stdout.decode())
        else:
            self.assertEqual(result.returncode, 2, result.stderr.decode() + result.stdout.decode())
        self.assertFalse(result.stderr)
        return result.stdout, json.loads(result.stdout)

    def test_context_pagination_budget_matches_actual_utf8_stdout(self):
        cursor, anchors, pages = None, [], 0
        while True:
            options = ['context', '--bars', '1-2', '--tracks', 'bass', '--detail', 'notes', '--max-bytes', '2500']
            if cursor:
                options += ['--cursor', cursor]
            raw, page = self.run_cli(*options)
            self.assertLessEqual(len(raw), 2500)
            self.assertTrue(raw.endswith(b'\n'))
            anchors += [row['anchor'] for row in page['items'] if row['kind'] == 'note']
            pages += 1
            self.assertLess(pages, 20)
            if not page['truncated']:
                break
            self.assertIsNotNone(page['cursor'])
            cursor = page['cursor']
        self.assertGreater(pages, 1)
        self.assertEqual(len(anchors), len(set(anchors)))
        self.assertEqual(len(anchors), 12)
        _, failed = self.run_cli('context', '--bars', '2-3', '--tracks', 'bass', '--detail', 'notes', '--cursor', cursor, successful=False)
        self.assertIn('stale', failed['error'])

    def test_format_and_bundle_are_new_outputs_and_source_diff_is_bounded(self):
        formatted = self.root / 'formatted'
        self.run_cli('source', 'format', '--output', str(formatted))
        raw, report = self.run_cli('source', 'diff', str(self.project), str(formatted), '--bars', '1-2', '--max-bytes', '3000')
        self.assertLessEqual(len(raw), 3000)
        self.assertTrue(report['preserved']['selected_note_pitches_and_gates'])
        self.assertEqual(sum(report['summary']['events'].values()), 0)
        bundle = self.root / 'bundle'
        self.run_cli('source', 'bundle', '--output', str(bundle))
        self.assertTrue((bundle / 'events.jsonl').is_file())
        _, failure = self.run_cli('source', 'bundle', '--output', str(bundle), successful=False)
        self.assertFalse(failure['ok'])

    def test_self_describing_context_schema_and_docs(self):
        _, schema = self.run_cli('schema', 'context')
        self.assertEqual(schema['type'], 'object')
        self.assertIn('claims', schema['properties'])
        _, docs = self.run_cli('docs')
        for topic in ('context', 'authoring', 'context_diff'):
            self.assertTrue((ROOT / docs['docs'][topic]).is_file())
