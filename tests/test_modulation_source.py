"""Continuous routes compile and cache without importing the numerical/audio stack."""
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.project import digest, load, modulation_specs, read, validate_instrument
from balag.schemas import catalog, document

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/modulation-study'


class ModulationSourceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'song'
        shutil.copytree(EXAMPLE, self.root)
        self.instrument = read(self.root / 'instruments/grain.toml')

    def test_score_routes_defaults_rates_bounds_and_onset_bases(self):
        project = load(self.root)
        score = project.score()
        self.assertEqual((score['schema_version'], score['source_schema_version']), (3, 4))
        self.assertEqual(score['events'][0]['parameters'], {'cutoff': 1800, 'level': 0.55})
        self.assertEqual(score['events'][1]['parameters'], {'cutoff': 2250, 'level': 0.55})
        self.assertNotIn('modulations', score['events'][0])
        routes = score['modulations']['grain']
        self.assertEqual(routes[0], {'id': 'brightness', 'target': 'cutoff', 'shape': 'sine',
                                    'period_beats': 1, 'depth': 1600, 'phase_cycles': 0.25,
                                    'reset': 'note', 'parameter_bounds': {'min': 200, 'max': 8000},
                                    'unit': 'hz', 'rate_hz': 2})
        self.assertEqual(routes[1]['phase_cycles'], 0)
        self.assertEqual(routes[1]['reset'], 'note')
        self.assertEqual(routes[1]['shape'], 'sine')
        self.assertEqual(routes[1]['rate_hz'], 4)
        self.assertNotIn('phase_cycles', project.instruments['grain']['modulations'][1])
        original = copy.deepcopy(project.instruments)
        project.score()
        self.assertEqual(project.instruments, original)
        project.config['tempo'] = 300
        project.instruments['grain']['modulations'][0]['period_beats'] = 0.25
        self.assertEqual(project.score()['modulations']['grain'][0]['rate_hz'], 20)
        project.tracks[0].pop('parameter_automation')
        self.assertEqual(project.events()[0].parameters['cutoff'], 2400)
        project.tracks[0].pop('parameters')
        self.assertEqual(project.events()[0].parameters['cutoff'], 2400)

    def test_invalid_routes_are_rejected_and_boundary_values_accepted(self):
        for changes in ({'target': 'missing'}, {'id': 'BAD'}, {'shape': 'triangle'},
                        {'period_beats': 0.249}, {'period_beats': 64.01},
                        {'period_beats': True}, {'period_beats': float('inf')},
                        {'depth': -1}, {'depth': 7801}, {'depth': float('nan')},
                        {'depth': True}, {'phase_cycles': -0.01}, {'phase_cycles': 1.01},
                        {'phase_cycles': float('inf')}, {'phase_cycles': True},
                        {'reset': 'project'}, {'extra': 1}):
            candidate = copy.deepcopy(self.instrument)
            candidate['modulations'][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 4)
        for key in ('id', 'target', 'period_beats', 'depth'):
            candidate = copy.deepcopy(self.instrument)
            del candidate['modulations'][0][key]
            with self.subTest(missing=key), self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 4)
        for key in ('id', 'target'):
            candidate = copy.deepcopy(self.instrument)
            candidate['modulations'][1][key] = candidate['modulations'][0][key]
            with self.subTest(duplicate=key), self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 4)
        for values in ([copy.deepcopy(self.instrument['modulations'][0])] * 9, {}, None):
            candidate = {**self.instrument, 'modulations': values}
            with self.subTest(values=values), self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 4)
        for period in (0.25, 64):
            for depth in (0, 7800):
                for phase in (0, 1):
                    candidate = copy.deepcopy(self.instrument)
                    candidate['modulations'][0].update(period_beats=period, depth=depth,
                                                        phase_cycles=phase)
                    validate_instrument(candidate, 'test', 4)
        candidate = copy.deepcopy(self.instrument)
        candidate['parameters']['level'].update(min=0.55, max=0.55)
        candidate['modulations'][1]['depth'] = 0
        validate_instrument(candidate, 'test', 4)

    def test_envelope_and_pitch_envelope_dependencies_are_onset_only(self):
        for argument in ('attack', 'decay'):
            candidate = copy.deepcopy(self.instrument)
            candidate['parameters']['time'] = {'default': 0.1, 'min': 0.01,
                                                'max': 1, 'unit': 'seconds'}
            candidate['envelope'][argument] = '$param:time'
            # A second ordinary graph use must not make the envelope use continuous.
            candidate['nodes'].append({'id': 'extra', 'op': 'multiply',
                                       'a': 'tremolo', 'b': '$param:time'})
            candidate['modulations'].append({'id': 'time', 'target': 'time',
                                             'period_beats': 1, 'depth': 0.1})
            with self.subTest(argument=argument), self.assertRaisesRegex(BalagError, 'onset-only'):
                validate_instrument(candidate, 'test', 4)
            candidate['modulations'].pop()
            validate_instrument(candidate, 'test', 4)
        for argument in ('start', 'end', 'seconds'):
            for indirect in (False, True):
                candidate = copy.deepcopy(self.instrument)
                unit = 'seconds' if argument == 'seconds' else 'hz'
                candidate['parameters']['initial'] = {'default': 0.1, 'min': 0.01,
                                                       'max': 1, 'unit': unit}
                value = '$param:initial'
                if indirect:
                    candidate['nodes'].append({'id': 'derived', 'op': 'add', 'a': value, 'b': 1})
                    value = 'derived'
                node = {'id': 'glide', 'op': 'pitch_envelope', 'start': 440, 'end': 220,
                        'seconds': 0.1, argument: value}
                candidate['nodes'].append(node)
                candidate['modulations'].append({'id': 'initial', 'target': 'initial',
                                                 'period_beats': 1, 'depth': 0.1})
                with self.subTest(argument=argument, indirect=indirect), \
                     self.assertRaisesRegex(BalagError, 'onset-only'):
                    validate_instrument(candidate, 'test', 4)
                candidate['modulations'].pop()
                validate_instrument(candidate, 'test', 4)
        # All normal frequency, arithmetic and generic graph-input uses remain eligible.
        for node in ({'id': 'osc', 'op': 'sine', 'frequency': '$param:cutoff'},
                     {'id': 'osc', 'op': 'tanh', 'input': '$param:cutoff'},
                     {'id': 'osc', 'op': 'add', 'a': '$param:cutoff', 'b': 1}):
            candidate = copy.deepcopy(self.instrument)
            candidate['nodes'][0] = node
            validate_instrument(candidate, 'test', 4)

    def test_samples_legacy_syntax_schemas_and_no_default_insertion(self):
        from jsonschema import Draft202012Validator
        for topic in ('project-v4', 'instrument-v4', 'arrangement-v4'):
            Draft202012Validator.check_schema(document(topic))
            self.assertIn(topic, catalog())
            self.assertTrue(document(topic)['$id'].endswith(':4'))
        for version in (1, 2, 3):
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate_instrument(self.instrument, 'test', version)
        for version in (1, 2, 3):
            # Isolate the new field from v3 named parameter syntax.
            candidate = {'id': 'plain', 'output': 'osc',
                         'envelope': {'attack': 0.01, 'decay': 0.5},
                         'nodes': [{'id': 'osc', 'op': 'sine', 'frequency': '$frequency'}],
                         'modulations': []}
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', version)
        sample = {'id': 'sample', 'sample': 'asset', 'envelope': {'attack': 0.01, 'decay': 0.5}}
        validate_instrument(sample, 'test', 4)
        with self.assertRaises(BalagError):
            validate_instrument({**sample, 'modulations': []}, 'test', 4)
        candidate = copy.deepcopy(self.instrument)
        candidate.pop('modulations')
        validate_instrument(candidate, 'test', 4)
        self.assertNotIn('modulations', candidate)
        self.assertEqual(modulation_specs(candidate, 120), [])
        config = read(self.root / 'balag.toml')
        for version in (True, 4.0, 24):
            (self.root / 'balag.toml').write_text('\n'.join(
                f'{key} = {str(version).lower() if key == "schema_version" else repr(value)}'
                for key, value in config.items()))
            with self.subTest(version=version), self.assertRaises(BalagError):
                load(self.root)
        # Source15–22 explicitly retain valid legacy modulation material when
        # opting into their project/performance timing and instrument contracts.
        for version in (15, 16, 17, 18, 19, 20, 21, 22):
            (self.root / 'balag.toml').write_text('\n'.join(
                f'{key} = {version if key == "schema_version" else repr(value)}' for key, value in config.items()))
            self.assertEqual(load(self.root).config['schema_version'], version)

    def test_exact_v1_v2_v3_source_and_score_goldens(self):
        project = load(ROOT / 'examples/techno')
        expected = {
            1: ('4ca42fffe7abf64adef40aa79c3c610c7564967e25f8068cbe5a2b8fc27cec50',
                '588b9d3a9babfbabed84c2d13f5feb3b286564f94c30f35ad525d0053368fd9c'),
            2: ('66fef60379e9d79e8444e1fb1286b43101508aafbb24d3221fbad22277c1853b',
                '2bca933355fb55cca9c774f9e5d8fa2ab192392691efada6df5cac92a55660a7')}
        for version in (1, 2):
            project.config['schema_version'] = version
            if version == 2:
                project.config['master_effects'] = []
            self.assertEqual((project.identity, digest(project.score())), expected[version])
            self.assertNotIn('modulations', project.score())
        controls = load(ROOT / 'examples/controls-study')
        self.assertEqual(controls.identity,
                         'fe13b1058149f4720ae4964342726b3652583b1f0c63ad6fed0968c74bf031fe')
        self.assertEqual(digest(controls.score()),
                         '74dec147198a785c3dd3ba7789ca828a70185994a442c9ace965442059206256')
        self.assertTrue(all('modulations' not in p for p in controls.instruments.values()))

    def test_route_tempo_phase_cache_invalidation_master_and_crop_keep_controls(self):
        from balag.render import render

        class Backend:
            def __init__(self):
                self.seen = []
            def identity(self):
                return {'backend': 'modulation-source-test'}
            def render_track(self, project, track_id, output):
                self.seen.append((project.events()[0].parameters.copy(),
                                  project.score()['modulations'][track_id]))
                output.write_bytes(b'fake-audio')

        class Processor:
            def identity(self):
                return {'processor': 'source-test'}
            def process(self, source, output, effects, rate):
                shutil.copyfile(source, output)

        project, backend = load(self.root), Backend()
        with patch('balag.render.require_memory'), patch('balag.render.executable', return_value='mock'), \
             patch('balag.render.run_audio', side_effect=lambda command: Path(command[-1]).write_bytes(b'mix')):
            first = render(project, backend=backend)
            same = render(project, backend=backend)
            self.assertEqual(first['track_cache'], same['track_cache'])
            self.assertEqual(len(backend.seen), 1)
            previous = first
            for field, value in (('depth', 800), ('period_beats', 2), ('phase_cycles', 0.5)):
                project.instruments['grain']['modulations'][0][field] = value
                changed = render(project, backend=backend)
                self.assertNotEqual(previous['track_cache'], changed['track_cache'])
                previous = changed
            project.config['tempo'] = 150
            changed = render(project, backend=backend)
            self.assertNotEqual(previous['track_cache'], changed['track_cache'])
            project.config['master_effects'] = [{'id': 'shape', 'op': 'saturate'}]
            wet = render(project, stems=True, bars='2-3', backend=backend,
                         mix_processor=Processor())
            self.assertEqual(wet['track_cache'], changed['track_cache'])
            self.assertEqual((wet['schema_version'], wet['source_schema_version']), (2, 4))
            self.assertFalse(wet['stem_sum_to_mix_guaranteed'])
            self.assertEqual(backend.seen[-1][0], {'cutoff': 1800, 'level': 0.55})
            self.assertEqual(backend.seen[-1][1][0]['rate_hz'], 1.25)
            self.assertEqual(len(backend.seen), 5)

    def test_schema_score_and_revision_snapshot_import_no_numerical_stack(self):
        script = '''
import json, sys
from balag.cli import parser, dispatch
from balag.revisions import materialize, source_changes
from balag.project import load
for command in [('schema', 'project-v4'), ('schema', 'instrument-v4'),
                ('schema', 'arrangement-v4'), ('score',), ('docs',)]:
    json.dumps(dispatch(parser().parse_args(['--project', sys.argv[1], *command])), allow_nan=False)
with materialize(sys.argv[1], 'WORKTREE') as (before, provenance):
    after = load(sys.argv[1])
    assert before.score() == after.score()
    after.instruments['grain']['modulations'][0]['phase_cycles'] = 0.5
    changes = source_changes(before, after)
    assert changes['instruments']['modified'] == ['grain']
    assert before.score()['modulations'] != after.score()['modulations']
    assert changes['events']['modified']['count'] == 0  # event BASE values are unchanged
assert not ({'numpy', 'scipy', 'soundfile', 'supriya', 'matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script, str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
