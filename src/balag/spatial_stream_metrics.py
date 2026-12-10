"""Bounded received-energy observations with an explicit global window method."""

import math

from .errors import BalagError

RATE = 48000
EDGES = [0, 200, 1000, 5000, RATE / 2]
METHOD = "Global48000frame rectangular FFT windows; partial edge windows use their actual length; sum disjoint-bin Parseval energies weighted by frame count."


def measure(values, first_frame):
    from .spatial_binaural import _guard

    _guard()
    import numpy as np

    if (type(first_frame) is not int or first_frame < 0 or values.ndim != 2 or values.shape[1] != 2
            or not 1 <= len(values) <= 96000 or not np.isfinite(values).all()):
        raise BalagError("Streaming observations require one bounded finite stereo interval.")
    windows = []
    start = 0
    while start < len(values):
        end = min(len(values), start + RATE - (first_frame + start) % RATE)
        x = values[start:end].astype(np.float64)
        spectrum = np.fft.rfft(x, axis=0)
        power = np.abs(spectrum) ** 2
        weights = np.full(len(power), 2.0)
        weights[0] = 1
        if len(x) % 2 == 0:
            weights[-1] = 1
        power *= weights[:, None] / len(x)
        hz = np.fft.rfftfreq(len(x), 1 / RATE)
        bands = []
        for index, (low, high) in enumerate(zip(EDGES, EDGES[1:])):
            mask = (hz >= low) & ((hz <= high) if index == 3 else (hz < high))
            bands.append(np.sum(power[mask], axis=0).tolist())
        windows.append({"file_frames": [first_frame + start, first_frame + end],
                        "sum_squares": np.sum(x * x, axis=0).tolist(),
                        "sample_peak": np.max(np.abs(x), axis=0).tolist(), "band_sum_squares": bands})
        start = end
    return {"contract": "spatial-window-energies-v1", "windows": windows}


def _rows(records):
    result, previous = [], None
    for record in records:
        if not isinstance(record, dict) or record.get("contract") != "spatial-window-energies-v1":
            raise BalagError("Invalid streaming receiver statistics contract.")
        windows = record.get("windows")
        if not isinstance(windows, list) or not 1 <= len(windows) <= 601:
            raise BalagError("Streaming receiver statistics require bounded window records.")
        for row in windows:
            if not isinstance(row, dict):
                raise BalagError("Streaming receiver window must be an object.")
            interval = row.get("file_frames")
            if (not isinstance(interval, list) or len(interval) != 2 or any(type(v) is not int for v in interval)
                    or not 0 <= interval[0] < interval[1] or interval[1] - interval[0] > RATE
                    or interval[0] // RATE != (interval[1] - 1) // RATE
                    or previous is not None and interval[0] != previous):
                raise BalagError("Streaming receiver windows have a gap/overlap or wrong global interval.")
            bands = row.get("band_sum_squares")
            if not isinstance(bands, list) or len(bands) != 4:
                raise BalagError("Streaming receiver requires all four spectral bands.")
            for name, values in (("energy", row.get("sum_squares")), ("peak", row.get("sample_peak")),
                                 *(('band energy', v) for v in bands)):
                if (not isinstance(values, list) or len(values) != 2
                        or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values)):
                    raise BalagError("Invalid finite nonnegative received " + name + ".")
            for ear in range(2):
                energy = row["sum_squares"][ear]
                if (abs(math.fsum(b[ear] for b in bands) - energy) > max(1e-12, energy * 1e-8)
                        or energy > row["sample_peak"][ear] ** 2 * (interval[1] - interval[0]) + max(1e-12, energy * 1e-8)):
                    raise BalagError("Streaming band/total energy or sample-peak bounds are inconsistent.")
            previous = interval[1]
            result.append(row)
            if len(result) > 601:
                raise BalagError("Streaming receiver exceeds601bounded spectral windows.")
    if not result:
        raise BalagError("Streaming receiver statistics cannot be empty.")
    return result


def _combine(rows):
    frames = rows[-1]["file_frames"][1] - rows[0]["file_frames"][0]
    energy = [math.fsum(r["sum_squares"][ear] for r in rows) / frames for ear in range(2)]
    bands = []
    for index, bounds in enumerate(zip(EDGES, EDGES[1:])):
        e = [math.fsum(r["band_sum_squares"][index][ear] for r in rows) / frames for ear in range(2)]
        valid = min(e) > 1e-18
        bands.append({"hz": list(bounds), "ear_rms": [math.sqrt(v) for v in e],
                      "rms_balance_db_left_minus_right": 10 * math.log10(e[0] / e[1]) if valid else None,
                      "balance_valid": valid,
                      "unavailable_reason": None if valid else "one-or-both-ears-below-energy-floor"})
    return {"contract": "received-digital-ear-levels-v2", "ear_rms": [math.sqrt(v) for v in energy],
            "ear_sample_peak": [max(r["sample_peak"][ear] for r in rows) for ear in range(2)],
            "bands": bands, "band_method": METHOD,
            "scope": "Digital levels/windowed spectra; no music ITD, acoustic SPL or perceived direction."}


def combine(records, *, expected_frames=None):
    rows = _rows(records)
    if expected_frames is not None and [rows[0]["file_frames"][0], rows[-1]["file_frames"][1]] != expected_frames:
        raise BalagError("Streaming receiver statistics do not cover the declared complete output.")
    return _combine(rows)


def display_windows(records, *, max_windows=120):
    if type(max_windows) is not int or not 1 <= max_windows <= 120:
        raise BalagError("Streaming receiver time-view budget must be1..120windows.")
    rows = _rows(records)
    first, last = rows[0]["file_frames"][0], rows[-1]["file_frames"][1]
    stride = max(1, math.ceil((last - first) / RATE / max_windows)) * RATE
    groups = []
    for row in rows:
        group = (row["file_frames"][0] - first) // stride
        if group == len(groups):
            groups.append([])
        groups[-1].append(row)
    result = []
    for group in groups:
        value = _combine(group)
        result.append({"file_frames": [group[0]["file_frames"][0], group[-1]["file_frames"][1]],
                       "ear_rms": value["ear_rms"], "ear_sample_peak": value["ear_sample_peak"],
                       "band_ear_rms": [b["ear_rms"] for b in value["bands"]]})
    return result
