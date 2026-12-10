"""Pure dynamics controls, detector DAG/selection, trace resource and job contracts."""

import copy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from balag import jobs
from balag.authoring import _dump_toml
from balag.context import query_context
from balag.depth14 import validate_stage
from balag.errors import BalagError
from balag.production14 import canonical_effects, detector_graph, effect_specs, selected_detectors
from balag.project import load
from balag.schemas import document

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/dynamics-controls-study"


RESEARCH = (Path(__file__).resolve().parents[1] / ".forgejo").is_dir()  # Private checkout with research records.
research_only = unittest.skipUnless(RESEARCH, "needs the private research records")


class ProductionSourceTests(unittest.TestCase):
    def setUp(self):
        self.project = load(FIXTURE)
        self.effect = copy.deepcopy(self.project.tracks[0]["effects"][0])
        self.timing = dict(sample_rate=24000, bars=4, bar_seconds=2)

    def test_version_score_context_job_and_imports_remain_pure(self):
        self.assertTrue(document("project-v14")["$id"].endswith(":14"))
        self.assertEqual(self.project.score()["schema_version"], 13)
        self.assertEqual(self.project.score()["dynamics"]["processing_order"], ["kick", "harmony"])
        self.assertIn("detectors", str(query_context(FIXTURE, detail="mix")))
        with tempfile.TemporaryDirectory() as directory:
            result = jobs.create_job(FIXTURE, Path(directory) / "job", solo="harmony", stems=True)
            self.assertEqual(result["state"], "ready")
        script = "from balag.project import load; from balag.context import query_context; import sys; p=load(sys.argv[1]); p.score(); query_context(p.root,detail='mix'); assert not any(n in sys.modules for n in ('numpy','scipy','supriya','soundfile'))"
        subprocess.run(
            [sys.executable, "-c", script, str(FIXTURE)], check=True, capture_output=True
        )

    def test_detector_only_selection_closes_transitive_dependencies(self):
        selection = selected_detectors(self.project, ["harmony"])
        self.assertEqual(selection["audible_tracks"], ["harmony"])
        self.assertEqual(selection["required_tracks"], ["kick", "harmony"])
        self.assertEqual(selection["detector_only_tracks"], ["kick"])
        third = copy.deepcopy(self.project.tracks[1])
        third["id"] = "trigger"
        self.project.tracks.append(third)
        self.project.tracks[1]["effects"] = [{**self.effect, "sidechain_track": "trigger"}]
        self.assertEqual(
            selected_detectors(self.project, ["harmony"])["required_tracks"],
            ["trigger", "kick", "harmony"],
        )
        self.assertEqual(
            selected_detectors(self.project, ["trigger"])["required_tracks"], ["trigger"]
        )
        self.project.config["master_effects"] = [{**self.effect, "sidechain_track": "harmony"}]
        self.assertEqual(
            selected_detectors(self.project, ["trigger"])["required_tracks"],
            ["trigger", "kick", "harmony"],
        )

    def test_unknown_self_and_cyclic_dependencies_fail_before_backend(self):
        for source in ("missing", "harmony"):
            p = copy.deepcopy(self.project)
            p.tracks[0]["effects"][0]["sidechain_track"] = source
            with self.assertRaises(BalagError):
                detector_graph(p)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            shutil.copytree(FIXTURE, source)
            p = copy.deepcopy(self.project)
            p.tracks[1]["effects"] = [{**self.effect, "sidechain_track": "harmony"}]
            (source / "arrangement.toml").write_text(_dump_toml({"tracks": p.tracks}))
            with self.assertRaisesRegex(BalagError, "Sidechain cycle"):
                load(source)

    def test_bounds_lanes_and_declared_processor_boundary_are_strict(self):
        for change in (
            {"ratio": 0},
            {"attack_seconds": 0},
            {"release_seconds": float("inf")},
            {"wet": 2},
            {"knee_db": -1},
        ):
            with self.assertRaises(BalagError):
                canonical_effects([{**self.effect, **change}], **self.timing)
        self.effect["automation"] = {
            "threshold_dbfs": [[1, -30], [2, -12]],
            "wet": [[1, 0], [2, 1]],
        }
        spec = effect_specs([self.effect], 120, **self.timing)["resolved_chain"][0]
        self.assertEqual(spec["automation"]["threshold_dbfs"]["unit"], "dbfs")
        self.assertEqual(validate_stage(spec, 24000, 192000)["automation"], spec["automation"])
        bad = copy.deepcopy(spec)
        bad["automation"]["wet"]["points"][0]["value"] = 2
        with self.assertRaises(BalagError):
            validate_stage(bad, 24000, 192000)
        self.effect["automation"] = {"sidechain_track": [[1, 0], [2, 1]]}
        with self.assertRaises(BalagError):
            canonical_effects([self.effect], **self.timing)

    def test_trace_capacity_and_old_version_rejection(self):
        p = copy.deepcopy(self.project)
        p.tracks[0]["effects"] = [dict(id="c" + str(i), op="compressor") for i in range(33)]
        with self.assertRaisesRegex(BalagError, "32compressors"):
            detector_graph(p)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            shutil.copytree(FIXTURE, source)
            (source / "balag.toml").write_text(
                (source / "balag.toml")
                .read_text()
                .replace("schema_version = 14", "schema_version = 13")
            )
            with self.assertRaises(BalagError):
                load(source)

    def test_spatial_geometry_and_automation_are_bounded_and_declared(self):
        for effect in (
            dict(id="space", op="chorus", delay_seconds=0.001, depth_seconds=0.02),
            dict(id="space", op="diffuser", coefficient=0.9),
            dict(id="space", op="diffuser", delays_seconds=[]),
            dict(id="space", op="reverb", damping_hz=16000),
            dict(id="space", op="stereo_motion", depth=2),
            dict(id="space", op="chorus", automation={"delay_seconds": [[1, 0.02]]}),
        ):
            with self.assertRaises(BalagError):
                canonical_effects([effect], **self.timing)
        for kind in ("chorus", "diffuser", "reverb", "stereo_motion"):
            spec = effect_specs([dict(id="space", op=kind)], 120, **self.timing)["resolved_chain"][
                0
            ]
            validate_stage(spec, 24000, 192000)
            if kind == "diffuser":
                self.assertEqual(spec["delay_frames"][0], [264, 274])
            if kind == "reverb":
                self.assertEqual(spec["delay_frames"], [713, 890, 986, 1049])

    @research_only
    def test_palette_and_dry_spatial_pair_preserve_voice_notes_and_performance(self):
        from scripts.production_audition_sources import sources, NAMES

        with tempfile.TemporaryDirectory() as directory:
            prepared = sources(directory)
            self.assertEqual(tuple(prepared), NAMES)
            bank = load(prepared["bank"])
            self.assertEqual(
                {t["effects"][0]["op"] for t in bank.tracks},
                {"chorus", "diffuser", "reverb", "stereo_motion"},
            )
            harmony = load(prepared["rhythm"])
            self.assertEqual(harmony.score()["dynamics"]["compressors"], 3)
            new, base = load(prepared["lead-new"]), load(prepared["lead-base"])
            self.assertEqual(new.events(), base.events())
            self.assertEqual(new.patterns, base.patterns)
            self.assertEqual(new.instruments, base.instruments)
            self.assertNotIn("effects", base.tracks[0])
