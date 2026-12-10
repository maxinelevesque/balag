"""Adopt authenticated field returns into ordinary sessions without DSP or codecs."""

import os
import shutil
import uuid

from . import jobs, production_fields as fields, production_session as session
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .job_transport import _publish_new
from .render_journal import _atomic_json
from .spatial_field_sequence import MAX_PLAN_BYTES, MAX_BYTES, child_plan
from .spatial_field_stream import same_source_plan
from .spatial_field_stream_export import read_export as read_chunk
from . import spatial_field_sequence_cache as cache
from . import spatial_field_sequence_export as exports
from . import spatial_field_sequence_transport as transport
from .spatial_field_export import write_json
from .field_validation import transaction


def _binding(root, name):
    value = session._read(root)
    catalog = fields._catalog(root, value)
    request, selected = fields._read_field(root, name, value)
    if fields._header(request) not in catalog["entries"]:
        raise BalagError("Field definition is not registered in this session.")
    _, job, _ = fields._source(root, value, request["entry_id"])
    current = fields.plan(job, selected["profile"], max_bytes=MAX_PLAN_BYTES)
    if fields.semantic_id(current) != request["semantic_id"]:
        raise BalagError("Canonical source/field work changed since definition.")
    return request, selected, job


def _marker(root, selected, export_id):
    """Repair a publication interrupted between directory rename and marker write."""
    value = read_json(root / "cache.json", 16384)
    if value not in (cache._marker(selected), cache._marker(selected, export_id)):
        raise BalagError("Published field cache marker differs from its request/export.")
    if {p.name for p in root.iterdir()} != {"cache.json", "cache.lock", "attempts"}:
        raise BalagError("Published field cache must retain only its reference and attempts.")
    _directory(root / "attempts")
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _atomic_json(descriptor, "cache.json", cache._marker(selected, export_id), 16384)
    finally:
        os.close(descriptor)


def _engine(rows, request):
    if any(r["implementation"]["id"] != request["implementation"]["field_reader_id"] for r in rows):
        raise BalagError("Returned checkpoints use a different requested field engine.")


def _same_prefix(existing, incoming):
    by_index = {r["index"]: r for r in incoming}
    for old in existing:
        new = by_index.get(old["index"])
        if new is None or any(old[k] != new[k] for k in ("export_id", "plan_id", "implementation")):
            raise BalagError("Returned snapshot drops or replaces an existing checkpoint.")


def _adopt_chunks(work, incoming, rows, selected, request):
    """Verify the prefix once, freeze missing chunks, then verify the complete cache."""
    with cache.locked(work) as root:
        stored, _ = cache.read_binding(root)
        if stored != selected:
            raise BalagError("Session cache differs from its immutable field plan.")
        state = cache._inspect(root)
        claimed = root / "bundle/receipt.json"
        if claimed.exists() or claimed.is_symlink():
            old, old_plan = exports.read_export(root / "bundle")
            if old_plan != selected or old["implementation"] != request["implementation"]:
                raise BalagError("Existing claimed bundle differs from its request.")
        _same_prefix(state["completed_chunks"], rows)
        existing = {r["index"] for r in state["completed_chunks"]}
        total = state["cache_bytes"]
        for row in rows:
            if row["index"] in existing:
                continue
            source = incoming / "chunks" / row["key"]
            record, actual = read_chunk(source)
            if (
                record["id"] != row["export_id"]
                or actual["id"] != row["plan_id"]
                or record["implementation"] != row["implementation"]
                or not same_source_plan(actual, child_plan(selected, row["index"]))
            ):
                raise BalagError("Returned checkpoint changed or differs from its requested work.")
            receipt = jobs._hash_file(source / "receipt.json")
            amount = sum(f["bytes"] for f in record["files"].values()) + receipt["bytes"]
            if total + amount > MAX_BYTES:
                raise BalagError("Adoption exceeds512MiB; retain existing prefix and intake.")
            attempt = root / "attempts" / ("adopt-" + uuid.uuid4().hex[:12])
            stage = attempt / "chunk"
            stage.mkdir(parents=True)
            for name, expected in {**record["files"], "receipt.json": receipt}.items():
                with (stage / name).open("xb") as stream:
                    fact = jobs._hash_file(source / name, copy_to=stream, maximum=128 * 1024**2)
                if fact != expected:
                    raise BalagError(
                        "Checkpoint bytes changed during freezing; failed intake retained."
                    )
            if read_chunk(stage) != (record, actual):
                raise BalagError("Frozen checkpoint failed closed read-back.")
            _publish_new(stage, root / "bundle/chunks" / row["key"])
            attempt.rmdir()
            total += amount
        return cache._inspect(root)


def _complete(record):
    return {
        "state": "complete",
        "export_id": record["id"],
        "chunks": len(record["chunks"]),
        "auditions": ["export/stereo.mp3", "export/binaural.mp3"],
    }


def _partial(state):
    return {k: state[k] for k in ("state", "pending_indices", "retained_incomplete_bytes")} | {
        "completed_indices": [r["index"] for r in state["completed_chunks"]]
    }


def _publish(work, incoming, record, selected):
    """Publish already encoded, fully read-back bytes; never call worker finalize."""
    with cache.locked(work) as root:
        stored, _ = cache.read_binding(root)
        if stored != selected:
            raise BalagError("Session cache plan differs from its immutable field definition.")
        state = cache._inspect(root)
        if state["pending_indices"]:
            raise BalagError("Cannot publish a sequence with pending checkpoints.")
        bundle = root / "bundle"
        claimed = bundle / "receipt.json"
        if claimed.exists() or claimed.is_symlink():
            if exports.read_export(bundle) != (record, selected):
                raise BalagError("Existing claimed bundle differs; no overwrite permitted.")
        else:
            # Preserve interrupted root assembly before installing the exact returned bytes.
            attempt = root / "attempts" / ("publication-" + uuid.uuid4().hex[:12])
            attempt.mkdir()
            for name in sorted(exports.FILES):
                target = bundle / name
                expected = record["files"][name]
                if target.exists() or target.is_symlink():
                    if jobs._hash_file(target, maximum=32 * 1024**2) == expected:
                        continue
                    _publish_new(target, attempt / name)
                with target.open("xb") as output:
                    actual = jobs._hash_file(incoming / name, copy_to=output, maximum=32 * 1024**2)
                if actual != expected:
                    raise BalagError("Returned root file changed during adoption; retain intake.")
            write_json(claimed, record, maximum=MAX_PLAN_BYTES)
            if exports.read_export(bundle) != (record, selected):
                raise BalagError("Adopted field export failed closed read-back.")
            cache._inspect(root)  # Include root files and retained scratch in the512MiBbound.
            if not any(attempt.iterdir()):
                attempt.rmdir()
        _publish_new(bundle, root.parent / "export")
        _marker(root, selected, record["id"])


@transaction
def adopt(directory, snapshot, *, id, snapshot_id, sha256):
    """Authenticate an indexed partial/complete return and preserve existing receipts."""
    root = _directory(directory)
    source = _directory(snapshot)
    with session._control(root):
        # Locate the job under the session lock; perform the full binding once
        # under its read lock, rather than replanning before and after the lock.
        value = session._read(root)
        provisional, _ = fields._read_field(root, id, value)
        job = _directory(
            session._path(root, session._entry(value, provisional["entry_id"])["job_path"])
        )
        field = _directory(root / "fields" / id)
        protected = [job, *(field / n for n in ("definition", "cache", "export", "intake"))]
        if any(source.is_relative_to(p) or p.is_relative_to(source) for p in protected):
            raise BalagError("Returned snapshot must be outside protected source/field work.")
        with jobs._locked(job):
            # Recheck under the source read lock; canonical synthesis is never requested.
            request, selected, verified_job = _binding(root, id)
            if job != verified_job.resolve():
                raise BalagError("Session source path changed while acquiring its read lock.")
            info = transport.inspect_snapshot(
                source, expected_snapshot_id=snapshot_id, expected_sha256=sha256
            )
            if info["plan_id"] != request["plan_id"]:
                raise BalagError("Returned snapshot differs from the requested exact field plan.")
            # Allow snapshot + expanded intake + existing cache simultaneously, without DSP RAM.
            needed = 2 * selected["work"]["budget"]["maximum_derivative_bytes"] + 16 * 1024**2
            if shutil.disk_usage(field).free < needed:
                raise BalagError(
                    "Insufficient disk for verified field intake; keep snapshot and checkpoints."
                )
            intake = field / "intake"
            if intake.exists() or intake.is_symlink():
                _directory(intake)
            else:
                intake.mkdir()
            attempt = intake / ("adopt-" + uuid.uuid4().hex[:12])
            attempt.mkdir()
            write_json(
                attempt / "binding.json", {"request_id": request["request_id"], "snapshot": info}
            )
            incoming = attempt / "restored"
            transport.restore(
                source, incoming, expected_snapshot_id=snapshot_id, expected_sha256=sha256
            )
            record = None
            if info["kind"] == "export":
                record, incoming_plan = exports.read_export(incoming)
                if record["implementation"] != request["implementation"]:
                    raise BalagError("Returned export uses a different requested sequence engine.")
                rows = record["chunks"]
                bundle = incoming
            else:
                incoming_plan, _ = cache.read_binding(incoming)
                rows = cache.inspect_cache(incoming)["completed_chunks"]
                bundle = incoming / "bundle"
            if incoming_plan != selected:
                raise BalagError("Returned plan metadata differs from the immutable definition.")
            _engine(rows, request)
            work = field / "cache"
            output = field / "export"
            if output.exists() or output.is_symlink():
                old, old_plan = exports.read_export(output)
                if old_plan != selected or old["implementation"] != request["implementation"]:
                    raise BalagError("Existing export binds another request or engine.")
                _same_prefix(rows, old["chunks"])
                if record is not None and record != old:
                    raise BalagError("Existing complete export cannot be replaced.")
                if work.exists() or work.is_symlink():
                    with cache.locked(work):
                        _marker(work, selected, old["id"])
                execution = "not_started_complete_export"
                materialization = _complete(old)
            else:
                cache.initialize(work, selected)
                state = _adopt_chunks(work, bundle, rows, selected, request)
                if record is not None and (work / "bundle/receipt.json").exists():
                    if exports.read_export(work / "bundle") != (record, selected):
                        raise BalagError("Existing claimed bundle cannot be replaced.")
                if record is not None:
                    _publish(work, incoming, record, selected)
                    execution = "adopted_complete_export"
                    materialization = _complete(record)
                else:
                    execution = "adopted_checkpoints"
                    materialization = _partial(state)
            write_json(
                attempt / "result.json",
                {"request_id": request["request_id"], "snapshot": info, "execution": execution},
            )
            # Failed intake stays intact; success removes only the verified expansion we created.
            shutil.rmtree(incoming)
            value = session._read(root)
            if fields._read_field(root, id, value) != (request, selected):
                raise BalagError("Immutable field definition changed during adoption.")
            _, final_job, state = fields._source(root, value, request["entry_id"])
            if (
                final_job.resolve() != job
                or state["verified_stages"]["render"]["receipt_id"] != request["render_receipt_id"]
            ):
                raise BalagError("Canonical source/render changed during field adoption.")
            catalog = fields._catalog(root, value)
            if fields._header(request) not in catalog["entries"]:
                raise BalagError("Field catalog changed during adoption.")
            result = fields._status(catalog, request, selected, state, materialization)
            if len(jobs._json(result)) > fields.MAX_BYTES:
                raise BalagError("Field adoption result exceeds its context budget.")
    result["execution"] = execution
    result["adoption"] = info
    return result


def inspect(field, request):
    """Bounded passive materialization summary; never treats a reference as audio."""
    field = _directory(field)
    output = field / "export"
    if output.exists() or output.is_symlink():
        record, value = exports.read_export(output)
        if (
            value["id"] != request["plan_id"]
            or record["implementation"] != request["implementation"]
        ):
            raise BalagError("Materialized field export differs from its request.")
        return _complete(record)
    work = field / "cache"
    if work.exists() or work.is_symlink():
        state = cache.inspect_cache(work)
        if state["plan_id"] != request["plan_id"] or state["state"] == "published_reference_only":
            raise BalagError("Field cache differs or its published export is missing.")
        _engine(state["completed_chunks"], request)
        claimed = work / "bundle/receipt.json"
        if claimed.exists() or claimed.is_symlink():
            record, value = exports.read_export(work / "bundle")
            if (
                value["id"] != request["plan_id"]
                or record["implementation"] != request["implementation"]
            ):
                raise BalagError("Claimed field bundle differs from its request.")
        return _partial(state)
    return {"state": "not_started"}
