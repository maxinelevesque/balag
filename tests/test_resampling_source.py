"""Own-material worker authorization and CLI contract stay cheap/no secret API."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from balag.cli import parser
from balag.errors import BalagError
from balag.resampling import resample


class ResamplingSourceTests(unittest.TestCase):
    def test_worker_guard_precedes_source_access_and_dsp(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BALAG_AUDIO_WORKER": "0"}):
            root = Path(directory)
            with self.assertRaisesRegex(BalagError, "worker-only"):
                resample(root / "missing", root, root_frequency_hz=440)
            self.assertEqual(list(root.iterdir()), [])

    def test_invalid_declared_units_fail_before_source_capture(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"BALAG_AUDIO_WORKER": "1"}):
            root = Path(directory)
            for kwargs in ({"sample_rate": 0}, {"sample_rate": 24000.0}, {"root_frequency_hz": 0}):
                options = {"root_frequency_hz": 440, **kwargs}
                with self.assertRaises(BalagError):
                    resample(root / "missing", root, **options)
            self.assertEqual(list(root.iterdir()), [])
        args = parser().parse_args(["sample", "resample", "own-source", "--bars", "1-2", "--solo", "piano", "--root-frequency-hz", "440", "--json"])
        self.assertEqual((args.action,args.source,args.bars,args.solo,args.root_frequency_hz), ("resample","own-source","1-2","piano",440))
