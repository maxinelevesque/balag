"""Parallel routing contracts and cache behavior without audio/numerical imports."""
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.project import digest, load, read
from balag.revisions import source_changes
from balag.routing import (BUS_STEM_STAGE, RETURN_STAGE, SEND_STAGE, STEM_SUM_MEMBERS,
                           routing_specs, validate_buses, validate_sends)
from balag.schemas import catalog, document, validate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/buses-study'


class BusesSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'song'
        shutil.copytree(EXAMPLE, self.root)

    def test_score_metadata_defaults_stages_namespace_and_no_source_mutation(self):
        project = load(self.root)
        original = copy.deepcopy((project.config, project.tracks))
        score = project.score()
        self.assertEqual((score['schema_version'], score['source_schema_version']), (5, 6))
        routing = score['routing']
        self.assertEqual(routing['send_stage'], SEND_STAGE)
        self.assertEqual(routing['return_stage'], RETURN_STAGE)
        self.assertEqual(routing['topology'], 'parallel_track_sends_no_bus_sends')
        self.assertEqual(routing['solo_policy'], 'selected_track_and_its_bus_inputs')
        self.assertEqual(routing['buses']['unused']['gain_db'], 0)
        self.assertEqual(routing['buses']['unused']['effects']['chain'], [])
        self.assertEqual(routing['buses']['glass']['effects']['resolved_chain'][1]['delay_frames'], 9000)
        self.assertAlmostEqual(routing['sends']['glass']['glass']['gain'], 10 ** (-6 / 20))
        self.assertEqual(routing['sends']['anchor']['glass']['gain_db'], -12)
        selected = routing_specs(project, ['glass'])
        self.assertEqual(set(selected['sends']), {'glass'})
        self.assertEqual(set(selected['buses']), {'glass', 'unused'})
        with self.assertRaises(BalagError):
            routing_specs(project, ['absent'])
        self.assertEqual((project.config, project.tracks), original)
        self.assertTrue(all('routing' not in event and 'sends' not in event for event in score['events']))

    def test_bus_and_send_validation_bounds_unknown_fields_and_acyclic_vocabulary(self):
        valid = [{'id': 'echo'}]
        self.assertEqual(validate_buses(valid, 24000), [{'id': 'echo', 'gain_db': 0., 'effects': []}])
        for bad in (None, {}, [None], [{'id': 'BAD'}], [{}, {'id': 'echo'}], valid * 2,
                    [{'id': f'b{i}'} for i in range(9)], [{'id': 'echo', 'sends': {'echo': -6}}],
                    [{'id': 'echo', 'gain_db': True}], [{'id': 'echo', 'gain_db': -60.01}],
                    [{'id': 'echo', 'gain_db': 12.01}], [{'id': 'echo', 'gain_db': float('inf')}],
                    [{'id': 'echo', 'effects': [{'id': 'cut', 'op': 'lowpass', 'frequency': 12000}]}]):
            with self.subTest(bad=bad), self.assertRaises(BalagError):
                validate_buses(bad, 24000)
        for gain in (-60, 12):
            validate_buses([{'id': 'echo', 'gain_db': gain}], 24000)
        for bad in (None, [], {'missing': 0}, {'BAD': 0}, {'echo': True}, {'echo': -90.01},
                    {'echo': 12.01}, {'echo': float('nan')}, {'echo': {'gain_db': -6}},
                    {f'b{i}': 0 for i in range(9)}):
            with self.subTest(bad=bad), self.assertRaises(BalagError):
                validate_sends(bad, valid)
        for gain in (-90, 12):
            self.assertEqual(validate_sends({'echo': gain}, valid), {'echo': float(gain)})
        self.assertEqual(validate_sends({}, valid), {})
        tiny = load(self.root)
        tiny.tracks[0]['sends'] = {'glass': -90}
        self.assertGreater(routing_specs(tiny)['sends']['glass']['glass']['gain'], 0)

    def test_versioned_schemas_and_loaded_legacy_field_rejection(self):
        from jsonschema import Draft202012Validator
        config, arrangement = read(self.root / 'balag.toml'), read(self.root / 'arrangement.toml')
        for topic in ('project-v6', 'instrument-v6', 'arrangement-v6'):
            self.assertIn(topic, catalog())
            self.assertTrue(document(topic)['$id'].endswith(':6'))
            Draft202012Validator.check_schema(document(topic))
        for version in (1, 2, 3, 4, 5):
            candidate = {**config, 'schema_version': version}
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate(candidate, f'project-v{version}' if version >= 2 else 'project')
            with self.subTest(arrangement_version=version), self.assertRaises(BalagError):
                validate(arrangement, f'arrangement-v{version}' if version >= 3 else 'arrangement')
        path = self.root / 'arrangement.toml'
        path.write_text(path.read_text().replace('sends = { glass = -6 }', 'sends = { absent = -6 }'))
        with self.assertRaisesRegex(BalagError, 'Unknown send bus'):
            load(self.root)

    def test_legacy_v1_to_v5_source_and_score_goldens_stay_unchanged(self):
        for example, identity, score in (
            ('techno', '4ca42fffe7abf64adef40aa79c3c610c7564967e25f8068cbe5a2b8fc27cec50',
             '588b9d3a9babfbabed84c2d13f5feb3b286564f94c30f35ad525d0053368fd9c'),
            ('controls-study', 'fe13b1058149f4720ae4964342726b3652583b1f0c63ad6fed0968c74bf031fe',
             '74dec147198a785c3dd3ba7789ca828a70185994a442c9ace965442059206256'),
            ('modulation-study', 'e13c9cada01a6865def30298682eeae02d1f40562a10c184f914374f38721299',
             '5d17aa32745c868ad596e13203f332ee3b65afaa09cd211411d72adaabb5e0e7'),
            ('inserts-study', '150f978579745c6cf7830e2a09cc34c40387bf9cdce2f2441dbfce50ea4c23c5',
             '08a53def896e463ee165d68993e0efd43fae5d698e91321827f609d4ba5fdccd')):
            project = load(ROOT / 'examples' / example)
            self.assertEqual((project.identity, digest(project.score())), (identity, score))
            self.assertNotIn('routing', project.score())
        project = load(ROOT / 'examples/techno')
        project.config.update(schema_version=2, master_effects=[])
        self.assertEqual((project.identity, digest(project.score())), (
            '66fef60379e9d79e8444e1fb1286b43101508aafbb24d3221fbad22277c1853b',
            '2bca933355fb55cca9c774f9e5d8fa2ab192392691efada6df5cac92a55660a7'))

    def test_revision_changes_address_bus_and_send_edits_without_fake_note_changes(self):
        before = load(self.root)
        after = copy.deepcopy(before)
        after.config['buses'][0]['gain_db'] -= 1
        after.tracks[0]['sends']['glass'] -= 1
        changes = source_changes(before, after)
        self.assertEqual(changes['buses']['modified'], ['glass'])
        self.assertEqual(changes['tracks']['modified'], ['glass'])
        self.assertEqual(changes['events']['modified']['count'], 0)
        old = load(ROOT / 'examples/inserts-study')
        self.assertNotIn('buses', source_changes(old, old))

    def test_revision_comparison_keeps_colliding_direct_and_bus_deltas_separate(self):
        from balag.comparison import compare_revisions
        @contextmanager
        def snapshot(root, revision):
            yield project, {'revision': revision}
        for version in (6, 5):
            project = load(self.root if version == 6 else ROOT / 'examples/inserts-study')
            old = {'schema_version': 4 if version == 6 else 3,
                   'mix': {'rms_dbfs': -20}, 'stems': {'glass': {'rms_dbfs': -25}}}
            new = {'schema_version': old['schema_version'],
                   'mix': {'rms_dbfs': -19}, 'stems': {'glass': {'rms_dbfs': -24}}}
            if version == 6:
                old['bus_stems'] = {'glass': {'rms_dbfs': -30}}
                new['bus_stems'] = {'glass': {'rms_dbfs': -32}}
            with patch('balag.revisions.materialize', side_effect=snapshot), \
                 patch('balag.render.render', return_value={'mix': 'unused.wav'}), \
                 patch('balag.analysis.analyze_render', side_effect=[old, new]):
                result = compare_revisions(self.root, 'before', 'after', stems=True)
            self.assertEqual(result['stem_delta']['glass']['rms_dbfs'], 1)
            if version == 6:
                self.assertEqual(result['bus_stem_delta']['glass']['rms_dbfs'], -2)
            else:
                self.assertNotIn('bus_stem_delta', result)

    def test_separate_raw_insert_bus_input_and_processed_caches(self):
        from balag.render import render
        class Backend:
            def __init__(self): self.calls = []
            def identity(self): return {'test': 'buses-source'}
            def render_track(self, project, track_id, output):
                self.calls.append(track_id)
                output.write_bytes(b'raw')
        class Processor:
            def __init__(self): self.calls = []
            def identity(self): return {'test': 'buses-source-processor'}
            def process(self, source, output, *args):
                self.calls.append(args)
                shutil.copyfile(source, output)
        project, backend, processor = load(self.root), Backend(), Processor()
        def audio(command): Path(command[-1]).write_bytes(b'mix')
        with patch('balag.render.require_memory'), \
             patch('balag.render.executable', return_value='mock'), \
             patch('balag.bus_render.executable', return_value='mock'), \
             patch('balag.bus_render._ffmpeg_version', return_value='ffmpeg-source-test'), \
             patch('balag.render.run_audio', side_effect=audio), \
             patch('balag.bus_render.run_audio', side_effect=audio):
            def run(**kwargs):
                return render(project, backend=backend, track_processor=processor,
                              mix_processor=processor, **kwargs)
            whole = run(stems=True)
            self.assertEqual((whole['schema_version'], whole['source_schema_version']), (4, 6))
            self.assertEqual(set(whole['bus_stems']), {'glass'})
            self.assertEqual(whole['active_buses'], ['glass'])
            self.assertEqual(whole['bus_stem_stage'], BUS_STEM_STAGE)
            self.assertEqual(whole['stem_sum_members'], STEM_SUM_MEMBERS)
            self.assertTrue(whole['stem_sum_to_pre_master_mix_guaranteed'])
            self.assertFalse(whole['track_stems_alone_sum_to_pre_master_mix_guaranteed'])
            self.assertEqual(whole['dry_mix'], whole['pre_master_mix'])
            self.assertEqual(len(backend.calls), 2)
            project.config['buses'][0]['effects'][0]['drive_db'] += 1
            effect_edit = run()
            self.assertEqual(effect_edit['track_cache'], whole['track_cache'])
            self.assertEqual(effect_edit['insert_cache'], whole['insert_cache'])
            self.assertEqual(effect_edit['bus_input_cache'], whole['bus_input_cache'])
            self.assertNotEqual(effect_edit['bus_cache'], whole['bus_cache'])
            project.tracks[0]['sends']['glass'] -= 1
            send_edit = run()
            self.assertEqual(send_edit['track_cache'], effect_edit['track_cache'])
            self.assertEqual(send_edit['insert_cache'], effect_edit['insert_cache'])
            self.assertNotEqual(send_edit['bus_input_cache'], effect_edit['bus_input_cache'])
            project.config['buses'][0]['gain_db'] -= 1
            return_edit = run()
            self.assertEqual(return_edit['bus_input_cache'], send_edit['bus_input_cache'])
            self.assertEqual(return_edit['bus_cache'], send_edit['bus_cache'])
            project.config['master_gain_db'] += 1
            gain_edit = run()
            self.assertEqual(gain_edit['bus_cache'], return_edit['bus_cache'])
            project.config['master_effects'] = [{'id': 'body', 'op': 'saturate'}]
            master = run(stems=True, bars='2-3')
            self.assertEqual(master['schema_version'], 4)
            self.assertEqual(master['bus_cache'], gain_edit['bus_cache'])
            self.assertEqual(master['bus_input_cache'], gain_edit['bus_input_cache'])
            self.assertEqual(set(master['bus_stems']), {'glass'})
            self.assertFalse(master['stem_sum_to_mix_guaranteed'])
            solo = run(solo='track:glass')
            self.assertEqual(set(solo['routing']['sends']), {'glass'})
            self.assertNotEqual(solo['bus_input_cache'], master['bus_input_cache'])
            self.assertEqual(len(backend.calls), 2)
            with patch('balag.bus_render._ffmpeg_version', return_value='different-ffmpeg'):
                engine_edit = run()
            self.assertEqual(engine_edit['track_cache'], master['track_cache'])
            self.assertEqual(engine_edit['insert_cache'], master['insert_cache'])
            self.assertNotEqual(engine_edit['bus_input_cache'], master['bus_input_cache'])
            self.assertNotEqual(engine_edit['bus_cache'], master['bus_cache'])
            with self.assertRaises(BalagError):
                run(solo='bus:glass')

    def test_interrupted_shared_effect_does_not_publish_partial_bus_output(self):
        from balag.render import render
        project = load(self.root)
        for track in project.tracks:
            track['effects'] = []
        class Backend:
            def identity(self): return {'test': 'bus-failure'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Failure:
            def identity(self): return {'test': 'bus-failure-processor'}
            def process(self, source, output, *args):
                output.write_bytes(b'partial')
                raise BalagError('interrupted shared effect')
        def audio(command): Path(command[-1]).write_bytes(b'mix')
        with patch('balag.render.require_memory'), \
             patch('balag.bus_render.executable', return_value='mock'), \
             patch('balag.bus_render._ffmpeg_version', return_value='ffmpeg-source-test'), \
             patch('balag.bus_render.run_audio', side_effect=audio):
            with self.assertRaisesRegex(BalagError, 'interrupted shared effect'):
                render(project, backend=Backend(), track_processor=Failure())
        cache = self.root / '.balag-cache/renders'
        self.assertEqual(list(cache.glob('*.tmp.wav')), [])
        self.assertEqual([p for p in cache.glob('bus-*.wav')
                          if not p.name.startswith('bus-input-')], [])

    def test_sample_cached_returns_still_recheck_late_reference_exclusion(self):
        import struct
        import wave
        from balag.assets import ReferenceAudioError, add_reference, import_sample
        from balag.project import validate_instrument
        from balag.render import render
        source = self.root / 'own.wav'
        with wave.open(str(source), 'wb') as output:
            output.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            output.writeframes(struct.pack('<h', 1000) * 32)
        sample = import_sample(self.root, source)
        instrument = {'id': 'sample', 'sample': sample['id'],
                      'envelope': {'attack': 0.001, 'decay': 0.1}}
        validate_instrument(instrument, 'sample', 6)
        project = load(self.root)
        project.instruments = {'sample': instrument}
        project.tracks = [{**project.tracks[0], 'instrument': 'sample'}]
        class Backend:
            def identity(self): return {'test': 'sample-bus-cache'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Processor:
            def identity(self): return {'test': 'sample-bus-processor'}
            def process(self, source, output, *args): shutil.copyfile(source, output)
        def audio(command): Path(command[-1]).write_bytes(b'mix')
        with patch('balag.render.require_memory'), \
             patch('balag.render.executable', return_value='mock'), \
             patch('balag.bus_render.executable', return_value='mock'), \
             patch('balag.bus_render._ffmpeg_version', return_value='ffmpeg-source-test'), \
             patch('balag.render.run_audio', side_effect=audio), \
             patch('balag.bus_render.run_audio', side_effect=audio):
            result = render(project, backend=Backend(), track_processor=Processor())
            self.assertIn('glass', result['bus_cache'])
            add_reference(self.root, source)
            with self.assertRaises(ReferenceAudioError):
                render(project, backend=Backend(), track_processor=Processor())

    def test_cli_revision_and_imports_remain_lightweight(self):
        script = '''
import json, sys
from balag.cli import parser, dispatch
from balag.revisions import materialize
from balag.project import load
for command in [('schema','project-v6'),('schema','instrument-v6'),('schema','arrangement-v6'),
                ('score',),('docs',)]:
    json.dumps(dispatch(parser().parse_args(['--project',sys.argv[1],*command])),allow_nan=False)
with materialize(sys.argv[1], 'WORKTREE') as (project, provenance):
    assert project.score() == load(sys.argv[1]).score()
assert not ({'numpy','scipy','soundfile','supriya','matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script, str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
