"""Closed version2 field motion exports; bounded inspection without DSP."""

import json
import math
import re

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field import ENCODING
from .spatial_field_math import decoder
from .spatial_field_export import WAVS, FILES as STATIC_FILES
from .spatial_field_stream import normalize, work_plan, control_sample, _clock, MAX_BYTES
from .spatial_production_scene import control_intervals
from .spatial_field_stream_media import context_info, kernel_info
from .spatial_field_wave import inspect as wave_info
from .spatial_media import mp3_info

FILES = STATIC_FILES | {'speaker-context.bin', 'kernels.f32'}
MAX_METADATA = 16 * 1024**2


def files_for(value):
    from .spatial_field_room import TAIL_FILE
    return FILES | ({TAIL_FILE} if value.get('scene',{}).get('schema_version') == 4 else set())


def read_export(directory):
    try:
        return _read(directory)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError('Invalid field stream export shape or numerical binding.') from error


def _read(directory):
    root = _directory(directory)
    record = read_json(root/'receipt.json', 256*1024)
    value = read_json(root/'plan.json', 256*1024)
    processed = value.get('contract') == 'spatial-processed-field-plan-v1'
    if processed:
        from .spatial_processed_field import validate_plan, AUDITION_GAIN_DB
        validate_plan(value)
    names = files_for(value)
    required = {'schema_version', 'contract', 'plan_id', 'implementation', 'geometry', 'artifacts',
                'files', 'filter_runtime', 'tail', 'observed', 'runtime', 'processing', 'scope', 'id'}
    if (not isinstance(record, dict) or set(record) != required
            or type(record['schema_version']) is not int or record['schema_version'] != (1 if processed else 2)
            or record['contract'] != ('spatial-processed-field-export-v1' if processed else 'spatial-field-stream-export-v1')
            or record['id'] != digest({k: v for k, v in record.items() if k != 'id'})
            or set(record['files']) != names
            or {p.name for p in root.iterdir()} != names | {'receipt.json'}):
        raise BalagError('Invalid or nonclosed field stream receipt/inventory.')
    implementation = record['implementation']
    if (set(implementation) != {'contract', 'files_sha256', 'id'}
            or implementation['contract'] != ('spatial-processed-field-renderer-v1' if processed else 'spatial-field-stream-renderer-v1')
            or not 8 <= len(implementation['files_sha256']) <= 32
            or implementation['id'] != digest(implementation['files_sha256'])
            or any(not re.fullmatch(r'[a-z0-9_]+\.py', n) or not re.fullmatch(r'[a-f0-9]{64}', h)
                   for n, h in implementation['files_sha256'].items())):
        raise BalagError('Invalid field stream renderer identity.')
    total = jobs._hash_file(root/'receipt.json')['bytes']
    for name, expected in record['files'].items():
        limit = MAX_METADATA if name == 'filters.json' else 256*1024 if name.endswith(('.json', '.txt')) else MAX_BYTES
        if jobs._hash_file(root/name, maximum=limit) != expected:
            raise BalagError('Field stream file differs from its declared bytes.')
        total += expected['bytes']
        if total > MAX_BYTES:
            raise BalagError('Field stream exceeds128MiB.')
    profile = normalize(value['profile'])
    work = value['work']
    first, last = profile['output_frames']
    frames = last-first
    if (value['contract'] != ('spatial-processed-field-plan-v1' if processed else 'spatial-field-stream-plan-v1')
            or value['id'] != digest({k: v for k, v in value.items() if k != 'id'})
            or value['id'] != record['plan_id'] or value['profile_id'] != digest(profile)
            or value['scene_id'] != digest(value['scene']) or value['encoding'] != ENCODING
            or value['field_frame'] != 'world-axes-at-authored-output-time-listener-origin'
            or value['audition_gain_db'] != (AUDITION_GAIN_DB if processed else {'stereo_diagnostic': 0, 'binaural': 24})
            or record['processing'] != work['policy']
            or set(record['observed']) != set(WAVS)
            or any(s['signal']['source_id'] != value['source_id'] for s in value['scene']['sources'])
            or value['decoder'] != decoder(profile['speakers'])
            or (not processed and work != work_plan(value['scene'], profile, work['source_frames']))
            or record['geometry'] != {'sample_rate': 48000, 'frames': frames, 'source_output_frames': [first, last]}
            or total > work['budget']['maximum_derivative_bytes']):
        raise BalagError('Field stream source/plan/clock/decoder/budget differs.')
    filters = read_json(root/'filters.json', min(MAX_METADATA, work['budget']['maximum_metadata_bytes']))
    if (set(filters) != {'contract', 'plan_id', 'runtime', 'kernels', 'controls'}
            or filters['contract'] != 'spatial-field-stream-kernel-bank-v1'
            or filters['plan_id'] != value['id'] or filters['runtime'] != record['filter_runtime']):
        raise BalagError('Field stream filter bank differs from the declared plan/runtime.')
    from .job_spatial import input_names
    bank = kernel_info(root/'kernels.f32', filters['kernels'], work,
                       dataset_sha256=value['hrtf_inputs'][input_names()[0]]['sha256'])
    expected_frames = sorted({f for row in control_intervals(_clock(value['scene'], work['source_frames'], value['profile']),
                                    first_frame=first, last_frame=last) for f in row['control_frames']})
    if (not isinstance(filters['controls'], list) or len(filters['controls']) != len(expected_frames)):
        raise BalagError('Field stream kernel controls differ from the original global grid.')
    used = set()
    for expected_frame, control in zip(expected_frames, filters['controls']):
        observed = control_sample(value['scene'], profile, expected_frame)
        if (set(control) != {'frame', 'kernel_indices'} or control['frame'] != expected_frame
                or len(control['kernel_indices']) != len(value['decoder']['speakers'])):
            raise BalagError('Invalid field stream kernel control mapping.')
        for index, speaker in zip(control['kernel_indices'], observed['measured_decode_directions']):
            if (type(index) is not int or not 0 <= index < len(filters['kernels'])
                    or filters['kernels'][index]['query_head_direction_unit'] != speaker['head_direction_unit']):
                raise BalagError('Field stream actual kernel direction differs from the original control.')
            used.add(index)
    if used != set(range(len(filters['kernels']))):
        raise BalagError('Field stream filter bank contains unused/hidden kernel rows.')
    context = context_info(root/'speaker-context.bin', work, len(value['decoder']['speakers']))
    if record['artifacts'].get('speaker-context') != {'file': 'speaker-context.bin', 'geometry': context}:
        raise BalagError('Field stream speaker context differs from its explicit interval/bytes.')
    if record['artifacts'].get('kernel-bank') != {'file': 'kernels.f32', 'geometry': bank}:
        raise BalagError('Field stream kernel-bank geometry differs.')
    labels = {'field': ['W', 'Y', 'Z', 'X'], 'speakers': [s['id'] for s in value['decoder']['speakers']],
              'stereo': ['left', 'right'], 'stereo-gain': ['left', 'right'],
              'binaural': ['left-ear', 'right-ear'], 'binaural-gain': ['left-ear', 'right-ear']}
    room_roles = {'room-tail'} if value['scene']['schema_version'] == 4 else set()
    if set(record['artifacts']) != set(WAVS) | {'stereo-mp3', 'binaural-mp3', 'speaker-context', 'kernel-bank'} | room_roles:
        raise BalagError('Field stream requires all typed field/speaker/context/decoder roles.')
    for role in WAVS:
        row = record['artifacts'][role]
        channels = len(labels[role])
        actual = wave_info(root/(role+'.wav'), frames, channels, channel_mask=0 if role in ('field', 'speakers') else 3)
        if row != {'file': role+'.wav', 'channel_labels': labels[role], 'geometry': actual}:
            raise BalagError('Field stream WAV labels/header/PCM differ.')
        observation = record['observed'][role]
        if (observation['frames'] != frames or len(observation['channel_rms']) != channels
                or len(observation['channel_sample_peak']) != channels
                or len(observation['mean_channel_products']) != channels
                or any(len(r) != channels or any(type(v) not in (int, float) or not math.isfinite(v) for v in r)
                       for r in observation['mean_channel_products'])
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v < 1
                       for key in ('channel_rms', 'channel_sample_peak') for v in observation[key])):
            raise BalagError('Invalid field stream stored channel observations.')
    for role in ('stereo', 'binaural'):
        row = record['artifacts'][role+'-mp3']
        gain = value['audition_gain_db']['stereo_diagnostic' if role == 'stereo' else role]
        if row != {'file': role+'.mp3', 'source_role': role+'-gain', 'gain_db': gain,
                   'codec': mp3_info(root/(role+'.mp3'), frames=frames)}:
            raise BalagError('Field stream MP3 differs from its explicit derivative.')
        analysis = read_json(root/(role+'-analysis.json'), 256*1024)
        if (analysis['contract'] != 'spatial-field-stereo-analysis-v1'
                or analysis['id'] != digest({k: v for k, v in analysis.items() if k != 'id'})
                or analysis['plan_id'] != value['id'] or analysis['gain_db'] != gain
                or analysis['source_wav_sha256'] != record['files'][role+'-gain.wav']['sha256']):
            raise BalagError('Field stream analysis differs from its actual source/gain.')
    tail = record['tail']
    expected = 'held-final-kernel-actual-discarded-tail' if last == work['source_frames'] else 'explicit-crop-with-retained-speaker-context'
    if (set(tail) != {'kind', 'sample_peak'} or tail['kind'] != expected
            or (last == work['source_frames'] and (type(tail['sample_peak']) not in (int, float)
                                                  or not 0 <= tail['sample_peak'] <= 1e-7))
            or (last != work['source_frames'] and tail['sample_peak'] is not None)):
        raise BalagError('Field stream canonical tail/crop semantics differ.')
    if room_roles:
        from .spatial_field_room import tail_info,TAIL_FILE
        geometry = tail_info(root/TAIL_FILE,value)
        if record['artifacts']['room-tail'] != {'file':TAIL_FILE,'geometry':geometry}:
            raise BalagError('Room field ending differs from its actual bounded tail evidence.')
        if geometry['canonical_ending_assessed'] and tail['sample_peak'] != max(geometry['channel_sample_peak'][-2:]):
            raise BalagError('Room field discarded-ear tail differs from its actual samples.')
    return record, value


def inspect_export(directory, *, detail='summary', max_bytes=12000):
    if detail not in ('summary', 'full') or type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Field stream inspection requires bounded summary/full output.')
    record, value = read_export(directory)
    result = {'contract': ('spatial-processed-field-export-inspection-v1' if record['contract'] == 'spatial-processed-field-export-v1'
                           else 'spatial-field-stream-export-inspection-v1'), 'export_id': record['id'],
              'plan_id': value['id'], 'job_id': value['job_id'], 'geometry': record['geometry'],
              'artifacts': record['artifacts'], 'observed': record['observed'], 'execution': 'not_started',
              'scope': 'Closed actual byte/PCM/kernel/context bindings and stored observations; no DSP, hearing or Atmos inference.'}
    if detail == 'full':
        result.update(receipt=record, plan=value)
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError('Field stream inspection exceeds max-bytes; raise it explicitly.')
    return result
