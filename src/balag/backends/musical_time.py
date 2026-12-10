"""Shared analytic inverse for scalar probes and control-rate musical clocks.

No DSP imports at module scope. Only the optional performed backend uses this;
the accepted source1–14 clocks retain their original lowering.
"""


def _clip(value, low, high):
    return min(max(value, low), high) if isinstance(value, (int, float)) else value.clip(low, high)


def beat_at_seconds(timeline, seconds):
    """Sum saturated inverse segments, then continue at the final held tempo."""
    if isinstance(seconds, (int, float)):
        return timeline.beat_at(max(0, seconds))
    if timeline.constant:
        return _clip(seconds, 0, 1e9) * timeline.tempo / 60
    beat = 0
    for first, last, s0, s1, start, end in zip(
            timeline.beats, timeline.beats[1:], timeline.spq, timeline.spq[1:],
            timeline.seconds, timeline.seconds[1:]):
        elapsed = _clip(seconds - start, 0, end - start)
        slope = (s1 - s0) / (last - first)
        # Stable root including slope=0, without selecting an out-of-domain root.
        beat += 2 * elapsed / (s0 + (s0 * s0 + 2 * slope * elapsed) ** 0.5)
    return beat + _clip(seconds - timeline.duration, 0, 1e9) / timeline.spq[-1]


def lfo_position(source, elapsed_seconds, onset_seconds, timeline):
    """Beat phase follows the project map; note origin subtracts onset phase.

    delay_seconds postpones the clock, with phase held before the delay. Held
    retuning does not reset elapsed_seconds or onset_seconds. Phrase-local score
    warps change attacks, not the common tempo map.
    """
    delay = source.get('delay_seconds', 0)
    if source['time_origin'] == 'project':
        clock = _clip(onset_seconds + elapsed_seconds - delay, 0, 1e9)
        quarters = beat_at_seconds(timeline, clock)
    else:
        clock = onset_seconds + _clip(elapsed_seconds - delay, 0, 1e9)
        quarters = beat_at_seconds(timeline, clock) - beat_at_seconds(timeline, onset_seconds)
    return quarters / source['period_beats'] + source.get('phase_cycles', 0)
