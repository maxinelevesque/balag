"""Small compiled-production bootstrap over one immutable authoring/native input.

Legacy source windows and rendered seed packets are not restored for compilation.
The genuine unrendered job capsule carries source/assets/native bytes only; its
selection is provenance, while the compiled source always retains full history.
"""

from pathlib import Path
import tempfile

from . import jobs, spatial_processed_session as session
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .job_transport import _publish_new
from .processed_session_wire import save
from .project import load
from .spatial_master_stage import seal

LEGACY_CONTRACT = "compiled-production-dispatch-v1"
CONTRACT = "compiled-production-dispatch-v2"
MAX_META = 1024**2


def prepare(directory, output, *, expected_session_id, handle_id, source_commit, source_jobs=()):
    from .processed_source_transport import export_job

    root, config, intent, state = session._read(directory, expected_session_id)
    if not session._hash(handle_id) or len(source_commit) != 40:
        raise BalagError("Compiled bootstrap requires exact request/commit identities.")
    candidates = tuple(source_jobs) or tuple(root / "sources" / row["job_id"] for row in intent["source_windows"][:1])
    if not candidates:
        raise BalagError("Provide one immutable --source-job for compiled bootstrap.")
    candidate = Path(candidates[0])
    with jobs._locked(candidate) as job:
        request = jobs._request(job)
        project = load(job / "source")
    selected = next((row for row in intent["source_windows"] if row["job_id"] == request["job_id"]), None)
    if (selected is None or selected["selection"] != request["selection"]
            or selected["geometry"] != request["geometry"] or selected["source_id"] != request["source_id"]):
        raise BalagError("Compiled bootstrap source/native/gain input is not an exact intended source window.")
    if (request["source_id"] != intent["source_id"] or request["selection"]["solo"] is not None
            or not request["selection"]["stems"] or "spatial" in request
            or selected["clock"]["processing_history_frames"] != [0, round(project.duration_seconds*48000)]):
        raise BalagError("Compiled bootstrap must own the complete authored source.")
    output = Path(output).absolute()
    _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(root):
        raise BalagError("Compiled dispatch needs a new directory outside its session.")
    with tempfile.TemporaryDirectory(prefix=".compiled-input-", dir=output.parent) as folder:
        work = Path(folder)
        # Recreate authoring input without exporting old audio/cache stages.
        jobs.create_job(job / "source", work / "job", bars="-".join(map(str, request["selection"]["bars"])),
                        stems=True, gain_backend=request["selection"]["gain_backend"],
                        native_bundle=job / "native" if request.get("native_dependency") else None)
        with jobs._locked(work / "job") as captured:
            current = jobs._request(captured)
            if ({k: v for k, v in current.items() if k not in ("implementation", "job_id")}
                    != {k: v for k, v in request.items() if k not in ("implementation", "job_id")}):
                raise BalagError("Authoring/native input changed while capturing compiled bootstrap.")
        staged = work / "input"
        staged.mkdir()
        packet = export_job(work / "job", staged / "source.tar.gz")
        save(staged, "intent.json", intent)
        files = {"intent.json": jobs._hash_file(staged / "intent.json", maximum=MAX_META),
                 "source.tar.gz": {k: packet[k] for k in ("bytes", "sha256")}}
        value = seal({"contract": CONTRACT, "handle_id": handle_id, "source_commit": source_commit,
                      "session_id": config["id"], "intent_id": intent["id"], "seed_progress_id": state["id"],
                      "job_id": current["job_id"], "original_job_id": request["job_id"],
                      "origin_renderer_id": request["implementation"]["identity"],
                      "source_id": project.identity, "files": files})
        save(staged, "dispatch.json", value)
        inspect(staged, expected_dispatch_id=value["id"])
        _publish_new(staged, output)
    return value


def inspect(directory, *, expected_dispatch_id):
    root = _directory(directory)
    value = jobs._unseal(read_json(root / "dispatch.json", MAX_META), "id")
    extra = {"original_job_id", "origin_renderer_id"} if value.get("contract") == CONTRACT else set()
    if (set(value) != {"contract", "handle_id", "source_commit", "session_id", "intent_id",
                      "seed_progress_id", "job_id", "source_id", "files", "id"} | extra
            or value["contract"] not in (CONTRACT, LEGACY_CONTRACT) or value["id"] != expected_dispatch_id
            or any(not session._hash(value[k]) for k in extra)
            or any(not session._hash(value[k]) for k in ("handle_id", "session_id", "intent_id", "seed_progress_id", "job_id", "source_id"))
            or not isinstance(value["source_commit"], str) or len(value["source_commit"]) != 40
            or any(c not in "0123456789abcdef" for c in value["source_commit"])
            or set(value["files"]) != {"intent.json", "source.tar.gz"}
            or {p.name for p in root.iterdir()} != {"dispatch.json", *value["files"]}):
        raise BalagError("Invalid compiled bootstrap dispatch.")
    for name, fact in value["files"].items():
        if jobs._hash_file(root / name, maximum=512*1024**2 if name.endswith(".tar.gz") else MAX_META) != fact:
            raise BalagError("Compiled bootstrap input bytes changed.")
    intent = jobs._unseal(read_json(root / "intent.json", MAX_META), "id")
    if (intent["id"] != value["intent_id"] or intent["source_id"] != value["source_id"]
            or intent["master_profile"]["schema_version"] != 2):
        raise BalagError("Compiled bootstrap intent/source differs.")
    return value


def restore(directory, output, *, expected_dispatch_id):
    from .processed_source_transport import import_job

    value = inspect(directory, expected_dispatch_id=expected_dispatch_id)
    root = _directory(directory)
    target = Path(output)
    target.mkdir()
    import_job(root / "source.tar.gz", target / "job", expected_job_id=value["job_id"],
               expected_sha256=value["files"]["source.tar.gz"]["sha256"])
    intent = read_json(root / "intent.json", MAX_META)
    with jobs._locked(target / "job") as job:
        request = jobs._request(job)
    if request["source_id"] != intent["source_id"]:
        raise BalagError("Restored authoring input has a different source identity.")
    return value, intent, request


def assets(job, request, output):
    """Only declared non-source assets cross into DSP workers, never the TOML tree."""
    output = Path(output)
    output.mkdir()
    for name in request.get("asset_files_sha256", {}):
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as sink:
            fact = jobs._hash_file(Path(job) / "source" / name, copy_to=sink, maximum=256*1024**2)
        if fact["sha256"] != request["asset_files_sha256"][name]:
            raise BalagError("Compiled asset changed during materialization.")
    return {str(p.relative_to(output)): jobs._hash_file(p) for p in output.rglob("*") if p.is_file()}
