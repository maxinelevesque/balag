"""Bounded receipts and progress for one dedicated, single-writer render cache.

Only completed whole-stage WAVs are recoverable. This module performs no DSP and
does not create cloud resources or coordinate writers on different hosts.
"""
import hashlib
import json
import os
import re
import stat
import struct
import time
import uuid
from pathlib import Path

from .errors import BalagError
from .progress import validate_event

INDEX_NAME = 'journal-index.json'
MAX_ENTRIES = 4096
MAX_INDEX_BYTES = 2 * 1024 * 1024
MAX_STATE_BYTES = 64 * 1024
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_CACHE_BYTES = 20 * 1024 * 1024 * 1024
MAX_HEADER_BYTES = 1024 * 1024
MAX_CHUNKS = 128
HASH_BLOCK_BYTES = 1024 * 1024
_HEX = r'[0-9a-f]{64}'
_NAME = re.compile(rf'(?:{_HEX}|(?:fx8|gain|bus-input|sum8|contribution8|crop8)-{_HEX})\.wav')
_FLOAT_GUID = bytes.fromhex('0300000000001000800000aa00389b71')
_READ_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC


def _integer(value, *, positive=False):
    return type(value) is int and value >= (1 if positive else 0)


def _stable(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_nlink,
            info.st_mtime_ns, info.st_ctime_ns)


def _regular(info, maximum):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= maximum


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError('Non-finite JSON number')


def _canonical(value, maximum):
    raw = (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()
    if len(raw) > maximum:
        raise BalagError('Render journal metadata exceeds its size bound.')
    return raw


def _atomic_json(directory_fd, name, value, maximum):
    """Replace only this directory entry; never open a destination symlink."""
    raw = _canonical(value, maximum)
    temporary = f'.{name}.{uuid.uuid4().hex}.tmp'
    descriptor = None
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory_fd)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            descriptor = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def _read_json(directory_fd, name):
    descriptor = os.open(name, _READ_FLAGS, dir_fd=directory_fd)
    with os.fdopen(descriptor, 'rb') as source:
        original = os.fstat(source.fileno())
        if not _regular(original, MAX_INDEX_BYTES):
            raise ValueError('Invalid receipt index file')
        raw = source.read(MAX_INDEX_BYTES + 1)
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if (len(raw) != original.st_size or _stable(os.fstat(source.fileno())) != _stable(original)
                or _stable(named) != _stable(original)):
            raise ValueError('Receipt index changed while reading')
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)


def _wave_header(descriptor, size, name, sample_rate, frames):
    """Inspect only bounded RIFF headers, skipping rather than loading audio data."""
    header = os.pread(descriptor, 12, 0)
    if len(header) != 12 or header[:4] != b'RIFF' or header[8:] != b'WAVE':
        raise ValueError('Expected a RIFF WAVE file')
    if struct.unpack_from('<I', header, 4)[0] + 8 != size:
        raise ValueError('Truncated or inconsistent RIFF length')
    offset, format_fields, data_bytes = 12, None, None
    for _ in range(MAX_CHUNKS):
        if offset == size:
            break
        chunk = os.pread(descriptor, 8, offset)
        if len(chunk) != 8:
            raise ValueError('Truncated WAV chunk')
        kind, length = struct.unpack('<4sI', chunk)
        end = offset + 8 + length
        padded_end = end + (length & 1)
        if padded_end > size:
            raise ValueError('WAV chunk exceeds the file')
        if kind == b'fmt ':
            if format_fields is not None or not 16 <= length <= MAX_HEADER_BYTES:
                raise ValueError('Invalid or repeated WAV format')
            fmt = os.pread(descriptor, min(length, 40), offset + 8)
            if len(fmt) != min(length, 40):
                raise ValueError('Truncated WAV format')
            code, channels, rate, byte_rate, alignment, bits = struct.unpack_from('<HHIIHH', fmt)
            if code == 0xfffe:
                if (length < 40 or struct.unpack_from('<H', fmt, 16)[0] < 22
                        or struct.unpack_from('<H', fmt, 18)[0] != 32 or fmt[24:40] != _FLOAT_GUID):
                    raise ValueError('Expected an extensible float32 WAV')
            elif code != 3:
                raise ValueError('Expected float32 WAV data')
            if (channels, rate, byte_rate, alignment, bits) != (2, sample_rate, sample_rate * 8, 8, 32):
                raise ValueError('WAV geometry differs from the render request')
            format_fields = True
        elif kind == b'data':
            if data_bytes is not None or length == 0 or length % 8:
                raise ValueError('Invalid or repeated WAV data')
            data_bytes = length
        offset = padded_end
    if offset != size or format_fields is None or data_bytes is None or size - data_bytes > MAX_HEADER_BYTES:
        raise ValueError('Missing or oversized WAV headers')
    actual_frames = data_bytes // 8
    if actual_frames != frames and not (name.startswith('crop8-') and 0 < actual_frames <= frames):
        raise ValueError('WAV frame count differs from its cache stage')
    return actual_frames


def _wav_receipt(directory_fd, name, sample_rate, frames):
    descriptor = os.open(name, _READ_FLAGS, dir_fd=directory_fd)
    with os.fdopen(descriptor, 'rb') as source:
        original = os.fstat(source.fileno())
        if not _regular(original, MAX_FILE_BYTES):
            raise ValueError('Expected a bounded regular unlinked WAV')
        actual_frames = _wave_header(source.fileno(), original.st_size, name, sample_rate, frames)
        digest, count = hashlib.sha256(), 0
        while block := source.read(HASH_BLOCK_BYTES):
            count += len(block)
            if count > MAX_FILE_BYTES:
                raise ValueError('WAV exceeds the file size bound')
            digest.update(block)
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if (count != original.st_size or _stable(os.fstat(source.fileno())) != _stable(original)
                or _stable(named) != _stable(original)):
            raise ValueError('WAV changed while being hashed')
    return {'sha256': digest.hexdigest(), 'bytes': count, 'frames': actual_frames,
            'sample_rate': sample_rate, 'channels': 2, 'format': 'float32'}


def _valid_receipt(name, value, sample_rate, frames):
    if (_NAME.fullmatch(name) is None or not isinstance(value, dict)
            or set(value) != {'sha256', 'bytes', 'frames', 'sample_rate', 'channels', 'format'}):
        return False
    return (isinstance(value['sha256'], str) and re.fullmatch(_HEX, value['sha256']) is not None
            and _integer(value['bytes'], positive=True) and value['bytes'] <= MAX_FILE_BYTES
            and _integer(value['frames'], positive=True)
            and (value['frames'] == frames or (name.startswith('crop8-') and value['frames'] <= frames))
            and type(value['sample_rate']) is int and value['sample_rate'] == sample_rate
            and type(value['channels']) is int and value['channels'] == 2 and value['format'] == 'float32')


def _event(value):
    result = validate_event(value)
    try:
        _canonical(result, 4096)
    except (ValueError, TypeError, OverflowError) as error:
        raise BalagError('Render progress event exceeds its bounded JSON schema.') from error
    return result


class RenderJournal:
    """Receipt journal for an explicit private cache with no concurrent writers.

    Call verify_cache() before starting a render. Index entries bind file bytes
    and geometry; semantic filenames remain the renderer's responsibility. Source
    commits/project hashes bind each status snapshot, not cross-revision reuse.
    """

    def __init__(self, cache_directory, state_path, *, sample_rate, frames,
                 source_commit, project_hash, stream=None):
        if (not _integer(sample_rate, positive=True) or sample_rate > 384000
                or not _integer(frames, positive=True) or frames * 8 + 44 > MAX_FILE_BYTES):
            raise BalagError('Render journal requires bounded positive audio geometry.')
        if (not isinstance(source_commit, str) or re.fullmatch(r'[0-9a-f]{40}', source_commit) is None
                or not isinstance(project_hash, str) or re.fullmatch(_HEX, project_hash) is None):
            raise BalagError('Render journal requires exact source and project hashes.')
        cache = Path(cache_directory)
        if cache.is_symlink():
            raise BalagError('Render cache must be a dedicated regular directory.')
        cache.mkdir(parents=True, exist_ok=True)
        self.cache_directory = cache.resolve()
        if self.cache_directory.parent == self.cache_directory:
            raise BalagError('A filesystem root cannot be used as a dedicated render cache.')
        state = Path(state_path)
        if state.is_symlink():
            raise BalagError('Render state must not be a symbolic link.')
        state.parent.mkdir(parents=True, exist_ok=True)
        self.state_path = state.parent.resolve() / state.name
        if (self.state_path == self.cache_directory / INDEX_NAME or self.state_path == self.cache_directory
                or (self.state_path.parent == self.cache_directory and self.state_path.name.endswith('.wav'))):
            raise BalagError('Render state must have a separate metadata path.')
        descriptor = os.open(self.state_path.parent, os.O_RDONLY | os.O_DIRECTORY
                             | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(descriptor)
            self._state_parent_identity = (info.st_dev, info.st_ino)
        finally:
            os.close(descriptor)
        self.sample_rate, self.frames = sample_rate, frames
        self.source_commit, self.project_hash, self.stream = source_commit, project_hash, stream
        self._directory_identity = None
        descriptor = self._open_cache()
        try:
            info = os.fstat(descriptor)
            self._directory_identity = (info.st_dev, info.st_ino)
        finally:
            os.close(descriptor)
        self._receipts, self._verified = {}, False
        self._started, self._events, self._hits = time.monotonic(), 0, 0
        self._last_event, self._last_complete = None, None

    def _open_cache(self):
        try:
            descriptor = os.open(self.cache_directory, os.O_RDONLY | os.O_DIRECTORY
                                 | os.O_NOFOLLOW | os.O_CLOEXEC)
            info = os.fstat(descriptor)
            if self._directory_identity is not None and (info.st_dev, info.st_ino) != self._directory_identity:
                os.close(descriptor)
                raise BalagError('Render cache directory changed during the request.')
            return descriptor
        except OSError as error:
            raise BalagError('Cannot open the dedicated render cache directory.') from error

    def _index(self, entries):
        if len(entries) > MAX_ENTRIES or sum(row['bytes'] for row in entries.values()) > MAX_CACHE_BYTES:
            raise BalagError('Render cache exceeds its entry or total-byte bound.')
        return {'schema_version': 1, 'sample_rate': self.sample_rate,
                'frames': self.frames, 'entries': entries}

    def _read_index(self, descriptor):
        try:
            value = _read_json(descriptor, INDEX_NAME)
            if (not isinstance(value, dict) or set(value) != {'schema_version', 'sample_rate', 'frames', 'entries'}
                    or type(value['schema_version']) is not int or value['schema_version'] != 1
                    or type(value['sample_rate']) is not int or value['sample_rate'] != self.sample_rate
                    or type(value['frames']) is not int or value['frames'] != self.frames
                    or not isinstance(value['entries'], dict) or len(value['entries']) > MAX_ENTRIES
                    or any(not _valid_receipt(name, row, self.sample_rate, self.frames)
                           for name, row in value['entries'].items())):
                return {}
            self._index(value['entries'])
            return value['entries']
        except (OSError, ValueError, UnicodeError, BalagError):
            return {}

    @staticmethod
    def _remove(descriptor, name):
        try:
            os.unlink(name, dir_fd=descriptor)
        except FileNotFoundError:
            pass
        except IsADirectoryError:
            try:
                os.rmdir(name, dir_fd=descriptor)
            except OSError as error:
                raise BalagError('A nonempty directory occupies a render-cache file name.') from error

    def _write_state(self):
        descriptor = os.open(self.state_path.parent, os.O_RDONLY | os.O_DIRECTORY
                             | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) != self._state_parent_identity:
                raise BalagError('Render state directory changed during the request.')
            _atomic_json(descriptor, self.state_path.name, self.snapshot(), MAX_STATE_BYTES)
        finally:
            os.close(descriptor)

    def verify_cache(self):
        """Drop unusable private cache entries, then atomically publish valid receipts."""
        descriptor = self._open_cache()
        try:
            previous, verified = self._read_index(descriptor), {}
            with os.scandir(descriptor) as entries:
                for count, entry in enumerate(entries, 1):
                    if count > MAX_ENTRIES * 2 + 32:
                        raise BalagError('Render cache directory exceeds its scan bound.')
                    name = entry.name
                    if name == INDEX_NAME or self.cache_directory / name == self.state_path:
                        continue
                    if _NAME.fullmatch(name):
                        if name not in previous:
                            self._remove(descriptor, name)
                            continue
                        try:
                            receipt = _wav_receipt(descriptor, name, self.sample_rate, self.frames)
                            if receipt != previous[name]:
                                raise ValueError('Missing or mismatched WAV receipt')
                        except (OSError, ValueError):
                            self._remove(descriptor, name)
                        else:
                            verified[name] = receipt
                    elif (name.endswith(('.wav', '.json')) or name.startswith(f'.{INDEX_NAME}.')
                          or entry.is_symlink()):
                        self._remove(descriptor, name)
            _atomic_json(descriptor, INDEX_NAME, self._index(verified), MAX_INDEX_BYTES)
            self._receipts, self._verified = verified, True
            self._write_state()
            return self.snapshot()
        except OSError as error:
            raise BalagError('Cannot validate or publish render cache recovery state.') from error
        finally:
            os.close(descriptor)

    def _cache_name(self, path):
        candidate = Path(path)
        if candidate.parent == Path('.'):
            candidate = self.cache_directory / candidate.name
        candidate = Path(os.path.abspath(candidate))
        if candidate.parent != self.cache_directory or _NAME.fullmatch(candidate.name) is None:
            raise BalagError('Render cache receipt path must name a permitted direct cache child.')
        return candidate.name

    def record(self, event, cache_path=None):
        """Record one validated event, optionally receipting its completed WAV last."""
        value = _event(event)
        if cache_path is not None:
            if value['state'] not in ('complete', 'cache_hit'):
                raise BalagError('Only complete/cache-hit events may reference cached audio.')
            if not self._verified:
                raise BalagError('Call verify_cache before rendering with a recovery journal.')
            name = self._cache_name(cache_path)
            descriptor = self._open_cache()
            try:
                receipt = _wav_receipt(descriptor, name, self.sample_rate, self.frames)
                if value['state'] == 'cache_hit':
                    if self._receipts.get(name) != receipt:
                        raise BalagError('Render cache hit has no matching verified receipt.')
                else:
                    updated = {**self._receipts, name: receipt}
                    _atomic_json(descriptor, INDEX_NAME, self._index(updated), MAX_INDEX_BYTES)
                    self._receipts = updated
            except (OSError, ValueError) as error:
                raise BalagError('Cannot verify or receipt the completed render cache file.') from error
            finally:
                os.close(descriptor)
        self._last_event = value
        if value['state'] in ('complete', 'cache_hit'):
            self._last_complete = value
        self._events += 1
        self._hits += value['state'] == 'cache_hit'
        try:
            self._write_state()
            if self.stream is not None:
                self.stream.write('BALAG_PROGRESS=' + _canonical(value, 4096).decode())
                self.stream.flush()
        except (OSError, ValueError) as error:
            raise BalagError('Cannot publish render progress state.') from error

    def snapshot(self):
        """Return only source binding, progress and aggregate cache data, never paths."""
        return {'schema_version': 1, 'source_commit': self.source_commit,
                'project_hash': self.project_hash, 'sample_rate': self.sample_rate, 'frames': self.frames,
                'elapsed_seconds': max(0.0, time.monotonic() - self._started),
                'event_count': self._events, 'last_event': dict(self._last_event) if self._last_event else None,
                'last_complete': dict(self._last_complete) if self._last_complete else None,
                'cache': {'verification_complete': self._verified, 'entries': len(self._receipts),
                          'bytes': sum(row['bytes'] for row in self._receipts.values()), 'hits': self._hits}}
