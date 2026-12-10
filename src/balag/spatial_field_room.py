"""Pure static directional room-field paths and bounded discarded-tail format."""

import math
import struct

from .errors import BalagError
from .spatial_field_math import basis
from .spatial_geometry import relative
from .spatial_room_geometry import trace
from .spatial_room_scene import TIMING_POLICY
from .spatial_field_stream_media import _inspect

POLICY = 'static-image-path-two-tap-before-world-FOA-v1'
TAIL_FILE = 'room-tail.bin'
MAX_TAIL_FRAMES = 14400


def is_room(scene):
    return scene.get('schema_version') == 4


def validate(scene):
    if (not is_room(scene) or scene.get('room', {}).get('kind') != 'shoebox_early_v1'
            or scene.get('receiver', {}).get('kind') != 'sofa_hrtf_early_v1'
            or scene['receiver'].get('timing_policy') != TIMING_POLICY):
        raise BalagError('Room fields require the declared static scene4early-room clock.')
    if any('trajectory' in item for key in ('sources', 'poses') for item in scene[key]):
        raise BalagError('Room fields are static; moving delay/room combinations require separate qualification.')


def arrivals(scene, source, pose):
    validate(scene)
    result = []
    for path in trace(source['position_m'], pose['position_m'], scene['room']):
        geometry = relative(path['image_source_m'], pose['position_m'], {'yaw': 0, 'pitch': 0, 'roll': 0})
        delay = path['direct_referenced_excess_flight_seconds']*48000
        integer = math.floor(delay)
        fraction = delay-integer
        # Field delay followed by the entire qualified558tap virtual-head FIR.
        if integer < 0 or math.ceil(delay)+558 > MAX_TAIL_FRAMES:
            raise BalagError('Room field path/delay/head support exceeds its300msbound.')
        gain = path['pressure_reflection_coefficient']/geometry['distance_m']
        result.append({**path, 'delay_frames': delay, 'integer_delay_frames': integer,
                       'fractional_delay_weight': fraction,
                       'encoding_coefficients': [gain*c for c in basis(geometry['head_vector_m'])]})
    return result


def plan_paths(scene, pose):
    validate(scene)
    paths = {s['id']: arrivals(scene, s, pose) for s in scene['sources']}
    maximum = max(math.ceil(p['delay_frames']) for rows in paths.values() for p in rows if p['active'])
    return {'contract': 'spatial-static-directional-room-field-v1', 'policy': POLICY,
            'timing': 'per-source-direct-referenced-excess-flight-no-absolute-pressure-clock',
            'fractional_delay': 'linear-two-tap-fir-v1', 'paths': paths,
            'maximum_input_delay_frames': maximum,
            'held_final_tail_frames': maximum+557,
            'quantization': 'Source/declared path/tap order in float64; one float32 field, then float32 speakers.',
            'scope': 'Finite directional first-order room approximation. Not absolute r/c pressure, diffuse decay, physical SPL or direct object-HRTF equivalence.'}


def tail_frames(value):
    room = value['work']['room_field']
    first,last = value['profile']['output_frames']
    count = room['held_final_tail_frames'] if last == value['work']['source_frames'] else 0
    if type(count) is not int or not 0 <= count <= MAX_TAIL_FRAMES:
        raise BalagError('Room field discarded-tail length is outside its declared bound.')
    return count


def tail_header(value):
    frames = tail_frames(value)
    first,last = value['profile']['output_frames']
    channels = len(value['decoder']['speakers'])
    return struct.pack('<8s6Q8x', b'BLGFRM01', value['work']['source_frames'], first, last, frames, channels, 48000)


def tail_info(path, value):
    count = tail_frames(value)
    speakers = [s['id'] for s in value['decoder']['speakers']]
    labels = ['W', 'Y', 'Z', 'X', *speakers, 'left-ear', 'right-ear']
    peaks = [0.]*len(labels)
    def observe(index, samples):
        for c,v in enumerate(samples):
            peaks[c] = max(peaks[c], abs(v))
    metadata = _inspect(path, tail_header(value), len(labels)*4, count, observe)
    if max(peaks) > 1e-7:
        raise BalagError('Room field/speaker/ear discarded tail exceeds1e-7; extend the canonical source.')
    return {**metadata, 'format': 'float32-little-endian-room-field-speaker-ear-tail-v1',
            'frames': count, 'source_first_frame': value['work']['source_frames'],
            'channels': len(labels), 'channel_labels': labels, 'channel_sample_peak': peaks,
            'canonical_ending_assessed': count > 0, 'header_bytes': 64}
