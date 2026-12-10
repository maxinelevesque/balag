"""Analysis-only reference profiles and portable numeric target specifications."""

import hashlib
import importlib.metadata
import json
import math
import subprocess
import tempfile
from pathlib import Path

from .errors import BalagError
from .project import digest, number
from .runtime import executable, serial_audio_job, run_audio


PITCH_CLASSES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def load_targets(path):
    from .analysis import score_targets
    from .schemas import validate

    data = json.loads(Path(path).read_text())
    targets = (
        data["targets"]
        if isinstance(data, dict) and isinstance(data.get("targets"), dict)
        else data
    )
    validate(targets, "targets", Path(path).name)
    score_targets({}, targets)  # includes finite/range-order checks, no numerical imports
    return targets


def _sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while block := f.read(1024 * 1024):
            h.update(block)
    return h.hexdigest()


def _decode(root, asset):
    source = root / asset["path"]
    probe = run_audio(
        [
            executable("ffprobe"),
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(source),
        ],
        timeout=30,
    )
    try:
        duration = float(json.loads(probe.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError) as exc:
        raise BalagError(
            "Reference duration is unknown; supply a bounded local WAV/FLAC clip."
        ) from exc
    if not math.isfinite(duration) or not 0 < duration <= 300:
        raise BalagError(
            "Reference profiles require an audio clip up to 300 seconds; trim locally first."
        )
    version = subprocess.run(
        [executable("ffmpeg"), "-version"], capture_output=True, text=True, timeout=10
    ).stdout.splitlines()[0]
    key = digest(
        {
            "sha256": asset["sha256"],
            "decoder": version,
            "rate": 48000,
            "channels": 2,
            "codec": "pcm_f32le",
        }
    )
    directory = root / "refs-cache/analysis"
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / f"{key}.wav"
    if not output.exists():
        with tempfile.TemporaryDirectory(prefix=".decode-", dir=directory) as tmp:
            temporary = Path(tmp) / "audio.wav"
            run_audio(
                [
                    executable("ffmpeg"),
                    "-v",
                    "error",
                    "-nostdin",
                    "-y",
                    "-threads",
                    "1",
                    "-protocol_whitelist",
                    "file",
                    "-i",
                    str(source),
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_f32le",
                    "-map_metadata",
                    "-1",
                    str(temporary),
                ]
            )
            temporary.replace(output)
            output.chmod(0o444)
    return output, {
        "source_sha256": asset["sha256"],
        "decode_hash": key,
        "ffmpeg": version,
        "sample_rate": 48000,
        "channels": 2,
        "codec": "pcm_f32le",
    }


@serial_audio_job
def temporal_profile(audio, rate, *, tempo=None, beats_per_bar=4):
    """Relative RMS/onset activity and autocorrelation tempo candidates, not song segmentation."""
    from .analysis import _audio_modules, _rms_series

    np, _, signal = _audio_modules()
    if tempo is not None:
        number(tempo, "tempo", 30, 300)
    number(beats_per_bar, "beats_per_bar", 1, 12)
    if type(beats_per_bar) is not int:
        raise BalagError("beats_per_bar must be an integer.")
    times, envelope, resolution = _rms_series(audio, rate, np)
    novelty = np.maximum(0, np.diff(envelope, prepend=0))
    strength = float(novelty.max())
    peak = float(envelope.max())
    detected = []
    if strength > 1e-8:
        indices, _ = signal.find_peaks(
            np.pad(novelty, (1, 1)),
            height=strength * 0.15,
            prominence=strength * 0.1,
            distance=max(1, round(0.04 / resolution)),
        )
        detected = [float(times[i - 1]) for i in indices if 1 <= i <= len(times)]
    window = 4 * beats_per_bar * 60 / tempo if tempo else 2.0
    duration = len(audio) / rate
    density = []
    for start in np.arange(0, duration, window):
        end = min(float(start) + window, duration)
        values = envelope[(times >= start) & (times < end)]
        rms = float(np.sqrt(np.mean(values**2))) if len(values) else 0
        density.append(
            {
                "start_seconds": float(start),
                "end_seconds": end,
                "rms_dbfs": 20 * math.log10(rms) if rms else None,
                "active_fraction": float(np.mean(values >= peak * 0.1))
                if peak and len(values)
                else 0.0,
                "onset_count": sum(float(start) <= time < end for time in detected),
            }
        )
    candidates = []
    if len(detected) >= 4 and duration >= 3 and strength > 1e-8:
        centered = novelty - novelty.mean()
        correlation = signal.correlate(centered, centered, mode="full", method="fft")[
            len(centered) - 1 :
        ]
        low = max(1, math.ceil(60 / (220 * resolution)))
        high = min(len(correlation) - 2, math.floor(60 / (50 * resolution)))
        if high > low and correlation[0] > 0:
            indices, _ = signal.find_peaks(correlation[low - 1 : high + 2])
            indices = indices + low - 1
            indices = [int(i) for i in indices if low <= i <= high and correlation[i] > 0]
            for i in sorted(indices, key=lambda i: float(correlation[i]), reverse=True)[:5]:
                a, b, c = map(float, correlation[i - 1 : i + 2])
                divisor = a - 2 * b + c
                offset = 0.5 * (a - c) / divisor if divisor else 0
                lag = i + max(-0.5, min(0.5, offset))
                candidates.append(
                    {
                        "bpm": 60 / (lag * resolution),
                        "autocorrelation_strength": max(
                            0, min(1, float(correlation[i] / correlation[0]))
                        ),
                    }
                )
    return {
        "duration_seconds": duration,
        "window_seconds": window,
        "density": density,
        "tempo": {
            "bpm": candidates[0]["bpm"] if candidates else None,
            "candidates": candidates,
            "method": "Autocorrelation of 10 ms channel-power RMS-rise novelty; 50–220 BPM",
            "confidence": "uncalibrated",
            "supplied_bpm": tempo,
            "limitations": [
                "Half/double-tempo and subdivisions are ambiguous.",
                "Sparse/steady audio may have no usable pulse; null is not zero BPM.",
            ],
        },
        "density_method": "Relative RMS activity and onset counts, not instrument/arrangement transcription",
        "limitations": [
            "Two-second windows by default; four supplied-tempo bars when tempo is given.",
            "Active means window RMS bins >=10% of the file peak RMS; relative proxy only.",
            "No independent section boundaries or key inference.",
        ],
    }


@serial_audio_job
def tonal_profile(audio, rate):
    from .spectral import constant_q
    from .analysis import _audio_modules

    np, _, _ = _audio_modules()
    frequencies, _, power, meta = constant_q(audio, rate, max_frames=128)
    values = power.mean(axis=1)
    chroma = np.zeros(12)
    for frequency, value in zip(frequencies, values):
        midi = round(69 + 12 * math.log2(float(frequency) / 440))
        chroma[midi % 12] += value
    total = float(chroma.sum())
    profile = {
        label: float(chroma[i] / total) if total else None for i, label in enumerate(PITCH_CLASSES)
    }
    dominant = PITCH_CLASSES[int(chroma.argmax())] if total else None
    return {
        "pitch_class_energy": profile,
        "dominant_pitch_class": dominant,
        "key_estimate": None,
        "method": "Mean overlapping constant-Q bin amplitude² grouped by pitch class and normalized",
        "transform": meta,
        "limitations": [
            "Pitch-class profile is not a key estimate or note transcription.",
            "Harmonics, percussion and sparse/edge frames can bias the profile.",
        ],
    }


@serial_audio_job
def reference_targets(root, asset_id, *, tempo=None, beats_per_bar=4, tonal=True):
    from .assets import load_asset
    from .analysis import analyze_file, _audio_modules, _read_audio

    if tempo is not None:
        number(tempo, "tempo", 30, 300)
    number(beats_per_bar, "beats_per_bar", 1, 12)
    if type(beats_per_bar) is not int:
        raise BalagError("beats_per_bar must be an integer.")
    root = Path(root).resolve()
    asset = load_asset(root, asset_id)
    if asset["kind"] != "reference":
        raise BalagError("ref targets requires a reference ID; samples are a separate pool.")
    audio_path, decoder = _decode(root, asset)
    versions = {
        name: importlib.metadata.version(name)
        for name in ("numpy", "scipy", "soundfile", "pyloudnorm")
    }
    implementation = {
        name: _sha(Path(__file__).with_name(name + ".py"))
        for name in ("analysis", "references", "spectral")
    }
    key = digest(
        {
            "asset": asset["id"],
            "decoder": decoder,
            "versions": versions,
            "implementation": implementation,
            "tempo": tempo,
            "beats_per_bar": beats_per_bar,
            "tonal": tonal,
        }
    )
    profile_path = root / "refs-cache/targets" / f"{key}.json"
    if profile_path.exists():
        cached = json.loads(profile_path.read_text())
        if cached["audio_sha256"] != _sha(audio_path):
            raise BalagError(
                "Derived reference audio failed its content check; remove the corrupt analysis cache."
            )
        cached["cache_hit"] = True
        return cached
    metrics = analyze_file(audio_path)
    np, sf, _ = _audio_modules()
    audio, rate, _ = _read_audio(audio_path, np, sf)
    target = {}
    if metrics["integrated_lufs"] is not None:
        target["integrated_lufs"] = [metrics["integrated_lufs"] - 1, metrics["integrated_lufs"] + 1]
    for band, value in metrics["band_energy"].items():
        if value is not None:
            target["band_energy." + band] = [max(0, value - 0.05), min(1, value + 0.05)]
    result = {
        "schema_version": 1,
        "kind": "reference-target-profile",
        "reference": asset_id,
        "source_sha256": asset["sha256"],
        "audio_sha256": _sha(audio_path),
        "decoder": decoder,
        "analysis_versions": versions,
        "implementation": implementation,
        "metrics": metrics,
        "targets": target,
        "spectral_balance": metrics["band_energy"],
        "temporal": temporal_profile(audio, rate, tempo=tempo, beats_per_bar=beats_per_bar),
        "tonal": tonal_profile(audio, rate) if tonal else None,
        "target_policy": "LUFS ±1; normalized band proportions ±0.05 clipped to [0,1]. "
        "A starting suggestion, not a preregistered milestone target.",
        "profile_hash": key,
        "cache_hit": False,
        "limitations": [
            "Reference audio and decoded derivatives remain analysis-only inside refs-cache.",
            "Tempo/density/tonal outputs are labelled estimates/proxies; not ground truth.",
        ],
    }
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result
