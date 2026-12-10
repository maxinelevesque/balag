"""Named controls compile without numerical imports or an audio engine."""
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.project import digest, load, read, validate_instrument
from balag.schemas import catalog, document, validate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/controls-study'


class ControlsSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'song'
        shutil.copytree(EXAMPLE, self.root)

    def test_defaults_overrides_onsets_interpolation_and_endpoint_holds(self):
        project = load(self.root)
        self.assertEqual(project.config['schema_version'], 3)
        self.assertEqual(project.config['master_effects'], [])
        self.assertEqual(project.score()['schema_version'], 2)
        self.assertEqual(project.score()['source_schema_version'], 3)
        self.assertEqual(project.events()[0].parameters, {'cutoff': 350, 'decay': 0.12})
        second = project.events()[1]
        self.assertAlmostEqual(second.parameters['cutoff'], 1056.25)
        self.assertAlmostEqual(second.parameters['decay'], 0.18625)
        track = project.tracks[0]
        del track['parameter_automation']
        self.assertEqual(project.events()[0].parameters, {'cutoff': 900, 'decay': 0.24})
        del track['parameters']
        self.assertEqual(project.events()[0].parameters, {'cutoff': 1200, 'decay': 0.3})
        track['parameter_automation'] = {'cutoff': [[2, 500], [3, 3000]]}
        self.assertEqual(project.events()[0].parameters['cutoff'], 500)
        self.assertEqual(project.events()[-1].parameters['cutoff'], 3000)
        self.assertEqual(project.score()['events'][-1]['parameters'], project.events()[-1].parameters)

    def test_invalid_declarations_and_parameter_uses(self):
        original = read(self.root / 'instruments/grain.toml')
        invalid = []
        for key, value in [('default', 9000), ('min', 0), ('max', 96001),
                           ('unit', 'decibels'), ('default', True), ('min', float('nan'))]:
            candidate = copy.deepcopy(original)
            candidate['parameters']['cutoff'][key] = value
            invalid.append(candidate)
        for key, value in [('unit', 'dimensionless'), ('min', 0.0001), ('max', 9)]:
            candidate = copy.deepcopy(original)
            candidate['parameters']['decay'][key] = value
            invalid.append(candidate)
        for reference in ('$param:absent', '$param:Cutoff', '$param:'):
            candidate = copy.deepcopy(original)
            candidate['nodes'][-1]['frequency'] = reference
            invalid.append(candidate)
        candidate = copy.deepcopy(original)
        candidate['parameters']['cutoff']['unit'] = 'seconds'
        invalid.append(candidate)
        candidate = copy.deepcopy(original)
        candidate['parameters']['unused'] = {'default': 1, 'min': 0, 'max': 2, 'unit': 'dimensionless'}
        invalid.append(candidate)
        candidate = copy.deepcopy(original)
        candidate['parameters'] = {f'p{i}': original['parameters']['cutoff'] for i in range(17)}
        invalid.append(candidate)
        candidate = copy.deepcopy(original)
        del candidate['parameters']['cutoff']['unit']
        invalid.append(candidate)
        for candidate in invalid:
            with self.subTest(candidate=candidate), self.assertRaises(BalagError):
                validate_instrument(candidate, 'test', 3)
        sample = {'id': 'sample', 'sample': 'asset', 'envelope': {'attack': 0.01, 'decay': 0.2},
                  'parameters': {}}
        with self.assertRaises(BalagError):
            validate_instrument(sample, 'test', 3)

    def test_invalid_track_values_lanes_and_legacy_syntax(self):
        path = self.root / 'arrangement.toml'
        source = path.read_text()
        invalid = [
            ('parameters = { cutoff = 900, decay = 0.24 }', 'parameters = { absent = 900 }'),
            ('cutoff = 900', 'cutoff = 9000'),
            ('cutoff = 900', 'cutoff = true'),
            ('[[1, 350], [5, 6000], [9, 700]]', '[]'),
            ('[[1, 350], [5, 6000], [9, 700]]', '[[2, 350], [2, 400]]'),
            ('[[1, 350], [5, 6000], [9, 700]]', '[[0.9, 350]]'),
            ('[[1, 350], [5, 6000], [9, 700]]', '[[9.1, 350]]'),
            ('[[1, 350], [5, 6000], [9, 700]]', '[[1, 9000]]'),
            ('[[1, 350], [5, 6000], [9, 700]]', '[[1, nan]]'),
            ('[[1, 350], [5, 6000], [9, 700]]', '[[1, 350, 700]]'),
            ('parameter_automation = { cutoff', 'parameter_automation = { unknown'),
        ]
        for old, new in invalid:
            path.write_text(source.replace(old, new))
            with self.subTest(new=new), self.assertRaises(BalagError):
                load(self.root)
        path.write_text(source)
        config = self.root / 'balag.toml'
        for version in (1, 2):
            config.write_text((EXAMPLE / 'balag.toml').read_text().replace('= 3', f'= {version}', 1))
            with self.subTest(version=version), self.assertRaises(BalagError):
                load(self.root)
        data = read(path)
        data['tracks'][0]['parameter_automation']['cutoff'] = [[1 + i / 2000, 400] for i in range(1025)]
        with self.assertRaises(BalagError):
            validate(data, 'arrangement-v3')

    def test_legacy_source_and_score_identity_and_versioned_schemas(self):
        project = load(ROOT / 'examples/techno')
        self.assertEqual(project.identity, '4ca42fffe7abf64adef40aa79c3c610c7564967e25f8068cbe5a2b8fc27cec50')
        expected_hashes = {
            1: ('4ca42fffe7abf64adef40aa79c3c610c7564967e25f8068cbe5a2b8fc27cec50',
                '588b9d3a9babfbabed84c2d13f5feb3b286564f94c30f35ad525d0053368fd9c'),
            2: ('66fef60379e9d79e8444e1fb1286b43101508aafbb24d3221fbad22277c1853b',
                '2bca933355fb55cca9c774f9e5d8fa2ab192392691efada6df5cac92a55660a7')}
        for version in (1, 2):
            project.config['schema_version'] = version
            if version == 2:
                project.config['master_effects'] = []
            expected = []
            for event in project.events():
                value = asdict(event)
                value.pop('parameters')
                expected.append(value)
            self.assertEqual(project.score()['events'], expected)
            self.assertEqual(project.score()['schema_version'], 1)
            self.assertNotIn('source_schema_version', project.score())
            self.assertEqual((project.identity, digest(project.score())), expected_hashes[version])
            self.assertIsInstance(hash(project.events()[0]), int)
            self.assertTrue(all('parameters' not in track for track in project.tracks))
            self.assertTrue(all('parameters' not in patch for patch in project.instruments.values()))
        from jsonschema import Draft202012Validator
        for topic in ('project-v3', 'instrument-v3', 'arrangement-v3'):
            Draft202012Validator.check_schema(document(topic))
            self.assertIn(topic, catalog())
            self.assertTrue(document(topic)['$id'].endswith(':3'))

    def test_control_values_invalidate_track_cache_and_master_preserves_controls(self):
        from balag.render import render

        class Backend:
            seen = []
            def identity(self):
                return {'backend': 'source-test'}
            def render_track(self, project, track_id, output):
                self.seen.append(project.events()[0].parameters.copy())
                output.write_bytes(b'fake-audio')

        class Processor:
            def identity(self):
                return {'processor': 'source-test'}
            def process(self, source, output, effects, rate):
                shutil.copyfile(source, output)

        backend = Backend()
        project = load(self.root)
        with patch('balag.render.require_memory'), patch('balag.render.executable', return_value='mock'), \
             patch('balag.render.run_audio', side_effect=lambda command: Path(command[-1]).write_bytes(b'mix')):
            first = render(project, backend=backend)
            same = render(project, backend=backend)
            self.assertEqual(first['track_cache'], same['track_cache'])
            self.assertEqual(len(backend.seen), 1)
            before = project.identity
            project.tracks[0]['parameter_automation']['cutoff'][0][1] = 400
            changed = render(project, backend=backend)
            self.assertNotEqual(before, project.identity)
            self.assertNotEqual(first['track_cache'], changed['track_cache'])
            self.assertNotEqual(digest(first), digest(changed))
            project.config['master_effects'] = [{'id': 'shape', 'op': 'saturate'}]
            wet = render(project, backend=backend, mix_processor=Processor())
            self.assertEqual(wet['track_cache'], changed['track_cache'])
            self.assertEqual(wet['source_schema_version'], 3)
            self.assertEqual(wet['schema_version'], 2)
            self.assertFalse(wet['stem_sum_to_mix_guaranteed'])
            self.assertEqual(backend.seen[-1]['cutoff'], 400)

    def test_schema_and_score_cli_import_no_numeric_audio_stack(self):
        script = '''
import json, sys
from balag.cli import parser, dispatch
for command in [('schema', 'project-v3'), ('schema', 'instrument-v3'),
                ('schema', 'arrangement-v3'), ('score',), ('docs',)]:
    result = dispatch(parser().parse_args(['--project', sys.argv[1], *command]))
    json.dumps(result, allow_nan=False)
assert not ({'numpy', 'scipy', 'soundfile', 'supriya', 'matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script, str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('git'), 'needs Git')
    def test_revision_whitelist_preserves_controls_and_reports_changed_events(self):
        from balag.revisions import materialize, source_changes
        from test_revisions import commit, git
        git(self.root, 'init', '-q')
        first = commit(self.root, 'controls')
        path = self.root / 'arrangement.toml'
        path.write_text(path.read_text().replace('[1, 350]', '[1, 450]'))
        with materialize(self.root, first) as (before, _):
            after = load(self.root)
            changes = source_changes(before, after)
            self.assertEqual(before.events()[0].parameters['cutoff'], 350)
            self.assertEqual(after.events()[0].parameters['cutoff'], 450)
            self.assertEqual(changes['tracks']['modified'], ['grain'])
            self.assertGreater(changes['events']['modified']['count'], 0)
