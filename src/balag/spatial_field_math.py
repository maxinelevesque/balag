"""Pure first-order ACN/SN3D field and bounded mode-matching decoder geometry."""

import math
import re

from .errors import BalagError
from .project import digest
from .spatial_geometry import vector, matrix

CHANNELS = ('W', 'Y', 'Z', 'X')
MAX_CONDITION = 10000


def basis(direction):
    """Unity-W SN3D, without Condon–Shortley phase; Xfront/Yleft/Zup."""
    x, y, z = vector(direction, 'field direction')
    length = math.hypot(x, y, z)
    if length < 1e-12:
        raise BalagError('A field direction must be nonzero.')
    return [1., y / length, z / length, x / length]


def rotate_to_head(coefficients, angles):
    """Rotate world field into head coordinates; W is invariant."""
    if (not isinstance(coefficients, list) or len(coefficients) != 4
            or any(type(x) not in (float, int) or not math.isfinite(x) or abs(x) > 1e6 for x in coefficients)):
        raise BalagError('A field rotation requires four finite bounded ACN coefficients.')
    rotation = matrix(angles)
    xyz = [coefficients[i] for i in (3, 1, 2)]
    local = [math.fsum(rotation[j][i] * xyz[j] for j in range(3)) for i in range(3)]
    return [float(coefficients[0]), local[1], local[2], local[0]]


def stereo_matrix(angles):
    """Head-relative mid/side diagnostic: L=(W+Y)/2, R=(W−Y)/2."""
    columns = [rotate_to_head([float(i == j) for i in range(4)], angles) for j in range(4)]
    return [[.5 * (column[0] + sign * column[1]) for column in columns] for sign in (1, -1)]


def _inverse(value):
    rows = [list(row) + [float(i == j) for j in range(4)] for i, row in enumerate(value)]
    for column in range(4):
        pivot = max(range(column, 4), key=lambda i: abs(rows[i][column]))
        if abs(rows[pivot][column]) < 1e-12:
            raise BalagError('Speaker directions must span all four first-order field components.')
        rows[column], rows[pivot] = rows[pivot], rows[column]
        scale = rows[column][column]
        rows[column] = [v / scale for v in rows[column]]
        for i in range(4):
            if i != column:
                gain = rows[i][column]
                rows[i] = [a - gain * b for a, b in zip(rows[i], rows[column])]
    return [row[4:] for row in rows]


def decoder(speakers):
    """Minimum-norm D=Bᵀ(BBᵀ)⁻¹; explicit gains, no perceptual optimization.

    B re-encodes speaker signals into unity-W SN3D coefficients. D therefore
    preserves those four algebraic components when followed by B. This is not
    a measurement of a physical playback room or equal-energy reproduction.
    """
    if not isinstance(speakers, list) or not 4 <= len(speakers) <= 16:
        raise BalagError('A first-order speaker decoder requires4..16declared speakers.')
    ids, directions, columns = set(), [], []
    for speaker in speakers:
        if (not isinstance(speaker, dict) or set(speaker) != {'id', 'direction'}
                or not isinstance(speaker['id'], str)
                or not re.fullmatch(r'[a-z][a-z0-9-]{0,47}', speaker['id']) or speaker['id'] in ids):
            raise BalagError('Speakers require unique bounded IDs and explicit directions.')
        ids.add(speaker['id'])
        encoded = basis(speaker['direction'])
        if any(max(abs(a-b) for a,b in zip(encoded, previous)) < 1e-9 for previous in columns):
            raise BalagError('Speaker directions must be distinct.')
        columns.append(encoded)
        directions.append({'id': speaker['id'], 'direction': [encoded[3], encoded[1], encoded[2]]})
    gram = [[math.fsum(c[i] * c[j] for c in columns) for j in range(4)] for i in range(4)]
    inverse = _inverse(gram)
    condition = max(sum(abs(v) for v in row) for row in gram) * max(sum(abs(v) for v in row) for row in inverse)
    if not math.isfinite(condition) or condition > MAX_CONDITION:
        raise BalagError('Speaker geometry exceeds the declared condition bound10000.')
    weights = [[math.fsum(c[k] * inverse[k][j] for k in range(4)) for j in range(4)] for c in columns]
    error = max(abs(math.fsum(c[i] * w[j] for c,w in zip(columns,weights)) - float(i == j))
                for i in range(4) for j in range(4))
    if error > 1e-10 or not all(math.isfinite(v) for row in weights for v in row):
        raise BalagError('Speaker decoder failed its explicit component-preservation bound.')
    value = {'contract': 'spatial-foa-mode-matching-v1', 'channel_order': list(CHANNELS), 'normalization': 'SN3D-unity-W',
             'speakers': directions, 'matrix_speaker_by_acn': weights, 'condition_infinity': condition,
             'component_roundtrip_maximum_error': error,
             'scope': 'Algebraic first-order mode matching; no bass management, room response or perceptual localization claim.'}
    return {**value, 'id': digest(value)}


def octahedral_layout():
    return [{'id': name, 'direction': direction} for name, direction in (
        ('front', [1, 0, 0]), ('left', [0, 1, 0]), ('up', [0, 0, 1]),
        ('back', [-1, 0, 0]), ('right', [0, -1, 0]), ('down', [0, 0, -1]))]


def cube_layout():
    # Elevation±35.264degrees fits the pinned KEMAR's measured−40..90range
    # at neutral head pitch/roll; every actual decode pose must still be checked.
    scale = 1 / math.sqrt(3)
    return [{'id': f'corner-{i}', 'direction': [x * scale, y * scale, z * scale]}
            for i, (x, y, z) in enumerate((
                (1,1,1), (1,1,-1), (1,-1,1), (1,-1,-1),
                (-1,1,1), (-1,1,-1), (-1,-1,1), (-1,-1,-1)))]
