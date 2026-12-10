"""Remote-only, unnormalized SOFA filter extraction with explicit asset identity.

This is a candidate adapter, not an ordinary sample/owned-IR import policy. Only
the pinned attributed mannequin-filter dataset below is accepted initially.
"""

from array import array
from copy import deepcopy
import hashlib
import math
import os
from pathlib import Path

from .errors import BalagError
from .project import digest

DATASET = {
    "contract": "licensed-hrtf-filter-input-v1",
    "id": "mit-kemar-normal-pinna-1994-sofa-v1",
    "kind": "rendering_filter_dataset",
    "file": "MIT_KEMAR_normal_pinna.sofa",
    "bytes": 1173158,
    "sha256": "2768ac841213a7ae11d1ea7fd0f25a69b39216102dc5dd913ea6ba0f0dc57e28",
    "attribution": "Bill Gardner and Keith Martin, MIT Media Lab, 1994 KEMAR measurements.",
    "license_id": "LicenseRef-MIT-KEMAR-1994",
    "usage": "Dataset use requires author attribution in research or commercial applications.",
    "source": "https://sound.media.mit.edu/resources/KEMAR.html",
    "distribution": "libmysofa share/MIT_KEMAR_normal_pinna.sofa; exact bytes pinned independently of installed package version.",
    "purpose": "Directional rendering filters; not reference music or instrument sample material.",
}


def descriptor():
    result = deepcopy(DATASET)
    result["id_hash"] = digest(result)
    return result


def _guard():
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise BalagError(
            "SOFA extraction is remote-worker-only; no local native library was loaded."
        )
    from .runtime import require_memory, limit_threads

    require_memory()
    limit_threads()


def validate_direction(direction, minimum_elevation, maximum_elevation):
    if (
        not isinstance(direction, list)
        or len(direction) != 3
        or any(
            type(x) not in (int, float) or abs(x) > 1.000001 or not math.isfinite(x)
            for x in direction
        )
        or abs(math.hypot(*direction) - 1) > 1e-6
    ):
        raise BalagError("SOFA lookup requires a finite unit head-direction.")
    elevation = math.degrees(math.atan2(direction[2], math.hypot(*direction[:2])))
    if not minimum_elevation - 1e-6 <= elevation <= maximum_elevation + 1e-6:
        raise BalagError("Head-relative direction is outside the measured HRTF elevation coverage.")
    return elevation


class SofaFilters:
    """Candidate libmysofa1.3 C ABI. Complete coefficients and delays stay explicit."""

    def __init__(self, path, sample_rate=48000):
        _guard()
        if type(sample_rate) is not int or sample_rate not in (44100, 48000):
            raise BalagError("Initial SOFA extraction supports explicit44100or48000Hz.")
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size != DATASET["bytes"]:
            raise BalagError("SOFA input is not the declared bounded regular dataset file.")
        if hashlib.sha256(path.read_bytes()).hexdigest() != DATASET["sha256"]:
            raise BalagError("SOFA dataset bytes differ from the pinned filter asset.")
        import ctypes as c
        import ctypes.util

        class FloatArray(c.Structure):
            _fields_ = [
                ("values", c.POINTER(c.c_float)),
                ("elements", c.c_uint),
                ("attributes", c.c_void_p),
            ]

        class Hrtf(c.Structure):
            _fields_ = (
                [(k, c.c_uint) for k in ("I", "C", "R", "E", "N", "M")]
                + [
                    (k, FloatArray)
                    for k in (
                        "ListenerPosition",
                        "ReceiverPosition",
                        "SourcePosition",
                        "EmitterPosition",
                        "ListenerUp",
                        "ListenerView",
                        "DataIR",
                        "DataSamplingRate",
                        "DataDelay",
                    )
                ]
                + [("attributes", c.c_void_p), ("variables", c.c_void_p)]
            )

        name = ctypes.util.find_library("mysofa")
        if not name:
            raise BalagError("libmysofa is unavailable on the audio worker.")
        lib = c.CDLL(name)
        library_paths = {
            Path(line.split()[-1]).resolve()
            for line in Path("/proc/self/maps").read_text().splitlines()
            if "libmysofa.so" in line and line.split()[-1].startswith("/")
        }
        if len(library_paths) != 1:
            raise BalagError("Cannot bind one actual loaded libmysofa binary.")
        library_path = library_paths.pop()
        if not library_path.is_file() or library_path.stat().st_size > 16 * 1024**2:
            raise BalagError("Loaded SOFA library binary is outside the declared bound.")
        float_pointer = c.POINTER(c.c_float)
        int_pointer = c.POINTER(c.c_int)
        lib.mysofa_getversion.argtypes = [int_pointer] * 3
        lib.mysofa_getversion.restype = None
        version = [c.c_int() for _ in range(3)]
        lib.mysofa_getversion(*(c.byref(x) for x in version))
        if [x.value for x in version[:2]] != [1, 3]:
            raise BalagError("Unqualified libmysofa C ABI; the candidate requires1.3.x.")
        lib.mysofa_load.argtypes = [c.c_char_p, int_pointer]
        lib.mysofa_load.restype = c.POINTER(Hrtf)
        lib.mysofa_free.argtypes = [c.POINTER(Hrtf)]
        lib.mysofa_free.restype = None
        lib.mysofa_check.argtypes = [c.POINTER(Hrtf)]
        lib.mysofa_check.restype = c.c_int
        lib.mysofa_getAttribute.argtypes = [c.c_void_p, c.c_char_p]
        lib.mysofa_getAttribute.restype = c.c_char_p
        lib.mysofa_open_no_norm.argtypes = [c.c_char_p, c.c_float, int_pointer, int_pointer]
        lib.mysofa_open_no_norm.restype = c.c_void_p
        lib.mysofa_close.argtypes = [c.c_void_p]
        lib.mysofa_close.restype = None
        for fn in (lib.mysofa_getfilter_float, lib.mysofa_getfilter_float_nointerp):
            fn.argtypes = [
                c.c_void_p,
                c.c_float,
                c.c_float,
                c.c_float,
                float_pointer,
                float_pointer,
                float_pointer,
                float_pointer,
            ]
            fn.restype = None

        def attribute(pointer, key):
            raw = lib.mysofa_getAttribute(pointer, key.encode())
            if raw is None:
                return None
            if len(raw) > 4096:
                raise BalagError("Unbounded SOFA metadata attribute.")
            return raw.decode("utf-8", errors="strict")

        def numbers(arr, maximum):
            if not 0 <= arr.elements <= maximum or arr.elements and not arr.values:
                raise BalagError("Invalid bounded SOFA array geometry.")
            values = [float(arr.values[i]) for i in range(arr.elements)]
            if not all(math.isfinite(x) for x in values):
                raise BalagError("Non-finite SOFA array.")
            return values

        error = c.c_int()
        pointer = lib.mysofa_load(os.fsencode(path), c.byref(error))
        if not pointer or error.value:
            if pointer:
                lib.mysofa_free(pointer)
            raise BalagError("Cannot load the pinned SOFA input; code" + str(error.value))
        try:
            if lib.mysofa_check(pointer) != 0:
                raise BalagError("libmysofa rejects the dataset convention.")
            h = pointer.contents
            if (
                h.I != 1
                or h.C != 3
                or h.R != 2
                or h.E != 1
                or not 1 <= h.M <= 20000
                or not 1 <= h.N <= 8192
                or h.DataIR.elements != h.M * h.R * h.N
                or h.DataIR.elements * 4 > 64 * 1024**2
            ):
                raise BalagError("Unsupported SOFA measurement/receiver/filter bounds.")
            grid = numbers(h.SourcePosition, 60000)
            receivers = numbers(h.ReceiverPosition, 6)
            rates = numbers(h.DataSamplingRate, 1)
            if (
                len(grid) != h.M * 3
                or len(receivers) != 6
                or len(rates) != 1
                or rates[0] != 44100
                or receivers[1] <= 0
                or receivers[4] >= 0
            ):
                raise BalagError("Pinned SOFA grid, ear order or native rate is unexpected.")
            if attribute(h.SourcePosition.attributes, "Type") != "spherical":
                raise BalagError("Expected declared spherical SOFA source positions.")
            units = attribute(h.SourcePosition.attributes, "Units")
            if units is None or [s.strip() for s in units.split(",")] not in (
                ["degree", "degree", "metre"],
                ["degree", "degree", "meter"],
            ):
                raise BalagError("SOFA angular/distance units are unsupported.")
            if attribute(h.ReceiverPosition.attributes, "Type") != "cartesian":
                raise BalagError("Expected Cartesian SOFA ear positions.")
            radii = grid[2::3]
            if min(radii) <= 0 or max(radii) - min(radii) > 1e-5:
                raise BalagError("The initial adapter requires a single measured source radius.")
            self._native_pcm = c.string_at(h.DataIR.values, h.DataIR.elements * 4)
            self._native_length = h.N
            self._grid = [grid[i : i + 3] for i in range(0, len(grid), 3)]
            self.metadata = {
                "contract": "sofa-dataset-observation-v1",
                "dataset": descriptor(),
                "library_version": [x.value for x in version],
                "library_soname": name,
                "library_binary": {
                    "file": library_path.name,
                    "bytes": library_path.stat().st_size,
                    "sha256": hashlib.sha256(library_path.read_bytes()).hexdigest(),
                },
                "adapter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "thread_policy": "single-serial-worker-context",
                "native_sample_rate": rates[0],
                "measurements": h.M,
                "native_filter_frames": h.N,
                "receiver_positions_m": receivers,
                "source_position_type": attribute(h.SourcePosition.attributes, "Type"),
                "source_position_units": attribute(h.SourcePosition.attributes, "Units"),
                "source_grid": self._grid,
                "elevation_coverage_degrees": [min(grid[1::3]), max(grid[1::3])],
                "reference_radius_m": radii[0],
                "listener_view": numbers(h.ListenerView, 3),
                "listener_up": numbers(h.ListenerUp, 3),
                "native_delay_values": numbers(h.DataDelay, 40000),
                "native_delay_units": attribute(h.DataDelay.attributes, "Units"),
                "native_ir_sha256": hashlib.sha256(self._native_pcm).hexdigest(),
                "sofa_convention": attribute(h.attributes, "SOFAConventions"),
                "normalization": False,
                "minimum_phase": False,
                "timing_scope": "Preserve dataset coefficients/delays. Measurement-window origin is not an absolute acoustic flight-time calibration.",
            }
            self.metadata["id"] = digest(self.metadata)
        finally:
            lib.mysofa_free(pointer)
        length = c.c_int()
        error = c.c_int()
        handle = lib.mysofa_open_no_norm(
            os.fsencode(path), float(sample_rate), c.byref(length), c.byref(error)
        )
        if not handle or error.value or not 1 <= length.value <= 8192:
            if handle:
                lib.mysofa_close(handle)
            raise BalagError(
                "Cannot prepare bounded unnormalized SOFA filters; code" + str(error.value)
            )
        self._lib, self._c, self._handle = lib, c, handle
        self.sample_rate, self.frames = sample_rate, length.value
        self.metadata.update(
            extraction_sample_rate=sample_rate,
            extraction_filter_frames=length.value,
            extraction_api="mysofa_open_no_norm",
            returned_delay_units="seconds",
        )
        self.metadata["id"] = digest({k: v for k, v in self.metadata.items() if k != "id"})

    def close(self):
        if getattr(self, "_handle", None):
            self._lib.mysofa_close(self._handle)
            self._handle = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def native_grid_row(self, index):
        if type(index) is not int or not 0 <= index < len(self._grid):
            raise BalagError("SOFA native row index outside the pinned dataset.")
        result = []
        for ear in range(2):
            start = (index * 2 + ear) * self._native_length * 4
            values = array("f")
            values.frombytes(self._native_pcm[start : start + self._native_length * 4])
            result.append(values.tolist())
        return result

    def filter(self, direction, *, interpolate=True):
        if not self._handle:
            raise BalagError("SOFA receiver has been closed.")
        validate_direction(direction, *self.metadata["elevation_coverage_degrees"])
        if type(interpolate) is not bool:
            raise BalagError("SOFA lookup requires an explicit interpolation flag.")
        c = self._c
        left, right = (c.c_float * self.frames)(), (c.c_float * self.frames)()
        dl, dr = c.c_float(), c.c_float()
        radius = self.metadata["reference_radius_m"]
        coordinate = [float(x * radius) for x in direction]
        fn = (
            self._lib.mysofa_getfilter_float
            if interpolate
            else self._lib.mysofa_getfilter_float_nointerp
        )
        fn(self._handle, *coordinate, left, right, c.byref(dl), c.byref(dr))
        result = {
            "contract": "sofa-filter-lookup-v1",
            "dataset_sha256": DATASET["sha256"],
            "sample_rate": self.sample_rate,
            "frames": self.frames,
            "query_head_direction_unit": list(direction),
            "query_position_m": coordinate,
            "interpolate": interpolate,
            "normalization": False,
            "minimum_phase": False,
            "coefficients": [list(left), list(right)],
            "delays_seconds": [dl.value, dr.value],
        }
        if not all(math.isfinite(x) for ear in result["coefficients"] for x in ear) or any(
            not math.isfinite(x) or not 0 <= x <= 0.1 for x in result["delays_seconds"]
        ):
            raise BalagError("Invalid finite SOFA filter coefficients or delay.")
        result["id"] = digest(result)
        return result
