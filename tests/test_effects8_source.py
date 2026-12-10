"""Effect-v8 contracts and processor identity without numerical/audio imports."""
import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.automation8 import canonical_effects, effect_specs
from balag.effects_dynamic import StreamingEffectProcessor, validate_resolved_chain
from balag.errors import BalagError
from balag.mix import validate_master_effects
from balag.track_effects import validate_track_effects

TIMING = {'bars': 4, 'bar_seconds': 2, 'sample_rate': 24000}


def specs(chain, **timing):
    return effect_specs(chain, 120, timing.pop('sample_rate', 24000),
                        bars=timing.pop('bars', 4), bar_seconds=timing.pop('bar_seconds', 2),
                        **timing)['resolved_chain']


class Effects8SourceTests(unittest.TestCase):
    def test_fields_units_resolved_rounding_bounds_and_no_source_mutation(self):
        chain = [{'id': 'cut', 'op': 'lowpass', 'frequency': 700,
                  'automation': {'frequency': [[1.000123, 10], [5, 11999]]}},
                 {'id': 'shape', 'op': 'saturate',
                  'automation': {'drive_db': [[1, 0], [5, 36]],
                                 'output_gain_db': [[1, -60], [5, 12]]}},
                 {'id': 'echo', 'op': 'delay', 'time_beats': 0.75,
                  'automation': {'wet': [[1, 0], [5, 1]], 'decay': [[1, 1], [5, 0]]}}]
        before = copy.deepcopy(chain)
        resolved = specs(chain)
        validated = validate_resolved_chain(resolved, 24000, 120, 192000)
        self.assertEqual(chain, before)
        self.assertEqual(resolved[0]['automation']['frequency']['points'][0]['frame'],
                         round(0.000123 * 2 * 24000))
        self.assertEqual(resolved[2]['delay_frames'], 9000)
        self.assertEqual(validated[2]['automation']['wet']['points'][-1]['frame'], 192000)
        self.assertEqual(resolved[0]['automation']['frequency']['unit'], 'hz')
        self.assertEqual(resolved[1]['automation']['drive_db']['unit'], 'db')
        self.assertEqual(resolved[0]['automation']['frequency']['interpolation'], 'linear_native_units')
        with self.assertRaises(BalagError):
            validate_master_effects(chain[:2], 24000)
        with self.assertRaises(BalagError):
            validate_track_effects(chain, 24000)
        with self.assertRaises(BalagError):
            canonical_effects(chain, scope='master', **TIMING)  # master still excludes delay

    def test_64_point_limit_and_typed_structural_target_and_nyquist_rejections(self):
        points = [[1 + index * 4 / 63, 10 + index] for index in range(64)]
        valid = [{'id': 'cut', 'op': 'lowpass', 'frequency': 700,
                  'automation': {'frequency': points}}]
        self.assertEqual(len(specs(valid)[0]['automation']['frequency']['points']), 64)
        for invalid in (points + [[5, 100]], [], [[1, 600], [1, 900]],
                        [[1, 600], [1.00000001, 900]], [[1, True]], [[1, float('nan')]],
                        [[True, 100]], [[0.99, 100]], [[5.001, 100]], [[1, 9]], [[1, 12000]]):
            candidate = copy.deepcopy(valid)
            candidate[0]['automation']['frequency'] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(BalagError):
                specs(candidate)
        for op, field in [('delay', 'time_beats'), ('delay', 'taps'),
                          ('saturate', 'frequency'), ('lowpass', 'op')]:
            effect = {'id': 'effect', 'op': op}
            if op == 'delay':
                effect['time_beats'] = 0.5
            elif op == 'lowpass':
                effect['frequency'] = 700
            effect['automation'] = {field: [[1, 1]]}
            with self.subTest(op=op, field=field), self.assertRaises(BalagError):
                specs([effect])
        for field, bad in [('drive_db', -0.01), ('drive_db', 36.01),
                           ('output_gain_db', -60.01), ('output_gain_db', 12.01)]:
            with self.subTest(field=field, bad=bad), self.assertRaises(BalagError):
                specs([{'id': 'shape', 'op': 'saturate', 'automation': {field: [[1, bad]]}}])
        for field in ('wet', 'decay'):
            for bad in (-0.01, 1.01, True, float('inf')):
                with self.subTest(field=field, bad=bad), self.assertRaises(BalagError):
                    specs([{'id': 'echo', 'op': 'delay', 'time_beats': 0.5,
                            'automation': {field: [[1, bad]]}}])

    def test_resolved_processor_boundary_rejects_bad_frames_fields_rates_and_delays(self):
        base = specs([{'id': 'shape', 'op': 'saturate',
                       'automation': {'drive_db': [[1, 0], [5, 24]]}}])
        for bad in (True, 24000.0, 0):
            with self.subTest(rate=bad), self.assertRaises(BalagError):
                validate_resolved_chain(base, bad, 120, 192000)
        for bad in (True, 0, 1.0):
            with self.subTest(frames=bad), self.assertRaises(BalagError):
                validate_resolved_chain(base, 24000, 120, bad)
        for change in ({'frame': True}, {'frame': -1}, {'frame': 192001}, {'value': True},
                       {'value': 37}, {'bar': float('nan')}):
            candidate = copy.deepcopy(base)
            candidate[0]['automation']['drive_db']['points'][0].update(change)
            with self.subTest(change=change), self.assertRaises(BalagError):
                validate_resolved_chain(candidate, 24000, 120, 192000)
        candidate = copy.deepcopy(base)
        candidate[0]['automation']['drive_db']['points'][1]['frame'] = 0
        with self.assertRaises(BalagError):
            validate_resolved_chain(candidate, 24000, 120, 192000)
        delay = specs([{'id': 'echo', 'op': 'delay', 'time_beats': 0.5}])
        for bad in (True, 0, 6001, 6000.0):
            candidate = copy.deepcopy(delay)
            candidate[0]['delay_frames'] = bad
            with self.subTest(delay=bad), self.assertRaises(BalagError):
                validate_resolved_chain(candidate, 24000, 120, 192000)
        with self.assertRaises(BalagError):
            validate_resolved_chain(base * 9, 24000, 120, 192000)

    def test_identity_fingerprints_versions_helpers_and_empty_chain_bypasses_safely(self):
        with patch('balag.effects_dynamic.importlib.metadata.version', side_effect=lambda name: name + '-v1'):
            first = StreamingEffectProcessor().identity()
        with patch('balag.effects_dynamic.importlib.metadata.version', side_effect=lambda name: name + '-v2'):
            second = StreamingEffectProcessor().identity()
        self.assertNotEqual(first, second)
        self.assertEqual(first['filter_control_frames'], 64)
        self.assertEqual(first['block_frames'], 8192)
        self.assertEqual(set(first['libraries']), {'numpy', 'scipy', 'soundfile'})
        self.assertEqual(len(first['automation']), 64)
        self.assertEqual(len(first['implementation']), 64)
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source.wav', Path(directory) / 'output.wav'
            source.write_bytes(b'opaque empty-chain bytes')
            StreamingEffectProcessor().process(source, output, [], 24000, 120, 100)
            self.assertEqual(source.read_bytes(), output.read_bytes())
            StreamingEffectProcessor().process(source, source, [], 24000, 120, 100)
            self.assertEqual(source.read_bytes(), output.read_bytes())

    def test_import_identity_and_memory_guard_import_no_numerical_stack(self):
        script = '''
import sys
from pathlib import Path
from unittest.mock import patch
from balag.effects_dynamic import StreamingEffectProcessor
from balag.errors import BalagError
processor = StreamingEffectProcessor()
processor.identity()
chain = [{'id':'shape','op':'saturate','automation':{'drive_db':{'points':[
    {'bar':1,'frame':0,'value':12}]}}}]
with patch('balag.effects_dynamic.require_memory', side_effect=BalagError('guarded')):
    try:
        processor.process(Path('absent.wav'),Path('absent-output.wav'),chain,24000,120,100)
    except BalagError as error:
        assert str(error) == 'guarded'
    else:
        raise AssertionError('memory guard was bypassed')
assert not ({'numpy','scipy','soundfile','supriya','matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
