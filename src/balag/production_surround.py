"""Pure surround definitions/adoption within ordinary source-bound production sessions."""

import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid

from . import jobs, production_session as session, production_fields as fields
from . import production_field_adoption as field_adoption
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .field_validation import transaction
from .job_transport import _publish_new
from .project import digest, identifier
from .render_journal import _atomic_json
from .spatial_field_export import write_json
from .spatial_field_sequence_export import read_export as read_field
from .spatial_surround import _from_sequence, normalize, validate_plan
from .spatial_surround_export import read_export, identity, ENGINE_FILES, FILES

CONTRACT = "production-session-surround-v1"
REQUEST = "production-session-surround-request-v1"
MAX_BYTES = 65536
MAX_ENTRIES = 32
HEADER = (
    "id",
    "field_id",
    "entry_id",
    "field_request_id",
    "source_export_id",
    "plan_id",
    "request_id",
)
DEFINITION = {"request.json", "profile.json", "plan.json"}


def schema():
    from .schemas import DRAFT, ID, _object

    hashed = {"type": "string", "pattern": "^[a-f0-9]{64}$"}
    header = _object(
        {k: ID if k in ("id", "field_id", "entry_id") else hashed for k in HEADER}, HEADER
    )
    return {
        "$schema": DRAFT,
        "$id": "urn:balag:production-session-surround:1",
        **_object(
            {
                "contract": {"const": CONTRACT},
                "session_anchor": fields.schema()["properties"]["session_anchor"],
                "entries": {"type": "array", "maxItems": MAX_ENTRIES, "items": header},
                "catalog_id": hashed,
            },
            ("contract", "session_anchor", "entries", "catalog_id"),
        ),
    }


def _catalog(root, value):
    path = root / "surround.json"
    if not path.exists() and not path.is_symlink():
        return jobs._seal(
            {"contract": CONTRACT, "session_anchor": fields._anchor(value), "entries": []},
            "catalog_id",
        )
    row = jobs._unseal(read_json(path, MAX_BYTES), "catalog_id")
    if (
        set(row) != {"contract", "session_anchor", "entries", "catalog_id"}
        or row["contract"] != CONTRACT
        or row["session_anchor"] != fields._anchor(value)
        or not isinstance(row["entries"], list)
        or len(row["entries"]) > MAX_ENTRIES
    ):
        raise BalagError("Surround catalog differs from its session contract.")
    names = set()
    for item in row["entries"]:
        if not isinstance(item, dict) or set(item) != set(HEADER):
            raise BalagError("Invalid surround catalog header.")
        for key in ("id", "field_id", "entry_id"):
            identifier(item[key], "surround catalog " + key)
        for key in set(HEADER) - {"id", "field_id", "entry_id"}:
            if not isinstance(item[key], str) or not re.fullmatch("[a-f0-9]{64}", item[key]):
                raise BalagError("Surround catalog requires SHA256 bindings.")
        if item["id"] in names:
            raise BalagError("Duplicate surround request IDs.")
        names.add(item["id"])
    return row


def _header(request):
    return {k: request[k] for k in HEADER}


def _engine(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"contract", "files_sha256", "id"}
        or value["contract"] != "spatial-surround-export-implementation-v1"
        or value["id"] != digest({k: v for k, v in value.items() if k != "id"})
        or set(value["files_sha256"]) != set(ENGINE_FILES)
        or any(
            not isinstance(h, str) or not re.fullmatch("[a-f0-9]{64}", h)
            for h in value["files_sha256"].values()
        )
    ):
        raise BalagError("Invalid requested surround implementation.")


def _read(root, name, value):
    identifier(name, "surround request id")
    folder = _directory(root / "surround" / name / "definition")
    if {p.name for p in folder.iterdir()} != DEFINITION:
        raise BalagError("Surround definition requires exactly request, plan and profile.")
    request = jobs._unseal(read_json(folder / "request.json", MAX_BYTES), "request_id")
    selected = validate_plan(read_json(folder / "plan.json", 1024**2))
    profile = normalize(read_json(folder / "profile.json", MAX_BYTES))
    required = set(HEADER) | {
        "contract",
        "session_anchor",
        "job_id",
        "source_id",
        "render_receipt_id",
        "profile_id",
        "implementation",
    }
    if (
        set(request) != required
        or request["contract"] != REQUEST
        or request["id"] != name
        or request["session_anchor"] != fields._anchor(value)
        or selected["profile"] != profile
        or request["profile_id"] != digest(profile)
        or request["plan_id"] != selected["id"]
    ):
        raise BalagError("Surround definition differs from its immutable session/profile/plan.")
    _engine(request["implementation"])
    source = selected["source"]
    if any(
        request[a] != source[b]
        for a, b in (
            ("source_export_id", "export_id"),
            ("job_id", "job_id"),
            ("source_id", "source_id"),
            ("render_receipt_id", "source_render_receipt_id"),
        )
    ):
        raise BalagError("Surround definition source/render binding differs.")
    row = session._entry(value, request["entry_id"])
    if any(row[k] != request[k] for k in ("job_id", "source_id")):
        raise BalagError("Surround definition points at a different session source.")
    return request, selected


def _source(root, field_id):
    request, selected, job = field_adoption._binding(root, field_id)
    directory = _directory(root / "fields" / field_id / "export")
    record, actual = read_field(directory)
    if actual != selected or record["implementation"] != request["implementation"]:
        raise BalagError("Surround source must be the completed registered field export.")
    field_adoption._engine(record["chunks"], request)
    return request, record, actual, job


def _semantic(value):
    return {k: v for k, v in value.items() if k not in ("id", "implementation")}


def _verify_binding(root, request, selected):
    field, record, value, job = _source(root, request["field_id"])
    if (
        field["request_id"] != request["field_request_id"]
        or field["entry_id"] != request["entry_id"]
        or _semantic(_from_sequence(record, value, selected["profile"])) != _semantic(selected)
    ):
        raise BalagError(
            "Registered field/source changed since surround definition; choose a new request."
        )
    return job


def _materialization(root, name, request, selected):
    output = root / "surround" / name / "export"
    if not output.exists() and not output.is_symlink():
        return {"state": "not_started"}
    record, actual = read_export(output)
    if actual != selected or record["implementation"] != request["implementation"]:
        raise BalagError("Materialized surround differs from its exact definition/implementation.")
    return {
        "state": "complete",
        "export_id": record["id"],
        "auditions": [
            "surround/" + name + "/export/music-5.1-" + codec + ".mp4" for codec in ("eac3", "aac")
        ],
    }


@transaction
def inspect(directory, *, id=None, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= MAX_BYTES:
        raise BalagError("Surround context max-bytes must be1024..65536.")
    root = _directory(directory)
    value = session._read(root)
    catalog = _catalog(root, value)
    result = {
        "contract": "production-session-surround-status-v1",
        "catalog_id": catalog["catalog_id"],
        "session_anchor": catalog["session_anchor"],
        "entries": catalog["entries"],
        "scope": "Recorded surround headers; select one for live source/field/export verification. No codec/provider/DSP.",
    }
    if id is not None:
        request, selected = _read(root, id, value)
        if _header(request) not in catalog["entries"]:
            raise BalagError("Surround request is not registered in this session.")
        job = _directory(
            session._path(root, session._entry(value, request["entry_id"])["job_path"])
        )
        with jobs._locked(job):
            if _verify_binding(root, request, selected).resolve() != job:
                raise BalagError("Surround canonical source path changed.")
            result["selected"] = {
                "request": request,
                "profile": selected["profile"],
                "geometry": selected["geometry"],
                "implementation_matches_current": request["implementation"] == identity(),
                "materialization": _materialization(root, id, request, selected),
            }
    if len(jobs._json(result)) > max_bytes:
        raise BalagError("Surround context exceeds max-bytes; select a larger explicit budget.")
    return result


@transaction
def create(directory, profile, *, id, field):
    identifier(id, "surround request id")
    identifier(field, "field request id")
    selected_profile = normalize(
        read_json(profile, MAX_BYTES) if isinstance(profile, (str, Path)) else profile
    )
    root = _directory(directory)
    with session._control(root):
        value = session._read(root)
        provisional, _ = fields._read_field(root, field, value)
        job = _directory(
            session._path(root, session._entry(value, provisional["entry_id"])["job_path"])
        )
        with jobs._locked(job):
            field_request, record, source, actual_job = _source(root, field)
            if actual_job.resolve() != job:
                raise BalagError("Canonical source path changed during surround planning.")
            proposed = _from_sequence(record, source, selected_profile)
            catalog = _catalog(root, value)
            parent = root / "surround"
            if parent.exists() or parent.is_symlink():
                _directory(parent)
            else:
                parent.mkdir()
            output = parent / id
            existing = output.exists() or output.is_symlink()
            old = next((r for r in catalog["entries"] if r["id"] == id), None)
            if existing:
                request, stored = _read(root, id, value)
                _verify_binding(root, request, stored)
                if (
                    request["field_request_id"] != field_request["request_id"]
                    or request["field_id"] != field
                    or _semantic(stored) != _semantic(proposed)
                ):
                    raise BalagError(
                        "Surround name already binds different field/source/profile; choose a new id."
                    )
            else:
                if old is not None:
                    raise BalagError(
                        "Catalog claims a missing surround definition; restore it before reuse."
                    )
                if len(catalog["entries"]) >= MAX_ENTRIES:
                    raise BalagError("Session supports at most32surround requests.")
                request = jobs._seal(
                    {
                        "contract": REQUEST,
                        "id": id,
                        "session_anchor": fields._anchor(value),
                        "field_id": field,
                        "field_request_id": field_request["request_id"],
                        "entry_id": field_request["entry_id"],
                        "job_id": field_request["job_id"],
                        "source_id": field_request["source_id"],
                        "render_receipt_id": field_request["render_receipt_id"],
                        "source_export_id": record["id"],
                        "profile_id": digest(selected_profile),
                        "plan_id": proposed["id"],
                        "implementation": identity(),
                    },
                    "request_id",
                )
                with tempfile.TemporaryDirectory(
                    prefix=".surround-definition-", dir=parent
                ) as folder:
                    stage = Path(folder) / "request"
                    definition = stage / "definition"
                    definition.mkdir(parents=True)
                    write_json(definition / "request.json", request, maximum=MAX_BYTES)
                    write_json(definition / "plan.json", proposed, maximum=1024**2)
                    write_json(definition / "profile.json", selected_profile, maximum=MAX_BYTES)
                    _publish_new(stage, output)
            header = _header(request)
            if old is not None and old != header:
                raise BalagError(
                    "Surround catalog/definition header differs; no overwrite permitted."
                )
            if old is None:
                body = {k: v for k, v in catalog.items() if k != "catalog_id"}
                body["entries"] = [*body["entries"], header]
                fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    _atomic_json(fd, "surround.json", jobs._seal(body, "catalog_id"), MAX_BYTES)
                finally:
                    os.close(fd)
    return {
        "execution": "not_started_existing_definition" if existing else "definition_created",
        "surround": inspect(root, id=id, max_bytes=MAX_BYTES),
    }


@transaction
def adopt(directory, incoming, *, id, export_id):
    identifier(id, "surround request id")
    if not isinstance(export_id, str) or not re.fullmatch("[a-f0-9]{64}", export_id):
        raise BalagError("Surround adoption requires an explicit export SHA256 identity.")
    root, incoming = _directory(directory), _directory(incoming)
    with session._control(root):
        value = session._read(root)
        request, selected = _read(root, id, value)
        if _header(request) not in _catalog(root, value)["entries"]:
            raise BalagError("Surround request is not registered.")
        job = _directory(
            session._path(root, session._entry(value, request["entry_id"])["job_path"])
        )
        folder = _directory(root / "surround" / id)
        if any(
            incoming.is_relative_to(p) or p.is_relative_to(incoming)
            for p in (job, *(folder / n for n in ("definition", "export", "intake")),
                      root / "fields" / request["field_id"])
        ):
            raise BalagError("Surround intake must be outside protected source/field/request work.")
        with jobs._locked(job):
            if _verify_binding(root, request, selected).resolve() != job:
                raise BalagError("Canonical source path changed during surround adoption.")
            record, actual = read_export(incoming)
            if (
                record["id"] != export_id
                or actual != selected
                or record["implementation"] != request["implementation"]
            ):
                raise BalagError(
                    "Returned surround bytes differ from the requested source/profile/implementation."
                )
            output = folder / "export"
            if output.exists() or output.is_symlink():
                if read_export(output) != (record, selected):
                    raise BalagError("Existing surround export cannot be replaced.")
                execution = "not_started_complete_export"
            else:
                needed = sum(r["bytes"] for r in record["files"].values()) + 1024**2
                if shutil.disk_usage(folder).free < needed:
                    raise BalagError("Insufficient disk for a separate frozen surround intake.")
                parent = folder / "intake"
                if parent.exists() or parent.is_symlink():
                    _directory(parent)
                else:
                    parent.mkdir()
                attempt = parent / ("adopt-" + uuid.uuid4().hex[:12])
                attempt.mkdir()
                staged = attempt / "export"
                staged.mkdir()
                for name in sorted(FILES | {"receipt.json"}):
                    with (staged / name).open("xb") as target:
                        actual_file = jobs._hash_file(
                            incoming / name,
                            copy_to=target,
                            maximum=selected["budget"]["maximum_bytes"],
                        )
                    expected = (
                        jobs._hash_file(incoming / name)
                        if name == "receipt.json"
                        else record["files"][name]
                    )
                    if actual_file != expected:
                        raise BalagError(
                            "Surround input changed during freezing; failed intake retained."
                        )
                if read_export(staged) != (record, selected):
                    raise BalagError("Frozen surround intake failed closed read-back.")
                _verify_binding(root, request, selected)
                _publish_new(staged, output)
                if not any(attempt.iterdir()):
                    attempt.rmdir()
                execution = "adopted_complete_export"
    return {"execution": execution, "surround": inspect(root, id=id, max_bytes=MAX_BYTES)}
