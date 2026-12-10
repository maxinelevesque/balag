"""Offline checks of channel identity and the paid-job admission boundary."""

import json
from pathlib import Path
import tempfile
import unittest

from scripts.aws_atmos_pilot import MAP, remap, request, reserve


class AtmosPilotControls(unittest.TestCase):
    def test_distinct_signed_samples_keep_their_channel_and_frame(self):
        samples = [(i * 76319 - 4000000).to_bytes(3, "little", signed=True)
                   for i in range(36)]
        result = remap(b"".join(samples))
        for frame in range(3):
            for target, source in enumerate(MAP):
                actual = result[(frame*16+target)*3:(frame*16+target+1)*3]
                self.assertEqual(actual, bytes(3) if source is None else samples[frame*12+source])
        with self.assertRaises(ValueError):
            remap(b"partial")

    def test_duplicate_submission_and_exhausted_cap_refuse(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder) / "budget.json"
            reserve(p, "first")
            with self.assertRaises(ValueError):
                reserve(p, "first")
            for n in range(19):
                reserve(p, str(n))
            with self.assertRaises(ValueError):
                reserve(p, "over-cap")
            data = json.loads(p.read_text())
            self.assertEqual(sum(r["us_cents"] for r in data["reservations"].values()), 1000)

    def test_job_is_single_short_immersive_output_without_other_services(self):
        job, bucket = request("000000000000")
        settings = job["Settings"]
        self.assertIn("us-east-2", bucket)
        self.assertEqual(len(settings["Inputs"]), 1)
        source = settings["Inputs"][0]
        self.assertEqual(source["InputClippings"][0]["EndTimecode"], "00:00:07:23")
        # A sixteen-channel WAV has one audio track, not sixteen container tracks.
        self.assertEqual(source["AudioSelectors"]["Immersive"]["Tracks"], [1])
        outputs = settings["OutputGroups"][0]["Outputs"]
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["AudioDescriptions"][0]["CodecSettings"]["Codec"], "EAC3_ATMOS")
        self.assertNotIn("Tags", job)
        self.assertNotIn("JobTemplate", job)
        self.assertEqual(job["ClientRequestToken"], request("000000000000")[0]["ClientRequestToken"])
