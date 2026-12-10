"""Opt-in durable granular cache around the unchanged full-history renderer.

The provider owns Volume commit/reload and one coordinator. Source jobs and the
private window Pool retain their ordinary source/runtime/receipt bindings.
"""

from pathlib import Path
import shutil
import tempfile

from . import jobs, processed_source, processed_window_worker as serial
from .authoring import _directory
from .errors import BalagError
from .project import digest, load
from .render_artifact_cache import Store, NAME

CONTRACT = "processed-cached-worker-v1"


def runtime_identity():
    value = serial.runtime_identity()
    value.update(
        worker_contract=CONTRACT,
        cached_executor=digest(
            [
                Path(__file__).read_text(),
                Path(__file__).with_name("render_artifact_cache.py").read_text(),
            ]
        ),
        raw_task_executor=digest(Path(__file__).with_name("render_raw_tasks.py").read_text()),
    )
    return value


class CachedPool(serial.Pool):
    def __init__(self, *args, store, **kwargs):
        super().__init__(*args, **kwargs)
        self.store = store
        self.stages = {}

    def hydrate(self, raw_keys):
        members = self.store.hydrate(self.cache, raw_keys=set(raw_keys))
        for name in members:
            self.entries[name] = self._file(name)
        self.verify()  # Includes exact paired depth receipt/trace relationships.
        return self.store.snapshot()

    def record(self, event, cache_path=None):
        super().record(event, cache_path)
        counts = self.stages.setdefault(event["phase"], {"cache_hits": 0, "producer_calls": 0})
        counts["cache_hits"] += event["state"] == "cache_hit"
        counts["producer_calls"] += event["state"] == "complete"
        if cache_path is None:
            return
        path = Path(cache_path)
        if NAME.fullmatch(path.name) is None:
            return  # Selected crops/mix contributions are not durable source stages.
        members = {path.name: path}
        if path.name.startswith("fx8-"):
            key = path.stem.removeprefix("fx8-")
            for suffix in ("receipt", "gain"):
                name = "fx14-" + key + "." + suffix + ".json"
                if name in self.entries:
                    members[name] = self.cache / name
        self.store.publish(path.name, members)


def execute(directory, pool, cache_directory):
    root = _directory(directory)
    with jobs._locked(root) as locked:
        request = jobs._request(locked)
        project = load(root / "source")
        intended = processed_source._plan(root, request, project)
        existing = jobs._stage(root, "render", request, None)
        if existing is not None:
            return {
                "contract": CONTRACT,
                "execution": "not_started_complete_render",
                "source_manifest_id": processed_source.inspect(root, max_bytes=jobs.MAX_METADATA)[
                    "id"
                ],
            }
    serial._guard()
    from .runtime import audio_job
    from .circuit_runtime import job_binding
    from .gain_streaming import StreamingGainProcessor
    from .progress import observe
    from .render import render, raw_track_keys

    pool = Path(pool).absolute()
    if pool.is_relative_to(root) or root.is_relative_to(pool):
        raise BalagError("Private window pool must be outside the source job.")
    pool.mkdir(parents=True, exist_ok=True)
    pool = _directory(pool)
    with (
        serial.lease(root / "execution.lock"),
        serial.lease(pool / "pool.lock"),
        audio_job(),
        job_binding(root, request),
    ):
        if jobs._request(root) != request:
            raise BalagError("Source job changed before cached execution.")
        existing = jobs._stage(root, "render", request, None)
        if existing is not None:
            return {
                "contract": CONTRACT,
                "execution": "not_started_complete_render",
                "source_manifest_id": processed_source.inspect(root, max_bytes=jobs.MAX_METADATA)[
                    "id"
                ],
            }
        runtime = runtime_identity()
        options = (
            {"gain_processor": StreamingGainProcessor()}
            if request["selection"]["gain_backend"] == "streaming"
            else {}
        )
        gain_identity = None
        if "master_gain_automation" in project.config:
            from .gain_automation import FfmpegGainProcessor

            gain_identity = options.get("gain_processor", FfmpegGainProcessor()).identity()
        frames = round(project.duration_seconds * project.config["sample_rate"])
        binding = {
            "runtime": runtime,
            "renderer": jobs.implementation_identity(),
            "sample_rate": project.config["sample_rate"],
            "frames": frames,
            "gain_processor": gain_identity,
        }
        store = Store(cache_directory, binding)
        if (
            store.root.is_relative_to(root)
            or root.is_relative_to(store.root)
            or store.root.is_relative_to(pool)
            or pool.is_relative_to(store.root)
        ):
            raise BalagError("Durable cache must be independent from job and private pool.")
        cache = CachedPool(
            pool,
            request,
            runtime,
            project,
            gain_identity=gain_identity,
            retire_contributions=True,
            store=store,
        )
        before = cache.verify()
        required = (
            max(0, serial.MAX_CACHE_BYTES - before["bytes"])
            + intended["budget"]["maximum_selected_return_bytes"]
            + 4 * 1024**3
        )
        if shutil.disk_usage(pool).free < required:
            raise BalagError("Insufficient bounded renderer cache scratch.")
        keys = raw_track_keys(project, [t["id"] for t in project.tracks], runtime["backend"])
        hydrated = cache.hydrate(keys.values())
        with tempfile.TemporaryDirectory(prefix=".cached-window-", dir=root) as temporary:
            output = Path(temporary)
            with observe(cache.record):
                rendered = render(
                    project,
                    stems=True,
                    solo=None,
                    bars="-".join(map(str, request["selection"]["bars"])),
                    output=output / "mix.wav",
                    cache_directory=cache.cache,
                    **options,
                )
            if jobs._request(root) != request:
                raise BalagError("Source job changed during cached execution.")
            receipt = jobs.publish_stage(
                root, "render", serial._portable(rendered, project, output), runtime=runtime
            )
        manifest = processed_source.inspect(root, max_bytes=jobs.MAX_METADATA)
        return {
            "contract": CONTRACT,
            "execution": "rendered_source_window",
            "job_id": request["job_id"],
            "source_manifest_id": manifest["id"],
            "render_receipt_id": receipt["receipt_id"],
            "pool_before": before,
            "pool_after": cache.snapshot(),
            "hydration": hydrated,
            "durable_cache": store.snapshot(),
            "stages": cache.stages,
            "scope": "Actual full-history source render with granular durable stage reuse. Provider commit/reload and parallel execution are separate.",
        }
