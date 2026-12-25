"""Closed immutable export boundary; no audio libraries or processing."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

from balag import (
    master_programme as programme,
    spatial_master as core,
    spatial_master_stage as stage,
)
from balag.errors import BalagError
from balag.project import digest


class ProgrammeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "chunks").mkdir()
        profile = core.immersive_profile()
        binding = {
            "source_id": "a" * 64,
            "scene_id": "b" * 64,
            "pose_id": "forward",
            "layout_id": core.layout(profile)["id"],
        }
        chunks = []
        for i in range(2):
            pcm = (
                stage.speaker_header(4, profile)
                + struct.pack(
                    "<12f", *[0.01, 0.02, 0.01, 0, 0.01, 0.02, 0.01, 0.02, 0.01, 0.01, 0.01, 0.01]
                )
                * 4
            )
            file = f"chunks/{i:04d}.wav"
            (self.root / file).write_bytes(pcm)
            plan = stage.seal(
                {
                    "contract": stage.PLAN,
                    "profile": profile,
                    "profile_id": digest(profile),
                    "output_original_frames": [i * 4, (i + 1) * 4],
                    "source_binding": binding,
                    "source_chain_id": "c" * 64,
                    "field_export_id": "8" * 64,
                    "implementation": {"fixture": "typed saved-master commitment"},
                    "state_in_id": str(i) * 64,
                    "predecessor_id": None if not i else chunks[-1]["receipt"]["id"],
                }
            )
            receipt = stage.seal(
                {
                    "contract": stage.CONTRACT,
                    "plan_id": plan["id"],
                    "profile_id": digest(profile),
                    "output_original_frames": plan["output_original_frames"],
                    "source_binding": binding,
                    "source_chain_id": "c" * 64,
                    "implementation": plan["implementation"],
                    "state_in_id": str(i) * 64,
                    "state_out_id": str(i + 1) * 64,
                    "files": {
                        "speakers.wav": {
                            "bytes": len(pcm),
                            "sha256": hashlib.sha256(pcm).hexdigest(),
                        },
                        "prefix.f32": {"bytes": 0, "sha256": "d" * 64},
                        "tail.f32": {"bytes": 0, "sha256": "d" * 64},
                    },
                }
            )
            chunks.append({"file": file, "receipt": receipt, "plan": plan})
        self.value = stage.seal(
            {
                "contract": programme.CONTRACT,
                "source_id": "a" * 64,
                "scene_id": "b" * 64,
                "session_id": "e" * 64,
                "intent_id": "f" * 64,
                "selection": [2, 8],
                "sample_rate": 48000,
                "profile": profile,
                "channels": core.channels(profile),
                "chunks": chunks,
            }
        )
        self.write(self.value)

    def write(self, value):
        (self.root / "programme.json").write_text(json.dumps(value))

    def reseal(self, value):
        for index, row in enumerate(value["chunks"]):
            if index:
                row["plan"]["predecessor_id"] = value["chunks"][index - 1]["receipt"]["id"]
            row["plan"] = stage.seal({k: v for k, v in row["plan"].items() if k != "id"})
            row["receipt"]["plan_id"] = row["plan"]["id"]
            row["receipt"] = stage.seal({k: v for k, v in row["receipt"].items() if k != "id"})
        value = stage.seal({k: v for k, v in value.items() if k != "id"})
        self.write(value)
        return value["id"]

    def test_atmos_cli_plans_from_anchored_metadata_without_pcm_or_provider(self):
        from balag import cli
        self.value["selection"] = [0, 8]
        key = self.reseal(self.value)
        for chunk in (self.root / "chunks").iterdir():
            chunk.unlink()
        output = self.root / "request.json"
        args = cli.parser().parse_args([
            "production", "atmos-request", "--manifest", str(self.root / "programme.json"),
            "--programme-id", key, "--bucket", "balag-atmos-000000000000-us-east-2",
            "--output", str(output), "--json"])
        args.programme_id = "0"*64
        with self.assertRaises(BalagError):
            cli.dispatch(args)
        self.assertFalse(output.exists())
        args.programme_id = key
        result = cli.dispatch(args)
        self.assertEqual(result["expected"]["selection"], [0, 8])
        spec = json.loads(output.read_text())
        self.assertEqual(spec["programme_id"], key)
        alternate = self.root / "alternate.json"
        result = cli.dispatch(cli.parser().parse_args([
            "atmos", "plan", "--manifest", str(self.root / "programme.json"),
            "--programme-id", key, "--bucket", spec["bucket"], "--output", str(alternate)]))
        self.assertEqual(spec, json.loads(alternate.read_text()))
        self.assertEqual(result["request_id"], spec["id"])

    def test_standalone_pcm_read_needs_no_original_session(self):
        self.assertEqual(programme.read(self.root, expected_id=self.value["id"]), self.value)
        self.assertEqual(programme.inspect(self.root, expected_id=self.value["id"])["chunks"], 2)
        self.assertFalse((self.root / "sources").exists())
        self.assertFalse((self.root / "intent").exists())

    def test_external_anchor_refuses_self_resealed_foreign_programme(self):
        value = deepcopy(self.value)
        value["source_id"] = "9" * 64
        self.reseal(value)
        with self.assertRaises(BalagError):
            programme.read(self.root, expected_id=self.value["id"])

    def test_reordered_gapped_or_foreign_state_chain_refused(self):
        for mode in ("order", "gap", "state", "source", "path", "layout", "selection"):
            with self.subTest(mode=mode):
                value = deepcopy(self.value)
                if mode == "order":
                    value["chunks"].reverse()
                if mode == "gap":
                    value["chunks"][1]["plan"]["output_original_frames"] = [5, 9]
                if mode == "state":
                    value["chunks"][1]["receipt"]["state_in_id"] = "9" * 64
                if mode == "source":
                    value["chunks"][1]["plan"]["source_binding"]["source_id"] = "9" * 64
                if mode == "path":
                    value["chunks"][0]["file"] = "../elsewhere.wav"
                if mode == "layout":
                    value["channels"].reverse()
                if mode == "selection":
                    value["selection"] = [2, 9]
                expected = self.reseal(value)
                with self.assertRaises(BalagError):
                    programme.read(self.root, expected_id=expected)

    def test_changed_missing_unknown_or_linked_content_refused(self):
        audio = self.root / "chunks/0000.wav"
        original = audio.read_bytes()
        for mode in ("corrupt", "missing", "extra", "symlink", "hardlink"):
            with self.subTest(mode=mode):
                if mode == "corrupt":
                    audio.write_bytes(original[:-1] + b"x")
                if mode == "missing":
                    audio.unlink()
                if mode == "extra":
                    (self.root / "extra").write_text("unregistered")
                if mode in ("symlink", "hardlink"):
                    saved = self.root / "external.wav"
                    audio.rename(saved)
                    if mode == "symlink":
                        audio.symlink_to(saved)
                    else:
                        os.link(saved, audio)
                with self.assertRaises(BalagError):
                    programme.read(self.root, expected_id=self.value["id"])
                if audio.exists() or audio.is_symlink():
                    audio.unlink()
                for name in ("external.wav", "extra"):
                    (self.root / name).unlink(missing_ok=True)
                audio.write_bytes(original)

    def test_matching_hash_with_wrong_pcm_header_is_refused(self):
        audio = self.root / "chunks/0000.wav"
        data = bytearray(audio.read_bytes())
        data[0] = 0
        audio.write_bytes(data)
        value = deepcopy(self.value)
        value["chunks"][0]["receipt"]["files"]["speakers.wav"]["sha256"] = hashlib.sha256(
            data
        ).hexdigest()
        expected = self.reseal(value)
        with self.assertRaises(BalagError):
            programme.read(self.root, expected_id=expected)

    def test_public_cli_has_explicit_external_id(self):
        from balag.cli import parser

        args = parser().parse_args(
            [
                "production",
                "master-programme-inspect",
                str(self.root),
                "--programme-id",
                self.value["id"],
                "--json",
            ]
        )
        self.assertEqual(args.programme_id, self.value["id"])


class ExportHandleTests(unittest.TestCase):
    setUp = ProgrammeTests.setUp
    write = ProgrammeTests.write

    def interrupted_export(self):
        from unittest.mock import patch
        from balag import production_programme_remote as remote, jobs

        def package(root, *args):
            (root / "engine.tar.gz").write_bytes(b"owned-engine-fixture")
            return jobs._hash_file(root / "engine.tar.gz")

        root = self.root / "export-handle"
        with patch.object(remote.controller, "_committed", return_value="1" * 40), \
                patch.object(remote, "_package", side_effect=package):
            status = remote.create(None, root, expected_programme_id=self.value["id"])
        _, handle = remote._read(root, status["handle_id"])
        attempt = stage.seal({"contract": "master-export-attempt-v1", "handle_id": handle["id"],
            "index": 1, "state": "uncertain", "dispatch_started_at": "owned-control",
            "finished_at": "owned-control"})
        remote._save(root, "attempt-001.json", attempt)
        remote._save(root, "attempt-001-provider.json", stage.seal({"handle_id": handle["id"],
            "attempt_index": 1, "app_id": "ap-" + "a" * 22}))
        return root, handle

    def closed_export(self, root, handle, *, foreign=False):
        from scripts.qualification_transport import pack

        output = self.root / "closed-export"
        output.mkdir()
        value = {"contract": "master-programme-export-result-v1",
            "programme_id": "9" * 64 if foreign else handle["programme_id"],
            "source_commit": handle["source_commit"], "source_restore": "not_started",
            "master_processing": "not_started", "review": {"fixture": "no audio"}}
        (output / "attempt.json").write_text(json.dumps(value))
        (output / "control.txt").write_text("metadata-only interruption control")
        pack(output, root / "attempt-001-return.tar.gz", handle["source_commit"])
        return value

    def test_received_export_recovers_before_provider_observation_or_redispatch(self):
        from unittest.mock import patch
        from balag import production_programme_remote as remote, jobs

        root, handle = self.interrupted_export()
        value = self.closed_export(root, handle)
        with patch.object(remote.controller, "_observe", side_effect=AssertionError("No dispatch needed")), \
                patch.object(remote.controller, "_launch", side_effect=AssertionError("No new export")):
            status = remote.run(root, expected_id=handle["id"])
            self.assertTrue(status["complete"])
            self.assertEqual(status["attempts"], 1)
            self.assertEqual(status["last_attempt"]["result_digest"], jobs.digest(value))
            self.assertEqual(remote.run(root, expected_id=handle["id"]), status)
        metadata = root / "attempt-001-result.json"
        value["review"] = {"unexpected": "different self-consistent metadata"}
        metadata.write_text(json.dumps(value))
        with self.assertRaisesRegex(BalagError, "metadata changed"):
            remote.inspect(root, expected_id=handle["id"])

    def test_foreign_received_export_refuses_without_replacing_or_redispatching(self):
        from unittest.mock import patch
        from balag import production_programme_remote as remote

        root, handle = self.interrupted_export()
        self.closed_export(root, handle, foreign=True)
        with patch.object(remote.controller, "_launch", side_effect=AssertionError("No new export")), \
                self.assertRaisesRegex(BalagError, "differs"):
            remote.run(root, expected_id=handle["id"])
        self.assertFalse((root / "attempt-002.json").exists())

    def test_missing_export_return_never_replaces_live_or_unknown_provider(self):
        from unittest.mock import patch
        from balag import production_programme_remote as remote

        root, handle = self.interrupted_export()
        for state in ("ephemeral", "unknown"):
            with patch.object(remote.controller, "_observe", return_value={"state": state}), \
                    patch.object(remote.controller, "_launch", side_effect=AssertionError("No replacement")), \
                    self.assertRaisesRegex(BalagError, "live or unknown"):
                remote.run(root, expected_id=handle["id"])
        self.assertFalse((root / "attempt-002.json").exists())

    def test_cache_publication_survives_new_reader_and_refuses_corruption(self):
        from scripts.master_programme_export_child import cached_programme

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "cache"
            target, hit = cached_programme(cache, self.value["id"], self.root)
            self.assertFalse(hit)
            # The second request has no input/session/restore dependency.
            self.assertEqual(cached_programme(cache, self.value["id"]), (target, True))
            with self.assertRaisesRegex(BalagError, "absent"):
                cached_programme(cache, "9" * 64)
            (target / "chunks/0000.wav").write_bytes(b"corrupt")
            with self.assertRaises(BalagError):
                cached_programme(cache, self.value["id"], self.root)
            self.assertEqual(len(list(cache.glob("*.ready.json"))), 1)

    def test_unpublished_cache_directory_is_never_a_hit(self):
        from scripts.master_programme_export_child import cached_programme

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            (cache / (self.value["id"] + "-" + "0" * 32)).mkdir()
            with self.assertRaisesRegex(BalagError, "absent"):
                cached_programme(cache, self.value["id"])

    def test_bound_handle_creation_and_cached_only_request(self):
        from unittest.mock import patch
        from balag import production_programme_remote as remote, jobs

        def package(root, commit, qualification):
            (root / "engine.tar.gz").write_bytes(b"owned captured engine")
            return jobs._hash_file(root / "engine.tar.gz")

        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(remote.controller, "_committed", return_value="1" * 40),
            patch.object(remote, "_package", side_effect=package),
        ):
            out = Path(temp) / "handle"
            result = remote.create(self.root, out, expected_programme_id=self.value["id"])
            self.assertFalse(result["complete"])
            self.assertEqual(result["attempts"], 0)
            value = json.loads((out / "remote.json").read_text())
            self.assertIsNotNone(value["programme_path"])
            cached = Path(temp) / "cached"
            remote.create(None, cached, expected_programme_id=self.value["id"])
            self.assertIsNone(json.loads((cached / "remote.json").read_text())["programme_path"])
            with self.assertRaises(BalagError):
                remote.inspect(out, expected_id="9" * 64)
            live = stage.seal(
                {
                    "contract": "master-export-attempt-v1",
                    "handle_id": value["id"],
                    "index": 1,
                    "state": "running",
                    "controller": remote.controller._pid(),
                    "child": None,
                    "started_at": "2026-12-07T00:00:00+00:00",
                }
            )
            (out / "attempt-001.json").write_text(json.dumps(live))
            with patch.object(remote.controller, "_launch") as launch:
                with self.assertRaisesRegex(BalagError, "live"):
                    remote.run(out, expected_id=value["id"])
                launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
