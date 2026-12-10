"""Pure v13 grain controls, resource extrema and owned portable sample policy."""

import copy
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave

from balag import jobs
from balag.assets import import_sample, AssetError
from balag.authoring import _dump_toml
from balag.context import query_context
from balag.errors import BalagError
from balag.project import load, validate_instrument
from balag.schemas import document

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/granular-controls-study"


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class GranularSourceTests(unittest.TestCase):
    def setUp(self):
        self.patch = copy.deepcopy(load(FIXTURE).instruments["grains"])

    def test_version_context_and_schema_are_pure_and_backend_neutral(self):
        self.assertTrue(document("instrument-v13")["$id"].endswith(":13"))
        score = load(FIXTURE).score()
        self.assertEqual(score["schema_version"], 12)
        self.assertEqual(score["granular_instruments"]["tone"]["contract"], "granular-instrument-v1")
        self.assertIn("granular", str(query_context(FIXTURE)))
        self.assertLess(len(str(score["granular_instruments"])), 3000)
        with self.assertRaises(BalagError):
            validate_instrument(self.patch, "old", 12)
        script = "from balag.project import load; from balag.context import query_context; import sys; p=load(sys.argv[1]); p.score(); query_context(p.root); assert not any(n in sys.modules for n in ('numpy','scipy','supriya','soundfile'))"
        subprocess.run([sys.executable, "-c", script, str(FIXTURE)], check=True, capture_output=True)

    def test_overlap_uses_parameter_extrema_and_types_units_and_gate_fail_closed(self):
        for change in (
            lambda p: p["granular"].update(max_grains=8),
            lambda p: p["granular"].update(seed=1.0),
            lambda p: p["granular"].update(output_channels=2.0),
            lambda p: p["granular"].update(pan_spread=.1),
            lambda p: p["parameters"]["position"].update(unit="hz"),
            lambda p: p.update(envelope={"attack": .01, "decay": 1}),
            lambda p: p.update(envelope={"type": "reference", "name": "missing"}),
        ):
            patch = copy.deepcopy(self.patch)
            change(patch)
            if patch["granular"].get("max_grains") == 8:
                patch["granular"]["duration_seconds"] = 1
            with self.assertRaises(BalagError):
                validate_instrument(patch, "bad", 13)
        patch = copy.deepcopy(self.patch)
        patch["parameters"]["duration"] = {"unit": "seconds", "min": .01, "max": 1, "default": .01}
        patch["granular"].update(duration_seconds="$param:duration", density_hz=40)
        with self.assertRaisesRegex(BalagError, "Worst-case"):
            validate_instrument(patch, "overlap", 13)
        patch["granular"]["max_grains"] = 64
        validate_instrument(patch, "capacity", 13)

    def test_position_live_lane_and_actual_owned_bytes_bind_portable_job(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            shutil.copytree(FIXTURE, source)
            with wave.open(str(source / "own.wav"), "wb") as stream:
                stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                stream.writeframes(struct.pack("<" + "h" * 64, *range(64)))
            asset = import_sample(source, source / "own.wav", provenance={"kind": "owned-fixture"})
            patch = copy.deepcopy(self.patch)
            patch["granular"]["sample"] = asset["id"]
            (source / "instruments/grains.toml").write_text(_dump_toml(patch))
            tracks = copy.deepcopy(load(FIXTURE).tracks)
            tracks[0]["continuous_parameters"] = {"position": [[1, .1], [2, .9]]}
            (source / "arrangement.toml").write_text(_dump_toml({"tracks": tracks}))
            self.assertIn("position", load(source).score()["continuous_parameters"]["tone"])
            jobs.create_job(source, Path(directory) / "job")
            request = jobs._request(Path(directory) / "job")
            self.assertEqual(len(request["asset_files_sha256"]), 2)
            self.assertEqual(jobs.status(Path(directory) / "job")["state"], "ready")
            (source / asset["path"]).chmod(0o600)
            (source / asset["path"]).write_bytes(b"corrupt")
            with self.assertRaisesRegex(AssetError, "SHA256"):
                jobs.create_job(source, Path(directory) / "bad-job")

    def test_per_event_seed_streams_are_exact_bounded_and_distinct_without_dsp_import(self):
        from balag.backends.granular13 import event_seeds

        first = event_seeds(12345, 73)
        self.assertEqual(first, event_seeds(12345, 73))
        self.assertNotEqual(first, event_seeds(12346, 73))
        self.assertNotEqual(first, event_seeds(12345, 74))
        self.assertEqual(len(set(first.values())), 3)
        self.assertTrue(all(type(v) is int and 0 <= v < 8388608 for v in first.values()))

    @research_only
    def test_granular_palette_rebinds_only_owned_material_and_keeps_fixed_notes(self):
        from scripts.granular_audition_sources import sources, NAMES

        with tempfile.TemporaryDirectory() as directory:
            prepared = sources(directory, sample_id="sample-own-piano")
            self.assertEqual(tuple(prepared), NAMES)
            bank = load(prepared["bank"])
            self.assertEqual(len(bank.score()["granular_instruments"]), 3)
            self.assertTrue(all(p["granular"]["sample"] == "sample-own-piano" for p in bank.instruments.values()))
            for kind in ("lead", "filigree"):
                for filename in ("balag.toml", "patterns.toml", "arrangement.toml"):
                    self.assertEqual((prepared[kind+"-new"] / filename).read_bytes(), (prepared[kind+"-base"] / filename).read_bytes())
            self.assertFalse(load(prepared["lead-base"]).score()["granular_instruments"])
