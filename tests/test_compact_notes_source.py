"""Compact note text preserves decoded source; no provider/DSP imports."""
from pathlib import Path
import tempfile
import tomllib
import unittest

from balag.authoring import _dump_toml, format_project, read_source
from balag.project import load

ROOT = Path(__file__).resolve().parents[1]


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class CompactNotesTests(unittest.TestCase):
    def test_optional_compact_notes_keep_rationals_order_and_default_style(self):
        data = read_source(ROOT/'examples/performance-source15')
        source = {'tracks': data['tracks']}
        readable = _dump_toml(source)
        compact = _dump_toml(source, compact_notes=True)
        self.assertIn('[[tracks.notes]]', readable)
        self.assertNotIn('[[tracks.notes]]', compact)
        self.assertEqual(tomllib.loads(compact), source)
        self.assertEqual(tomllib.loads(readable), source)

    @research_only  # The large album score stays private.
    def test_large_accepted_score_formats_within_file_limit_without_identity_change(self):
        source = ROOT/'examples/ginger-snap-relay'
        before = (source/'arrangement.toml').read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/'compact'
            receipt = format_project(source, output, compact_notes=True)
            self.assertEqual(receipt['note_table_style'], 'compact-inline')
            self.assertEqual(receipt['project_hash_before'], receipt['project_hash_after'])
            self.assertEqual(load(output).identity, load(source).identity)
            self.assertLessEqual((output/'arrangement.toml').stat().st_size, 1024*1024)
            from balag.context import _source_snapshot
            frozen, _ = _source_snapshot(output)
            self.assertEqual(frozen.identity, receipt['project_hash_before'])
            self.assertEqual((source/'arrangement.toml').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
