"""Owned source-window/history admission; no rendered or synthetic audio files."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from balag import jobs, spatial_processed_sequence as sequence
from balag.cli import parser, dispatch
from balag.errors import BalagError
from balag.project import load

ROOT = Path(__file__).resolve().parents[1]


class ProcessedSequenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        shutil.copytree(ROOT / "examples/spatial-processed-output-study", self.source)
        self.project = load(self.source)
        self.scene = json.loads((ROOT / "experiments/spatial-processed-routing-v1/scene.json").read_text())
        self.scene.update(schema_version=8, duration_seconds=8, control_quantum_frames=1024)
        for source in self.scene["sources"]:
            source["signal"]["source_id"] = self.project.identity
        self.first, self.last = self.make_job("first", "1-3"), self.make_job("last", "2-4")

    def make_job(self, name, bars, **kwargs):
        path = self.root / name
        jobs.create_job(self.source, path, bars=bars, stems=True, **kwargs)
        return path

    def plan(self, paths=None, **kwargs):
        return sequence.plan(paths or [self.first, self.last], self.scene,
                             checkpoint_frames=96000, **kwargs)

    def test_late_audition_plans_entire_contiguous_master_history(self):
        result = self.plan(bars="3-4")
        self.assertEqual(result["audition_original_frames"], [192000, 384000])
        self.assertEqual(result["processing_original_frames"], [0, 384000])
        self.assertEqual(result["execution"], "plan_only")
        self.assertEqual(len(result["chunks"]), 4)
        for index, row in enumerate(result["chunks"]):
            self.assertEqual(row["master_predecessor_index"], None if not index else index-1)
            self.assertEqual(row["profile"]["output_frames"], [index*96000, (index+1)*96000])
            start, end = row["clock"]["source_read_file_frames"]
            self.assertGreaterEqual(start, 0)
            self.assertGreater(end, start)
        self.assertIsNone(result["chunks"][0]["audition_original_frames"])
        self.assertEqual(result["chunks"][2]["audition_original_frames"], [192000, 288000])
        self.assertEqual(self.plan([self.last, self.first], bars="3-4"), result)
        shorter = self.plan(bars="3-3")
        self.assertEqual(shorter["chunks"], result["chunks"][:3])
        self.assertTrue(all(r["maximum_bytes"] <= sequence.BATCH_BYTES for r in result["batches"]))
        self.assertEqual(jobs.status(self.first)["state"], "ready")

    def test_missing_prefix_or_abutting_support_and_foreign_gain_refuse(self):
        with self.assertRaisesRegex(BalagError, "No single retained source window"):
            self.plan([self.last], bars="3-4")
        early = self.make_job("abutting-first", "1-2")
        late = self.make_job("abutting-last", "3-4")
        with self.assertRaisesRegex(BalagError, "overlapping"):
            self.plan([early, late])
        foreign = self.make_job("foreign", "2-4", gain_backend="ffmpeg")
        with self.assertRaisesRegex(BalagError, "gain policy"):
            self.plan([self.first, foreign])

    def test_immersive_intent_has_contiguous_masters_without_six_channel_receiver(self):
        from balag.spatial_master import immersive_profile
        from balag.spatial_processed_session import _specs
        result = self.plan(bars="3-4", master_profile=immersive_profile())
        self.assertEqual(result["contract"],sequence.IMMERSIVE_CONTRACT)
        self.assertEqual(sequence.stages(result),("field","master"))
        self.assertEqual(result["processing_original_frames"],[0,384000])
        self.assertTrue(all(kind != "receiver" for _,kind,_ in _specs(result)))
        self.assertEqual(sum(kind == "master" for _,kind,_ in _specs(result)),4)
        self.assertLessEqual(result["budget"]["consumer_maximum_bytes"],sequence.BATCH_BYTES)
        output = self.root / "immersive-intent"
        saved = sequence.save(result,output)
        self.assertEqual(sequence.inspect(output,expected_id=result["id"]),saved)
        wrong = deepcopy(result)
        wrong["contract"] = sequence.CONTRACT
        wrong["id"] = jobs.digest({k:v for k,v in wrong.items() if k != "id"})
        with self.assertRaises(BalagError):
            sequence.summary(wrong)

    def test_streamed_surround_consumer_preserves_master_chunks_and_existing_caps(self):
        from balag.spatial_master import immersive_profile
        normal = self.plan(bars='3-4',master_profile=immersive_profile())
        streamed = self.plan(bars='3-4',master_profile=immersive_profile(),
                             consumer_profile=sequence.SURROUND_CONSUMER)
        self.assertEqual(streamed['contract'],sequence.SURROUND_CONTRACT)
        self.assertEqual(streamed['chunks'],normal['chunks'])
        self.assertEqual(sequence.stages(streamed),('field','master'))
        self.assertNotIn('consumer_profile',normal)
        self.assertEqual(streamed['budget']['consumer_maximum_bytes'],
                         sequence.consumer_bytes(192000,immersive=True,surround_only=True))
        # Full104-bar PCM fits through one six-channel consumer; the old
        # immersive export still exceeds the unchanged512MiB cap.
        self.assertGreater(sequence.consumer_bytes(13022609,immersive=True),sequence.BATCH_BYTES)
        self.assertLess(sequence.consumer_bytes(13022609,immersive=True,surround_only=True),sequence.BATCH_BYTES)
        output = self.root/'surround-stream-intent'
        self.assertEqual(sequence.save(streamed,output),sequence.inspect(output,expected_id=streamed['id']))
        scene,profile = self.root/'stream-scene.json',self.root/'stream-master.json'
        scene.write_text(json.dumps(self.scene))
        profile.write_text(json.dumps(immersive_profile()))
        args = ['production','processed-sequence-plan','--source-job',str(self.first),
                '--source-job',str(self.last),'--scene',str(scene),'--bars','3-4',
                '--checkpoint-frames','96000','--master-profile',str(profile),
                '--consumer-profile',sequence.SURROUND_CONSUMER,'--json']
        self.assertEqual(dispatch(parser().parse_args(args)),streamed)
        for profile in (sequence.SURROUND_CONSUMER,'unknown'):
            with self.assertRaisesRegex(BalagError,'Streamed601consumer'):
                self.plan(consumer_profile=profile)
        wrong = deepcopy(streamed)
        wrong["consumer_profile"] = 'unknown'
        wrong["id"] = jobs.digest({k:v for k,v in wrong.items() if k != "id"})
        with self.assertRaises(BalagError):
            sequence.summary(wrong)

    def test_duplicate_ownership_report_bounds_and_legacy_scene_refuse(self):
        with self.assertRaisesRegex(BalagError, "unique"):
            self.plan([self.first, self.first])
        with self.assertRaisesRegex(BalagError, "metadata budget"):
            self.plan(max_bytes=1024)
        scene = deepcopy(self.scene)
        scene["sources"][1]["signal"]["members"] = scene["sources"][0]["signal"]["members"]
        with self.assertRaises(BalagError):
            sequence.plan([self.first, self.last], scene)
        scene = deepcopy(self.scene)
        scene["schema_version"] = 7
        with self.assertRaisesRegex(BalagError, "scene8"):
            sequence.plan([self.first, self.last], scene)

    def test_public_cli_and_fresh_import_remain_source_only(self):
        scene = self.root / "scene.json"
        scene.write_text(json.dumps(self.scene))
        value = dispatch(parser().parse_args([
            "production", "processed-sequence-plan", "--source-job", str(self.first),
            "--source-job", str(self.last), "--scene", str(scene), "--bars", "3-4",
            "--checkpoint-frames", "96000", "--json",
        ]))
        self.assertEqual(value, self.plan(bars="3-4"))
        output = self.root / "cli-intent"
        compact = dispatch(parser().parse_args([
            "production", "processed-sequence-plan", "--source-job", str(self.first),
            "--source-job", str(self.last), "--scene", str(scene), "--bars", "3-4",
            "--checkpoint-frames", "96000", "--output", str(output), "--json",
        ]))
        self.assertEqual(compact, sequence.inspect(output, expected_id=value["id"]))
        code = (
            "import sys; from balag.spatial_processed_sequence import plan; "
            "assert not {'numpy','scipy','soundfile','supriya','modal'} & sys.modules.keys()"
        )
        subprocess.check_call([sys.executable, "-c", code], cwd=ROOT)

    def test_compact_retention_relocation_and_noop_without_geometry_or_source(self):
        from unittest.mock import patch

        value = self.plan(bars="3-4")
        folder = self.root / "intent"
        compact = sequence.save(value, folder)
        self.assertLess(len(json.dumps(compact)), 12000)
        before = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir()}
        with patch.object(sequence, "plan", side_effect=AssertionError("No new planning")), \
                patch.object(sequence, "_bind", side_effect=AssertionError("No geometry")), \
                patch.object(jobs, "_request", side_effect=AssertionError("No source reads")):
            self.assertEqual(sequence.save(value, folder), compact)
            self.assertEqual(sequence.inspect(folder, expected_id=value["id"]), compact)
            self.assertEqual(dispatch(parser().parse_args([
                "production", "processed-sequence-inspect", str(folder),
                "--intent-id", value["id"], "--json",
            ])), compact)
        self.assertEqual(before, {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir()})
        moved = self.root / "relocated"
        shutil.copytree(folder, moved)
        self.assertEqual(sequence.inspect(moved), compact)
        with self.assertRaisesRegex(BalagError, "expected intent ID"):
            sequence.inspect(moved, expected_id="0"*64)
        (moved / "summary.json").write_text("{}")
        with self.assertRaisesRegex(BalagError, "summary differs"):
            sequence.inspect(moved)


if __name__ == "__main__":
    unittest.main()
