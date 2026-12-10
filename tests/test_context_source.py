"""Context fixtures are source text only; no rendering or numerical libraries."""
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.context import (annotation_schema, export_bundle, iter_event_rows, json_bytes,
                           music_identity, query_context, validate_annotations)
from balag.errors import BalagError
from balag.project import load


class ContextSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = self.root / 'piece'
        self.project.mkdir()
        (self.project / 'instruments').mkdir()
        (self.project / 'balag.toml').write_text(
            'schema_version=1\ntitle="Small study"\ntempo=120\nbars=4\nsample_rate=48000\nseed=7\n')
        (self.project / 'patterns.toml').write_text('a="C4*32"\nb="~ D4 ~ E4"\n')
        (self.project / 'arrangement.toml').write_text(
            '[[tracks]]\nid="lead"\ninstrument="tone"\nregions=[{bars=[1,1],pattern="a"}]\n'
            '[[tracks]]\nid="inner"\ninstrument="tone"\nregions=[{bars=[3,3],pattern="b"}]\n')
        (self.project / 'instruments/tone.toml').write_text(
            'id="tone"\nenvelope={attack=0.01,decay=1.5}\noutput="osc"\n'
            'nodes=[{id="osc",op="sine",frequency="$frequency"}]\n')

    def context(self, value):
        (self.project / 'context.json').write_bytes(json_bytes(value))

    def test_exact_thirty_second_timing_and_derived_opt_in(self):
        rows = list(iter_event_rows(load(self.project), bars='1-1', tracks='lead'))
        self.assertEqual(len(rows), 32)
        self.assertEqual(rows[1]['offset_qn'], [1, 8])
        self.assertEqual(rows[1]['duration_qn'], [1, 8])
        self.assertEqual(rows[1]['token'], 'C4')
        self.assertNotIn('derived', rows[1])
        derived = list(iter_event_rows(load(self.project), bars='1-1', tracks=['lead'], include_derived=True))
        self.assertEqual(derived[1]['derived']['midi'], 60)
        self.assertEqual(derived[1]['derived']['offset_seconds'], 0.0625)

    def test_bounded_pages_cover_all_rows_without_gaps(self):
        pages, cursor, anchors = [], None, []
        while True:
            page = query_context(self.project, bars='1-1', tracks='lead', detail='notes',
                                 max_bytes=2200, cursor=cursor)
            self.assertLessEqual(len(json_bytes(page)), 2200)
            self.assertTrue(page['items'])
            pages.append(page)
            anchors += [row['anchor'] for row in page['items']]
            if not page['truncated']:
                self.assertIsNone(page['cursor'])
                break
            self.assertNotEqual(cursor, page['cursor'])
            cursor = page['cursor']
            self.assertLess(len(pages), 40)
        self.assertEqual(len(set(anchors)), 32)
        self.assertEqual(len(anchors), 32)
        with self.assertRaisesRegex(BalagError, 'at least'):
            query_context(self.project, detail='notes', max_bytes=64)

    def test_cursors_reject_changed_query_source_and_annotations(self):
        page = query_context(self.project, detail='notes', max_bytes=2200)
        cursor = page['cursor']
        for values in ({'bars': '2-2'}, {'tracks': 'inner'}, {'detail': 'mix'}):
            with self.subTest(values=values), self.assertRaisesRegex(BalagError, 'stale'):
                query_context(self.project, cursor=cursor, **values)
        self.context({'version': 1, 'claims': [{'kind': 'intent', 'text': 'A new intention.'}]})
        with self.assertRaisesRegex(BalagError, 'stale'):
            query_context(self.project, detail='notes', cursor=cursor)
        (self.project / 'context.json').unlink()
        path = self.project / 'patterns.toml'
        path.write_text(path.read_text().replace('C4*32', 'D4*32'))
        with self.assertRaisesRegex(BalagError, 'stale'):
            query_context(self.project, detail='notes', cursor=cursor)

    def test_prior_percussive_tails_are_included_with_history_limits(self):
        result = query_context(self.project, bars='2-2', tracks='lead', detail='notes')
        self.assertTrue(result['items'])
        self.assertTrue(all(row['bar'] == 1 and row['overlap'] == 'tail_from_before' for row in result['items']))
        self.assertFalse(result['history']['independent_crop'])
        self.assertEqual(result['history']['required_processing'], 'full_project_before_crop')

    def test_captured_adsr_parameter_release_uses_onset_value(self):
        config = self.project / 'balag.toml'
        config.write_text(config.read_text().replace('schema_version=1', 'schema_version=8'))
        (self.project / 'patterns.toml').write_text('a="C4"\nb="D4"\n')
        (self.project / 'instruments/tone.toml').write_text(
            'id="tone"\nenvelope={type="adsr",attack=0.01,decay=0.1,sustain=0.5,release="$param:tail"}\n'
            'parameters={tail={default=0.5,min=0.1,max=2,unit="seconds"}}\noutput="osc"\n'
            'nodes=[{id="osc",op="sine",frequency="$frequency"}]\n')
        path = self.project / 'arrangement.toml'
        path.write_text(path.read_text().replace('instrument="tone"',
            'instrument="tone"\nparameter_automation={tail=[[1,1],[2,0.1]]}', 1))
        row = list(iter_event_rows(load(self.project), bars='2-2', tracks='lead'))[0]
        self.assertEqual(row['estimated_end_qn'], [6, 1])
        self.assertEqual(row['parameters']['tail'], 1.0)

    def test_stable_anchor_survives_an_earlier_hit_insertion(self):
        path = self.project / 'patterns.toml'
        path.write_text('a="~ C4 ~ D4"\nb="E4"\n')
        before = next(row for row in iter_event_rows(load(self.project)) if row['token'] == 'C4')
        path.write_text('a="[~ E4] C4 ~ D4"\nb="E4"\n')
        after = next(row for row in iter_event_rows(load(self.project)) if row['token'] == 'C4')
        self.assertEqual(before['anchor'], after['anchor'])
        self.assertNotEqual(before['source_ref'], after['source_ref'])

    def test_sidecars_and_titles_do_not_change_music_identity(self):
        before = query_context(self.project)
        self.context({'version': 1, 'aliases': {'main': {'tracks': ['lead'], 'bars': [1, 2]}}})
        annotated = query_context(self.project)
        self.assertEqual(before['music_id'], annotated['music_id'])
        self.assertNotEqual(before['context_id'], annotated['context_id'])
        path = self.project / 'balag.toml'
        path.write_text(path.read_text().replace('Small study', 'Renamed study'))
        titled = query_context(self.project)
        self.assertEqual(titled['music_id'], before['music_id'])
        self.assertNotEqual(titled['source_id'], before['source_id'])

    def test_typed_claims_label_stale_evidence_without_reading_it(self):
        music = music_identity(load(self.project))
        secret = self.project / 'not-read.json'
        secret.write_text('private contents must not appear')
        self.context({'version': 1, 'claims': [
            {'kind': 'intent', 'text': 'A quiet opening.'},
            {'kind': 'source_fact', 'text': 'Source-bound assertion.', 'source_id': music},
            {'kind': 'measured_audio', 'text': 'Historical level.', 'source_id': '0' * 64,
             'render_id': '1' * 64, 'evidence_ref': 'not-read.json'},
            {'kind': 'human_feedback', 'text': 'Reported observation.', 'source_id': music,
             'render_id': '2' * 64, 'evidence_ref': 'qa/response.json'}]})
        page = query_context(self.project)
        claims = [row['claim'] for row in page['items'] if row['kind'] == 'claim']
        self.assertEqual([claim['stale'] for claim in claims], [False, False, True, False])
        self.assertEqual(claims[-1]['render_status'], 'unverified_reference')
        self.assertNotIn('private contents', json_bytes(page).decode())

    def test_annotation_scopes_and_evidence_types_are_validated(self):
        project = load(self.project)
        valid = {'version': 1, 'sections': [{'id': 'opening', 'name': 'Opening', 'bars': [1, 2]}],
                 'aliases': {'theme': {'tracks': ['lead'], 'bars': [1, 1], 'pattern': 'a'}},
                 'relationships': [{'id': 'answer', 'kind': 'response', 'tracks': ['inner'],
                    'bars': [3, 3], 'intent': 'Answer the theme.', 'preparation': 'theme', 'continuation': {'bars': [4, 4]}}]}
        self.assertEqual(validate_annotations(valid, project)['relationships'][0]['preparation'], 'theme')
        invalid = [
            {'version': True}, {'version': 1, 'events': []},
            {'version': 1, 'aliases': {'wrong': {'tracks': ['absent']}}},
            {'version': 1, 'aliases': {'wrong': {'tracks': ['inner'], 'bars': [1, 1], 'pattern': 'a'}}},
            {'version': 1, 'claims': [{'kind': 'measured_audio', 'text': 'Unsupported claim'}]},
            {'version': 1, 'claims': [{'kind': 'human_feedback', 'text': 'Unsafe ref', 'source_id': 'a' * 64,
                                       'render_id': 'b' * 64, 'evidence_ref': '../private'}]}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(BalagError):
                validate_annotations(value, project)
        schema = annotation_schema()
        self.assertEqual(schema['properties']['version']['const'], 1)
        self.assertEqual(len(schema['properties']['claims']['items']['oneOf']), 4)

    def test_large_legacy_composition_is_projected_without_events(self):
        path = self.project / 'composition.json'
        with path.open('w') as stream:
            stream.write('{"events":[')
            for index in range(2000):
                stream.write((',' if index else '') + '{"unused":"' + 'legacy-note ' * 10 + '"}')
            stream.write('],"form":[{"bars":[1,2],"name":"Legacy opening","intent":"Space"}],'
                         '"palette":{"tracks":{"lead":{"role":"melody"}}},"motifs":{"cell":[60,67]}}')
        page = query_context(self.project)
        self.assertLess(len(json_bytes(page)), 12000)
        self.assertNotIn('legacy-note', json_bytes(page).decode())
        self.assertTrue(any(row['kind'] == 'section' and row['name'] == 'Legacy opening' for row in page['items']))
        self.assertTrue(any(row['kind'] == 'voice' and row['role'] == 'melody' for row in page['items']))

    def test_bundle_has_streamed_events_exact_inventory_and_separate_ids(self):
        original = {path.relative_to(self.project).as_posix(): path.read_bytes()
                    for path in self.project.rglob('*') if path.is_file()}
        output = self.root / 'bundle'
        result = export_bundle(self.project, output)
        manifest = json.loads((output / 'manifest.json').read_text())
        rows = [json.loads(line) for line in (output / 'events.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows), 34)
        self.assertEqual(result['events'], 34)
        self.assertEqual(result['bundle_id'], manifest['bundle_id'])
        self.assertNotEqual(result['bundle_id'], result['music_id'])
        self.assertEqual(set(manifest['files']), {path.relative_to(output).as_posix()
                         for path in output.rglob('*') if path.is_file() and path.name != 'manifest.json'})
        for name, receipt in manifest['files'].items():
            raw = (output / name).read_bytes()
            self.assertEqual(receipt, {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})
        self.assertEqual(original, {path.relative_to(self.project).as_posix(): path.read_bytes()
                                  for path in self.project.rglob('*') if path.is_file()})
        with self.assertRaises(BalagError):
            export_bundle(self.project, output)

    def test_symlink_inputs_and_output_are_refused(self):
        path = self.project / 'context.json'
        path.symlink_to(self.project / 'balag.toml')
        with self.assertRaises(BalagError):
            query_context(self.project)
        path.unlink()
        target = self.root / 'linked-bundle'
        target.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(BalagError):
            export_bundle(self.project, target)

    def test_bundle_refuses_racing_empty_destination_without_replacing_it(self):
        from balag.authoring import _publish_new
        output = self.root / 'racing-output'
        created = []
        def raced(stage, destination):
            destination.mkdir()
            created.append(destination.stat().st_ino)
            _publish_new(stage, destination)
        with patch('balag.authoring._publish_new', side_effect=raced):
            with self.assertRaisesRegex(BalagError, 'already exists'):
                export_bundle(self.project, output)
        self.assertEqual(output.stat().st_ino, created[0])
        self.assertEqual(list(output.iterdir()), [])
        self.assertFalse(list(self.root.glob('.balag-source-bundle-*')))

    def test_bundle_rejects_symlink_ancestors_before_creating_directories(self):
        real = self.root / 'actual-destination'
        real.mkdir()
        alias = self.root / 'aliased-destination'
        alias.symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(BalagError, 'ancestors'):
            export_bundle(self.project, alias / 'new-parent' / 'bundle')
        self.assertEqual(list(real.iterdir()), [])

    def test_imports_do_not_load_numerical_or_audio_stacks(self):
        code = 'import sys; import balag.context; assert not ({"numpy","scipy","soundfile","supriya","matplotlib"} & sys.modules.keys())'
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
