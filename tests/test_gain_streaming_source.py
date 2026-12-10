"""Optional gain processor boundary checks; no numerical, audio or remote work."""
import copy
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.gain_automation import POLICY, compile_gain_lane
from balag.gain_streaming import BLOCK_FRAMES, StreamingGainProcessor, validate_stream_lane


class GainStreamingSourceTests(unittest.TestCase):
    def setUp(self):
        self.lane = compile_gain_lane([[1.00123, -90], [2, 12], [3, -6]],
                                      bars=2, bar_seconds=2, sample_rate=24000, low=-90, high=12)

    def test_resolved_frames_bounds_endpoint_and_64_points_without_mutation(self):
        original = copy.deepcopy(self.lane)
        points = validate_stream_lane(self.lane, 24000, 96000)
        self.assertEqual(points, ((round(0.00123 * 48000), -90.0), (48000, 12.0), (96000, -6.0)))
        self.assertEqual(self.lane, original)
        lane = {'points': [{'frame': index * 100, 'gain_db': -90 + index}
                           for index in range(64)]}
        self.assertEqual(len(validate_stream_lane(lane, 8000, 6300)), 64)
        self.assertEqual(BLOCK_FRAMES, 8192)

    def test_malformed_lanes_points_bounds_rates_lengths_and_outside_frames_fail_before_dsp(self):
        bad_lanes = [None, {}, {'points': None}, {'points': []},
                     {'points': [{'frame': 0, 'gain_db': 0}] * 65},
                     {'points': [{'frame': -1, 'gain_db': 0}]},
                     {'points': [{'frame': True, 'gain_db': 0}]},
                     {'points': [{'frame': 1.0, 'gain_db': 0}]},
                     {'points': [{'frame': 96001, 'gain_db': 0}]},
                     {'points': [{'frame': 0, 'gain_db': True}]},
                     {'points': [{'frame': 0, 'gain_db': float('nan')}]},
                     {'points': [{'frame': 0, 'gain_db': float('inf')}]},
                     {'points': [{'frame': 0, 'gain_db': -90.01}]},
                     {'points': [{'frame': 0, 'gain_db': 12.01}]},
                     {'points': [{'frame': 20, 'gain_db': 0}, {'frame': 20, 'gain_db': 1}]},
                     {'points': [{'frame': 20, 'gain_db': 0}, {'frame': 10, 'gain_db': 1}]}]
        for lane in bad_lanes:
            with self.subTest(lane=lane), self.assertRaises(BalagError):
                StreamingGainProcessor().process(Path('absent.wav'), Path('absent-output.wav'),
                                                  lane, 24000, 96000)
        for rate in (True, 24000.0, 0, 7999, 96001):
            with self.subTest(rate=rate), self.assertRaises(BalagError):
                validate_stream_lane(self.lane, rate, 96000)
        for frames in (True, 0, -1, 96000.0):
            with self.subTest(frames=frames), self.assertRaises(BalagError):
                validate_stream_lane(self.lane, 24000, frames)

    def test_identity_binds_helper_source_dependency_versions_and_policy_without_importing_them(self):
        with patch('balag.gain_streaming.importlib.metadata.version', side_effect=lambda name: name + '-first'):
            first = StreamingGainProcessor().identity()
        with patch('balag.gain_streaming.importlib.metadata.version', side_effect=lambda name: name + '-second'):
            second = StreamingGainProcessor().identity()
        self.assertNotEqual(first['libraries'], second['libraries'])
        self.assertEqual(set(first['libraries']), {'numpy', 'soundfile'})
        self.assertEqual(first['policy'], POLICY)
        self.assertIsNot(first['policy'], POLICY)
        self.assertEqual(len(first['implementation']), 64)
        self.assertEqual(len(first['gain_contract']), 64)
        def source(path, *args, **kwargs):
            return 'new helper' if path.name == 'gain_automation.py' else 'unchanged processor'
        with patch.object(Path, 'read_text', source), \
             patch('balag.gain_streaming.importlib.metadata.version', return_value='fixed'):
            changed = StreamingGainProcessor().identity()
        self.assertNotEqual(first['gain_contract'], changed['gain_contract'])

    def test_import_identity_and_memory_failure_keep_all_numerical_modules_unloaded(self):
        script = '''
import sys
from pathlib import Path
from unittest.mock import patch
from balag.gain_streaming import StreamingGainProcessor
from balag.errors import BalagError
processor = StreamingGainProcessor()
processor.identity()
with patch('balag.gain_streaming.require_memory', side_effect=BalagError('guarded')):
    try:
        processor.process(Path('absent.wav'),Path('absent-output.wav'),
                          {'points':[{'frame':0,'gain_db':0}]},24000,100)
    except BalagError as error:
        assert str(error) == 'guarded'
    else:
        raise AssertionError('memory guard bypassed')
assert not ({'numpy','scipy','soundfile','supriya','matplotlib','modal'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
