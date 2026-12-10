"""Remote finite early-room impulse responses and receiver-conditioned metrics."""

from contextlib import nullcontext
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import sys

from .errors import BalagError
from .project import digest
from .spatial_binaural import _guard
from .spatial_room_scene import PROBE_AMPLITUDE, RIR_SECONDS, normalize, planned_paths
from .spatial_static import _wave


def identity():
    names = ("spatial_room_response.py", "spatial_room_scene.py", "spatial_room_geometry.py",
             "spatial_geometry.py", "spatial_objects.py", "spatial_binaural.py",
             "spatial_sofa.py", "spatial_static.py")
    files = {n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names}
    return {"contract": "early-room-response-implementation-v1", "files_sha256": files, "id": digest(files)}


def response_key(record):
    """Content identity independent of musical source/labels/output filenames."""
    pose = {"position_m": record["pose"]["position_m"]}
    if record["receiver_kind"] == "measured_head":
        pose["orientation_degrees"] = record["pose"]["orientation_degrees"]
    metadata = record["filter_metadata"]
    return digest({
        "contract": "early-room-response-content-v1", "implementation": record["implementation"]["id"],
        "source_position_m": record["source_position_m"], "pose": pose,
        "room": record["room"], "receiver": record["receiver"],
        "filter_metadata_id": metadata["id"] if metadata else None,
        "path_filters": {p["id"]: p["filter"]["id"] if p["filter"] else None for p in record["paths"]},
        "impulse_amplitude": record["impulse_amplitude"], "sample_rate": record["sample_rate"],
        "frames": record["frames"], "pcm_sha256": record["pcm_sha256"], "runtime": record["runtime"],
    })


def response_metrics(combined, direct, reflected, *, sample_rate=48000, complete=True):
    _guard()
    import numpy as np

    if (type(complete) is not bool or type(sample_rate) is not int or sample_rate != 48000 or not 1 <= len(combined) <= 14400
            or combined.ndim != 2 or combined.shape[1] != 2
            or direct.shape != combined.shape or reflected.shape != combined.shape
            or any(x.dtype.kind != "f" or x.dtype.itemsize not in (4, 8) for x in (combined, direct, reflected))
            or not all(np.isfinite(x).all() and np.max(np.abs(x)) <= 10000
                       for x in (combined, direct, reflected))):
        raise BalagError("Invalid bounded early-response measurement geometry.")
    combined, direct, reflected = (x.astype(np.float64, copy=False) for x in (combined, direct, reflected))
    rows = []
    transfer = np.fft.rfft(combined / PROBE_AMPLITUDE, axis=0)
    hz = np.fft.rfftfreq(len(combined), 1 / sample_rate)
    for ear in range(2):
        x = combined[:, ear]
        peak = float(np.max(np.abs(x)))
        energy = float(np.dot(x, x))
        direct_energy = float(np.dot(direct[:, ear], direct[:, ear]))
        reflected_energy = float(np.dot(reflected[:, ear], reflected[:, ear]))
        onset, early, late, pre = None, None, None, None
        reason = "truncated-response" if not complete else "silent-response" if peak == 0 else None
        if peak > 0:
            onset = int(np.flatnonzero(np.abs(x) > peak * 1e-4)[0])
            split = min(len(x), onset + round(sample_rate * .08))
            early = float(np.dot(x[onset:split], x[onset:split]))
            late = float(np.dot(x[split:], x[split:]))
            pre = float(np.dot(x[:onset], x[:onset]))
            if reason is None and early <= 0:
                reason = "no-early-energy"
            elif reason is None and late <= 0:
                reason = "no-late-energy"
        ratio_reason = "truncated-response" if not complete else "no-direct-energy" if direct_energy <= 0 else "no-reflected-energy" if reflected_energy <= 0 else None
        bands = []
        for index, (lo, hi) in enumerate(((0, 200), (200, 1000), (1000, 5000), (5000, 24000))):
            mask = (hz >= lo) & ((hz <= hi) if index == 3 else (hz < hi))
            magnitude = float(np.sqrt(np.mean(np.abs(transfer[mask, ear]) ** 2)))
            bands.append({"hz": [lo, hi], "relative_transfer_magnitude_rms": magnitude if complete else None,
                          "valid": complete, "unavailable_reason": None if complete else "truncated-response"})
        rows.append({
            "sample_peak": peak, "total_energy": energy, "direct_energy": direct_energy,
            "reflected_sum_energy": reflected_energy,
            "combined_interference_energy": energy - direct_energy - reflected_energy,
            "threshold_onset_frame": onset, "early80ms_energy": early,
            "late_energy": late, "pre_onset_energy": pre,
            "c80_db": None if reason else 10 * (math.log10(early) - math.log10(late)),
            "c80_unavailable_reason": reason,
            "isolated_direct_to_reflected_energy_db": None if ratio_reason else 10 * (math.log10(direct_energy) - math.log10(reflected_energy)),
            "direct_reflected_unavailable_reason": ratio_reason,
            "transfer_bands": bands,
            "decay": {name: {"seconds": None, "unavailable_reason": "finite-first-order-model-no-qualified-diffuse-decay"}
                      for name in ("edt", "t20", "t30")},
        })
    return {
        "contract": "finite-room-response-observation-v1", "complete_response": complete,
        "frames": len(combined), "sample_rate": sample_rate, "channels": rows,
        "clarity_method": "Per-channel threshold onset at1e-4of actual peak; first80ms versus remaining capture, excluding pre-onset energy.",
        "component_method": "Actual isolated direct and coherently summed reflected components; combined cross-energy retained.",
        "transfer_method": "RMS magnitude of FFT transfer bins, divided by known1/64probe amplitude; no smoothing or filter-level normalization.",
        "scope": "Finite early-response digital quantities and relative transfer; no qualified diffuse decay, calibrated SPL or ISO physical-room measurement.",
    }


def assemble(paths, filters, *, kind, sample_rate=48000, frames=14400):
    """Keep directional paths through decode; use actual finite fractional FIRs."""
    _guard()
    import numpy as np

    if kind not in ("measured_head", "omnidirectional_pressure") or sample_rate != 48000 or frames != 14400:
        raise BalagError("Unknown finite early-response receiver geometry.")
    direct = np.zeros((frames, 2), dtype=np.float64)
    reflected = np.zeros_like(direct)
    rows = []
    for path in paths:
        row = dict(path)
        if not path["active"]:
            row.update(filter=None, filter_unavailable_reason="zero-wall-reflection-coefficient", support_frames=None)
            rows.append(row)
            continue
        if kind == "measured_head":
            selected = filters[path["id"]]
            if selected["delays_seconds"] != [0, 0]:
                raise BalagError("Early measured-head path requires zero explicit dataset delay.")
            coefficients = np.asarray(selected["coefficients"], dtype=np.float64).T
            delay = path["direct_referenced_excess_flight_seconds"] * sample_rate
            row.update(filter=selected, filter_unavailable_reason=None)
        else:
            coefficients = np.ones((1, 2), dtype=np.float64)
            delay = path["geometric_flight_seconds"] * sample_rate
            row.update(filter=None, filter_unavailable_reason="omnidirectional-pressure-no-head-filter")
        base = math.floor(delay)
        fraction = delay - base
        support_end = base + len(coefficients) + (1 if fraction else 0)
        if support_end > frames:
            raise BalagError("Finite room path/filter support exceeds the declared capture.")
        target = direct if path["id"] == "direct" else reflected
        for start, weight in ((base, 1 - fraction), (base + 1, fraction)):
            if weight:
                target[start:start + len(coefficients)] += coefficients * path["gain"] * PROBE_AMPLITUDE * weight
        row.update(delay_frames=delay, support_frames=[base, support_end],
                   fractional_delay="linear-two-tap-fir-v1")
        rows.append(row)
    # Publish actual float32 components first; combined pressure uses their sum.
    direct = direct.astype(np.float32)
    reflected = reflected.astype(np.float32)
    combined = (direct.astype(np.float64) + reflected.astype(np.float64)).astype(np.float32)
    if not all(np.isfinite(x).all() for x in (direct, reflected, combined)):
        raise BalagError("Non-finite early-room response.")
    return combined, direct, reflected, rows


def render_response(scene, source_id, pose_id, sofa_path, output, *, kind="measured_head"):
    _guard()
    value = normalize(scene)
    source = next((s for s in value["sources"] if s["id"] == source_id), None)
    pose = next((p for p in value["poses"] if p["id"] == pose_id), None)
    if source is None or pose is None or kind not in ("measured_head", "omnidirectional_pressure"):
        raise BalagError("Unknown early-response source/pose/receiver.")
    output = Path(output)
    direct_path = output.with_name(output.stem + ".direct.wav")
    reflected_path = output.with_name(output.stem + ".reflected.wav")
    receipt_path = output.with_suffix(".receipt.json")
    if any(p.exists() or p.is_symlink() for p in (output, direct_path, reflected_path, receipt_path)):
        raise BalagError("Early-response outputs must all be new files.")
    from .runtime import audio_job
    from .spatial_sofa import SofaFilters

    with audio_job():
        import numpy as np

        paths = planned_paths(value, source, pose)
        context = SofaFilters(sofa_path) if kind == "measured_head" else nullcontext(None)
        with context as receiver:
            filters = {p["id"]: receiver.filter(p["receiver_direction"]["head_direction_unit"])
                       for p in paths if p["active"]} if receiver else {}
            metadata = receiver.metadata if receiver else None
        combined, direct, reflected, records = assemble(paths, filters, kind=kind)
        observed = response_metrics(combined.astype(np.float64), direct.astype(np.float64),
                                    reflected.astype(np.float64), complete=True)
        tail = float(np.max(np.abs(combined[-128:])))
        if tail > 1e-7:
            raise BalagError("Early response has a nonquiet retained ending.")
        pcm = _wave(output, combined, 48000)
        _wave(direct_path, direct, 48000)
        _wave(reflected_path, reflected, 48000)
    record = {
        "contract": "spatial-early-room-response-v1", "implementation": identity(),
        "scene_id": digest(value), "source_id": source_id, "pose_id": pose_id,
        "source_position_m": source["position_m"], "pose": pose, "room": value["room"],
        "receiver_kind": kind, "receiver": value["receiver"] if kind == "measured_head" else {
            "kind": "omnidirectional_pressure", "timing_policy": "absolute-geometric-flight-v1",
            "channel_policy": "duplicate-pressure-in-stereo-for-artifact-compatibility"},
        "input_kind": "owned-procedural-impulse", "impulse_amplitude": PROBE_AMPLITUDE,
        "sample_rate": 48000, "channels": 2, "frames": round(48000 * RIR_SECONDS),
        "channel_labels": ["left-ear", "right-ear"] if kind == "measured_head" else ["pressure", "duplicate-pressure"],
        "filter_metadata": metadata, "paths": records, "observed": observed,
        "pcm_sha256": pcm, "file_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "components": {name: {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                              "bytes": path.stat().st_size}
                       for name, path in (("direct", direct_path), ("reflected", reflected_path))},
        "tail_sample_peak": tail, "runtime": {"numpy": importlib.metadata.version("numpy"), "python": sys.version},
        "scope": "Finite first-order relative-pressure response. Head timing is direct-referenced excess flight plus untrimmed measurement-window HRIR; omni uses absolute r/c. No diffuse decay/SPL/device/Atmos claim.",
    }
    record["response_id"] = response_key(record)
    record["id"] = digest(record)
    with receipt_path.open("x") as stream:
        stream.write(json.dumps(record, indent=2, allow_nan=False) + "\n")
    return record
