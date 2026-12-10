"""Closed, source-component-bound master chunks and verified predecessor state.

Inspection verifies bytes and declared producer bindings, not a replay of DSP.
New processing always requires the current exact core implementation. Existing
exports retain their original engine; a supplied state JSON alone is not input.
"""

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re
import struct

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest
from . import spatial_master as core
from .spatial_field_wave import header as field_header, inspect as field_wave

MAX_BYTES = 32 * 1024**2
MAX_METADATA = 512 * 1024
MAX_FRAMES = 384000
HISTORY = 557
FILES = {"plan.json", "field-proof.json", "input-field.wav", "predecessor.json",
         "state-in.json", "state-out.json", "speakers.wav", "prefix.f32", "tail.f32"}
CONTRACT = "spatial-master-stage-v1"
PLAN = "spatial-master-stage-plan-v1"


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def fact(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def file_fact(path):
    from . import jobs
    path = Path(path)
    # A fresh original-zero stream has no preceding speaker frames. Keep the
    # ordinary job's nonempty-file rule intact; only this typed role permits0.
    if path.name == "prefix.f32":
        return fact(read_regular(path, HISTORY*48))
    return jobs._hash_file(path, maximum=MAX_METADATA if path.name.endswith(".json") else MAX_BYTES)


def seal(value):
    return {**value, "id": digest(value)}


def _unseal(value, contract):
    if (not isinstance(value, dict) or value.get("contract") != contract
            or value.get("id") != digest({k: v for k, v in value.items() if k != "id"})):
        raise BalagError("Invalid sealed master-stage contract: " + contract)
    return value


def implementation():
    names = ("spatial_master_stage.py", "spatial_master_stage_render.py", "spatial_field_wave.py",
             "spatial_media.py", "bounded_io.py", "authoring.py")
    files = {n: hashlib.sha256(read_regular(Path(__file__).parent / n, 2*1024**2)).hexdigest() for n in names}
    value = {"contract": "spatial-master-stage-implementation-v1", "core": core.implementation(), "files_sha256": files}
    return seal(value)


def speaker_header(frames, profile=None):
    """Legacy5.1 mask or declared12-channel order without an inferred WAV mask."""
    count = len(core.channels(profile))
    raw = bytearray(field_header(frames, count, channel_mask=0))
    if count == 6:
        struct.pack_into("<I", raw, 40, 0x60F)
    return bytes(raw)


def speaker_info(path, frames, profile=None):
    from .spatial_media import wave_info
    raw = read_regular(path, MAX_BYTES)
    count = len(core.channels(profile))
    prefix = speaker_header(frames, profile)
    if raw[:len(prefix)] != prefix:
        raise BalagError("Master speakers require exact declared final-layout float32 geometry.")
    observed = wave_info(path, sample_rate=48000, frames=frames, channels=count)
    if fact(raw) != {k: observed[k] for k in ("bytes", "sha256")}:
        raise BalagError("Master speaker WAV changed during inspection.")
    peak = 0.0
    for frame in struct.iter_unpack("<"+str(count)+"f", raw[len(prefix):]):
        if any(not math.isfinite(x) for x in frame) or frame[3] != 0:
            raise BalagError("Master speaker PCM must be finite with exactly silent LFE.")
        peak = max(peak, max(abs(x) for x in frame))
    if not peak < 10**(-1/20):
        raise BalagError("Master speaker PCM exceeds the fixed sample-headroom bound.")
    return {**observed, "channel_mask": 0x60F if count == 6 else 0,
            "channel_labels": core.channels(profile), "sample_peak": peak}


def _history(path, frames, profile=None):
    count = len(core.channels(profile))
    raw = read_regular(path, HISTORY*count*4)
    if len(raw) != frames*count*4:
        raise BalagError("Master speaker history has different actual original-clock geometry.")
    for row in struct.iter_unpack("<"+str(count)+"f", raw):
        if row[3] != 0 or any(not math.isfinite(x) or abs(x) >= 10**(-1/20) for x in row):
            raise BalagError("Master speaker history contains invalid PCM.")
    return raw


def _selection(value, available):
    result = list(available) if value is None else value
    if (not isinstance(result, list) or len(result) != 2 or any(type(f) is not int for f in result)
            or not available[0] <= result[0] < result[1] <= available[1]
            or result[1]-result[0] > MAX_FRAMES):
        raise BalagError("Master stage requires a nonempty original-clock selection within its saved field and8second chunk bound.")
    return deepcopy(result)


def _field_proof(receipt, plan):
    return seal({"contract": "spatial-master-field-component-v1", "receipt": receipt, "plan": plan})


def source_chain_id(receipt, plan):
    manifest = plan["processed_source_manifest"]
    return digest({"source_id":plan["source_id"], "scene_id":plan["scene_id"], "pose_id":plan["profile"]["pose_id"],
                   "source_renderer":manifest["source_implementation"]["identity"], "source_runtime":manifest["source_runtime"],
                   "field_renderer":receipt["implementation"], "field_runtime":receipt["runtime"],
                   "encoding":plan["encoding"], "control_quantum_frames":plan["work"]["control_quantum_frames"]})


def plan(field, profile, *, output_frames=None, predecessor=None, predecessor_id=None, max_bytes=131072):
    from .spatial_field_stream_export import read_export as field_read
    from .authoring import _directory
    profile = core.normalize(read_json(profile, 16384) if isinstance(profile, (str, Path)) else profile)
    field_record, field_plan = field_read(field)
    if field_record["contract"] != "spatial-processed-field-export-v1":
        raise BalagError("Master stages initially require a genuine processed-output field export.")
    first, last = _selection(output_frames, field_plan["profile"]["output_frames"])
    chain = source_chain_id(field_record, field_plan)
    source = core.binding({"source_id": field_plan["source_id"], "scene_id": field_plan["scene_id"],
                           "pose_id": field_plan["profile"]["pose_id"], "layout_id": core.layout(profile)["id"]}, profile)
    if first == 0:
        if predecessor is not None or predecessor_id is not None:
            raise BalagError("Original-zero master processing cannot invent a predecessor.")
        state = core.initial_state(profile, source)
        state_file = fact(encoded(state))
        parent = {"contract": "spatial-master-predecessor-v1", "export_id": None, "receipt": None}
        prefix = fact(b"")
    else:
        if predecessor is None or not isinstance(predecessor_id, str) or re.fullmatch(r"[a-f0-9]{64}", predecessor_id) is None:
            raise BalagError("Late master processing requires a complete predecessor export and its expected external ID.")
        record, previous = read_export(predecessor)
        if record["id"] != predecessor_id:
            raise BalagError("Master predecessor differs from its expected external export ID.")
        if previous["source_chain_id"] != chain:
            raise BalagError("Master predecessor uses a different source/field producer or runtime chain.")
        state = read_json(_directory(predecessor) / "state-out.json", MAX_METADATA)
        core.validate_state(state, profile, source)  # Current engine only for new processing.
        if previous["output_original_frames"][1] != first:
            raise BalagError("Master predecessor does not end at the next original frame.")
        state_file = record["files"]["state-out.json"]
        parent = {"contract": "spatial-master-predecessor-v1", "export_id": predecessor_id, "receipt": record}
        prefix = record["files"]["tail.f32"]
    proof = _field_proof(field_record, field_plan)
    value = seal({"contract": PLAN, "implementation": implementation(), "profile": profile, "profile_id": digest(profile),
                  "source_binding": source, "source_chain_id": chain, "layout": core.layout(profile), "output_original_frames": [first, last],
                  "source_field_frames": field_plan["profile"]["output_frames"], "field_export_id": field_record["id"],
                  "field_proof_id": proof["id"], "field_file": field_record["files"]["field.wav"],
                  "predecessor_id": predecessor_id, "state_in_id": state["id"], "state_in_file": state_file,
                  "prefix_file": prefix, "predecessor_file": fact(encoded(parent)),
                  "policy": core.policy(profile), "scope": "Bound source-field component and verified predecessor; no DSP or final headphone/consumer acceptance."})
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072 or len(encoded(value)) > max_bytes:
        raise BalagError("Master-stage plan exceeds its requested JSON bound.")
    return value


def read_export(directory):
    try:
        return _read_export(directory)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid closed master-stage shape or binding.") from error


def _read_export(directory):
    from . import jobs
    from .authoring import _directory
    from .spatial_processed_field import validate_plan as field_validate
    root = _directory(directory)
    receipt = _unseal(read_json(root / "receipt.json", MAX_METADATA), CONTRACT)
    required = {"contract", "plan_id", "implementation", "source_binding", "source_chain_id", "profile_id", "output_original_frames",
                "state_in_id", "state_out_id", "files", "speaker_geometry", "statistics", "scope", "id"}
    if set(receipt) != required or set(receipt["files"]) != FILES or {p.name for p in root.iterdir()} != FILES | {"receipt.json"}:
        raise BalagError("Master export requires its closed exact file/receipt inventory.")
    total = jobs._hash_file(root / "receipt.json")["bytes"]
    for name, expected in receipt["files"].items():
        actual = file_fact(root / name)
        if actual != expected:
            raise BalagError("Master-stage file differs from its bound bytes.")
        total += actual["bytes"]
    if total > MAX_BYTES:
        raise BalagError("Master-stage return exceeds32MiB.")
    value = _unseal(read_json(root / "plan.json", MAX_METADATA), PLAN)
    required_plan = {"contract", "implementation", "profile", "profile_id", "source_binding", "source_chain_id", "layout", "output_original_frames",
                     "source_field_frames", "field_export_id", "field_proof_id", "field_file", "predecessor_id",
                     "state_in_id", "state_in_file", "prefix_file", "predecessor_file", "policy", "scope", "id"}
    if set(value) != required_plan:
        raise BalagError("Master-stage plan is not closed.")
    profile = core.normalize(value["profile"])
    source = core.binding(value["source_binding"], profile)
    channels = len(core.channels(profile))
    stride = channels*4
    impl = value["implementation"]
    if (set(impl) != {"contract", "core", "files_sha256", "id"}
            or impl["contract"] != "spatial-master-stage-implementation-v1"
            or impl["id"] != digest({k: v for k, v in impl.items() if k != "id"})
            or set(impl["core"]) != {"contract", "files_sha256", "id"}
            or impl["core"]["contract"] != "spatial-linked-master-implementation-v2"
            or impl["core"]["id"] != digest(impl["core"]["files_sha256"])):
        raise BalagError("Master-stage producer identity differs.")
    for rows in (impl["files_sha256"], impl["core"]["files_sha256"]):
        if not isinstance(rows, dict) or not 1 <= len(rows) <= 32 or any(re.fullmatch(r"[a-z0-9_]+\.py", n) is None or re.fullmatch(r"[a-f0-9]{64}", h) is None for n, h in rows.items()):
            raise BalagError("Invalid master producer file identity.")
    proof = _unseal(read_json(root / "field-proof.json", MAX_METADATA), "spatial-master-field-component-v1")
    if set(proof) != {"contract", "receipt", "plan", "id"}:
        raise BalagError("Invalid source-field component proof.")
    original = _unseal(proof["receipt"], "spatial-processed-field-export-v1")
    producer = original["implementation"]
    if (set(producer) != {"contract", "files_sha256", "id"}
            or producer["contract"] != "spatial-processed-field-renderer-v1"
            or producer["id"] != digest(producer["files_sha256"])
            or not 8 <= len(producer["files_sha256"]) <= 32
            or any(re.fullmatch(r"[a-z0-9_]+\.py", n) is None or re.fullmatch(r"[a-f0-9]{64}", h) is None
                   for n,h in producer["files_sha256"].items())):
        raise BalagError("Source-field component has an invalid producer identity.")
    field = field_validate(proof["plan"])
    available = field["profile"]["output_frames"]
    first, last = _selection(value["output_original_frames"], available)
    input_info = field_wave(root / "input-field.wav", available[1]-available[0], 4, channel_mask=0)
    if (set(original) != {"schema_version", "contract", "plan_id", "implementation", "geometry", "artifacts", "files",
                          "filter_runtime", "tail", "observed", "runtime", "processing", "scope", "id"}
            or type(original["schema_version"]) is not int or original["schema_version"] != 1
            or original["geometry"] != {"sample_rate":48000,"frames":available[1]-available[0],"source_output_frames":available}
            or original["processing"] != field["work"]["policy"]
            or original["artifacts"]["field"] != {"file":"field.wav","channel_labels":["W","Y","Z","X"],"geometry":input_info}
            or original["plan_id"] != field["id"] or value["field_export_id"] != original["id"]
            or value["field_proof_id"] != proof["id"] or value["source_field_frames"] != available
            or value["field_file"] != original["files"]["field.wav"]
            or value["field_file"] != {k: input_info[k] for k in ("bytes", "sha256")}
            or source != {"source_id": field["source_id"], "scene_id": field["scene_id"],
                          "pose_id": field["profile"]["pose_id"], "layout_id": core.layout(profile)["id"]}
            or value["source_chain_id"] != source_chain_id(original,field)
            or value["layout"] != core.layout(profile) or value["profile_id"] != digest(profile) or value["policy"] != core.policy(profile)):
        raise BalagError("Master source-field/profile/layout/clock binding differs.")
    before, after = [read_json(root / name, MAX_METADATA) for name in ("state-in.json", "state-out.json")]
    for state, frame in ((before, first), (after, last)):
        core.validate_state(state, profile, source, expected_implementation_id=impl["core"]["id"])
        if state["next_original_frame"] != frame:
            raise BalagError("Master state does not match the exact original output boundary.")
    parent = read_json(root / "predecessor.json", MAX_METADATA)
    if set(parent) != {"contract", "export_id", "receipt"} or parent["contract"] != "spatial-master-predecessor-v1":
        raise BalagError("Invalid master predecessor component.")
    if first == 0:
        if (parent != {"contract": "spatial-master-predecessor-v1", "export_id": None, "receipt": None}
                or value["predecessor_id"] is not None
                or before["highpass_state"] != [[0, 0] for _ in range(channels)] or before["envelope"] != 0
                or any(before["statistics"].values())):
            raise BalagError("Master origin must have genuinely zero initial state and no predecessor.")
    else:
        previous = _unseal(parent["receipt"], CONTRACT)
        if (set(previous) != required or parent["export_id"] != previous["id"] or value["predecessor_id"] != previous["id"]
                or previous["output_original_frames"][1] != first or previous["source_binding"] != source
                or previous["source_chain_id"] != value["source_chain_id"]
                or previous["profile_id"] != digest(profile) or previous["state_out_id"] != before["id"]
                or previous["files"]["state-out.json"] != receipt["files"]["state-in.json"]
                or previous["files"]["tail.f32"] != receipt["files"]["prefix.f32"]
                or previous["implementation"]["core"] != impl["core"]):
            raise BalagError("Master predecessor state/history/engine/source chain differs.")
    prefix = _history(root / "prefix.f32", min(HISTORY, first), profile)
    tail = _history(root / "tail.f32", min(HISTORY, last), profile)
    geometry = speaker_info(root / "speakers.wav", last-first, profile)
    with (root / "speakers.wav").open("rb") as stream:
        n = min(HISTORY, last-first)
        stream.seek(len(speaker_header(last-first, profile))+(last-first-n)*stride)
        expected_tail = (prefix+stream.read(n*stride))[-min(HISTORY,last)*stride:]
    if tail != expected_tail:
        raise BalagError("Master ending speaker history differs from actual saved PCM.")
    if (receipt["plan_id"] != value["id"] or receipt["implementation"] != impl
            or receipt["source_binding"] != source or receipt["source_chain_id"] != value["source_chain_id"] or receipt["profile_id"] != digest(profile)
            or receipt["output_original_frames"] != [first,last] or receipt["state_in_id"] != before["id"]
            or receipt["state_out_id"] != after["id"] or receipt["statistics"] != after["statistics"]
            or receipt["speaker_geometry"] != geometry or value["state_in_id"] != before["id"]
            or value["state_in_file"] != receipt["files"]["state-in.json"]
            or value["prefix_file"] != receipt["files"]["prefix.f32"]
            or value["predecessor_file"] != receipt["files"]["predecessor.json"]
            or after["statistics"]["maximum_output_sample_peak"] < geometry["sample_peak"]):
        raise BalagError("Master receipt/state/audio/history facts differ from actual components.")
    return receipt, value


def inspect_export(directory, *, max_bytes=12000):
    receipt, value = read_export(directory)
    result = {"contract": "spatial-master-stage-inspection-v1", "export_id": receipt["id"], "plan_id": value["id"],
              "output_original_frames": value["output_original_frames"], "source_binding": value["source_binding"],
              "predecessor_id": value["predecessor_id"], "speaker_geometry": receipt["speaker_geometry"],
              "statistics": receipt["statistics"], "implementation_matches_current": value["implementation"] == implementation(),
              "scope": "Actual output/component bytes, checkpoint and predecessor-receipt bindings. No DSP replay, ancestor-audio reinspection, headphone/consumer or musical inference."}
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072 or len(encoded(result)) > max_bytes:
        raise BalagError("Master inspection exceeds its JSON bound.")
    return result
