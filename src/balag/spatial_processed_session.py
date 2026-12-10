"""Serial processed-ensemble stages with independent capsules and recovery.

Cached status is metadata only. Verification/adoption uses the existing closed
source/field/master/receiver readers. This module neither submits providers nor
encodes consumers, and completed retries need no provider or DSP access.
"""

from contextlib import contextmanager
from copy import deepcopy
from functools import partial
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

from . import jobs, processed_source, spatial_processed_sequence as sequence
from . import processed_validation as validation
from . import spatial_master_stage as master, spatial_master_receiver as receiver
from .authoring import _directory
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .job_transport import _publish_new
from .processed_window_worker import lease
from .project import digest
from .render_journal import _atomic_json
from .spatial_processed_field import receiver_inputs

CONTRACT = "spatial-processed-session-v1"
PROGRESS = "spatial-processed-session-progress-v1"
MAX_METADATA = sequence.MAX_METADATA
MAX_ATTEMPTS = 64


def implementation():
    return digest({name:hashlib.sha256(read_regular(Path(__file__).with_name(name),2*1024**2)).hexdigest()
                   for name in ("spatial_processed_session.py","processed_validation.py","spatial_processed_extension.py")})


def _planner_implementation(intent):
    if "extension" not in intent:
        return sequence.implementation()
    from . import spatial_processed_extension as extension
    value = {"original_planner": sequence.implementation(),
             "extension_sha256": hashlib.sha256(read_regular(Path(extension.__file__), 2*1024**2)).hexdigest()}
    return {**value, "id": digest(value)}


def _hash(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _write(root, name, value):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _atomic_json(fd, name, value, MAX_METADATA)
    finally:
        os.close(fd)


def _progress(session_id, packets):
    return master.seal({"contract": PROGRESS, "session_id": session_id, "packets": packets})


def _specs(intent):
    """Topological execution order; unused declared source windows stay unrendered."""
    result, seen = [], set()
    for row in intent["chunks"]:
        job = row["source_job_id"]
        if job not in seen:
            result.append(("source-"+job, "source", job))
            seen.add(job)
        result.extend((kind+"-"+str(row["index"]), kind, row["index"])
                      for kind in sequence.stages(intent))
    return result


def _path(root, kind, item):
    return root / "sources" / item if kind == "source" else root / "chunks" / str(item) / kind


def _dependencies(intent, kind, item):
    if kind == "source":
        return []
    if kind == "field":
        return ["source-"+intent["chunks"][item]["source_job_id"]]
    if kind == "master":
        return ["field-"+str(item)] + (["master-"+str(item-1)] if item else [])
    return ["master-"+str(item)]


def _read(directory, expected_id):
    try:
        return _read_checked(directory, expected_id)
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration, OverflowError) as error:
        raise BalagError("Invalid processed session metadata or intent binding.") from error


def _read_checked(directory, expected_id):
    root = _directory(directory)
    config = master._unseal(read_json(root / "session.json", MAX_METADATA), CONTRACT)
    if (set(config) != {"contract", "intent_id", "receiver_files", "receiver_profile", "executor_sha256", "id"}
            or not _hash(expected_id) or config["id"] != expected_id
            or not _hash(config["executor_sha256"])):
        raise BalagError("Processed session requires its exact external session ID and closed configuration.")
    sequence.inspect(root / "intent", expected_id=config["intent_id"])
    intent = read_json(root / "intent/intent.json", MAX_METADATA)
    if receiver_inputs(root / "receiver") != config["receiver_files"]:
        raise BalagError("Processed session receiver snapshot changed.")
    receiver.normalize(config["receiver_profile"], intent["source_history_frames"][1])
    state = master._unseal(read_json(root / "progress.json", MAX_METADATA), PROGRESS)
    allowed = {s[0] for s in _specs(intent)}
    if (set(state) != {"contract", "session_id", "packets", "id"}
            or state["session_id"] != config["id"] or not isinstance(state["packets"], dict)
            or not set(state["packets"]) <= allowed):
        raise BalagError("Processed session progress belongs to another request or unknown stage.")
    for key, row in state["packets"].items():
        if (not isinstance(row, dict) or set(row) != {"artifact", "capsule"}
                or not isinstance(row["artifact"], dict) or not isinstance(row["capsule"], dict)
                or not _hash(row["artifact"].get("artifact_id"))
                or not _hash(row["artifact"].get("plan_id"))
                or type(row["artifact"].get("expanded_bytes")) is not int
                or not 0 < row["artifact"]["expanded_bytes"] <= sequence.BATCH_BYTES
                or set(row["capsule"]) != {"kind", "artifact_id", "bytes", "sha256"}
                or not _hash(row["capsule"]["artifact_id"])
                or not _hash(row["capsule"].get("sha256"))
                or type(row["capsule"].get("bytes")) is not int
                or not 0 < row["capsule"]["bytes"] <= sequence.BATCH_BYTES):
            raise BalagError("Invalid recorded processed-session packet: "+key)
    for name in ("sources", "chunks", "packets", "incoming", "attempts"):
        _directory(root / name)
    if (sum(r["artifact"]["expanded_bytes"] for r in state["packets"].values()) > sequence.MAX_STAGE_BYTES
            or sum(r["capsule"]["bytes"] for r in state["packets"].values()) > sequence.MAX_STAGE_BYTES):
        raise BalagError("Recorded processed session exceeds its stage/packet bounds.")
    return root, config, intent, state


def create(intent_directory, snapshot, output, *, expected_intent_id, receiver_profile=None):
    intent_directory, snapshot = _directory(intent_directory), _directory(snapshot)
    sequence.inspect(intent_directory, expected_id=expected_intent_id)
    intent = read_json(Path(intent_directory) / "intent.json", MAX_METADATA)
    if not _hash(expected_intent_id):
        raise BalagError("Session creation requires an explicit external intent ID.")
    profile = receiver.default_profile() if receiver_profile is None else (
        read_json(receiver_profile, 16384) if isinstance(receiver_profile, (str, Path)) else receiver_profile)
    profile = receiver.normalize(profile, intent["source_history_frames"][1])
    files = receiver_inputs(snapshot)
    config = master.seal({"contract": CONTRACT, "intent_id": intent["id"], "receiver_files": files,
                          "receiver_profile": profile, "executor_sha256": implementation()})
    output = Path(os.path.abspath(output))
    if output.is_relative_to(intent_directory) or output.is_relative_to(snapshot):
        raise BalagError("Processed session must be outside its immutable intent and receiver inputs.")
    _directory(output.parent)
    if output.exists() or output.is_symlink():
        return inspect(output, expected_id=config["id"])
    with tempfile.TemporaryDirectory(prefix=".processed-session-", dir=output.parent) as folder:
        stage = Path(folder) / "session"
        stage.mkdir()
        if "extension" in intent:
            from .spatial_processed_extension import save
            save(intent,stage/"intent")
        else:
            sequence.save(intent, stage / "intent")
        for name in files:
            target = stage / "receiver" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(read_regular(Path(snapshot) / name, 2*1024**2))
        if receiver_inputs(stage / "receiver") != files:
            raise BalagError("Receiver changed while creating processed session.")
        for name in ("sources", "chunks", "packets", "incoming", "attempts"):
            (stage / name).mkdir()
        (stage / "control.lock").touch(mode=0o600)
        _write(stage, "session.json", config)
        _write(stage, "progress.json", _progress(config["id"], {}))
        _publish_new(stage, output)
    return inspect(output, expected_id=config["id"])


def _artifact(root, config, intent, packets, kind, item, directory=None):
    proof=validation.CURRENT.get()
    if proof is None:
        return _artifact_uncached(root,config,intent,packets,kind,item,directory)
    path=_path(root,kind,item) if directory is None else directory
    # Bind proofs to actual configuration and immediate dependency facts, not
    # only caller-provided IDs or a persisted "verified" flag.
    key=(str(Path(path).absolute()),kind,item,digest(config),digest(intent),
         digest({key:packets.get(key) for key in _dependencies(intent,kind,item)}))
    return proof.checked(key,path,lambda:_artifact_uncached(root,config,intent,packets,kind,item,directory))


def _artifact_uncached(root, config, intent, packets, kind, item, directory=None):
    for key in _dependencies(intent, kind, item):
        if key not in packets:
            raise BalagError("Processed stage requires its verified predecessor packet: "+key)
    path = _path(root, kind, item) if directory is None else directory
    if kind == "source":
        expected = next(r for r in intent["source_windows"] if r["job_id"] == item)
        value = processed_source.inspect(path, max_bytes=jobs.MAX_METADATA)
        if value["plan_id"] != expected["id"] or value["source_id"] != intent["source_id"]:
            raise BalagError("Processed source packet differs from the intended window.")
        return {"artifact_id": value["id"], "plan_id": value["plan_id"],
                "source_runtime_id": digest(value["source_runtime"]),
                "expanded_bytes": expected["budget"]["maximum_selected_return_bytes"]}
    chunk = intent["chunks"][item]
    if kind == "field":
        from .spatial_field_stream_export import read_export
        record, value = read_export(path)
        source = packets["source-"+chunk["source_job_id"]]["artifact"]
        if (record["contract"] != "spatial-processed-field-export-v1"
                or value["scene"] != intent["scene"] or value["profile"] != chunk["profile"]
                or value["job_id"] != chunk["source_job_id"]
                or value["processed_source_manifest_id"] != source["artifact_id"]
                or value["processed_source_manifest"]["plan_id"] != chunk["source_plan_id"]
                or value["clock"] != chunk["clock"] or value["work"] != chunk["work"]
                or value["hrtf_inputs"] != config["receiver_files"]):
            raise BalagError("Processed field packet differs from the exact intent/source/receiver.")
        extra = {"source_runtime_id": source["source_runtime_id"],
                 "field_runtime_id": digest(record["runtime"]),
                 "field_implementation_id": record["implementation"]["id"]}
    elif kind == "master":
        record, value = master.read_export(path)
        previous = packets["master-"+str(item-1)]["artifact"] if item else None
        if (value["field_export_id"] != packets["field-"+str(item)]["artifact"]["artifact_id"]
                or value["profile"] != intent["master_profile"]
                or value["output_original_frames"] != chunk["profile"]["output_frames"]
                or value["predecessor_id"] != (previous["artifact_id"] if previous else None)
                or (previous and (record["state_in_id"] != previous["state_out_id"]
                    or value["prefix_file"] != previous["tail_file"]
                    or value["source_chain_id"] != previous["source_chain_id"]))):
            raise BalagError("Processed master packet differs from its actual contiguous field/predecessor.")
        extra = {"source_chain_id": value["source_chain_id"], "state_out_id": record["state_out_id"],
                 "tail_file": record["files"]["tail.f32"]}
    else:
        record, value = receiver.read_export(path)
        actual_master = packets["master-"+str(item)]["artifact"]
        if (value["master_export_id"] != actual_master["artifact_id"]
                or value["profile"] != config["receiver_profile"]
                or value["receiver_files"] != config["receiver_files"]
                or value["source_chain_id"] != actual_master["source_chain_id"]
                or value["output_original_frames"] != chunk["profile"]["output_frames"]):
            raise BalagError("Processed receiver packet differs from its actual master/profile/clock.")
        extra = {"receiver_implementation_id": record["implementation"]["id"],
                 "receiver_runtime_id": digest({k: record[k] for k in ("runtime", "filter_runtime")})}
    count = sum(r["bytes"] for r in record["files"].values()) + jobs._hash_file(Path(path) / "receipt.json")["bytes"]
    return {"artifact_id": record["id"], "plan_id": value["id"], "expanded_bytes": count, **extra}


def _transport(kind):
    if kind == "source":
        from .processed_source_transport import export_job, import_job
        return export_job, import_job, "job_id", sequence.BATCH_BYTES
    if kind == "field":
        from .spatial_field_transport import export_capsule, import_capsule
        return partial(export_capsule, profile_version=3), partial(import_capsule, profile_version=3), "export_id", 128*1024**2
    if kind == "master":
        from .spatial_master_transport import export_capsule, import_capsule, MAX_ARCHIVE_BYTES
    else:
        from .spatial_master_receiver_transport import export_capsule, import_capsule, MAX_ARCHIVE_BYTES
    return export_capsule, import_capsule, "export_id", MAX_ARCHIVE_BYTES


def _consistent(packets, key, artifact):
    for name, value in artifact.items():
        if name in {"source_runtime_id", "field_runtime_id", "field_implementation_id",
                    "receiver_runtime_id", "receiver_implementation_id"}:
            if any(name in r["artifact"] and r["artifact"][name] != value
                   for k, r in packets.items() if k != key):
                raise BalagError("Processed sequence refuses a changed actual producer/runtime chain.")


def _finish(root, config, intent, packets, spec, incoming_packet=None, owned_incoming=False):
    key, kind, item = spec
    artifact = _artifact(root, config, intent, packets, kind, item)
    _consistent(packets, key, artifact)
    pack, _, identity_key, maximum = _transport(kind)
    packet = root / "packets" / (key+".tar.gz")
    old = packets.get(key)
    if old is not None:
        if old["capsule"]["kind"] != kind or old["capsule"]["artifact_id"] != (item if kind == "source" else artifact["artifact_id"]):
            raise BalagError("Recorded capsule identity differs from the intended verified stage.")
        if incoming_packet is not None:
            incoming = validation.packet_fact(incoming_packet, maximum=maximum)
            if incoming != {k: old["capsule"][k] for k in ("bytes", "sha256")}:
                raise BalagError("Incoming packet differs from the previously recorded exact archive.")
            if not packet.exists() and not packet.is_symlink():
                _publish_new(incoming_packet, packet)
        if (old["artifact"] != artifact
                or validation.packet_fact(packet, maximum=maximum) != {k: old["capsule"][k] for k in ("bytes", "sha256")}):
            raise BalagError("Recorded processed stage or capsule changed; preserve the evidence.")
        return
    # Deterministic re-packing also authenticates a packet received/published
    # before the progress update. Never overwrite a mismatching existing file.
    with tempfile.TemporaryDirectory(prefix=".packet-", dir=root / "incoming") as folder:
        staged = Path(folder) / "packet.tar.gz"
        expected = item if kind == "source" else artifact["artifact_id"]
        if incoming_packet is None:
            exported = pack(_path(root, kind, item), staged)
            if exported[identity_key] != expected:
                raise BalagError("Packed processed stage identity changed.")
        elif owned_incoming:
            incoming_packet=Path(incoming_packet)
            if incoming_packet.parent.parent!=root/"incoming" or incoming_packet.name!="packet.tar.gz":
                raise BalagError("Owned packet publication requires the session incoming directory.")
            exported=validation.packet_fact(incoming_packet,maximum=maximum)
            _publish_new(incoming_packet,staged)
        else:
            with staged.open("xb") as sink:
                exported = validation.packet_fact(incoming_packet, copy_to=sink, maximum=maximum)
        capsule = {"kind": kind, "artifact_id": expected, **{k: exported[k] for k in ("bytes", "sha256")}}
        if packet.exists() or packet.is_symlink():
            if validation.packet_fact(packet, maximum=maximum) != {k: capsule[k] for k in ("bytes", "sha256")}:
                raise BalagError("Unregistered packet differs from the verified stage; preserve it.")
        else:
            _publish_new(staged, packet)
    candidate = {**packets, key: {"artifact": artifact, "capsule": capsule}}
    if (sum(r["artifact"]["expanded_bytes"] for r in candidate.values()) > sequence.MAX_STAGE_BYTES
            or sum(r["capsule"]["bytes"] for r in candidate.values()) > sequence.MAX_STAGE_BYTES):
        raise BalagError("Processed session exceeds its explicit16GiBstage or separate packet bound.")
    _write(root, "progress.json", _progress(config["id"], candidate))
    packets.update(candidate)


def inspect(directory, *, expected_id, verify=False, max_bytes=12000):
    root, config, intent, state = _read(directory, expected_id)
    specs, packets = _specs(intent), state["packets"]
    if verify:
        for spec in specs:
            key, kind, item = spec
            if key in packets:
                if not _path(root, kind, item).exists():
                    raise BalagError("Recorded processed artifact is missing; restore its retained packet.")
                _finish(root, config, intent, packets, spec)
    prefix = 0
    while prefix < len(intent["chunks"]) and all(k+"-"+str(prefix) in packets for k in sequence.stages(intent)):
        prefix += 1
    missing = next((s[0] for s in specs if s[0] not in packets), None)
    result = {"contract": "spatial-processed-session-status-v1", "session_id": config["id"],
              "intent_id": intent["id"], "source_id": intent["source_id"], "scene_id": intent["scene_id"],
              "selected_bars": intent["selected_bars"], "audition_original_frames": intent["audition_original_frames"],
              "completed_chunks": prefix, "planned_chunks": len(intent["chunks"]),
              "recorded_packets": len(packets), "next_missing_stage": missing,
              "expanded_stage_bytes": sum(r["artifact"]["expanded_bytes"] for r in packets.values()),
              "packet_bytes": sum(r["capsule"]["bytes"] for r in packets.values()),
              "complete": missing is None, "artifact_verification": "verified" if verify else "not_performed_cached_metadata_only",
              "remote_liveness": "not_observed", "consumer": "not_produced",
              "scope": "Recorded serial-stage progress; optional closed-artifact verification. No provider dispatch, consumer encoding, listening or Atmos acceptance."}
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_METADATA or len(master.encoded(result)) > max_bytes:
        raise BalagError("Processed session status exceeds its JSON bound.")
    return result


def _inputs(root, intent, source_jobs):
    from .processed_source_transport import export_job, import_job
    provided = {}
    expected = {r["job_id"]: r for r in intent["source_windows"]}
    for directory in source_jobs:
        path = _directory(directory)
        value = processed_source.plan(path, max_bytes=jobs.MAX_METADATA)
        if value["job_id"] in provided or value["job_id"] not in expected or value != expected[value["job_id"]]:
            raise BalagError("Provided processed source differs from an exact unique intended window.")
        provided[value["job_id"]] = path
    paths = []
    for job_id, value in expected.items():
        target = root / "sources" / job_id
        if not target.exists():
            if job_id not in provided:
                raise BalagError("Missing intended source window input: "+job_id)
            with tempfile.TemporaryDirectory(prefix=".source-input-", dir=root / "incoming") as folder:
                packet, staged = Path(folder) / "source.tar.gz", Path(folder) / "job"
                row = export_job(provided[job_id], packet)
                import_job(packet, staged, expected_job_id=job_id, expected_sha256=row["sha256"])
                if processed_source.plan(staged, max_bytes=jobs.MAX_METADATA) != value:
                    raise BalagError("Source changed while importing its exact session input.")
                _publish_new(staged, target)
        if processed_source.plan(target, max_bytes=jobs.MAX_METADATA) != value:
            raise BalagError("Stored session source differs from the intended window.")
        paths.append(target)
    if "extension" in intent:
        from .spatial_processed_extension import reproduce
        planned = reproduce(intent,paths)
    else:
        planned = sequence.plan(paths, intent["scene"], bars="-".join(map(str, intent["selected_bars"])),
            pose_id=intent["profile"]["pose_id"], checkpoint_frames=intent["profile"]["checkpoint_frames"],
            master_profile=intent["master_profile"], consumer_profile=intent.get("consumer_profile"))
    if planned != intent:
        raise BalagError("Actual processed source inputs do not reproduce the frozen sequence intent.")


def _render(root, config, intent, kind, item, pool):
    if kind == "source":
        from .processed_window_worker import execute
        return execute(_path(root, kind, item), pool)
    chunk = intent["chunks"][item]
    output = _path(root, kind, item)
    output.parent.mkdir(exist_ok=True)
    if kind == "field":
        from .spatial_field_stream_render import render_processed
        return render_processed(root / "sources" / chunk["source_job_id"], intent["scene"],
            chunk["profile"], root / "receiver", output)
    if kind == "master":
        from .spatial_master_stage_render import render
        previous = _path(root, "master", item-1) if item else None
        previous_id = master.read_export(previous)[0]["id"] if previous is not None else None
        return render(_path(root, "field", item), intent["master_profile"], output,
                      predecessor=previous, predecessor_id=previous_id)
    from .spatial_master_receiver_render import render
    return render(_path(root, "master", item), root / "receiver", output, profile=config["receiver_profile"])


def _admit(root, intent):
    required = intent["budget"]["minimum_scratch_free_bytes"] + intent["budget"]["retained_stage_maximum_bytes"] + sequence.BATCH_BYTES
    if shutil.disk_usage(root).free < required:
        raise BalagError("Insufficient scratch for processed stages, separate packet copies and private pool.")


def work(directory, *, expected_id, pool, source_jobs=(), max_steps=416):
    root = _directory(directory)
    if type(max_steps) is not int or not 1 <= max_steps <= 416:
        raise BalagError("Processed work requires1..416serial stage steps.")
    with lease(root / "control.lock"), validation.scope() as proof:
        root, config, intent, state = _read(root, expected_id)
        packets, specs = deepcopy(state["packets"]), _specs(intent)
        # Validate registered work and adopt closed stages published before an
        # interrupted progress update. This path performs no rendering.
        for spec in specs:
            key, kind, item = spec
            if key in packets:
                _finish(root, config, intent, packets, spec)
            elif _path(root, kind, item).exists() and all(k in packets for k in _dependencies(intent, kind, item)):
                if kind != "source" or "render" in jobs.status(_path(root, kind, item))["verified_stages"]:
                    _finish(root, config, intent, packets, spec)
        if len(packets) == len(specs):
            with proof.fresh():
                verified = inspect(root, expected_id=expected_id, verify=True)
            return {**verified, "execution": "not_started_complete_session"}
        from .processed_window_worker import _guard
        _guard()
        if config["executor_sha256"] != implementation() or intent["implementation"] != _planner_implementation(intent):
            raise BalagError("Unfinished processed execution requires its pinned session/planner implementation.")
        pool = Path(os.path.abspath(pool))
        if pool.is_relative_to(root) or root.is_relative_to(pool):
            raise BalagError("Private source pool must be outside the processed session.")
        _admit(root, intent)
        _inputs(root, intent, source_jobs)
        if len(list((root / "attempts").iterdir())) >= MAX_ATTEMPTS:
            raise BalagError("Processed session retains at most64attempts; archive evidence before continuing.")
        attempt = {"contract": "spatial-processed-session-attempt-v1", "session_id": config["id"],
                   "executor_sha256": implementation(), "outcome": "started", "stages_completed": []}
        name = uuid.uuid4().hex+".json"
        _write(root / "attempts", name, attempt)
        try:
            for spec in specs:
                key, kind, item = spec
                if key in packets:
                    continue
                attempt["active_stage"] = key
                _write(root / "attempts", name, attempt)
                from .progress import emit
                emit("processed-session", "started", item=key, current=len(packets), total=len(specs))
                _render(root, config, intent, kind, item, pool)
                _finish(root, config, intent, packets, spec)
                emit("processed-session", "complete", item=key, current=len(packets), total=len(specs))
                attempt["stages_completed"].append(key)
                _write(root / "attempts", name, attempt)
                if len(attempt["stages_completed"]) >= max_steps:
                    break
            attempt["outcome"] = "complete" if len(packets) == len(specs) else "bounded_partial"
        except BaseException as error:
            attempt.update(outcome="failed", error_kind=type(error).__name__, error=str(error)[:4096])
            raise
        finally:
            _write(root / "attempts", name, attempt)
        with proof.fresh():
            verified = inspect(root, expected_id=expected_id, verify=True)
        return {**verified, "execution": attempt["outcome"], "validation": proof.report()}


def adopt(directory, archive, *, expected_id, stage, expected_artifact_id, expected_sha256):
    root=_directory(directory)
    with lease(root/"control.lock"):
        return _adopt_locked(root,archive,expected_id=expected_id,stage=stage,
            expected_artifact_id=expected_artifact_id,expected_sha256=expected_sha256)


def _adopt_locked(root, archive, *, expected_id, stage, expected_artifact_id, expected_sha256,
                  verified_batch=False):
    if not _hash(expected_artifact_id) or not _hash(expected_sha256):
        raise BalagError("Packet adoption requires explicit external artifact and archive SHA256 IDs.")
    root, config, intent, state = _read(root, expected_id)
    spec = next((s for s in _specs(intent) if s[0] == stage), None)
    if spec is None:
        raise BalagError("Unknown intended processed stage.")
    key, kind, item = spec
    # A batch authenticated the whole prefix on entry and authenticates it
    # freshly again before success. During that lease, only immediate links
    # need revisiting for each new closed packet. Single adoption retains its
    # original full-prefix check. No persisted flag grants this authority.
    dependencies = set(_dependencies(intent, kind, item)) if verified_batch else None
    for other in _specs(intent):
        if (other[0] in state["packets"] and other[0] != key
                and (dependencies is None or other[0] in dependencies)):
            _finish(root, config, intent, state["packets"], other)
    _, unpack, identity_key, maximum = _transport(kind)
    if sum(1 for _ in (root / "incoming").iterdir()) >= MAX_ATTEMPTS:
        raise BalagError("Processed session retains at most64incoming attempts; preserve/archive them before continuing.")
    incoming = root / "incoming" / uuid.uuid4().hex
    incoming.mkdir()
    _write(incoming, "request.json", {"stage": stage, "session_id": expected_id,
        "artifact_id": expected_artifact_id, "sha256": expected_sha256})
    packet, target = incoming / "packet.tar.gz", _path(root, kind, item)
    with packet.open("xb") as sink:
        row = validation.packet_fact(Path(archive), copy_to=sink, maximum=maximum)
    if row["sha256"] != expected_sha256:
        raise BalagError("Incoming processed packet SHA256 differs; retained for inspection.")
    staged = incoming / "artifact"
    unpack(packet, staged, **{"expected_"+identity_key: expected_artifact_id, "expected_sha256": expected_sha256})
    artifact = _artifact(root, config, intent, state["packets"], kind, item, staged)
    _consistent(state["packets"], key, artifact)
    if kind == "source" and target.exists() and "render" not in jobs.status(target)["verified_stages"]:
        # Preserve exact incoming object IDs and receipts. Publishing a new
        # ordinary stage would assign another object/receipt identity.
        with lease(target / "execution.lock"), jobs._locked(target, write=True):
            request = jobs._request(target)
            if jobs._inspect(target, request)["invalid"] or request != jobs._request(staged):
                raise BalagError("Existing source input is invalid or changed; incoming evidence retained.")
            if jobs._stage(target, "render", jobs._request(target), None) is not None:
                raise BalagError("Source advanced during adoption; inspect the retained packet.")
            prior = None
            for name in jobs.status(staged)["verified_stages"]:
                receipt = jobs._stage(staged, name, jobs._request(staged), prior)
                prior = receipt["receipt_id"]
                object_path = target / "objects" / receipt["object"]
                if object_path.exists() or object_path.is_symlink():
                    _directory(object_path)
                    if ({p.name for p in object_path.iterdir()} != set(receipt["files"])
                            or any(jobs._hash_file(object_path / n) != r for n,r in receipt["files"].items())):
                        raise BalagError("Existing source object differs; incoming evidence retained.")
                else:
                    _publish_new(staged / "objects" / receipt["object"], object_path)
                _write(target / "stages", name+".json", receipt)
    elif target.exists() or target.is_symlink():
        if _artifact(root, config, intent, state["packets"], kind, item) != artifact:
            raise BalagError("Existing processed stage differs; incoming evidence retained.")
    else:
        target.parent.mkdir(exist_ok=True)
        _publish_new(staged, target)
    _finish(root, config, intent, state["packets"], spec, incoming_packet=packet, owned_incoming=True)
    shutil.rmtree(incoming)
    return inspect(root, expected_id=expected_id)


@contextmanager
def adoption_batch(directory, *, expected_id, metrics=None, reuse_validation=True, verified_status=None):
    """Own one lease; preserve all checks and discard all proofs on exit."""
    root=_directory(directory)
    with lease(root/"control.lock"), validation.scope(reuse=reuse_validation) as proof:
        root,config,intent,state=_read(root,expected_id)
        for spec in _specs(intent):
            if spec[0] in state["packets"]:
                _finish(root,config,intent,state["packets"],spec)
        def adopt_packet(archive, *, stage, expected_artifact_id, expected_sha256):
            return _adopt_locked(root,archive,expected_id=expected_id,stage=stage,
                expected_artifact_id=expected_artifact_id,expected_sha256=expected_sha256,
                verified_batch=reuse_validation)
        try:
            yield adopt_packet
            # A completed operation is rechecked without any reused proof.
            with proof.fresh():
                status=inspect(root,expected_id=expected_id,verify=True)
                if verified_status is not None:
                    verified_status.update(status)
        finally:
            if metrics is not None:
                metrics.update(proof.report())
