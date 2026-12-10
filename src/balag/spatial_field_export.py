"""Closed typed field exports and bounded passive inspection; no DSP imports."""

import json
import math
import re
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field import normalize
from .spatial_field_math import decoder, stereo_matrix
from .spatial_field_wave import inspect as wave_info
from .spatial_media import mp3_info

WAVS = ('field', 'speakers', 'stereo', 'stereo-gain', 'binaural', 'binaural-gain')
FILES = {*(n + '.wav' for n in WAVS), 'stereo.mp3', 'binaural.mp3', 'plan.json',
         'filters.json', 'stereo-analysis.json', 'binaural-analysis.json', 'ATTRIBUTION.txt'}
MAX_BYTES = 128 * 1024**2
MAX_FILTERS = 512 * 1024


def write_json(path, value, maximum=256 * 1024):
    raw = (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()
    if len(raw) > maximum:
        raise BalagError('Field export metadata exceeds its explicit byte bound.')
    with Path(path).open('xb') as stream:
        stream.write(raw)


def read_export(directory):
    try:
        return _read_export(directory)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        raise BalagError('Invalid field export metadata shape or numeric binding.') from error


def _read_export(directory):
    from . import jobs
    from .authoring import _directory
    root = _directory(directory)
    record = read_json(root / 'receipt.json', 256 * 1024)
    required = {'schema_version','contract','plan_id','implementation','geometry','artifacts','files',
                'filter_runtime','dropped_tail_sample_peak','observed','runtime','processing','scope','id'}
    if (not isinstance(record, dict) or record.get('contract') != 'spatial-static-field-export-v1'
            or set(record) != required
            or type(record.get('schema_version')) is not int or record['schema_version'] != 1
            or record.get('id') != digest({k:v for k,v in record.items() if k != 'id'})
            or not isinstance(record.get('files'), dict) or set(record['files']) != FILES
            or set(p.name for p in root.iterdir()) != FILES | {'receipt.json'}):
        raise BalagError('Invalid or nonclosed field export receipt/inventory.')
    implementation = record['implementation']
    files = implementation['files_sha256']
    if (implementation.get('contract') != 'spatial-field-renderer-v1'
            or implementation.get('id') != digest(files) or not 8 <= len(files) <= 32
            or any(not isinstance(name,str) or not re.fullmatch(r'[a-z0-9_]+\.py',name)
                   or not isinstance(hashed,str) or not re.fullmatch(r'[a-f0-9]{64}',hashed)
                   for name,hashed in files.items())
            or type(record['dropped_tail_sample_peak']) not in (int,float)
            or not 0 <= record['dropped_tail_sample_peak'] <= 1e-7):
        raise BalagError('Field export implementation or finite-tail contract differs.')
    total = jobs._hash_file(root / 'receipt.json')['bytes']
    for name, expected in record['files'].items():
        limit = MAX_FILTERS if name == 'filters.json' else 256 * 1024 if name.endswith(('.json', '.txt')) else MAX_BYTES
        actual = jobs._hash_file(root / name, maximum=limit)
        if actual != expected:
            raise BalagError('Field export file differs from its bound bytes.')
        total += actual['bytes']
        if total > MAX_BYTES:
            raise BalagError('Field export exceeds128MiB.')
    plan = read_json(root / 'plan.json', 256 * 1024)
    if (plan.get('contract') != 'spatial-static-field-plan-v1'
            or plan.get('id') != digest({k:v for k,v in plan.items() if k != 'id'})
            or record.get('plan_id') != plan['id']
            or normalize(plan['profile']) != plan['profile']
            or plan['profile_id'] != digest(plan['profile'])
            or plan['decoder'] != decoder(plan['profile']['speakers'])
            or plan['stereo_matrix_left_right_by_acn'] != stereo_matrix(plan['pose']['orientation_degrees'])
            or plan['profile']['pose_id'] != plan['pose']['id']
            or plan['field_origin_m'] != plan['pose']['position_m']
            or record.get('geometry') != {'sample_rate':48000, 'frames':plan['frames']}
            or total > min(MAX_BYTES, plan['budget']['maximum_derivative_bytes'])):
        raise BalagError('Field export plan, geometry or derivative byte bound differs.')
    labels = {'field':['W','Y','Z','X'], 'speakers':[s['id'] for s in plan['decoder']['speakers']],
              'stereo':['left','right'], 'stereo-gain':['left','right'],
              'binaural':['left-ear','right-ear'], 'binaural-gain':['left-ear','right-ear']}
    if set(record.get('artifacts', {})) != set(WAVS) | {'stereo-mp3','binaural-mp3'}:
        raise BalagError('Field export requires all explicit field/speaker/stereo/binaural roles.')
    filters = read_json(root / 'filters.json', MAX_FILTERS)
    from .job_spatial import input_names
    if (filters.get('contract') != 'spatial-field-measured-kernels-v1' or filters.get('plan_id') != plan['id']
            or filters.get('runtime') != record['filter_runtime']
            or set(filters['speakers']) != {s['id'] for s in plan['measured_decode_directions']}):
        raise BalagError('Field export measured kernels differ from their plan/runtime.')
    for speaker in plan['measured_decode_directions']:
        kernel = filters['speakers'][speaker['id']]
        if (kernel.get('contract') != 'sofa-filter-lookup-v1'
                or kernel.get('id') != digest({k:v for k,v in kernel.items() if k != 'id'})
                or kernel.get('dataset_sha256') != plan['hrtf_inputs'][input_names()[0]]['sha256']
                or kernel.get('query_head_direction_unit') != speaker['head_direction_unit']
                or kernel.get('sample_rate') != 48000 or type(kernel.get('frames')) is not int
                or not 1 <= kernel['frames'] <= 8192 or kernel.get('delays_seconds') != [0,0]
                or kernel.get('normalization') is not False or kernel.get('minimum_phase') is not False
                or len(kernel['coefficients']) != 2 or any(len(ear) != kernel['frames'] for ear in kernel['coefficients'])
                or any(type(v) not in (int,float) or not math.isfinite(v) for ear in kernel['coefficients'] for v in ear)):
            raise BalagError('Field export kernel shape, direction or coefficient metadata differs.')
    for role in WAVS:
        row = record['artifacts'][role]
        channels = len(labels[role])
        mask = 0 if role in ('field','speakers') else 3
        actual = wave_info(root / (role + '.wav'), plan['frames'], channels, channel_mask=mask)
        if (row.get('file') != role + '.wav' or row.get('channel_labels') != labels[role]
                or row.get('geometry') != actual):
            raise BalagError('Field export WAV role/labels/header/PCM differ.')
        observation = record['observed'][role]
        if (observation['frames'] != plan['frames']
                or len(observation['channel_rms']) != channels or len(observation['channel_sample_peak']) != channels
                or len(observation['mean_channel_products']) != channels
                or any(len(row) != channels for row in observation['mean_channel_products'])
                or any(type(v) not in (int,float) or not math.isfinite(v)
                       for row in observation['mean_channel_products'] for v in row)
                or any(type(v) not in (int,float) or not math.isfinite(v) or not 0 <= v < 1
                       for key in ('channel_rms','channel_sample_peak') for v in observation[key])):
            raise BalagError('Field export channel moments differ from their declared geometry.')
    for kind in ('stereo','binaural'):
        row = record['artifacts'][kind + '-mp3']
        actual = mp3_info(root / (kind + '.mp3'), frames=plan['frames'])
        if (row.get('file') != kind + '.mp3' or row.get('codec') != actual
                or row.get('source_role') != kind + '-gain'
                or row.get('gain_db') != plan['audition_gain_db']['stereo_diagnostic' if kind == 'stereo' else kind]):
            raise BalagError('Field export MP3 differs from its declared derivative.')
        analysis = read_json(root / (kind + '-analysis.json'), 256 * 1024)
        if (analysis.get('contract') != 'spatial-field-stereo-analysis-v1'
                or analysis.get('id') != digest({k:v for k,v in analysis.items() if k != 'id'})
                or analysis.get('source_wav_sha256') != record['files'][kind + '-gain.wav']['sha256']
                or analysis.get('gain_db') != row['gain_db']
                or analysis.get('plan_id') != plan['id']):
            raise BalagError('Field export stereo analysis is not bound to its actual input.')
    return record, plan


def inspect_export(directory, *, detail='summary', max_bytes=12000):
    if detail not in ('summary','full') or type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Field export inspection requires summary/full and1024..131072bytes.')
    record, plan = read_export(directory)
    result = {'contract':'spatial-field-export-inspection-v1', 'export_id':record['id'], 'plan_id':plan['id'],
              'job_id':plan['job_id'], 'source_render_receipt_id':plan['source_render_receipt_id'],
              'profile_id':plan['profile_id'], 'geometry':record['geometry'], 'artifacts':record['artifacts'],
              'observed':record['observed'], 'execution':'not_started',
              'scope':'Verified closed files, byte/PCM hashes and declared channel semantics. Stored numerical observations are not recomputed; no DSP, hearing or Atmos inference.'}
    if detail == 'full':
        result.update(receipt=record, plan=plan)
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError('Field export inspection exceeds max-bytes; raise it explicitly or request summary.')
    return result
