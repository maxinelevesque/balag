"""Long-form bounds and pre-read RAM enforcement without numerical imports."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from balag.analysis import (LONGFORM_MEMORY_FRAMES, LONGFORM_MINIMUM_MB,
                            MAX_AUDIO_FRAMES, _read_audio)
from balag.errors import BalagError


class LongformSourceTests(unittest.TestCase):
    def handle(self, frames):
        class File:
            channels, samplerate = 2, 48000
            read_called = False
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, **kwargs):
                self.read_called = True
                raise AssertionError('This test must reject before allocating audio.')
        file = File()
        file.frames = frames
        return file

    def test_long_piece_requires_stronger_guard_before_audio_allocation(self):
        file = self.handle(48000 * 420)
        self.assertGreater(file.frames, LONGFORM_MEMORY_FRAMES)
        self.assertLess(file.frames, MAX_AUDIO_FRAMES)
        with patch('balag.analysis.require_memory', side_effect=BalagError('RAM guard')) as guard:
            with self.assertRaisesRegex(BalagError, 'RAM guard'):
                _read_audio('unused.wav', None, SimpleNamespace(SoundFile=lambda path: file))
        guard.assert_called_once_with(LONGFORM_MINIMUM_MB)
        self.assertFalse(file.read_called)

    def test_files_beyond_explicit_frame_bound_fail_before_any_read(self):
        file = self.handle(MAX_AUDIO_FRAMES + 1)
        with patch('balag.analysis.require_memory') as guard:
            with self.assertRaisesRegex(BalagError, 'Audio must contain'):
                _read_audio('unused.wav', None, SimpleNamespace(SoundFile=lambda path: file))
        guard.assert_not_called()
        self.assertFalse(file.read_called)
