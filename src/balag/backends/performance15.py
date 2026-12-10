"""Raw-track lowering of explicit performed attacks/held pitch.

The optional performed-track capability supports ordinary source15 and all
existing instrument families. The no-plan backend path retains its behavior.
"""

import math
from ..errors import BalagError
from ..performance15 import TrackPerformance
from ..musical_time import MusicalTime


def validate_raw_plan(project, track, patch, plan):
    if (
        not isinstance(plan, TrackPerformance)
        or plan.source_id != project.identity
        or plan.track_id != track["id"]
    ):
        raise BalagError("Performed plan is stale or belongs to another source/track.")
    if not math.isfinite(plan.duration_seconds) or not 0 < plan.duration_seconds <= 6144:
        raise BalagError("Raw performance probe duration must be positive and at most6144seconds.")
    if (not isinstance(plan.musical_time, MusicalTime)
            or plan.duration_seconds != plan.musical_time.duration
            or plan.musical_time.length != project.config['bars'] * project.config['beats_per_bar']
            or plan.musical_time.tempo != project.config['tempo']):
        raise BalagError('Performed time geometry is stale or contradicts the project.')
    if project.config['schema_version'] >= 15 and plan.musical_time != project.musical_time:
        raise BalagError('Performed time map differs from ordinary source15 project time.')
    from ..performance15 import validate_connections
    if hasattr(plan,'connected'):
        if (project.config['schema_version'] < 21 or plan.connected.policy != track.get('voicing')
                or tuple(v.attack for v in plan.connected.voices) != plan.attacks
                or plan.connected.original.source_id != project.identity):
            raise BalagError('Connected allocation differs from its source/performed ownership.')
    validate_connections(patch, plan.attacks)
    return max((len(a.pitch_segments) for a in plan.attacks), default=0)


def pitch_controls(capacity):
    if not capacity:
        return {}
    controls = {"perf_segments": 1}
    for index in range(capacity):
        controls["perf_delta_" + str(index)] = 0
        controls["perf_seconds_" + str(index)] = 1
    return controls


def pitch_frequency(builder, ugens, capacity):
    # A bounded raw EnvGen vector with explicit segment count. Unused controls
    # are not stages, so short attacks don't jump to padding/default pitches.
    root = builder["frequency"].hz_to_midi()
    envelope = [root, builder["perf_segments"], -99, -99]
    for index in range(capacity):
        envelope.extend(
            [
                root + builder["perf_delta_" + str(index)],
                builder["perf_seconds_" + str(index)],
                1,
                0,
            ]
        )
    return ugens.EnvGen.ar(envelope=envelope, done_action=0).midi_to_hz()


def pitch_arguments(attack, capacity, sample_rate):
    if not capacity or not attack.pitch_segments:
        return {}
    result = {"perf_segments": len(attack.pitch_segments)}
    elapsed = 0.0
    last_frame = 0
    for index, segment in enumerate(attack.pitch_segments):
        elapsed += segment.seconds
        frame = round(elapsed * sample_rate)
        result["perf_delta_" + str(index)] = segment.target_midi - attack.midi
        result["perf_seconds_" + str(index)] = (frame - last_frame) / sample_rate
        last_frame = frame
    return result
