"""Dense scalar reference for up to three tine/bar blocks and a reciprocal body.

Production's32key native bank uses a scalar Schur complement. This independently
assembles the small full matrix for qualification; it is not an audio backend.
"""
from dataclasses import dataclass
import math

from .errors import BalagError
from .mechanics22 import LinearMechanics, factor, finite


@dataclass(frozen=True)
class BodyParameters:
    mass: float = .15
    frequency: float = 120
    t60: float = 1.2
    coupling: float = .002

    def validate(self):
        for value, low, high, name in ((self.mass, .01, 10, "body mass"),
                (self.frequency, 20, 2000, "body frequency"), (self.t60, .01, 30, "body T60"),
                (self.coupling, 0, .05, "body coupling")):
            finite(value, low, high, name)


class CoupledTineReference:
    def __init__(self, keys, body, rate):
        if not 1 <= len(keys) <= 3:
            raise BalagError("Dense bank oracle supports1..3keys; production uses bounded Schur blocks.")
        body.validate()
        self.rate = finite(rate, 8000, 384000, "bank rate")
        self.keys = tuple(keys)
        self.body = body
        n = 2 * len(keys) + 1
        self.mass = [0.] * n
        self.k = [[0.] * n for _ in range(n)]
        for i, p in enumerate(keys):
            s = p.system(rate, open_damper=True)
            self.mass[2*i:2*i+2] = s.mass
            for a in range(2):
                for b in range(2):
                    self.k[2*i+a][2*i+b] = s.stiffness[a][b]
            link = body.coupling * p.tine_mass * (2 * math.pi * p.frequency) ** 2
            self.k[2*i][2*i] += link
            self.k[2*i][-1] = self.k[-1][2*i] = -link
            self.k[-1][-1] += link
        self.mass[-1] = body.mass
        self.k[-1][-1] += body.mass * (2 * rate * math.tan(math.pi * body.frequency / rate)) ** 2
        self.q = (0.,) * n
        self.v = (0.,) * n
        self.strikes = [0] * len(keys)
        self.pulses = [0] * len(keys)
        self.scales = [0.] * len(keys)
        self.previous_flux = [p.flux_at(0) for p in keys]
        self.factors = {}

    def step(self, controls, pedal):
        if len(controls) != len(self.keys) or type(pedal) is not bool:
            raise BalagError("Invalid dense bank controls.")
        mask = tuple(bool(c[2] or pedal) for c in controls)
        if mask not in self.factors:
            d = []
            for p, opened in zip(self.keys, mask):
                d.extend((2*p.tine_mass*math.log(1000)/(p.held_t60 if opened else p.released_t60),
                          2*p.bar_mass*math.log(1000)/p.bar_t60))
            d.append(2*self.body.mass*math.log(1000)/self.body.t60)
            h = 1 / self.rate
            matrix = [[h*h*.25*k+(self.mass[i]+h*.5*d[i] if i == j else 0)
                       for j, k in enumerate(row)] for i, row in enumerate(self.k)]
            self.factors[mask] = LinearMechanics(tuple(self.mass), tuple(d),
                tuple(tuple(row) for row in self.k), factor(matrix), h)
        force = [0.] * len(self.mass)
        for i, (p, c) in enumerate(zip(self.keys, controls)):
            strike, touch, key_down = c
            if (type(strike) is not int or type(key_down) is not bool
                    or not self.strikes[i] <= strike <= min(4096, self.strikes[i]+1)):
                raise BalagError("Invalid dense bank strike/gate.")
            touch = finite(touch, 0, 1, "bank touch")
            length = max(1, math.floor(p.hammer_seconds*self.rate+.5))
            if strike != self.strikes[i]:
                self.strikes[i] = strike
                self.pulses[i] = 0
                self.scales[i] = p.impulse*touch**p.touch_exponent*self.rate*math.sin(math.pi/(2*length))
            if self.pulses[i] < length and self.scales[i] != 0:
                force[2*i] = self.scales[i]*math.sin(math.pi*(self.pulses[i]+.5)/length)
                self.pulses[i] += 1
        system = self.factors[mask]
        q, v = system.step(self.q, self.v, force)
        self.balance = system.balance(self.q, self.v, q, v, force)
        self.q, self.v = q, v
        voltage = []
        for i, p in enumerate(self.keys):
            flux = p.flux_at(q[2*i])
            voltage.append(-(flux-self.previous_flux[i])*self.rate)
            self.previous_flux[i] = flux
        return (*voltage, *(q[2*i] for i in range(len(self.keys))), q[-1], system.energy(q, v))
