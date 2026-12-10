"""Pure, source-bound field-sequence definitions in ordinary production sessions."""

import os
import re
from pathlib import Path
import tempfile

from . import jobs, production_session as session
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .job_transport import _publish_new
from .music_schema import ID
from .project import digest, identifier
from .render_journal import _atomic_json
from .schemas import DRAFT, _object
from .spatial_field_export import write_json
from .spatial_field_sequence import plan, normalize, MAX_PLAN_BYTES
from .field_validation import validate_plan, semantic_id, transaction
from .spatial_field_sequence_export import identity

CONTRACT = "production-session-fields-v1"
REQUEST = "production-session-field-request-v1"
MAX_FIELDS = 16
MAX_BYTES = 64 * 1024
DEFINITION = {"request.json", "plan.json", "profile.json"}
HEADER = (
    "id",
    "entry_id",
    "job_id",
    "source_id",
    "render_receipt_id",
    "profile_id",
    "plan_id",
    "semantic_id",
    "implementation_id",
    "request_id",
)


def schema():
    hashed = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    anchor = _object(
        {"id": ID, "original_job_id": hashed, "original_source_id": hashed},
        ("id", "original_job_id", "original_source_id"),
    )
    header = _object({k: ID if k in ("id", "entry_id") else hashed for k in HEADER}, HEADER)
    return {
        "$schema": DRAFT,
        "$id": "urn:balag:production-session-fields:1",
        **_object(
            {
                "contract": {"const": CONTRACT},
                "session_anchor": anchor,
                "entries": {"type": "array", "maxItems": MAX_FIELDS, "items": header},
                "catalog_id": hashed,
            },
            ("contract", "session_anchor", "entries", "catalog_id"),
        ),
    }


def _anchor(value):
    first = value["entries"][0]
    return {
        "id": value["id"],
        "original_job_id": first["job_id"],
        "original_source_id": first["source_id"],
    }


def _catalog(root, value):
    from jsonschema import Draft202012Validator

    path = root / "fields.json"
    if not path.exists() and not path.is_symlink():
        return jobs._seal(
            {"contract": CONTRACT, "session_anchor": _anchor(value), "entries": []}, "catalog_id"
        )
    record = jobs._unseal(read_json(path, MAX_BYTES), "catalog_id")
    if next(Draft202012Validator(schema()).iter_errors(record), None):
        raise BalagError("Invalid production field catalog.")
    if record["session_anchor"] != _anchor(value):
        raise BalagError("Field catalog belongs to another session/root source.")
    names = [r["id"] for r in record["entries"]]
    if len(names) != len(set(names)):
        raise BalagError("Duplicate field request names in production session.")
    return record


def _header(request):
    return {
        k: request["implementation"]["id"] if k == "implementation_id" else request[k]
        for k in HEADER
    }


def _read_field(root, name, value):
    try:
        return _read_definition(root, name, value)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError("Invalid field definition metadata shape or numerical binding.") from error


def _read_definition(root, name, value):
    identifier(name, "field request id")
    definition = _directory(root / "fields" / name / "definition")
    if {p.name for p in definition.iterdir()} != DEFINITION:
        raise BalagError("Field definition requires exactly request, profile and plan metadata.")
    request = jobs._unseal(read_json(definition / "request.json", MAX_BYTES), "request_id")
    expected = {
        "contract",
        "id",
        "entry_id",
        "session_anchor",
        "job_id",
        "source_id",
        "render_receipt_id",
        "profile_id",
        "plan_id",
        "semantic_id",
        "implementation",
        "request_id",
    }
    if (
        set(request) != expected
        or request["contract"] != REQUEST
        or request["id"] != name
        or request["session_anchor"] != _anchor(value)
    ):
        raise BalagError("Field definition belongs to another request/session.")
    selected = validate_plan(read_json(definition / "plan.json", MAX_PLAN_BYTES))
    profile = normalize(read_json(definition / "profile.json", MAX_BYTES))
    engine = request["implementation"]
    current = identity()
    if (
        set(engine) != set(current)
        or engine["contract"] != current["contract"]
        or set(engine["files_sha256"]) != set(current["files_sha256"])
        or engine["id"] != digest({k: v for k, v in engine.items() if k != "id"})
        or any(
            not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h)
            for h in (engine["field_reader_id"], *engine["files_sha256"].values())
        )
    ):
        raise BalagError("Invalid field implementation binding.")
    source = selected["source"]
    if (
        selected["profile"] != profile
        or request["profile_id"] != digest(profile)
        or request["plan_id"] != selected["id"]
        or request["semantic_id"] != semantic_id(selected)
        or request["job_id"] != source["job_id"]
        or request["source_id"] != source["source_id"]
        or request["render_receipt_id"] != source["source_render_receipt_id"]
    ):
        raise BalagError("Field definition source/profile/geometry binding changed.")
    entry = session._entry(value, request["entry_id"])
    if any(request[k] != entry[k] for k in ("job_id", "source_id")):
        raise BalagError("Field definition points at a different session source entry.")
    return request, selected


def _source(root, value, name):
    row = session._entry(value, name)
    job, state = session._job(root, row)
    if root.is_relative_to(job) or job.is_relative_to(root / "fields"):
        raise BalagError("Field definitions must be outside their immutable canonical source job.")
    if state["invalid"]:
        raise BalagError("Inspect invalid source stages before attaching a field request.")
    if "render" not in state["verified_stages"]:
        raise BalagError("A field request requires a verified canonical render first.")
    return row, job, state


@transaction
def create(directory, profile, *, id, entry=None):
    """Author/repair one exact definition; never dispatch or change the source job."""
    identifier(id, "field request id")
    root = _directory(directory)
    value = session._read(root)
    _source(root, value, value["active"] if entry is None else entry)
    with session._control(root):
        value = session._read(root)
        row, job, _ = _source(root, value, value["active"] if entry is None else entry)
        selected = plan(job, profile, max_bytes=MAX_PLAN_BYTES)
        catalog = _catalog(root, value)
        old = next((r for r in catalog["entries"] if r["id"] == id), None)
        fields = root / "fields"
        if fields.exists() or fields.is_symlink():
            _directory(fields)
        else:
            fields.mkdir()
        output = fields / id
        existing = output.exists() or output.is_symlink()
        if existing:
            request, stored = _read_field(root, id, value)
            if request["entry_id"] != row["id"] or semantic_id(stored) != semantic_id(selected):
                raise BalagError(
                    "Field name already binds different source/profile/work; choose a new id."
                )
        else:
            if old is not None:
                raise BalagError(
                    "Catalog claims a missing field definition; restore it before reuse."
                )
            if len(catalog["entries"]) >= MAX_FIELDS:
                raise BalagError("Production session supports at most16field requests.")
            request = jobs._seal(
                {
                    "contract": REQUEST,
                    "id": id,
                    "entry_id": row["id"],
                    "session_anchor": _anchor(value),
                    "job_id": row["job_id"],
                    "source_id": row["source_id"],
                    "render_receipt_id": selected["source"]["source_render_receipt_id"],
                    "profile_id": digest(selected["profile"]),
                    "plan_id": selected["id"],
                    "semantic_id": semantic_id(selected),
                    "implementation": identity(),
                },
                "request_id",
            )
            with tempfile.TemporaryDirectory(prefix=".field-definition-", dir=fields) as folder:
                stage = Path(folder) / "field"
                definition = stage / "definition"
                definition.mkdir(parents=True)
                write_json(definition / "request.json", request, maximum=MAX_BYTES)
                write_json(definition / "plan.json", selected, maximum=MAX_PLAN_BYTES)
                write_json(definition / "profile.json", selected["profile"], maximum=MAX_BYTES)
                _publish_new(stage, output)
        header = _header(request)
        if old is not None and old != header:
            raise BalagError("Field catalog/request header differs; no metadata overwritten.")
        if old is None:
            if len(catalog["entries"]) >= MAX_FIELDS:
                raise BalagError("Production session supports at most16field requests.")
            body = {k: v for k, v in catalog.items() if k != "catalog_id"}
            body["entries"] = [*catalog["entries"], header]
            descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                _atomic_json(descriptor, "fields.json", jobs._seal(body, "catalog_id"), MAX_BYTES)
            finally:
                os.close(descriptor)
    result = inspect(root, id=id, max_bytes=MAX_BYTES)
    result["execution"] = "not_started_existing_definition" if existing else "definition_created"
    return result


def _status(catalog, request=None, selected=None, state=None, materialization=None):
    """Format already verified transaction facts without another source/geometry pass."""
    result = {
        "contract": "production-session-fields-status-v1",
        "session_anchor": catalog["session_anchor"],
        "catalog_id": catalog["catalog_id"],
        "entries": catalog["entries"],
        "scope": "Bounded field definitions and verified returned materialization; no remote dispatch or Atmos/device acceptance. Historical headers are recorded; select an id to verify its live source/plan.",
    }
    if request is not None:
        result["selected"] = {
            "request": request,
            "geometry": {
                "source_frames": selected["work"]["source_frames"],
                "output_frames": selected["work"]["output_frames"],
                "chunks": len(selected["work"]["chunks"]),
                "budget": selected["work"]["budget"],
            },
            "canonical_state": state["state"],
            "canonical_implementation_matches_current": state["implementation_matches"],
            "field_implementation_matches_current": request["implementation"] == identity(),
            "definition": "fields/" + request["id"] + "/definition",
            "materialization": materialization,
        }
    return result


@transaction
def inspect(directory, *, id=None, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise BalagError("Field context max-bytes must be1024..65536.")
    root = _directory(directory)
    value = session._read(root)
    catalog = _catalog(root, value)
    result = _status(catalog)
    if id is not None:
        header = next((r for r in catalog["entries"] if r["id"] == id), None)
        if header is None:
            raise BalagError("Unknown registered field request.")
        request, selected = _read_field(root, id, value)
        if header != _header(request):
            raise BalagError("Field catalog/request header differs.")
        _, job, state = _source(root, value, request["entry_id"])
        current = plan(job, selected["profile"], max_bytes=MAX_PLAN_BYTES)
        if semantic_id(current) != request["semantic_id"]:
            raise BalagError(
                "Canonical source/field work changed since definition; use a new request."
            )
        from .production_field_adoption import inspect as inspect_materialization

        result = _status(
            catalog,
            request,
            selected,
            state,
            inspect_materialization(root / "fields" / id, request),
        )
    if len(jobs._json(result)) > max_bytes:
        raise BalagError("Field context exceeds max-bytes; request a larger explicit budget.")
    return result
