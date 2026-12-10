"""CBI16 byte layout, full-song bounds and remote guard; no local audio stack."""

import io
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from scripts import master_programme_atmos_source as source


class AtmosSourceTests(unittest.TestCase):
    def test_map_preserves_signed_pcm24_and_all_four_silent_slots(self):
        # Independent expected bytes, including int24 limits and sign extension.
        frames = [list(range(-6, 6)), [-8388608, 8388607, -1, 0, 1, 17, -17, 12345, -12345, 99, -99, 3]]
        raw = b"".join(struct.pack("<12i", *frame) for frame in frames)
        actual = source.map_pcm32(raw)
        self.assertEqual(len(actual), len(frames) * 48)
        expected_order = [0, 1, 2, 3, 4, 5, 6, 7, None, None, 8, 9, None, None, 10, 11]
        for frame_index, frame in enumerate(frames):
            for channel, original in enumerate(expected_order):
                offset = frame_index * 48 + channel * 3
                expected = b"\0\0\0" if original is None else frame[original].to_bytes(3, "little", signed=True)
                self.assertEqual(actual[offset:offset + 3], expected)
        for invalid in (b"x", b"x" * 49, "not bytes"):
            with self.assertRaises(ValueError):
                source.map_pcm32(invalid)

    def test_wave_header_declares_complete_multichannel_pcm_and_full_demo_fits(self):
        header = source.wave_header(2)
        with wave.open(io.BytesIO(header + b"\0" * 96)) as audio:
            self.assertEqual(audio.getparams()[:4], (16, 3, 48000, 2))
        # Real prepared selections all exceed the old768MiBupload bound, while
        # fitting this render-host scratch format; no giant allocation needed.
        for frames in (20160000, 17510400, 19067586):
            self.assertEqual(struct.unpack_from("<I", source.wave_header(frames), 40)[0], frames * 48)
            self.assertGreater(44 + frames * 48, 768 * 1024**2)
        for invalid in (0, -1, True, source.MAX_OUTPUT_BYTES // 48 + 1):
            with self.assertRaises(ValueError):
                source.wave_header(invalid)

    def test_conversion_guard_precedes_paths_numerical_imports_and_output(self):
        from balag.errors import BalagError
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            destination = Path(directory) / "must-not-exist"
            with self.assertRaisesRegex(BalagError, "remote-worker-only"):
                source.convert("missing", destination, expected_programme_id="a" * 64)
            self.assertFalse(destination.exists())
        code = ("import scripts.master_programme_atmos_source,sys; "
                "assert not {'numpy','scipy','soundfile','supriya','modal'} & sys.modules.keys()")
        subprocess.run([sys.executable, "-c", code], check=True, timeout=15)

    def test_stereo_audition_guard_precedes_paths_and_numerical_imports(self):
        from balag.errors import BalagError
        from scripts.honey_immersive_consumer import stereo_audition
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            destination = Path(directory)/'must-not-exist.mp3'
            with self.assertRaisesRegex(BalagError, 'remote-worker-only'):
                stereo_audition('missing',destination,frames=48000)
            self.assertFalse(destination.exists())
        code = ('import scripts.honey_immersive_consumer,sys; '
                'assert not {"numpy","scipy","soundfile","supriya","modal"} & sys.modules.keys()')
        subprocess.run([sys.executable,'-c',code],check=True,timeout=15)
