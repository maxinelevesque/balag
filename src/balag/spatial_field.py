"""Pure bounded first-order export profiles and canonical-source plans; no DSP."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_geometry import CONVENTION, relative
from .spatial_field_math import basis, decoder, cube_layout, stereo_matrix
from .spatial_sofa import validate_direction

MAX_DOCUMENT = 16384
ENCODING = {'order': 1, 'channel_order': 'ACN', 'normalization': 'SN3D-unity-W'}


def schema():
    def obj(properties):
        return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}
    identifier = {'type':'string','pattern':'^[a-z][a-z0-9-]{0,47}$'}
    return {'$schema':'https://json-schema.org/draft/2020-12/schema', **obj({
        'schema_version':{'const':1},'id':identifier,'pose_id':identifier,
        'coordinate_convention':{'const':CONVENTION},
        'encoding':obj({k:{'const':v} for k,v in ENCODING.items()}),
        'speakers':{'type':'array','minItems':4,'maxItems':16,'items':obj({
            'id':identifier,'direction':{'type':'array','minItems':3,'maxItems':3,
                'items':{'type':'number','minimum':-10000,'maximum':10000}}})}})}


def default_profile(pose_id='forward'):
    return {'schema_version': 1, 'id': 'first-order-cube-study', 'pose_id': pose_id,
            'coordinate_convention': CONVENTION, 'encoding': dict(ENCODING), 'speakers': cube_layout()}


def normalize(value):
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        raise BalagError('Field profiles require finite JSON values.') from error
    if len(raw.encode()) > MAX_DOCUMENT:
        raise BalagError('Field profiles exceed16KiB.')
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'id', 'pose_id', 'coordinate_convention', 'encoding', 'speakers'}
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or value['coordinate_convention'] != CONVENTION or value['encoding'] != ENCODING
            or type(value['encoding'].get('order')) is not int):
        raise BalagError('Unsupported field profile contract, coordinates or ACN/SN3D convention.')
    if any(not isinstance(value[k], str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,47}', value[k]) for k in ('id', 'pose_id')):
        raise BalagError('Field profile and pose require bounded IDs.')
    result = deepcopy(value)
    decoder(value['speakers'])
    return result


def implementation():
    root = Path(__file__).parent
    files = {n: hashlib.sha256((root / n).read_bytes()).hexdigest()
             for n in ('spatial_field.py', 'spatial_field_math.py', 'spatial_geometry.py')}
    value = {'contract': 'spatial-field-plan-implementation-v1', 'files_sha256': files}
    return {**value, 'id': digest(value)}


def plan(job, profile, *, max_bytes=131072):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Field planning max-bytes must be1024..131072.')
    from . import jobs
    from .job_worker import _receipt_files
    root = Path(job)
    profile = normalize(read_json(profile, MAX_DOCUMENT) if isinstance(profile, (str, Path)) else profile)
    with jobs._locked(root):
        request = jobs._request(root)
        state = jobs._inspect(root, request)
        spatial = request.get('spatial', {})
        scene = spatial.get('scene', {})
        if scene.get('schema_version') != 2 or scene.get('room') != {'kind': 'free_field'}:
            raise BalagError('Initial field export requires a static free-field scene2job; other scenes are refused explicitly.')
        if state['invalid'] or 'render' not in state['verified_stages']:
            raise BalagError('Field export requires a verified canonical render.')
        frames = request['geometry']['frames']
        if request['geometry']['sample_rate'] != 48000 or not 1 <= frames <= 1440000:
            raise BalagError('Initial field export requires at most30seconds at48kHz.')
        pose = next((p for p in scene['poses'] if p['id'] == profile['pose_id']), None)
        if pose is None:
            raise BalagError('Field export pose is not declared in the source scene.')
        receipt = jobs._stage(root, 'render', request, None)
        files = _receipt_files(root, request, 'render')
        sources = []
        for source in scene['sources']:
            world = relative(source['position_m'], pose['position_m'], {'yaw':0, 'pitch':0, 'roll':0})
            stems = ['stem-' + n + '.wav' for n in source['signal']['tracks']]
            if any(n not in files for n in stems):
                raise BalagError('Field export requires each actual canonical stem, without inferred decomposition.')
            sources.append({'id': source['id'], 'stems': {n: receipt['files'][n] for n in stems},
                            'distance_m': world['distance_m'], 'gain': 1 / world['distance_m'],
                            'encoding_coefficients': basis(world['head_vector_m'])})
        decoded = decoder(profile['speakers'])
        directions = []
        for speaker in decoded['speakers']:
            head = relative(speaker['direction'], [0,0,0], pose['orientation_degrees'])['head_vector_m']
            validate_direction(head, -40, 90)
            directions.append({'id': speaker['id'], 'head_direction_unit': head})
        # Field4 + discrete speakers + two stereo derivatives and their gained
        # WAVs. Each MP3 has a conservative24kB/s bound plus headers/metadata.
        wave_channels = 4 + len(decoded['speakers']) + 8
        maximum_bytes = frames * 4 * wave_channels + 2 * (frames // 48000 + 1) * 24000 + 2 * 1024**2
        if maximum_bytes > 128 * 1024**2:
            raise BalagError('Field export exceeds its128MiB derivative return bound.')
        value = {'contract': 'spatial-static-field-plan-v1', 'profile': profile, 'profile_id': digest(profile),
                 'implementation': implementation(), 'job_id': request['job_id'], 'source_id': request['source_id'],
                 'source_render_receipt_id': receipt['receipt_id'], 'scene_id': spatial['scene_id'],
                 'field_origin_m': pose['position_m'], 'field_frame': 'world-axes-listener-centered', 'pose': pose,
                 'sample_rate': 48000, 'frames': frames, 'sources': sources, 'decoder': decoded,
                 'stereo_matrix_left_right_by_acn': stereo_matrix(pose['orientation_degrees']),
                 'measured_decode_directions': directions, 'hrtf_inputs': spatial['input_files'],
                 'audition_gain_db': {'stereo_diagnostic': 0, 'binaural': 24},
                 'budget': {'maximum_derivative_bytes': maximum_bytes, 'maximum_seconds':30, 'maximum_channels':16},
                 'scope': 'Verified source bytes and declared field/decoder geometry; no rendered field, acoustic measurement or device acceptance.'}
        result = {**value, 'id': digest(value)}
        if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
            raise BalagError('Field plan exceeds max-bytes; raise it explicitly.')
        return result
