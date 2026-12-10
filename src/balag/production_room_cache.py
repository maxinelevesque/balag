"""Explicit cross-job kernel preflight/seeding; source synthesis stays separate."""

from contextlib import contextmanager, ExitStack
from copy import deepcopy
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import tempfile
import uuid

from . import jobs, job_spatial, spatial_job_cache as cache, spatial_room_bundle as bundle
from .authoring import _directory, _plain
from .bounded_io import read_json
from .errors import BalagError
from .production_cache import _roots
from .project import digest
from .spatial_room_rebind import plan as response_plan
from .spatial_room_seed import key as seed_key, entry as seed_entry, hit as seed_hit

MAX_BYTES = 128 * 1024
MAX_TRANSFER = 128 * 1024**2


def schema():
    from .production_cache import schema as source_schema
    ids = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,47}$"}
    mapping = {"type": "object", "maxProperties": 20, "propertyNames": ids, "additionalProperties": ids}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "urn:balag:production-room-cache-plan:1",
        "type": "object", "additionalProperties": False,
        "properties": {"schema_version": {"const": 1}, "runtime": source_schema()["properties"]["runtime"],
            "response_runtime": {"type": "object", "additionalProperties": False, "required": ["numpy", "python"],
                "properties": {k: {"type": "string", "minLength": 1, "maxLength": 512} for k in ("numpy", "python")}},
            "receiver_metadata": {"type": "object", "minProperties": 1}, "pose_map": mapping, "source_map": mapping,
            "max_transfer_bytes": {"type": "integer", "minimum": 0, "maximum": MAX_TRANSFER}},
        "required": ["schema_version", "runtime", "response_runtime", "receiver_metadata"]}


def _validate(spec):
    from jsonschema import Draft202012Validator
    _plain(spec, allow_none=True)
    if not isinstance(spec, dict) or type(spec.get("schema_version")) is not int:
        raise BalagError("Room-cache specification version must be an integer.")
    error = next(Draft202012Validator(schema()).iter_errors(spec), None)
    if error:
        raise BalagError("Room response cache: " + error.message[:300])
    if len(jobs._json(spec)) > MAX_BYTES:
        raise BalagError("Room cache specification exceeds128KiB.")


def _plan(roots, spec):
    from .job_worker import _receipt_files
    _validate(spec)
    requests = {role: jobs._request(root) for role, root in roots.items()}
    states = {role: jobs._inspect(roots[role], request) for role, request in requests.items()}
    old, new = requests["before"], requests["after"]
    if any(r.get("spatial", {}).get("scene", {}).get("schema_version") != 4 for r in requests.values()):
        raise BalagError("Room-cache reuse requires two explicit static-room jobs.")
    if roots["before"] == roots["after"]:
        raise BalagError("Choose distinct parent and candidate room jobs.")
    blockers = []
    if states["before"]["invalid"] or "audition" not in states["before"]["verified_stages"]:
        blockers.append("parent_room_audition_not_verified")
    if states["after"]["invalid"] or "render" not in states["after"]["verified_stages"]:
        blockers.append("candidate_canonical_render_not_verified")
    if not states["after"]["implementation_matches"] or new["spatial"]["implementation"] != job_spatial.implementation():
        blockers.append("candidate_implementation_stale")
    if any(stage["runtime"] != spec["runtime"] for stage in states["after"]["verified_stages"].values()):
        blockers.append("candidate_source_runtime_mismatch")
    if spec["runtime"].get("libraries", {}).get("numpy") != spec["response_runtime"]["numpy"]:
        blockers.append("candidate_response_numpy_mismatch")
    metadata = spec["receiver_metadata"]
    if (metadata.get("id") != digest({k: v for k, v in metadata.items() if k != "id"})
            or metadata.get("dataset") != new["spatial"]["filter_dataset"]
            or metadata.get("adapter_sha256") != new["spatial"]["implementation"]["files_sha256"]["spatial_sofa.py"]
            or metadata.get("extraction_sample_rate") != 48000 or metadata.get("extraction_filter_frames") != 558):
        raise BalagError("Room cache requires explicit sealed pinned receiver metadata.")
    after_cache = cache.inspect(roots["after"], new)
    if after_cache.get("state") == "invalid_metadata":
        blockers.append("candidate_cache_metadata_invalid")
    elif (roots["after"] / "spatial-cache").exists():
        if cache.state(roots["after"], new)[3]["receiver_runtime"] != metadata:
            blockers.append("candidate_receiver_runtime_mismatch")
    original, target = old["spatial"]["scene"], new["spatial"]["scene"]
    poses = {p["id"] for p in target["poses"]}
    pose_map = spec.get("pose_map", {p: p for p in poses})
    source_map = spec.get("source_map", {s["id"]: s["id"] for s in target["sources"]})
    if (not set(pose_map) <= poses or set(source_map) != {s["id"] for s in target["sources"]}
            or len(set(source_map.values())) != len(source_map)):
        raise BalagError("Room seed maps must name candidate poses and a closed one-to-one source mapping.")
    files = _receipt_files(roots["before"], old, "audition") if not blockers else {}
    manifest = read_json(files["spatial-manifest.json"], jobs.MAX_METADATA) if files else None
    rows, paths, used = [], {}, 0
    limit = spec.get("max_transfer_bytes", MAX_TRANSFER)
    for pose in target["poses"]:
        pose_id, parent_pose = pose["id"], pose_map.get(pose["id"])
        row = {"pose_id": pose_id, "parent_pose_id": parent_pose, "origin": None, "bytes": 0, "reason": None}
        if blockers:
            row["action"] = "blocked"
        elif "audition" in states["after"]["verified_stages"] or pose_id in after_cache.get("verified_poses", []):
            row["action"] = "candidate_pose_already_complete"
        elif seed_hit(roots["after"], new, pose_id, runtime=spec["response_runtime"], metadata=spec["receiver_metadata"]) is not None:
            row["action"] = "candidate_response_seed_already_verified"
        elif parent_pose not in manifest["poses"]:
            row.update(action="generate_response", reason="original_pose_not_selected_or_missing")
        else:
            path = files[manifest["poses"][parent_pose]["responses"]["file"]]
            try:
                with bundle.opened(path, original, parent_pose, expected_runtime=spec["response_runtime"],
                                   expected_filter_metadata=spec["receiver_metadata"]) as (index, responses):
                    origins = {}
                    for target_id, source_id in source_map.items():
                        if source_id not in responses:
                            raise BalagError("Original response object is missing.")
                        receipt = responses[source_id].with_suffix(".receipt.json")
                        binding = response_plan(receipt, original, target, target_id, pose_id,
                            expected_runtime=spec["response_runtime"], expected_filter_metadata=spec["receiver_metadata"])
                        origins[target_id] = binding["origin"]["receipt_id"]
                    row["origin"] = {"job_id": old["job_id"], "spatial_id": old["spatial"]["spatial_id"],
                        "scene_id": old["spatial"]["scene_id"], "pose_id": parent_pose, "bundle_sha256": jobs._hash_file(path)["sha256"],
                        "manifest_id": index["id"], "source_map": deepcopy(source_map), "response_receipt_ids": origins}
                row["bytes"] = bundle.bound(len(target["sources"]))
                if used + row["bytes"] > limit:
                    row.update(action="generate_response", reason="transfer_budget")
                else:
                    row["action"] = "seed_rebound_response"
                    paths[pose_id] = path
                    used += row["bytes"]
            except (BalagError, KeyError, OSError, ValueError, TypeError) as error:
                row.update(action="generate_response", reason=str(error)[:300], origin=None, bytes=0)
        rows.append(row)
    result = {"contract": "production-room-cache-plan-v1", "spec_id": digest(spec),
        "planner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "roles": {role: {"job_id": request["job_id"], "source_id": request["source_id"],
                          "spatial_id": request["spatial"]["spatial_id"],
                          "stage_receipts": {n: r["receipt_id"] for n, r in states[role]["verified_stages"].items()}}
                  for role, request in requests.items()},
        "candidate_cache_token": cache.dispatch_identity(roots["after"]), "poses": rows,
        "execution_blockers": blockers, "conservative_transfer_bytes": used, "transfer_limit_bytes": limit,
        "scope": "Verified physical response candidates only; source stages/ear music are never copied. Actual worker resolves runtime/filter metadata again."}
    result["plan_id"] = digest(result)
    return result, requests, paths


def plan(before, after, spec, *, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise BalagError("Room cache plan max-bytes must be1024..131072.")
    with ExitStack() as stack:
        result, _, _ = _plan(_roots(stack, before, after), spec)
        if len(jobs._json(result)) > max_bytes:
            raise BalagError("Room cache plan exceeds max-bytes.")
        return result


@contextmanager
def _execution_guard(root):
    fd = os.open(root / "execution.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError("Candidate execution lock is invalid.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BalagError("Candidate worker is active; do not change its response seeds.") from None
        yield
    finally:
        os.close(fd)


def seed(before, after, spec, plan_id, output):
    from .job_transport import _publish_new
    from .music_io import publish_json

    output = Path(output).absolute()
    _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise BalagError("Room seed receipt needs a new output file.")
    with ExitStack() as stack:
        roots = _roots(stack, before, after, write=True)
        if any(output.is_relative_to(root) for root in roots.values()):
            raise BalagError("Retain the room seed receipt outside both immutable jobs.")
        stack.enter_context(_execution_guard(roots["after"]))
        planned, requests, paths = _plan(roots, spec)
        if planned["plan_id"] != plan_id or planned["execution_blockers"]:
            raise BalagError("Room seed plan is stale or blocked; inspect current jobs/runtime/response bytes.")
        selected = [row for row in planned["poses"] if row["action"] == "seed_rebound_response"]
        copied, previous_index, generation = [], None, None
        try:
            if selected:
                request, parent = requests["after"], requests["before"]
                source = jobs._stage(roots["after"], "render", request, None)
                cache.open_cache(roots["after"], request, source["receipt_id"], source["runtime"], spec["receiver_metadata"])
                generation, binding, index, resolution = cache.state(roots["after"], request)
                previous_index = deepcopy(index)
                index.update(contract="spatial-completed-poses-v3", room_seeds=index.get("room_seeds", {}),
                             omitted_room_seeds=index.get("omitted_room_seeds", []))
                with tempfile.TemporaryDirectory(prefix=".room-seed-", dir=roots["after"]) as temporary:
                    for row in selected:
                        packet = Path(temporary) / (row["pose_id"] + ".tar")
                        manifest = bundle.rebind(paths[row["pose_id"]], parent["spatial"]["scene"], row["parent_pose_id"],
                            request["spatial"]["scene"], row["pose_id"], packet, runtime=spec["response_runtime"],
                            filter_metadata=spec["receiver_metadata"], source_map=row["origin"]["source_map"])
                        item = {"origin": row["origin"], "response_runtime": deepcopy(spec["response_runtime"]), "manifest_id": manifest["id"]}
                        item["key"] = seed_key(binding, request, row["pose_id"], item)
                        name = "s-" + item["key"][:32] + "-" + uuid.uuid4().hex[:16] + ".responses.tar"
                        item["bundle"] = {"file": name, **jobs._hash_file(packet, maximum=bundle.MAX_BYTES)}
                        if item["bundle"]["bytes"] > row["bytes"]:
                            raise BalagError("Rebound response exceeds its frozen transfer bound.")
                        _publish_new(packet, generation / name)
                        seed_entry(generation, binding, request, row["pose_id"], item, resolution)
                        index["room_seeds"][row["pose_id"]] = item
                        index["omitted_room_seeds"] = [p for p in index["omitted_room_seeds"] if p != row["pose_id"]]
                        copied.append({"pose_id": row["pose_id"], **item})
                index.pop("index_id")
                cache._write(generation, "index.json", cache._seal(index, "index_id"))
            record = jobs._seal({"contract": "production-room-cache-seed-v1", "plan_id": plan_id,
                "roles": planned["roles"], "spec_id": planned["spec_id"], "copied": copied,
                "scope": "Rebound response kernels only; no source-stage or ear-audio transfer. Actual worker rechecks metadata/runtime and renders the new music."}, "seed_id")
            saved = publish_json(record, output)
        except BaseException:
            if previous_index is not None:
                cache._write(generation, "index.json", previous_index)
            raise
    return {"seed_id": record["seed_id"], "poses": [r["pose_id"] for r in copied],
            "bytes": sum(r["bundle"]["bytes"] for r in copied), "receipt": saved["output"], "execution": "no_dsp"}
