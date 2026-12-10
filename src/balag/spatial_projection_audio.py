"""Remote bounded actual canonical stereo reads and explicit channel projection."""

from contextlib import contextmanager
import hashlib

from .errors import BalagError
from .spatial_binaural import _guard
from .spatial_projection_scene import POINT, output_names, output_inventory


class Sources:
    def __init__(self, files, scene, binding):
        _guard()
        self.files, self.scene, self.binding = files, scene, binding
        self.projections = {}
        self._observe()

    def stereo(self, source, first, last):
        import numpy as np

        result = np.zeros((last - first, 2), dtype=np.float64)
        for name in output_names(source):
            stream = self.files[name]
            stream.seek(first)
            data = stream.read(last - first, dtype="float64", always_2d=True)
            if data.shape != result.shape or not np.isfinite(data).all():
                raise BalagError("Projection source needs actual finite canonical stereo throughout.")
            if source["projection"]["kind"] == POINT and not np.array_equal(data[:, 0], data[:, 1]):
                raise BalagError("Projection point policy requires actual finite identical stereo channels.")
            result += data
        if not np.isfinite(result).all():
            raise BalagError("Coherent canonical-output sum is non-finite.")
        return result

    def mono(self, emitter, first, last):
        data = self.stereo(emitter["logical_source"], first, last)
        left, right = emitter["matrix"]
        if (left, right) == (1, 0):
            return data[:, 0].copy()
        if (left, right) == (.5, .5):
            return (data[:, 0] + data[:, 1]) * .5
        return data[:, 0] * left + data[:, 1] * right

    def _observe(self):
        import numpy as np
        from .spatial_projection_stats import observation

        frames = round(self.scene["duration_seconds"] * 48000)
        for source in self.scene["sources"]:
            energies, cross, half_sum, equal, hashed = [0., 0.], 0., 0., True, hashlib.sha256()
            for first in range(0, frames, 65536):
                data = self.stereo(source, first, min(first + 65536, frames))
                hashed.update(data.astype("<f8", copy=False).tobytes())
                for ear in (0, 1):
                    energies[ear] += float(np.sum(data[:, ear] * data[:, ear]))
                cross += float(np.sum(data[:, 0] * data[:, 1]))
                combined = (data[:, 0] + data[:, 1]) * .5
                half_sum += float(np.sum(combined * combined))
                equal = equal and bool(np.array_equal(data[:, 0], data[:, 1]))
            files = {n: self.binding["output_files"][n] for n in output_names(source)}
            self.projections[source["id"]] = observation(source, files, frames, hashed.hexdigest(), energies, cross, half_sum, equal)


@contextmanager
def source_files(job, scene):
    _guard()
    import soundfile as sf
    from . import jobs
    from .job_worker import _receipt_files

    files, snapshots = {}, {}
    try:
        with jobs._locked(job) as root:
            request = jobs._request(root)
            state = jobs._inspect(root, request)
            frames = round(scene["duration_seconds"] * 48000)
            if (not state["implementation_matches"] or "render" not in state["verified_stages"]
                    or request.get("spatial", {}).get("scene") != scene or scene.get("schema_version") != 6
                    or request["selection"]["solo"] or request["source_id"] != scene["sources"][0]["signal"]["source_id"]
                    or request["geometry"] != {"sample_rate": 48000, "channels": 2, "frames": frames}):
                raise BalagError("Projection receiver requires its exact verified canonical output request.")
            inputs = _receipt_files(root, request, "render")
            receipts = state["verified_stages"]["render"]["files"]
            selected = output_inventory(scene, receipts)
            for name in selected:
                stream = sf.SoundFile(inputs[name])
                files[name] = stream
                snapshots[name] = inputs[name].stat()
                if stream.samplerate != 48000 or stream.channels != 2 or stream.frames != frames:
                    raise BalagError("Canonical projection output has a different rate/channel/frame geometry.")
            binding = {"job_id": request["job_id"], "source_id": request["source_id"],
                "render_receipt_id": state["verified_stages"]["render"]["receipt_id"],
                "stem_files": {n: r for n, r in receipts.items() if n.startswith("stem-")}, "output_files": selected}
            yield Sources(files, scene, binding)
            for name, before in snapshots.items():
                after = inputs[name].stat()
                if any(getattr(before, k) != getattr(after, k) for k in
                       ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink")):
                    raise BalagError("Canonical output changed during projection; no result may be published.")
    finally:
        for stream in files.values():
            stream.close()
