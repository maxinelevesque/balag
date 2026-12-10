"""V5 insert compilation/cache contracts; no audio or numerical dependencies."""
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.mix import validate_master_effects
from balag.project import digest, load, read
from balag.revisions import source_changes
from balag.schemas import catalog, document, validate
from balag.track_effects import (STAGE, STEM_STAGE, TAIL_POLICY, filter_graph,
                                 track_effect_specs, validate_track_effects)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/inserts-study'
DELAY = {'id': 'echo', 'op': 'delay', 'time_beats': 0.75}


class InsertsSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'song'
        shutil.copytree(EXAMPLE, self.root)

    def test_v5_score_metadata_defaults_frame_rounding_and_no_source_mutation(self):
        project = load(self.root)
        original = copy.deepcopy(project.tracks)
        score = project.score()
        self.assertEqual((score['schema_version'], score['source_schema_version']), (4, 5))
        self.assertEqual(score['modulations'], {})
        self.assertEqual(score['track_effects']['anchor']['chain'], [])
        spec = score['track_effects']['glass']
        self.assertEqual(spec['stage'], STAGE)
        self.assertEqual(spec['tail_policy'], TAIL_POLICY)
        self.assertEqual(spec['resolved_chain'][1]['delay_frames'], 9000)
        self.assertEqual(spec['resolved_chain'][1]['time_seconds'], 0.375)
        rounded = track_effect_specs([DELAY], 137, 24000)
        frames = round(0.75 * 60 / 137 * 24000)
        self.assertEqual(rounded['resolved_chain'][0]['delay_frames'], frames)
        self.assertEqual(rounded['resolved_chain'][0]['time_seconds'], frames / 24000)
        self.assertEqual(rounded['chain'][0], {**DELAY, 'taps': 3, 'decay': 0.5, 'wet': 0.25})
        self.assertEqual(project.tracks, original)
        self.assertTrue(all('effects' not in e and 'track_effects' not in e for e in score['events']))
        modulated = load(ROOT / 'examples/modulation-study')
        before = modulated.score()
        modulated.config['schema_version'] = 5
        self.assertEqual(modulated.score()['events'], before['events'])
        self.assertEqual(modulated.score()['modulations'], before['modulations'])

    def test_bounds_types_unknown_ops_fields_ids_and_master_exclusion(self):
        for changes in ({'time_beats': 0.124}, {'time_beats': 8.1}, {'time_beats': True},
                        {'time_beats': float('inf')}, {'taps': 0}, {'taps': 9}, {'taps': True},
                        {'taps': 2.0}, {'taps': '2'}, {'decay': -0.01}, {'decay': 1.01},
                        {'decay': float('nan')}, {'wet': True}, {'wet': -0.01}, {'wet': 1.01},
                        {'op': 'feedback'}, {'feedback': 0.5}, {'id': 'BAD'}):
            with self.subTest(changes=changes), self.assertRaises(BalagError):
                validate_track_effects([{**DELAY, **changes}], 24000)
        for missing in ('id', 'op', 'time_beats'):
            candidate = {k: v for k, v in DELAY.items() if k != missing}
            with self.subTest(missing=missing), self.assertRaises(BalagError):
                validate_track_effects([candidate], 24000)
        for bad in (None, {}, [None], [DELAY] * 2, [dict(DELAY, id=f'e{i}') for i in range(9)]):
            with self.subTest(bad=bad), self.assertRaises(BalagError):
                validate_track_effects(bad, 24000)
        for rate in (True, 24000.0, 0):
            with self.subTest(rate=rate), self.assertRaises(BalagError):
                validate_track_effects([], rate)
        for beat in (0.125, 8):
            for taps in (1, 8):
                for decay in (0, 1):
                    for wet in (0, 1):
                        validate_track_effects([{**DELAY, 'time_beats': beat, 'taps': taps,
                                                 'decay': decay, 'wet': wet}], 24000)
        with self.assertRaises(BalagError):
            validate_master_effects([DELAY], 24000)
        for effect in ({'id': 'cut', 'op': 'lowpass', 'frequency': 12000},
                       {'id': 'cut', 'op': 'highpass', 'frequency': True},
                       {'id': 'shape', 'op': 'saturate', 'drive_db': 37},
                       {'id': 'shape', 'op': 'saturate', 'output_gain_db': -61}):
            with self.subTest(effect=effect), self.assertRaises(BalagError):
                validate_track_effects([effect], 24000)
        masters = [{'id': 'cut', 'op': 'highpass', 'frequency': 30},
                   {'id': 'shape', 'op': 'saturate'}]
        self.assertEqual(validate_track_effects(masters, 24000),
                         validate_master_effects(masters, 24000))

    def test_versioned_schemas_reject_legacy_inserts_and_duplicate_ids_per_track_only(self):
        from jsonschema import Draft202012Validator
        for topic in ('project-v5', 'instrument-v5', 'arrangement-v5'):
            self.assertIn(topic, catalog())
            self.assertTrue(document(topic)['$id'].endswith(':5'))
            Draft202012Validator.check_schema(document(topic))
        arrangement = read(self.root / 'arrangement.toml')
        for version in (1, 2, 3, 4):
            topic = f'arrangement-v{version}' if version >= 3 else 'arrangement'
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate(arrangement, topic)
        arrangement['tracks'][1]['effects'] = copy.deepcopy(arrangement['tracks'][0]['effects'])
        validate(arrangement, 'arrangement-v5')  # IDs scope to a track.
        path = self.root / 'arrangement.toml'
        path.write_text(path.read_text().replace('id = "echo"', 'id = "warmth"'))
        with self.assertRaisesRegex(BalagError, 'Duplicate track effect'):
            load(self.root)

    def test_source_v1_to_v4_identities_and_scores_stay_frozen(self):
        techno = load(ROOT / 'examples/techno')
        self.assertEqual((techno.identity, digest(techno.score())), (
            '4ca42fffe7abf64adef40aa79c3c610c7564967e25f8068cbe5a2b8fc27cec50',
            '588b9d3a9babfbabed84c2d13f5feb3b286564f94c30f35ad525d0053368fd9c'))
        techno.config.update(schema_version=2, master_effects=[])
        self.assertEqual((techno.identity, digest(techno.score())), (
            '66fef60379e9d79e8444e1fb1286b43101508aafbb24d3221fbad22277c1853b',
            '2bca933355fb55cca9c774f9e5d8fa2ab192392691efada6df5cac92a55660a7'))
        for example, identity, score in (
            ('controls-study', 'fe13b1058149f4720ae4964342726b3652583b1f0c63ad6fed0968c74bf031fe',
             '74dec147198a785c3dd3ba7789ca828a70185994a442c9ace965442059206256'),
            ('modulation-study', 'e13c9cada01a6865def30298682eeae02d1f40562a10c184f914374f38721299',
             '5d17aa32745c868ad596e13203f332ee3b65afaa09cd211411d72adaabb5e0e7')):
            project = load(ROOT / 'examples' / example)
            self.assertEqual((project.identity, digest(project.score())), (identity, score))
            self.assertNotIn('track_effects', project.score())

    def test_insert_cache_is_separate_from_raw_tracks_master_gain_and_master_processing(self):
        from balag.render import render
        class Backend:
            def __init__(self): self.calls = []
            def identity(self): return {'backend': 'insert-source-test'}
            def render_track(self, project, track_id, output):
                self.calls.append(track_id)
                output.write_bytes(b'raw')
        class Processor:
            def __init__(self):
                self.calls = []
                self.version = 1
            def identity(self): return {'processor': 'insert-source-test', 'version': self.version}
            def process(self, source, output, *args):
                self.calls.append(args)
                shutil.copyfile(source, output)
        project, backend, processor, master = load(self.root), Backend(), Processor(), Processor()
        with patch('balag.render.require_memory'), patch('balag.render.executable', return_value='mock'), \
             patch('balag.render.run_audio', side_effect=lambda cmd: Path(cmd[-1]).write_bytes(b'mix')):
            def run(**kwargs):
                return render(project, backend=backend, track_processor=processor,
                              mix_processor=master, **kwargs)
            initial = run(stems=True)
            self.assertEqual((initial['schema_version'], initial['source_schema_version']), (3, 5))
            self.assertEqual(initial['stem_stage'], STEM_STAGE)
            self.assertEqual(initial['pre_master_mix'], initial['dry_mix'])
            self.assertTrue(initial['stem_sum_to_mix_guaranteed'])
            self.assertEqual(len(backend.calls), 2)
            self.assertEqual(len(processor.calls), 1)
            self.assertEqual(initial['insert_cache']['anchor'], initial['track_cache']['anchor'])
            same = run(bars='2-3', stems=True)
            self.assertEqual(initial['insert_cache'], same['insert_cache'])
            self.assertEqual(len(processor.calls), 1)
            before = copy.deepcopy(project)
            project.tracks[0]['effects'][1]['wet'] = 0.75
            changes = source_changes(before, project)
            self.assertEqual(changes['tracks']['modified'], ['glass'])
            self.assertEqual(changes['events']['modified']['count'], 0)
            changed = run()
            self.assertEqual(initial['track_cache'], changed['track_cache'])
            self.assertNotEqual(initial['insert_cache']['glass'], changed['insert_cache']['glass'])
            self.assertEqual(initial['insert_cache']['anchor'], changed['insert_cache']['anchor'])
            self.assertEqual(len(backend.calls), 2)
            self.assertEqual(len(processor.calls), 2)
            project.config['master_gain_db'] += 2
            gained = run()
            self.assertEqual(changed['insert_cache'], gained['insert_cache'])
            project.config['master_effects'] = [{'id': 'body', 'op': 'saturate'}]
            wet = run(stems=True, bars='2-3')
            self.assertEqual(gained['insert_cache'], wet['insert_cache'])
            self.assertEqual(gained['track_cache'], wet['track_cache'])
            self.assertFalse(wet['stem_sum_to_mix_guaranteed'])
            self.assertTrue(wet['stem_sum_to_pre_master_mix_guaranteed'])
            self.assertEqual(len(processor.calls), 2)
            processor.version = 2
            updated = run()
            self.assertEqual(wet['track_cache'], updated['track_cache'])
            self.assertNotEqual(wet['insert_cache']['glass'], updated['insert_cache']['glass'])
            self.assertEqual(len(processor.calls), 3)
            project.tracks[0]['gain_db'] -= 1
            event_edit = run()
            self.assertNotEqual(updated['track_cache']['glass'], event_edit['track_cache']['glass'])
            self.assertEqual(updated['track_cache']['anchor'], event_edit['track_cache']['anchor'])
            self.assertEqual(len(backend.calls), 3)
            self.assertEqual(len(processor.calls), 4)
            project.config['tempo'] = 137
            tempo_edit = run()
            self.assertNotEqual(event_edit['track_cache'], tempo_edit['track_cache'])
            self.assertEqual(len(backend.calls), 5)
            self.assertEqual(len(processor.calls), 5)
            project.tracks[0]['effects'] = []
            empty = run()
            self.assertEqual(empty['insert_cache'], empty['track_cache'])
            self.assertEqual(len(processor.calls), 5)
            solo = run(solo='track:anchor', bars='2-2')
            self.assertEqual(set(solo['track_cache']), {'anchor'})

    def test_failed_insert_is_not_published_and_graph_is_sample_timed_non_normalized(self):
        from balag.render import render
        class Backend:
            def identity(self): return {'test': 'atomic'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Failure:
            def identity(self): return {'test': 'failure'}
            def process(self, source, output, *args):
                output.write_bytes(b'partial')
                raise BalagError('interrupted insert')
        with patch('balag.render.require_memory'):
            with self.assertRaisesRegex(BalagError, 'interrupted insert'):
                render(load(self.root), backend=Backend(), track_processor=Failure())
        self.assertEqual(list((self.root / '.balag-cache/renders').glob('insert-*')), [])
        graph = filter_graph([DELAY], 24000, 137, 60000)
        self.assertIn(f'adelay={round(0.75 * 60 / 137 * 24000)}S:all=1', graph)
        self.assertIn('normalize=0', graph)
        self.assertIn('atrim=end_sample=60000', graph)
        self.assertNotIn('aecho', graph)

    def test_sample_insert_cache_still_rechecks_late_reference_exclusion(self):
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
        validate_instrument(instrument, 'sample', 5)
        project = load(self.root)
        project.instruments = {'sample': instrument}
        project.tracks = [{**project.tracks[0], 'instrument': 'sample'}]
        class Backend:
            def identity(self): return {'test': 'sample-cache'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Processor:
            def identity(self): return {'test': 'sample-inserts'}
            def process(self, source, output, *args): shutil.copyfile(source, output)
        with patch('balag.render.require_memory'), patch('balag.render.executable', return_value='mock'), \
             patch('balag.render.run_audio', side_effect=lambda cmd: Path(cmd[-1]).write_bytes(b'mix')):
            result = render(project, backend=Backend(), track_processor=Processor())
            self.assertNotEqual(result['track_cache'], result['insert_cache'])
            add_reference(self.root, source)
            with self.assertRaises(ReferenceAudioError):
                render(project, backend=Backend(), track_processor=Processor())

    def test_cli_revision_and_imports_remain_lightweight(self):
        script = '''
import json, sys
from balag.cli import parser, dispatch
from balag.revisions import materialize
from balag.project import load
for command in [('schema','project-v5'),('schema','instrument-v5'),('schema','arrangement-v5'),
                ('score',),('docs',)]:
    json.dumps(dispatch(parser().parse_args(['--project',sys.argv[1],*command])),allow_nan=False)
with materialize(sys.argv[1], 'WORKTREE') as (project, provenance):
    assert project.score() == load(sys.argv[1]).score()
assert not ({'numpy','scipy','soundfile','supriya','matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script, str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
