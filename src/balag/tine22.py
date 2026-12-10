"""Reduced struck tine/bar reference. Not yet a public source22 instrument.

The pickup is an idealized Gaussian flux observation, with voltage equal to
minus its discrete time derivative. The finite hammer pulse has a declared
impulse; no solved contact mechanics or hardware-clone accuracy is claimed.
"""

from dataclasses import asdict, dataclass
import math

from .errors import BalagError
from .mechanics22 import LinearMechanics, finite


@dataclass(frozen=True)
class TineParameters:
    frequency: float = 220
    tine_mass: float = .01
    bar_mass: float = .02
    bar_ratio: float = 3.1
    coupling: float = .12
    held_t60: float = 5
    released_t60: float = .12
    bar_t60: float = 3
    impulse: float = .003
    hammer_seconds: float = .001
    touch_exponent: float = 1.7
    flux: float = 1e-4
    gap: float = .001
    offset: float = .0007

    def validate(self):
        bounds = ((40, 2000), (.001, .1), (.001, .2), (1.05, 8), (0, 2),
                  (.01, 30), (.01, 30), (.01, 30), (1e-6, .01), (.0001, .005),
                  (.25, 4), (1e-7, .001), (.00025, .01), (-.004, .004))
        for (name, value), (lo, hi) in zip(asdict(self).items(), bounds):
            finite(value, lo, hi, name)
        if self.released_t60 > self.held_t60:
            raise BalagError("Tine key release must add mechanical damping.")

    def flux_at(self, q):
        x = (q - self.offset) / self.gap
        return self.flux * math.exp(-.5 * x * x)

    def system(self, rate, *, open_damper):
        self.validate()
        rate = finite(rate, 8000, 384000, "tine rate")
        a = 1 + self.coupling
        d = self.bar_ratio ** 2 + self.coupling * self.tine_mass / self.bar_mass
        b = -self.coupling * math.sqrt(self.tine_mass / self.bar_mass)
        disc = math.hypot(a - d, 2 * b)
        lo, hi = (a + d - disc) / 2, (a + d + disc) / 2
        omega = 2 * rate * math.tan(math.pi * self.frequency / rate) / math.sqrt(lo)
        if rate / math.pi * math.atan(omega * math.sqrt(hi) / (2 * rate)) > .35 * rate:
            raise BalagError("Tine upper mode exceeds the declared rate margin.")
        return LinearMechanics.create(
            [self.tine_mass, self.bar_mass],
            [omega / (2 * math.pi), omega * self.bar_ratio / (2 * math.pi)],
            [self.held_t60 if open_damper else self.released_t60, self.bar_t60],
            [(0, 1, self.coupling * self.tine_mass * omega ** 2)], rate=rate,
        )


class TinePair:
    def __init__(self, parameters, rate):
        self.parameters = parameters
        self.open = parameters.system(rate, open_damper=True)
        self.closed = parameters.system(rate, open_damper=False)
        self.rate = rate
        self.pulse_length = max(1, math.floor(parameters.hammer_seconds * rate + .5))
        self.q = (0., 0.)
        self.v = (0., 0.)
        self.previous_flux = parameters.flux_at(0)
        self.previous_strike = 0
        self.pulse_position = 0
        self.pulse_scale = 0.

    def step(self, strike, touch, key_down, pedal_down):
        if (type(strike) is not int or not self.previous_strike <= strike <= min(4096, self.previous_strike + 1)
                or type(key_down) is not bool or type(pedal_down) is not bool):
            raise BalagError("Invalid tine strike/key/pedal sequence.")
        touch = finite(touch, 0, 1, "touch")
        p = self.parameters
        if strike != self.previous_strike:
            self.pulse_scale = (p.impulse * touch ** p.touch_exponent * self.rate
                                * math.sin(math.pi / (2 * self.pulse_length)))
            self.pulse_position = 0
        self.previous_strike = strike
        force = 0.
        if self.pulse_position < self.pulse_length and self.pulse_scale != 0:
            force = self.pulse_scale * math.sin(math.pi * (self.pulse_position + .5) / self.pulse_length)
            self.pulse_position += 1
        system = self.open if key_down or pedal_down else self.closed
        self.q, self.v = system.step(self.q, self.v, [force, 0])
        flux = p.flux_at(self.q[0])
        voltage = -(flux - self.previous_flux) * self.rate
        self.previous_flux = flux
        energy = system.energy(self.q, self.v)
        finite(voltage, -100, 100, "pickup voltage")
        finite(energy, 0, 100, "tine energy")
        return (voltage, *self.q, energy, force)
