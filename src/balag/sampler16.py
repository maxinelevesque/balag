"""Source16 multisample contracts, owned asset binding and performed selection.

No numerical/audio library is imported here. Engine buffer/voice implementation
is in backends/sample16.py. Actual128verifies the raw primitive gate; complete
public-source production/musical acceptance is still separate.
"""
import copy
import math
from pathlib import Path
import struct

from . import sample_map
from .bounded_io import read_json
from .errors import BalagError
from .project import digest

ENABLED = True
MAX_ASSETS = 64
MAX_BYTES = 32 * 1024 * 1024
MAX_DECODED = 128 * 1024 * 1024
MAX_SIMULTANEOUS = 512


def enabled():
    return ENABLED


def document(name):
    from .schemas import document as legacy, _number
    if name not in ('project-v16', 'arrangement-v16', 'instrument-v16'):
        raise BalagError('Unknown source16 document.')
    result = legacy(name.replace('-v16', '-v15'))
    if name == 'project-v16':
        result['properties']['schema_version']['const'] = 16
    if name == 'instrument-v16':
        control = {'oneOf': [_number(0, 1), {'type': 'string', 'pattern': r'^\$param:[a-z][a-z0-9_-]{0,47}$'}]}
        mapping = sample_map.schema()
        mapping.pop('$schema')
        mapping.pop('$id')
        pure = copy.deepcopy(result['oneOf'][0])
        for key in ('nodes', 'output'):
            pure['properties'].pop(key)
        pure['properties'].update(multisample=mapping, sample_gain=control)
        pure['required'] = ['id', 'envelope', 'multisample']
        hybrids = []
        for body in result['oneOf']:
            if 'sample' in body['required'] or 'granular' in body['required']:
                continue
            hybrid = copy.deepcopy(body)
            hybrid['properties'].update(multisample=mapping, sample_gain=control, hybrid_gain=control)
            hybrid['required'] += ['multisample', 'hybrid_gain']
            hybrids.append(hybrid)
        result['oneOf'] += [pure, *hybrids]
    result.update({'$id': 'urn:balag:schema:' + name.replace('-v16', ':16'),
                   'title': 'balag ' + name.replace('-v16', ' v16')})
    return result


def validate_instrument(patch, label, *, _used_parameters=()):
    from .schemas import _instrument_schema_error
    from .expression9 import gated, amplitude_envelope
    from .instrument_controls import validate_controls
    from .waveforms12 import validate_instrument as waveform
    from .granular13 import validate_instrument as granular
    error = _instrument_schema_error(patch, document, 'instrument-v16')
    if error:
        raise BalagError('Source16 instrument: ' + error.message[:500])
    if 'multisample' not in patch:
        return granular(patch, label, _used_parameters=_used_parameters)
    sample_map.validate(patch['multisample'])
    if len(sample_map.sample_ids(patch['multisample'])) > MAX_ASSETS:
        raise BalagError('Runtime sample maps support at most64distinct body/release assets.')
    if amplitude_envelope(patch) is None or not gated(patch):
        raise BalagError('Multisample voices require a note-gated amplitude envelope.')
    if patch.get('excitation', {}).get('kind') == 'sample':
        raise BalagError('Sampler hybrids use impulse/noise excitations; put a separately sampled excitation on another track.')
    base = copy.deepcopy(patch)
    for key in ('multisample', 'sample_gain', 'hybrid_gain'):
        base.pop(key, None)
    if not any(key in base for key in ('nodes', 'operators', 'excitation', 'spectrum')):
        # The same validation-only surrogate used by the granular family checks
        # common envelopes/expression/processors; it never enters rendering.
        base['spectrum'] = {'kind': 'additive', 'partials': [{'ratio': 1, 'level': 1}]}
    used, reference = validate_controls(base, label, set(_used_parameters))
    for key in ('sample_gain', 'hybrid_gain'):
        if key in patch:
            reference(patch[key], 'dimensionless', 0, 1, key)
    waveform(base, label, _used_parameters=used)


def wave_geometry(path):
    """Bounded RIFF PCM16/24/32 or float32 headers; no decode or DSP import."""
    path = Path(path)
    size = path.stat().st_size
    if not 44 <= size <= MAX_BYTES:
        raise BalagError('Sampler WAV exceeds32MiB or is too short.')
    with path.open('rb') as stream:
        head = stream.read(12)
        if head[:4] != b'RIFF' or head[8:] != b'WAVE' or struct.unpack('<I', head[4:8])[0] + 8 != size:
            raise BalagError('Sampler requires a bounded RIFF/WAVE file; convert promoted owned material first.')
        fmt, data_bytes, data_offset = None, None, None
        for _ in range(128):
            header = stream.read(8)
            if not header:
                break
            if len(header) != 8:
                raise BalagError('Truncated sampler WAV chunk.')
            kind, length = struct.unpack('<4sI', header)
            if stream.tell() + length + (length & 1) > size:
                raise BalagError('Sampler WAV chunk exceeds file geometry.')
            if kind == b'fmt ':
                if fmt is not None or not 16 <= length <= 64:
                    raise BalagError('Sampler WAV has an invalid format chunk.')
                raw = stream.read(length)
                codec, channels, rate, byte_rate, align, bits = struct.unpack('<HHIIHH', raw[:16])
                if codec == 65534:
                    if length < 40 or raw[26:40] != bytes.fromhex('000000001000800000aa00389b71'):
                        raise BalagError('Unsupported extensible sampler WAV format.')
                    codec = struct.unpack('<H', raw[24:26])[0]
                if (channels not in (1, 2) or not 8000 <= rate <= 192000
                        or codec not in (1, 3) or bits not in ((16, 24, 32) if codec == 1 else (32,))
                        or align != channels * (bits // 8) or byte_rate != rate * align):
                    raise BalagError('Sampler requires mono/stereo8..192kHz PCM16/24/32 or float32 WAV.')
                fmt = (channels, rate, align, codec)
                stream.seek(length & 1, 1)
            else:
                if kind == b'data':
                    if data_bytes is not None:
                        raise BalagError('Sampler WAV has multiple data chunks.')
                    data_bytes = length
                    data_offset = stream.tell()
                stream.seek(length + (length & 1), 1)
        else:
            raise BalagError('Sampler WAV exceeds128header chunks.')
    if fmt is None or data_bytes is None or data_bytes % fmt[2]:
        raise BalagError('Sampler WAV lacks consistent format/data geometry.')
    if fmt[3] == 3:
        with path.open('rb') as stream:
            stream.seek(data_offset)
            remaining = data_bytes
            while remaining:
                block = stream.read(min(remaining, 262144))
                if not block or len(block) % 4:
                    raise BalagError('Floating sampler PCM is truncated.')
                if any(not math.isfinite(value) for (value,) in struct.iter_unpack('<f', block)):
                    raise BalagError('Floating sampler PCM contains NaN or infinity.')
                remaining -= len(block)
    return {'frames': data_bytes // fmt[2], 'sample_rate': fmt[1], 'channels': fmt[0]}


def bind_assets(project, patch):
    from .assets import load_asset
    from .job_assets import POLICY
    ids = sample_map.sample_ids(patch['multisample'])
    if len(ids) > MAX_ASSETS:
        raise BalagError('Sampler exceeds64distinct owned assets.')
    read_json(project.root / '.balag-cache/manifest.json', 256 * 1024)
    result, geometry = {}, {}
    for name in ids:
        record = load_asset(project.root, name)
        if record['kind'] != 'sample':
            raise BalagError('Sampler consumes only promoted owned samples; candidates/references are excluded.')
        path = project.root / record['path']
        geometry[name] = wave_geometry(path)
        provenance = record['provenance']
        portable = provenance.get('kind') == POLICY
        result[name] = {'sha256': record['sha256'], 'geometry': geometry[name],
            'original_record_sha256': provenance['original_record_sha256'] if portable else digest(record),
            'provenance_sha256': provenance['provenance_sha256'] if portable else digest(provenance),
            'processing_chain_sha256': provenance['processing_chain_sha256'] if portable else digest(record['processing_chain'])}
    sample_map.validate_geometry(patch['multisample'], geometry)
    if sum(row['frames'] * 2 * 4 for row in geometry.values()) > MAX_DECODED:
        raise BalagError('Stereo engine adaptation of this sample pool exceeds128MiB.')
    return result


def _selection(project, track, performance=None):
    patch = project.instruments[track['instrument']]
    if 'multisample' not in patch:
        raise BalagError('Selected track is not a multisample instrument.')
    performance = project.performed()[track['id']] if performance is None else performance
    if performance.source_id != project.identity or performance.track_id != track['id']:
        raise BalagError('Sampler performance plan is stale or belongs to another source.')
    notes = {note.id: note for note in performance.notes}
    attacks = [{'id': a.id, 'onset_q': [notes[a.id].score_at.numerator, notes[a.id].score_at.denominator],
        'midi': a.midi if a.midi is not None else 69 + 12 * math.log2(a.frequency / 440), 'touch': a.touch}
        for a in performance.attacks]
    selected = sample_map.select(patch['multisample'], attacks, track_id=track['id'])
    return selected, performance


def source_summary(project, track, performance=None):
    """Pure score facts; compiling ordinary text never needs a sample cache."""
    selected, _ = _selection(project, track, performance)
    return {'contract': 'source-sample-instrument-v1', 'map_id': selected['map_id'],
        'written_selection_id': digest(selected), 'attacks': len(selected['attacks']),
        'asset_ids': sample_map.sample_ids(project.instruments[track['instrument']]['multisample']),
        'asset_binding': 'deferred_until_owned_asset_resolution',
        'scope': 'Nominal source selection only; no file, geometry, playback or hearing verification.'}


def resolve_track(project, track, performance=None, *, assets=None):
    patch = project.instruments[track['instrument']]
    selected, performance = _selection(project, track, performance)
    assets = bind_assets(project, patch) if assets is None else assets
    by_id = {a.id: a for a in performance.attacks}
    windows = []
    for row in selected['attacks']:
        attack = by_id[row['attack_id']]
        final_frequency = 440 * 2 ** ((attack.pitch_segments[-1].target_midi - 69) / 12) if attack.pitch_segments else attack.frequency
        row.update(note_ids=list(attack.note_ids), onset_seconds=attack.onset_seconds,
            gate_off_seconds=attack.end_seconds, release_frequency_hz=final_frequency)
        from .expression9 import amplitude_envelope, release_seconds
        envelope = amplitude_envelope(patch)
        last_parameters = attack.updates[-1].parameters if attack.updates else attack.parameters
        release = (release_seconds(envelope) if envelope.get('type') == 'segments' else
            last_parameters[envelope['release'].removeprefix('$param:')] if isinstance(envelope['release'], str) else envelope['release'])
        row['body_envelope_end_seconds'] = min(project.duration_seconds, attack.end_seconds + release)
        windows.append((attack.onset_seconds, 1))
        windows.append((row['body_envelope_end_seconds'], -1))
        if 'release_sample' in row:
            bound = assets[row['release_sample']]['geometry']
            root = 440 * 2 ** ((row['root_midi'] - 69) / 12)
            duration = bound['frames'] / bound['sample_rate'] * root / final_frequency
            row['release_sample_end_seconds'] = min(project.duration_seconds, attack.end_seconds + duration)
            if attack.end_seconds < project.duration_seconds:
                windows.extend(((attack.end_seconds, 1), (row['release_sample_end_seconds'], -1)))
    active = maximum = 0
    for _, change in sorted(windows):
        active += change
        maximum = max(maximum, active)
    if maximum > MAX_SIMULTANEOUS:
        raise BalagError('Sampler exceeds512simultaneous body/release voices in this track.')
    result = {'contract': 'performed-sample-instrument-v1', 'source_id': project.identity,
        'track_id': track['id'], 'map_id': selected['map_id'], 'assets': assets,
        'attacks': selected['attacks'], 'maximum_simultaneous_voices': maximum,
        'body_gain': patch.get('sample_gain', 1), 'hybrid_gain': patch.get('hybrid_gain'),
        'release_policy': 'Separate full one-shot at exact nominal gate-off; captures last nominal pitch/amplitude and zone release gain; no timbre modulation or voice processors, post-track chains apply.',
        'channels': 'Engine reads mono twice and applies-3.0103dB/channel; stereo is unchanged before Balance2.',
        'loop': 'Source frames; linear last/start crossfade; wrap to start+crossfade, repeat period end-start-crossfade.',
        'limits': {'assets': MAX_ASSETS, 'stereo_decoded_bytes': MAX_DECODED, 'simultaneous_voices': MAX_SIMULTANEOUS},
        'scope': 'Verified owned asset bytes/lineage and source performance plan; does not establish playback or hearing.'}
    # Full provenance remains source-bound, while unchanged tracks can retain
    # their exact raw key after unrelated source/mix edits.
    result['execution_id'] = digest({k: v for k, v in result.items() if k != 'source_id'})
    result['selection_id'] = digest(result)
    return result


def inspect(project, track_id, *, bars=None, detail='summary', max_bytes=12000):
    from .analysis import _score_span
    from .jobs import _json
    if detail not in ('summary', 'attacks') or type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Sampler inspection needs summary/attacks detail and1024..131072byte budget.')
    track = next((t for t in project.tracks if t['id'] == track_id), None)
    if track is None:
        raise BalagError('Unknown sampler track.')
    bounds, _ = _score_span(project, bars)
    first, last = project.seconds_at_bar(bounds[0]), project.seconds_at_bar(bounds[1] + 1)
    full = resolve_track(project, track)
    selected = [a for a in full['attacks'] if a['onset_seconds'] < last
        and max(a['body_envelope_end_seconds'], a.get('release_sample_end_seconds', 0)) > first]
    assets = {a[key] for a in selected for key in ('sample', 'release_sample') if key in a}
    counts = {}
    for attack in selected:
        counts[attack['zone']] = counts.get(attack['zone'], 0) + 1
    patch = project.instruments[track['instrument']]
    result = {'contract': 'sample-instrument-inspection-v1', 'source_id': project.identity,
        'track_id': track_id, 'selection_id': full['selection_id'], 'bars': bounds,
        'source_seconds': [first, last], 'detail': detail,
        'full_track_attack_count': len(full['attacks']), 'selected_attack_count': len(selected),
        'selected_zone_counts': counts, 'full_asset_count': len(full['assets']),
        'selected_assets': {key: full['assets'][key] for key in sorted(assets)},
        'controls': {'sample_gain': patch.get('sample_gain', 1), 'hybrid_gain': patch.get('hybrid_gain'),
            'parameters': patch.get('parameters', {}), 'macros': patch.get('macros', {})},
        'release_policy': full['release_policy'], 'channels': full['channels'], 'loop': full['loop'],
        'scope': 'Full-track choices resolved before selecting the requested window; asset/source facts and tail bounds, not measured audio or hearing.'}
    if detail == 'attacks':
        result['attacks'] = selected
    if len(_json(result)) > max_bytes:
        raise BalagError('Sampler inspection exceeds max-bytes; use a smaller bar window, summary detail or a larger budget.')
    return result
