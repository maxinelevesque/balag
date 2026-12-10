"""Canonical, stage-bound ensemble reports. Import/inspection never loads DSP."""
import copy
import importlib.metadata
import math
import os
from pathlib import Path
import shutil
import stat
import tempfile
import warnings

from . import ensemble, jobs
from .authoring import _directory, _publish_new, _relative
from .bounded_io import read_json
from .errors import BalagError
from .project import digest

MAX_METADATA = 2 * 1024 * 1024
MAX_FILES = 32
MAX_BYTES = 128 * 1024 * 1024


def _bounded(value, maximum):
    if type(maximum) is not int or not 1024 <= maximum <= ensemble.MAX_INPUT:
        raise BalagError('Ensemble max-bytes must be1024..131072.')
    if len(jobs._json(value)) > maximum:
        raise BalagError('Ensemble report exceeds max-bytes; select a window/channel or request a larger budget.')
    return value


def _runtime():
    root = Path(__file__).parent
    return {'contract': 'ensemble-measurements-v1',
        'implementation': {name: digest((root / name).read_text()) for name in
            ('ensemble.py', 'ensemble_audio.py', 'ensemble_report.py', 'analysis.py', 'runtime.py')},
        'libraries': {name: importlib.metadata.version(name) for name in
            ('numpy', 'scipy', 'soundfile', 'pyloudnorm', 'matplotlib')}}


def _loudness(audio, rate, summary):
    import pyloudnorm as pyln
    reason, value = None, None
    if len(audio) < math.ceil(rate * .4):
        reason = 'Shorter than one400ms gating block; no padding.'
    elif summary['mean_square'] == 0:
        reason = 'Silence has no finite integrated loudness.'
    else:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            measured = float(pyln.Meter(rate).integrated_loudness(audio))
        if math.isfinite(measured):
            value = measured
        else:
            reason = 'No finite gated loudness, including below the absolute gate.'
    return {'integrated_lufs': value, 'loudness_unavailable_reason': reason,
        'method': 'pyloudnorm BS.1770 integrated400ms; measured window, not entire piece'}


def _figures(folder, plan, window, data, pairs):
    # All arrays are already bounded; no librosa or additional FFT allocations.
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    refs = list(plan['channels'])
    origin = window['source_seconds'][0]
    fig, axes = plt.subplots(3, 1, figsize=(12, 9), constrained_layout=True)
    try:
        for ref in refs:
            row = data[ref]
            db = 20 * np.log10(np.maximum(row['rms_values'], 1e-5))
            axes[0].plot(origin + row['rms_times'], db, label=ref, lw=.8,
                         alpha=.5 if ref == 'mix' else .9)
        axes[0].set(ylim=(-100, 6), ylabel='20ms RMS dBFS', title=window['id'] + ': canonical channel levels')
        axes[0].legend(ncol=3, fontsize=8)
        for index, ref in enumerate(refs):
            activity = window['source_activity'][ref]
            if activity['status'] == 'available' and activity['nominal_midi_min'] is not None:
                axes[1].plot([activity['nominal_midi_min'], activity['nominal_midi_max']],
                             [index, index], 'o-', lw=3)
        axes[1].set(yticks=range(len(refs)), yticklabels=refs, xlabel='Nominal source MIDI targets',
                    title='Source register range; unpitched/mix/returns have no inferred register')
        for index, ref in enumerate(refs):
            values = data[ref]['power'].sum(axis=0)
            db = 10 * np.log10(np.maximum(values, 1e-10))
            axes[2].plot(origin + data[ref]['times'], db, lw=.7, label=ref)
        axes[2].set(ylim=(-100, 6), xlabel='Absolute source seconds', ylabel='20Hz..20kHz band power dBFS',
                    title='Simultaneous absolute spectral power; shared returns are collective')
        fig.savefig(folder / (window['id'] + '-activity.png'), dpi=110)
    finally:
        plt.close(fig)
    independent = [ref for ref in refs if ref != 'mix']
    fig, ax = plt.subplots(figsize=(8, 6), constrained_layout=True)
    try:
        matrix = np.full((len(independent), len(independent)), np.nan)
        for row in pairs:
            a, b = (independent.index(ref) for ref in row['channels'])
            value = row['shared_power_dbfs']
            if value is not None:
                matrix[a, b] = matrix[b, a] = value
        if independent:
            shown = ax.imshow(np.ma.masked_invalid(matrix), vmin=-100, vmax=0, cmap='magma')
            fig.colorbar(shown, ax=ax, label='Shared simultaneous power dBFS')
            ax.set(xticks=range(len(independent)), yticks=range(len(independent)),
                   xticklabels=independent, yticklabels=independent)
            plt.setp(ax.get_xticklabels(), rotation=35, ha='right')
        ax.set_title(window['id'] + ': pairwise energy proxy; not perceptual masking')
        fig.savefig(folder / (window['id'] + '-competition.png'), dpi=110)
    finally:
        plt.close(fig)


def build(directory, spec, output):
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise BalagError('Ensemble measurements are worker-only; plan/inspect require no DSP.')
    from .runtime import audio_job
    from .analysis import _audio_modules
    from .ensemble_audio import features, overlap
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    with jobs._locked(directory) as root, audio_job():
        if output == root or output.is_relative_to(root):
            raise BalagError('Ensemble output must be outside the immutable canonical job.')
        planned = ensemble._plan(root, spec)
        _, sf, _ = _audio_modules()
        runtime = _runtime()
        if output.exists() or output.is_symlink():
            result = inspect(output, max_bytes=131072)
            record = read_json(output / 'ensemble.json', MAX_METADATA)
            if record['plan'] != planned or record['runtime'] != runtime:
                raise BalagError('Ensemble output belongs to another source/spec/runtime; choose a new path.')
            return result | {'cached': True}
        request = jobs._request(root)
        rendered = jobs._stage(root, 'render', request, None)
        source_folder = root / 'objects' / rendered['object']
        stage = Path(tempfile.mkdtemp(prefix='.balag-ensemble-', dir=output.parent))
        try:
            public = stage / 'public'
            public.mkdir()
            summaries = []
            for window in planned['windows']:
                data, channels = {}, {}
                first, last = window['canonical_file_frames']
                for ref, bound in planned['channels'].items():
                    with sf.SoundFile(source_folder / bound['file']) as handle:
                        handle.seek(first)
                        audio = handle.read(last - first, dtype='float32', always_2d=True)
                        rate = handle.samplerate
                    if len(audio) != last - first:
                        raise BalagError('Canonical channel changed during ensemble measurement.')
                    measured = features(audio, rate)
                    summary = measured['summary'] | _loudness(audio, rate, measured['summary'])
                    channels[ref] = {'stage': bound['stage'], 'file_sha256': bound['sha256'],
                        'measurements': summary, 'source_activity': window['source_activity'][ref]}
                    data[ref] = measured
                    del audio
                pairs = [{'channels': [a, b], **overlap(data[a], data[b])} for a, b in planned['pairs']]
                direct = [ref for ref in channels if ref.startswith('track:')]
                total = sum(channels[ref]['measurements']['mean_square'] for ref in direct)
                for ref in direct:
                    channels[ref]['direct_stem_energy_share_proxy'] = (
                        channels[ref]['measurements']['mean_square'] / total if total > 1e-10 else None)
                row = {'id': window['id'], 'bars': window['bars'],
                    'canonical_file_frames': window['canonical_file_frames'], 'source_seconds': window['source_seconds'],
                    'channels': channels, 'pairs': pairs,
                    'figures': [window['id'] + '-activity.png', window['id'] + '-competition.png']}
                _figures(public, planned, window, data, pairs)
                (public / (window['id'] + '.json')).write_bytes(jobs._json(row))
                summaries.append({'id': window['id'], 'bars': window['bars'], 'report': window['id'] + '.json',
                    'figures': row['figures'], 'channels': len(channels), 'pairs': len(pairs)})
                del data
            if ensemble._plan(root, spec) != planned:
                raise BalagError('Canonical evidence changed during measurement; no report published.')
            index = {'contract': 'ensemble-public-index-v1', 'id': spec['id'], 'plan_id': planned['plan_id'],
                'roles': planned['roles'], 'windows': summaries,
                'limitations': ['No hearing, perceptual masking or artistic-quality claim.',
                    'Direct-stem energy shares are level proxies, not audibility or additive mix allocations.',
                    'Mix is excluded from pairs; shared/nonlinear returns cannot be uniquely allocated to sources.',
                    'Source register/gates exclude envelope tails and do not estimate spectral pitch.',
                    'Window LUFS gating differs from whole-piece loudness; absolute spectral energy remains level-aware.']}
            (public / 'index.json').write_bytes(jobs._json(index))
            inventory = {path.relative_to(stage).as_posix(): jobs._hash_file(path) for path in sorted(public.iterdir())}
            if len(inventory) > MAX_FILES or sum(v['bytes'] for v in inventory.values()) > MAX_BYTES:
                raise BalagError('Ensemble report exceeds32files/128MiB.')
            record = {'contract': 'ensemble-report-v1', 'spec': copy.deepcopy(spec), 'plan': planned,
                'runtime': runtime, 'files': inventory, 'synthesis_executed': False}
            record['report_id'] = digest(record)
            encoded = jobs._json(record)
            if len(encoded) > MAX_METADATA:
                raise BalagError('Ensemble report metadata exceeds2MiB.')
            (stage / 'ensemble.json').write_bytes(encoded)
            _publish_new(stage, output)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    return inspect(output, max_bytes=131072) | {'cached': False}


def inspect(directory, *, window=None, channel=None, max_bytes=12000):
    root = _directory(directory)
    record = read_json(root / 'ensemble.json', MAX_METADATA)
    keys = {'contract', 'spec', 'plan', 'runtime', 'files', 'synthesis_executed', 'report_id'}
    if (not isinstance(record, dict) or set(record) != keys or record['contract'] != 'ensemble-report-v1'
            or record['synthesis_executed'] is not False
            or record['report_id'] != digest({k: v for k, v in record.items() if k != 'report_id'})):
        raise BalagError('Corrupt or unknown ensemble report.')
    ensemble.validate(record['spec'])
    files = record['files']
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES or 'public/index.json' not in files:
        raise BalagError('Invalid ensemble report inventory.')
    observed = set()
    for count, path in enumerate(root.rglob('*'), 1):
        if count > MAX_FILES * 4:
            raise BalagError('Unexpected ensemble report tree expansion.')
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError('Ensemble report artifacts must be regular unlinked files.')
        observed.add(path.relative_to(root).as_posix())
    if observed != set(files) | {'ensemble.json'}:
        raise BalagError('Missing or unknown ensemble report artifacts.')
    total = 0
    for name, expected in files.items():
        parts = _relative(name).parts
        if len(parts) != 2 or parts[0] != 'public' or not isinstance(expected, dict):
            raise BalagError('Ensemble report inventory requires flat public artifacts.')
        _directory((root / name).parent)
        actual = jobs._hash_file(root / name)
        if actual != expected:
            raise BalagError('Ensemble report artifact differs from its recorded bytes.')
        total += actual['bytes']
        if total > MAX_BYTES:
            raise BalagError('Ensemble report inventory exceeds128MiB.')
    index = read_json(root / 'public/index.json', MAX_METADATA)
    if (index.get('contract') != 'ensemble-public-index-v1' or index.get('id') != record['spec']['id']
            or index.get('plan_id') != record['plan'].get('plan_id')):
        raise BalagError('Ensemble public index differs from its bound plan.')
    if channel is not None and window is None:
        raise BalagError('Select a window before a voice/channel.')
    if window is not None:
        matches = [row for row in index['windows'] if row['id'] == window]
        if len(matches) != 1:
            raise BalagError('Unknown ensemble window.')
        name = 'public/' + matches[0]['report']
        if name not in files:
            raise BalagError('Selected report is not in the authenticated inventory.')
        result = read_json(root / name, MAX_METADATA)
        if channel is not None:
            if channel not in result['channels']:
                raise BalagError('Unknown ensemble channel.')
            result = {'id': window, 'channel': channel, **result['channels'][channel]}
    else:
        result = index
    return _bounded({'contract': 'ensemble-inspection-v1', 'report_id': record['report_id'],
        'binding': record['plan']['binding'], 'runtime': record['runtime'], 'files': len(files),
        'bytes': total, 'result': result}, max_bytes)
