"""Load the compiled scalar kernels in ``kernels.c``.

The C source is compiled once per worker into a private cache keyed by the
source and flags. Flags forbid fast-math, FP contraction and builtin math
substitution, so each kernel keeps the reference Python loop's exact IEEE
operation order and libm calls. There is no Python fallback: a missing compiler
is an error, never a silently different (or silently slow) implementation.
"""

import ctypes
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from .errors import BalagError

SOURCE = Path(__file__).with_name("kernels.c")
# Binds kernels.c into every identity that hashes this file; checked before any build.
SOURCE_SHA256 = "60ab85e2d6f8185f3673ab8cdf16762944ae701d04ba719a2377c205f097bcb6"
FLAGS = ("-O2", "-std=c11", "-fPIC", "-shared", "-fno-fast-math", "-ffp-contract=off", "-fno-builtin")
_LIBRARY = None

_double = ctypes.POINTER(ctypes.c_double)
_float = ctypes.POINTER(ctypes.c_float)
_int = ctypes.POINTER(ctypes.c_int)


def identity():
    return {"source_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(), "flags": list(FLAGS)}


def library():
    global _LIBRARY
    if _LIBRARY is not None:
        return _LIBRARY
    source = SOURCE.read_bytes()
    if hashlib.sha256(source).hexdigest() != SOURCE_SHA256:
        raise BalagError("kernels.c differs from the hash pinned in kernels.py; update both together.")
    key = hashlib.sha256(source + "\0".join(FLAGS).encode()).hexdigest()[:32]
    root = Path(os.environ.get("BALAG_KERNEL_CACHE") or Path(tempfile.gettempdir()) / f"balag-kernels-{os.getuid()}")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = root / f"kernels-{key}.so"
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=root) as work:
            built = Path(work) / "kernels.so"
            done = subprocess.run([os.environ.get("CC", "cc"), *FLAGS, "-o", str(built), str(SOURCE), "-lm"],
                                  capture_output=True, text=True)
            if done.returncode:
                raise BalagError("Compiled kernels failed to build: " + done.stderr[-2000:])
            os.replace(built, target)
    lib = ctypes.CDLL(str(target))
    lib.balag_master_block.restype = ctypes.c_int
    lib.balag_master_block.argtypes = [
        _float, _float, ctypes.c_long, ctypes.c_int, _int, ctypes.c_int, _double, _double,
        *[ctypes.c_double] * 9, _double, _double, _double]
    lib.balag_reverb.restype = None
    lib.balag_reverb.argtypes = [
        _double, _double, ctypes.c_long, ctypes.c_long,
        _double, ctypes.c_long, _double, ctypes.c_long, _double, ctypes.c_long, _double, ctypes.c_long,
        _double, _double, ctypes.c_double, _double, ctypes.c_long]
    lib.balag_diffuse.restype = None
    lib.balag_diffuse.argtypes = [_double, _double, ctypes.c_long, ctypes.c_int, ctypes.c_long,
                                  _double, ctypes.c_long, ctypes.c_double]
    _LIBRARY = lib
    return lib


def _array(values, kind=ctypes.c_double):
    return (kind * len(values))(*values)


def master_block(raw, channels, mains, b, a, params, filters, envelope, stats):
    """Run the linked master over interleaved float32 ``raw`` bytes.

    ``params`` is (pre, drive, output_gain, attack, release, threshold, ratio,
    knee, limit). Returns (status, output bytes, filters, envelope, stats);
    status 0 ok, 1 invalid input, 2 headroom violation.
    """
    lib = library()
    frames = len(raw) // (4 * channels)
    source = (ctypes.c_float * (frames * channels)).from_buffer_copy(raw)
    output = (ctypes.c_float * (frames * channels))()
    z = _array([value for pair in filters for value in pair])
    env = ctypes.c_double(envelope)
    peaks = _array(stats)
    status = lib.balag_master_block(source, output, frames, channels, _array(mains, ctypes.c_int), len(mains),
                                    _array(b), _array(a), *params, z, ctypes.byref(env), peaks)
    return status, bytes(output), [[z[2 * c], z[2 * c + 1]] for c in range(channels)], env.value, list(peaks)


def _pointer(array, np):
    if array.dtype != np.float64 or not array.flags["C_CONTIGUOUS"]:
        raise BalagError("Compiled kernels require contiguous float64 arrays.")
    return array.ctypes.data_as(_double)


def reverb(block, response, start, lines, feedback, damped, damping, predelay, np):
    s = _array([float(value) for value in damped])
    library().balag_reverb(_pointer(block, np), _pointer(response, np), len(block), start,
                           *[item for line in lines for item in (_pointer(line, np), len(line))],
                           _array([float(g) for g in feedback]), s, float(damping),
                           _pointer(predelay, np), len(predelay))
    return tuple(s)


def diffuse(source, target, channel, start, line, coefficient, np):
    library().balag_diffuse(_pointer(source, np), _pointer(target, np), len(source), channel, start,
                            _pointer(line, np), len(line), float(coefficient))
