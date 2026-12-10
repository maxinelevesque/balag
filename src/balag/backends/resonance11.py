"""Core resonator/pluck lowering; finite source envelopes bound voice lifetime."""

import math

REFERENCE_RATE = 24000


def modal(body, source, values, ugens, rate, *, continuous_input):
    def resolve(value):
        return values[value] if isinstance(value, str) else value

    fundamental = values["$frequency"] * resolve(body.get("tuning_ratio", 1))
    decay = resolve(body.get("decay_scale", 1))
    signal = sum(
        ugens.Ringz.ar(
            source=source,
            frequency=(fundamental * mode["ratio"]).clip(0.1, rate * 0.45),
            decay_time=mode["decay_seconds"] * decay,
        )
        * mode["level"]
        * (fundamental * mode["ratio"] <= rate * 0.45)
        for mode in body["modes"]
    )
    # The core modal response is single-impulse normalized; continuous/burst
    # input otherwise grows with processing rate. Reference normalization is
    # explicit, and impulse excitation retains its independent convention.
    normalization = REFERENCE_RATE / rate if continuous_input else 1
    return signal * resolve(body.get("gain", 0.5)) * normalization


def lower(patch, builder, values, ugens, Envelope, rate):
    def resolve(value):
        return values[value] if isinstance(value, str) else value

    excitation, model = patch["excitation"], patch["resonator"]
    kind = excitation["kind"]
    if kind == "impulse":
        source = ugens.Impulse.ar(frequency=0, phase=0)
    else:
        source = (
            ugens.WhiteNoise.ar()
            if kind == "noise"
            else ugens.PlayBuf.ar(
                channel_count=1,
                buffer_id=builder["buffer_id"],
                rate=ugens.BufRateScale.kr(buffer_id=builder["buffer_id"]),
                loop=0,
            )
        )
        burst = ugens.EnvGen.ar(
            envelope=Envelope(
                amplitudes=[1, 0], durations=[resolve(excitation["seconds"])], curves=[-4]
            ),
            done_action=0,
        )
        cutoff = resolve(excitation.get("cutoff_hz", 10000))
        cutoff = (
            min(cutoff, rate * 0.45)
            if isinstance(cutoff, (float, int))
            else cutoff.clip(20, rate * 0.45)
        )
        source = ugens.LPF.ar(source=source, frequency=cutoff) * burst
    source *= resolve(excitation["level"]) * builder["touch"] ** excitation.get("touch_curve", 1)
    if model["kind"] == "modal":
        return modal(model, source, values, ugens, rate, continuous_input=kind != "impulse")
    frequency = (values["$frequency"] * resolve(model.get("tuning_ratio", 1))).clip(20, rate * 0.25)
    coefficient = resolve(model["damping"])
    omega = frequency * (2 * math.pi / rate)
    # Compensate the loop filter's phase delay at the requested fundamental.
    phase_delay = ((coefficient * omega.sin()) / (1 - coefficient * omega.cos())).atan() / omega
    signal = ugens.Pluck.ar(
        source=source,
        trigger=1,
        maximum_delay_time=0.1,
        delay_time=(rate / frequency - phase_delay) / rate,
        decay_time=resolve(model["decay_seconds"]),
        coefficient=coefficient,
    )
    return ugens.LeakDC.ar(source=signal) * resolve(model.get("gain", 0.5))


def processors(patch, signal, values, ugens, rate):
    for body in patch.get("body_processors", []):
        wet = body.get("wet", 1)
        response = modal(body, signal, values, ugens, rate, continuous_input=True)
        signal = signal * (1 - wet) + response * wet
    return signal
