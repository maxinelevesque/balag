"""Bounded passive speaker context and actual float32 FIR bank contracts."""

from array import array
from contextlib import contextmanager
import hashlib
import math
import os
from pathlib import Path
import stat
import struct
import sys

from .errors import BalagError
from .project import digest
from .spatial_field_stream import KERNEL_FRAMES, MAX_QUERIES


def context_header(work, channels):
    first, last = work['output_frames']
    history, end = work['source_support_frames']
    if (type(channels) is not int or not 4 <= channels <= 16
            or not 0 <= history <= first < last <= end <= work['source_frames']):
        raise BalagError('Invalid field speaker-context intervals or channel count.')
    return struct.pack('<8s6Q8x', b'BLGFCTX1', work['source_frames'], first, last, history, end, channels)


def kernel_header(count):
    if type(count) is not int or not 1 <= count <= MAX_QUERIES:
        raise BalagError('Invalid field kernel-bank count.')
    return struct.pack('<8s4I40x', b'BLGFKR01', 48000, KERNEL_FRAMES, 2, count)


@contextmanager
def _reader(path, expected_size):
    fd = os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size != expected_size:
            raise BalagError('Field binary context/bank geometry differs from its bound size.')
        yield stream
        after = os.fstat(fd)
        fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if stream.read(1) or any(getattr(before, k) != getattr(after, k) for k in fields):
            raise BalagError('Field binary context/bank changed during inspection.')


def _inspect(path, header, row_bytes, rows, visitor):
    size = len(header) + row_bytes * rows
    hashed = hashlib.sha256()
    with _reader(path, size) as stream:
        prefix = stream.read(len(header))
        if prefix != header:
            raise BalagError('Field binary context/bank header differs from the explicit contract.')
        hashed.update(prefix)
        for index in range(rows):
            block = stream.read(row_bytes)
            if len(block) != row_bytes:
                raise BalagError('Truncated field binary context/bank.')
            hashed.update(block)
            values = array('f')
            values.frombytes(block)
            if sys.byteorder != 'little':
                values.byteswap()
            if not all(math.isfinite(v) for v in values):
                raise BalagError('Nonfinite field speaker context or kernel-bank coefficients.')
            visitor(index, values)
    return {'bytes': size, 'sha256': hashed.hexdigest()}


def context_info(path, work, channels):
    first, last = work['output_frames']
    history, end = work['source_support_frames']
    rows = first - history + end - last
    return {**_inspect(path, context_header(work, channels), channels * 4, rows, lambda i, v: None),
            'format': 'float32-little-endian-speaker-prefix-then-suffix-v1',
            'frames': {'before': [history, first], 'after': [last, end]},
            'channels': channels, 'header_bytes': 64}


def kernel_info(path, rows, work, *, dataset_sha256):
    count = work['unique_filter_directions']
    if not isinstance(rows, list) or len(rows) != count:
        raise BalagError('Field filter-bank rows differ from the planned unique-query count.')
    seen = set()

    def verify(index, values):
        row = rows[index]
        if not isinstance(row, dict) or 'coefficients' in row:
            raise BalagError('Field binary kernel rows must use the explicit coefficient bank.')
        kernel = {**row, 'coefficients': [values[:KERNEL_FRAMES].tolist(), values[KERNEL_FRAMES:].tolist()]}
        direction = kernel.get('query_head_direction_unit')
        from .spatial_sofa import validate_direction
        validate_direction(direction, -40, 90)
        if tuple(direction) in seen:
            raise BalagError('Field kernel bank repeats an already declared query.')
        seen.add(tuple(direction))
        if (set(kernel) != {'contract', 'dataset_sha256', 'sample_rate', 'frames', 'query_head_direction_unit',
                            'query_position_m', 'interpolate', 'normalization', 'minimum_phase',
                            'coefficients', 'delays_seconds', 'id'}
                or kernel['contract'] != 'sofa-filter-lookup-v1' or kernel['dataset_sha256'] != dataset_sha256
                or type(kernel['sample_rate']) is not int or kernel['sample_rate'] != 48000
                or type(kernel['frames']) is not int or kernel['frames'] != KERNEL_FRAMES
                or kernel['normalization'] is not False or kernel['minimum_phase'] is not False
                or kernel['interpolate'] is not True or kernel['delays_seconds'] != [0, 0]
                or not isinstance(kernel['query_position_m'], list) or len(kernel['query_position_m']) != 3
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in kernel['query_position_m'])
                or kernel['id'] != digest({k: v for k, v in kernel.items() if k != 'id'})):
            raise BalagError('Field filter-bank coefficients, query or native kernel identity differ.')

    return {**_inspect(path, kernel_header(count), 2 * KERNEL_FRAMES * 4, count, verify),
            'format': 'float32-little-endian-unique-query-ear-tap-v1',
            'queries': count, 'ears': 2, 'taps': KERNEL_FRAMES, 'sample_rate': 48000, 'header_bytes': 64}
