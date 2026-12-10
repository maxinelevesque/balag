"""Voice-v8 compilation and control-block lowering need no numerical/audio imports."""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from balag.automation8 import compile_lane, control_specs, validate_continuous_parameters
from balag.backends.supercollider import CONTROL_BLOCK_SIZE, SuperCollider, control_block_points
from balag.errors import BalagError
from balag.project import load, read, validate_instrument
from balag.schemas import document

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/voice-controls-study'


class Voice8SourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'song'
        shutil.copytree(EXAMPLE, self.root)
        self.instrument = read(self.root / 'instruments/light.toml')
        self.timing = {'bars': 4, 'bar_seconds': 2, 'sample_rate': 24000}

    def test_continuous_score_units_rounding_base_separation_and_gate_metadata(self):
        project = load(self.root)
        score = project.score()
        self.assertEqual((score['schema_version'], score['source_schema_version']), (7, 8))
        controls = control_specs(project)
        self.assertEqual(score['continuous_parameters'], controls)
        lane = controls['light']['cutoff']
        self.assertEqual(lane['unit'], 'hz')
        self.assertEqual(lane['interpolation'], 'linear_native_units')
        self.assertEqual(lane['endpoint_policy'], 'hold')
        self.assertEqual(lane['time_origin'], 'project_start')
        self.assertEqual(lane['overrides'], 'static_value')
        self.assertEqual(lane['points'], [{'bar': 1, 'frame': 0, 'value': 500},
                                         {'bar': 3, 'frame': 96000, 'value': 6000},
                                         {'bar': 5, 'frame': 192000, 'value': 900}])
        self.assertEqual(controls['light']['level']['unit'], 'dimensionless')
        self.assertEqual(score['voice_envelopes']['light'], self.instrument['envelope'])
        for event in score['events']:
            self.assertEqual(event['gate_off_beat'], event['beat'] + event['duration_beats'])
            self.assertEqual(event['parameters']['cutoff'], 1800)
            self.assertEqual(event['parameters']['level'], 0.5)
        self.assertEqual(control_specs(project, []), {})
        single = compile_lane([[1.123456, 0.3]], **self.timing, low=0, high=1)
        self.assertEqual(single['points'][0]['frame'], round(0.123456 * 48000))
        self.assertEqual(control_block_points(single)[0], {'frame': 0, 'value': 0.3})

    def test_control_block_rounding_coalescence_last_wins_and_source_is_unchanged(self):
        lane = {'points': [{'frame': frame, 'value': value}
                           for frame, value in ((0, 1), (20, 2), (40, 3), (64, 4),
                                                (95, 5), (100, 6), (127, 7))]}
        before = copy.deepcopy(lane)
        self.assertEqual(CONTROL_BLOCK_SIZE, 64)
        self.assertEqual(control_block_points(lane), [{'frame': 0, 'value': 2},
                                                     {'frame': 64, 'value': 5},
                                                     {'frame': 128, 'value': 7}])
        self.assertEqual(lane, before)
        held = {'points': [{'frame': 100, 'value': 0.75}, {'frame': 700, 'value': 0.25}]}
        self.assertEqual(control_block_points(held), [{'frame': 0, 'value': 0.75},
                                                     {'frame': 128, 'value': 0.75},
                                                     {'frame': 704, 'value': 0.25}])
        for frame in range(1000):
            result = control_block_points({'points': [{'frame': frame, 'value': 1}]})[-1]
            self.assertLessEqual(abs(result['frame'] - frame), 32)

    def test_continuous_bounds_lane_size_frame_collisions_and_onset_capture_rejected(self):
        invalid = ({'absent': [[1, 1]]}, {'level': []}, {'level': [[1, -0.1]]},
                   {'level': [[1, 1.1]]}, {'level': [[1, True]]},
                   {'level': [[1, float('nan')]]}, {'level': [[0.9, 0.5]]},
                   {'level': [[5.1, 0.5]]}, {'level': [[2, 0.5], [1, 0.4]]},
                   {'level': [[1, 0.5], [1 + 1e-9, 0.4]]},
                   {'level': [[1 + index / 64, 0.5] for index in range(65)]},
                   {'release': [[1, 0.5]]})
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(BalagError):
                validate_continuous_parameters(values, self.instrument, {}, **self.timing)
        with self.assertRaisesRegex(BalagError, 'overlap'):
            validate_continuous_parameters({'level': [[1, 0.4]]}, self.instrument,
                                           {'level': [[1, 0.5]]}, **self.timing)
        maximum = {'level': [[1 + index / 63, 0.5] for index in range(64)]}
        validate_continuous_parameters(maximum, self.instrument, {}, **self.timing)
        # Distinct source sample frames may share a backend block; the backend coalesces.
        close = [[1, 0.2], [1 + 1 / 48000, 0.4]]
        lane = compile_lane(close, **self.timing, low=0, high=1)
        self.assertEqual([p['frame'] for p in lane['points']], [0, 1])
        self.assertEqual(control_block_points(lane), [{'frame': 0, 'value': 0.4}])
        captured = copy.deepcopy(self.instrument)
        captured['nodes'] += [{'id': 'derived', 'op': 'add', 'a': '$param:cutoff', 'b': 1},
                              {'id': 'glide', 'op': 'pitch_envelope',
                               'start': 'derived', 'end': 200, 'seconds': 1}]
        with self.assertRaisesRegex(BalagError, 'onset-captured'):
            validate_continuous_parameters({'cutoff': [[1, 400]]}, captured, {}, **self.timing)
        sample = {'id': 'sample', 'sample': 'asset', 'envelope': self.instrument['envelope']}
        with self.assertRaisesRegex(BalagError, 'graph instruments'):
            validate_continuous_parameters({}, sample, {}, **self.timing)

    def test_adsr_literal_reference_bounds_units_and_percussive_compatibility(self):
        validate_instrument(self.instrument, 'test', 8)
        envelope = {'type': 'adsr', 'attack': 0.01, 'decay': 0.1, 'sustain': 0.5, 'release': 1}
        simple = {'id': 'tone', 'envelope': envelope,
                  'nodes': [{'id': 'osc', 'op': 'sine', 'frequency': '$frequency'}], 'output': 'osc'}
        for field, low, high in (('attack', 0.0001, 5), ('decay', 0.001, 8),
                                 ('sustain', 0, 1), ('release', 0.001, 16)):
            for value in (low, high):
                candidate = copy.deepcopy(simple)
                candidate['envelope'][field] = value
                validate_instrument(candidate, 'test', 8)
            for value in (low - 0.0001, high + 0.0001, True, float('inf')):
                candidate = copy.deepcopy(simple)
                candidate['envelope'][field] = value
                with self.subTest(field=field, value=value), self.assertRaises(BalagError):
                    validate_instrument(candidate, 'test', 8)
            candidate = copy.deepcopy(simple)
            candidate['envelope'][field] = '$param:env'
            candidate['parameters'] = {'env': {'min': max(low, 0.001), 'max': high,
                                               'default': max(low, 0.001),
                                               'unit': 'dimensionless' if field == 'sustain' else 'seconds'}}
            validate_instrument(candidate, 'test', 8)
            candidate['parameters']['env']['unit'] = 'hz'
            with self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 8)
            candidate['parameters']['env']['unit'] = 'dimensionless' if field == 'sustain' else 'seconds'
            candidate['parameters']['env']['max'] = high + 1
            with self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 8)
        for omitted in ('attack', 'decay', 'sustain', 'release'):
            candidate = copy.deepcopy(simple)
            candidate['envelope'].pop(omitted)
            with self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 8)
        sample = {'id': 'sample', 'sample': 'asset', 'envelope': envelope}
        validate_instrument(sample, 'test', 8)
        for version in range(1, 8):
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate_instrument(simple, 'test', version)
        for kind in ('percussive', None):
            candidate = copy.deepcopy(simple)
            candidate['envelope'] = {'attack': 0.01, 'decay': 0.1}
            if kind:
                candidate['envelope']['type'] = kind
            validate_instrument(candidate, 'test', 8)

    def test_versioned_schemas_and_voice_cli_keep_numerical_stack_unloaded(self):
        from jsonschema import Draft202012Validator
        for topic in ('project-v8', 'arrangement-v8', 'instrument-v8'):
            Draft202012Validator.check_schema(document(topic))
            self.assertTrue(document(topic)['$id'].endswith(':8'))
        script = '''
import json, sys
from balag.cli import parser, dispatch
from balag.backends.supercollider import control_block_points
for command in [('schema', 'project-v8'), ('schema', 'instrument-v8'),
                ('schema', 'arrangement-v8'), ('score',)]:
    json.dumps(dispatch(parser().parse_args(['--project', sys.argv[1], *command])), allow_nan=False)
assert not ({'numpy', 'scipy', 'soundfile', 'supriya', 'matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script, str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        json.dumps(control_specs(load(self.root)), allow_nan=False)

    def test_imported_control_compiler_participates_in_backend_cache_identity(self):
        implementation = {'controls': 'first control compiler'}
        def source(path, *args, **kwargs):
            return implementation['controls'] if path.name == 'automation8.py' else 'same source'
        with patch('balag.backends.supercollider.executable', return_value='mock'), \
             patch('balag.backends.supercollider.subprocess.run',
                   return_value=SimpleNamespace(stdout='mock SC')), \
             patch('balag.backends.supercollider.importlib.metadata.version', return_value='mock Supriya'), \
             patch.object(Path, 'read_text', source):
            first = SuperCollider().identity()
            implementation['controls'] = 'second control compiler'
            second = SuperCollider().identity()
        self.assertEqual(first['implementation'], second['implementation'])
        self.assertEqual(first['compiler_implementation'], second['compiler_implementation'])
        self.assertNotEqual(first['control_compiler_implementation'], second['control_compiler_implementation'])
