"""Optional Chrome render host. No dependency on Node for default Python renders."""

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from .errors import BalagError
from .project import digest
from .runtime import executable, require_memory, run_audio, serial_audio_job
from .web_bundle import export_web


@serial_audio_job
def render_web(project, *, stems=False, bars=None, output=None):
    from .render import bar_range

    first, last = bar_range(bars, project.config["bars"])
    start, end = project.frame_bounds(first, last)
    rate = project.config["sample_rate"]
    web = Path(
        os.environ.get("BALAG_WEB_DIR", Path(__file__).resolve().parents[2] / "web")
    ).resolve()
    runner = web / "render.mjs"
    if not runner.is_file() or not (web / "dist/index.js").is_file():
        raise BalagError(
            "Build web with npm ci --ignore-scripts and npm run build. Set BALAG_WEB_DIR to that trusted directory."
        )
    require_memory()
    with tempfile.TemporaryDirectory(prefix="balag-web-") as directory:
        stage = Path(directory)
        bundle = export_web(project, asset_dir=stage / "assets")
        (stage / "request.json").write_text(
            json.dumps({"bundle": bundle, "stems": stems}, allow_nan=False)
        )
        result = run_audio([executable("node"), runner, stage], timeout=600)
        info = json.loads(result.stdout)
        if info["rate"] != rate or info["frames"] != project.frame_at_bar(
            project.config["bars"] + 1
        ):
            raise BalagError("Chrome did not return the full project clock.")
        require_memory()
        import numpy as np
        import soundfile as sf

        files = [runner, web / "browser.mjs", *sorted((web / "dist").glob("*.js"))]
        backend = {
            "name": "web",
            "browser": info["version"],
            "preview": True,
            "implementation": digest(
                {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
            ),
        }
        key = digest([bundle, backend, first, last, stems])
        cache = project.root / ".balag-cache/renders"
        cache.mkdir(parents=True, exist_ok=True)

        def publish(name):
            raw = stage / (name + ".f32")
            if raw.stat().st_size != info["frames"] * 8:
                raise BalagError("Unexpected web PCM length for " + name)
            pcm = np.memmap(raw, dtype="<f4", mode="r").reshape(-1, 2)[start:end]
            if not np.isfinite(pcm).all():
                raise BalagError("Nonfinite web audio in " + name)
            path = cache / f"web-{key}-{name.replace(':', '-')}.wav"
            sf.write(path, pcm, rate, subtype="FLOAT")
            return str(path)

        tracks = {t["id"]: publish("track:" + t["id"]) for t in bundle["tracks"]} if stems else {}
        buses = {b["id"]: publish("bus:" + b["id"]) for b in bundle["buses"]} if stems else {}
        mix = publish("mix")
        if output:
            target = Path(output).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            if target != Path(mix):
                shutil.copyfile(mix, target)
            mix = str(target)
        return {
            "schema_version": 1,
            "backend": backend,
            "render_hash": key,
            "project_hash": project.identity,
            "bars": [first, last],
            "frames": end - start,
            "sample_rate": rate,
            "mix": mix,
            "tempo": project.config["tempo"],
            "beats_per_bar": project.config["beats_per_bar"],
            "master_gain_db": project.config["master_gain_db"],
            "stems": tracks,
            "bus_stems": buses,
            "stem_stage": "post_master_gain_pre_master_effects",
        }


def measure(left, right):
    import numpy as np
    import pyloudnorm as pyln
    import soundfile as sf
    from scipy.signal import welch

    a, rate = sf.read(left, always_2d=True)
    b, other = sf.read(right, always_2d=True)
    if rate != other or a.shape != b.shape or a.shape[1] != 2:
        raise BalagError("Comparison requires aligned stereo renders at the same rate.")
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        raise BalagError("Comparison requires finite PCM.")
    if not a.any() or not b.any() or len(a) < rate * 0.4:
        return {"pass": False, "reason": "Silent or shorter than a loudness block."}
    meter = pyln.Meter(rate)
    loudness = meter.integrated_loudness(b) - meter.integrated_loudness(a)
    if not np.isfinite(loudness):
        return {"pass": False, "reason": "Below loudness gate."}

    def features(x):
        magnitude = np.max(np.abs(x), axis=1)
        onset = np.argmax(magnitude >= magnitude.max() * 0.01)
        width = max(1, rate // 100)
        envelope = np.sqrt(
            np.mean(x[: len(x) // width * width].reshape(-1, width, 2) ** 2, axis=(1, 2))
        )
        f, power = welch(x, rate, nperseg=min(len(x), 8192), axis=0)
        bands = {
            str(center): float(power[(f >= center / 2**0.5) & (f < center * 2**0.5)].sum())
            for center in (31.25, 62.5, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)
            if center / 2**0.5 < rate / 2
        }
        return onset, envelope, bands

    i, x, u = features(a)
    j, y, v = features(b)
    onset = float(abs(i - j) * 1000 / rate)
    corr = float(np.corrcoef(x, y)[0, 1]) if x.std() and y.std() else float(np.array_equal(x, y))
    signed = {k: float(10 * np.log10(max(v[k], 1e-30) / max(u[k], 1e-30))) for k in u}
    bands = {k: abs(delta) for k, delta in signed.items()}
    return {
        "loudness_delta_lu": float(abs(loudness)),
        "web_minus_python_lu": float(loudness),
        "first_onset_delta_ms": onset,
        "envelope_correlation": corr,
        "octave_delta_db": bands,
        "web_minus_python_octave_db": signed,
        "pass": bool(
            abs(loudness) <= 1 and onset <= 2 and corr >= 0.9 and max(bands.values()) <= 2
        ),
    }


@serial_audio_job
def compare_web(project, bars=None):
    from .render import render

    web = render_web(project, stems=True, bars=bars)
    python = render(project, stems=True, bars=bars)
    if python["project_hash"] != web["project_hash"]:
        raise BalagError("Project changed during comparison.")
    require_memory()
    results = {"mix": measure(python["mix"], web["mix"])}
    for group in ("stems", "bus_stems"):
        for name, path in python.get(group, {}).items():
            results[group + "/" + name] = measure(path, web[group][name])
    return {
        "project_hash": project.identity,
        "bars": web["bars"],
        "python": python["render_hash"],
        "web": web["render_hash"],
        "results": results,
        "pass": all(x["pass"] for x in results.values()),
    }
