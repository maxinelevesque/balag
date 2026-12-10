"""Tiny byte fixtures exercise recovery without loading an audio/numerical stack."""
import io
import json
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from balag.errors import BalagError
from balag import render_journal
from balag.render_journal import INDEX_NAME, MAX_FILE_BYTES, RenderJournal


RAW = 'a' * 64 + '.wav'
GAIN = 'gain-' + 'b' * 64 + '.wav'
CROP = 'crop8-' + 'c' * 64 + '.wav'
COMMIT = 'd' * 40
PROJECT = 'e' * 64


def chunk(kind, body):
    return kind + struct.pack('<I', len(body)) + body + (b'\0' if len(body) % 2 else b'')


def wave_bytes(frames=4, *, rate=48000, extensible=False, code=3, channels=2, bits=32,
               prefix=b'', suffix=b''):
    alignment = channels * bits // 8
    fmt = struct.pack('<HHIIHH', 0xfffe if extensible else code,
                      channels, rate, rate * alignment, alignment, bits)
    if extensible:
        fmt += struct.pack('<HHI', 22, bits, 3) + bytes.fromhex('0300000000001000800000aa00389b71')
    body = b'WAVE' + prefix + chunk(b'fmt ', fmt) + chunk(b'data', b'\0' * frames * alignment) + suffix
    return b'RIFF' + struct.pack('<I', len(body)) + body


def event(state='complete', **values):
    return {'schema_version': 1, 'phase': 'raw_tracks', 'state': state, **values}


class RenderJournalSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.cache, self.state = self.root / 'cache', self.root / 'state.json'

    def journal(self, **values):
        settings = {'sample_rate': 48000, 'frames': 4, 'source_commit': COMMIT,
                    'project_hash': PROJECT, **values}
        return RenderJournal(self.cache, self.state, **settings)

    def write_wave(self, name=RAW, **values):
        path = self.cache / name
        path.write_bytes(wave_bytes(**values))
        return path

    def seed(self, name=RAW, **values):
        journal = self.journal()
        journal.verify_cache()
        path = self.write_wave(name, **values)
        journal.record(event(), path)
        return journal, path

    def test_completed_wav_is_receipted_and_reused_under_new_source_binding(self):
        stream = io.StringIO()
        first = self.journal(stream=stream)
        first.verify_cache()
        path = self.write_wave()
        first.record(event(item='track:alto', current=1, total=2, elapsed_seconds=0.125), path)
        self.assertEqual(json.loads(stream.getvalue().removeprefix('BALAG_PROGRESS=')),
                         event(item='track:alto', current=1, total=2, elapsed_seconds=0.125))
        second = self.journal(source_commit='f' * 40, project_hash='1' * 64)
        result = second.verify_cache()
        self.assertEqual(result['cache']['entries'], 1)
        self.assertEqual(result['source_commit'], 'f' * 40)
        second.record(event('cache_hit'), path)
        self.assertEqual(second.snapshot()['cache']['hits'], 1)
        self.assertEqual(second.snapshot()['cache']['bytes'], len(wave_bytes()))
        for metadata in (self.state, self.cache / INDEX_NAME):
            self.assertEqual(stat.S_IMODE(metadata.stat().st_mode), 0o600)

    def test_state_and_progress_never_include_cache_paths(self):
        journal, path = self.seed()
        journal.record(event('started', item='track:alto', current=0, total=1))
        state = journal.snapshot()
        self.assertEqual(state['last_event']['state'], 'started')
        self.assertEqual(state['last_complete']['state'], 'complete')
        self.assertNotIn(str(self.root), json.dumps(state))
        self.assertNotIn(path.name, json.dumps(state))
        self.assertEqual(json.loads(self.state.read_text())['event_count'], 2)
        state['last_event']['phase'] = 'tampered'
        self.assertEqual(journal.snapshot()['last_event']['phase'], 'raw_tracks')

    def test_unreceipted_temporary_and_render_manifest_files_are_removed(self):
        journal = self.journal()
        self.write_wave()
        temporary = self.cache / ('fx8-' + '2' * 64 + '.tmp.wav')
        temporary.write_bytes(b'incomplete')
        manifest = self.cache / ('mix8-' + '3' * 64 + '.json')
        manifest.write_text('{}')
        unrelated = self.cache / 'operator-note.txt'
        unrelated.write_text('retained')
        journal.verify_cache()
        self.assertFalse((self.cache / RAW).exists())
        self.assertFalse(temporary.exists())
        self.assertFalse(manifest.exists())
        self.assertTrue(unrelated.exists())

    def test_changed_payload_is_removed_despite_unchanged_geometry(self):
        _, path = self.seed()
        raw = bytearray(path.read_bytes())
        raw[-1] = 1
        path.write_bytes(raw)
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 0)
        self.assertFalse(path.exists())

    def test_truncated_file_is_removed(self):
        _, path = self.seed()
        path.write_bytes(path.read_bytes()[:-1])
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 0)
        self.assertFalse(path.exists())

    def test_wrong_source_geometry_invalidates_all_old_receipts(self):
        _, path = self.seed()
        changed = self.journal(frames=8)
        self.assertEqual(changed.verify_cache()['cache']['entries'], 0)
        self.assertFalse(path.exists())
        index = json.loads((self.cache / INDEX_NAME).read_text())
        self.assertEqual(index['frames'], 8)

    def test_extensible_float_and_odd_metadata_are_supported(self):
        journal, _ = self.seed(extensible=True, prefix=chunk(b'JUNK', b'x'), suffix=chunk(b'fact', struct.pack('<I', 4)))
        self.assertEqual(journal.snapshot()['cache']['entries'], 1)
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 1)

    def test_crop_may_be_shorter_but_full_stage_must_match_frames(self):
        journal = self.journal()
        journal.verify_cache()
        cropped = self.write_wave(CROP, frames=2)
        journal.record(event(), cropped)
        short = self.write_wave(GAIN, frames=2)
        with self.assertRaises(BalagError):
            journal.record(event(), short)
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 1)
        self.assertFalse(short.exists())

    def test_invalid_formats_and_headers_cannot_be_receipted(self):
        journal = self.journal()
        journal.verify_cache()
        fixtures = [wave_bytes(code=1), wave_bytes(channels=1), wave_bytes(bits=16),
                    wave_bytes(rate=44100), wave_bytes(frames=8), b'not a WAV',
                    wave_bytes(prefix=chunk(b'fmt ', struct.pack('<HHIIHH', 3, 2, 48000, 384000, 8, 32)))]
        bad_guid = bytearray(wave_bytes(extensible=True))
        bad_guid[44] = 1
        fixtures.append(bytes(bad_guid))
        for raw in fixtures:
            with self.subTest(raw=raw[:24]):
                path = self.cache / RAW
                path.write_bytes(raw)
                with self.assertRaises(BalagError):
                    journal.record(event(), path)
                self.assertEqual(journal.snapshot()['cache']['entries'], 0)

    def test_symlinks_and_hardlinks_never_follow_outside_cache(self):
        journal = self.journal()
        journal.verify_cache()
        outside = self.root / 'outside.wav'
        original = wave_bytes()
        outside.write_bytes(original)
        link = self.cache / RAW
        link.symlink_to(outside)
        with self.assertRaises(BalagError):
            journal.record(event(), link)
        journal.verify_cache()
        self.assertFalse(link.is_symlink())
        self.assertEqual(outside.read_bytes(), original)
        os.link(outside, link)
        journal.verify_cache()
        self.assertFalse(link.exists())
        self.assertEqual(outside.read_bytes(), original)

    def test_symlinked_cache_directory_is_rejected(self):
        outside = self.root / 'outside'
        outside.mkdir()
        self.cache.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(BalagError):
            self.journal()

    def test_directory_replacement_cannot_redirect_cleanup(self):
        journal = self.journal()
        journal.verify_cache()
        self.cache.rename(self.root / 'old-cache')
        self.cache.mkdir()
        untouched = self.cache / RAW
        untouched.write_bytes(wave_bytes())
        with self.assertRaises(BalagError):
            journal.verify_cache()
        self.assertTrue(untouched.exists())

    def test_receipt_write_failure_cannot_publish_a_cache_hit(self):
        journal = self.journal()
        journal.verify_cache()
        path = self.write_wave()
        before = (self.cache / INDEX_NAME).read_bytes()
        with patch('balag.render_journal.os.replace', side_effect=OSError('write failed')):
            with self.assertRaises(BalagError):
                journal.record(event(), path)
        self.assertEqual((self.cache / INDEX_NAME).read_bytes(), before)
        self.assertEqual(journal.snapshot()['cache']['entries'], 0)
        self.assertFalse(any(p.name.endswith('.tmp') for p in self.cache.iterdir()))
        with self.assertRaises(BalagError):
            journal.record(event('cache_hit'), path)
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 0)
        self.assertFalse(path.exists())

    def test_cache_hit_rehashes_and_detects_post_validation_mutation(self):
        journal, path = self.seed()
        raw = bytearray(path.read_bytes())
        raw[-1] = 3
        path.write_bytes(raw)
        with self.assertRaises(BalagError):
            journal.record(event('cache_hit'), path)

    def test_file_exchange_during_hashing_is_not_receipted(self):
        journal = self.journal()
        journal.verify_cache()
        path = self.write_wave()
        inspect = render_journal._wave_header

        def exchange(*args):
            frames = inspect(*args)
            path.unlink()
            path.write_bytes(wave_bytes())
            return frames

        with patch('balag.render_journal._wave_header', side_effect=exchange):
            with self.assertRaises(BalagError):
                journal.record(event(), path)
        self.assertEqual(journal.snapshot()['cache']['entries'], 0)

    def test_fifo_cannot_block_cache_verification(self):
        _, path = self.seed()
        path.unlink()
        os.mkfifo(path)
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 0)
        self.assertFalse(path.exists())

    def test_entry_file_and_aggregate_limits_preserve_previous_receipts(self):
        journal, _ = self.seed()
        second = self.write_wave(GAIN)
        for bound, value in (('MAX_ENTRIES', 1), ('MAX_FILE_BYTES', 44),
                             ('MAX_CACHE_BYTES', len(wave_bytes()))):
            with self.subTest(bound=bound), patch('balag.render_journal.' + bound, value):
                with self.assertRaises(BalagError):
                    journal.record(event(), second)
                self.assertEqual(journal.snapshot()['cache']['entries'], 1)
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 1)

    def test_oversized_index_is_discarded_with_bounded_read(self):
        _, path = self.seed()
        with patch('balag.render_journal.MAX_INDEX_BYTES', 128):
            self.assertEqual(self.journal().verify_cache()['cache']['entries'], 0)
        self.assertFalse(path.exists())

    def test_state_write_failure_keeps_already_published_audio_receipt(self):
        journal = self.journal()
        journal.verify_cache()
        path = self.write_wave()
        replace = os.replace

        def fail_state(source, target, **values):
            if target == self.state.name:
                raise OSError('state unavailable')
            return replace(source, target, **values)

        with patch('balag.render_journal.os.replace', side_effect=fail_state):
            with self.assertRaises(BalagError):
                journal.record(event(), path)
        self.assertEqual(self.journal().verify_cache()['cache']['entries'], 1)

    def test_invalid_index_does_not_authorize_existing_wavs(self):
        for raw in (b'{broken', b'{"schema_version":1,"schema_version":1}', b'{"value":NaN}'):
            with self.subTest(raw=raw):
                journal = self.journal()
                self.write_wave()
                (self.cache / INDEX_NAME).write_bytes(raw)
                self.assertEqual(journal.verify_cache()['cache']['entries'], 0)
                self.assertFalse((self.cache / RAW).exists())

    def test_cache_path_must_be_a_permitted_direct_child(self):
        journal = self.journal()
        journal.verify_cache()
        outside = self.root / RAW
        outside.write_bytes(wave_bytes())
        for path in (outside, self.cache / 'wrong.wav', self.cache / 'subdir' / RAW):
            with self.subTest(path=path):
                with self.assertRaises(BalagError):
                    journal.record(event(), path)
        self.assertTrue(outside.exists())

    def test_strict_progress_schema_rejects_unbounded_or_unsafe_fields(self):
        journal = self.journal()
        journal.verify_cache()
        malformed = [event(phase='bad/path'), event(item='../secret'), event(current=True),
                     event(total=-1), event(current=2, total=1), event(elapsed_seconds=float('nan')), event(elapsed_seconds=float('inf')),
                     event(elapsed_seconds=-1), event(extra='unknown'), event(schema_version=True),
                     event('unknown'), event(item='x' * 97), {'phase': 'render', 'state': 'started'}]
        for value in malformed:
            with self.subTest(value=value):
                with self.assertRaises(BalagError):
                    journal.record(value)
        self.assertEqual(journal.snapshot()['event_count'], 0)

    def test_cache_records_require_verification_and_completed_stage(self):
        journal = self.journal()
        path = self.write_wave()
        with self.assertRaises(BalagError):
            journal.record(event(), path)
        journal.verify_cache()
        path = self.write_wave()
        with self.assertRaises(BalagError):
            journal.record(event('started'), path)

    def test_geometry_and_binding_inputs_are_bounded(self):
        for settings in ({'frames': True}, {'frames': 0}, {'frames': MAX_FILE_BYTES},
                         {'sample_rate': False}, {'sample_rate': 0}, {'sample_rate': 400000},
                         {'source_commit': 'not a commit'}, {'project_hash': PROJECT.upper()}):
            with self.subTest(settings=settings):
                with self.assertRaises(BalagError):
                    self.journal(**settings)

    def test_state_cannot_overwrite_cache_audio(self):
        self.cache.mkdir()
        with self.assertRaises(BalagError):
            RenderJournal(self.cache, self.cache / RAW, sample_rate=48000, frames=4,
                          source_commit=COMMIT, project_hash=PROJECT)


if __name__ == '__main__':
    unittest.main()
