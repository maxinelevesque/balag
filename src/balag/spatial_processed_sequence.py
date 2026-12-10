"""Pure full-history intents over separately bounded processed-source jobs.

This is a production planning boundary, not a rendered field sequence or a
source/field/master receipt. Old sequence and capsule limits remain unchanged.
"""

from copy import deepcopy
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile

from . import jobs, processed_source, spatial_master
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest, load
from .spatial_field_sequence import profile as sequence_profile, intervals
from .spatial_field_stream import chunk_profile, KERNEL_FRAMES
from .spatial_processed_field import _scene, _bind
from .spatial_production_scene import control_intervals

CONTRACT = "spatial-processed-sequence-intent-v1"
IMMERSIVE_CONTRACT = "spatial-processed-sequence-intent-v2"
SURROUND_CONTRACT = "spatial-processed-sequence-intent-v3"
SURROUND_CONSUMER = "surround601-stream-v1"
MAX_SOURCES = 32
MAX_CHUNKS = 128
MAX_METADATA = 1024**2
MAX_STAGE_BYTES = 16 * 1024**3
BATCH_BYTES = 512 * 1024**2
MASTER_CHUNK_BYTES = 32 * 1024**2
RECEIVER_CHUNK_BYTES = 128 * 1024**2
RAW_CACHE_BYTES = 20 * 1024**3
SCRATCH_RESERVE = 4 * 1024**3


def stages(intent):
    """The six-channel headphone receiver is never applied to an immersive master."""
    return ("field", "master") if intent["contract"] in (IMMERSIVE_CONTRACT,SURROUND_CONTRACT) else ("field", "master", "receiver")


def implementation():
    names = ("spatial_processed_sequence.py", "processed_source.py",
             "spatial_processed_field.py", "spatial_ensemble_scene.py")
    files = {name: hashlib.sha256(read_regular(Path(__file__).parent / name, 2*1024**2)).hexdigest()
             for name in names}
    return {"files_sha256": files, "id": digest(files)}


def _bounds(project, bars):
    if bars is None:
        return [1, project.config["bars"]]
    if not isinstance(bars, str) or not re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", bars):
        raise BalagError("Processed sequence bars require inclusive FIRST-LAST.")
    first, last = map(int, bars.split("-"))
    if not 1 <= first <= last <= project.config["bars"]:
        raise BalagError("Processed sequence bars exceed the original project.")
    return [first, last]


def _same_source(request):
    # Only the selected bar interval and its resulting file length may differ.
    return {k: deepcopy(v) for k, v in request.items() if k not in ("job_id", "selection", "geometry")} | {
        "selection": {k: v for k, v in request["selection"].items() if k != "bars"},
        "geometry": {k: v for k, v in request["geometry"].items() if k != "frames"},
    }


def consumer_bytes(frames, *, immersive, surround_only=False):
    """Concurrent selected PCM/codec workspace; each transport cap is unchanged."""
    return frames*(24 if surround_only else 128 if immersive else 32) + frames//48000*96000 + 8*1024**2


def plan(source_jobs, scene, *, bars=None, pose_id="forward", checkpoint_frames=384000,
         master_profile=None, consumer_profile=None, max_bytes=MAX_METADATA):
    if (not isinstance(source_jobs, (list, tuple)) or not 1 <= len(source_jobs) <= MAX_SOURCES
            or type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_METADATA):
        raise BalagError("Processed sequence requires1..32source jobs and1024..1048576report bytes.")
    scene = _scene(read_json(scene, 131072) if isinstance(scene, (str, Path)) else scene)
    if scene["schema_version"] != 8:
        raise BalagError("Processed sequence intent initially requires explicit ensemble scene8.")
    master_profile = spatial_master.normalize(spatial_master.default_profile() if master_profile is None
        else read_json(master_profile, 16384) if isinstance(master_profile, (str, Path)) else master_profile)
    immersive = master_profile["schema_version"] == 2
    if consumer_profile is not None and (consumer_profile != SURROUND_CONSUMER or not immersive):
        raise BalagError("Streamed601consumer requires an immersive master and its explicit versioned profile.")
    surround_only = consumer_profile == SURROUND_CONSUMER
    windows, common, project = [], None, None
    for path in source_jobs:
        with jobs._locked(path) as root:
            request = jobs._request(root)
            candidate = _same_source(request)
            if "spatial" in request:
                raise BalagError("Processed source windows require ordinary canonical source jobs.")
            if common is not None and candidate != common:
                raise BalagError("Processed windows differ in source/native/assets/renderer or gain policy.")
            common = candidate
            selected_project = load(root / "source")
            selected = processed_source._plan(root, request, selected_project)
            if project is None:
                project = selected_project
            windows.append(selected)
    windows.sort(key=lambda row: (row["clock"]["selected_original_frames"], row["job_id"]))
    if len({row["job_id"] for row in windows}) != len(windows):
        raise BalagError("Processed sequence source jobs must be unique.")
    selected_bars = _bounds(project, bars)
    audition = list(project.frame_bounds(*selected_bars))
    history_frames = round(project.duration_seconds * 48000)
    intent_profile = sequence_profile(0, audition[1], pose_id, checkpoint_frames=checkpoint_frames)
    spans = intervals(intent_profile)
    chunks = []
    for index, span in enumerate(spans):
        profile = chunk_profile(*span, pose_id)
        output_controls = control_intervals(scene, first_frame=span[0], last_frame=span[1])
        support = [max(0, output_controls[0]["work_frames"][0]-KERNEL_FRAMES+1),
                   output_controls[-1]["work_frames"][1]]
        controls = control_intervals(scene, first_frame=support[0], last_frame=support[1])
        reads = [controls[0]["work_frames"][0], controls[-1]["work_frames"][1]]
        selected = next((row for row in windows
            if row["clock"]["selected_original_frames"][0] <= reads[0]
            and reads[1] <= row["clock"]["selected_original_frames"][1]), None)
        if selected is None:
            raise BalagError("No single retained source window covers full control/FIR support for frames"
                             + str(span) + "; retain overlapping source windows.")
        clock, work = _bind(selected, scene, profile)
        if clock["source_read_original_frames"] != reads:
            raise BalagError("Processed sequence support changed during source binding.")
        maximum = work["budget"]["maximum_derivative_bytes"] + MASTER_CHUNK_BYTES + (0 if immersive else RECEIVER_CHUNK_BYTES)
        if maximum > BATCH_BYTES:
            raise BalagError("Processed sequence child exceeds the separate512MiBbatch budget.")
        chunks.append({"index": index, "key": "frames-" + str(span[0]) + "-" + str(span[1]),
            "source_job_id": selected["job_id"], "source_plan_id": selected["id"],
            "profile": profile, "clock": clock, "work": work,
            "master_predecessor_index": None if index == 0 else index-1,
            "audition_original_frames": [max(span[0], audition[0]), min(span[1], audition[1])]
                if max(span[0], audition[0]) < min(span[1], audition[1]) else None,
            "maximum_retained_component_bytes": maximum})
    batches = []
    for row in chunks:
        size = row["maximum_retained_component_bytes"]
        if not batches or batches[-1]["maximum_bytes"] + size > BATCH_BYTES:
            batches.append({"index": len(batches), "chunk_indices": [], "maximum_bytes": 0})
        batches[-1]["chunk_indices"].append(row["index"])
        batches[-1]["maximum_bytes"] += size
    source_bytes = sum(row["budget"]["maximum_selected_return_bytes"] for row in windows)
    component_bytes = sum(row["maximum_retained_component_bytes"] for row in chunks)
    # Final selected speaker/ear float PCM, codec estimates, metadata and reserve.
    consumer_size = consumer_bytes(audition[1]-audition[0],immersive=immersive,surround_only=surround_only)
    if consumer_size > BATCH_BYTES or source_bytes + component_bytes + consumer_size > MAX_STAGE_BYTES:
        raise BalagError("Processed sequence exceeds final512MiBconsumer or explicit16GiBretained-stage bound.")
    value = {
        "contract": SURROUND_CONTRACT if surround_only else IMMERSIVE_CONTRACT if immersive else CONTRACT, "implementation": implementation(), "source_id": project.identity,
        "source_renderer_identity": common["implementation"]["identity"],
        "scene": scene, "scene_id": digest(scene), "profile": intent_profile,
        "master_profile": master_profile, "master_profile_id": digest(master_profile),
        "selected_bars": selected_bars, "audition_original_frames": audition,
        "processing_original_frames": [0, audition[1]], "source_history_frames": [0, history_frames],
        "source_windows": windows, "chunks": chunks, "batches": batches,
        "budget": {"source_returns_maximum_bytes": source_bytes,
            "components_maximum_bytes": component_bytes, "consumer_maximum_bytes": consumer_size,
            "retained_stage_maximum_bytes": source_bytes+component_bytes+consumer_size,
            "retained_stage_limit_bytes": MAX_STAGE_BYTES, "batch_limit_bytes": BATCH_BYTES,
            "minimum_scratch_free_bytes": RAW_CACHE_BYTES+source_bytes+component_bytes+consumer_size+SCRATCH_RESERVE},
        "policy": {
            "source": "unchanged-ordinary-source-full-history-before-each-window-crop-v1",
            "field": "complete-output-ownership-original-grid-control-and-FIR-support-v1",
            "master": "contiguous-original-zero-history-no-reset-at-audition-or-batch-boundary-v1",
            "receiver": "not-produced-immersive-speaker-master-only-v1" if immersive else "actual-mastered-speakers-and557-frame-history-no-second-master-v1",
            "runtime": "require-common-actual-source-and-field-runtime-chain-before-master-continuation-v1",
            "transport": "separate-existing-source-field-master-receiver-capsules-no-expanded-envelope-v1",
        },
        "execution": "plan_only",
        "scope": "Unrendered production intent and conservative geometry/storage budgets. Actual source/field/master/runtime/receiver/codec receipts, scratch/memory admission, public session execution/recovery and listening remain required.",
    }
    if surround_only:
        value["consumer_profile"] = SURROUND_CONSUMER
    value = {**value, "id": digest(value)}
    if len(jobs._json(value)) > max_bytes:
        raise BalagError("Processed sequence intent exceeds the requested metadata budget.")
    return value


def summary(value, *, max_bytes=12000):
    jobs._unseal(value, "id")
    if (value["contract"] not in (CONTRACT, IMMERSIVE_CONTRACT,SURROUND_CONTRACT)
            or (value["contract"] in (IMMERSIVE_CONTRACT,SURROUND_CONTRACT)) != (value["master_profile"]["schema_version"] == 2)
            or ("consumer_profile" in value) != (value["contract"] == SURROUND_CONTRACT)
            or (value["contract"] == SURROUND_CONTRACT and value["consumer_profile"] != SURROUND_CONSUMER)
            or type(max_bytes) is not int
            or not 1024 <= max_bytes <= 65536):
        raise BalagError("Invalid retained processed-sequence intent or summary bound.")
    result = {
        "contract": "spatial-processed-sequence-summary-v1", "intent_id": value["id"],
        "planner_implementation_id": value["implementation"]["id"],
        "source_id": value["source_id"], "scene_id": value["scene_id"],
        "selected_bars": value["selected_bars"],
        "audition_original_frames": value["audition_original_frames"],
        "processing_original_frames": value["processing_original_frames"],
        "source_windows": [{"job_id": row["job_id"], "plan_id": row["id"],
                            "original_frames": row["clock"]["selected_original_frames"]}
                           for row in value["source_windows"]],
        "chunks": len(value["chunks"]), "batches": len(value["batches"]),
        "budget": value["budget"], "execution": "plan_only",
        "scope": "Recorded unrendered intent metadata. This summary does not revalidate source jobs/geometry, inspect liveness or prove any rendered audio, runtime, recovery or listening result.",
    }
    if value["contract"] == SURROUND_CONTRACT:
        result["consumer_profile"] = value["consumer_profile"]
    if len(jobs._json(result)) > max_bytes:
        raise BalagError("Processed sequence summary exceeds max-bytes.")
    return result


def save(value, output, *, max_bytes=12000):
    """Retain a computed plan once; return bounded metadata for agent context."""
    from .authoring import _directory, _publish_new

    result = summary(value, max_bytes=max_bytes)
    raw = jobs._json(value)
    if len(raw) > MAX_METADATA:
        raise BalagError("Processed sequence intent exceeds its saved metadata bound.")
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        return inspect(output, expected_id=value["id"], max_bytes=max_bytes)
    output.parent.mkdir(parents=True, exist_ok=True)
    _directory(output.parent)
    stage = Path(tempfile.mkdtemp(prefix=".processed-sequence-", dir=output.parent))
    try:
        (stage / "intent.json").write_bytes(raw)
        (stage / "summary.json").write_bytes(jobs._json(summary(value)))
        _publish_new(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return result


def inspect(directory, *, expected_id=None, max_bytes=12000):
    """Fast recorded-plan lookup, never new geometric or native qualification."""
    from .authoring import _directory

    root = _directory(directory)
    names = set()
    with os.scandir(root) as entries:
        for index, entry in enumerate(entries):
            if index >= 2:
                raise BalagError("Retained processed sequence metadata inventory exceeds two files.")
            names.add(entry.name)
    if names != {"intent.json", "summary.json"}:
        raise BalagError("Retained processed sequence requires exactly intent/summary metadata.")
    value = read_json(root / "intent.json", MAX_METADATA)
    result = summary(value, max_bytes=max_bytes)
    if expected_id is not None and value["id"] != expected_id:
        raise BalagError("Retained processed sequence differs from expected intent ID.")
    if read_json(root / "summary.json", 65536) != summary(value):
        raise BalagError("Retained processed sequence summary differs from its intent.")
    return result
