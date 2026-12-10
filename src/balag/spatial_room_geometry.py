"""Pure first-order specular shoebox paths; no receiver filtering or DSP."""

from copy import deepcopy
import math

from .errors import BalagError
from .project import fields, number
from .spatial_geometry import vector

WALLS = ("x-min", "x-max", "y-min", "y-max", "z-min", "z-max")


def normalize_room(value):
    keys = ("kind", "minimum_m", "maximum_m", "speed_of_sound_m_s", "wall_energy_absorption")
    fields(value, keys, keys, "early room")
    if value["kind"] != "shoebox_early_v1":
        raise BalagError("Initial room geometry requires shoebox_early_v1.")
    low, high = vector(value["minimum_m"]), vector(value["maximum_m"])
    if any(abs(x) > 1000 for x in low + high) or any(not 1 <= b - a <= 20 for a, b in zip(low, high)):
        raise BalagError("Room corners must be within±1000m with each dimension1..20m.")
    speed = number(value["speed_of_sound_m_s"], "room speed of sound", 300, 360)
    material = value["wall_energy_absorption"]
    fields(material, WALLS, WALLS, "room wall energy absorption")
    for name, coefficient in material.items():
        number(coefficient, "energy absorption " + name, 0, 1)
    return {"kind": "shoebox_early_v1", "minimum_m": low, "maximum_m": high,
            "speed_of_sound_m_s": speed, "wall_energy_absorption": deepcopy(material)}


def trace(source, listener, room):
    """Direct plus six image-source paths; preserve each arrival direction."""
    room = normalize_room(room)
    source, listener = vector(source), vector(listener)
    low, high = room["minimum_m"], room["maximum_m"]
    if any(x - a < .25 or b - x < .25 for point in (source, listener) for x, a, b in zip(point, low, high)):
        raise BalagError("Early-room source/listener need at least0.25m clearance from every wall.")
    direct_distance = math.dist(source, listener)
    if not .25 <= direct_distance <= 50:
        raise BalagError("Early-room direct distance must be0.25..50m.")
    result = []
    for name in ("direct", *WALLS):
        image, bounce = list(source), None
        reflection = 1.0
        if name != "direct":
            axis = "xyz".index(name[0])
            wall = low[axis] if name.endswith("min") else high[axis]
            image[axis] = 2 * wall - source[axis]
            delta = [a - b for a, b in zip(image, listener)]
            fraction = (wall - listener[axis]) / delta[axis]
            bounce = [a + fraction * b for a, b in zip(listener, delta)]
            bounce[axis] = wall
            reflection = math.sqrt(1 - room["wall_energy_absorption"][name])
        distance = math.dist(image, listener)
        if not .25 <= distance <= 50:
            raise BalagError("Early reflection distance exceeds0.25..50m.")
        result.append({
            "id": name, "order": 0 if name == "direct" else 1,
            "image_source_m": image, "reflection_point_m": bounce,
            "arrival_world_direction_unit": [(a - b) / distance for a, b in zip(image, listener)],
            "distance_m": distance, "direct_distance_m": direct_distance,
            "geometric_flight_seconds": distance / room["speed_of_sound_m_s"],
            "direct_referenced_excess_flight_seconds": (distance - direct_distance) / room["speed_of_sound_m_s"],
            "pressure_reflection_coefficient": reflection, "gain": reflection / distance,
            "active": reflection != 0,
        })
    return result
