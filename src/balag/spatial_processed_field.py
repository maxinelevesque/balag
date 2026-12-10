"""Pure scene7 adapter over authenticated ordinary-job processed outputs.

Spatial requests never rewrite source jobs. Scene/control/output frames remain
on the original project clock; only source file reads use the retained offset.
This planner does not authorize audio execution or silently adapt mastering.
"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest
from .spatial_field import ENCODING, decoder
from .spatial_field_stream import normalize as normalize_profile, work_plan, implementation as stream_implementation
from .spatial_processed_scene import normalize as normalize_scene, output_names, CLOCK
from .spatial_production_scene import control_intervals
from .spatial_scene import MAX_DOCUMENT
from .spatial_sofa import descriptor

CONTRACT = "spatial-processed-field-plan-v1"
MAX_PLAN = 131072
AUDITION_GAIN_DB = {"stereo_diagnostic": 0, "binaural": 0}
MASTER_POLICY = {
    "kind": "engineering_unmastered_v1",
    "source_master_gain": "already_present_in_processed_sources_do_not_repeat",
    "source_master_effects": "excluded_from_individual_sources",
    "post_spatial_master_effects": [],
    "scope": "Linear routing fixture only. Not the declared shared nonlinear master required for Honey delivery.",
}


def implementation():
    names = ("spatial_processed_field.py", "spatial_processed_scene.py", "spatial_ensemble_scene.py", "processed_source.py", "bounded_io.py", "authoring.py")
    files = {n: hashlib.sha256(read_regular(Path(__file__).parent / n, 2 * 1024**2)).hexdigest() for n in names}
    value = {"contract": "spatial-processed-field-implementation-v1", "files_sha256": files,
             "geometry_implementation": stream_implementation()}
    return {**value, "id": digest(value)}


def _scene(value):
    if isinstance(value,dict) and value.get("schema_version")==8:
        from .spatial_ensemble_scene import normalize
        return normalize(value)
    return normalize_scene(value)


def _receiver_bytes(dataset_path):
    declared = descriptor()
    raw = read_regular(dataset_path, 2 * 1024**2)
    if {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} != {k: declared[k] for k in ("bytes", "sha256")}:
        raise BalagError("Processed field receiver requires the exact pinned licensed rendering-filter dataset.")
    attribution = (declared["attribution"] + "\n" + declared["license_id"] + "\n" + declared["source"] + "\n").encode()
    return declared, raw, attribution


def receiver_inputs(directory):
    """Verify the separate closed two-file receiver snapshot, without audio IO."""
    from .authoring import _directory
    root = _directory(directory)
    folder = root / "spatial-input"
    declared = descriptor()
    try:
        if (root.is_symlink() or folder.is_symlink() or not root.is_dir() or not folder.is_dir()
                or {p.name for p in root.iterdir()} != {"spatial-input"}
                or {p.name for p in folder.iterdir()} != {declared["file"], "ATTRIBUTION.txt"}):
            raise BalagError("Processed receiver snapshot requires the closed two-file input inventory.")
    except OSError:
        raise BalagError("Cannot inspect processed receiver snapshot.") from None
    declared, raw, attribution = _receiver_bytes(folder / declared["file"])
    if read_regular(folder / "ATTRIBUTION.txt", 4096) != attribution:
        raise BalagError("Processed receiver attribution differs from the pinned filter declaration.")
    return {"spatial-input/" + name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in ((declared["file"], raw), ("ATTRIBUTION.txt", attribution))}


def snapshot_receiver(output, *, dataset_path=None):
    """Copy the exact licensed dataset once; never modify an ordinary source job."""
    from .authoring import _directory, _publish_new

    output = Path(output)
    if output.exists() or output.is_symlink():
        raise BalagError("Processed receiver snapshot output already exists.")
    declared = descriptor()
    path = Path(dataset_path) if dataset_path is not None else Path("/usr/share/libmysofa") / declared["file"]
    declared, raw, attribution = _receiver_bytes(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    _directory(output.parent)
    stage = Path(tempfile.mkdtemp(prefix=".processed-receiver-", dir=output.parent))
    try:
        folder = stage / "spatial-input"
        folder.mkdir()
        (folder / declared["file"]).write_bytes(raw)
        (folder / "ATTRIBUTION.txt").write_bytes(attribution)
        files = receiver_inputs(stage)
        _publish_new(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    result = {"contract": "spatial-processed-receiver-inputs-v1", "dataset": declared, "files": files,
              "scope": "Verified rendering-filter bytes and attribution only; no filter extraction or hearing measurement."}
    return {**result, "id": digest(result)}


def _bind(manifest, scene, profile):
    """Bind real outputs and require every FIR/control support sample to exist."""
    from .processed_validation import CURRENT
    proof = CURRENT.get()
    if proof is not None:
        # Only these complete value inputs enter the cache. Actual artifact
        # witnesses still hash every file; fresh final scans disable reuse.
        engine = digest({"geometry": stream_implementation()["id"],
                         "adapter": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
        return proof.pure("processed-field-binding-v1", [manifest, scene, profile], engine,
                          lambda: _bind_uncached(manifest, scene, profile))
    return _bind_uncached(manifest, scene, profile)


def _bind_uncached(manifest, scene, profile):
    original = manifest["clock"]
    history = original["processing_history_frames"]
    frames = round(scene["duration_seconds"] * 48000)
    if (history != [0, frames] or any(s["signal"]["source_id"] != manifest["source_id"] for s in scene["sources"])):
        raise BalagError("Processed scene must bind the exact original project clock and immutable source.")
    expected = {o["id"]: o["file"] for o in manifest["outputs"]}
    owned = {m: name for source in scene["sources"] for m, name in zip(source["signal"]["members"], output_names(source))}
    if owned != expected:
        raise BalagError("Processed scene must own every complete track and whole active return exactly once.")
    work = work_plan(scene, profile, frames)
    work["policy"]["clock"] = CLOCK
    work["policy"]["source_reads"] = "explicit-original-to-retained-file-frame-offset-v1"
    available = original["selected_original_frames"]
    support = work["source_support_frames"]
    # The encoder evaluates complete global intervals, then crops their saved
    # field output to FIR support. Its source reads can begin before that crop.
    intervals = control_intervals(scene, first_frame=support[0], last_frame=support[1])
    reads = [intervals[0]["work_frames"][0], intervals[-1]["work_frames"][1]]
    if not available[0] <= reads[0] < reads[1] <= available[1]:
        raise BalagError("Processed source window is missing original-clock FIR/control support; retain a wider source selection.")
    origin = original["original_frame_at_file_zero"]
    return {"source_clock": deepcopy(original), "scene_clock": CLOCK,
            "output_original_frames": deepcopy(profile["output_frames"]),
            "source_support_original_frames": support,
            "source_support_file_frames": [f - origin for f in support],
            "source_read_original_frames": reads,
            "source_read_file_frames": [f - origin for f in reads],
            "control_grid_origin_original_frame": 0,
            "boundary_policy": "require_retained_source_for_all_global_control_and_FIR_support_v1"}, work


def plan(job, scene, profile, receiver, *, max_bytes=MAX_PLAN):
    from . import jobs, processed_source

    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_PLAN:
        raise BalagError("Processed field plan max-bytes must be1024..131072.")
    scene = _scene(read_json(scene, MAX_DOCUMENT) if isinstance(scene, (str, Path)) else scene)
    profile = normalize_profile(read_json(profile, 16384) if isinstance(profile, (str, Path)) else profile)
    if profile["schema_version"] != 3:
        raise BalagError("Processed field routing requires the explicit original-project long-clock chunk profile3.")
    manifest = processed_source.inspect(job, max_bytes=jobs.MAX_METADATA)
    clock, work = _bind(manifest, scene, profile)
    inputs = receiver_inputs(receiver)
    source_files = {o["file"]: deepcopy(manifest["files"][o["file"]]) for o in manifest["outputs"]}
    result = {"contract": CONTRACT, "implementation": implementation(),
              "job_id": manifest["job_id"], "source_id": manifest["source_id"],
              "source_render_receipt_id": manifest["source_render_receipt_id"],
              "processed_source_manifest_id": manifest["id"],
              "processed_source_manifest": manifest,
              "scene_id": digest(scene), "scene": scene, "profile_id": digest(profile), "profile": profile,
              "clock": clock, "source_files": source_files, "work": work,
              "field_frame": "world-axes-at-authored-output-time-listener-origin",
              "encoding": deepcopy(ENCODING), "decoder": decoder(profile["speakers"]),
              "filter_dataset": descriptor(), "hrtf_inputs": inputs,
              "mastering": deepcopy(MASTER_POLICY), "preserved_stereo_master": deepcopy(manifest["files"]["mix.wav"]),
              "audition_gain_db": deepcopy(AUDITION_GAIN_DB),
              "original_master_effects": deepcopy(manifest["master_effects"]),
              "execution": "plan_only",
              "scope": "Verified complete processed-output partition, original clock and actual receiver bytes. New rendering, recovery/export and spatial mastering remain separately unqualified."}
    result = jobs._seal(result, "id")
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError("Processed field plan exceeds max-bytes.")
    return result


def validate_plan(value):
    """Closed portable semantics; actual job/receiver bytes are rechecked at render."""
    try:
        return _validate_plan(value)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid processed-field plan shape or binding.") from error


def _validate_plan(value):
    from .routing import BUS_STEM_STAGE
    from .track_effects import STEM_STAGE

    keys = {"contract", "implementation", "job_id", "source_id", "source_render_receipt_id",
            "processed_source_manifest_id", "processed_source_manifest", "scene_id", "scene", "profile_id", "profile",
            "clock", "source_files", "work", "field_frame", "encoding", "decoder", "filter_dataset", "hrtf_inputs",
            "mastering", "preserved_stereo_master", "audition_gain_db", "original_master_effects", "execution", "scope", "id"}
    if (not isinstance(value, dict) or set(value) != keys or value["contract"] != CONTRACT
            or value["id"] != digest({k: v for k, v in value.items() if k != "id"})):
        raise BalagError("Invalid sealed closed processed-field plan.")
    scene, profile = _scene(value["scene"]), normalize_profile(value["profile"])
    manifest = value["processed_source_manifest"]
    manifest_keys = {"contract", "plan_id", "job_id", "source_id", "source_implementation", "source_render_receipt_id",
                     "source_runtime", "inspector_implementation", "clock", "geometry", "outputs", "files",
                     "pre_master_sum", "master_effects", "render_metadata", "scope", "id"}
    if (not isinstance(manifest, dict) or set(manifest) != manifest_keys
            or manifest["contract"] != "processed-source-outputs-v1"
            or manifest["id"] != digest({k: v for k, v in manifest.items() if k != "id"})):
        raise BalagError("Invalid processed source manifest in field plan.")
    for name in ("job_id", "source_id", "source_render_receipt_id", "id", "plan_id"):
        if not isinstance(manifest[name], str) or re.fullmatch(r"[a-f0-9]{64}", manifest[name]) is None:
            raise BalagError("Invalid processed source manifest identity.")
    clock = manifest["clock"]
    if (set(clock) != {"selected_original_frames", "file_frames", "original_frame_at_file_zero", "processing_history_frames", "history_policy", "tail_policy"}
            or any(not isinstance(clock[k], list) or len(clock[k]) != 2 or any(type(f) is not int for f in clock[k])
                   for k in ("selected_original_frames", "file_frames", "processing_history_frames"))):
        raise BalagError("Invalid processed source original/file/history clock.")
    a, b = clock["selected_original_frames"]
    h = clock["processing_history_frames"]
    if (h[0] != 0 or not 0 <= a < b <= h[1] <= 28800000
            or clock["file_frames"] != [0, b-a]
            or type(clock["original_frame_at_file_zero"]) is not int or clock["original_frame_at_file_zero"] != a
            or clock["history_policy"] != "full_project_processing_then_crop_render8_v1"
            or clock["tail_policy"] != "continue_across_bars_truncate_at_project_end"
            or manifest["geometry"] != {"channels": 2, "frames": b-a, "sample_rate": 48000}):
        raise BalagError("Processed source clock/geometry/history binding differs.")
    outputs = manifest["outputs"]
    if not isinstance(outputs, list) or not 1 <= len(outputs) <= 64:
        raise BalagError("Processed output inventory requires1..64complete members.")
    ids, names = set(), set()
    for row in outputs:
        if (set(row) != {"id", "kind", "member", "file", "stage"} or row["kind"] not in ("track", "whole_shared_return")
                or not isinstance(row["member"], str) or re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", row["member"]) is None):
            raise BalagError("Invalid complete processed output member.")
        track = row["kind"] == "track"
        if (row["id"] != ("track:" if track else "bus:") + row["member"]
                or row["file"] != ("stem-" if track else "bus-") + row["member"] + ".wav"
                or row["stage"] != (STEM_STAGE if track else BUS_STEM_STAGE)
                or row["id"] in ids or row["file"] in names):
            raise BalagError("Processed output identity/stage/ownership differs.")
        ids.add(row["id"])
        names.add(row["file"])
    if set(manifest["files"]) != names | {"mix.wav"}:
        raise BalagError("Processed source file inventory differs from complete outputs and separate master.")
    for row in manifest["files"].values():
        if (set(row) != {"bytes", "sha256", "pcm_sha256", "sample_rate", "frames", "channels"}
                or type(row["bytes"]) is not int or not (b-a)*8 <= row["bytes"] <= (b-a)*8 + 1024**2
                or (row["frames"], row["sample_rate"], row["channels"]) != (b-a, 48000, 2)
                or any(not isinstance(row[k], str) or re.fullmatch(r"[a-f0-9]{64}", row[k]) is None for k in ("sha256", "pcm_sha256"))):
            raise BalagError("Processed source file geometry/hash binding differs.")
    expected_sum = {"members": [r["id"] for r in outputs], "stage": "post_master_gain_pre_master_effects",
                    "includes_final_master_effects": False, "target_file_exported": False}
    if manifest["pre_master_sum"] != expected_sum:
        raise BalagError("Processed source cannot claim a final nonlinear master sum.")
    bound_clock, work = _bind(manifest, scene, profile)
    declared = descriptor()
    attribution = (declared["attribution"] + "\n" + declared["license_id"] + "\n" + declared["source"] + "\n").encode()
    inputs = {"spatial-input/" + declared["file"]: {k: declared[k] for k in ("bytes", "sha256")},
              "spatial-input/ATTRIBUTION.txt": {"bytes": len(attribution), "sha256": hashlib.sha256(attribution).hexdigest()}}
    if (profile["schema_version"] != 3 or value["processed_source_manifest_id"] != manifest["id"]
            or any(value[k] != manifest[k] for k in ("job_id", "source_id", "source_render_receipt_id"))
            or value["scene_id"] != digest(scene) or value["profile_id"] != digest(profile)
            or value["clock"] != bound_clock or value["work"] != work
            or value["source_files"] != {n: manifest["files"][n] for n in names}
            or value["preserved_stereo_master"] != manifest["files"]["mix.wav"]
            or value["original_master_effects"] != manifest["master_effects"]
            or value["mastering"] != MASTER_POLICY or value["audition_gain_db"] != AUDITION_GAIN_DB
            or value["filter_dataset"] != declared or value["hrtf_inputs"] != inputs
            or value["encoding"] != ENCODING or value["decoder"] != decoder(profile["speakers"])
            or value["field_frame"] != "world-axes-at-authored-output-time-listener-origin"
            or value["execution"] != "plan_only"):
        raise BalagError("Processed field source/clock/scene/work/receiver/master binding differs.")
    impl = value["implementation"]
    if (set(impl) != {"contract", "files_sha256", "geometry_implementation", "id"}
            or impl["contract"] != "spatial-processed-field-implementation-v1"
            or impl["id"] != digest({k: v for k, v in impl.items() if k != "id"})):
        raise BalagError("Processed field implementation identity differs.")
    geometry = impl["geometry_implementation"]
    if (set(geometry) != {"contract", "files_sha256", "id"}
            or geometry["contract"] != "spatial-field-stream-plan-implementation-v1"
            or geometry["id"] != digest({k: v for k, v in geometry.items() if k != "id"})):
        raise BalagError("Processed field geometry implementation identity differs.")
    for row in (impl, geometry):
        files = row["files_sha256"]
        if (not isinstance(files, dict) or not 1 <= len(files) <= 32
                or any(not isinstance(n, str) or re.fullmatch(r"[a-z0-9_]+\.py", n) is None
                       or not isinstance(h, str) or re.fullmatch(r"[a-f0-9]{64}", h) is None for n, h in files.items())):
            raise BalagError("Processed field implementation file inventory differs.")
    return deepcopy(value)


def same_source_plan(a, b):
    ignored = {"id", "implementation"}
    return (a.get("contract") == b.get("contract") == CONTRACT
            and {k: v for k, v in a.items() if k not in ignored} == {k: v for k, v in b.items() if k not in ignored})
