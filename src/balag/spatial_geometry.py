"""Pure declared world/head coordinates; no renderer or numerical dependencies."""

import math

from .errors import BalagError

CONVENTION = "right-handed-x-forward-y-left-z-up-yaw-left-pitch-up-roll-right-ear-down-v1"


def vector(value, name="position"):
    if (
        not isinstance(value, list)
        or len(value) != 3
        or any(type(x) not in (int, float) or abs(x) > 10000 or not math.isfinite(x) for x in value)
    ):
        raise BalagError(f"Spatial {name} requires three finite numbers within±10000.")
    return [float(x) for x in value]


def orientation(value):
    if not isinstance(value, dict) or set(value) != {"yaw", "pitch", "roll"}:
        raise BalagError("Spatial orientation requires exactly yaw, pitch and roll in degrees.")
    if any(
        type(x) not in (int, float) or abs(x) > 360 or not math.isfinite(x) for x in value.values()
    ):
        raise BalagError("Spatial head angles must be finite degrees within±360.")
    return {k: float(value[k]) for k in ("yaw", "pitch", "roll")}


def matrix(angles):
    """Local-to-world Rz(yaw)Ry(-pitch)Rx(roll). Angles remain authored values."""
    a = orientation(angles)
    y, p, r = (math.radians(a[k]) for k in ("yaw", "pitch", "roll"))
    cy, sy, cp, sp, cr, sr = (
        math.cos(y),
        math.sin(y),
        math.cos(p),
        math.sin(p),
        math.cos(r),
        math.sin(r),
    )
    return [
        [cy * cp, -cy * sp * sr - sy * cr, -cy * sp * cr + sy * sr],
        [sy * cp, -sy * sp * sr + cy * cr, -sy * sp * cr - cy * sr],
        [sp, cp * sr, cp * cr],
    ]


def relative(source, listener, angles):
    source, listener = vector(source, "source position"), vector(listener, "listener position")
    delta = [x - y for x, y in zip(source, listener)]
    rotation = matrix(angles)
    local = [math.fsum(rotation[j][i] * delta[j] for j in range(3)) for i in range(3)]
    distance = math.hypot(*delta)
    if not 0.25 <= distance <= 50:
        raise BalagError("Spatial source/listener distance must be0.25..50meters.")
    horizontal = math.hypot(local[0], local[1])
    return {
        "head_vector_m": local,
        "distance_m": distance,
        "azimuth_degrees": math.degrees(math.atan2(local[1], local[0]))
        if horizontal > 1e-12
        else None,
        "elevation_degrees": math.degrees(math.atan2(local[2], horizontal)),
        "azimuth_unavailable_reason": "vertical_direction" if horizontal <= 1e-12 else None,
    }


def two_ear_paths(source, pose, receiver):
    """Diagnostic point receivers, with independent actual ear distances.

    Includes neither a head obstacle nor pinna response. This function predicts
    geometric paths; only a rendered probe can measure their actual delivery.
    """
    value = relative(source, pose["position_m"], pose["orientation_degrees"])
    local = value["head_vector_m"]
    result = {}
    for ear, sign in (("left", 1), ("right", -1)):
        d = math.sqrt(
            math.fsum(
                (local[i] - (sign * receiver["ear_spacing_m"] / 2 if i == 1 else 0)) ** 2
                for i in range(3)
            )
        )
        result[ear] = {
            "distance_m": d,
            "delay_seconds": d / receiver["speed_of_sound_m_s"],
            "gain": 1 / d,
        }
    return value | {
        "ear_paths": result,
        "predicted_itd_seconds_right_minus_left": result["right"]["delay_seconds"]
        - result["left"]["delay_seconds"],
    }
