"""Modular authoring and exact source formatting without rendering/audio imports."""

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from balag.authoring import assemble_sections, format_project, make_manifest, read_source
from balag.context import music_identity, validate_annotations
from balag.errors import BalagError
from balag.notation import parse
from balag.project import digest, load


ROOT = Path(__file__).resolve().parents[1]
PATTERN = "[C4 Eb4 G4]  ~\n[D4 ~ F#4] ~"


def fixture():
    config = {"schema_version": 1, "title": 'Small "independent" étude', "tempo": 120,
              "bars": 4, "seed": 42}
    instruments = {"tone": {"id": "tone", "output": "wave",
                            "envelope": {"attack": 0.01, "decay": 0.3},
                            "nodes": [{"id": "wave", "op": "sine", "frequency": "$frequency"}]}}
    tracks = [{"id": "melody", "instrument": "tone", "gain_db": -18, "pan": -0.1}]
    sections = [
        {"id": "opening", "name": "First light", "bars": [1, 2], "intent": "A separated rising gesture.",
         "patterns": {"cell": PATTERN}, "regions": {"melody": [{"bars": [1, 2], "pattern": "cell"}]}},
        {"id": "answer", "name": "A quiet answer", "bars": [3, 4],
         "patterns": {"answer": "G4 ~ D4 ~"},
         "regions": {"melody": [{"bars": [3, 4], "pattern": "answer", "gain_db": -2}]}},
    ]
    return config, instruments, tracks, sections


def write_tree(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for name, value in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value, str) else value)


def renderer_hashes(root):
    paths = [root / name for name in ("balag.toml", "patterns.toml", "arrangement.toml")]
    paths += sorted((root / "instruments").glob("*.toml"))
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


class AuthoringSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def project(self, name="original", *, metadata=None):
        files = assemble_sections(*fixture(), metadata=metadata)
        root = self.root / name
        write_tree(root, files)
        return root, files

    def test_independent_sections_keep_exact_pattern_text_and_inputs_unchanged(self):
        args = fixture()
        saved = copy.deepcopy(args)
        metadata = {"aliases": {"first-gesture": {"tracks": ["melody"], "bars": [1, 2], "pattern": "cell"}},
                    "technical_windows": {"quiet": [1, 2], "climax": [3, 4]},
                    "technical_targets": {"integrated_lufs": [-30, -10]}}
        files = assemble_sections(*args, metadata=metadata)
        self.assertEqual(args, saved)
        self.assertEqual(tomllib.loads(files["patterns.toml"])["cell"], PATTERN)
        self.assertEqual(parse(tomllib.loads(files["patterns.toml"])["cell"]), parse(PATTERN))
        source = self.root / "source"
        write_tree(source, files)
        project = load(source)
        self.assertEqual(len(project.events()), 14)
        self.assertEqual(project.tracks[0]["regions"][1]["bars"], [3, 4])
        context = json.loads(files["context.json"])
        self.assertEqual(context, validate_annotations(context, project))
        self.assertEqual(context["sections"][0]["id"], "opening")
        self.assertEqual(context["aliases"]["first-gesture"]["pattern"], "cell")
        manifest = json.loads(files["composition.json"])
        self.assertNotIn("events", manifest)
        self.assertEqual(manifest["composition_id"], digest({k: v for k, v in manifest.items() if k != "composition_id"}))
        region_lines = [line for line in files["arrangement.toml"].splitlines() if "pattern =" in line]
        self.assertEqual(len(region_lines), 2)
        self.assertTrue(all(line.startswith("  { bars =") and line.endswith(" },") for line in region_lines))

    def test_shared_identical_patterns_and_section_gaps(self):
        config, instruments, tracks, sections = fixture()
        sections[0]["bars"] = [1, 1]
        sections[0]["regions"]["melody"][0]["bars"] = [1, 1]
        sections[1]["patterns"] = {"cell": PATTERN}
        sections[1]["regions"]["melody"][0]["pattern"] = "cell"
        files = assemble_sections(config, list(instruments.values()), tracks, list(reversed(sections)))
        self.assertEqual(tomllib.loads(files["patterns.toml"]), {"cell": PATTERN})
        self.assertEqual([row["bars"] for row in tomllib.loads(files["arrangement.toml"])["tracks"][0]["regions"]],
                         [[1, 1], [3, 4]])

    def test_section_conflicts_and_unknown_references_are_rejected(self):
        def invalid(mutator):
            args = fixture()
            mutator(*args)
            with self.assertRaises(BalagError):
                assemble_sections(*args)

        cases = [
            lambda c, i, t, s: s[1].update(id="opening"),
            lambda c, i, t, s: s[1].update(bars=[2, 4]),
            lambda c, i, t, s: s[1]["patterns"].update(cell="C3"),
            lambda c, i, t, s: s[0]["regions"].update(unknown=[]),
            lambda c, i, t, s: s[0]["regions"]["melody"][0].update(pattern="missing"),
            lambda c, i, t, s: s[0]["regions"]["melody"][0].update(bars=[1, 3]),
            lambda c, i, t, s: s[0]["regions"]["melody"].append({"bars": [2, 2], "pattern": "cell"}),
            lambda c, i, t, s: t.append(copy.deepcopy(t[0])),
            lambda c, i, t, s: t[0].update(regions=[]),
            lambda c, i, t, s: t[0].update(instrument="missing"),
            lambda c, i, t, s: i["tone"].update(id="different"),
            lambda c, i, t, s: s[0].update(bars=[0, 1]),
            lambda c, i, t, s: s[0].update(bars=[1, True]),
            lambda c, i, t, s: c.update(tempo=float("nan")),
            lambda c, i, t, s: t[0].update(gain_db=float("inf")),
            lambda c, i, t, s: s[0].update(name=3),
        ]
        for index, mutator in enumerate(cases):
            with self.subTest(case=index):
                invalid(mutator)

    def test_read_source_is_mutable_materialized_data_without_generator(self):
        root, _files = self.project()
        (root / "generate.py").write_text('raise AssertionError("must never execute")')
        snapshot = read_source(root)
        self.assertEqual(set(snapshot), {"config", "instruments", "patterns", "tracks"})
        self.assertEqual(snapshot["patterns"]["cell"], PATTERN)
        snapshot["tracks"][0]["regions"][0]["gain_db"] = -5
        snapshot["instruments"]["tone"]["envelope"]["attack"] = 0.2
        self.assertNotIn("gain_db", read_source(root)["tracks"][0]["regions"][0])
        self.assertEqual(read_source(root)["instruments"]["tone"]["envelope"]["attack"], 0.01)

    def test_small_manifest_binds_new_bytes_and_omits_legacy_expansion(self):
        _root, files = self.project()
        legacy = {"events": [{"id": "large-event-" + str(index), "data": "expanded" * 20} for index in range(1000)],
                  "harmonic_plan": ["expanded" * 100] * 1000,
                  "technical_windows": {"quiet": [1, 2]},
                  "technical_targets": {"crest": [0, 30]}, "form": [{"name": "whole", "bars": [1, 4]}]}
        bindings = {"experiments/study/context.sctx": "a" * 64}
        manifest = make_manifest(files, metadata=legacy, study_context_bindings=bindings,
                                 generator={"module": "balag.authoring"}, provenance={"kind": "original"})
        self.assertLess(len(json.dumps(manifest)), 5000)
        self.assertNotIn("events", manifest)
        self.assertNotIn("harmonic_plan", manifest)
        self.assertEqual(manifest["study_context_files_sha256"], bindings)
        self.assertEqual(manifest["renderer_source_files_sha256"], renderer_hashes(_root))
        self.assertEqual(manifest["renderer_source_inventory_sha256"], digest(renderer_hashes(_root)))
        self.assertEqual(manifest["composition_id"], digest({k: v for k, v in manifest.items() if k != "composition_id"}))
        changed = dict(files)
        changed["patterns.toml"] += "# new literal bytes, same decoded data\n"
        different = make_manifest(changed, metadata=legacy, study_context_bindings=bindings)
        self.assertNotEqual(manifest["composition_id"], different["composition_id"])
        with self.assertRaises(BalagError):
            make_manifest(files, study_context_bindings={"../private": "a" * 64})
        with self.assertRaises(BalagError):
            make_manifest(files, study_context_bindings={"context.sctx": "bad"})

    def test_format_preserves_semantics_rebinds_manifest_and_keeps_history_exact(self):
        original, files = self.project(metadata={"form": [{"name": "all", "bars": [1, 4]}]})
        # Compact and legacy full manifests are both accepted. Add old resolved
        # data here to ensure it is historical, not embedded in the current one.
        legacy = json.loads(files["composition.json"])
        legacy.pop("composition_id")
        legacy["events"] = [{"id": "old expanded event", "bar": 1}]
        legacy["composition_id"] = digest(legacy)
        raw = (json.dumps(legacy, indent=3) + "\n").encode()
        (original / "composition.json").write_bytes(raw)
        old_notes = ("# Accepted notes\n\nCID: " + legacy["composition_id"] + "\n").encode()
        (original / "COMPOSITION.md").write_bytes(old_notes)
        # Deliberately noncanonical but semantically identical source text.
        (original / "balag.toml").write_text("# accepted source\n" + files["balag.toml"])
        original_hashes = renderer_hashes(original)
        old = load(original)
        output = self.root / "formatted"
        receipt = format_project(original, output)
        new = load(output)
        self.assertEqual(old.identity, new.identity)
        self.assertEqual((old.config, old.instruments, old.patterns, old.tracks),
                         (new.config, new.instruments, new.patterns, new.tracks))
        self.assertEqual(receipt["project_hash_before"], receipt["project_hash_after"])
        self.assertEqual(receipt["music_id"], music_identity(new))
        self.assertFalse(receipt["semantic_change"])
        self.assertEqual(renderer_hashes(original), original_hashes)
        self.assertEqual((output / "history/composition.json").read_bytes(), raw)
        self.assertEqual((output / "history/COMPOSITION.md").read_bytes(), old_notes)
        current = json.loads((output / "composition.json").read_bytes())
        self.assertNotIn("events", current)
        self.assertNotEqual(current["composition_id"], legacy["composition_id"])
        self.assertEqual(current["renderer_source_files_sha256"], renderer_hashes(output))
        self.assertEqual(current["composition_id"], digest({k: v for k, v in current.items() if k != "composition_id"}))
        self.assertIn("historical", (output / "COMPOSITION.md").read_text())
        self.assertNotIn(legacy["composition_id"], (output / "COMPOSITION.md").read_text())
        self.assertEqual(receipt["historical_artifacts"]["composition.json"]["source_binding_status"], "missing-or-stale")
        self.assertEqual(receipt["format_id"], digest({k: v for k, v in receipt.items() if k != "format_id"}))

    def test_nested_v8_formatter_and_v1_fixture_keep_compiled_identity(self):
        for name in ("production-controls-study", "techno"):
            with self.subTest(example=name):
                original = ROOT / "examples" / name
                previous = renderer_hashes(original)
                output = self.root / name
                format_project(original, output)
                self.assertEqual(load(original).identity, load(output).identity)
                self.assertEqual(renderer_hashes(original), previous)
                text = (output / "arrangement.toml").read_text()
                self.assertIn("regions = [\n", text)
                self.assertNotIn("regions = [{", text)
                if name == "production-controls-study":
                    self.assertIn("[[master_effects]]", (output / "balag.toml").read_text())
                    self.assertIn("[tracks.", text)

    def test_canonical_renderer_text_does_not_depend_on_input_key_order(self):
        original, files = self.project()
        other = self.root / "different-order"
        reordered = dict(files)
        reordered["balag.toml"] = "\n".join(reversed(files["balag.toml"].splitlines())) + "\n"
        write_tree(other, reordered)
        left, right = self.root / "left", self.root / "right"
        format_project(original, left)
        format_project(other, right)
        self.assertEqual(renderer_hashes(left), renderer_hashes(right))
        self.assertEqual(load(left).identity, load(right).identity)

    def test_formatter_refuses_existing_paths_symlinks_and_input_descendants(self):
        original, _files = self.project()
        existing = self.root / "existing"
        existing.mkdir()
        (existing / "keep").write_text("unchanged")
        for output in (existing, original, original / "nested"):
            with self.subTest(output=output.name), self.assertRaises(BalagError):
                format_project(original, output)
        self.assertEqual((existing / "keep").read_text(), "unchanged")
        destination_link = self.root / "destination-link"
        destination_link.symlink_to(existing, target_is_directory=True)
        with self.assertRaises(BalagError):
            format_project(original, destination_link)
        instrument = original / "instruments/tone.toml"
        target = self.root / "patch.toml"
        target.write_bytes(instrument.read_bytes())
        instrument.unlink()
        instrument.symlink_to(target)
        with self.assertRaises(BalagError):
            read_source(original)
        with self.assertRaises(BalagError):
            format_project(original, self.root / "bad-output")

    def test_atomic_publication_does_not_replace_racing_empty_directory(self):
        from balag.authoring import _publish_new
        original, _files = self.project()
        output = self.root / "racing-destination"

        def race(stage, destination):
            destination.mkdir()
            return _publish_new(stage, destination)

        with patch("balag.authoring._publish_new", side_effect=race), self.assertRaises(BalagError):
            format_project(original, output)
        self.assertTrue(output.is_dir())
        self.assertEqual(list(output.iterdir()), [])
        self.assertFalse(any(path.name.startswith(".balag-format-") for path in self.root.iterdir()))

    def test_invalid_or_oversized_values_fail_before_publication(self):
        original, _files = self.project()
        output = self.root / "refused"
        for text in ("schema_version = 1\ntempo = nan\nbars = 4\nseed = 1\n",
                     'schema_version = 1\ntempo = 120\nbars = 4\nseed = 1\ntitle = 2026-01-01\n'):
            (original / "balag.toml").write_text(text)
            with self.assertRaises(BalagError):
                format_project(original, output)
            self.assertFalse(output.exists())
        original, _files = self.project("bounded")
        with patch("balag.authoring.MAX_SOURCE_BYTES", 10), self.assertRaises(BalagError):
            read_source(original)
        with patch("balag.authoring._same_project", return_value=False), self.assertRaises(BalagError):
            format_project(original, output)
        self.assertFalse(output.exists())

    def test_new_operations_import_no_numerical_or_audio_stack(self):
        original, _files = self.project()
        code = """import sys
from balag.authoring import read_source, assemble_sections, make_manifest, format_project
from pathlib import Path
source = Path(sys.argv[1])
data = read_source(source)
tracks = [{k: v for k, v in t.items() if k != 'regions'} for t in data['tracks']]
sections = [{'id': 'whole', 'bars': [1, 4], 'patterns': data['patterns'],
             'regions': {t['id']: t['regions'] for t in data['tracks']}}]
files = assemble_sections(data['config'], data['instruments'], tracks, sections)
make_manifest(files)
format_project(source, Path(sys.argv[2]))
assert not any(name in sys.modules for name in ('numpy','scipy','soundfile','librosa','supriya','matplotlib'))
assert not any(name.startswith('scripts.') for name in sys.modules)
"""
        result = subprocess.run([sys.executable, "-c", code, str(original), str(self.root / "fresh-format")],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
