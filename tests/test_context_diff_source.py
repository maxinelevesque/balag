"""Musical edits stay meaningful when renderer hit addresses move."""
import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from balag.context_diff import semantic_diff
from balag.errors import BalagError

ROOT = Path(__file__).resolve().parents[1]


class ContextDiffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.before = Path(self.temp.name) / 'before'
        self.after = Path(self.temp.name) / 'after'
        for root in (self.before, self.after):
            (root / 'instruments').mkdir(parents=True)
            shutil.copyfile(ROOT / 'examples/techno/instruments/bass.toml', root / 'instruments/bass.toml')
            (root / 'balag.toml').write_text('schema_version = 1\ntitle = "Study"\ntempo = 120\nbars = 2\nseed = 7\n')
            (root / 'patterns.toml').write_text('phrase = "~ C4 D4 E4"\n')
            (root / 'arrangement.toml').write_text('[[tracks]]\nid = "voice"\ninstrument = "bass"\ngain_db = -12\nregions = [{bars = [1, 2], pattern = "phrase"}]\n')

    def test_earlier_insertion_preserves_time_anchors_and_reports_seed_changes(self):
        (self.after / 'patterns.toml').write_text('phrase = "G3 C4 D4 E4"\n')
        report = semantic_diff(self.before, self.after)
        counts = report['summary']['events']
        self.assertEqual(counts['added'], 2)
        self.assertEqual(counts['removed'], 0)
        self.assertEqual(counts['pitch_changed'], 0)
        self.assertEqual(counts['duration_changed'], 0)
        self.assertEqual(report['summary']['unchanged_pitches_and_gates'], 6)
        self.assertEqual(counts['seed_changed'], 6)
        self.assertEqual([change['at_qn'] for change in report['changes'] if change['kind'] == 'added'], [[0, 1], [4, 1]])

    def test_gain_group_is_separate_from_pitch_and_gate_preservation(self):
        path = self.after / 'arrangement.toml'
        path.write_text(path.read_text().replace('gain_db = -12', 'gain_db = -9'))
        report = semantic_diff(self.before, self.after)
        self.assertTrue(report['preserved']['selected_note_pitches_and_gates'])
        self.assertEqual(report['summary']['gain_by_track'], [{'track': 'voice', 'events': 6, 'delta_db_range': [3.0, 3.0]}])
        self.assertEqual(report['summary']['track_settings_changed'], 1)

    def test_exact_tuplets_and_short_gate_changes_are_not_float_comparisons(self):
        for root in (self.before, self.after):
            (root / 'patterns.toml').write_text('phrase = "[C4 D4 E4]"\n')
        (self.after / 'patterns.toml').write_text('phrase = "[C4 D4 [E4 ~]]"\n')
        report = semantic_diff(self.before, self.after, bars='1-1')
        changes = [change for change in report['changes'] if change['kind'] == 'duration_changed']
        self.assertEqual(changes, [{'kind': 'duration_changed', 'track': 'voice', 'bar': 1, 'at_qn': [8, 3], 'field': 'duration_qn', 'before': [4, 3], 'after': [2, 3]}])

    def test_descriptive_context_changes_do_not_imply_a_musical_change(self):
        path = self.after / 'balag.toml'
        path.write_text(path.read_text().replace('Study', 'Other title'))
        (self.after / 'context.json').write_text(json.dumps({'version': 1, 'claims': [{'kind': 'intent', 'text': 'The upper line should feel suspended.'}]}))
        report = semantic_diff(self.before, self.after)
        self.assertEqual(report['sources']['before']['music_id'], report['sources']['after']['music_id'])
        self.assertTrue(report['summary']['annotations_changed'])
        self.assertEqual(report['summary']['global_fields_changed'], [])
        self.assertEqual(sum(report['summary']['events'].values()), 0)

    def test_byte_budget_is_complete_json_and_explicit_about_omissions(self):
        (self.after / 'patterns.toml').write_text('phrase = "G3 F4 G4 A4"\n')
        full = semantic_diff(self.before, self.after)
        def framed(value):
            return (json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode()
        shell = copy.deepcopy(full)
        shell.update(changes=[], truncated=True, omitted_changes=len(full['changes']))
        maximum = len(framed(shell)) + 200
        bounded = semantic_diff(self.before, self.after, max_bytes=maximum)
        self.assertLessEqual(len(framed(bounded)), maximum)
        self.assertTrue(bounded['truncated'])
        self.assertGreater(bounded['omitted_changes'], 0)
        self.assertEqual(json.loads(framed(bounded)), bounded)
        with self.assertRaisesRegex(BalagError, 'summary'):
            semantic_diff(self.before, self.after, max_bytes=512)

    def test_invalid_scope_and_metadata_fail_without_following_links(self):
        for kwargs in ({'bars': '0-1'}, {'tracks': 'missing'}, {'max_bytes': True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(BalagError):
                semantic_diff(self.before, self.after, **kwargs)
        (self.after / 'context.json').symlink_to(self.after / 'absent')
        with self.assertRaises(BalagError):
            semantic_diff(self.before, self.after)
