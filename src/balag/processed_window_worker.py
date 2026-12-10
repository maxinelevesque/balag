"""Opt-in source-window producer over one exact, private full-history cache pool.

Uses the unchanged ordinary renderer and source requests. A distinct runtime
records this executor; ordinary cross-variant/cache semantics are not expanded.
Completed stages remain ordinary portable sources. Pool scratch is not a capsule.
"""

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

from . import jobs, processed_source
from .authoring import _directory
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest, load
from .render_journal import (_NAME, _valid_receipt, _wav_receipt, _atomic_json,
                             MAX_CACHE_BYTES, MAX_INDEX_BYTES, MAX_ENTRIES)
from .spatial_processed_sequence import _same_source

CONTRACT = "processed-window-worker-v1"
POOL = "processed-window-pool-v1"
DEPTH = re.compile(r"fx14-([a-f0-9]{64})\.(receipt|gain)\.json\Z")
MANIFEST = re.compile(r"mix8-[a-f0-9]{64}-[a-f0-9]{64}\.json\Z")
ASSET = re.compile(r"waveform-assets-[a-f0-9]{64}\.tar\.gz\Z")
# Explicit new executor retention for the three frozen Copper and Air sources.
# Historical pool qualifications deny all fresh gain processing on late windows;
# keep their full-history cache retention unchanged.
CONTRIBUTION_CROP_SOURCE_IDS = (
    "9a5938c67970f61d05be11dbeffb8a486106acac948e5164e40bd4f579f88d37",
    "1698c185c348f3aa0b6e988fe0f69d50a8e125c611b400fad4436abae191a18e",
    "36078ccac795fb1347090fb9d1cb1ff542fc3671ef733cdd087be5f5d6644b29",
)


def implementation():
    files = {name: hashlib.sha256(read_regular(Path(__file__).parent / name, 2*1024**2)).hexdigest()
             for name in ("processed_window_worker.py", "spatial_processed_sequence.py", "portable_render.py")}
    return {"files_sha256": files, "id": digest(files)}


@contextmanager
def lease(path):
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError("Window execution lease must be a private regular file.")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BalagError("Another worker owns this source window or cache pool.") from None
        yield
    finally:
        os.close(descriptor)


def runtime_identity():
    from .job_worker import runtime_identity as ordinary

    value = ordinary()
    value.update(worker_contract=CONTRACT, worker_code_sha256=digest(Path(__file__).read_text()),
                 processed_window_implementation=implementation())
    return value


def _guard():
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise BalagError("Unfinished processed windows require a remote audio worker; no local DSP was started.")
    from .runtime import require_memory, limit_threads
    require_memory()
    limit_threads()


class Pool:
    def __init__(self, root, request, runtime, project, *, gain_identity=None, retire_contributions=False):
        self.root, self.cache = root, root / "cache"
        self.rate = project.config["sample_rate"]
        self.frames = round(project.duration_seconds*self.rate)
        self.binding = {"source": _same_source(request), "runtime": runtime,
                        "executor": implementation(), "sample_rate": self.rate, "frames": self.frames,
                        "contribution_retention": "selected-crop-release-v1" if retire_contributions else "full-history-v1"}
        self.entries = {}
        self.hits, self.completed = 0, 0
        self.retired_contribution_bytes = 0
        self.retire_contributions = retire_contributions
        self.crop_frames = project.frame_bounds(*request["selection"]["bars"])
        self.gain_identity = gain_identity
        self.master_lane = None
        if "master_gain_automation" in project.config:
            from .automation8 import context
            from .gain_automation import compile_gain_lane
            self.master_lane = compile_gain_lane(project.config["master_gain_automation"],
                **context(project), low=-60, high=12)
        descriptor = root / "pool.json"
        if descriptor.exists() or descriptor.is_symlink():
            value = jobs._unseal(read_json(descriptor, MAX_INDEX_BYTES), "id")
            if (set(value) != {"contract", "binding", "entries", "id"}
                    or value["contract"] != POOL or value["binding"] != self.binding
                    or not isinstance(value["entries"], dict) or len(value["entries"]) > MAX_ENTRIES*3):
                raise BalagError("Window pool belongs to another source/native/runtime/executor.")
            self.entries = value["entries"]
        else:
            with os.scandir(root) as children:
                if any(p.name != "pool.lock" for p in children):
                    raise BalagError("New window pool must be empty apart from its lease.")
            self.cache.mkdir()
        _directory(self.cache)

    def _file(self, name):
        if _NAME.fullmatch(name):
            descriptor = os.open(self.cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                try:
                    row = _wav_receipt(descriptor, name, self.rate, self.frames)
                except (OSError, ValueError):
                    raise BalagError("Registered window pool WAV is corrupt; preserve it for inspection.") from None
            finally:
                os.close(descriptor)
            if not _valid_receipt(name, row, self.rate, self.frames):
                raise BalagError("Window pool WAV geometry is invalid.")
            return {"kind": "wave", "receipt": row}
        if DEPTH.fullmatch(name):
            read_json(self.cache / name, jobs.MAX_METADATA)
            return {"kind": "depth_metadata", "receipt": jobs._hash_file(self.cache / name, maximum=jobs.MAX_METADATA)}
        raise BalagError("Unrecognized window pool file role.")

    def _save(self):
        if (len(self.entries) > MAX_ENTRIES*3
                or sum(row["kind"] == "wave" for row in self.entries.values()) > MAX_ENTRIES
                or sum(r["receipt"]["bytes"] for r in self.entries.values()) > MAX_CACHE_BYTES):
            raise BalagError("Window pool exceeds the unchanged20GiBcache bound.")
        value = jobs._seal({"contract": POOL, "binding": self.binding, "entries": self.entries}, "id")
        descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _atomic_json(descriptor, "pool.json", value, MAX_INDEX_BYTES)
        finally:
            os.close(descriptor)
        return value["id"]

    def _depth(self, wave):
        if not wave.startswith("fx8-"):
            return
        key = wave[4:-4]
        name = "fx14-" + key + ".receipt.json"
        if not (self.cache / name).exists() and not (self.cache / name).is_symlink():
            return
        value = jobs._unseal(read_json(self.cache / name, jobs.MAX_METADATA), "receipt_id")
        if (set(value) != {"contract", "binding", "audio", "trace", "summary", "receipt_id"}
                or value["contract"] not in ("depth-stage-cache-v1", "studio-stage-cache-v1")
                or digest(value["binding"]) != key
                or value["audio"] != {k: self.entries[wave]["receipt"][k] for k in ("bytes", "sha256")}):
            raise BalagError("Pooled effect receipt does not bind its exact WAV/key.")
        self.entries[name] = self._file(name)
        if value["trace"] is not None:
            trace = "fx14-" + key + ".gain.json"
            row = self._file(trace)
            if row["receipt"] != value["trace"]:
                raise BalagError("Pooled effect gain trace differs from its exact receipt.")
            self.entries[trace] = row

    def verify(self):
        # Authenticate every advertised file before pruning private crop scratch.
        for name, expected in self.entries.items():
            if self._file(name) != expected:
                raise BalagError("Registered window pool bytes changed; preserve the pool and use a fresh one.")
        with os.scandir(self.cache) as children:
            for count, entry in enumerate(children, 1):
                if count > MAX_ENTRIES*6+32:
                    raise BalagError("Window pool scan exceeds its bounded inventory.")
                name = entry.name
                # Previous crops are already in immutable canonical objects.
                # Unadvertised complete/partial scratch is not reusable evidence.
                if name.startswith("crop8-") or name not in self.entries:
                    if not (_NAME.fullmatch(name) or DEPTH.fullmatch(name)
                            or MANIFEST.fullmatch(name) or ASSET.fullmatch(name)):
                        raise BalagError("Unknown window pool scratch; preserve it for inspection.")
                    if not entry.is_file(follow_symlinks=False) or entry.is_symlink():
                        raise BalagError("Window pool scratch must be regular files.")
                    os.unlink(self.cache / name)
                    self.entries.pop(name, None)
        for name in list(self.entries):
            if _NAME.fullmatch(name):
                self._depth(name)
        self._save()
        return self.snapshot()

    def snapshot(self):
        return {"entries": len(self.entries), "bytes": sum(r["receipt"]["bytes"] for r in self.entries.values()),
                "hits": self.hits, "completed": self.completed,
                "retired_contribution_bytes": self.retired_contribution_bytes}

    def _retire_cropped_contribution(self, crop):
        """Discard only a stem's full-length copies after its exact crop closes.

        render8 keeps the cropped path for publication. Its contribution and
        optional master-gain copy have no later consumers. Native tracks,
        inserts, sends, returns and master inputs remain reusable. Derive the
        dependency using the pinned renderer/GainCache keys, never event order.
        """
        if not self.retire_contributions or not crop.startswith("crop8-"):
            return
        if self.master_lane is not None and self.gain_identity is None:
            return
        first, last = self.crop_frames
        for name in list(self.entries):
            if not name.startswith("contribution8-"):
                continue
            key = name.removeprefix("contribution8-").removesuffix(".wav")
            obsolete = [name]
            if self.master_lane is not None:
                key = digest({"upstream":key, "lane":self.master_lane,
                    "processor":self.gain_identity, "sample_rate":self.rate, "frames":self.frames})
                obsolete.append("gain-"+key+".wav")
            if crop != "crop8-"+digest([key, first, last])+".wav":
                continue
            if self.entries[crop]["receipt"]["frames"] != last-first:
                raise BalagError("Contribution crop has unexpected selected geometry; preserve its inputs.")
            # Verify all inputs before deleting any. Corruption is retained as
            # evidence, even when the completed crop itself is already sound.
            for old in obsolete:
                if old not in self.entries or self._file(old) != self.entries[old]:
                    raise BalagError("Contribution crop input changed; preserve the cache.")
            for old in obsolete:
                (self.cache/old).unlink()
                self.retired_contribution_bytes += self.entries.pop(old)["receipt"]["bytes"]
            return

    def record(self, event, cache_path=None):
        from .progress import validate_event
        import json

        event = validate_event(event)
        if cache_path is not None:
            path = Path(cache_path)
            if (path.parent.resolve() != self.cache.resolve() or not _NAME.fullmatch(path.name)
                    or event["state"] not in ("complete", "cache_hit")):
                raise BalagError("Window progress can receipt only a completed direct cache WAV.")
            actual = self._file(path.name)
            if event["state"] == "cache_hit" and self.entries.get(path.name) != actual:
                raise BalagError("Window cache hit has no matching verified pool receipt.")
            self.entries[path.name] = actual
            self._depth(path.name)
            self._retire_cropped_contribution(path.name)
            self._save()
        self.hits += event["state"] == "cache_hit"
        self.completed += event["state"] == "complete"
        print("BALAG_PROGRESS=" + json.dumps(event), flush=True)


def _portable(rendered, project, output):
    files = {"mix.wav": Path(rendered["mix"])}
    for group, prefix in (("stems", "stem-"), ("bus_stems", "bus-")):
        files.update({prefix+key+".wav": Path(path) for key, path in rendered.get(group, {}).items()})
    if rendered.get("waveform_asset_archive"):
        files["waveform-assets.tar.gz"] = Path(rendered["waveform_asset_archive"]["path"])
    files.update({name: Path(path) for name, path in rendered.get("dynamics_artifacts", {}).items()})
    metadata = {k: v for k, v in rendered.items() if k not in (
        "mix", "manifest", "stems", "bus_stems", "processed_buses", "dry_mix", "pre_master_mix", "dynamics_artifacts")}
    if "waveform_asset_archive" in metadata:
        metadata["waveform_asset_archive"] = {**metadata["waveform_asset_archive"], "path": "waveform-assets.tar.gz"}
    from .portable_render import write
    return write(output,project.identity,metadata,files)


def execute(directory, pool):
    root = _directory(directory)
    with jobs._locked(root) as locked:
        request = jobs._request(locked)
        project = load(root / "source")
        intended = processed_source._plan(root, request, project)
        existing = jobs._stage(root, "render", request, None)
        if existing is not None:
            manifest = processed_source.inspect(root, max_bytes=jobs.MAX_METADATA)
            return {"contract": CONTRACT, "job_id": request["job_id"], "source_manifest_id": manifest["id"],
                    "render_receipt_id": existing["receipt_id"], "execution": "not_started_complete_render"}
    _guard()
    from .runtime import audio_job
    from .circuit_runtime import job_binding
    from .progress import observe
    from .render import render
    from .gain_streaming import StreamingGainProcessor

    pool = Path(pool).absolute()
    if pool.is_relative_to(root) or root.is_relative_to(pool):
        raise BalagError("Window pool must be separate from canonical source jobs.")
    pool.mkdir(parents=True, exist_ok=True)
    pool = _directory(pool)
    with lease(root / "execution.lock"), lease(pool / "pool.lock"), audio_job(), job_binding(root, request):
        if jobs._request(root) != request:
            raise BalagError("Source request changed before window execution.")
        existing = jobs._stage(root, "render", request, None)
        if existing is not None:
            manifest = processed_source.inspect(root, max_bytes=jobs.MAX_METADATA)
            return {"contract": CONTRACT, "job_id": request["job_id"], "source_manifest_id": manifest["id"],
                    "render_receipt_id": existing["receipt_id"], "execution": "not_started_complete_render"}
        runtime = runtime_identity()
        retire = request["source_id"] in CONTRIBUTION_CROP_SOURCE_IDS
        options = {"gain_processor": StreamingGainProcessor()} if request["selection"]["gain_backend"] == "streaming" else {}
        gain_identity = None
        if "master_gain_automation" in project.config:
            from .gain_automation import FfmpegGainProcessor
            gain_identity = options.get("gain_processor", FfmpegGainProcessor()).identity()
        cache = Pool(pool, request, runtime, project, gain_identity=gain_identity, retire_contributions=retire)
        before = cache.verify()
        required = max(0, MAX_CACHE_BYTES-before["bytes"]) + intended["budget"]["maximum_selected_return_bytes"] + 4*1024**3
        if shutil.disk_usage(pool).free < required:
            raise BalagError("Insufficient scratch for the bounded source-window cache and selected return.")
        with tempfile.TemporaryDirectory(prefix=".processed-window-", dir=root) as temporary:
            output = Path(temporary)
            with observe(cache.record):
                rendered = render(project, stems=True, solo=None,
                    bars="-".join(map(str, request["selection"]["bars"])),
                    output=output / "mix.wav", cache_directory=cache.cache, **options)
            if jobs._request(root) != request:
                raise BalagError("Source request changed during window execution.")
            publication = jobs.publish_stage(root, "render", _portable(rendered, project, output), runtime=runtime)
        manifest = processed_source.inspect(root, max_bytes=jobs.MAX_METADATA)
        return {"contract": CONTRACT, "job_id": request["job_id"], "source_manifest_id": manifest["id"],
                "render_receipt_id": publication["receipt_id"], "runtime_id": digest(runtime),
                "pool_before": before, "pool_after": cache.snapshot(), "execution": "rendered_source_window",
                "scope": "Actual canonical source stage. Pool scratch is source/runtime-bound local worker reuse, not portable recovery or a speed guarantee."}
