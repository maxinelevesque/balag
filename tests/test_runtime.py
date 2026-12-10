import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from balag.runtime import audio_job


class RuntimeTests(unittest.TestCase):
    def test_cross_process_audio_lock_is_reentrant_and_released(self):
        code = (
            "from balag.runtime import audio_job\n"
            "from balag.errors import BalagError\n"
            "try:\n"
            ' with audio_job(): print("acquired")\n'
            'except BalagError: print("busy")\n'
        )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CACHE_HOME": tmp}):
            with audio_job():
                with audio_job():
                    child = subprocess.run(
                        [sys.executable, "-c", code],
                        text=True,
                        capture_output=True,
                        check=True,
                        timeout=10,
                    )
                    self.assertEqual(child.stdout.strip(), "busy")
            child = subprocess.run(
                [sys.executable, "-c", code], text=True, capture_output=True, check=True, timeout=10
            )
            self.assertEqual(child.stdout.strip(), "acquired")
