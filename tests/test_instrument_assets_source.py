"""Sample consumers share cache/provenance/portable binding before new DSP bodies."""

import json
from pathlib import Path
import struct
import tempfile
import unittest
import wave

from balag.assets import ReferenceAudioError, add_reference, import_sample
from balag.errors import BalagError
from balag.job_assets import snapshot, verify
from balag.project import load
from balag.render import _raw_tracks

ROOT = Path(__file__).resolve().parents[1]


class InstrumentAssetSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "owned.wav"
        with wave.open(str(self.source), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            stream.writeframes(struct.pack("<h", 1234) * 32)
        self.record = import_sample(
            self.root, self.source, provenance={"note": "private source fixture"}
        )
        self.project = load(ROOT / "examples/operator-controls-study")
        self.project.root = self.root
        # Exercise the asset-consumer boundary independently of the upcoming
        # physical source validator. No claim of sourcev11 or DSP execution.
        self.project.instruments["operators"]["excitation"] = {
            "kind": "sample",
            "sample": self.record["id"],
        }

    def test_new_consumer_checks_reference_policy_even_before_a_raw_cache_hit(self):
        class Backend:
            calls = 0

            def render_track(inner, project, track_id, output):
                inner.calls += 1
                output.write_bytes(b"opaque synthetic cache fixture; not audio")

        cache = self.root / "cache"
        cache.mkdir()
        backend = Backend()
        first = _raw_tracks(self.project, ["tone"], cache, backend, {"test": "no-dsp"}, False)
        second = _raw_tracks(self.project, ["tone"], cache, backend, {"test": "no-dsp"}, False)
        self.assertEqual(first, second)
        self.assertEqual(backend.calls, 1)
        add_reference(self.root, self.source)
        with self.assertRaises(ReferenceAudioError):
            _raw_tracks(self.project, ["tone"], cache, backend, {"test": "no-dsp"}, False)
        self.assertEqual(backend.calls, 1)

    def test_new_consumer_snapshot_binds_bytes_and_sanitizes_private_provenance(self):
        target = self.root / "portable"
        (target / "source").mkdir(parents=True)
        inventory = snapshot(self.project, target)
        self.assertEqual(len(inventory), 2)
        verify(target, self.project, inventory)
        portable = target / "source/.balag-cache/manifest.json"
        self.assertNotIn("private source fixture", portable.read_text())
        record = json.loads(portable.read_text())["assets"][self.record["id"]]
        self.assertEqual(record["sha256"], self.record["sha256"])
        blob = target / "source" / record["path"]
        blob.write_bytes(b"changed")
        with self.assertRaisesRegex(BalagError, "sample bytes"):
            verify(target, self.project, inventory)
