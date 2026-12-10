"""Verified optional room kernels in the existing ordinary spatial cache."""

from pathlib import Path
import re

from .bounded_io import read_json
from .errors import BalagError
from .project import digest

LEAF = re.compile(r"s-[a-f0-9]{32}-[a-f0-9]{16}\.responses\.tar\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")


def key(binding, request, pose_id, row):
    pose = next((p for p in request["spatial"]["scene"]["poses"] if p["id"] == pose_id), None)
    if pose is None:
        raise BalagError("Room seed names an unknown candidate pose.")
    return digest({"binding_id": binding["binding_id"], "pose": pose,
                   **{k: row[k] for k in ("origin", "manifest_id", "response_runtime")}})


def entry(generation, binding, request, pose_id, row, resolution):
    from . import jobs, spatial_room_bundle as bundle

    if (not isinstance(row, dict) or set(row) != {"key", "origin", "manifest_id", "response_runtime", "bundle"}
            or not isinstance(row["manifest_id"], str) or not HASH.fullmatch(row["manifest_id"])
            or not isinstance(row["response_runtime"], dict)):
        raise BalagError("Invalid closed room response seed.")
    origin = row["origin"]
    if (not isinstance(origin, dict) or set(origin) != {"job_id", "spatial_id", "scene_id", "pose_id",
            "bundle_sha256", "manifest_id", "source_map", "response_receipt_ids"}
            or any(not isinstance(origin[k], str) or not HASH.fullmatch(origin[k])
                   for k in ("job_id", "spatial_id", "scene_id", "bundle_sha256", "manifest_id"))
            or not isinstance(origin["pose_id"], str) or not ID.fullmatch(origin["pose_id"])):
        raise BalagError("Room seed origin identities are invalid.")
    sources = {s["id"] for s in request["spatial"]["scene"]["sources"]}
    if (not isinstance(origin["source_map"], dict) or set(origin["source_map"]) != sources
            or any(not isinstance(v, str) or not ID.fullmatch(v) for v in origin["source_map"].values())
            or len(set(origin["source_map"].values())) != len(sources)
            or not isinstance(origin["response_receipt_ids"], dict) or set(origin["response_receipt_ids"]) != sources
            or any(not isinstance(v, str) or not HASH.fullmatch(v) for v in origin["response_receipt_ids"].values())):
        raise BalagError("Room seed source mapping/provenance is not closed.")
    expected_key = key(binding, request, pose_id, row)
    item = row["bundle"]
    if (row["key"] != expected_key or not isinstance(item, dict) or set(item) != {"file", "bytes", "sha256"}
            or not isinstance(item["file"], str) or not LEAF.fullmatch(item["file"])
            or item["file"][:34] != "s-" + expected_key[:32]):
        raise BalagError("Room response seed key/file differs from its candidate binding.")
    path = Path(generation) / item["file"]
    if jobs._hash_file(path, maximum=bundle.bound(len(sources))) != {k: item[k] for k in ("bytes", "sha256")}:
        raise BalagError("Room response seed bytes changed.")
    with bundle.opened(path, request["spatial"]["scene"], pose_id, expected_runtime=row["response_runtime"],
                       expected_filter_metadata=resolution["receiver_runtime"]) as (manifest, responses):
        if manifest["id"] != row["manifest_id"]:
            raise BalagError("Room response seed manifest differs from its indexed identity.")
        for source_id, wav in responses.items():
            record = read_json(wav.with_suffix(".receipt.json"), 512 * 1024)
            rebound = record.get("rebind", {})
            if (rebound.get("contract") != "spatial-room-response-rebind-v1"
                    or rebound.get("id") != digest({k: v for k, v in rebound.items() if k != "id"})
                    or rebound.get("origin") != {"scene_id": origin["scene_id"], "pose_id": origin["pose_id"],
                        "source_id": origin["source_map"][source_id], "receipt_id": origin["response_receipt_ids"][source_id]}
                    or rebound.get("target") != {"scene_id": request["spatial"]["scene_id"], "pose_id": pose_id, "source_id": source_id}
                    or rebound.get("runtime_id") != digest(row["response_runtime"])
                    or rebound.get("filter_metadata_id") != resolution["receiver_runtime"]["id"]
                    or rebound.get("response_id") != record["response_id"]):
                raise BalagError("Room seed lacks exact explicit response-rebind provenance.")
    return path


def hit(root, request, pose_id, *, runtime, metadata):
    from .spatial_job_cache import state

    current = state(root, request)
    if current is None:
        return None
    generation, binding, index, resolution = current
    row = index.get("room_seeds", {}).get(pose_id)
    if not isinstance(row, dict):
        return None
    try:
        if row.get("response_runtime") != runtime or resolution["receiver_runtime"] != metadata:
            return None
        return entry(generation, binding, request, pose_id, row, resolution)
    except (BalagError, OSError, KeyError, TypeError, ValueError):
        return None  # Retain bad files; a new response is generated.


def freeze(generation, binding, request, index, resolution, *, maximum, max_files):
    copies, kept, omitted, used = {}, {}, set(index["omitted_room_seeds"]), 0
    for pose_id, row in sorted(index["room_seeds"].items()):
        try:
            path = entry(generation, binding, request, pose_id, row, resolution)
        except (BalagError, OSError, KeyError, TypeError, ValueError):
            omitted.add(pose_id)
            continue
        if used + row["bundle"]["bytes"] > maximum or len(copies) >= max_files:
            omitted.add(pose_id)
            continue
        used += row["bundle"]["bytes"]
        copies[path.name] = (path, row["bundle"])
        kept[pose_id] = row
    return copies, kept, sorted(omitted)
