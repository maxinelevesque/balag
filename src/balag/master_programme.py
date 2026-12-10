"""Immutable saved-master programme for consumers; no source restore or DSP.

The external programme ID anchors the original producer receipts and PCM. A
consumer validates this closed object, not the original synthesis workspace.
"""

import os
from pathlib import Path
import re
import shutil
import tempfile

from . import jobs, spatial_master_stage as stage, spatial_master as master
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .job_transport import _publish_new
from .project import digest

CONTRACT = "master-programme-v1"
MAX_METADATA = 8 * 1024**2
MAX_PCM_BYTES = 16 * 1024**3
MAX_CHUNKS = 128
HASH = re.compile("[a-f0-9]{64}\\Z")


def _hash(value):
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def _range(value):
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(type(x) is int for x in value)
        and 0 <= value[0] < value[1] <= 28800000
    )


def _validate(value, expected_id):
    if isinstance(value, dict) and value.get("contract") == "master-programme-v2":
        from .compiled_programme import validate
        return validate(value, expected_id)
    keys = {
        "contract",
        "source_id",
        "scene_id",
        "session_id",
        "intent_id",
        "selection",
        "profile",
        "channels",
        "sample_rate",
        "chunks",
        "id",
    }
    if (
        not isinstance(value, dict)
        or set(value) != keys
        or value["contract"] != CONTRACT
        or not _hash(expected_id)
        or value["id"] != expected_id
        or digest({k: v for k, v in value.items() if k != "id"}) != expected_id
        or not all(_hash(value[k]) for k in ("source_id", "scene_id", "session_id", "intent_id"))
        or not _range(value["selection"])
        or type(value["sample_rate"]) is not int
        or value["sample_rate"] != 48000
        or not isinstance(value["chunks"], list)
        or not 1 <= len(value["chunks"]) <= MAX_CHUNKS
    ):
        raise BalagError("Invalid master programme or external content identity.")
    profile = master.normalize(value["profile"])
    if profile["schema_version"] != 2 or value["channels"] != master.channels(profile):
        raise BalagError("Programme requires the declared saved twelve-channel master.")
    previous, cursor, total = None, 0, 0
    for index, row in enumerate(value["chunks"]):
        if not isinstance(row, dict) or set(row) != {"file", "receipt", "plan"}:
            raise BalagError("Invalid programme chunk structure.")
        receipt, plan = row["receipt"], row["plan"]
        stage._unseal(receipt, stage.CONTRACT)
        stage._unseal(plan, stage.PLAN)
        bounds = plan["output_original_frames"]
        expected_name = f"chunks/{index:04d}.wav"
        if (
            row["file"] != expected_name
            or not _range(bounds)
            or bounds[0] != cursor
            or bounds[1] - bounds[0] > stage.MAX_FRAMES
            or not all(
                _hash(plan[k]) for k in ("field_export_id", "source_chain_id", "state_in_id")
            )
            or not _hash(receipt["state_out_id"])
            or receipt["plan_id"] != plan["id"]
            or receipt["profile_id"] != digest(profile)
            or receipt["profile_id"] != plan["profile_id"]
            or plan["profile"] != profile
            or receipt["output_original_frames"] != bounds
            or receipt["source_binding"] != plan["source_binding"]
            or plan["source_binding"]["source_id"] != value["source_id"]
            or plan["source_binding"]["scene_id"] != value["scene_id"]
            or plan["source_binding"]["layout_id"] != master.layout(profile)["id"]
            or receipt["source_chain_id"] != plan["source_chain_id"]
            or receipt["implementation"] != plan["implementation"]
            or receipt["state_in_id"] != plan["state_in_id"]
            or plan["predecessor_id"] != (None if previous is None else previous["id"])
        ):
            raise BalagError("Programme chunk source/profile/clock/predecessor differs.")
        if previous is not None and (
            receipt["state_in_id"] != previous["state_out_id"]
            or receipt["files"]["prefix.f32"] != previous["files"]["tail.f32"]
            or receipt["source_chain_id"] != previous["source_chain_id"]
            or receipt["source_binding"] != previous["source_binding"]
        ):
            raise BalagError("Programme master-state or speaker-tail chain differs.")
        fact = receipt["files"]["speakers.wav"]
        if (
            set(fact) != {"bytes", "sha256"}
            or type(fact["bytes"]) is not int
            or fact["bytes"]
            != len(stage.speaker_header(bounds[1] - bounds[0], profile))
            + (bounds[1] - bounds[0]) * 48
            or not _hash(fact["sha256"])
        ):
            raise BalagError("Programme speaker PCM geometry differs.")
        total += fact["bytes"]
        cursor, previous = bounds[1], receipt
    if total > MAX_PCM_BYTES or cursor != value["selection"][1]:
        raise BalagError("Programme exceeds PCM bound or incomplete selected end.")
    return value


def read(directory, *, expected_id, verify=True):
    """Validate the external manifest and optionally actual closed PCM bytes."""
    root = _directory(directory)
    try:
        value = _validate(read_json(root / "programme.json", MAX_METADATA), expected_id)
        jobs._hash_file(root / "programme.json", maximum=MAX_METADATA)
        wanted = {"programme.json", *(r["file"] for r in value["chunks"])}
        actual = set()
        for path in root.rglob("*"):
            name = path.relative_to(root).as_posix()
            if name == "chunks" and path.is_dir() and not path.is_symlink():
                continue
            if name not in wanted:
                raise BalagError("Unregistered programme member.")
            actual.add(name)
            # read_regular/hash_file also refuse links and non-regular files.
            if verify and name != "programme.json":
                row = value["chunks"][int(path.stem)]
                if (
                    jobs._hash_file(path, maximum=stage.MAX_BYTES)
                    != chunk_fact(row)
                ):
                    raise BalagError("Programme PCM content changed.")
                with path.open("rb") as stream:
                    frames = chunk_frames(row)
                    header = stage.speaker_header(frames[1] - frames[0], value["profile"])
                    if stream.read(len(header)) != header:
                        raise BalagError("Programme PCM header differs.")
        if actual != wanted:
            raise BalagError("Programme is missing PCM members.")
        return value
    except (KeyError, TypeError, ValueError, IndexError, OSError) as error:
        raise BalagError("Invalid bounded master programme.") from error


def summary(value):
    return {
        "contract": value["contract"],
        "programme_id": value["id"],
        "source_id": value["source_id"],
        "scene_id": value["scene_id"],
        "selection": value["selection"],
        "chunks": len(value["chunks"]),
        "pcm_bytes": sum(chunk_fact(r)["bytes"] for r in value["chunks"]),
        "scope": "Saved original-zero master PCM and producer lineage; no synthesis, new master or codec acceptance.",
    }


def chunk_fact(row):
    return row["producer"]["pcm"] if "producer" in row else row["receipt"]["files"]["speakers.wav"]


def chunk_frames(row):
    return row["producer"]["frames"] if "producer" in row else row["plan"]["output_original_frames"]


def inspect(directory, *, expected_id):
    return summary(read(directory, expected_id=expected_id))


def create(directory, output, *, expected_session_id):
    """Publish once from existing fully checked master exports, with no DSP."""
    from . import spatial_processed_session as session
    from .processed_window_worker import lease

    directory = _directory(directory)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if (
        output.exists()
        or output.is_symlink()
        or output.is_relative_to(directory)
        or directory.is_relative_to(output)
    ):
        raise BalagError("Programme publication needs a new directory outside the session.")
    with lease(directory / "control.lock"):
        root, config, intent, progress = session._read(directory, expected_session_id)
        required = sum(
            row["artifact"]["expanded_bytes"]
            for key, row in progress["packets"].items()
            if key.startswith("master-")
        )
        if shutil.disk_usage(output.parent).free < required + 1024**3:
            raise BalagError("Insufficient programme publication space plus1GiBheadroom.")
        if intent["master_profile"]["schema_version"] != 2:
            raise BalagError("Programme requires immersive saved masters.")
        with tempfile.TemporaryDirectory(prefix=".master-programme-", dir=output.parent) as folder:
            staged = Path(folder) / "programme"
            (staged / "chunks").mkdir(parents=True)
            chunks = []
            for index, chunk in enumerate(intent["chunks"]):
                path = root / f"chunks/{index}/master"
                receipt, plan = stage.read_export(path)
                if (
                    receipt["id"]
                    != progress["packets"][f"master-{index}"]["artifact"]["artifact_id"]
                    or plan["field_export_id"]
                    != progress["packets"][f"field-{index}"]["artifact"]["artifact_id"]
                    or plan["output_original_frames"] != chunk["profile"]["output_frames"]
                ):
                    raise BalagError("Programme master differs from the session ledger.")
                name = f"chunks/{index:04d}.wav"
                with (staged / name).open("xb") as sink:
                    copied = jobs._hash_file(
                        path / "speakers.wav", copy_to=sink, maximum=stage.MAX_BYTES
                    )
                if copied != receipt["files"]["speakers.wav"]:
                    raise BalagError("Master changed while publishing programme.")
                chunks.append({"file": name, "receipt": receipt, "plan": plan})
            value = stage.seal(
                {
                    "contract": CONTRACT,
                    "source_id": intent["source_id"],
                    "scene_id": intent["scene_id"],
                    "session_id": config["id"],
                    "intent_id": intent["id"],
                    "selection": intent["audition_original_frames"],
                    "profile": intent["master_profile"],
                    "channels": master.channels(intent["master_profile"]),
                    "sample_rate": 48000,
                    "chunks": chunks,
                }
            )
            _validate(value, value["id"])
            raw = stage.encoded(value)
            if len(raw) > MAX_METADATA:
                raise BalagError("Programme manifest exceeds8MiB.")
            (staged / "programme.json").write_bytes(raw)
            _publish_new(staged, output)
    return summary(value)
