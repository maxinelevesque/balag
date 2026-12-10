"""Pure production/control fixtures: no audio modules, DSP or native loading."""

import copy
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch

from balag import jobs, job_spatial, job_transport, spatial_job_cache as cache
from balag.errors import BalagError
from balag.project import digest, load
from balag.spatial_binaural import identity as binaural_identity
from balag.spatial_media import wave_info, mp3_info
from balag.spatial_sofa import descriptor

ROOT = Path(__file__).resolve().parents[1]


def seal(row, field="id"):
    return {**row, field: digest(row)}


def wave(path, frames=96000, channels=2):
    pcm = bytes(frames * channels * 4)
    fmt = struct.pack("<HHIIHH", 3, channels, 48000, 48000 * channels * 4, channels * 4, 32)
    path.write_bytes(b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt "
                     + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm)


class SpatialJobSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        (self.source / "instruments").mkdir(parents=True)
        (self.source / "balag.toml").write_text("schema_version=1\ntempo=120\nbars=1\nsample_rate=48000\nseed=1\n")
        (self.source / "patterns.toml").write_text('a="C4"\n')
        (self.source / "arrangement.toml").write_text('[[tracks]]\nid="tone"\ninstrument="kick"\nregions=[{bars=[1,1],pattern="a"}]\n')
        shutil.copyfile(ROOT / "examples/techno/instruments/kick.toml", self.source / "instruments/kick.toml")
        self.dataset = self.root / "fake-filter"
        self.dataset.write_bytes(b"pure test filter")
        self.descriptor = {**descriptor(), "bytes": self.dataset.stat().st_size,
                           "sha256": hashlib.sha256(self.dataset.read_bytes()).hexdigest()}
        for target in ("balag.job_spatial.descriptor", "balag.spatial_objects.descriptor"):
            replacement = patch(target, return_value=self.descriptor)
            replacement.start()
            self.addCleanup(replacement.stop)
        environment = patch.dict(os.environ, {"BALAG_SPATIAL_PRODUCTION_PREVIEW": "1"})
        environment.start()
        self.addCleanup(environment.stop)
        self.scene = json.loads((ROOT / "examples/spatial-nrt-study/scene.json").read_text())
        self.scene["duration_seconds"] = 2
        self.scene["receiver"]["dataset_sha256"] = self.descriptor["sha256"]
        self.scene["sources"] = self.scene["sources"][:1]
        self.scene["sources"][0]["signal"].update(source_id=load(self.source).identity, tracks=["tone"])
        self.scene["poses"] = self.scene["poses"][:2]
        self.job = self.root / "job"
        jobs.create_job(self.source, self.job, stems=True, spatial_scene=self.scene, hrtf_dataset=self.dataset)
        self.request = jobs._request(self.job)
        self.wave = self.root / "mix.wav"
        wave(self.wave)
        self.runtime = {"backend": "synthetic-control-fixture"}
        self.source_receipt = jobs.publish_stage(self.job, "render", {"mix.wav": self.wave, "stem-tone.wav": self.wave}, runtime=self.runtime)
        row = {"contract": "sofa-dataset-observation-v1", "dataset": self.descriptor,
               "adapter_sha256": self.request["spatial"]["implementation"]["files_sha256"]["spatial_sofa.py"]}
        self.receiver = seal(row)
        cache.open_cache(self.job, self.request, self.source_receipt["receipt_id"], self.runtime, self.receiver)

    def complete_pose(self, pose_id="forward"):
        paths = cache.new_paths(self.job, self.request, pose_id)
        for role in ("audio", "gain_audio"):
            wave(paths[role])
        pose = next(p for p in self.scene["poses"] if p["id"] == pose_id)
        raw = wave_info(paths["audio"], sample_rate=48000, frames=96000)
        receipt = seal({"contract": "spatial-binaural-render-v1", "scene_id": self.request["spatial"]["scene_id"],
                       "implementation": binaural_identity(), "job": {"job_id": self.request["job_id"],
                       "source_id": self.request["source_id"], "stem_files": {"stem-tone.wav": jobs._hash_file(self.wave)},
                       "render_receipt_id": self.source_receipt["receipt_id"]}, "pose": pose,
                       "filter_metadata": self.receiver, "file_frames": [0, 96000], "pose_id": pose_id,
                       "sample_rate": 48000, "channels": 2, "full_frames": 96000,
                       "pcm_sha256": raw["pcm_sha256"], "file_sha256": raw["sha256"],
                       "fixture": "Synthetic control bytes, not measured/rendered audio."})
        paths["receipt"].write_text(json.dumps(receipt))
        for role, audio, gain in (("analysis", "audio", 0), ("gain_analysis", "gain_audio", 24)):
            paths[role].write_text(json.dumps(seal({"contract": "spatial-job-ear-analysis-v1",
                "spatial_id": self.request["spatial"]["spatial_id"], "pose_id": pose_id,
                "source_wav_sha256": jobs._hash_file(paths[audio])["sha256"], "gain_db": gain,
                "metrics": {"fixture": "No DSP or perceptual claim."}})))
        paths["mp3"].write_bytes((bytes.fromhex("fffbb440") + bytes(572)) * (math.ceil(96000 / 1152) + 1))
        cache.publish(self.job, self.request, pose_id, paths)
        return paths

    def test_optional_request_separates_source_and_scene_identity(self):
        other = copy.deepcopy(self.scene)
        other["poses"][0]["orientation_degrees"]["yaw"] = 30
        result = jobs.create_job(self.source, self.root / "other", stems=True, spatial_scene=other, hrtf_dataset=self.dataset)
        second = jobs._request(self.root / "other")
        self.assertEqual(self.request["schema_version"], 4)
        self.assertEqual(self.request["source_id"], second["source_id"])
        self.assertEqual(self.request["implementation"], second["implementation"])
        self.assertNotEqual(result["job_id"], self.request["job_id"])
        ordinary = self.root / "ordinary"
        jobs.create_job(self.source, ordinary)
        self.assertEqual(jobs._request(ordinary)["schema_version"], 2)
        self.assertNotIn("spatial", jobs._request(ordinary))

    def test_public_scene_opt_in_needs_no_preview_and_still_requires_full_source_history(self):
        with patch.dict(os.environ, {"BALAG_SPATIAL_PRODUCTION_PREVIEW": "0"}):
            jobs.create_job(self.source, self.root / "public-opt-in", stems=True,
                            spatial_scene=self.scene, hrtf_dataset=self.dataset)
        self.assertIn('spatial', jobs._request(self.root / 'public-opt-in'))
        with self.assertRaisesRegex(BalagError, "full stems"):
            jobs.create_job(self.source, self.root / "no-stems", spatial_scene=self.scene, hrtf_dataset=self.dataset)
        self.assertFalse((self.root / "no-stems").exists())

    def test_filter_tampering_is_rejected_before_execution(self):
        (self.job / job_spatial.input_names()[0]).write_bytes(b"wrong filter")
        with self.assertRaisesRegex(BalagError, "filter.*changed"):
            jobs.status(self.job)

    def test_receiver_namespace_refuses_unrelated_generations_and_paths(self):
        for name in ("other/" + "a" * 64 + "/binding.json", "spatial-cache/bad/index.json",
                     "spatial-cache/" + "a" * 64 + "/anything", "spatial-cache/../current.json",
                     "/spatial-cache/current.json", "spatial-cache//current.json"):
            with self.subTest(name=name):
                self.assertFalse(cache.allowed(name))
                self.assertFalse(job_transport._allowed(name))
        self.assertTrue(cache.allowed("spatial-cache/" + "a" * 64 + "/binding.json"))

    def test_completed_pose_capsule_resume_and_omission_are_explicit(self):
        self.complete_pose()
        checkpoint = self.root / "checkpoint.tar.gz"
        transfer = job_transport.export_job(self.job, checkpoint)
        restored = self.root / "restored"
        job_transport.import_job(checkpoint, restored, expected_job_id=self.request["job_id"], expected_sha256=transfer["sha256"])
        self.assertIsNotNone(cache.hit(restored, self.request, "forward"))
        self.assertIsNone(cache.hit(restored, self.request, "left"))
        self.assertEqual(jobs.status(restored)["next_stage"], "analysis")
        omitted = self.root / "omitted"
        omitted.mkdir()
        names = cache.freeze(self.job, self.request, omitted, maximum=1024**2, max_files=4)
        self.assertEqual(len(names), 4)
        index = json.loads(next((omitted / "spatial-cache").glob("*/index.json")).read_text())
        self.assertEqual(index["entries"], {})
        self.assertEqual(index["omitted_poses"], ["forward"])

    def test_partial_corrupt_and_wrong_runtime_never_hit(self):
        pending = cache.new_paths(self.job, self.request, "left")
        wave(pending["audio"])
        self.assertIsNone(cache.hit(self.job, self.request, "left"))
        paths = self.complete_pose()
        paths["audio"].write_bytes(b"damaged original")
        self.assertIsNone(cache.hit(self.job, self.request, "forward"))
        self.assertEqual(paths["audio"].read_bytes(), b"damaged original")
        with self.assertRaisesRegex(BalagError, "runtime changed"):
            cache.open_cache(self.job, self.request, self.source_receipt["receipt_id"], self.runtime,
                             seal({**self.receiver, "library": "different"}))

    def test_imported_cache_inventory_is_closed(self):
        self.complete_pose()
        frozen = self.root / "frozen"
        frozen.mkdir()
        names = cache.freeze(self.job, self.request, frozen, maximum=16 * 1024**2)
        cache.verify_inventory(self.job, self.request, names)
        with self.assertRaisesRegex(BalagError, "inventory"):
            cache.verify_inventory(self.job, self.request, names + ["spatial-cache/" + "a" * 64 + "/binding.json"])

    def test_audition_cannot_publish_without_typed_spatial_derivatives(self):
        metrics = self.root / "analysis.json"
        metrics.write_text("{}")
        jobs.publish_stage(self.job, "analysis", {"analysis.json": metrics}, runtime=self.runtime)
        mp3 = self.root / "listening.mp3"
        mp3.write_bytes(b"synthetic")
        with self.assertRaises((OSError, BalagError)):
            jobs.publish_stage(self.job, "audition", {"listening.mp3": mp3}, runtime=self.runtime)
        self.assertEqual(jobs.status(self.job)["next_stage"], "audition")

    def test_media_geometry_and_codec_are_typed(self):
        mono = self.root / "mono.wav"
        wave(mono, channels=1)
        with self.assertRaisesRegex(BalagError, "geometry"):
            wave_info(mono, sample_rate=48000, frames=96000)
        paths = self.complete_pose()
        self.assertEqual(mp3_info(paths["mp3"], frames=96000)["channels"], 2)
        with self.assertRaisesRegex(BalagError, "frame count"):
            mp3_info(paths["mp3"], frames=True)

    def test_adoption_requires_unchanged_receiver_cache_token(self):
        transfer = self.root / "before.tar.gz"
        receipt = job_transport.export_job(self.job, transfer)
        token = cache.dispatch_identity(self.job)
        self.complete_pose()
        with self.assertRaisesRegex(BalagError, "receiver cache advanced"):
            job_transport.adopt_checkpoint(self.job, transfer, expected_sha256=receipt["sha256"],
                dispatched_receipts={"render": self.source_receipt["receipt_id"]}, dispatched_spatial_cache=token)

    def test_completed_receiver_return_adopts_without_republishing_source(self):
        original = self.root / "input.tar.gz"
        transfer = job_transport.export_job(self.job, original)
        remote = self.root / "remote"
        job_transport.import_job(original, remote, expected_job_id=self.request["job_id"], expected_sha256=transfer["sha256"])
        token = cache.dispatch_identity(self.job)
        parent = self.job
        self.job = remote
        self.complete_pose()
        self.job = parent
        returned = self.root / "returned.tar.gz"
        incoming = job_transport.export_job(remote, returned)
        state = job_transport.adopt_checkpoint(self.job, returned, expected_sha256=incoming["sha256"],
            dispatched_receipts={"render": self.source_receipt["receipt_id"]}, dispatched_spatial_cache=token)
        self.assertEqual(state["verified_stages"]["render"]["receipt_id"], self.source_receipt["receipt_id"])
        self.assertIsNotNone(cache.hit(self.job, self.request, "forward"))
        self.assertIsNone(cache.hit(self.job, self.request, "left"))

    def test_first_render_and_pose_return_adopts_into_a_ready_job(self):
        self.complete_pose()
        returned = self.root / 'first-return.tar.gz'
        incoming = job_transport.export_job(self.job, returned)
        ready = self.root / 'ready-before-first-worker'
        jobs.create_job(self.source, ready, stems=True, spatial_scene=self.scene, hrtf_dataset=self.dataset)
        self.assertEqual(jobs.status(ready)['state'], 'ready')
        self.assertEqual(jobs._request(ready)['job_id'], self.request['job_id'])
        state = job_transport.adopt_checkpoint(ready, returned, expected_sha256=incoming['sha256'],
                                               dispatched_receipts={})
        self.assertEqual(state['verified_stages']['render']['receipt_id'], self.source_receipt['receipt_id'])
        paths = cache.hit(ready, self.request, 'forward')
        self.assertIsNotNone(paths)
        original = cache.hit(self.job, self.request, 'forward')
        self.assertEqual({k: jobs._hash_file(p) for k, p in paths.items()},
                         {k: jobs._hash_file(p) for k, p in original.items()})

    def test_corrupt_cache_is_omitted_without_destroying_evidence(self):
        paths = self.complete_pose()
        paths["mp3"].write_bytes(b"damaged encoding")
        frozen = self.root / "corrupt-freeze"
        frozen.mkdir()
        names = cache.freeze(self.job, self.request, frozen, maximum=16 * 1024**2)
        self.assertEqual(len(names), 4)
        index = json.loads(next((frozen / "spatial-cache").glob("*/index.json")).read_text())
        self.assertEqual(index["omitted_poses"], ["forward"])
        self.assertEqual(paths["mp3"].read_bytes(), b"damaged encoding")


if __name__ == "__main__":
    unittest.main()
