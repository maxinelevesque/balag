"""Pure bounded global-clock field motion/projection planning; no DSP."""

from bisect import bisect_right
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .spatial_field import ENCODING, MAX_DOCUMENT, normalize as static_profile, default_profile
from .spatial_field_math import basis, decoder, stereo_matrix
from .spatial_geometry import CONVENTION, relative
from .spatial_production_scene import control_intervals
from .spatial_projection_scene import emitters, emitter_at, output_names
from .spatial_sofa import validate_direction
from .spatial_trajectory import control_frames, sample

MAX_SOURCE_FRAMES = 1440000
MAX_LONG_SOURCE_FRAMES = 28800000
MAX_CHUNK_FRAMES = 384000
MAX_BYTES = 128 * 1024**2
KERNEL_FRAMES = 558
MAX_QUERIES = 16384
POLICY = {
    'clock': 'canonical-source-frame-zero-v1',
    'field': 'output-time-linear-gain-weighted-world-SN3D-coefficients-v1',
    'stereo': 'output-time-linear-head-matrix-v1',
    'binaural': 'output-time-linear-FIR-endpoints-on-saved-float32-speakers-v1',
    'interpolation': 'left-plus-alpha-times-right-minus-left-v1',
    'quantization': 'float64-declared-source-leg-ACN-order-then-float32-field-then-float32-speakers-v1',
    'work': 'complete-global-control-interval-before-output-crop-v1',
    'history': 'saved-speaker-prefix-and-suffix-context-v1',
    'kernel_frames': KERNEL_FRAMES,
    'sample_rate': 48000,
}


def schema():
    from .spatial_field import schema as static_schema
    value = static_schema()
    value['properties']['schema_version'] = {'const': 2}
    value['properties']['output_frames'] = {
        'type': 'array', 'minItems': 2, 'maxItems': 2,
        'items': {'type': 'integer', 'minimum': 0, 'maximum': MAX_SOURCE_FRAMES}}
    value['required'].append('output_frames')
    return value


def chunk_schema():
    value = schema()
    value['properties']['schema_version'] = {'const': 3}
    value['properties']['output_frames']['items']['maximum'] = MAX_LONG_SOURCE_FRAMES
    return value


def chunk_profile(first_frame, last_frame, pose_id='forward'):
    value = default_profile(pose_id)
    value.update(schema_version=3, output_frames=[first_frame,last_frame])
    return normalize(value)


def profile(first_frame, last_frame, pose_id='forward'):
    value = default_profile(pose_id)
    value.update(schema_version=2, output_frames=[first_frame, last_frame])
    return normalize(value)


def normalize(value):
    try:
        raw = json.dumps(value, allow_nan=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as error:
        raise BalagError('Field stream profiles require finite JSON.') from error
    if (len(raw.encode()) > MAX_DOCUMENT or not isinstance(value, dict)
            or set(value) != set(default_profile()) | {'output_frames'}
            or type(value.get('schema_version')) is not int or value['schema_version'] not in (2,3)):
        raise BalagError('Field stream profiles require the bounded version2or3contract.')
    frames = value['output_frames']
    if (not isinstance(frames, list) or len(frames) != 2 or any(type(f) is not int for f in frames)
            or not 0 <= frames[0] < frames[1] <= (MAX_LONG_SOURCE_FRAMES if value['schema_version'] == 3 else MAX_SOURCE_FRAMES)):
        raise BalagError('Field stream output requires a nonempty integer canonical frame interval.')
    if value['schema_version'] == 3 and frames[1]-frames[0] > MAX_CHUNK_FRAMES:
        raise BalagError('Long-form field chunks require at most384000output frames.')
    static = {k: deepcopy(v) for k, v in value.items() if k != 'output_frames'}
    static['schema_version'] = 1
    static_profile(static)
    return deepcopy(value)


def implementation():
    names = ('spatial_field_stream.py', 'spatial_field.py', 'spatial_field_math.py',
             'spatial_geometry.py', 'spatial_production_scene.py', 'spatial_trajectory.py',
             'spatial_projection_scene.py', 'spatial_sofa.py', 'spatial_field_room.py',
             'spatial_room_geometry.py', 'spatial_field_stream_media.py')
    files = {n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names}
    value = {'contract': 'spatial-field-stream-plan-implementation-v1', 'files_sha256': files}
    return {**value, 'id': digest(value)}


def _clock(scene, frames, profile=None):
    maximum = (MAX_LONG_SOURCE_FRAMES if profile is not None and profile['schema_version'] == 3
               and scene.get('schema_version') in (5,6,7,8) else MAX_SOURCE_FRAMES)
    room = scene.get('schema_version') == 4 and scene.get('room', {}).get('kind') == 'shoebox_early_v1'
    if room:
        from .spatial_field_room import validate
        validate(scene)
    if not room and (scene.get('schema_version') not in (2, 5, 6, 7, 8) or scene.get('room') != {'kind': 'free_field'}):
        raise BalagError('Field stream geometry supports free-field scenes2/5/6/7/8; room and other scenes refuse explicitly.')
    if (type(frames) is not int or not 2 <= frames <= maximum
            or scene.get('sample_rate') != 48000
            or round(scene.get('duration_seconds', 0) * 48000) != frames
            or scene.get('coordinate_convention') != CONVENTION):
        raise BalagError('Field streams require matching source frames at48kHz within the explicit profile clock limit.')
    quantum = 1024 if scene['schema_version'] in (2, 4) else scene.get('control_quantum_frames')
    if type(quantum) is not int or quantum not in (256, 512, 1024):
        raise BalagError('Field stream clock requires a qualified256/512/1024frame quantum.')
    return {'duration_seconds': frames / 48000, 'sample_rate': 48000, 'control_quantum_frames': quantum}


def _pose(scene, value):
    found = [p for p in scene['poses'] if p['id'] == value['pose_id']]
    if len(found) != 1:
        raise BalagError('Field stream pose is not uniquely declared in the source scene.')
    return found[0]


def _legs(scene):
    result = []
    for source in scene['sources']:
        if scene['schema_version'] in (6, 7, 8):
            names = output_names
            if scene['schema_version'] in (7, 8):
                from .spatial_processed_scene import output_names as names
            for emitter in emitters(source):
                result.append({'source': source, 'emitter': emitter, 'id': emitter['id'],
                               'files': names(source), 'matrix': emitter['matrix'],
                               'requires_identical_stereo': source['projection']['kind'] == 'identical_stereo_point_v1'})
        else:
            result.append({'source': source, 'emitter': None, 'id': source['id'],
                           'files': ['stem-' + t + '.wav' for t in source['signal']['tracks']],
                           'matrix': [1, 0], 'requires_identical_stereo': True})
    maximum = 48 if scene['schema_version'] == 8 else 16
    if not 1 <= len(result) <= maximum or len({r['id'] for r in result}) != len(result):
        raise BalagError('Field stream physical source legs exceed the explicit scene-version bound.')
    return result


def control_sample(scene, value, frame):
    """World encode geometry and head decoder queries at one original control."""
    value = normalize(value)
    frames = round(scene['duration_seconds'] * 48000)
    clock = _clock(scene, frames, value)
    if value['output_frames'][1] > frames:
        raise BalagError('Field stream selection exceeds the canonical source.')
    if type(frame) is not int or frame not in control_frames(clock):
        raise BalagError('Field sample must lie on the original global control grid.')
    pose = sample(_pose(scene, value), frame)
    sources = []
    for leg in _legs(scene):
        source = emitter_at(leg['emitter'], frame) if leg['emitter'] else sample(leg['source'], frame)
        world = relative(source['position_m'], pose['position_m'], {'yaw': 0, 'pitch': 0, 'roll': 0})
        gain = 1 / world['distance_m']
        sources.append({'id': leg['id'], 'source_id': leg['source']['id'], 'files': leg['files'],
                        'matrix': leg['matrix'], 'requires_identical_stereo': leg['requires_identical_stereo'],
                        'position_m': source['position_m'], 'distance_m': world['distance_m'],
                        'coefficients': [gain * c for c in basis(world['head_vector_m'])]})
        if scene['schema_version'] == 4:
            from .spatial_field_room import arrivals
            sources[-1]['arrivals'] = [{k:p[k] for k in ('id','active','integer_delay_frames','fractional_delay_weight','encoding_coefficients')}
                                      for p in arrivals(scene,leg['source'],pose)]
    directions = []
    for speaker in decoder(value['speakers'])['speakers']:
        head = relative(speaker['direction'], [0, 0, 0], pose['orientation_degrees'])['head_vector_m']
        validate_direction(head, -40, 90)
        directions.append({'id': speaker['id'], 'head_direction_unit': head})
    return {'frame': frame, 'field_origin_m': pose['position_m'], 'sources': sources,
            'stereo_matrix_left_right_by_acn': stereo_matrix(pose['orientation_degrees']),
            'measured_decode_directions': directions}


def work_plan(scene, value, frames):
    """Compact bounded work; no cropped-time rebase or inferred filter coverage."""
    value = normalize(value)
    clock = _clock(scene, frames, value)
    first, last = value['output_frames']
    if last > frames:
        raise BalagError('Field stream selection exceeds the canonical source.')
    selected_pose = _pose(scene, value)
    intervals = control_intervals(clock, first_frame=first, last_frame=last)
    work_first, work_last = intervals[0]['work_frames'][0], intervals[-1]['work_frames'][1]
    support = [max(0, work_first - KERNEL_FRAMES + 1), work_last]
    source_intervals = control_intervals(clock, first_frame=support[0], last_frame=support[1])
    output_controls = sorted({f for row in intervals for f in row['control_frames']})
    source_controls = sorted({f for row in source_intervals for f in row['control_frames']})
    ensemble = None
    if scene['schema_version'] == 8:
        from .spatial_ensemble_scene import geometry_work
        ensemble = geometry_work(scene, value, source_controls)
    output_control_set = set(output_controls)
    speaker_count = len(value['speakers'])
    if len(output_controls) * speaker_count > MAX_QUERIES:
        raise BalagError('Field stream measured decode exceeds16,384sampled queries.')
    trace = hashlib.sha256()
    unique = set()
    for frame in source_controls:
        observed = control_sample(scene, value, frame)
        trace.update((json.dumps(observed, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode())
        if frame in output_control_set:
            unique.update(tuple(d['head_direction_unit']) for d in observed['measured_decode_directions'])
    # Include actual source encoding support, explicit speaker contexts, bounded
    # binary coefficient bank and compact unique-query/control metadata.
    output_frames = last - first
    context_frames = first - support[0] + support[1] - last
    waves = output_frames * 4 * (4 + speaker_count + 8)
    context = context_frames * speaker_count * 4 + 1024
    kernels = len(unique) * 2 * KERNEL_FRAMES * 4
    metadata = len(unique) * 768 + len(output_controls) * speaker_count * 16 + 1024**2
    codecs = 2 * (output_frames // 48000 + 1) * 24000
    maximum = waves + context + kernels + metadata + codecs + 2 * 1024**2
    room = None
    if scene['schema_version'] == 4:
        from .spatial_field_room import plan_paths
        room = plan_paths(scene, selected_pose)
        maximum += len(json.dumps(room,allow_nan=False).encode())
        maximum += 64 + (room['held_final_tail_frames'] if last == frames else 0)*(speaker_count+6)*4
    if maximum > MAX_BYTES:
        raise BalagError('Field stream field/speaker/context/kernel return exceeds128MiB.')
    result = {'contract': 'spatial-field-global-work-v1', 'policy': deepcopy(POLICY),
            'source_frames': frames, 'output_frames': [first, last],
            'control_quantum_frames': clock['control_quantum_frames'],
            'output_work_frames': [work_first, work_last], 'source_support_frames': support,
            'speaker_context_frames': {'before': [support[0], first], 'after': [last, support[1]]},
            'output_control_count': len(output_controls), 'source_control_count': len(source_controls),
            'sampled_filter_queries': len(output_controls) * speaker_count,
            'unique_filter_directions': len(unique), 'control_sample_sha256': trace.hexdigest(),
            'budget': {'maximum_derivative_bytes': maximum, 'maximum_bytes': MAX_BYTES,
                       'maximum_kernel_bank_bytes': kernels, 'maximum_metadata_bytes': metadata,
                       'speaker_context_pcm_bytes': context - 1024},
            'scope': 'Sampled control geometry only; no continuous coverage, rendered PCM, translation of an existing field, hearing or Atmos inference.'}
    if room is not None:
        result['room_field'] = room
        result['policy']['room_field'] = room['policy']
        result['policy']['room_timing'] = room['timing']
        result['canonical_input_support_frames'] = [
            max(0, source_intervals[0]['work_frames'][0]-room['maximum_input_delay_frames']),
            source_intervals[-1]['work_frames'][1]]
    if ensemble is not None:
        result['ensemble_geometry'] = ensemble
    return result


def frame_weights(scene, value, frame):
    """Scalar control interpolation, useful for independent target declarations."""
    value = normalize(value)
    first, last = value['output_frames']
    if type(frame) is not int or not first <= frame < last:
        raise BalagError('Field coefficient frame lies outside the explicit output interval.')
    frames = round(scene['duration_seconds'] * 48000)
    clock = _clock(scene, frames, value)
    if last > frames:
        raise BalagError('Field stream selection exceeds the canonical source.')
    controls = control_frames(clock)
    index = min(bisect_right(controls, frame) - 1, len(controls) - 2)
    left, right = controls[index:index + 2]
    endpoints = [control_sample(scene, value, f) for f in (left, right)]
    alpha = (frame - left) / (right - left)
    def blend(a, b):
        return [x + alpha * (y - x) for x, y in zip(a, b)]
    return {'frame': frame, 'control_frames': [left, right], 'alpha': alpha,
            'sources': [{'id': a['id'], 'coefficients': blend(a['coefficients'], b['coefficients'])}
                        for a, b in zip(endpoints[0]['sources'], endpoints[1]['sources'])],
            'stereo_matrix_left_right_by_acn': [blend(a, b) for a, b in
                zip(endpoints[0]['stereo_matrix_left_right_by_acn'], endpoints[1]['stereo_matrix_left_right_by_acn'])],
            'hrtf_endpoints': [e['measured_decode_directions'] for e in endpoints]}


def plan(job, value, *, max_bytes=131072):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 131072:
        raise BalagError('Field stream plan max-bytes must be1024..131072.')
    from . import jobs
    from .job_worker import _receipt_files
    value = normalize(read_json(value, MAX_DOCUMENT) if isinstance(value, (str, Path)) else value)
    with jobs._locked(Path(job)) as root:
        request = jobs._request(root)
        state = jobs._inspect(root, request)
        if state['invalid'] or 'render' not in state['verified_stages']:
            raise BalagError('Field stream requires a verified canonical render.')
        scene = request.get('spatial', {}).get('scene', {})
        if request['geometry']['sample_rate'] != 48000:
            raise BalagError('Field stream source must be48kHz.')
        work = work_plan(scene, value, request['geometry']['frames'])
        receipt = jobs._stage(root, 'render', request, None)
        files = _receipt_files(root, request, 'render')
        names = {n for leg in _legs(scene) for n in leg['files']}
        if not names <= files.keys():
            raise BalagError('Field stream requires each actual declared canonical output.')
        result = {'contract': 'spatial-field-stream-plan-v1', 'profile': value, 'profile_id': digest(value),
                  'implementation': implementation(), 'job_id': request['job_id'], 'source_id': request['source_id'],
                  'source_render_receipt_id': receipt['receipt_id'],
                  'scene_id': request['spatial']['scene_id'], 'scene': scene,
                  'source_files': {n: receipt['files'][n] for n in sorted(names)}, 'work': work,
                  'field_frame': 'world-axes-at-authored-output-time-listener-origin',
                  'encoding': deepcopy(ENCODING), 'decoder': decoder(value['speakers']),
                  'hrtf_inputs': request['spatial']['input_files'],
                  'audition_gain_db': {'stereo_diagnostic': 0, 'binaural': 24},
                  'scope': 'Verified immutable source, explicit sampled motion/projections and global crop/history bounds. No DSP or field/Atmos audio acceptance.'}
        result['id'] = digest(result)
    if len(json.dumps(result, allow_nan=False).encode()) > max_bytes:
        raise BalagError('Field stream plan exceeds max-bytes; raise it explicitly or simplify the scene.')
    return result


def same_source_plan(a, b):
    """Known completed bytes may retain their original engine, never be relabelled."""
    ignored = {'id', 'implementation'}
    return (a.get('contract') == b.get('contract') == 'spatial-field-stream-plan-v1'
            and {k:v for k,v in a.items() if k not in ignored} ==
                {k:v for k,v in b.items() if k not in ignored})
