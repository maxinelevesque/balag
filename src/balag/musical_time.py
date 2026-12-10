"""Pure musical-time core for upcoming opt-in performance; not yet renderer wiring.

Knots interpolate seconds-per-quarter linearly, not BPM. Integrating gives a
quadratic beat→seconds map with a stable analytic inverse. Beyond the declared
piece end, the last tempo holds for release tails. Constant-tempo calls retain
the legacy beat*60/tempo arithmetic. No frames are rounded until frame_at().
"""

from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
import math

from .errors import BalagError
from .motifs import rational


def _number(value, label, low, high):
    if (
        type(value) not in (int, float, Fraction)
        or not low <= value <= high
        or not math.isfinite(float(value))
    ):
        raise BalagError(f"{label} must be finite within{low}..{high}.")
    return float(value)


@dataclass(frozen=True)
class MusicalTime:
    tempo: float
    length: float
    beats: tuple[float, ...]
    spq: tuple[float, ...]
    seconds: tuple[float, ...]
    constant: bool

    @classmethod
    def create(cls, tempo, length_quarters, points=None):
        bpm = _number(tempo, "Base tempo", 30, 300)
        length = _number(length_quarters, "Piece quarters", 1, 4096)
        if points is None:
            return cls(
                bpm, length, (0.0, length), (60 / bpm, 60 / bpm), (0.0, length * 60 / bpm), True
            )
        if not isinstance(points, list) or not 2 <= len(points) <= 256:
            raise BalagError("Tempo maps need2..256explicit start/end knots.")
        beats = []
        spq = []
        previous = None
        for point in points:
            if not isinstance(point, dict) or set(point) != {"at_q", "bpm"}:
                raise BalagError("Each tempo knot requires only exact at_q and bpm.")
            beat = rational(point["at_q"])
            tempo_point = _number(point["bpm"], "Tempo knot BPM", 30, 300)
            if not 0 <= beat <= length or (previous is not None and beat <= previous):
                raise BalagError("Tempo knots must be strictly increasing within the piece.")
            previous = beat
            beats.append(float(beat))
            spq.append(60 / tempo_point)
        if spq[0] != 60 / bpm:
            raise BalagError("The first tempo knot must equal the declared base tempo.")
        if beats[0] != 0 or beats[-1] != length:
            raise BalagError("Tempo maps require an explicit0quarter start and piece-end knot.")
        seconds = [0.0]
        for a, b, s0, s1 in zip(beats, beats[1:], spq, spq[1:]):
            seconds.append(seconds[-1] + (b - a) * (s0 + s1) / 2)
        return cls(bpm, length, tuple(beats), tuple(spq), tuple(seconds), False)

    def resolved(self):
        """Portable numerical backend binding; exact authored knots stay in source."""
        return {"contract": "musical-time-resolved-v1", "base_bpm": self.tempo,
                "length_quarters": self.length, "quarter_knots": list(self.beats),
                "seconds_per_quarter": list(self.spq), "constant": self.constant}

    @classmethod
    def from_resolved(cls, value):
        required = {"contract", "base_bpm", "length_quarters", "quarter_knots",
                    "seconds_per_quarter", "constant"}
        if (not isinstance(value, dict) or set(value) != required
                or value['contract'] != 'musical-time-resolved-v1'
                or type(value['constant']) is not bool):
            raise BalagError('Invalid resolved musical-time contract.')
        tempo = _number(value['base_bpm'], 'Resolved base BPM', 30, 300)
        length = _number(value['length_quarters'], 'Resolved piece quarters', 1, 4096)
        beats, spq = value['quarter_knots'], value['seconds_per_quarter']
        if (not isinstance(beats, list) or not isinstance(spq, list)
                or not 2 <= len(beats) <= 256 or len(beats) != len(spq)):
            raise BalagError('Resolved time needs matching2..256quarter/rate knots.')
        beats = tuple(_number(b, 'Resolved quarter knot', 0, length) for b in beats)
        spq = tuple(_number(s, 'Resolved seconds per quarter', 0.2, 2) for s in spq)
        if (beats[0] != 0 or beats[-1] != length or spq[0] != 60 / tempo
                or any(b <= a for a, b in zip(beats, beats[1:]))):
            raise BalagError('Resolved musical-time endpoints/order/base tempo disagree.')
        if value['constant']:
            if beats != (0, length) or spq != (60 / tempo, 60 / tempo):
                raise BalagError('Resolved constant time contradicts its knots.')
            seconds = (0.0, length * 60 / tempo)
        else:
            seconds = [0.0]
            for a, b, s0, s1 in zip(beats, beats[1:], spq, spq[1:]):
                seconds.append(seconds[-1] + (b - a) * (s0 + s1) / 2)
            seconds = tuple(seconds)
        return cls(tempo, length, beats, spq, seconds, value['constant'])

    @property
    def duration(self):
        return self.seconds[-1]

    def seconds_at(self, beat):
        beat = _number(beat, "Quarter position", 0, 8192)
        if self.constant:
            return beat * 60 / self.tempo
        if beat >= self.length:
            return self.duration + (beat - self.length) * self.spq[-1]
        index = bisect_right(self.beats, beat) - 1
        delta = beat - self.beats[index]
        slope = (self.spq[index + 1] - self.spq[index]) / (
            self.beats[index + 1] - self.beats[index]
        )
        return self.seconds[index] + self.spq[index] * delta + 0.5 * slope * delta * delta

    def beat_at(self, seconds):
        seconds = _number(seconds, "Seconds position", 0, self.seconds_at(8192))
        if seconds == self.seconds_at(8192):
            return 8192.0
        if self.constant:
            return seconds * self.tempo / 60
        if seconds >= self.duration:
            return self.length + (seconds - self.duration) / self.spq[-1]
        index = bisect_right(self.seconds, seconds) - 1
        delta = seconds - self.seconds[index]
        slope = (self.spq[index + 1] - self.spq[index]) / (
            self.beats[index + 1] - self.beats[index]
        )
        # Stable root of 0.5*slope*x²+spq*x-delta=0, including slope=0.
        discriminant = self.spq[index] ** 2 + 2 * slope * delta
        if discriminant <= 0:
            raise BalagError("Tempo inverse lost its positive derivative.")
        return self.beats[index] + 2 * delta / (self.spq[index] + math.sqrt(discriminant))

    def tempo_at(self, beat):
        beat = _number(beat, "Quarter position", 0, 8192)
        if self.constant:
            return self.tempo
        if beat >= self.length:
            return 60 / self.spq[-1]
        index = bisect_right(self.beats, beat) - 1
        fraction = (beat - self.beats[index]) / (self.beats[index + 1] - self.beats[index])
        return 60 / (self.spq[index] + fraction * (self.spq[index + 1] - self.spq[index]))

    def gate_seconds(self, onset_quarters, duration_quarters):
        _number(onset_quarters, "Gate onset quarters", 0, 8192)
        duration = _number(duration_quarters, "Gate quarters", 0, 4096)
        if duration <= 0:
            raise BalagError("Gate duration must be positive.")
        return self.seconds_at(onset_quarters + duration_quarters) - self.seconds_at(onset_quarters)

    def frame_at(self, beat, sample_rate):
        if type(sample_rate) is not int or not 8000 <= sample_rate <= 96000:
            raise BalagError("Frame conversion requires an integer8000..96000Hzsample rate.")
        return round(self.seconds_at(beat) * sample_rate)
