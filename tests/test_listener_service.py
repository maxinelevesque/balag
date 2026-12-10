"""Prepared listening lifecycle with synthetic receipts and fake transports only."""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from balag.bounded_io import read_json, read_regular
from balag.cli import dispatch, parser
from balag.errors import BalagError
from balag.listener_service import build_plan, execute
from balag.listeners import _update, authorize_budget, budget_status
from test_preparation_source import receipt_fixture


def outcome(*, usage=True, ambiguous=False):
    message = {'type': 'message', 'role': 'assistant', 'status': 'completed',
               'phase': 'final_answer', 'content': [{'type': 'output_text', 'text': 'A rhythmic sound.'}]}
    output = [dict(message, phase='commentary', content=[{'type': 'output_text', 'text': 'Private deliberation.'}]), message]
    if ambiguous:
        output.append(copy.deepcopy(message))
    return {'core_error': None, 'response_final': {'status': 'completed', 'output': output},
            'usage': {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120} if usage else None}


class PreparedListenerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = patch.dict(os.environ, {'XDG_STATE_HOME': str(self.root / 'state'),
                                          'OPENAI_API_KEY': 'fake-test-secret'})
        self.env.start()
        self.addCleanup(self.env.stop)
        authorize_budget(5)
        self.prepared = self.root / 'private-source-label'
        self.prepared.mkdir()
        receipt_fixture(self.prepared)

    def test_keyless_cli_plans_both_routes_without_imports_writes_or_network(self):
        before = budget_status()
        plans = []
        for provider in ('openai-chat', 'openai-realtime'):
            with patch.dict(os.environ, {'OPENAI_API_KEY': ''}), patch('urllib.request.urlopen') as network:
                plan = dispatch(parser().parse_args(['listen', str(self.prepared), '--prepared',
                    '--provider', provider, '--ask', 'Describe the recording.', '--json']))
                network.assert_not_called()
            plans.append(plan)
            self.assertFalse(plan['execution_requested'])
            self.assertTrue(plan['budget_preflight']['fits'])
            self.assertNotIn('private-source-label', json.dumps(plan))
        self.assertEqual(plans[0]['input'], plans[1]['input'])
        self.assertNotEqual(plans[0]['request_hash'], plans[1]['request_hash'])
        self.assertEqual(before, budget_status())
        program = ('import sys; from balag.listener_service import build_plan; '
                   'build_plan(sys.argv[1], "Describe."); '
                   'assert not ({"numpy","scipy","soundfile","librosa","matplotlib"}&set(sys.modules))')
        subprocess.run([sys.executable, '-c', program, str(self.prepared)], check=True,
                       capture_output=True, timeout=10)

    def test_one_call_preserves_final_phase_and_immutable_private_evidence(self):
        runner = Mock(return_value=outcome())
        output = self.root / 'evidence'
        result = execute(self.prepared, 'Describe.', output, runner=runner)
        self.assertEqual(runner.call_count, 1)
        wire, pcm, key, directory = runner.call_args.args
        self.assertEqual(len(pcm), 48000)
        self.assertEqual(wire['question'], 'Describe.')
        self.assertEqual(directory, output)
        self.assertEqual(result['text']['selected_final_text'], 'A rhythmic sound.')
        self.assertEqual(result['text']['inspection']['commentary_items'], 1)
        self.assertIn('Private deliberation.', json.dumps(result['outcome']))
        self.assertNotIn(key, json.dumps(result))
        self.assertAlmostEqual(result['accounted_upper_usd'], .00448)
        self.assertEqual(read_json(output / 'result.json'), result)
        self.assertEqual((output / 'result.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(output.stat().st_mode & 0o777, 0o700)
        self.assertEqual(budget_status()['calls'][0]['provider'], 'openai-chat')
        before = budget_status()
        with self.assertRaisesRegex(BalagError, 'already'):
            execute(self.prepared, 'Describe.', self.root / 'again', runner=runner)
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(budget_status(), before)

    def test_cap_and_missing_key_stop_before_transport(self):
        runner = Mock()
        with patch.dict(os.environ, {'OPENAI_API_KEY': ''}), self.assertRaisesRegex(BalagError, 'OPENAI_API_KEY'):
            execute(self.prepared, 'Describe.', self.root / 'missing', runner=runner)
        self.assertFalse((self.root / 'missing').exists())
        authorize_budget(.00001)
        before = budget_status()
        with self.assertRaisesRegex(BalagError, 'budget'):
            execute(self.prepared, 'Describe.', self.root / 'cap', runner=runner)
        self.assertEqual(budget_status(), before)
        runner.assert_not_called()

    def test_unknown_usage_and_transport_failure_retain_reservations(self):
        for question, response in [('Unknown usage.', outcome(usage=False)), ('Transport failure.', None)]:
            runner = Mock(return_value=response) if response else Mock(side_effect=TimeoutError('fake-test-secret'))
            result = execute(self.prepared, question, self.root / question, runner=runner)
            self.assertEqual(result['accounted_upper_usd'], result['reservation_usd'])
            self.assertEqual(result['accounting_basis'], 'reservation retained')
            self.assertNotIn('fake-test-secret', json.dumps(result))
            self.assertEqual(runner.call_count, 1)

    def test_ambiguous_answer_is_not_repaired_or_joined(self):
        result = execute(self.prepared, 'Ambiguous.', self.root / 'ambiguous',
                         runner=Mock(return_value=outcome(ambiguous=True)))
        self.assertIsNone(result['text']['selected_final_text'])
        self.assertFalse(result['text']['inspection']['selection_valid'])
        self.assertEqual(result['status'], 'invalid_answer')
        self.assertEqual(len(result['outcome']['response_final']['output']), 3)

    def test_existing_unattempted_reservation_cannot_be_released_by_replay(self):
        plan, _ = build_plan(self.prepared, 'Reserved.')
        def seed(state):
            state['calls'].append({'id': plan['request_hash'], 'attempted': False,
                                  'status': 'reserved', 'accounted_upper_usd': plan['reservation_usd']})
            state['accounted_upper_usd'] = plan['reservation_usd']
        _update(seed)
        before = budget_status()
        runner = Mock()
        with self.assertRaisesRegex(BalagError, 'already'):
            execute(self.prepared, 'Reserved.', self.root / 'reserved', runner=runner)
        runner.assert_not_called()
        self.assertEqual(budget_status(), before)

    def test_corrupt_inputs_and_legacy_option_mix_stop_before_execution(self):
        path = self.prepared / 'nominal.wav'
        path.write_bytes(path.read_bytes()[:-2])
        with self.assertRaises(BalagError):
            build_plan(self.prepared, 'Describe.')
        for argv in (['listen', 'file.wav', '--provider', 'openai-realtime', '--ask', 'Describe.'],
                     ['listen', str(self.prepared), '--prepared', '--normalize', '--ask', 'Describe.'],
                     ['listen', str(self.prepared), '--prepared', '--execute', '--ask', 'Describe.']):
            with self.subTest(argv=argv), self.assertRaises(BalagError):
                dispatch(parser().parse_args(argv))
        self.assertEqual(budget_status()['calls'], [])

    def test_failed_evidence_write_releases_only_unattempted_slot(self):
        runner = Mock()
        with patch('balag.positive_controls.write_private', side_effect=OSError('write refused')):
            with self.assertRaises(OSError):
                execute(self.prepared, 'Unattempted.', self.root / 'write-error', runner=runner)
        runner.assert_not_called()
        state = budget_status()
        self.assertEqual(state['accounted_upper_usd'], 0)
        self.assertEqual(state['calls'][0]['status'], 'not_attempted')
        self.assertFalse(state['calls'][0]['attempted'])

    def test_nonfinite_or_inconsistent_shared_ledger_refused(self):
        from balag.listeners import ledger_path
        for value in ('NaN', '1e9999', '9' * 1000):
            ledger_path().write_text('{"limit_usd":5,"accounted_upper_usd":'+value+',"calls":[]}')
            with self.subTest(value=value[:10]), self.assertRaises(BalagError):
                build_plan(self.prepared, 'Describe.')

    def test_settlement_failure_keeps_private_paid_response(self):
        from balag.listener_spend import update
        def fail_settlement(callback):
            if callback.__name__ == 'settle':
                raise BalagError('Budget lock busy.')
            return update(callback)
        output = self.root / 'settlement-error'
        runner = Mock(return_value=outcome())
        with patch('balag.listener_service._update', side_effect=fail_settlement):
            with self.assertRaisesRegex(BalagError, 'lock busy'):
                execute(self.prepared, 'Completed answer.', output, runner=runner)
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(read_json(output / 'result.json')['text']['selected_final_text'], 'A rhythmic sound.')
        state = budget_status()
        self.assertTrue(state['calls'][0]['attempted'])
        self.assertEqual(state['calls'][0]['status'], 'reserved')
        self.assertGreater(state['accounted_upper_usd'], .00448)

    def test_ledger_swap_to_fifo_during_execution_never_opens_it_blocking(self):
        from balag.listener_spend import update
        from balag.listeners import ledger_path
        if not hasattr(os, 'mkfifo'):
            self.skipTest('POSIX FIFO required')
        path = ledger_path()
        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(BalagError):
            update(lambda state: self.fail('must not read FIFO'))


class BoundedReadTests(unittest.TestCase):
    def test_regular_file_bounds_symlinks_and_duplicate_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'file'
            path.write_bytes(b'abcd')
            self.assertEqual(read_regular(path, 4), b'abcd')
            with self.assertRaises(BalagError):
                read_regular(path, 3)
            (root / 'alias').symlink_to(path)
            with self.assertRaises(BalagError):
                read_regular(root / 'alias', 10)
            path.write_text('{"x":1,"x":2}')
            with self.assertRaises(BalagError):
                read_json(path)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO required')
    def test_fifo_open_is_nonblocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            fifo = Path(tmp) / 'pipe'
            os.mkfifo(fifo)
            program = ('import sys; from balag.bounded_io import read_regular; '
                       'from balag.errors import BalagError; '
                       '\ntry: read_regular(sys.argv[1], 128)'
                       '\nexcept BalagError: sys.exit(0)'
                       '\nraise AssertionError("FIFO accepted")')
            subprocess.run([sys.executable, '-c', program, str(fifo)], check=True,
                           capture_output=True, timeout=3)
