"""Core granular lowering; source semantics live outside this engine module."""

from ..project import digest

COUNTER_PERIOD = 1048573


def event_seeds(event_seed, patch_seed):
    return {
        "grain_seed_" + name: int(digest(["granular-v1", event_seed, patch_seed, name])[:6], 16) % 8388608
        for name in ("position", "pitch", "pan")
    }


def lower(patch, builder, values, ugens):
    from supriya.ugens.core import UGen, param, ugen

    # Core engine unit absent from the pinned Supriya catalog. This backend-only
    # wrapper counts real triggers, including phase-preserving density changes.
    @ugen(ar=True)
    class PulseCount(UGen):
        trigger = param(0)
        reset = param(0)

    def resolve(value):
        return values[value] if isinstance(value, str) else value

    from ..granular13 import BOUNDS

    spec = patch["granular"]
    control = {key: resolve(spec.get(key, default)) for key, (_, _, _, default) in BOUNDS.items()}
    trigger = ugens.Impulse.ar(frequency=control["density_hz"], phase=0) * (builder["gate"] > 0)
    counter = PulseCount.ar(trigger=trigger, reset=0) % COUNTER_PERIOD
    streams = {
        name: ugens.Hasher.ar(source=counter + builder["grain_seed_" + name])
        for name in ("position", "pitch", "pan")
    }
    scan = ugens.Sweep.ar(trigger=0, rate=control["scan_cycles_per_second"])
    position = (control["position"] + scan + streams["position"] * control["position_spread"]) % 1
    rate = (
        values["$frequency"]
        / spec["root_frequency_hz"]
        * control["pitch_ratio"]
        * (2 ** (streams["pitch"] * control["pitch_spread_semitones"] / 12))
    ).clip(1 / 64, 64)
    # GrainBuf already multiplies by buffer sample-rate/server-rate internally.
    return ugens.GrainBuf.ar(
        channel_count=spec.get("output_channels", 1),
        trigger=trigger,
        duration=control["duration_seconds"],
        buffer_id=builder["buffer_id"],
        rate=rate,
        position=position,
        interpolate=2 if spec.get("interpolation", "cubic") == "linear" else 4,
        pan=streams["pan"] * control["pan_spread"],
        envelope_buffer_id=-1,
        maximum_overlap=spec["max_grains"],
    ) * control["gain"]
