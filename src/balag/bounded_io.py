"""Bounded regular-file reads, including nonblocking rejection of pipes/devices."""
import json
import math
import os
import stat
from pathlib import Path

from .errors import BalagError


def read_regular(path, maximum):
    """Do not follow a final symlink or block opening a FIFO supplied as a file."""
    if type(maximum) is not int or maximum <= 0:
        raise BalagError('A positive file-size bound is required.')
    path = Path(path)
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= maximum:
            raise BalagError('Expected a bounded regular file; pipes, devices and symlinks are refused.')
        with os.fdopen(descriptor, 'rb') as source:
            descriptor = None
            data = source.read(maximum + 1)
            after = os.fstat(source.fileno())
        if (len(data) > maximum or len(data) != before.st_size
                or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            raise BalagError('File changed during its bounded read; preserve it and try a stable file.')
        return data
    except OSError:
        raise BalagError('Cannot read a bounded regular file; check the path and permissions.') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def _constant(_value):
    raise ValueError('nonfinite JSON')


def _float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('nonfinite JSON')
    return result


def read_json(path, maximum=128 * 1024):
    try:
        value = json.loads(read_regular(path, maximum), object_pairs_hook=_pairs,
                           parse_constant=_constant, parse_float=_float)
        if not isinstance(value, dict):
            raise ValueError('expected object')
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise BalagError('Expected a bounded JSON object without duplicate keys or nonfinite values.') from None
