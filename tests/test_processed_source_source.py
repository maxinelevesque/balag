"""Owned synthetic stage/transport controls; no rendering or numerical imports."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest

from balag import jobs, job_transport, processed_source
from balag.errors import BalagError
from balag.project import load
from balag.routing import routing_specs, BUS_STEM_STAGE
from balag.spatial_stream_wave import header
from balag.track_effects import STEM_STAGE

ROOT = Path(__file__).resolve().parents[1]


class ProcessedOutputs(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        shutil.copytree(ROOT / "examples/spatial-processed-output-study", self.source)
        self.job = self.root / "job"
        jobs.create_job(self.source, self.job, bars="2-4", stems=True)
        self.project = load(self.source)

    def publish(self, *, missing_bus=False, wrong_stem=False, lie=False):
        request = jobs._request(self.job)
        frames = request["geometry"]["frames"]
        files = {}
        names = ["mix.wav", "stem-harmony.wav", "stem-kick.wav"] + ([] if missing_bus else ["bus-room.wav"])
        for name in names:
            count = frames - 1 if wrong_stem and name == "stem-harmony.wav" else frames
            path = self.root / name
            path.write_bytes(header(count) + struct.pack("<ff", 0.001, 0.002) * count)
            files[name] = path
        renderer = {"project_hash": self.project.identity, "source_schema_version": 14,
                    "bars": request["selection"]["bars"], "sample_rate": 48000, "frames": frames,
                    "stem_stage": STEM_STAGE, "bus_stem_stage": BUS_STEM_STAGE,
                    "stem_sum_members": ["stems", "bus_stems"], "stem_sum_target": "dry_mix",
                    "stem_sum_to_pre_master_mix_guaranteed": True,
                    "stem_sum_to_mix_guaranteed": lie,
                    "master_effects": self.project.config["master_effects"],
                    "active_buses": ["room"], "routing": routing_specs(self.project)}
        manifest = {"contract": "audition-render-v1", "source_id": self.project.identity,
                    "renderer": renderer, "exported_files": sorted(files)}
        metadata = self.root / "render.json"
        metadata.write_text(json.dumps(manifest))
        files["render.json"] = metadata
        return jobs.publish_stage(self.job, "render", files,
                                  runtime={"fixture": "synthetic-contract-control-no-audio-render"})

    def test_late_window_keeps_full_clock_and_whole_return_ownership(self):
        plan = processed_source.plan(self.job)
        self.assertEqual(plan["clock"]["selected_original_frames"], [96000, 384000])
        self.assertEqual(plan["clock"]["processing_history_frames"], [0, 384000])
        self.assertEqual([r["id"] for r in plan["outputs"]], ["track:harmony", "track:kick", "bus:room"])
        self.assertFalse(plan["pre_master_sum"]["includes_final_master_effects"])
        self.assertFalse(plan["pre_master_sum"]["target_file_exported"])
        self.assertEqual(plan["budget"]["selected_pcm_bytes"], 288000 * 8 * 4)

    def test_public_cli_and_requested_report_bound(self):
        from balag.cli import dispatch, parser
        args = parser().parse_args(["production", "processed-source-plan", str(self.job), "--json"])
        self.assertEqual(dispatch(args), processed_source.plan(self.job))
        with self.assertRaisesRegex(BalagError, "JSON budget"):
            processed_source.plan(self.job, max_bytes=1024)
        self.publish()
        args = parser().parse_args(["production", "processed-source-inspect", str(self.job), "--json"])
        self.assertEqual(dispatch(args), processed_source.inspect(self.job))

    def test_manifest_recovers_exactly_through_existing_job_capsule(self):
        self.publish()
        expected = processed_source.inspect(self.job)
        before = jobs.artifacts(self.job)
        self.assertTrue(processed_source.verify(self.job, expected)["verified"])
        self.assertEqual(before, jobs.artifacts(self.job))
        packet = self.root / "source.tar.gz"
        exported = job_transport.export_job(self.job, packet)
        recovered = self.root / "relocated"
        job_transport.import_job(packet, recovered, expected_job_id=expected["job_id"], expected_sha256=exported["sha256"])
        self.assertEqual(processed_source.inspect(recovered), expected)
        altered = deepcopy(expected)
        altered["clock"]["original_frame_at_file_zero"] = 0
        altered = jobs._seal({k: v for k, v in altered.items() if k != "id"}, "id")
        with self.assertRaisesRegex(BalagError, "differs"):
            processed_source.verify(recovered, altered)
        self.assertFalse({"numpy", "scipy", "soundfile", "supriya", "modal"} & sys.modules.keys())

    def test_missing_whole_bus_is_not_a_complete_partition(self):
        self.publish(missing_bus=True)
        with self.assertRaisesRegex(BalagError, "ownership"):
            processed_source.inspect(self.job)

    def test_valid_receipt_does_not_excuse_wrong_stem_geometry(self):
        self.publish(wrong_stem=True)
        with self.assertRaisesRegex(BalagError, "frame count"):
            processed_source.inspect(self.job)

    def test_nonlinear_master_cannot_be_claimed_to_sum_from_stems(self):
        self.publish(lie=True)
        with self.assertRaisesRegex(BalagError, "stage/window"):
            processed_source.inspect(self.job)

    def test_large_full_inventory_refuses_but_selected_window_fits(self):
        config = self.source / "balag.toml"
        config.write_text(config.read_text().replace("bars = 4", "bars = 256"))
        full, selected = self.root / "full", self.root / "selected"
        jobs.create_job(self.source, full, stems=True)
        jobs.create_job(self.source, selected, stems=True, bars="2-4")
        with self.assertRaisesRegex(BalagError, "512MiB"):
            processed_source.plan(full)
        plan = processed_source.plan(selected)
        self.assertGreater(plan["budget"]["full_clock_pcm_floor_bytes"], jobs.MAX_TOTAL)
        self.assertLess(plan["budget"]["maximum_selected_return_bytes"], jobs.MAX_TOTAL)
        self.assertEqual(plan["clock"]["processing_history_frames"], [0, 24576000])

    def test_valid_empty_source_text_is_not_an_empty_audio_artifact(self):
        arrangement=self.source/"arrangement.toml"
        text=arrangement.read_text()
        for pattern in ('held','pulse'):
            text=text.replace('  { bars = [1, 3], pattern = "'+pattern+'" },','')
        arrangement.write_text(text)
        (self.source/"patterns.toml").write_bytes(b'')
        target=self.root/"empty-patterns-job"
        jobs.create_job(self.source,target,stems=True,bars="2-4")
        value=processed_source.plan(target)
        self.assertEqual(len(value['outputs']),3)
        self.assertGreater(value['budget']['source_input_bytes'],0)
        with self.assertRaisesRegex(BalagError,'nonempty bounded regular'):
            jobs._hash_file(target/'source/patterns.toml')
        from balag.processed_source_transport import export_job,import_job
        packet=self.root/'typed-source.tar.gz'
        exported=export_job(target,packet)
        self.assertEqual(exported['contract'],'processed-source-checkpoint-v1')
        restored=self.root/'typed-restored'
        import_job(packet,restored,expected_job_id=value['job_id'],expected_sha256=exported['sha256'])
        self.assertEqual(processed_source.plan(restored),value)
        self.assertEqual((restored/'source/patterns.toml').read_bytes(),b'')
        with self.assertRaises(BalagError):
            job_transport.import_job(packet,self.root/'wrong-reader',expected_job_id=value['job_id'],expected_sha256=exported['sha256'])
