"""Continuous routing gains compile/cache with no numerical or DSP imports."""
import copy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag.gain_automation import POLICY, compile_gain_lane, gain_filter
from balag.project import digest, load
from balag.revisions import source_changes
from balag.routing import routing_specs
from balag.schemas import catalog, document, validate

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/routing-automation-study'


def lane(points, **kwargs):
    return compile_gain_lane(points, bars=4, bar_seconds=2, sample_rate=24000,
                             low=-90, high=12, **kwargs)


class RoutingAutomationSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'song'
        shutil.copytree(EXAMPLE, self.root)

    def test_score_metadata_frames_absolute_policy_and_no_event_or_source_mutation(self):
        project = load(self.root)
        original = copy.deepcopy((project.config, project.tracks))
        score = project.score()
        self.assertEqual((score['schema_version'], score['source_schema_version']), (6, 7))
        resolved = score['routing']['sends']['glass']['glass']['automation']
        self.assertEqual({k: resolved[k] for k in POLICY}, POLICY)
        self.assertEqual([p['frame'] for p in resolved['points']], [0, 48000, 96000, 192000])
        self.assertEqual(resolved['points'][0]['gain_db'], -24)
        self.assertEqual(score['routing']['sends']['glass']['glass']['gain_db'], -12)
        self.assertEqual(score['routing']['buses']['glass']['return_automation']['points'][2],
                         {'bar': 3., 'frame': 96000, 'gain_db': -3.})
        self.assertNotIn('automation', score['routing']['sends']['anchor']['glass'])
        self.assertEqual((project.config, project.tracks), original)
        static = copy.deepcopy(project)
        static.config['schema_version'] = 6
        static.config['buses'][0].pop('return_automation')
        static.tracks[0].pop('send_automation')
        self.assertEqual(static.score()['events'], score['events'])
        self.assertNotIn('automation_policy', static.score()['routing'])
        self.assertNotIn('return_automation', static.score()['routing']['buses']['glass'])
        self.assertEqual(set(routing_specs(project, ['anchor'])['sends']), {'anchor'})

    def test_lane_validation_bounds_rounding_collisions_and_maximum_points(self):
        for invalid in (None, {}, [], [[1]], [[1, -12, 0]], [(1, -12)], [[True, -12]],
                        [[1, True]], [[float('nan'), -12]], [[1, float('inf')]],
                        [[0.99, -12]], [[5.01, -12]], [[1, -90.01]], [[1, 12.01]],
                        [[2, -12], [1, -6]], [[1, -12], [1, -6]],
                        [[1, -12], [1 + 1e-10, -6]], [[1 + i / 64, -12] for i in range(65)]):
            with self.subTest(points=invalid), self.assertRaises(BalagError):
                lane(invalid)
        rounded = lane([[1.000031, -90], [5, 12]])
        self.assertEqual(rounded['points'][0]['frame'], round(0.000031 * 48000))
        self.assertEqual(rounded['points'][-1]['frame'], 192000)
        self.assertEqual(len(lane([[1 + i / 63, -12] for i in range(64)])['points']), 64)
        constant = lane([[2, -12]])
        self.assertEqual(constant['endpoint_policy'], 'hold')
        graph = gain_filter(rounded)
        self.assertIn('n-', graph)
        self.assertIn('pow(10', graph)
        self.assertNotIn('eval=frame', graph)
        for points in ([[1, -60.01]], [[1, 12.01]]):
            with self.assertRaises(BalagError):
                compile_gain_lane(points, bars=4, bar_seconds=2, sample_rate=24000, low=-60, high=12)
        compile_gain_lane([[1, -60], [5, 12]], bars=4, bar_seconds=2, sample_rate=24000, low=-60, high=12)

    def test_new_fields_rejected_by_legacy_and_routes_must_exist(self):
        from balag.project import read
        config, arrangement = read(self.root / 'balag.toml'), read(self.root / 'arrangement.toml')
        for version in (1, 2, 3, 4, 5, 6):
            with self.subTest(version=version), self.assertRaises(BalagError):
                validate({**config, 'schema_version': version},
                         f'project-v{version}' if version >= 2 else 'project')
            with self.subTest(arrangement=version), self.assertRaises(BalagError):
                validate(arrangement, f'arrangement-v{version}' if version >= 3 else 'arrangement')
        for topic in ('project-v7', 'instrument-v7', 'arrangement-v7'):
            self.assertIn(topic, catalog())
            self.assertTrue(document(topic)['$id'].endswith(':7'))
        path = self.root / 'arrangement.toml'
        original = path.read_text()
        path.write_text(original.replace('send_automation = { glass =', 'send_automation = { absent ='))
        with self.assertRaisesRegex(BalagError, 'requires an existing sends entry'):
            load(self.root)
        path.write_text(original.replace('sends = { glass = -12 }', 'sends = {}'))
        with self.assertRaisesRegex(BalagError, 'requires an existing sends entry'):
            load(self.root)

    def test_loaded_empty_malformed_and_colliding_lanes_are_rejected(self):
        path = self.root / 'arrangement.toml'
        original = path.read_text()
        good = '[[1, -24], [2, -6], [3, -18], [5, -18]]'
        for value in ('[]', '[[1, -91]]', '[[1, true]]', '[[1, -24], [1.0000000001, -6]]'):
            path.write_text(original.replace(good, value))
            with self.subTest(value=value), self.assertRaises(BalagError):
                load(self.root)
        path.write_text(original)
        project_path = self.root / 'balag.toml'
        original = project_path.read_text()
        for value in ('[]', '[[1, -61]]', '[[1, -18], [1.0000000001, -6]]'):
            project_path.write_text(original.replace('[[1, -18], [2, -12], [3, -3], [4, -18], [5, -18]]', value))
            with self.subTest(return_lane=value), self.assertRaises(BalagError):
                load(self.root)

    def test_legacy_v1_to_v6_source_score_hashes_stay_frozen(self):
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
             '7bae8375b96686ab187a1ec511a37cb517814d25777466562872ad1357c66dbd')):
            project = load(ROOT / 'examples' / example)
            self.assertEqual((project.identity, digest(project.score())), (identity, score))
        v2 = load(ROOT / 'examples/techno')
        v2.config.update(schema_version=2, master_effects=[])
        self.assertEqual(digest(v2.score()), '2bca933355fb55cca9c774f9e5d8fa2ab192392691efada6df5cac92a55660a7')

    def test_revision_lane_changes_modify_route_objects_without_fake_events(self):
        before = load(self.root)
        after = copy.deepcopy(before)
        after.tracks[0]['send_automation']['glass'][1][1] = -9
        after.config['buses'][0]['return_automation'][2][1] = -6
        changes = source_changes(before, after)
        self.assertEqual(changes['tracks']['modified'], ['glass'])
        self.assertEqual(changes['buses']['modified'], ['glass'])
        self.assertEqual(changes['events']['modified']['count'], 0)

    def test_gain_caches_are_granular_reusable_and_ignore_overridden_static_gains(self):
        from balag.render import render
        class Backend:
            def identity(self): return {'test': 'automated-routing-cache'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Processor:
            def __init__(self): self.version, self.calls = 1, 0
            def identity(self): return {'test': 'automation-cache-processor', 'version': self.version}
            def process(self, source, output, *args):
                self.calls += 1
                shutil.copyfile(source, output)
        project, processor, gain = load(self.root), Processor(), Processor()
        def audio(command): Path(command[-1]).write_bytes(b'mix')
        with patch('balag.render.require_memory'), \
             patch('balag.render.executable', return_value='mock'), \
             patch('balag.bus_render.executable', return_value='mock'), \
             patch('balag.bus_render._ffmpeg_version', return_value='source-test'), \
             patch('balag.render.run_audio', side_effect=audio), \
             patch('balag.bus_render.run_audio', side_effect=audio):
            def run(**kwargs):
                return render(project, backend=Backend(), track_processor=processor,
                              mix_processor=processor, gain_processor=gain, **kwargs)
            whole = run(stems=True)
            self.assertEqual(whole['source_schema_version'], 7)
            self.assertEqual(set(whole['automation_cache']['sends']), {'glass'})
            self.assertEqual(set(whole['automation_cache']['returns']), {'glass'})
            self.assertEqual(gain.calls, 2)
            project.tracks[0]['sends']['glass'] = -1
            project.config['buses'][0]['gain_db'] = -1
            ignored = run()
            self.assertEqual(ignored['automation_cache'], whole['automation_cache'])
            self.assertEqual(ignored['bus_input_cache'], whole['bus_input_cache'])
            self.assertEqual(ignored['bus_cache'], whole['bus_cache'])
            self.assertEqual(ignored['render_hash'], whole['render_hash'])
            self.assertEqual(gain.calls, 2)
            project.tracks[0]['send_automation']['glass'][1][1] = -9
            send = run()
            self.assertEqual(send['track_cache'], whole['track_cache'])
            self.assertEqual(send['insert_cache'], whole['insert_cache'])
            self.assertNotEqual(send['automation_cache']['sends'], whole['automation_cache']['sends'])
            self.assertNotEqual(send['bus_input_cache'], whole['bus_input_cache'])
            self.assertNotEqual(send['bus_cache'], whole['bus_cache'])
            project.config['buses'][0]['return_automation'][2][1] = -6
            returned = run()
            self.assertEqual(returned['bus_input_cache'], send['bus_input_cache'])
            self.assertEqual(returned['bus_cache'], send['bus_cache'])
            self.assertEqual(returned['automation_cache']['sends'], send['automation_cache']['sends'])
            self.assertNotEqual(returned['automation_cache']['returns'], send['automation_cache']['returns'])
            project.config['master_gain_db'] += 3
            project.config['master_effects'] = [{'id': 'master', 'op': 'saturate'}]
            master = run(stems=True, bars='2-3')
            self.assertEqual(master['automation_cache'], returned['automation_cache'])
            self.assertEqual(master['bus_cache'], returned['bus_cache'])
            self.assertEqual(master['source_schema_version'], 7)
            gain.version = 2
            engine = run()
            self.assertEqual(engine['track_cache'], master['track_cache'])
            self.assertEqual(engine['insert_cache'], master['insert_cache'])
            self.assertNotEqual(engine['automation_cache']['sends'], master['automation_cache']['sends'])
            self.assertNotEqual(engine['automation_cache']['returns'], master['automation_cache']['returns'])
            solo = run(solo='track:anchor')
            self.assertEqual(solo['automation_cache']['sends'], {})
            self.assertEqual(set(solo['automation_cache']['returns']), {'glass'})
            project.tracks[0].pop('send_automation')
            project.config['buses'][0].pop('return_automation')
            static = run()
            self.assertEqual(static['automation_cache'], {'sends': {}, 'returns': {}})
            self.assertIsNone(static['gain_automation_processor'])

    def test_failed_gain_materialization_is_not_published(self):
        from balag.render import render
        class Backend:
            def identity(self): return {'test': 'automated-routing-failure'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Processor:
            def identity(self): return {'test': 'copy'}
            def process(self, source, output, *args): shutil.copyfile(source, output)
        class Failure:
            def identity(self): return {'test': 'gain-failure'}
            def process(self, source, output, *args):
                output.write_bytes(b'partial')
                raise BalagError('interrupted sample gain')
        with patch('balag.render.require_memory'), \
             patch('balag.bus_render._ffmpeg_version', return_value='source-test'):
            with self.assertRaisesRegex(BalagError, 'interrupted sample gain'):
                render(load(self.root), backend=Backend(), track_processor=Processor(), gain_processor=Failure())
        cache = self.root / '.balag-cache/renders'
        self.assertEqual(list(cache.glob('gain-*.wav')), [])
        self.assertEqual(list(cache.glob('*.tmp.wav')), [])

    def test_cached_automation_still_rechecks_late_sample_reference_exclusion(self):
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
        validate_instrument(instrument, 'sample', 7)
        project = load(self.root)
        project.instruments = {'sample': instrument}
        project.tracks = [{**project.tracks[0], 'instrument': 'sample'}]
        class Backend:
            def identity(self): return {'test': 'sample-automated-cache'}
            def render_track(self, project, track_id, output): output.write_bytes(b'raw')
        class Processor:
            def identity(self): return {'test': 'sample-copy-processor'}
            def process(self, source, output, *args): shutil.copyfile(source, output)
        def audio(command): Path(command[-1]).write_bytes(b'mix')
        with patch('balag.render.require_memory'), \
             patch('balag.bus_render.executable', return_value='mock'), \
             patch('balag.bus_render._ffmpeg_version', return_value='source-test'), \
             patch('balag.bus_render.run_audio', side_effect=audio):
            result = render(project, backend=Backend(), track_processor=Processor(), gain_processor=Processor())
            self.assertTrue(result['automation_cache']['sends'])
            self.assertTrue(result['automation_cache']['returns'])
            add_reference(self.root, source)
            with self.assertRaises(ReferenceAudioError):
                render(project, backend=Backend(), track_processor=Processor(), gain_processor=Processor())

    def test_cli_schemas_score_and_revision_materialization_remain_lightweight(self):
        script = '''
import json, sys
from balag.cli import parser, dispatch
from balag.revisions import materialize
from balag.project import load
for command in [('schema','project-v7'),('schema','instrument-v7'),('schema','arrangement-v7'),
                ('score',),('docs',)]:
    json.dumps(dispatch(parser().parse_args(['--project',sys.argv[1],*command])),allow_nan=False)
with materialize(sys.argv[1], 'WORKTREE') as (project, provenance):
    assert project.score() == load(sys.argv[1]).score()
assert not ({'numpy','scipy','soundfile','supriya','matplotlib'} & sys.modules.keys())
'''
        result = subprocess.run([sys.executable, '-c', script, str(self.root)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
