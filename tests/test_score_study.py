"""Known-note score statistics and immutable context publication; stdlib only."""
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.cli import parser, dispatch
from balag.errors import BalagError
from balag.project import digest
from balag.score_import import read_score
from balag.score_study import (analyze_score, chord_candidates, collate_studies,
                                context_text, import_study, inspect_study, select_measures)

XML = '''<?xml version="1.0"?>
<score-partwise version="3.1"><work><work-title>Storage fixture</work-title></work>
<identification><creator type="composer">Fixture Composer</creator></identification>
<part-list><score-part id="P1"><part-name>Test voice</part-name></score-part></part-list>
<part id="P1"><measure number="1"><attributes><divisions>2</divisions>
<key><fifths>0</fifths></key><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
<note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration></note>
<note><pitch><step>D</step><octave>4</octave></pitch><duration>2</duration></note>
<note><pitch><step>E</step><octave>4</octave></pitch><duration>2</duration><tie type="start"/></note>
<note><pitch><step>E</step><octave>4</octave></pitch><duration>2</duration><tie type="stop"/></note>
</measure><measure number="2"><note><pitch><step>C</step><octave>4</octave></pitch>
<duration>8</duration></note></measure></part></score-partwise>'''


class ScoreStudyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source.musicxml'
        self.source.write_text(XML)
        self.score = read_score(self.source, source_id='fixture')

    def test_known_motion_and_tie_duration_statistics(self):
        report = analyze_score(self.score)
        self.assertEqual(report['note_segments'], 5)
        self.assertEqual(report['tie_stop_segments'], 1)
        self.assertEqual(report['motion']['intervals_counted'], 3)
        self.assertEqual(report['motion']['absolute_interval_semitones'], {'2': 2, '4': 1})
        self.assertAlmostEqual(report['motion']['step_1_or_2_semitones_fraction'], 2/3, places=6)
        self.assertEqual(report['written_pitch_class_quarter_durations'], {'0': '5', '2': '1', '4': '2'})

    def test_selection_keeps_original_ids_and_inherited_key(self):
        selected = select_measures(self.score, 2, 2)
        part = selected['parts'][0]
        self.assertEqual(part['measures'][0]['index'], 2)
        self.assertEqual(part['measures'][0]['start_q'], '0')
        self.assertEqual(part['events'][0]['t_q'], '0')
        self.assertIn('/m2/', part['events'][0]['id'])
        self.assertEqual(part['measures'][0]['key']['fifths'], 0)
        with self.assertRaises(BalagError):
            select_measures(self.score, 2, 3)

    def test_context_keeps_written_tokens_and_avoids_functional_harmony_claims(self):
        text = context_text(self.score, analyze_score(self.score))
        self.assertIn('0+1:C4', text)
        self.assertIn('E4~start', text)
        self.assertIn('E4~stop', text)
        self.assertIn('harmonic functions unannotated', text)
        self.assertNotIn(str(self.root), text)
        self.assertEqual(chord_candidates([0, 4, 7]), [{'root_pc': 0, 'quality': 'major'}])
        self.assertEqual(len(chord_candidates([0, 3, 6, 9])), 4)

    def test_polyphonic_stream_is_not_reduced_to_an_invented_voice(self):
        score = read_score(self.source, source_id='chord-fixture')
        event = dict(score['parts'][0]['events'][0], id='added', pitch={'step': 'G', 'alter': 0, 'octave': 4, 'midi': 67})
        score['parts'][0]['events'].append(event)
        report = analyze_score(score)
        self.assertTrue(report['streams'][0]['ambiguous_polyphonic_stream'])
        self.assertEqual(report['motion']['intervals_counted'], 2)
        self.assertEqual(report['motion']['absolute_interval_semitones'], {'2': 1, '4': 1})
        self.assertEqual(report['streams'][0]['ambiguous_attack_groups'], 1)

    def test_selection_carries_prior_transpose_and_prints_timed_context(self):
        score = copy.deepcopy(self.score)
        score['parts'][0]['measures'][0].setdefault('contexts', []).append({'onset_q': '2', 'transpose': 2})
        score['parts'][0]['measures'][1].setdefault('contexts', []).append({'onset_q': '1', 'key': {'fifths': 1, 'mode': None}})
        selected = select_measures(score, 2, 2)
        report = analyze_score(selected)
        self.assertEqual(selected['parts'][0]['transpose'], 2)
        self.assertFalse(report['vertical_statistics_enabled'])
        text = context_text(selected, report)
        self.assertIn('transpose=2', text)
        self.assertIn('context {"onset_q":"1","key":{"fifths":1,"mode":null}}', text)

    def test_atomic_import_reuse_corruption_refusal_and_cli(self):
        output = self.root / 'study'
        result = import_study(self.source, output, source_id='fixture')
        self.assertFalse(result['cached'])
        self.assertTrue(import_study(self.source, output, source_id='fixture')['cached'])
        via_cli = dispatch(parser().parse_args(['study', 'context', str(output), '--json']))
        self.assertEqual(via_cli['study_id'], result['study_id'])
        (output / 'context.sctx').write_text('changed')
        with self.assertRaises(BalagError):
            inspect_study(output)

    def test_collation_rejects_duplicate_and_overlapping_source_aliases(self):
        first, alias = self.root / 'first', self.root / 'alias'
        import_study(self.source, first, source_id='first')
        import_study(self.source, alias, source_id='alias')
        report = collate_studies([first])
        self.assertEqual(report['aggregate_motion']['intervals_counted'], 3)
        roundtrip = json.loads(json.dumps(report))
        self.assertEqual(roundtrip['profile_id'], digest({k:v for k,v in roundtrip.items() if k != 'profile_id'}))
        self.assertEqual(report['composer_subsets']['Fixture Composer']['score_ids'], ['first'])
        with self.assertRaisesRegex(BalagError, 'Duplicate'):
            collate_studies([first, first])
        with self.assertRaisesRegex(BalagError, 'double-counted'):
            collate_studies([first, alias])

    def test_raw_source_provenance_and_lightweight_import_boundary(self):
        with self.assertRaisesRegex(BalagError, 'provenance'):
            import_study(self.source, self.root / 'bad', source_id='fixture', provenance={'sha256': '0'*64})
        self.assertFalse((self.root / 'bad').exists())
        program = ('import sys,json; from balag.score_study import import_study; '
                   'r=import_study(sys.argv[1],sys.argv[2],source_id="fixture"); '
                   'assert not ({"numpy","scipy","soundfile","music21","supriya"}&set(sys.modules)); '
                   'print(json.dumps({"version":r["version"]}))')
        result = subprocess.run([sys.executable, '-c', program, str(self.source), str(self.root/'light')],
                                check=True, capture_output=True, text=True, timeout=10)
        self.assertEqual(json.loads(result.stdout)['version'], 'score-context-v1')

    def test_context_and_profile_consume_verified_snapshots_during_a_rewrite(self):
        from balag import score_study
        original_read = score_study.read_regular
        for name in ('context.sctx', 'analysis.json'):
            output = self.root / name.replace('.', '-')
            import_study(self.source, output, source_id='race-fixture')
            def swap(path, maximum):
                raw = original_read(path, maximum)
                if Path(path) == output / name:
                    Path(path).write_text('changed after the verified read')
                return raw
            with patch('balag.score_study.read_regular', side_effect=swap):
                if name == 'context.sctx':
                    result = dispatch(parser().parse_args(['study', 'context', str(output)]))
                    self.assertIn('0+1:C4', result['text'])
                else:
                    self.assertEqual(collate_studies([output])['aggregate_motion']['intervals_counted'], 3)
            with self.assertRaises(BalagError):
                inspect_study(output)
