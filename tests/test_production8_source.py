"""Source-v8 production controls compile without numerical/audio imports."""
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch as mock_patch

from balag.automation8 import (canonical_effects, compile_lane, control_specs,
                               effect_specs, validate_continuous_parameters)
from balag.errors import BalagError
from balag.project import digest, load, read, validate_instrument
from balag.revisions import source_changes
from balag.schemas import catalog, document, validate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/production-controls-study'
TIMING = {'bars': 4, 'bar_seconds': 2, 'sample_rate': 24000}


class Production8SourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'song'
        shutil.copytree(EXAMPLE, self.root)

    def test_continuous_and_effect_metadata_keep_native_units_and_absolute_values(self):
        project = load(self.root)
        before = copy.deepcopy((project.config, project.tracks, project.instruments))
        self.assertEqual((project.score()['schema_version'], project.score()['source_schema_version']), (7, 8))
        controls = control_specs(project)
        self.assertEqual(set(controls), {'glass'})
        cutoff = controls['glass']['cutoff']
        self.assertEqual(cutoff['unit'], 'hz')
        self.assertEqual(cutoff['interpolation'], 'linear_native_units')
        self.assertEqual(cutoff['endpoint_policy'], 'hold')
        self.assertEqual(cutoff['points'][1], {'bar': 2., 'frame': 48000, 'value': 6500.})
        resolved = effect_specs(project.tracks[0]['effects'], 120, 24000, **{'bars': 4, 'bar_seconds': 2})
        drive = resolved['resolved_chain'][0]['automation']['drive_db']
        self.assertEqual(drive['unit'], 'db')
        self.assertEqual(drive['points'][0]['value'], 0)
        self.assertEqual(drive['points'][1]['value'], 12)
        self.assertEqual((project.config, project.tracks, project.instruments), before)

    def test_generic_lanes_reject_invalid_values_colliding_frames_and_excess_points(self):
        for bad in (None, [], {}, [[1]], [[1, True]], [[True, 300]], [[0.99, 300]], [[5.01, 300]],
                    [[1, float('nan')]], [[1, float('inf')]], [[1, 199]], [[1, 7001]],
                    [[2, 300], [1, 400]], [[1, 300], [1, 400]],
                    [[1, 300], [1.0000000001, 400]], [[1 + i / 64, 300] for i in range(65)]):
            with self.subTest(points=bad), self.assertRaises(BalagError):
                compile_lane(bad, **TIMING, low=200, high=7000, unit='hz')
        maximum = compile_lane([[1 + i / 63, 300] for i in range(64)], **TIMING, low=200, high=7000, unit='hz')
        self.assertEqual(len(maximum['points']), 64)
        rounded = compile_lane([[1.000031, 200], [5, 7000]], **TIMING, low=200, high=7000, unit='hz')
        self.assertEqual([p['frame'] for p in rounded['points']], [1, 192000])

    def test_continuous_target_eligibility_overlap_ranges_and_transitive_capture(self):
        patch = read(self.root / 'instruments/held.toml')
        for values, onset in (({'missing': [[1, 0.2]]}, {}), ({'cutoff': [[1, 199]]}, {}),
                              ({'cutoff': [[1, 300]]}, {'cutoff': [[1, 300]]}),
                              ({'cutoff': []}, {}), ([], {})):
            with self.subTest(values=values, onset=onset), self.assertRaises(BalagError):
                validate_continuous_parameters(values, patch, onset, **TIMING)
        with self.assertRaises(BalagError):
            validate_continuous_parameters({}, {'sample': 's1'}, {}, **TIMING)
        captured = copy.deepcopy(patch)
        captured['parameters']['time'] = {'default': 0.1, 'min': 0.02, 'max': 1, 'unit': 'seconds'}
        captured['envelope']['attack'] = '$param:time'
        with self.assertRaisesRegex(BalagError, 'envelope'):
            validate_continuous_parameters({'time': [[1, 0.2]]}, captured, {}, **TIMING)
        captured['envelope']['attack'] = 0.02
        captured['nodes'] += [{'id': 'pitch_time', 'op': 'multiply', 'a': '$param:time', 'b': 1},
                              {'id': 'pitch', 'op': 'pitch_envelope', 'start': 440, 'end': 220,
                               'seconds': 'pitch_time'}]
        with self.assertRaisesRegex(BalagError, 'envelope'):
            validate_continuous_parameters({'time': [[1, 0.2]]}, captured, {}, **TIMING)

    def test_effect_automation_targets_bounds_nyquist_and_structural_fields(self):
        def effects(value, scope='track'):
            return canonical_effects(value, scope=scope, **TIMING)
        good = [{'id': 'cut', 'op': 'lowpass', 'frequency': 1000,
                 'automation': {'frequency': [[1, 200], [5, 11000]]}}]
        self.assertEqual(effects(good)[0]['automation']['frequency'][1][1], 11000)
        for effect in (
            {'id': 'cut', 'op': 'lowpass', 'frequency': 1000, 'automation': {'frequency': [[1, 12000]]}},
            {'id': 'cut', 'op': 'lowpass', 'frequency': 1000, 'automation': {'drive_db': [[1, 3]]}},
            {'id': 'shape', 'op': 'saturate', 'automation': {'drive_db': [[1, 36.01]]}},
            {'id': 'shape', 'op': 'saturate', 'automation': {'output_gain_db': [[1, -60.01]]}},
            {'id': 'echo', 'op': 'delay', 'time_beats': 1, 'automation': {'wet': [[1, 1.01]]}},
            {'id': 'echo', 'op': 'delay', 'time_beats': 1, 'automation': {'decay': [[1, -0.01]]}},
            {'id': 'echo', 'op': 'delay', 'time_beats': 1, 'automation': {'time_beats': [[1, 2]]}},
            {'id': 'echo', 'op': 'delay', 'time_beats': 1, 'automation': {'taps': [[1, 2]]}},
            {'id': 'shape', 'op': 'saturate', 'automation': []},
            {'id': 'shape', 'op': 'saturate', 'automation': {'drive_db': []}},
        ):
            with self.subTest(effect=effect), self.assertRaises(BalagError):
                effects([effect])
        with self.assertRaises(BalagError):
            effects([{'id': 'echo', 'op': 'delay', 'time_beats': 1}], 'master')
        effects([{'id': 'cut', 'op': 'highpass', 'frequency': 30,
                  'automation': {'frequency': [[1, 25], [5, 100]]}}], 'master')

    def test_adsr_typed_bounds_references_and_legacy_version_rejection(self):
        instrument = read(self.root / 'instruments/held.toml')
        validate_instrument(instrument, 'held', 8)
        for version in range(1, 8):
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate_instrument(instrument, 'held', version)
        for key, value in [('attack', 0.00009), ('attack', 5.01), ('decay', 0.0009),
                           ('decay', 8.01), ('sustain', -0.01), ('sustain', 1.01),
                           ('release', 0.0009), ('release', 16.01), ('sustain', True),
                           ('release', float('inf')), ('type', 'unknown')]:
            bad = copy.deepcopy(instrument)
            bad['envelope'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(BalagError):
                validate_instrument(bad, 'held', 8)
        for key in ('attack', 'decay', 'sustain', 'release'):
            bad = copy.deepcopy(instrument)
            bad['envelope'].pop(key)
            with self.subTest(missing=key), self.assertRaises(BalagError):
                validate_instrument(bad, 'held', 8)
        referenced = copy.deepcopy(instrument)
        referenced['parameters']['release_time'] = {'default': 0.7, 'min': 0.001, 'max': 16, 'unit': 'seconds'}
        referenced['envelope']['release'] = '$param:release_time'
        validate_instrument(referenced, 'held', 8)
        referenced['parameters']['release_time']['unit'] = 'dimensionless'
        with self.assertRaises(BalagError):
            validate_instrument(referenced, 'held', 8)

    def test_project_fields_versioned_schemas_and_master_bounds(self):
        from jsonschema import Draft202012Validator
        config, arrangement = read(self.root / 'balag.toml'), read(self.root / 'arrangement.toml')
        for topic in ('project-v8', 'instrument-v8', 'arrangement-v8'):
            self.assertIn(topic, catalog())
            Draft202012Validator.check_schema(document(topic))
        for version in range(1, 8):
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate({**config, 'schema_version': version}, f'project-v{version}' if version >= 2 else 'project')
            with self.subTest(arrangement=version), self.assertRaises(BalagError):
                validate(arrangement, f'arrangement-v{version}' if version >= 3 else 'arrangement')
        path = self.root / 'balag.toml'
        old = path.read_text()
        for replacement in ('[]', '[[1, -61]]', '[[1, 12.01]]', '[[1, -6], [1.0000000001, -3]]'):
            path.write_text(old.replace('[[1, -12], [2, -3], [3, -9], [5, -12]]', replacement))
            with self.subTest(value=replacement), self.assertRaises(BalagError):
                load(self.root)
        path.write_text(old)

    def test_legacy_source_and_score_hashes_v1_through_v7_stay_unchanged(self):
        for example, identity, score in (
            ('techno', '4ca42fffe7abf64adef40aa79c3c610c7564967e25f8068cbe5a2b8fc27cec50',
             '588b9d3a9babfbabed84c2d13f5feb3b286564f94c30f35ad525d0053368fd9c'),
            ('controls-study', 'fe13b1058149f4720ae4964342726b3652583b1f0c63ad6fed0968c74bf031fe',
             '74dec147198a785c3dd3ba7789ca828a70185994a442c9ace965442059206256'),
            ('modulation-study', 'e13c9cada01a6865def30298682eeae02d1f40562a10c184f914374f38721299',
             '5d17aa32745c868ad596e13203f332ee3b65afaa09cd211411d72adaabb5e0e7'),
            ('inserts-study', '150f978579745c6cf7830e2a09cc34c40387bf9cdce2f2441dbfce50ea4c23c5',
             '08a53def896e463ee165d68993e0efd43fae5d698e91321827f609d4ba5fdccd'),
            ('buses-study', '23729c664e15c288e84bcd8301d6c31b4b2c7f942cbb2a23a298be6d5b4d440c',
             '7bae8375b96686ab187a1ec511a37cb517814d25777466562872ad1357c66dbd'),
            ('routing-automation-study', 'ff88ec0a551c0d33ffa8b53e609176500d33e8095939c904c6f243b0fdad3764',
             'd6ee6f4f4c0910f0b16e46e497eab8d70dada907e9726bf855d5db008df31534')):
            project = load(ROOT / 'examples' / example)
            self.assertEqual((project.identity, digest(project.score())), (identity, score))
        v2 = load(ROOT / 'examples/techno')
        v2.config.update(schema_version=2, master_effects=[])
        self.assertEqual(digest(v2.score()), '2bca933355fb55cca9c774f9e5d8fa2ab192392691efada6df5cac92a55660a7')

    def test_source_revision_control_effect_and_master_edits_keep_note_addresses(self):
        project = load(self.root)
        changed = copy.deepcopy(project)
        changed.tracks[0]['continuous_parameters']['cutoff'][1][1] = 5000
        changed.tracks[0]['effects'][0]['automation']['drive_db'][1][1] = 9
        changed.config['master_gain_automation'][1][1] = -6
        changes = source_changes(project, changed)
        self.assertEqual(changes['tracks']['modified'], ['glass'])
        self.assertIn('master_gain_automation', changes['config'])
        self.assertEqual(changes['events']['modified']['count'], 0)

    def test_caches_separate_continuous_performance_effects_routing_and_master_curves(self):
        from balag.render import render
        class Backend:
            def identity(self): return {'test': 'production8-source-cache'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Processor:
            def identity(self): return {'test': 'production8-copy-processor'}
            def process(self, source, output, *args, **kwargs): shutil.copyfile(source, output)
        project, processor = load(self.root), Processor()
        def audio(command): Path(command[-1]).write_bytes(b'mix')
        with mock_patch('balag.render.require_memory'), \
             mock_patch('balag.bus_render.executable', return_value='mock'), \
             mock_patch('balag.bus_render._ffmpeg_version', return_value='source-test'), \
             mock_patch('balag.bus_render.run_audio', side_effect=audio), \
             mock_patch('balag.render8.run_audio', side_effect=audio, create=True):
            def run(**kwargs):
                return render(project, backend=Backend(), track_processor=processor,
                              mix_processor=processor, gain_processor=processor,
                              effect_processor=processor, **kwargs)
            whole = run(stems=True)
            self.assertEqual((whole['schema_version'], whole['source_schema_version']), (4, 8))
            self.assertEqual(whole['control_timing']['quantum_frames'], 64)
            self.assertTrue(whole['automation_cache']['master_mix'])
            self.assertEqual(set(whole['automation_cache']['master_stems']),
                             {'track:glass', 'track:anchor', 'bus:glass'})
            project.tracks[0]['effects'][0]['automation']['drive_db'][1][1] = 9
            track_effect = run()
            self.assertEqual(track_effect['track_cache'], whole['track_cache'])
            self.assertNotEqual(track_effect['insert_cache']['glass'], whole['insert_cache']['glass'])
            self.assertEqual(track_effect['insert_cache']['anchor'], whole['insert_cache']['anchor'])
            project.config['buses'][0]['effects'][0]['automation']['wet'][1][1] = 0.8
            bus_effect = run()
            self.assertEqual(bus_effect['insert_cache'], track_effect['insert_cache'])
            self.assertEqual(bus_effect['bus_input_cache'], track_effect['bus_input_cache'])
            self.assertNotEqual(bus_effect['bus_cache'], track_effect['bus_cache'])
            project.config['master_gain_automation'][1][1] = -6
            master_gain = run(stems=True)
            self.assertEqual(master_gain['track_cache'], bus_effect['track_cache'])
            self.assertEqual(master_gain['insert_cache'], bus_effect['insert_cache'])
            self.assertEqual(master_gain['bus_cache'], bus_effect['bus_cache'])
            self.assertEqual(master_gain['automation_cache']['sends'], bus_effect['automation_cache']['sends'])
            self.assertEqual(master_gain['automation_cache']['returns'], bus_effect['automation_cache']['returns'])
            self.assertNotEqual(master_gain['automation_cache']['master_mix'], bus_effect['automation_cache']['master_mix'])
            project.config['master_effects'][0]['automation']['drive_db'][1][1] = 4
            master_effect = run(stems=True)
            self.assertEqual(master_effect['track_cache'], master_gain['track_cache'])
            self.assertEqual(master_effect['bus_cache'], master_gain['bus_cache'])
            self.assertEqual(master_effect['automation_cache'], master_gain['automation_cache'])
            project.tracks[0]['continuous_parameters']['cutoff'][1][1] = 5000
            continuous = run()
            self.assertNotEqual(continuous['track_cache']['glass'], master_effect['track_cache']['glass'])
            self.assertEqual(continuous['track_cache']['anchor'], master_effect['track_cache']['anchor'])

    def test_cached_v8_processing_still_rechecks_late_sample_reference_exclusion(self):
        import struct
        import wave
        from balag.assets import ReferenceAudioError, add_reference, import_sample
        from balag.render import render
        source = self.root / 'own.wav'
        with wave.open(str(source), 'wb') as output:
            output.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            output.writeframes(struct.pack('<h', 1000) * 32)
        sample = import_sample(self.root, source)
        instrument = {'id': 'sample', 'sample': sample['id'],
                      'envelope': {'type': 'adsr', 'attack': 0.001, 'decay': 0.1,
                                   'sustain': 0.5, 'release': 0.2}}
        validate_instrument(instrument, 'sample', 8)
        project = load(self.root)
        project.instruments = {'sample': instrument}
        project.tracks = [{**project.tracks[0], 'instrument': 'sample'}]
        project.tracks[0].pop('continuous_parameters')
        class Backend:
            def identity(self): return {'test': 'production8-sample-cache'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Processor:
            def identity(self): return {'test': 'production8-sample-copy'}
            def process(self, source, output, *args, **kwargs): shutil.copyfile(source, output)
        def audio(command): Path(command[-1]).write_bytes(b'mix')
        with mock_patch('balag.render.require_memory'), \
             mock_patch('balag.bus_render.executable', return_value='mock'), \
             mock_patch('balag.bus_render._ffmpeg_version', return_value='source-test'), \
             mock_patch('balag.bus_render.run_audio', side_effect=audio), \
             mock_patch('balag.render8.run_audio', side_effect=audio, create=True):
            def run():
                return render(project, backend=Backend(), track_processor=Processor(),
                              effect_processor=Processor(), gain_processor=Processor(), mix_processor=Processor())
            result = run()
            self.assertTrue(result['automation_cache']['master_mix'])
            self.assertTrue(result['bus_cache'])
            add_reference(self.root, source)
            with self.assertRaises(ReferenceAudioError):
                run()

    def test_cli_source_score_and_revision_snapshot_do_not_import_audio(self):
        script = '''
import json, sys
from balag.cli import parser, dispatch
from balag.revisions import materialize
from balag.project import load
for command in [('schema','project-v8'),('schema','instrument-v8'),('schema','arrangement-v8'),('score',),('docs',)]:
    json.dumps(dispatch(parser().parse_args(['--project',sys.argv[1],*command])),allow_nan=False)
with materialize(sys.argv[1], 'WORKTREE') as (project, provenance):
    assert project.score() == load(sys.argv[1]).score()
assert not ({'numpy','scipy','soundfile','supriya','matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script, str(self.root)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
