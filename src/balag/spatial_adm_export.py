"""Source-bound short ADM BWF candidate, separate from encoder/device acceptance."""

from copy import deepcopy
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field_export import write_json
from .spatial_speaker_delivery import (
    read_export as read_speaker,
    LABELS,
    identity as speaker_identity,
)
from .spatial_adm_metadata import metadata, routes, PROFILE_PDF_SHA256
from .spatial_adm_bwf import prefix, origination, inspect as inspect_master, copy_master, MAX_BYTES

FILES = {"master.wav", "plan.json", "reference-binaural.mp3", "ATTRIBUTION.txt"}
ENGINE_FILES = {
    "spatial_adm_metadata.py",
    "spatial_adm_bwf.py",
    "spatial_adm_export.py",
    "spatial_adm_transport.py",
}
SCOPE = (
    "Bounded source-bound static ADM BWF candidate with unchanged speaker PCM. "
    "External schema/Dolby interoperability, consumer mastering/encoding and iPhone playback "
    "remain separate; this file is not a consumer Atmos bitstream."
)


def schema():
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "id", "origination_utc"],
        "properties": {
            "schema_version": {"const": 1},
            "id": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,47}$"},
            "origination_utc": {
                "type": "string",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$",
            },
        },
    }


def normalize(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "id", "origination_utc"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or not isinstance(value["id"], str)
        or not re.fullmatch("[a-z][a-z0-9_-]{0,47}", value["id"])
    ):
        raise BalagError(
            "ADM profile requires version1, a bounded ID and explicit origination UTC."
        )
    origination(value["origination_utc"])
    return deepcopy(value)


def identity():
    files = {
        n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest()
        for n in sorted(ENGINE_FILES)
    }
    value = {
        "contract": "spatial-ADM-master-implementation-v1",
        "files_sha256": files,
        "speaker_reader_id": speaker_identity()["id"],
    }
    return {**value, "id": digest(value)}


def _sealed(value):
    return isinstance(value, dict) and value.get("id") == digest(
        {k: v for k, v in value.items() if k != "id"}
    )


def _from_speaker(record, source, selected, implementation):
    selected = normalize(selected)
    if (
        not _sealed(record)
        or not _sealed(source)
        or record.get("contract") != "spatial-speaker-delivery-export-v1"
        or source.get("contract") != "spatial-speaker-delivery-plan-v1"
        or record.get("plan_id") != source["id"]
        or record.get("implementation") != source.get("implementation")
        or type(source.get("frames")) is not int
        or not 1 <= source["frames"] <= 1440000
        or type(source.get("sample_rate")) is not int
        or source["sample_rate"] != 48000
        or [c["label"] for c in source["channels"]] != list(LABELS)
        or [c["file"] for c in source["channels"]] != [r["source_file"] for r in routes()]
    ):
        raise BalagError("ADM requires a sealed supported twelve-channel speaker source.")
    frames = source["frames"]
    master = record["pcm"]["master.wav"]
    if (
        master["frames"] != frames
        or master["channels"] != 12
        or master["sample_rate"] != 48000
        or master["bits_per_sample"] != 24
        or master["bytes"] != 44 + frames * 36
        or {k: master[k] for k in ("bytes", "sha256")} != record["files"]["master.wav"]
        or not re.fullmatch("[a-f0-9]{64}", master["pcm_sha256"])
    ):
        raise BalagError("ADM source master PCM identity/geometry differs.")
    first, last = source["source_field"]["source_output_frames"]
    if (
        type(first) is not int
        or type(last) is not int
        or not 0 <= first < last <= 28800000
        or last - first != frames
    ):
        raise BalagError("ADM source original-time geometry is inconsistent.")
    for name in ("reference-binaural.mp3", "ATTRIBUTION.txt"):
        row = record["files"][name]
        if (
            set(row) != {"bytes", "sha256"}
            or type(row["bytes"]) is not int
            or not 0 < row["bytes"] <= 2 * 1024**2
            or not isinstance(row["sha256"], str)
            or not re.fullmatch("[a-f0-9]{64}", row["sha256"])
        ):
            raise BalagError("ADM source reference/attribution identity is invalid.")
    data = metadata(frames)
    head = prefix(frames, selected["origination_utc"], source["id"])
    maximum = (
        len(head)
        + frames * 36
        + sum(record["files"][n]["bytes"] for n in ("reference-binaural.mp3", "ATTRIBUTION.txt"))
        + 1024**2
    )
    if maximum > MAX_BYTES:
        raise BalagError("ADM export exceeds its128MiBbound.")
    value = {
        "contract": "spatial-ADM-master-plan-v1",
        "profile": selected,
        "implementation": implementation,
        "source_speaker": {"receipt": deepcopy(record), "plan": deepcopy(source)},
        "frames": frames,
        "sample_rate": 48000,
        "original_source_frames": [first, last],
        "routes": routes(),
        "coordinate_adaptation": "speaker-role-to-Dolby-room-7.1bed-four-static-height-corners-v1",
        "official_profile_PDF_sha256": PROFILE_PDF_SHA256,
        "master": {
            "bytes": len(head) + frames * 36,
            "pcm_offset": len(head),
            "pcm_sha256": master["pcm_sha256"],
        },
        "metadata": {
            n: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            for n, raw in data.items()
        },
        "budget": {"maximum_derivative_bytes": maximum, "maximum_bytes": MAX_BYTES},
        "scope": SCOPE,
    }
    return {**value, "id": digest(value)}


def plan(directory, selected):
    selected = read_json(selected, 16384) if isinstance(selected, (str, Path)) else selected
    normalize(selected)
    record, source = read_speaker(directory)
    return _from_speaker(record, source, selected, identity())


def _same(a, b):
    return {k: v for k, v in a.items() if k not in ("id", "implementation")} == {
        k: v for k, v in b.items() if k not in ("id", "implementation")
    }


def read_export(directory):
    try:
        root = _directory(directory)
        value = read_json(root / "plan.json", 256 * 1024)
        record = read_json(root / "receipt.json", 256 * 1024)
        if (
            {p.name for p in root.iterdir()} != FILES | {"receipt.json"}
            or set(record)
            != {"contract", "plan_id", "implementation", "files", "master", "scope", "id"}
            or record["contract"] != "spatial-ADM-master-export-v1"
            or not _sealed(record)
            or not _sealed(value)
            or record["plan_id"] != value["id"]
            or record["implementation"] != value["implementation"]
            or set(record["files"]) != FILES
            or record["scope"] != SCOPE
        ):
            raise BalagError("ADM export receipt/inventory differs.")
        engine = value["implementation"]
        if (
            not _sealed(engine)
            or set(engine) != {"contract", "files_sha256", "speaker_reader_id", "id"}
            or engine["contract"] != "spatial-ADM-master-implementation-v1"
            or set(engine["files_sha256"]) != ENGINE_FILES
            or any(
                not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v)
                for v in [engine["speaker_reader_id"], *engine["files_sha256"].values()]
            )
        ):
            raise BalagError("ADM implementation binding is invalid.")
        source = value["source_speaker"]
        if _from_speaker(source["receipt"], source["plan"], value["profile"], engine) != value:
            raise BalagError("ADM plan differs from its source/metadata/route/timing bindings.")
        total = jobs._hash_file(root / "receipt.json")["bytes"]
        for name, expected in record["files"].items():
            actual = jobs._hash_file(
                root / name,
                maximum=MAX_BYTES
                if name == "master.wav"
                else 256 * 1024
                if name.endswith(".json")
                else 2 * 1024**2,
            )
            if actual != expected:
                raise BalagError("ADM artifact differs from its receipt.")
            total += actual["bytes"]
        if total > value["budget"]["maximum_derivative_bytes"] or total > MAX_BYTES:
            raise BalagError("ADM artifacts exceed the declared bounded inventory.")
        observed = inspect_master(
            root / "master.wav",
            value["frames"],
            value["profile"]["origination_utc"],
            source["plan"]["id"],
        )
        if observed != record["master"] or observed["pcm_sha256"] != value["master"]["pcm_sha256"]:
            raise BalagError("ADM master PCM/metadata differs from the original speaker source.")
        for name in ("reference-binaural.mp3", "ATTRIBUTION.txt"):
            if record["files"][name] != source["receipt"]["files"][name]:
                raise BalagError("ADM reference audition/attribution changed.")
        from .spatial_media import mp3_info

        mp3_info(root / "reference-binaural.mp3", frames=value["frames"])
        return record, value
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid ADM master/source binding shape.") from error


def inspect_export(directory):
    record, value = read_export(directory)
    return {
        "contract": record["contract"],
        "export_id": record["id"],
        "plan_id": value["id"],
        "source_speaker_export_id": value["source_speaker"]["receipt"]["id"],
        "master": record["master"],
        "bed_channels": 8,
        "static_height_objects": 4,
        "files": len(FILES) + 1,
        "scope": SCOPE,
    }


def _copy_reference(source, stage):
    for name in ("reference-binaural.mp3", "ATTRIBUTION.txt"):
        with (stage / name).open("xb") as output:
            jobs._hash_file(Path(source) / name, maximum=2 * 1024**2, copy_to=output)


def render(directory, selected, output):
    from .spatial_binaural import _guard
    from .job_transport import _publish_new

    _guard()
    value = plan(directory, selected)
    source = _directory(directory)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.is_relative_to(source):
        raise BalagError("ADM master must be outside its immutable source speaker export.")
    if output.exists() or output.is_symlink():
        stored, old = read_export(output)
        if not _same(old, value):
            raise BalagError(
                "Existing ADM master binds different source/profile/metadata; use a new output."
            )
        return {
            "execution": "not_started_complete_export",
            "preserved_implementation": stored["implementation"]["id"],
            "current_implementation": identity()["id"],
            "export": inspect_export(output),
        }
    with tempfile.TemporaryDirectory(prefix=".ADM-master-", dir=output.parent) as folder:
        stage = Path(folder) / "export"
        stage.mkdir()
        try:
            write_json(stage / "plan.json", value)
            observed = copy_master(
                source / "master.wav",
                stage / "master.wav",
                frames=value["frames"],
                created_utc=value["profile"]["origination_utc"],
                source_plan_id=value["source_speaker"]["plan"]["id"],
                expected_pcm_sha256=value["master"]["pcm_sha256"],
            )
            _copy_reference(source, stage)
            if plan(directory, selected) != value:
                raise BalagError("Source speaker export changed during ADM wrapping.")
            record = {
                "contract": "spatial-ADM-master-export-v1",
                "plan_id": value["id"],
                "implementation": value["implementation"],
                "files": {n: jobs._hash_file(stage / n) for n in sorted(FILES)},
                "master": observed,
                "scope": SCOPE,
            }
            write_json(stage / "receipt.json", {**record, "id": digest(record)})
            read_export(stage)
            _publish_new(stage, output)
        except BaseException:
            shutil.move(
                folder, output.with_name(output.name + "-incomplete-" + uuid.uuid4().hex[:12])
            )
            raise
    return {"execution": "complete", "export": inspect_export(output)}
