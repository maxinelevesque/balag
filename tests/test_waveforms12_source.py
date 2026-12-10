"""V12 compact recipes, typed shaping and portable source invariants; no DSP."""

import copy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from balag import jobs
from balag.context import query_context
from balag.errors import BalagError
from balag.project import load, validate_instrument
from balag.schemas import document
from balag.waveforms12 import recipe_id, specs, validate_recipe

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/waveform-controls-study"


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class WaveformSourceTests(unittest.TestCase):
    def setUp(self):
        self.project = load(FIXTURE)
        self.patch = copy.deepcopy(self.project.instruments["spectral"])

    def test_compact_recipe_ids_context_and_portable_jobs_are_source_only(self):
        self.assertTrue(document("instrument-v12")["$id"].endswith(":12"))
        self.assertEqual(self.project.score()["schema_version"], 11)
        self.assertNotIn("partials", specs(self.patch)["tables"]["hollow"])
        self.assertIn("waveform", str(query_context(FIXTURE)))
        with tempfile.TemporaryDirectory() as directory:
            value = jobs.create_job(FIXTURE, Path(directory) / "job")
            self.assertEqual(value["state"], "ready")
        script = "from balag.project import load; from balag.context import query_context; import sys; p=load(sys.argv[1]); p.score(); query_context(p.root); assert not any(n in sys.modules for n in ('numpy','scipy','supriya','soundfile'))"
        subprocess.run(
            [sys.executable, "-c", script, str(FIXTURE)], check=True, capture_output=True
        )

    def test_recipe_identity_tracks_phase_weights_and_harmonics_not_field_order(self):
        recipe = self.patch["wavetables"]["hollow"]
        base = recipe_id(recipe)
        reverse = copy.deepcopy(recipe)
        reverse["partials"].reverse()
        self.assertEqual(recipe_id(reverse), base)
        for field, value in (("phase_cycles", 0.25), ("level", 0.5), ("harmonic", 2)):
            changed = copy.deepcopy(recipe)
            changed["partials"][0][field] = value
            self.assertNotEqual(recipe_id(changed), base)
        for bad in (
            {"partials": []},
            {"partials": [{"harmonic": 1.0, "level": 1}]},
            {"partials": [{"harmonic": 65, "level": 1}]},
            {"partials": [{"harmonic": 1, "level": 1}, {"harmonic": 2, "level": 0.1}]},
        ):
            with self.assertRaises(BalagError):
                validate_recipe(bad)

    def test_table_references_unused_tables_and_old_version_are_rejected(self):
        with self.assertRaises(BalagError):
            validate_instrument(self.patch, "old", 11)
        for frames in (["sine", "missing"], ["sine"], ["sine", "sine"]):
            bad = copy.deepcopy(self.patch)
            bad["spectrum"]["frames"] = frames
            with self.assertRaises(BalagError):
                validate_instrument(bad, "tables", 12)

    def test_additive_levels_and_processor_only_controls_are_consumed_without_dummy_nodes(self):
        patch = copy.deepcopy(self.patch)
        patch.pop("wavetables")
        patch["parameters"] = {
            "level": {"unit": "dimensionless", "min": 0, "max": 0.4, "default": 0.2}
        }
        patch["spectrum"] = {
            "kind": "additive",
            "partials": [
                {"ratio": 1, "level": 0.6},
                {"ratio": 2.76, "level": "$param:level", "phase_cycles": 0.25},
            ],
        }
        validate_instrument(patch, "partials", 12)
        patch["parameters"]["level"]["max"] = 0.5
        with self.assertRaisesRegex(BalagError, "worst-case"):
            validate_instrument(patch, "weights", 12)
        graph = copy.deepcopy(load(ROOT / "examples/expression-controls-study").instruments["held"])
        graph["parameters"]["drive"] = {"unit": "dimensionless", "min": 1, "max": 8, "default": 2}
        graph["wave_processors"] = [
            {"id": "shape", "kind": "tanh", "drive": "$param:drive", "gain": 0.5}
        ]
        validate_instrument(graph, "processed", 12)
        with self.assertRaises(BalagError):
            validate_instrument(graph, "old", 11)
        graph["parameters"]["drive"]["unit"] = "hz"
        with self.assertRaisesRegex(BalagError, "wrong unit"):
            validate_instrument(graph, "unit", 12)

    def test_worst_case_table_context_is_bounded_without_sample_arrays(self):
        patch = copy.deepcopy(self.patch)
        patch["wavetables"] = {
            f"frame{i}": {"partials": [{"harmonic": n, "level": 1 / 64} for n in range(1, 65)]}
            for i in range(8)
        }
        patch["spectrum"]["frames"] = list(patch["wavetables"])
        validate_instrument(patch, "large", 12)
        self.assertLess(len(str(specs(patch))), 6000)

    @research_only
    def test_palette_and_fixed_note_pairs_preserve_musical_inputs(self):
        from scripts.waveform_audition_sources import sources, NAMES, MATCHED

        with tempfile.TemporaryDirectory() as directory:
            prepared = sources(directory)
            self.assertEqual(tuple(prepared), NAMES)
            bank = load(prepared["bank"])
            self.assertEqual(len(bank.score()["waveform_instruments"]), 4)
            self.assertEqual({p.get("spectrum", {}).get("kind", "operators") for p in bank.instruments.values()}, {"wavetable", "additive", "operators"})
            self.assertEqual(set(MATCHED), set(NAMES[1:]))
            for kind in ("lead", "filigree"):
                new, base = prepared[kind + "-new"], prepared[kind + "-base"]
                for filename in ("balag.toml", "patterns.toml", "arrangement.toml"):
                    self.assertEqual((new / filename).read_bytes(), (base / filename).read_bytes())
                self.assertEqual(load(new).config["schema_version"], 12)
                self.assertEqual(load(base).config["schema_version"], 12)
