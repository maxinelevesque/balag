"""Core-UGen operator PM; previous-raw-sample feedback only on input-free roots."""

from functools import lru_cache

from ..operators10 import routing
from .expression9 import segment_envelope


@lru_cache(maxsize=1)
def feedback_class():
    from supriya.ugens.core import UGen, param, ugen

    @ugen(ar=True, kr=True, is_pure=True)
    class SinOscFB(UGen):
        frequency = param(440.0)
        feedback = param(0.0)

    return SinOscFB


def lower(patch, builder, values, ugens, Envelope, *, key_frequency=None):
    compiled = routing(patch)
    operators = {op["id"]: op for op in patch["operators"]}
    signals = {}

    def resolve(value):
        return values[value] if isinstance(value, str) else value

    for name in compiled["evaluation_order"]:
        op = operators[name]
        tune = op["tuning"]
        frequency = resolve(tune["value"]) * (
            values["$frequency"] if tune["mode"] == "ratio" else 1
        )
        frequency *= 2 ** (resolve(op.get("detune_cents", 0)) / 1200)
        env = patch["envelopes"][op["envelope"]]
        envelope = ugens.EnvGen.ar(
            envelope=segment_envelope(env, Envelope),
            gate=builder["gate"] if env["gate"] == "note" else 1,
            done_action=0,
        )
        response = op.get("touch", {})
        floor, curve = response.get("floor", 1), response.get("curve", 1)
        gain = resolve(op["level"]) * (floor + (1 - floor) * builder["touch"] ** curve)
        key = op.get("key_scale")
        if key:
            midi = ((builder["frequency"] if key_frequency is None else key_frequency) / 440).log2() * 12 + 69
            low = (key["breakpoint_midi"] - midi).clip(0, 127) / 12
            high = (midi - key["breakpoint_midi"]).clip(0, 127) / 12
            decibels = low * key.get("low_db_per_octave", 0) + high * key.get(
                "high_db_per_octave", 0
            )
            gain *= 10 ** (decibels / 20)
        feedback = op.get("feedback_radians", 0)
        maximum = (
            patch["parameters"][feedback.removeprefix("$param:")]["max"]
            if isinstance(feedback, str)
            else feedback
        )
        if maximum > 0:
            oscillator = feedback_class().ar(frequency=frequency, feedback=resolve(feedback))
        else:
            phase = sum(
                signals[link["source"]] * resolve(link["index_radians"])
                for link in compiled["links"]
                if link["target"] == name
            )
            oscillator = ugens.SinOsc.ar(frequency=frequency, phase=phase)
        signals[name] = oscillator * envelope * gain
    return sum(signals[c["operator"]] * c["gain"] for c in compiled["carriers"])
