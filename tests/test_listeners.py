"""No network calls: verify money, privacy, transport and reliability gates."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
import wave
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.listeners import OpenAIAudio, authorize_budget, budget_status


def wav_bytes():
    out = io.BytesIO()
    with wave.open(out, 'wb') as f:
        f.setparams((2, 2, 24000, 0, 'NONE', 'not compressed'))
        f.writeframes(b'\x01\x00' * 2 * 24000)
    return out.getvalue()


class ListenerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'XDG_STATE_HOME': self.tmp.name, 'OPENAI_API_KEY': 'test-only'})
        self.env.start()
        self.addCleanup(self.env.stop)
        authorize_budget(5)
        self.prepare = patch('balag.listeners._prepare', return_value=(wav_bytes(), 1))
        self.prepare.start()
        self.addCleanup(self.prepare.stop)

    def response(self):
        return io.BytesIO(json.dumps({'choices': [{'message': {'content':
            '{"choice":"B","observations":["higher tone"],"confidence":0.7}'}}],
            'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}).encode())

    def test_missing_key_prevents_audio_processing_and_network(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': ''}), patch('urllib.request.urlopen') as url:
            with self.assertRaisesRegex(BalagError, 'OPENAI_API_KEY'):
                OpenAIAudio().listen([Path('private-name.wav')], 'Which tone?')
            url.assert_not_called()

    def test_cap_refuses_before_network(self):
        authorize_budget(0.00001)
        with patch('urllib.request.urlopen') as url:
            with self.assertRaisesRegex(BalagError, 'budget'):
                OpenAIAudio().listen([Path('a.wav')], 'Which tone?')
            url.assert_not_called()
        self.assertEqual(budget_status()['calls'], [])

    def test_failure_is_reserved_and_cannot_retry(self):
        with patch('urllib.request.urlopen', side_effect=urllib.error.URLError('network')) as url:
            with self.assertRaisesRegex(BalagError, 'no retry'):
                OpenAIAudio().listen([Path('a.wav')], 'Which tone?')
            reserved = budget_status()['accounted_upper_usd']
            self.assertGreater(reserved, 0)
            with self.assertRaisesRegex(BalagError, 'already attempted'):
                OpenAIAudio().listen([Path('a.wav')], 'Which tone?')
            self.assertEqual(url.call_count, 1)
            self.assertEqual(budget_status()['accounted_upper_usd'], reserved)

    def test_success_is_cached_and_paths_are_not_sent(self):
        with patch('urllib.request.urlopen', return_value=self.response()) as url:
            r = OpenAIAudio().listen([Path('private-name.wav')], 'Which tone?')
            req = url.call_args[0][0]
            self.assertNotIn('private-name', req.data.decode())
            self.assertEqual(json.loads(req.data)['modalities'], ['text'])
            self.assertIn('input_audio', req.data.decode())
            self.assertEqual(req.headers['User-agent'], 'balag/0.1')
            self.assertFalse(r['cached'])
            self.assertTrue(OpenAIAudio().listen([Path('another-name.wav')], 'Which tone?')['cached'])
            self.assertEqual(url.call_count, 1)
        self.assertAlmostEqual(budget_status()['accounted_upper_usd'], 100*32e-6 + 20*64e-6)
        self.assertEqual((Path(self.tmp.name)/'balag/openai-budget.json').stat().st_mode & 0o777, 0o600)

    def test_sequential_presentation_contains_two_clips_and_gap(self):
        import base64
        with patch('urllib.request.urlopen', return_value=self.response()) as url:
            OpenAIAudio(presentation='sequential').listen([Path('a'), Path('b')], 'Which tone?')
            content = json.loads(url.call_args[0][0].data)['messages'][1]['content']
            audio = [c for c in content if c['type'] == 'input_audio']
            self.assertEqual(len(audio), 1)
            with wave.open(io.BytesIO(base64.b64decode(audio[0]['input_audio']['data']))) as f:
                self.assertEqual(f.getnframes(), 60000)
            self.assertTrue(any('1.500' in c.get('text', '') for c in content))

    def test_failed_audiometry_blocks_milestone_before_a_paid_call(self):
        from types import SimpleNamespace
        from balag.milestone import critique
        root = Path(self.tmp.name)
        protocol = {'bars': 32, 'tempo': 132, 'listener_model': 'gpt-audio-1.5'}
        path = root/'protocol.json'
        path.write_text(json.dumps(protocol))
        project = SimpleNamespace(root=root, config={'bars': 32, 'tempo': 132})
        with patch('balag.listeners.OpenAIAudio.listen') as listener:
            with self.assertRaisesRegex(BalagError, 'audiometry'):
                critique(project, 'baseline', path)
            listener.assert_not_called()

    def test_report_counts_failures_and_balanced_holdout_keys(self):
        from balag.audiometry import prepare, report
        directory = Path(self.tmp.name)/'screen'
        with patch('balag.audiometry.require_memory'):
            probes = prepare(directory, 20261114, 8)['probes']
        for kind in ('pitch', 'missing_kick', 'clipping'):
            self.assertEqual(sum(p['answer']=='A' for p in probes if p['kind']==kind), 4)
        trials = [{'id': p['id'], 'kind': p['kind'], 'correct':
                   p['kind'] != 'missing_kick'} for p in probes]
        (directory/'results.json').write_text(json.dumps({'model':'gpt-audio-1.5',
            'trials_per_type': 8, 'presentation':'sequential', 'trials': trials}))
        result = report(directory)
        self.assertFalse(result['eligible'])
        self.assertEqual(result['scores']['missing_kick']['correct'], 0)
        self.assertTrue(result['scores']['pitch']['passed'])

    def test_diagnostic_modes_separate_candidate_count_from_attachment_count(self):
        from balag.listeners import TASK_SYSTEMS, SYSTEM
        self.assertEqual(TASK_SYSTEMS['legacy'], SYSTEM)
        self.assertIn('single clip choice is unknown', TASK_SYSTEMS['legacy'])
        with patch('urllib.request.urlopen', return_value=self.response()) as url:
            result = OpenAIAudio(task='compare', presentation='sequential').listen(
                [Path('a'), Path('b')], 'Which has stronger pulses? Tie and unknown are allowed.')
            payload = json.loads(url.call_args[0][0].data)
            self.assertNotIn('single clip choice is unknown', payload['messages'][0]['content'])
            self.assertIn('single attachment may contain both', payload['messages'][0]['content'])
            self.assertIn('Tie and unknown remain allowed', json.dumps(payload))
            self.assertEqual(result['task'], 'compare')
            self.assertTrue(result['system_prompt_hash'])

    def test_observation_mode_uses_one_candidate_and_cache_is_prompt_specific(self):
        with patch('urllib.request.urlopen', side_effect=[self.response(), self.response()]) as url:
            legacy = OpenAIAudio().listen([Path('a')], 'Describe audio')
            observed = OpenAIAudio(task='observe').listen([Path('a')], 'Describe audio')
            self.assertNotEqual(legacy['request_hash'], observed['request_hash'])
            self.assertEqual(url.call_count, 2)
            payload = json.loads(url.call_args[0][0].data)
            self.assertIn('low_pulses', payload['messages'][0]['content'])
        with patch('urllib.request.urlopen') as url:
            with self.assertRaisesRegex(BalagError, 'requires'):
                OpenAIAudio(task='observe').listen([Path('a'), Path('b')], 'Describe audio')
            with self.assertRaisesRegex(BalagError, 'requires'):
                OpenAIAudio(task='compare').listen([Path('a')], 'Compare audio')
            url.assert_not_called()
