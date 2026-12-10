"""Closed complete field-sequence inspection and assembly from verified checkpoints."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import uuid

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field_export import write_json
from .spatial_field_sequence import (
    validate_plan,
    child_plan,
    semantic_id,
    MAX_PLAN_BYTES,
    MAX_BYTES,
)
from .spatial_field_sequence_cache import locked, read_binding, _inspect
from .spatial_field_stream import same_source_plan
from .spatial_field_stream_export import read_export as read_chunk
from .spatial_field_sequence_media import pcm_identity, encode
from .spatial_media import mp3_info
from .job_transport import _publish_new

FILES = {"plan.json", "stereo.mp3", "binaural.mp3", "ATTRIBUTION.txt"}
ENGINE_FILES = (
    "spatial_field_sequence_render.py",
    "spatial_field_sequence_cache.py",
    "spatial_field_sequence_export.py",
    "spatial_field_sequence_media.py",
)
SCOPE = "Closed original-clock first-order field sequence with independently bound chunk engines and fixed continuous reference auditions. No live tracking, physical calibration or Atmos/device acceptance."


def identity():
    from .spatial_field_stream_render import identity as field_identity

    value = {
        "contract": "spatial-field-sequence-export-implementation-v1",
        "files_sha256": {
            n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest()
            for n in ENGINE_FILES
        },
        "field_reader_id": field_identity()["id"],
    }
    return {**value, "id": digest(value)}


def chunks(root, value):
    root = _directory(root)
    folder = _directory(root / "chunks")
    declared = value["work"]["chunks"]
    if {p.name for p in folder.iterdir()} != {r["key"] for r in declared}:
        raise BalagError("Complete field sequence requires exactly every declared checkpoint.")
    rows = []
    files = {}
    for row in declared:
        directory = folder / row["key"]
        record, actual = read_chunk(directory)
        if not same_source_plan(actual, child_plan(value, row["index"])):
            raise BalagError("Sequence checkpoint differs from its declared original source/work.")
        rows.append(
            {
                "index": row["index"],
                "key": row["key"],
                "output_frames": row["output_frames"],
                "export_id": record["id"],
                "plan_id": actual["id"],
                "implementation": record["implementation"],
            }
        )
        prefix = "chunks/" + row["key"] + "/"
        files.update({prefix + n: f for n, f in record["files"].items()})
        files[prefix + "receipt.json"] = jobs._hash_file(directory / "receipt.json")
    return rows, files


def read_export(directory):
    try:
        root = _directory(directory)
        if {p.name for p in root.iterdir()} != FILES | {"receipt.json", "chunks"}:
            raise BalagError("Field sequence export inventory differs.")
        value = validate_plan(read_json(root / "plan.json", MAX_PLAN_BYTES))
        record = read_json(root / "receipt.json", MAX_PLAN_BYTES)
        if (
            set(record)
            != {
                "contract",
                "plan_id",
                "implementation",
                "chunks",
                "files",
                "auditions",
                "geometry",
                "scope",
                "id",
            }
            or record["contract"] != "spatial-field-sequence-export-v1"
            or record["id"] != digest({k: v for k, v in record.items() if k != "id"})
            or record["plan_id"] != value["id"]
            or record["scope"] != SCOPE
        ):
            raise BalagError("Invalid field sequence receipt binding.")
        engine = record["implementation"]
        if (
            set(engine) != {"contract", "files_sha256", "field_reader_id", "id"}
            or engine["contract"] != "spatial-field-sequence-export-implementation-v1"
            or engine["id"] != digest({k: v for k, v in engine.items() if k != "id"})
            or set(engine["files_sha256"]) != set(ENGINE_FILES)
            or not isinstance(engine["field_reader_id"], str)
            or not re.fullmatch("[a-f0-9]{64}", engine["field_reader_id"])
            or any(
                not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h)
                for h in engine["files_sha256"].values()
            )
        ):
            raise BalagError("Field sequence implementation binding differs.")
        rows, files = chunks(root, value)
        files.update(
            {
                n: jobs._hash_file(
                    root / n, maximum=MAX_PLAN_BYTES if n.endswith(".json") else 32 * 1024**2
                )
                for n in FILES
            }
        )
        if record["chunks"] != rows or record["files"] != files:
            raise BalagError("Field sequence actual chunks/files differ from its receipt.")
        total = (
            sum(f["bytes"] for f in files.values())
            + jobs._hash_file(root / "receipt.json")["bytes"]
        )
        if total > min(MAX_BYTES, value["work"]["budget"]["maximum_derivative_bytes"]):
            raise BalagError("Field sequence exceeds its declared aggregate byte budget.")
        expected_geometry = {
            "sample_rate": 48000,
            "frames": value["work"]["frames"],
            "source_output_frames": value["profile"]["output_frames"],
        }
        if record["geometry"] != expected_geometry or set(record["auditions"]) != {
            "stereo",
            "binaural",
        }:
            raise BalagError("Field sequence geometry/audition roles differ.")
        for role in ("stereo", "binaural"):
            row = record["auditions"][role]
            if (
                row["contract"] != "spatial-field-sequence-audition-v1"
                or row["role"] != role
                or row["source_pcm"] != pcm_identity(root, value, role)
                or row["codec"] != mp3_info(root / (role + ".mp3"), frames=value["work"]["frames"])
                or row["gain_db"]
                != value["source"]["audition_gain_db"][
                    "stereo_diagnostic" if role == "stereo" else role
                ]
            ):
                raise BalagError("Continuous field audition PCM/codec/gain differs.")
        return record, value
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid field sequence export shape or numerical binding.") from error


def inspect_export(directory):
    record, value = read_export(directory)
    return {
        "contract": record["contract"],
        "export_id": record["id"],
        "plan_id": value["id"],
        "geometry": record["geometry"],
        "chunks": len(record["chunks"]),
        "files": len(record["files"]) + 1,
        "auditions": record["auditions"],
        "implementation": record["implementation"],
        "scope": record["scope"],
    }


def finalize(cache, output):
    """Worker-only assembly and atomic rename: completed chunk bytes are not copied."""
    from .spatial_binaural import _guard

    _guard()
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    cache = _directory(cache)
    if output.is_relative_to(cache) or cache.is_relative_to(output):
        raise BalagError("Final sequence and checkpoint cache must be disjoint directories.")
    with locked(cache) as root:
        value, marker = read_binding(root)
        if value is None:
            raise BalagError("Restore the published sequence referenced by this completed cache.")
        if output.exists() or output.is_symlink():
            record, old = read_export(output)
            if semantic_id(old) != semantic_id(value):
                raise BalagError("Existing sequence binds different source/profile/work.")
            return {"execution": "not_started_complete_export", "export": inspect_export(output)}
        state = _inspect(root)
        if state["pending_indices"]:
            raise BalagError("Cannot publish a sequence with pending field checkpoints.")
        bundle = root / "bundle"
        if (bundle / "receipt.json").exists() or (bundle / "receipt.json").is_symlink():
            # A completed claim must validate; corruption never triggers replacement.
            record, _ = read_export(bundle)
        else:
            extra = 2 * (value["work"]["frames"] // 48000 + 1) * 24000 + MAX_PLAN_BYTES
            if state["cache_bytes"] + extra > MAX_BYTES or shutil.disk_usage(root).free < extra:
                raise BalagError(
                    "Insufficient sequence byte/disk budget for continuous auditions; retain existing checkpoints."
                )
            attempt = root / "attempts" / ("auditions-" + uuid.uuid4().hex[:12])
            attempt.mkdir()
            # A prior interrupted assembly is unclaimed scratch, retained before reuse.
            for name in ("stereo.mp3", "binaural.mp3", "ATTRIBUTION.txt"):
                if (bundle / name).exists() or (bundle / name).is_symlink():
                    _publish_new(bundle / name, attempt / ("prior-" + name))
            auditions = {}
            for role in ("stereo", "binaural"):
                auditions[role] = encode(bundle, value, role, attempt / (role + ".mp3"))
                _publish_new(attempt / (role + ".mp3"), bundle / (role + ".mp3"))
            first = value["work"]["chunks"][0]["key"]
            shutil.copyfile(
                bundle / "chunks" / first / "ATTRIBUTION.txt", bundle / "ATTRIBUTION.txt"
            )
            rows, files = chunks(bundle, value)
            files.update(
                {
                    n: jobs._hash_file(
                        bundle / n, maximum=MAX_PLAN_BYTES if n.endswith(".json") else 32 * 1024**2
                    )
                    for n in FILES
                }
            )
            record = {
                "contract": "spatial-field-sequence-export-v1",
                "plan_id": value["id"],
                "implementation": identity(),
                "chunks": rows,
                "files": files,
                "auditions": auditions,
                "geometry": {
                    "sample_rate": 48000,
                    "frames": value["work"]["frames"],
                    "source_output_frames": value["profile"]["output_frames"],
                },
                "scope": SCOPE,
            }
            write_json(
                bundle / "receipt.json", {**record, "id": digest(record)}, maximum=MAX_PLAN_BYTES
            )
            record, _ = read_export(bundle)
        # Preserve all incomplete attempts in the cache; publish only the closed bundle.
        _publish_new(bundle, output)
        marker.pop("id")
        marker["published_export_id"] = record["id"]
        marker["id"] = digest(marker)
        temporary = root / ("cache-" + uuid.uuid4().hex[:12] + ".tmp")
        write_json(temporary, marker)
        os.replace(temporary, root / "cache.json")
    return {"execution": "complete", "export": inspect_export(output)}
