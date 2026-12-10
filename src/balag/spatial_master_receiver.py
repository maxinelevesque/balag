"""Pure plans and closed receipts for headphones over actual mastered5.1PCM."""
from copy import deepcopy
import hashlib
import math
from pathlib import Path
import re
import struct

from . import spatial_master_stage as master
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest
from .spatial_geometry import orientation, relative
from .spatial_production_scene import control_intervals
from .spatial_sofa import descriptor, validate_direction
from .spatial_trajectory import sample

CONTRACT = "spatial-master-receiver-v1"
PLAN = "spatial-master-receiver-plan-v1"
MAX_BYTES = 128 * 1024**2
MAX_METADATA = 16 * 1024**2
TAPS = 558
MAX_QUERIES = 16384
ROOT_FILES = {"plan.json", "filters.json", "kernels.f32", "binaural.wav"}
POLICY = {
    "input": "actual-final-5.1-side-mastered-speakers-no-remaster-v1",
    "layout": "explicit-world-horizontal-FL30-FRminus30-FC0-SL110-SRminus110-v1",
    "lfe": "verified-digital-silence-no-filter-no-bass-management-v1",
    "listener": "head-orientation-at-mastered-field-origin-no-second-translation-v1",
    "clock": "original-project-global-control-grid-never-rebased-v1",
    "fir": "causal-output-time-linear-endpoint-FIR-on-float32-speakers-v1",
    "history": "actual-mastered-prefix-557-frames-no-zero-reset-at-crop-v1",
    "math": "scipy-oaconvolve-binary64-endpoints-left-plus-alpha-times-difference-v1",
    "sum": "FL-FR-FC-SL-SR-binary64-gain-then-one-float32-round-v1",
    "tail": "explicit-nonfinal-crop-or-final-held-filter-tail-at-most-1e-7-v1",
    "headroom": "actual-stereo-sample-peak-below-minus1dBFS-no-normalization-v1",
}
IMPLEMENTATION_FILES = ("spatial_master_receiver.py", "spatial_master_receiver_render.py",
    "spatial_geometry.py", "spatial_trajectory.py", "spatial_production_scene.py",
    "spatial_sofa.py", "spatial_field_stream_media.py", "spatial_field_wave.py", "bounded_io.py",
    "spatial_field_render.py", "spatial_binaural.py", "spatial_media.py", "runtime.py",
    "spatial_master_stage.py", "spatial_master.py", "spatial_processed_field.py", "authoring.py")


def identity():
    files = {n: hashlib.sha256(read_regular(Path(__file__).parent / n, 2*1024**2)).hexdigest()
             for n in IMPLEMENTATION_FILES}
    return {"contract": "spatial-master-receiver-implementation-v1", "files_sha256": files, "id": digest(files)}


def default_profile():
    return {"schema_version": 1, "id": "mastered-headphones", "gain_db": 0,
            "head_orientation": {"kind": "authored_master_pose_v1"}}


def normalize(value, source_frames):
    if (not isinstance(value, dict) or set(value) != set(default_profile())
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or not isinstance(value["id"], str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", value["id"])
            or type(value["gain_db"]) not in (int, float) or not math.isfinite(value["gain_db"])
            or not -24 <= value["gain_db"] <= 12):
        raise BalagError("Master receiver requires a closed version1profile and explicit bounded gain.")
    head = value["head_orientation"]
    if head == {"kind": "authored_master_pose_v1"}:
        return deepcopy(value)
    if (not isinstance(head, dict) or set(head) != {"kind", "orientation_degrees", "trajectory"}
            or head["kind"] != "original_clock_euler_v1"):
        raise BalagError("Master receiver head input requires the authored pose or an explicit original-clock Euler path.")
    orientation(head["orientation_degrees"])
    keys = head["trajectory"]
    if (not isinstance(keys, list) or not 2 <= len(keys) <= 64
            or any(not isinstance(k, dict) or set(k) != {"frame", "orientation_degrees"}
                   or type(k["frame"]) is not int for k in keys)):
        raise BalagError("Master receiver orientation path requires2..64closed integer-frame keys.")
    for key in keys:
        orientation(key["orientation_degrees"])
    frames = [k["frame"] for k in keys]
    if (frames[0] != 0 or frames[-1] != source_frames-1 or any(a >= b for a,b in zip(frames,frames[1:]))
            or keys[0]["orientation_degrees"] != head["orientation_degrees"]):
        raise BalagError("Master receiver path must span the whole original project, with an identical first orientation.")
    return deepcopy(value)


def layout():
    # Explicit virtual reference geometry; no claim about Apple's device decoder.
    return [{"channel": c, "label": label, "azimuth_degrees": angle,
             "direction": [math.cos(math.radians(angle)), math.sin(math.radians(angle)), 0.0]}
            for c,label,angle in ((0,"FL",30),(1,"FR",-30),(2,"FC",0),(4,"SL",110),(5,"SR",-110))]


def angles(value, frame):
    head = value["profile"]["head_orientation"]
    if head["kind"] == "authored_master_pose_v1":
        return sample(value["authored_pose"], frame)["orientation_degrees"]
    item = {"id": "reference-head", "position_m": [0,0,0], "orientation_degrees": head["orientation_degrees"],
            "trajectory": [{**k,"position_m":[0,0,0]} for k in head["trajectory"]]}
    return sample(item, frame)["orientation_degrees"]


def intervals(value):
    a,b = value["output_original_frames"]
    clock = {"duration_seconds": value["source_frames"]/48000, "sample_rate":48000,
             "control_quantum_frames":value["control_quantum_frames"]}
    return control_intervals(clock, first_frame=a, last_frame=b)


def geometry(value):
    controls = sorted({f for r in intervals(value) for f in r["control_frames"]})
    if len(controls)*5 > MAX_QUERIES:
        raise BalagError("Master receiver exceeds16,384sampled speaker queries.")
    rows, unique, mapping, trace = [], [], {}, hashlib.sha256()
    for frame in controls:
        selected = []
        for speaker in layout():
            direction = relative(speaker["direction"], [0,0,0], angles(value,frame))["head_vector_m"]
            validate_direction(direction, -40, 90)
            key = tuple(direction)
            if key not in mapping:
                mapping[key] = len(unique)
                unique.append(direction)
            selected.append(mapping[key])
        row = {"frame":frame,"kernel_indices":selected}
        rows.append(row)
        trace.update(master.encoded({"frame":frame,"directions":[unique[i] for i in selected]}))
    return rows, unique, trace.hexdigest()


def _make(record, source, proof, receiver_files, profile, implementation):
    if source["profile"]["schema_version"] != 1 or record["speaker_geometry"]["channels"] != 6:
        raise BalagError("This headphone receiver requires a six-channel master; immersive receivers are separate.")
    field = proof["plan"]
    frames = field["work"]["source_frames"]
    profile = normalize(profile, frames)
    pose = next(p for p in field["scene"]["poses"] if p["id"] == source["source_binding"]["pose_id"])
    value = {"contract": PLAN, "implementation": implementation, "master_export_id":record["id"],
        "master_plan_id":source["id"], "master_source_binding":source["source_binding"],
        "master_profile_id":source["profile_id"], "source_chain_id":source["source_chain_id"],
        "output_original_frames":source["output_original_frames"], "source_frames":frames,
        "control_quantum_frames":field["work"]["control_quantum_frames"], "authored_pose":pose,
        "profile":profile, "profile_id":digest(profile), "layout":layout(), "policy":POLICY,
        "filter_dataset":descriptor(), "receiver_files":receiver_files,
        "scope":"Reference headphones from actual final speakers. No second translation/mastering, physical SPL, personalized hearing, device head tracking or Atmos claim."}
    rows, unique, trace = geometry(value)
    count = source["output_original_frames"][1]-source["output_original_frames"][0]
    # Complete master, exact licensed receiver, PCM, kernels and conservative metadata.
    bound = sum(r["bytes"] for r in record["files"].values()) + 512*1024
    bound += sum(r["bytes"] for r in receiver_files.values()) + count*8 + 64 + len(unique)*2*TAPS*4
    bound += len(unique)*1024 + len(rows)*128 + 2*1024**2
    if bound > MAX_BYTES:
        raise BalagError("Master receiver derivative bound exceeds128MiB.")
    value["work"] = {"controls":len(rows), "sampled_filter_queries":len(rows)*5,
        "unique_filter_directions":len(unique), "geometry_sha256":trace,
        "speaker_history_original_frames":[max(0,value["output_original_frames"][0]-557),value["output_original_frames"][0]],
        "maximum_derivative_bytes":bound}
    return master.seal(value)


def plan(directory, receiver, profile=None):
    from .authoring import _directory
    from .spatial_processed_field import receiver_inputs
    root = _directory(directory)
    record, source = master.read_export(root)
    profile = default_profile() if profile is None else read_json(profile,16384) if isinstance(profile,(str,Path)) else profile
    value = _make(record,source,read_json(root/"field-proof.json",master.MAX_METADATA),receiver_inputs(receiver),profile,identity())
    if len(master.encoded(value)) > 131072:
        raise BalagError("Master receiver plan exceeds128KiB.")
    return value


def ear_info(path, frames):
    from .spatial_field_wave import inspect, header
    info = inspect(path,frames,2,channel_mask=3)
    raw = read_regular(path,384000*8+1024)[len(header(frames,2,channel_mask=3)):]
    peak = [0.0,0.0]
    def squares(channel):
        for row in struct.iter_unpack("<2f",raw):
            if any(not math.isfinite(x) for x in row):
                raise BalagError("Master receiver output contains nonfinite PCM.")
            peak[channel] = max(peak[channel],abs(row[channel]))
            yield row[channel]**2
    rms = [math.sqrt(math.fsum(squares(c))/frames) for c in (0,1)]
    if max(peak) >= 10**(-1/20):
        raise BalagError("Master receiver output exceeds the fixed sample-headroom bound.")
    return {**info,"ear_rms":rms,"ear_sample_peak":peak,
            "scope":"Actual digital ear levels only; no true-peak, acoustic SPL or listening inference."}


def file_facts(root):
    from . import jobs
    names = ROOT_FILES | {"master/"+n for n in master.FILES|{"receipt.json"}}
    from .spatial_processed_field import receiver_inputs
    names |= {"receiver/"+n for n in receiver_inputs(root/"receiver")}
    return {n: master.file_fact(root/n) if n.startswith("master/") else jobs._hash_file(root/n,maximum=MAX_METADATA if n.endswith(".json") else MAX_BYTES)
            for n in sorted(names)}


def read_export(directory):
    try:
        return _read(directory)
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError,StopIteration) as error:
        raise BalagError("Invalid closed mastered-speaker receiver binding.") from error


def _read(directory):
    from .authoring import _directory
    from .spatial_processed_field import receiver_inputs
    from .spatial_field_stream_media import kernel_info
    root = _directory(directory)
    if {p.name for p in root.iterdir()} != ROOT_FILES|{"master","receiver","receipt.json"}:
        raise BalagError("Master receiver requires its exact closed root inventory.")
    record = master._unseal(read_json(root/"receipt.json",master.MAX_METADATA),CONTRACT)
    keys = {"contract","plan_id","implementation","master_export_id","files","filter_runtime","kernel_bank","ear_geometry","tail","runtime","scope","id"}
    if set(record) != keys or record["files"] != file_facts(root):
        raise BalagError("Master receiver files differ from their closed receipt.")
    value = master._unseal(read_json(root/"plan.json",131072),PLAN)
    producer = value["implementation"]
    if (set(producer) != {"contract","files_sha256","id"}
            or producer["contract"] != "spatial-master-receiver-implementation-v1"
            or set(producer["files_sha256"]) != set(IMPLEMENTATION_FILES)
            or producer["id"] != digest(producer["files_sha256"])
            or any(not isinstance(h,str) or not re.fullmatch(r"[a-f0-9]{64}",h) for h in producer["files_sha256"].values())):
        raise BalagError("Invalid master receiver producer identity.")
    master_record, source = master.read_export(root/"master")
    expected = _make(master_record,source,read_json(root/"master/field-proof.json",master.MAX_METADATA),
        receiver_inputs(root/"receiver"),value["profile"],producer)
    if value != expected or record["plan_id"] != value["id"] or record["master_export_id"] != master_record["id"] or record["implementation"] != producer:
        raise BalagError("Master receiver source/profile/clock/geometry binding differs.")
    filters = read_json(root/"filters.json",MAX_METADATA)
    rows, unique, _ = geometry(value)
    if (set(filters) != {"contract","plan_id","runtime","kernels","controls"}
            or filters["contract"] != "spatial-master-receiver-kernel-bank-v1"
            or filters["plan_id"] != value["id"] or filters["runtime"] != record["filter_runtime"]
            or filters["controls"] != rows or len(filters["kernels"]) != len(unique)
            or any(k["query_head_direction_unit"] != d for k,d in zip(filters["kernels"],unique))):
        raise BalagError("Master receiver actual filter directions differ from the global head path.")
    bank = kernel_info(root/"kernels.f32",filters["kernels"],value["work"],dataset_sha256=value["filter_dataset"]["sha256"])
    a,b = value["output_original_frames"]
    if record["kernel_bank"] != bank or record["ear_geometry"] != ear_info(root/"binaural.wav",b-a):
        raise BalagError("Master receiver actual coefficient/audio facts differ.")
    tail = record["tail"]
    expected_kind = "explicit-nonfinal-crop-with-actual-mastered-history" if b < value["source_frames"] else "held-final-filter-discarded-tail"
    if (not isinstance(tail,dict) or set(tail) != {"kind","sample_peak"} or tail["kind"] != expected_kind
            or (b < value["source_frames"] and tail["sample_peak"] is not None)
            or (b == value["source_frames"] and (type(tail["sample_peak"]) not in (int,float)
                or not math.isfinite(tail["sample_peak"]) or not 0 <= tail["sample_peak"] <= 1e-7))):
        raise BalagError("Master receiver final tail policy differs.")
    total = sum(r["bytes"] for r in record["files"].values()) + len(read_regular(root/"receipt.json",master.MAX_METADATA))
    if total > min(MAX_BYTES,value["work"]["maximum_derivative_bytes"]):
        raise BalagError("Master receiver actual return exceeds its declared byte bound.")
    return record,value


def inspect_export(directory, *, max_bytes=12000):
    record,value = read_export(directory)
    result = {"contract":"spatial-master-receiver-inspection-v1","export_id":record["id"],"plan_id":value["id"],
        "master_export_id":value["master_export_id"],"profile_id":value["profile_id"],
        "output_original_frames":value["output_original_frames"],"work":value["work"],
        "ear_geometry":record["ear_geometry"],"tail":record["tail"],
        "implementation_matches_current":value["implementation"]==identity(),"scope":value["scope"]}
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072 or len(master.encoded(result)) > max_bytes:
        raise BalagError("Master receiver inspection exceeds its JSON bound.")
    return result
