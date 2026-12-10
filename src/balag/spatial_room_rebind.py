"""Explicit, native-free reuse of verified finite model-generated room responses.

Callers supply their resolved runtime/filter metadata. Comparing saved values to
those arguments does not itself establish the runtime of a future audio worker.
"""

from copy import deepcopy
from array import array
import hashlib
import json
import math
from pathlib import Path
import shutil
import struct
import sys
import tempfile

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest
from .spatial_room_response import identity as response_identity, response_key
from .spatial_room_scene import normalize, planned_paths, PROBE_AMPLITUDE

CONTRACT = "spatial-room-response-rebind-v1"
MAX_RECEIPT = 512 * 1024


def identity():
    files = {name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
             for name in ("spatial_room_rebind.py", "spatial_room_report.py", "bounded_io.py")}
    value = {"files_sha256": files, "response_implementation": response_identity()}
    return {"contract": "spatial-room-rebind-implementation-v1", **value, "id": digest(value)}


def _scene(value):
    return normalize(read_json(value) if isinstance(value, (str, Path)) else value)


def _selected(scene, source_id, pose_id):
    source = next((row for row in scene["sources"] if row["id"] == source_id), None)
    pose = next((row for row in scene["poses"] if row["id"] == pose_id), None)
    if source is None or pose is None:
        raise BalagError("Room response rebind needs an existing source and pose in each scene.")
    return source, pose


def _sealed(value):
    return isinstance(value, dict) and value.get("id") == digest({k: v for k, v in value.items() if k != "id"})


def _pcm(files, record):
    """Passive inspection of three bounded retained files, without filtering."""
    rows = {}
    for name, raw in files.items():
        values = array("f")
        values.frombytes(raw[56:])
        if sys.byteorder != "little":
            values.byteswap()
        if len(values) != 28800 or any(not math.isfinite(x) or abs(x) > 10000 for x in values):
            raise BalagError("Room response contains nonfinite or out-of-contract PCM.")
        rows[name] = values
    combined = rows["response.wav"]
    if (max(abs(x) for x in combined[-256:]) != record["tail_sample_peak"]
            or any(struct.unpack("<f", struct.pack("<f", a + b))[0] != c
                   for a, b, c in zip(rows["response.direct.wav"], rows["response.reflected.wav"], combined))):
        raise BalagError("Room response components/tail differ from the retained combined PCM.")


def _paths(record, scene, source, pose):
    planned = planned_paths(scene, source, pose)
    rows = record.get("paths")
    if not isinstance(rows, list) or len(rows) != len(planned):
        raise BalagError("Room response path inventory differs from its declared geometry.")
    head = record["receiver_kind"] == "measured_head"
    for actual, expected in zip(rows, planned):
        if not isinstance(actual, dict) or any(actual.get(k) != v for k, v in expected.items()):
            raise BalagError("Room response path geometry differs from its source scene.")
        if not expected["active"]:
            if actual.get("filter") is not None or actual.get("support_frames") is not None:
                raise BalagError("Inactive room paths cannot carry a filter or support.")
            continue
        if head:
            selected = actual.get("filter")
            if (not _sealed(selected) or selected.get("contract") != "sofa-filter-lookup-v1"
                    or selected.get("dataset_sha256") != scene["receiver"]["dataset_sha256"]
                    or selected.get("sample_rate") != 48000 or selected.get("frames") != 558
                    or selected.get("query_head_direction_unit") != expected["receiver_direction"]["head_direction_unit"]
                    or selected.get("interpolate") is not True or selected.get("normalization") is not False
                    or selected.get("minimum_phase") is not False or selected.get("delays_seconds") != [0, 0]):
                raise BalagError("Room response directional filters differ from the declared receiver.")
            coefficients = selected.get("coefficients")
            if (not isinstance(coefficients, list) or len(coefficients) != 2
                    or any(not isinstance(ear, list) or len(ear) != 558
                           or any(type(x) not in (int, float) or not math.isfinite(x) for x in ear)
                           for ear in coefficients)):
                raise BalagError("Room response requires bounded finite directional coefficients.")
            delay = expected["direct_referenced_excess_flight_seconds"] * 48000
            length = 558
        else:
            if actual.get("filter") is not None:
                raise BalagError("Pressure-probe responses cannot carry head filters.")
            delay, length = expected["geometric_flight_seconds"] * 48000, 1
        start = math.floor(delay)
        end = start + length + (1 if delay != start else 0)
        if (actual.get("delay_frames") != delay or actual.get("support_frames") != [start, end]
                or actual.get("fractional_delay") != "linear-two-tap-fir-v1" or end > 14400):
            raise BalagError("Room response delay/support differs from its declared timing policy.")
    return planned


def _load(path, origin_scene, target_scene, source_id, pose_id, runtime, metadata):
    from .authoring import _directory
    from .spatial_room_report import inspect_response
    from .spatial_sofa import descriptor

    path = Path(path).absolute()
    _directory(path.parent)
    before = read_regular(path, MAX_RECEIPT)
    record = read_json(path, MAX_RECEIPT)
    if (record.get("contract") != "spatial-early-room-response-v1" or not _sealed(record)
            or record.get("implementation") != response_identity()
            or record.get("sample_rate") != 48000 or record.get("channels") != 2
            or record.get("frames") != 14400 or record.get("impulse_amplitude") != PROBE_AMPLITUDE
            or record.get("input_kind") != "owned-procedural-impulse"
            or record.get("receiver_kind") not in ("measured_head", "omnidirectional_pressure")
            or record.get("observed", {}).get("complete_response") is not True
            or type(record.get("tail_sample_peak")) not in (int, float)
            or not 0 <= record["tail_sample_peak"] <= 1e-7):
        raise BalagError("Room rebind requires a complete current model-generated response.")
    if (not isinstance(runtime, dict) or set(runtime) != {"numpy", "python"}
            or any(not isinstance(v, str) or not 1 <= len(v) <= 512 for v in runtime.values())
            or record.get("runtime") != runtime):
        raise BalagError("Room response runtime differs from the explicitly resolved runtime.")
    head = record["receiver_kind"] == "measured_head"
    if head and (not _sealed(metadata) or metadata.get("dataset") != descriptor()
                 or metadata.get("adapter_sha256") != response_identity()["files_sha256"]["spatial_sofa.py"]
                 or metadata.get("extraction_sample_rate") != 48000
                 or metadata.get("extraction_filter_frames") != 558
                 or metadata.get("normalization") is not False or metadata.get("minimum_phase") is not False
                 or metadata.get("extraction_api") != "mysofa_open_no_norm"
                 or metadata.get("returned_delay_units") != "seconds"):
        raise BalagError("Room rebind needs explicitly resolved pinned receiver/filter metadata.")
    if (not head and metadata is not None) or record.get("filter_metadata") != metadata:
        raise BalagError("Room response filter metadata differs from the explicitly resolved receiver.")
    origin, target = _scene(origin_scene), _scene(target_scene)
    old_source, old_pose = _selected(origin, record.get("source_id"), record.get("pose_id"))
    new_source, new_pose = _selected(target, source_id, pose_id)
    receiver = origin["receiver"] if head else {
        "kind": "omnidirectional_pressure", "timing_policy": "absolute-geometric-flight-v1",
        "channel_policy": "duplicate-pressure-in-stereo-for-artifact-compatibility"}
    if (record.get("scene_id") != digest(origin) or record.get("source_position_m") != old_source["position_m"]
            or record.get("pose") != old_pose or record.get("room") != origin["room"]
            or record.get("receiver") != receiver
            or record.get("channel_labels") != (["left-ear", "right-ear"] if head else ["pressure", "duplicate-pressure"])):
        raise BalagError("Room response differs from its original scene/source/receiver binding.")
    _paths(record, origin, old_source, old_pose)
    if (old_source["position_m"] != new_source["position_m"] or old_pose["position_m"] != new_pose["position_m"]
            or origin["room"] != target["room"]
            or head and (origin["receiver"] != target["receiver"]
                         or old_pose["orientation_degrees"] != new_pose["orientation_degrees"])):
        raise BalagError("Room rebind changes physical geometry, wall properties or receiver semantics.")
    if record.get("response_id") != response_key(record):
        raise BalagError("Room response content identity differs from its sealed physical response.")
    inspect_response(path)
    files = {"response.wav": read_regular(path.with_name(path.name.removesuffix(".receipt.json") + ".wav"), 128 * 1024)}
    for name in ("direct", "reflected"):
        component = record["components"][name]
        raw = read_regular(path.parent / component["file"], 128 * 1024)
        if len(raw) != component["bytes"] or hashlib.sha256(raw).hexdigest() != component["sha256"]:
            raise BalagError("Room component changed during explicit rebinding.")
        files["response." + name + ".wav"] = raw
    if (hashlib.sha256(files["response.wav"]).hexdigest() != record["file_sha256"]
            or read_regular(path, MAX_RECEIPT) != before):
        raise BalagError("Room response changed during explicit rebinding.")
    _pcm(files, record)
    binding = {"contract": CONTRACT, "implementation": identity(),
        "origin": {"receipt_id": record["id"], "scene_id": record["scene_id"],
                   "source_id": record["source_id"], "pose_id": record["pose_id"]},
        "target": {"scene_id": digest(target), "source_id": source_id, "pose_id": pose_id},
        "response_id": record["response_id"], "runtime_id": digest(runtime),
        "filter_metadata_id": metadata["id"] if metadata else None,
        "scope": "Exact saved physical/receiver/filter/runtime semantics and response bytes; caller resolves actual worker runtime. No new DSP or device qualification."}
    binding["id"] = digest(binding)
    return record, target, new_source, new_pose, files, binding


def plan(path, origin_scene, target_scene, source_id, pose_id, *, expected_runtime, expected_filter_metadata):
    """Validate the actual saved response and return a sealed semantic-reuse plan."""
    return _load(path, origin_scene, target_scene, source_id, pose_id,
                 expected_runtime, expected_filter_metadata)[-1]


def rebind(path, origin_scene, target_scene, source_id, pose_id, output, *, expected_runtime,
           expected_filter_metadata, expected_plan_id):
    """Publish a new response bundle with unchanged PCM and explicit provenance."""
    from .authoring import _directory, _publish_new

    record, target, source, pose, files, binding = _load(
        path, origin_scene, target_scene, source_id, pose_id, expected_runtime, expected_filter_metadata)
    if binding["id"] != expected_plan_id:
        raise BalagError("Room rebind plan is stale; inspect the same saved response before publishing.")
    output = Path(output).absolute()
    _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise BalagError("Room rebind output must be a new directory; original evidence is retained.")
    revised = deepcopy(record)
    revised.update(scene_id=digest(target), source_id=source_id, pose_id=pose_id,
                   source_position_m=source["position_m"], pose=pose, rebind=binding)
    # Omni head angles affect only the displayed unused local directions, not its
    # physical response. Measured-head angles were required to match exactly.
    for actual, planned in zip(revised["paths"], planned_paths(target, source, pose)):
        actual.update(planned)
    for name in ("direct", "reflected"):
        revised["components"][name]["file"] = "response." + name + ".wav"
    if response_key(revised) != record["response_id"]:
        raise BalagError("Rebinding would change the physical response content identity.")
    revised["id"] = digest({k: v for k, v in revised.items() if k != "id"})
    raw = (json.dumps(revised, indent=2, allow_nan=False) + "\n").encode()
    if len(raw) > MAX_RECEIPT:
        raise BalagError("Rebound response receipt exceeds its existing512KiB bound.")
    stage = Path(tempfile.mkdtemp(prefix=".room-rebind-", dir=output.parent))
    try:
        for name, data in {**files, "response.receipt.json": raw}.items():
            with (stage / name).open("xb") as stream:
                stream.write(data)
        from .spatial_room_report import inspect_response
        inspect_response(stage / "response.receipt.json")
        _publish_new(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {"contract": CONTRACT, "plan_id": binding["id"], "response_id": revised["response_id"],
            "receipt_id": revised["id"], "output": str(output), "execution": "no_dsp"}
