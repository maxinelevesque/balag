"""Render event contracts without numerical imports or audio work."""
import unittest
import contextlib
import io
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.progress import emit, observe, operation, validate_event


class ProgressSourceTests(unittest.TestCase):
    def test_operations_report_order_cache_hits_and_private_callback_path(self):
        events = []
        with observe(lambda event, path: events.append((event, path))):
            with operation('synthesis', item='track:lead', current=1, total=2,
                           cache_path='private-local-path'):
                self.assertEqual(events[-1][0]['state'], 'started')
            with operation('gain-curve', item='abc', cached=True, cache_path='other-path'):
                self.assertEqual(events[-1][0]['state'], 'cache_hit')
        self.assertEqual([e['state'] for e, _ in events], ['started', 'complete', 'cache_hit'])
        self.assertEqual(events[1][1], 'private-local-path')
        self.assertTrue(all('private-local-path' not in str(e) for e, _ in events))
        self.assertGreaterEqual(events[1][0]['elapsed_seconds'], 0)

    def test_failure_has_no_false_completion_and_nested_observers_restore(self):
        outer, inner = [], []
        with observe(lambda event, path: outer.append(event)):
            with self.assertRaisesRegex(ValueError, 'intentional'):
                with observe(lambda event, path: inner.append(event)):
                    with operation('render'):
                        raise ValueError('intentional')
            emit('analysis', 'started')
        emit('ignored', 'started')
        self.assertEqual([e['state'] for e in inner], ['started'])
        self.assertEqual([e['phase'] for e in outer], ['analysis'])

    def test_schema_rejects_private_fields_paths_invalid_counts_and_times(self):
        event = {'schema_version': 1, 'phase': 'render-full', 'state': 'started'}
        self.assertEqual(validate_event(event), event)
        for change in ({'schema_version': True}, {'phase': '/private/path'}, {'state': 'failed'},
                       {'item': 'person@example.test'}, {'path': '/private'}, {'current': True},
                       {'current': -1}, {'current': 2, 'total': 1},
                       {'elapsed_seconds': float('nan')}, {'elapsed_seconds': float('inf')},
                       {'elapsed_seconds': True}, {'elapsed_seconds': -1}):
            with self.subTest(change=change), self.assertRaises(BalagError):
                validate_event({**event, **change})

    def test_default_observer_is_silent_and_does_not_call_a_callback(self):
        emit('render', 'started')
        with operation('render'):
            pass

    def test_cli_progress_is_stderr_only_and_streaming_backend_is_explicit(self):
        from balag.cli import dispatch, parser
        root = Path(__file__).resolve().parents[1] / 'examples/production-controls-study'
        args = parser().parse_args(['--project', str(root), 'render', '--json', '--progress',
                                    '--gain-backend', 'streaming'])
        def render(project, **options):
            self.assertEqual(type(options['gain_processor']).__name__, 'StreamingGainProcessor')
            emit('synthesis', 'complete', item='track:lead', cache_path='/private/cache')
            return {'fixture': 'result'}
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch('balag.render.render', render), contextlib.redirect_stdout(stdout), \
             contextlib.redirect_stderr(stderr):
            self.assertEqual(dispatch(args), {'fixture': 'result'})
        self.assertEqual(stdout.getvalue(), '')
        self.assertTrue(stderr.getvalue().startswith('BALAG_PROGRESS='))
        self.assertNotIn('/private/cache', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
