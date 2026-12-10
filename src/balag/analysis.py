"""Bounded, serial tier-1 analysis. Importing this module loads no numeric stack.

``bars`` describes the score coordinates of an *already cropped* file, as in a
render manifest; it does not crop the audio again. Metrics cover every supplied
frame. Undefined numbers (including silence in dB) are JSON null, never NaN/Inf.
"""
import math
import re
import shutil
import warnings
from bisect import bisect_left, bisect_right
from pathlib import Path

from .errors import BalagError
from .runtime import limit_threads, require_memory, run_audio, serial_audio_job

BANDS = {"sub20_60": (20, 60), "low60_250": (60, 250),
         "mid250_2000": (250, 2000), "high2000_8000": (2000, 8000),
         "air8000_20000": (8000, 20000)}
# Ten minutes at 48 kHz permits the commissioned long-form piece. Larger
# allocations require a stronger guard; FFT/RMS work remains block bounded.
MAX_AUDIO_FRAMES = 48_000 * 600
LONGFORM_MEMORY_FRAMES = 48_000 * 300
LONGFORM_MINIMUM_MB = 2500


def _audio_modules():
    require_memory()
    limit_threads()
    try:
        import numpy as np
        import soundfile as sf
        from scipy import signal
    except ImportError as exc:
        raise BalagError("Analysis needs numpy, scipy and soundfile; run uv sync.") from exc
    return np, sf, signal


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _db(amplitude):
    return 20 * math.log10(amplitude) if amplitude > 0 else None


def _read_audio(path, np, sf):
    """Caller must obtain numeric modules through the guarded loader first."""
    try:
        path = Path(path).resolve()
        with sf.SoundFile(path) as handle:
            if not 0 < handle.frames <= MAX_AUDIO_FRAMES:
                raise BalagError(f"Audio must contain 1..{MAX_AUDIO_FRAMES} frames; "
                                 "render a shorter bar range for analysis.")
            if handle.channels not in (1, 2):
                raise BalagError("Analysis accepts mono or stereo audio; downmix first.")
            if handle.frames > LONGFORM_MEMORY_FRAMES:
                require_memory(LONGFORM_MINIMUM_MB)
            rate = handle.samplerate
            audio = handle.read(dtype="float32", always_2d=True)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        raise BalagError(f"Cannot read audio: {exc}") from exc
    for start in range(0, len(audio), 65536):
        if not np.isfinite(audio[start:start + 65536]).all():
            raise BalagError("Audio contains NaN or infinity; fix the source render first.")
    return audio, rate, path


def _score_span(project, bars):
    if project is None:
        if bars is not None:
            raise BalagError("Score bar coordinates require a project.")
        return None, 0.0
    maximum = project.config["bars"]
    if bars is None:
        bounds = (1, maximum)
    else:
        try:
            bounds = tuple(int(x) for x in bars.split("-")) if isinstance(bars, str) else tuple(bars)
        except (TypeError, ValueError) as exc:
            raise BalagError("Use bars FIRST-LAST or [first, last], inclusive.") from exc
    if (len(bounds) != 2 or any(type(x) is not int for x in bounds)
            or not 1 <= bounds[0] <= bounds[1] <= maximum):
        raise BalagError(f"Use inclusive score bars within 1-{maximum}.")
    if hasattr(project, 'seconds_at_bar'):
        origin = project.seconds_at_bar(bounds[0])
    elif project.config.get('schema_version', 1) < 15:
        # Historical score-conditioned analysis accepts lightweight score objects.
        origin = (bounds[0] - 1) * project.bar_seconds
    else:
        raise BalagError('Variable-time score analysis requires explicit project timing methods.')
    return list(bounds), origin


def _levels(audio, np):
    # Stable streaming covariance, without a full float64 copy of the file.
    channels = audio.shape[1]
    mean, covariance = np.zeros(channels), np.zeros((channels, channels))
    seen, energy, peak = 0, 0.0, 0.0
    for start in range(0, len(audio), 65536):
        block = audio[start:start + 65536].astype(np.float64)
        n = len(block)
        peak = max(peak, float(np.max(np.abs(block))))
        energy += float(np.einsum("ij,ij->", block, block))
        local_mean = block.mean(axis=0)
        delta = local_mean - mean
        centered = block - local_mean
        covariance += centered.T @ centered + np.outer(delta, delta) * (seen * n / (seen + n))
        mean += delta * (n / (seen + n))
        seen += n
    rms = math.sqrt(energy / audio.size)
    correlation = None
    if channels == 2 and covariance[0, 0] > 0 and covariance[1, 1] > 0:
        correlation = float(np.clip(covariance[0, 1] /
                                   math.sqrt(covariance[0, 0] * covariance[1, 1]), -1, 1))
    return {"rms": rms, "rms_dbfs": _db(rms), "sample_peak": peak,
            "sample_peak_dbfs": _db(peak), "crest_db": _db(peak / rms) if rms else None,
            "stereo_correlation": correlation}


def _band_energy(audio, rate, np, signal):
    # Welch on (frames, channels), axis=0: never average stereo waveforms before
    # measuring power. Batches share the same global half-overlapped window grid.
    size = min(8192, len(audio))
    hop = max(1, size - size // 2)
    windows = 1 + (len(audio) - size) // hop
    density = np.zeros((size // 2 + 1, audio.shape[1]))
    for first in range(0, windows, 32):
        count = min(32, windows - first)
        block = audio[first * hop:(first + count - 1) * hop + size].astype(np.float64)
        frequencies, power = signal.welch(block, fs=rate, window="hann", nperseg=size,
                                          noverlap=size - hop, detrend=False,
                                          scaling="density", axis=0)
        density += power * count
    density = density.mean(axis=1) / windows
    powers = {}
    for name, (low, high) in BANDS.items():
        mask = (frequencies >= low) & (frequencies < high)
        if high == 20000:
            mask = (frequencies >= low) & (frequencies <= high)
        powers[name] = float(density[mask].sum()) * rate / size
    total = sum(powers.values())
    return {name: power / total if total > 0 else None for name, power in powers.items()}


def _rms_series(audio, rate, np, step_seconds=0.01):
    """Non-overlapping channel-power RMS bins; bounded working arrays."""
    hop = max(1, round(rate * step_seconds))
    count = (len(audio) + hop - 1) // hop
    envelope = np.zeros(count)
    complete = len(audio) // hop
    for first in range(0, complete, 256):
        last = min(first + 256, complete)
        block = audio[first * hop:last * hop].reshape(last - first, hop, audio.shape[1])
        envelope[first:last] = np.sqrt(np.einsum("ijk,ijk->i", block, block,
                                               dtype=np.float64) / (hop * audio.shape[1]))
    if len(audio) % hop:
        tail = audio[complete * hop:].astype(np.float64)
        envelope[-1] = math.sqrt(float(np.mean(tail * tail)))
    return np.arange(count) * hop / rate, envelope, hop / rate


def _timing(audio, rate, project, bars, track_id, np, signal):
    result = {"conditioned_on_score": project is not None, "available": False,
              "method": "RMS-rise onset matching against score; not independent tempo/key inference",
              "limitations": ["Attacks, tails, sustained notes and masking can shift or hide onsets.",
                              "Simultaneous score events count as one onset; pitch/key is not checked."]}
    if project is None:
        result["reason"] = "Supply a project for score-conditioned timing diagnostics."
        return result
    if project.config.get('schema_version', 1) >= 5:
        result['limitations'].append('Track inserts may reshape attacks or add delay taps; score '
                                     'events remain original note onsets, not echo predictions.')
    if project.config.get('schema_version', 1) >= 6:
        result['limitations'].append('Shared bus returns may add or reshape attacks; original '
                                     'note onsets do not attribute nonlinear return output.')
    bounds, origin = _score_span(project, bars)
    times, envelope, resolution = _rms_series(audio, rate, np)
    novelty = np.maximum(0, np.diff(envelope, prepend=0))
    strength = float(novelty.max())
    detected = []
    if strength > 1e-8:
        peaks, _ = signal.find_peaks(np.pad(novelty, (1, 1)), height=strength * 0.15,
                                     prominence=strength * 0.1,
                                     distance=max(1, round(0.04 / resolution)))
        detected = [float(times[i - 1]) for i in peaks if 1 <= i <= len(times)]
    expected_frames = set()
    for event in project.events():
        if track_id is not None and event.track != track_id:
            continue
        if hasattr(project, 'event_seconds'):
            onset = project.event_seconds(event)[0]
        elif project.config.get('schema_version', 1) < 15:
            onset = event.beat * 60 / project.config['tempo']
        else:
            raise BalagError('Variable-time score analysis requires performed event times.')
        frame = round((onset - origin) * rate)
        eligible = ((bounds[0] <= event.bar <= bounds[1]) if project.config.get('schema_version', 1) < 15
                    else event.attack_expected)
        if eligible and 0 <= frame < len(audio):
            expected_frames.add(frame)
    expected = sorted(frame / rate for frame in expected_frames)
    if project.config.get('schema_version',1) >= 21:
        # Priority returns can create an attack after the written note onset;
        # masked notes and held retunes do not create attacks at all.
        expected_frames = {round((attack.onset_seconds-origin)*rate)
            for name,plan in project.performed().items() if track_id is None or name == track_id
            for attack in plan.attacks if 0 <= round((attack.onset_seconds-origin)*rate) < len(audio)}
        expected = sorted(frame/rate for frame in expected_frames)
    physical_policies = {}
    if project.config.get('schema_version',1) >= 22:
        selected_plans = {n:p for n,p in project.performed().items() if track_id is None or n == track_id}
        if any(hasattr(p,'mechanical') for p in selected_plans.values()):
            from .source22 import expected_attacks
            expected_frames = set()
            for name,plan in selected_plans.items():
                if hasattr(plan,'mechanical'):
                    track = next(t for t in project.tracks if t['id'] == name)
                    patch = project.instruments[track['instrument']]
                    times = expected_attacks(plan.mechanical,project.config['sample_rate'],patch['quality']['oversample'])
                    kind = 'pluck' if patch['mechanical'].get('family') == 'string' else 'hammer'
                    physical_policies[name] = f'nonzero_physical_{kind}_force_on_delivery_blocks; existing_resonance_is_not_a_new_attack'
                else:
                    times = [a.onset_seconds for a in plan.attacks]
                    physical_policies[name] = 'allocated_voice_attacks; masked_notes_and_held_retunes_excluded'
                expected_frames.update(round((t-origin)*rate) for t in times if 0 <= round((t-origin)*rate) < len(audio))
            expected = sorted(frame/rate for frame in expected_frames)
    used, offsets = set(), []
    tolerance = 0.06
    for time in expected:
        candidates = [i for i in range(bisect_left(detected, time - tolerance),
                                       bisect_right(detected, time + tolerance)) if i not in used]
        if candidates:
            index = min(candidates, key=lambda i: abs(detected[i] - time))
            used.add(index)
            offsets.append((detected[index] - time) * 1000)
    result.update({"available": True, "track": track_id, "bars": bounds,
                   "audio_start_seconds": origin, "score_tempo_bpm": project.config["tempo"],
                   "expected_onsets": len(expected), "detected_onsets": len(detected),
                   "matched_onsets": len(offsets), "tolerance_ms": tolerance * 1000,
                   "resolution_ms": resolution * 1000,
                   "recall": len(offsets) / len(expected) if expected else None,
                   "precision": len(offsets) / len(detected) if detected else None,
                   "mean_absolute_error_ms": sum(abs(x) for x in offsets) / len(offsets)
                   if offsets else None,
                   "median_signed_error_ms": float(np.median(offsets)) if offsets else None})
    if project.config.get('schema_version', 1) >= 15:
        result['score_tempo_map'] = project.musical_time.resolved()
        result['expected_attack_policy'] = 'performed_attack_landmarks_only; held_retunes_are_not_attacks'
        if project.config.get('schema_version',1) >= 21:
            result['expected_attack_policy'] = 'actual_allocated_voice_attacks; masked notes and priority retunes excluded'
        if physical_policies:
            result['expected_attack_policy'] = 'explicit_per_track_force_or_voice_landmarks'
            result['expected_attack_policy_by_track'] = physical_policies
    return result


def _true_peak(path, audio, rate, sample_peak, np, signal):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        completed = run_audio([ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-threads", "1",
                               "-i", path, "-filter_threads", "1", "-af",
                               "ebur128=peak=true:framelog=verbose", "-f", "null", "-"])
        matches = re.findall(r"True peak:\s*Peak:\s*([-+\d.eE]+|[-+]?inf|nan)\s*dBFS",
                             completed.stderr, re.IGNORECASE)
        if not matches:
            raise BalagError("ffmpeg did not report ebur128 true peak; check its ebur128 support.")
        dbtp = _finite(float(matches[-1]))
        if sample_peak == 0:
            dbtp = None  # ffmpeg versions differ on their silence floor.
        return dbtp, {"method": "ffmpeg ebur128=peak=true", "estimated": False,
                      "resolution_db": 0.1}
    peak = sample_peak
    # scipy's default polyphase FIR extends 10 input samples on either side.
    # A 32-sample halo preserves it at block boundaries without a 4x full copy.
    for start in range(0, len(audio), 65536):
        end = min(start + 65536, len(audio))
        left, right = max(0, start - 32), min(len(audio), end + 32)
        block = signal.resample_poly(audio[left:right].astype(np.float64), 4, 1, axis=0)
        core = block[(start - left) * 4:(end - left) * 4]
        peak = max(peak, float(np.max(np.abs(core))))
    return _db(peak), {"method": "scipy.signal.resample_poly 4x estimate", "estimated": True,
                       "resolution_db": None,
                       "limitations": "FIR oversampling estimate, not a certified true-peak meter."}


def _analyze_file(path, project, bars, track_id=None):
    bounds, _ = _score_span(project, bars)
    np, sf, signal = _audio_modules()
    try:
        import pyloudnorm as pyln
    except ImportError as exc:
        raise BalagError("Integrated LUFS needs pyloudnorm; run uv sync.") from exc
    audio, rate, path = _read_audio(path, np, sf)
    levels = _levels(audio, np)
    dbtp, peak_method = _true_peak(path, audio, rate, levels["sample_peak"], np, signal)
    lufs, reason = None, None
    if len(audio) < math.ceil(rate * 0.4):
        reason = "Integrated LUFS requires at least one 400 ms gating block; audio was not padded."
    elif levels["sample_peak"] == 0:
        reason = "Silence has no finite integrated LUFS."
    else:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                lufs = _finite(float(pyln.Meter(rate).integrated_loudness(audio)))
        except (ValueError, OverflowError) as exc:
            raise BalagError(f"Cannot measure integrated LUFS: {exc}") from exc
        if lufs is None:
            reason = "No finite gated loudness (for example, below the absolute loudness gate)."
    result = {"schema_version": 1, "path": str(path), "sample_rate": rate,
              "channels": audio.shape[1], "frames": len(audio),
              "duration_seconds": len(audio) / rate, "bars": bounds,
              "integrated_lufs": lufs, "loudness_method": "pyloudnorm BS.1770 integrated, 400 ms",
              "loudness_unavailable_reason": reason, "true_peak_dbtp": dbtp,
              "true_peak": peak_method, **levels,
              "band_energy": _band_energy(audio, rate, np, signal),
              "band_energy_method": "Per-channel Welch power, channel mean; ratios normalized "
                                    "over 20 Hz..min(20 kHz, Nyquist); silence is null.",
              "nyquist_hz": rate / 2,
              "timing": _timing(audio, rate, project, bars, track_id, np, signal),
              "limitations": ["No independent tempo or key estimate.",
                              "Stereo correlation is undefined for mono or a constant channel."]}
    return result


@serial_audio_job
def analyze_file(path, *, project=None, bars=None):
    """Analyze a mono/stereo file; return strict-JSON-compatible flat metrics.

    Primary targets: integrated_lufs, true_peak_dbtp, crest_db,
    stereo_correlation. Band ratios live at band_energy.<band name>.
    bars is the inclusive score origin of already-cropped audio, not a crop.
    """
    return _analyze_file(path, project, bars)


def _manifest_paths(manifest):
    if not isinstance(manifest, dict) or not manifest.get("mix"):
        raise BalagError("Supply a render manifest object containing mix and stems paths.")
    stems = manifest.get("stems", {})
    if not isinstance(stems, dict) or len(stems) > 32:
        raise BalagError("Manifest stems must be an object with at most 32 track/path entries.")
    try:
        base = Path(manifest["manifest"]).resolve().parent if manifest.get("manifest") else Path.cwd()
        mix = (base / manifest["mix"]).resolve()
        paths = {}
        for track, path in stems.items():
            if not isinstance(track, str) or not track or not path:
                raise BalagError("Each manifest stem needs a nonempty track ID and audio path.")
            paths[track] = (base / path).resolve()
    except (TypeError, ValueError) as exc:
        raise BalagError("Manifest audio paths must be filesystem paths.") from exc
    return mix, paths


def _masking(stems):
    tracks = list(stems)
    matrix = []
    for a in tracks:
        row = []
        for b in tracks:
            left, right = stems[a]["band_energy"], stems[b]["band_energy"]
            row.append(sum(min(left[k], right[k]) for k in BANDS)
                       if all(left[k] is not None and right[k] is not None for k in BANDS)
                       else None)
        matrix.append(row)
    return {"method": "normalized_band_overlap_proxy", "track_ids": tracks, "matrix": matrix,
            "range": [0, 1], "limitations": "Sum of minimum normalized band ratios. "
            "Measures coarse spectral overlap, not audible masking; ignores level and time. "
            "Silent stems give null, not evidence of masking."}


def _bus_manifest_paths(manifest):
    """Separate namespace and tighter bound for shared-return audio."""
    buses = manifest.get('bus_stems', {})
    if not isinstance(buses, dict) or len(buses) > 8:
        raise BalagError('Manifest bus_stems must contain at most eight bus/path entries.')
    return _manifest_paths({**manifest, 'stems': buses})[1]


@serial_audio_job
def analyze_render(manifest, project=None):
    """Serial mix/stem analysis plus a clearly labelled spectral overlap proxy."""
    mix_path, paths = _manifest_paths(manifest)
    version = manifest.get('schema_version')
    if version in (2, 3, 4):
        expected_stage = 'post_master_gain_pre_effects'
        if version in (3, 4):
            from .track_effects import STEM_STAGE
            expected_stage = STEM_STAGE
        if (manifest.get('stem_stage') != expected_stage
                or manifest.get('stem_sum_target') != 'dry_mix' or not manifest.get('dry_mix')
                or type(manifest.get('stem_sum_to_mix_guaranteed')) is not bool):
            raise BalagError('Render manifest must declare dry_mix and pre-master-effect stem semantics.')
        if version in (3, 4) and (manifest.get('pre_master_mix') != manifest['dry_mix']
                             or manifest.get('stem_sum_to_pre_master_mix_guaranteed') is not True):
            raise BalagError('Insert/routing manifests must declare identical dry_mix/pre_master_mix aliases '
                             'and the stem sum guarantee.')
        if version == 4:
            from .routing import BUS_STEM_STAGE, STEM_SUM_MEMBERS
            if (manifest.get('bus_stem_stage') != BUS_STEM_STAGE
                    or manifest.get('stem_sum_members') != STEM_SUM_MEMBERS
                    or type(manifest.get('track_stems_alone_sum_to_pre_master_mix_guaranteed')) is not bool):
                raise BalagError('A v4 manifest must declare separate return stage and combined stem members.')
    bus_paths = _bus_manifest_paths(manifest) if version == 4 else {}
    bars = manifest.get("bars") if project is not None else None
    if project is not None:
        unknown = paths.keys() - {track["id"] for track in project.tracks}
        if unknown:
            raise BalagError(f"Manifest stems are absent from score: {sorted(unknown)}.")
        unknown_buses = bus_paths.keys() - {bus['id'] for bus in project.config.get('buses', [])}
        if unknown_buses:
            raise BalagError(f'Manifest returns are absent from score: {sorted(unknown_buses)}.')
        if manifest.get("project_hash") and manifest["project_hash"] != project.identity:
            raise BalagError("Render manifest belongs to a different score; use its matching project.")
    mix = _analyze_file(mix_path, project, bars)
    stems = {}
    for track, path in paths.items():
        metrics = _analyze_file(path, project, bars, track)
        if (metrics["sample_rate"], metrics["frames"]) != (mix["sample_rate"], mix["frames"]):
            raise BalagError(f"Stem {track} must match mix sample rate and frame count.")
        stems[track] = metrics
    bus_stems = {}
    for bus, path in bus_paths.items():
        # Shared/nonlinear return audio has no individual-track onset attribution.
        metrics = _analyze_file(path, None, None)
        if (metrics['sample_rate'], metrics['frames']) != (mix['sample_rate'], mix['frames']):
            raise BalagError(f'Return {bus} must match mix sample rate and frame count.')
        metrics['bars'] = manifest.get('bars')
        metrics['timing']['reason'] = 'Shared returns have no per-track score attribution.'
        metrics['timing']['limitations'].append('Shared return timing has no per-track score attribution.')
        bus_stems[bus] = metrics
    overlap = stems if version != 4 else {
        **{'track:' + key: value for key, value in stems.items()},
        **{'bus:' + key: value for key, value in bus_stems.items()}}
    result = {"schema_version": 1, "bars": manifest.get("bars"), "mix": mix, "stems": stems,
              "masking": _masking(overlap)}
    if version in (2, 3, 4):
        try:
            base = Path(manifest['manifest']).resolve().parent if manifest.get('manifest') else Path.cwd()
            dry_path = (base / manifest['dry_mix']).resolve()
        except (TypeError, ValueError) as exc:
            raise BalagError('Manifest dry_mix must be a filesystem path.') from exc
        dry = mix if dry_path == mix_path else _analyze_file(dry_path, project, bars)
        if (dry['sample_rate'], dry['frames']) != (mix['sample_rate'], mix['frames']):
            raise BalagError('Dry and processed mixes must have matching sample rates and frames.')
        result.update(schema_version=2, dry_mix=dry, stem_stage=manifest['stem_stage'],
                      stem_sum_target='dry_mix', stem_sum_to_mix_guaranteed=manifest['stem_sum_to_mix_guaranteed'],
                      master_effects=manifest.get('master_effects', []))
        if version in (3, 4):
            result.update(schema_version=3, pre_master_mix=dry,
                          track_effects=manifest.get('track_effects', {}),
                          stem_sum_to_pre_master_mix_guaranteed=True)
        result['masking']['limitations'] += (' Stems include track inserts and master gain and '
            'sum to the pre-master-effects dry_mix.' if version in (3, 4) else
            ' Stems are measured before master effects, not from the processed mix.')
        if version == 4:
            result.update(schema_version=4, bus_stems=bus_stems,
                          bus_stem_stage=manifest['bus_stem_stage'],
                          stem_sum_members=manifest['stem_sum_members'],
                          track_stems_alone_sum_to_pre_master_mix_guaranteed=
                          manifest['track_stems_alone_sum_to_pre_master_mix_guaranteed'],
                          routing=manifest.get('routing', {}))
            result['masking']['limitations'] += (' The combined direct-track and shared-return groups '
                'sum to dry_mix. Nonlinear return audio is not allocated back to source tracks.')
            if manifest.get('source_schema_version', 0) >= 8:
                result.update(source_schema_version=manifest['source_schema_version'],
                              master_controls=manifest.get('master_controls'),
                              continuous_parameters=manifest.get('continuous_parameters', {}),
                              control_timing=manifest.get('control_timing'),
                              effect_processors=manifest.get('effect_processors', {}))
    return result


def score_targets(metrics, targets):
    """Pure interval scoring, no numeric imports or I/O.

    Distance is max(lo-value, 0, value-hi)/(hi-lo). For a point interval use
    max(abs(lo), 1) as scale. Dotted paths traverse objects; literal flat keys
    take precedence. Missing/nonfinite values fail and make mean_distance null,
    so dropping an unavailable metric can never improve the aggregate score.
    """
    if not isinstance(metrics, dict) or not isinstance(targets, dict) or not targets:
        raise BalagError("Metrics and nonempty targets must be JSON objects.")
    fields, missing = {}, []
    for key, interval in targets.items():
        if not isinstance(key, str) or not key:
            raise BalagError("Target keys must be nonempty metric paths.")
        if (not isinstance(interval, (list, tuple)) or len(interval) != 2
                or any(_finite(x) is None for x in interval) or interval[0] > interval[1]):
            raise BalagError(f"Target {key} must be a finite inclusive [low, high] interval.")
        low, high = map(float, interval)
        value = metrics.get(key)
        if key not in metrics:
            value = metrics
            for part in key.split("."):
                value = value.get(part) if isinstance(value, dict) else None
        value = _finite(value)
        distance = None
        if value is None:
            missing.append(key)
        else:
            scale = high - low if high > low else max(abs(low), 1)
            excess = max(low - value, 0, value - high)
            if math.isfinite(scale) and math.isfinite(excess):
                distance = _finite(excess / scale)
            else:
                # Finite JSON endpoints can still overflow when subtracted.
                magnitude = max(abs(low), abs(high), abs(value), 1)
                width = high / magnitude - low / magnitude
                outside = max(low / magnitude - value / magnitude, 0,
                              value / magnitude - high / magnitude)
                distance = _finite(outside / width) if width > 0 else None
            if distance is None:
                missing.append(key)
        fields[key] = {"value": value, "target": [low, high], "passed": distance == 0,
                       "normalized_distance": distance}
    mean = None if missing else sum(x["normalized_distance"] / len(fields) for x in fields.values())
    return {"all_passed": all(x["passed"] for x in fields.values()), "complete": not missing,
            "mean_distance": mean, "fields": fields, "missing": missing}
