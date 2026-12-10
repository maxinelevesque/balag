"""Small local fixtures only: no ffmpeg, downloads, APIs, or audio rendering."""

import hashlib
import inspect
import json
import struct
import subprocess
import tempfile
import unittest
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

from balag import assets
from balag.errors import BalagError


def write_wav(path, *, rate=8000, marker=1000, channels=1):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(struct.pack("<h", marker) * 32 * channels)


class AssetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="balag-assets-test-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "project"
        self.root.mkdir()
        self.source = self.root / "input.wav"
        write_wav(self.source)
        # Fail closed if any test accidentally tries to execute a real tool.
        runner = patch("balag.assets.subprocess.run", side_effect=AssertionError("Unexpected subprocess"))
        self.run = runner.start()
        self.addCleanup(runner.stop)
        for name in ("require_memory", "limit_threads"):
            guard = patch(f"balag.assets.runtime.{name}")
            setattr(self, name, guard.start())
            self.addCleanup(guard.stop)
        nice = patch("balag.assets.runtime.shutil.which", return_value="/usr/bin/nice")
        nice.start()
        self.addCleanup(nice.stop)

    def blob(self, record):
        return self.root / record["path"]

    def manifest(self, reference=False):
        return self.root / ("refs-cache" if reference else ".balag-cache") / "manifest.json"

    def fake_ffmpeg(self, argv, **kwargs):
        self.assertEqual(argv[:4], ["nice", "-n", "10", "ffmpeg"])
        self.assertFalse(kwargs.get("shell", False))
        write_wav(Path(argv[-1]), rate=48000, marker=2000)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def test_import_is_immutable_content_addressed_and_has_persistent_provenance(self):
        original = self.source.read_bytes()
        record = assets.import_sample(self.root, Path("input.wav"), provenance={"license": "own"})
        self.assertEqual(record["sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(record["path"], f".balag-cache/samples/{record['sha256']}.wav")
        self.assertEqual(record["processing_chain"], [])
        self.assertEqual(record["provenance"]["details"], {"license": "own"})
        self.assertEqual(record["provenance"]["source"], str(self.source.resolve()))
        self.assertEqual(assets.load_asset(self.root, record["id"]), record)
        self.assertEqual(json.loads(self.manifest().read_text())["assets"][record["id"]], record)
        self.assertEqual(self.blob(record).stat().st_mode & 0o222, 0)
        self.assertNotEqual(self.source.stat().st_ino, self.blob(record).stat().st_ino)
        write_wav(self.source, marker=22)
        self.assertEqual(self.blob(record).read_bytes(), original)
        self.source.write_bytes(original)
        another = assets.import_sample(self.root, self.source, provenance={"license": "also own"})
        self.assertEqual(another["path"], record["path"])
        self.assertNotEqual(another["id"], record["id"])
        self.assertEqual(len(json.loads(self.manifest().read_text())["assets"]), 2)
        self.assertIn("*", (self.root / ".balag-cache/.gitignore").read_text())
        self.run.assert_not_called()

    def test_corrupt_immutable_blob_is_detected_and_never_replaced(self):
        record = assets.import_sample(self.root, self.source)
        path = self.blob(record)
        path.chmod(0o644)
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(assets.AssetError, "SHA256"):
            assets.load_asset(self.root, record["id"])
        with self.assertRaisesRegex(assets.AssetError, "corrupt"):
            assets.import_sample(self.root, self.source)
        self.assertEqual(path.read_bytes(), b"corrupt")
        self.assertFalse(list(path.parent.glob(".copy-*")))

    def test_scratch_candidate_and_promotion_preserve_provenance(self):
        candidate = assets.add_candidate(self.root, self.source, provenance={
            "provider": "local-fixture", "prompt": "short hit", "seed": 42,
        })
        self.source.unlink()
        self.assertTrue(candidate["path"].startswith(".balag-cache/candidates/"))
        promoted = assets.promote_candidate(self.root, candidate["id"])
        self.assertEqual(promoted["kind"], "sample")
        self.assertEqual(promoted["sha256"], candidate["sha256"])
        self.assertNotEqual(promoted["path"], candidate["path"])
        self.assertEqual(promoted["provenance"]["candidate_id"], candidate["id"])
        self.assertEqual(promoted["provenance"]["candidate_provenance"], candidate["provenance"])
        self.assertEqual(self.blob(promoted).read_bytes(), self.blob(candidate).read_bytes())
        with self.assertRaisesRegex(assets.AssetError, "Only a scratch"):
            assets.promote_candidate(self.root, promoted["id"])

    def test_local_reference_is_immutable_and_metadata_is_separate(self):
        record = assets.add_reference(self.root, self.source)
        original = self.source.read_bytes()
        write_wav(self.source, marker=22)
        self.assertEqual(record["kind"], "reference")
        self.assertTrue(record["path"].startswith("refs-cache/audio/"))
        self.assertEqual(self.blob(record).read_bytes(), original)
        self.assertEqual(assets.load_asset(self.root, record["id"]), record)
        self.assertEqual(json.loads(self.manifest(True).read_text())["assets"][record["id"]], record)
        self.assertTrue((self.root / "refs-cache/.gitignore").exists())
        self.assertFalse(self.manifest().exists())
        self.run.assert_not_called()

    def test_references_rejected_by_location_symlink_and_copied_content(self):
        reference = assets.add_reference(self.root, self.source)
        alias = self.root / "alias.wav"
        alias.symlink_to(self.blob(reference))
        renamed = self.root / "renamed.dat"
        renamed.write_bytes(self.blob(reference).read_bytes())
        for path in (self.blob(reference), alias, renamed, self.source):
            for operation in (assets.verify_sample_source, assets.import_sample, assets.add_candidate):
                with self.subTest(path=path.name, operation=operation.__name__):
                    with self.assertRaises(assets.ReferenceAudioError):
                        operation(self.root, path)
            with self.assertRaises(assets.ReferenceAudioError):
                assets.process_sample(self.root, path, [{"op": "reverse"}])
        self.run.assert_not_called()

    def test_parent_reference_cache_and_unregistered_files_are_excluded(self):
        references = self.base / "refs-cache"
        references.mkdir()
        original = references / "manual.wav"
        write_wav(original)
        # The project is nested below the reference cache's containing project.
        with self.assertRaises(assets.ReferenceAudioError):
            assets.import_sample(self.root, original)
        with self.assertRaises(assets.ReferenceAudioError):
            assets.verify_sample_source(self.root, self.source)
        write_wav(self.source, marker=44)
        self.assertEqual(assets.verify_sample_source(self.root, self.source),
                         hashlib.sha256(self.source.read_bytes()).hexdigest())

    def test_new_reference_invalidates_existing_samples_and_candidates(self):
        sample = assets.import_sample(self.root, self.source)
        candidate = assets.add_candidate(self.root, self.source)
        assets.add_reference(self.root, self.source)
        with self.assertRaises(assets.ReferenceAudioError):
            assets.load_asset(self.root, sample["id"])
        with self.assertRaises(assets.ReferenceAudioError):
            assets.promote_candidate(self.root, candidate["id"])

    def test_reference_manifest_remembers_hash_if_blob_is_missing(self):
        reference = assets.add_reference(self.root, self.source)
        self.blob(reference).unlink()
        with self.assertRaises(assets.ReferenceAudioError):
            assets.import_sample(self.root, self.source)

    def test_invalid_manifests_fail_closed_and_paths_cannot_escape(self):
        reference = assets.add_reference(self.root, self.source)
        self.manifest(True).write_text("not json")
        with self.assertRaisesRegex(assets.AssetError, "Invalid asset manifest"):
            assets.verify_sample_source(self.root, self.source)
        self.manifest(True).unlink()
        self.blob(reference).unlink()
        record = assets.import_sample(self.root, self.source)
        manifest = json.loads(self.manifest().read_text())
        manifest["assets"][record["id"]]["path"] = str(self.source)
        self.manifest().write_text(json.dumps(manifest))
        with self.assertRaisesRegex(assets.AssetError, "escapes"):
            assets.load_asset(self.root, record["id"])

    def test_processing_is_guarded_single_threaded_mono_and_has_ordered_history(self):
        source = self.root / "input;$(do-not-execute).wav"
        self.source.rename(source)
        imported = assets.import_sample(self.root, source)
        events = []
        self.require_memory.side_effect = lambda: events.append("memory")
        self.limit_threads.side_effect = lambda: events.append("threads")

        def fake(argv, **kwargs):
            self.assertEqual(events, ["memory", "threads"])
            return self.fake_ffmpeg(argv, **kwargs)

        self.run.side_effect = fake
        operations = [
            {"op": "trim", "start": 0.1, "end": 0.3},
            {"op": "reverse"}, {"op": "rate", "factor": 0.5},
            {"op": "pitch", "semitones": 12},
            {"op": "filter", "kind": "lowpass", "hz": 1000},
            {"op": "filter", "kind": "highpass", "hz": 100},
        ]
        processed = assets.process_sample(self.root, self.blob(imported), operations, timeout=3)
        argv = self.run.call_args.args[0]
        self.assertEqual(self.run.call_args.kwargs["timeout"], 3)
        self.assertEqual(argv[argv.index("-i") + 1], str(self.blob(imported)))
        self.assertEqual(argv[argv.index("-ac") + 1], "1")
        self.assertEqual(argv[argv.index("-protocol_whitelist") + 1], "file")
        for index, value in enumerate(argv):
            if value in {"-threads", "-filter_threads", "-filter_complex_threads"}:
                self.assertEqual(argv[index + 1], "1")
        filters = argv[argv.index("-af") + 1]
        self.assertEqual(filters,
                         "aresample=48000,atrim=start=0.1:end=0.3,asetpts=PTS-STARTPTS,"
                         "areverse,asetrate=24000,aresample=48000,asetrate=96000,"
                         "aresample=48000,atempo=0.5,lowpass=f=1000:p=2,highpass=f=100:p=2")
        self.assertEqual(processed["provenance"]["source_sha256"], imported["sha256"])
        self.assertEqual(processed["provenance"]["source_asset_id"], imported["id"])
        self.assertEqual(processed["processing_chain"][0]["operations"], operations)
        self.assertEqual(processed["processing_chain"][0]["output"], {
            "format": "wav", "codec": "pcm_s16le", "sample_rate": 48000, "channels": 1,
        })
        self.assertEqual(assets.load_asset(self.root, processed["id"]), processed)

    def test_processed_candidate_promotion_and_further_processing_keep_full_chain(self):
        self.run.side_effect = self.fake_ffmpeg
        candidate = assets.process_sample(self.root, self.source, [{"op": "reverse"}], candidate=True)
        promoted = assets.promote_candidate(self.root, candidate["id"])
        self.assertEqual(promoted["processing_chain"], candidate["processing_chain"])
        processed = assets.process_sample(self.root, self.blob(promoted), [{"op": "rate", "factor": 2}])
        self.assertEqual(len(processed["processing_chain"]), 2)
        self.assertEqual(processed["processing_chain"][0], promoted["processing_chain"][0])

    def test_unchanged_bytes_keep_latest_history_despite_sorted_manifest_ids(self):
        self.run.side_effect = self.fake_ffmpeg
        # All mock outputs have identical bytes; descending UUIDs force the
        # newest record to sort before the previous record on disk.
        with patch("balag.assets.uuid.uuid4", side_effect=[uuid.UUID(int=n) for n in (9, 8, 7)]):
            first = assets.process_sample(self.root, self.source, [{"op": "reverse"}])
            second = assets.process_sample(self.root, self.blob(first), [{"op": "reverse"}])
            third = assets.process_sample(self.root, self.blob(second), [{"op": "reverse"}])
        self.assertEqual(first["path"], third["path"])
        self.assertEqual(len(third["processing_chain"]), 3)
        self.assertEqual(third["provenance"]["source_asset_id"], second["id"])

    def test_invalid_processing_operations_never_run_tools(self):
        bad = [
            {"op": "custom", "expression": "anything"}, {"op": "reverse", "extra": 1},
            {"op": "rate", "factor": 0}, {"op": "rate", "factor": True},
            {"op": "pitch", "semitones": float("nan")},
            {"op": "pitch", "semitones": 10 ** 500},
            {"op": "trim", "start": 1, "end": 0},
            {"op": "trim", "start": 0}, {"op": "filter", "kind": "arbitrary", "hz": 1},
            {"op": "filter", "kind": "lowpass", "hz": 24000},
            {"op": "filter", "kind": "lowpass", "hz": "100,areverse"},
            {"op": ["reverse"]}, "areverse",
        ]
        for operation in bad:
            with self.subTest(operation=operation):
                with self.assertRaises(assets.AssetError):
                    assets.process_sample(self.root, self.source, [operation])
        with self.assertRaises(assets.AssetError):
            assets.process_sample(self.root, self.source, [], sample_rate=True)
        self.run.assert_not_called()

    def test_low_memory_prevents_ffmpeg_and_cache_registration(self):
        self.require_memory.side_effect = BalagError("Only 100 MiB RAM available")
        with self.assertRaisesRegex(BalagError, "RAM"):
            assets.process_sample(self.root, self.source, [{"op": "reverse"}])
        self.run.assert_not_called()
        self.assertFalse(self.manifest().exists())

    def test_processing_failure_and_timeout_register_nothing(self):
        for result in (subprocess.CompletedProcess([], 1, "", "bad input"),
                       subprocess.TimeoutExpired("ffmpeg", 1)):
            with self.subTest(result=result):
                self.run.side_effect = result if isinstance(result, Exception) else None
                self.run.return_value = result
                with self.assertRaises(BalagError):
                    assets.process_sample(self.root, self.source, [{"op": "reverse"}], timeout=1)
                self.assertFalse(self.manifest().exists())

    def test_empty_processed_wav_is_not_registered(self):
        def fake(argv, **kwargs):
            with wave.open(argv[-1], "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(48000)
            return subprocess.CompletedProcess(argv, 0, "", "")
        self.run.side_effect = fake
        with self.assertRaisesRegex(assets.AssetError, "nonempty"):
            assets.process_sample(self.root, self.source, [{"op": "trim", "end": 1}])
        self.assertFalse(self.manifest().exists())

    def test_references_are_local_files_and_urls_are_refused_without_a_request(self):
        for url in ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://youtu.be/dQw4w9WgXcQ",
                    "https://example.org/audio.wav", "http://youtube.com/watch?v=dQw4w9WgXcQ"):
            with self.subTest(url=url), patch.object(assets.subprocess, "run") as run:
                with self.assertRaisesRegex(assets.AssetError, "local audio files"):
                    assets.add_reference(self.root, url)
                run.assert_not_called()
        self.assertFalse((self.root / "refs-cache").exists())
        self.assertNotIn("yt_dlp", inspect.signature(assets.add_reference).parameters)

    def test_unknown_asset_and_invalid_local_inputs_are_clear_errors(self):
        with self.assertRaisesRegex(assets.AssetError, "Unknown asset"):
            assets.load_asset(self.root, "sample-missing")
        for path in (Path("missing.wav"), self.root):
            with self.assertRaises(assets.AssetError):
                assets.import_sample(self.root, path)
        with self.assertRaises(assets.AssetError):
            assets.import_sample(self.root, self.source, provenance={"not-json": float("nan")})
        self.assertFalse(self.manifest().exists())

    def test_generation_default_is_explicitly_unsupported_and_never_calls_any_api(self):
        provider = assets.UnsupportedSampleGenerationProvider()
        with self.assertRaisesRegex(assets.UnsupportedProviderError, "not configured"):
            provider.generate("short hit", duration_seconds=1, count=2, seed=0, output_dir=self.root)
        self.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
