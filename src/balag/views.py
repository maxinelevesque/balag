"""Small tier-2 figures. No numeric or plotting imports until a guarded call."""
import math
from pathlib import Path

from .analysis import (BANDS, _audio_modules, _band_energy, _bus_manifest_paths, _manifest_paths,
                       _masking, _read_audio, _rms_series, _score_span)
from .errors import BalagError
from .runtime import serial_audio_job

KINDS = ("spectrogram", "cqt", "piano-roll", "energy", "masking", "vectorscope", "similarity", "diff")


def _note(midi):
    names = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
    return f"{names[midi % 12]}{midi // 12 - 1}"


def _bar_grid(ax, project, manifest, duration):
    if project is None:
        return
    bounds, origin = _score_span(project, manifest.get("bars") if manifest else None)
    ticks, labels = [], []
    stride = max(1, math.ceil((bounds[1] - bounds[0] + 1) / 16))
    for bar in range(bounds[0], bounds[1] + 2):
        time = project.seconds_at_bar(bar) - origin
        if 0 <= time <= duration:
            ax.axvline(time, color="gray", linewidth=0.5, alpha=0.5)
            if (bar - bounds[0]) % stride == 0:
                ticks.append(time)
                labels.append(str(bar))
    top = ax.secondary_xaxis("top")
    top.set_xticks(ticks, labels)
    top.set_xlabel("Score bar (file already cropped)")


def _stft_power(audio, rate, np, signal, maximum_frames=720):
    """Uniform, possibly sparse STFT grid; never allocate a full-song STFT."""
    if len(audio) < 8:
        raise BalagError("A spectral view needs at least eight audio frames.")
    size = min(4096, len(audio))
    hop = max(1, size // 4, math.ceil((len(audio) - size) / (maximum_frames - 1)))
    starts = list(range(0, len(audio) - size + 1, hop))
    window = signal.windows.hann(size, sym=False)
    power = np.zeros((size // 2 + 1, len(starts)))
    scale = rate * float(np.sum(window * window))
    for column, start in enumerate(starts):
        block = audio[start:start + size].astype(np.float64) * window[:, None]
        spectrum = np.fft.rfft(block, axis=0)
        density = (spectrum.real ** 2 + spectrum.imag ** 2).mean(axis=1) / scale
        density[1:-1 if size % 2 == 0 else None] *= 2
        power[:, column] = density
    return np.fft.rfftfreq(size, 1 / rate), (np.asarray(starts) + size / 2) / rate, power


def _spectrogram(figure, ax, audio, rate, np, signal):
    frequencies, times, power = _stft_power(audio, rate, np, signal)
    # Explicit edges also give short files with one STFT frame a visible cell.
    duration = len(audio) / rate
    time_edges = np.r_[0, (times[:-1] + times[1:]) / 2, duration]
    frequency_edges = np.r_[0, (frequencies[:-1] + frequencies[1:]) / 2, rate / 2]
    image = ax.pcolormesh(time_edges, frequency_edges, 10 * np.log10(np.maximum(power, 1e-12)),
                         shading="flat", cmap="magma", vmin=-100, vmax=-20, rasterized=True)
    ax.set_yscale("log")
    upper = min(20000, rate / 2)
    ax.set_ylim(20, upper)
    notes = [(440 * 2 ** ((m - 69) / 12), _note(m)) for m in range(24, 121, 12)]
    notes = [(f, label) for f, label in notes if 20 <= f <= upper]
    ax.set_yticks([f for f, _ in notes], [label for _, label in notes])
    ax.set_ylabel("Frequency (note labels)")
    ax.set_title("STFT spectrogram · Hann window · channel power mean · not CQT")
    figure.colorbar(image, ax=ax, label="Power/Hz, dB relative to 1")
    return "Hann-window STFT, at most 720 time frames; mean power across channels", [
        "Time frames are thinned for long files; brief events between frames can be missed.",
        "Fixed color range clips display values below -100 or above -20 dB/Hz."]


def _piano_roll(ax, audio, rate, project, manifest):
    if project is None:
        raise BalagError("piano-roll requires a project; audio alone is not a transcription.")
    from matplotlib.collections import PolyCollection
    bounds, origin = _score_span(project, manifest.get("bars") if manifest else None)
    duration = len(audio) / rate
    vertices, pitches = [], []
    for event in project.events():
        start, end = project.event_seconds(event)
        start, end = start - origin, end - origin
        if (project.config['schema_version'] < 15 and event.bar > bounds[1]) or end <= 0 or start >= duration:
            continue
        pitch = 69 + 12 * math.log2(event.frequency / 440)
        start, end = max(start, 0), min(end, duration)
        vertices.append([(start, pitch - 0.4), (end, pitch - 0.4),
                         (end, pitch + 0.4), (start, pitch + 0.4)])
        pitches.append(pitch)
        if len(vertices) > 20000:
            raise BalagError("Piano roll exceeds 20000 notes; render a shorter score range.")
    ax.add_collection(PolyCollection(vertices, facecolors="#3676bc", alpha=0.7, edgecolors="none"))
    low, high = (math.floor(min(pitches)) - 1, math.ceil(max(pitches)) + 1) if pitches else (36, 84)
    step = max(1, math.ceil((high - low) / 20))
    ticks = list(range(low, high + 1, step))
    ax.set_yticks(ticks, [_note(m) for m in ticks])
    ax.set_ylim(low, high)
    ax.set_ylabel("Score frequency as MIDI pitch")
    if project.config['schema_version'] >= 15:
        ax.set_title('Performed piano roll · source pitch targets and performed gate spans')
        return 'Performed source events on tempo-map bar axes; no audio pitch inference', [
            'Held landmarks share one voice; rectangles show target pitches, not measured glides.',
            'Envelope/insert tails are not represented by note-gate rectangles.']
    ax.set_title("Piano roll from score · slot lengths, not rendered envelope lengths")
    return "Declared score events and frequencies; no audio pitch inference", [
        "Percussion frequency is plotted as pitch; slot lengths are not audio gates.",
        "Tails from earlier score events may appear across the crop boundary."]


def _stem_data(manifest, expected_frames, rate, np, sf):
    if manifest is None:
        raise BalagError("This view requires a render manifest with stems; render with --stems.")
    _, paths = _manifest_paths(manifest)
    if (manifest.get('schema_version') == 4 or manifest.get('source_schema_version', 0) >= 15):
        paths = {**{'track:' + key: value for key, value in paths.items()},
                 **{'bus:' + key: value for key, value in _bus_manifest_paths(manifest).items()}}
    if not paths:
        raise BalagError("Manifest has no stems; render with --stems.")
    for track, path in paths.items():
        audio, stem_rate, _ = _read_audio(path, np, sf)
        if stem_rate != rate or len(audio) != expected_frames:
            raise BalagError(f"Stem {track} must match mix sample rate and frame count.")
        yield track, audio
        del audio


@serial_audio_job
def view(kind, audio_path, output_path, *, project=None, manifest=None, against=None):
    """Save an Agg figure and return JSON metadata, without using pyplot.

    Supported kinds: spectrogram, cqt, piano-roll, energy, masking, vectorscope,
    similarity, diff. Diff requires a second file via against.
    Manifest bars are inclusive score coordinates of already-cropped audio.
    """
    if kind not in KINDS:
        raise BalagError(f"Unsupported view {kind!r}; choose {', '.join(KINDS)}.")
    if project is not None and manifest and manifest.get('project_hash') != project.identity:
        raise BalagError('Render manifest belongs to a different score; use its matching project.')
    if kind == 'diff':
        if against is None:
            raise BalagError('view diff requires --against for the second audio file.')
        return difference_view(audio_path, against, output_path, project=project, manifest=manifest)
    try:
        output = Path(output_path).resolve()
    except (TypeError, ValueError) as exc:
        raise BalagError("View output must be a filesystem path.") from exc
    if output.suffix.lower() not in (".png", ".svg", ".pdf"):
        raise BalagError("Choose a .png, .svg or .pdf output path.")
    np, sf, signal = _audio_modules()  # RAM/thread guards before any heavy import
    try:
        import matplotlib
        matplotlib.use("Agg", force=True)
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError as exc:
        raise BalagError("Views need matplotlib; run uv sync.") from exc
    audio, rate, path = _read_audio(audio_path, np, sf)
    frames, duration = len(audio), len(audio) / rate
    bounds, _ = _score_span(project, manifest.get("bars") if manifest and project else None)
    figure = Figure(figsize=(11, 5), dpi=110)
    FigureCanvasAgg(figure)
    ax = figure.add_subplot(111)
    temporal = kind in ("spectrogram", "cqt", "piano-roll", "energy")
    limitations = []
    details = {}
    try:
        if kind == "spectrogram":
            method, limitations = _spectrogram(figure, ax, audio, rate, np, signal)
        elif kind == 'cqt':
            from .spectral import constant_q
            frequencies, times, power, metadata = constant_q(audio, rate)
            ratio = 2 ** (1 / metadata['bins_per_octave'])
            frequency_edges = np.r_[frequencies[0] / math.sqrt(ratio),
                                     np.sqrt(frequencies[:-1] * frequencies[1:]),
                                     frequencies[-1] * math.sqrt(ratio)]
            time_edges = np.r_[0, (times[:-1] + times[1:]) / 2, duration]
            image = ax.pcolormesh(time_edges, frequency_edges,
                                 10*np.log10(np.maximum(power, 1e-12)),
                                 shading='flat', cmap='magma', vmin=-100, vmax=0, rasterized=True)
            ax.set_yscale('log')
            ax.set_ylim(frequency_edges[0], frequency_edges[-1])
            notes = [(440*2**((m-69)/12), _note(m)) for m in range(24, 121, 12)]
            notes = [(f,label) for f,label in notes if frequencies[0] <= f <= frequency_edges[-1]]
            ax.set_yticks([f for f,_ in notes], [label for _,label in notes])
            ax.set(ylabel='Constant-Q note bins', title='Constant-Q transform · variable Hann kernels · channel power mean')
            figure.colorbar(image, ax=ax, label='Peak-sine amplitude², dBFS (not PSD)')
            method, limitations = metadata['method'], metadata['limitations']
            details['transform'] = metadata
        elif kind == "piano-roll":
            method, limitations = _piano_roll(ax, audio, rate, project, manifest)
        elif kind == "vectorscope":
            if audio.shape[1] != 2:
                raise BalagError("vectorscope needs stereo audio.")
            indices = np.linspace(0, frames - 1, min(30000, frames), dtype=int)
            points = audio[indices].astype(np.float64)
            mid = (points[:, 0] + points[:, 1]) / math.sqrt(2)
            side = (points[:, 0] - points[:, 1]) / math.sqrt(2)
            ax.scatter(side, mid, s=1, alpha=0.15, rasterized=True)
            bound = max(float(np.max(np.abs(points))) * math.sqrt(2), 1e-6)
            ax.set(xlim=(-bound, bound), ylim=(-bound, bound), xlabel="Side (L−R)/√2",
                   ylabel="Mid (L+R)/√2", title="Stereo vectorscope · at most 30000 sample points")
            ax.set_aspect("equal")
            method = "Deterministically sampled mid/side scatter"
            limitations = ["Subsampled display; use numeric peak/correlation metrics for decisions."]
        elif kind == "energy":
            del audio
            for track, stem in _stem_data(manifest, frames, rate, np, sf):
                times, envelope, _ = _rms_series(stem, rate, np, max(0.05, duration / 1000))
                ax.plot(times, 20 * np.log10(np.maximum(envelope, 1e-5)), label=track, linewidth=1)
                del stem
            ax.set(ylabel="Windowed RMS, dBFS (floor −100)", title="Per-stem RMS energy over time")
            ax.legend(loc="best", fontsize="small", ncols=2)
            method = "Channel-power RMS, at most approximately 1000 bins per stem; serial files"
        elif kind == "masking":
            del audio
            stems = {}
            for track, stem in _stem_data(manifest, frames, rate, np, sf):
                stems[track] = {"band_energy": _band_energy(stem, rate, np, signal)}
                del stem
            overlap = _masking(stems)
            tracks = overlap["track_ids"]
            matrix = np.ma.masked_invalid(np.array([
                [np.nan if value is None else value for value in row] for row in overlap["matrix"]]))
            color = matplotlib.colormaps["magma"].copy()
            color.set_bad("lightgray")
            image = ax.imshow(matrix, vmin=0, vmax=1, cmap=color)
            ax.set_xticks(range(len(tracks)), tracks, rotation=45, ha="right")
            ax.set_yticks(range(len(tracks)), tracks)
            ax.set_title("Normalized band overlap proxy · not measured audible masking")
            figure.colorbar(image, ax=ax, label="Spectral overlap (0..1); gray = undefined")
            method, limitations = overlap["method"], [overlap["limitations"]]
        else:  # similarity
            frequencies, _, power = _stft_power(audio, rate, np, signal, maximum_frames=360)
            features = np.stack([power[(frequencies >= low) & (frequencies < high)].sum(axis=0)
                                 for low, high in BANDS.values()])
            norm = np.linalg.norm(features, axis=0)
            normalized = np.divide(features, norm[None, :], out=np.zeros_like(features),
                                   where=norm[None, :] > 0)
            similarity = np.clip(normalized.T @ normalized, 0, 1)
            missing = (norm[:, None] == 0) | (norm[None, :] == 0)
            matrix = np.ma.masked_where(missing, similarity)
            image = ax.imshow(matrix, origin="lower", extent=(0, duration, 0, duration),
                              vmin=0, vmax=1, cmap="viridis", aspect="auto")
            ax.set(xlabel="Audio seconds", ylabel="Audio seconds",
                   title="Self-similarity · cosine of five-band STFT power profiles")
            figure.colorbar(image, ax=ax, label="Cosine similarity; blank = undefined")
            method = "Five-band spectral cosine similarity, at most 360 time frames"
            limitations = ["Coarse timbral proxy, not melody, key, rhythm or perceptual similarity.",
                            "Sparse STFT frames can miss brief events; silence is undefined."]
        if manifest and manifest.get('stem_stage') and kind in ('energy', 'masking'):
            ax.set_title(ax.get_title() + ' · before master effects')
            limitations.append('Direct track and shared-return stems together sum to '
                               'pre_master_mix/dry_mix before master effects; nonlinear returns '
                               'cannot be allocated back to source tracks.'
                               if (manifest.get('schema_version') == 4 or manifest.get('source_schema_version', 0) >= 15) else
                               'Stems include track inserts and master gain but precede master '
                               'effects; they sum to pre_master_mix/dry_mix.'
                               if manifest.get('schema_version') == 3 else
                               'Stems include master gain but precede master effects; they sum to dry_mix.')
        if temporal:
            ax.set_xlim(0, duration)
            ax.set_xlabel("Audio seconds")
            _bar_grid(ax, project, manifest, duration)
        figure.tight_layout()
        output.parent.mkdir(parents=True, exist_ok=True)
        figure.savefig(output, format=output.suffix.lower()[1:])
    except (OSError, RuntimeError, ValueError) as exc:
        raise BalagError(f"Cannot create {kind} view: {exc}") from exc
    finally:
        figure.clear()
    return {"kind": kind, "path": str(output), "format": output.suffix.lower()[1:],
            "audio_path": str(path), "sample_rate": rate, "frames": frames,
            "duration_seconds": duration, "bars": bounds, "method": method,
            "limitations": limitations, **details,
            **({'stem_stage': manifest['stem_stage']} if manifest and manifest.get('stem_stage') else {}),
            **({'bus_stem_stage': manifest['bus_stem_stage'],
                'stem_sum_members': manifest['stem_sum_members']}
               if manifest and (manifest.get('schema_version') == 4 or manifest.get('source_schema_version', 0) >= 15) else {})}


@serial_audio_job
def difference_view(before, after, output_path, *, project=None, manifest=None):
    """Three aligned spectral panels; delta is dB after-before on the common prefix."""
    output = Path(output_path).resolve()
    if output.suffix.lower() not in ('.png', '.svg', '.pdf'):
        raise BalagError('Choose a .png, .svg or .pdf diff image.')
    np, sf, signal = _audio_modules()
    left, rate, left_path = _read_audio(before, np, sf)
    right, other_rate, right_path = _read_audio(after, np, sf)
    if rate != other_rate:
        raise BalagError('Spectral image diff requires equal sample rates; resample first or use numeric diff.')
    frames = min(len(left), len(right))
    duration = frames / rate
    frequencies, times, a = _stft_power(left[:frames], rate, np, signal)
    _, _, b = _stft_power(right[:frames], rate, np, signal)
    del left, right
    import matplotlib
    matplotlib.use('Agg', force=True)
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    figure = Figure(figsize=(11, 9), dpi=110)
    FigureCanvasAgg(figure)
    axes = figure.subplots(3, 1, sharex=True, sharey=True)
    time_edges = np.r_[0, (times[:-1]+times[1:])/2, duration]
    frequency_edges = np.r_[0, (frequencies[:-1]+frequencies[1:])/2, rate/2]
    a_db, b_db = (10*np.log10(np.maximum(power, 1e-12)) for power in (a,b))
    try:
        for ax, values, title, cmap, low, high in zip(
            axes, (a_db,b_db,b_db-a_db), ('Before','After','After − before · spectral dB difference'),
            ('magma','magma','RdBu_r'), (-100,-100,-18), (-20,-20,18)):
            image = ax.pcolormesh(time_edges,frequency_edges,values,shading='flat',cmap=cmap,
                                 vmin=low,vmax=high,rasterized=True)
            ax.set_yscale('log')
            ax.set_ylim(20, min(20000,rate/2))
            ax.set(ylabel='Hz', title=title, xlim=(0,duration))
            if project is not None:
                _bar_grid(ax,project,manifest,duration)
            figure.colorbar(image,ax=ax,label='dB/Hz' if title in ('Before','After') else 'dB change')
        axes[-1].set_xlabel('Audio seconds (aligned from start)')
        figure.tight_layout()
        output.parent.mkdir(parents=True,exist_ok=True)
        figure.savefig(output,format=output.suffix.lower()[1:])
    finally:
        figure.clear()
    return {'kind':'diff','path':str(output),'before':str(left_path),'after':str(right_path),
            'sample_rate':rate, 'common_frames':frames, 'duration_seconds':duration,
            'method':'Aligned Hann STFT channel-mean PSD; spectral dB after minus before',
            'limitations':['Only the common time prefix is displayed; numeric reports analyze complete files.',
                           'No time warp or loudness matching; alignment/gain edits affect this difference.',
                           'Display is not a perceptual quality score.']}
