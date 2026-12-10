"""Reduced linear mechanics reference for Phase4; no source/renderer integration.

Coordinates/metres, velocity/metres-second, mass/kg, stiffness/N-m, damping/kg-s.
Implicit midpoint's fixed-coefficient energy balance is checked, not assumed to
extend to state resets, coefficient modulation or nonlinear contact forces.
"""

from dataclasses import dataclass
import math

from .errors import BalagError


def finite(value, low, high, label):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise BalagError("Reduced mechanics: invalid " + label)
    return float(value)


def multiply(matrix, vector):
    return tuple(sum(a * b for a, b in zip(row, vector)) for row in matrix)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def factor(matrix):
    n = len(matrix)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            value = matrix[i][j] - sum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                if not value > 0 or not math.isfinite(value):
                    raise BalagError(
                        "Reduced mechanics: midpoint matrix is not finite positive definite."
                    )
                lower[i][j] = math.sqrt(value)
            else:
                lower[i][j] = value / lower[j][j]
    return tuple(tuple(row) for row in lower)


def solve(lower, rhs):
    n = len(rhs)
    y = [0.0] * n
    x = [0.0] * n
    for i in range(n):
        y[i] = (rhs[i] - sum(lower[i][j] * y[j] for j in range(i))) / lower[i][i]
    for i in reversed(range(n)):
        x[i] = (y[i] - sum(lower[j][i] * x[j] for j in range(i + 1, n))) / lower[i][i]
    return tuple(x)


@dataclass(frozen=True)
class LinearMechanics:
    mass: tuple
    damping: tuple
    stiffness: tuple
    lower: tuple
    dt: float

    @classmethod
    def create(cls, masses, frequencies_hz, t60_seconds, links, *, rate):
        if (
            not isinstance(masses, (tuple, list))
            or not 1 <= len(masses) <= 8
            or not isinstance(frequencies_hz, (tuple, list))
            or len(frequencies_hz) != len(masses)
            or not isinstance(t60_seconds, (tuple, list))
            or len(t60_seconds) != len(masses)
            or not isinstance(links, (tuple, list))
            or len(links) > 28
        ):
            raise BalagError("Reduced mechanics requires1..8coordinates and at most28links.")
        rate = finite(rate, 8000, 384000, "integration rate")
        mass = tuple(finite(x, 1e-6, 1000, "mass/kg") for x in masses)
        frequencies = tuple(finite(x, 0, 40000, "ground frequency/Hz") for x in frequencies_hz)
        # None is the explicit undamped reference case; no divide-by-infinity.
        damping = tuple(
            0.0 if t is None else 2 * m * math.log(1000) / finite(t, 0.001, 120, "T60/seconds")
            for m, t in zip(mass, t60_seconds)
        )
        n = len(mass)
        stiffness = [[0.0] * n for _ in range(n)]
        for i in range(n):
            stiffness[i][i] = mass[i] * (2 * math.pi * frequencies[i]) ** 2
        seen = set()
        for link in links:
            if not isinstance(link, (tuple, list)) or len(link) != 3:
                raise BalagError(
                    "Reduced mechanics link is [coordinate,coordinate,stiffness_N_per_m]."
                )
            a, b, k = link
            if type(a) is not int or type(b) is not int or not 0 <= a < b < n or (a, b) in seen:
                raise BalagError("Reduced mechanics links need distinct ordered coordinate pairs.")
            seen.add((a, b))
            k = finite(k, 0, 1e10, "coupling stiffness/N-m")
            stiffness[a][a] += k
            stiffness[b][b] += k
            stiffness[a][b] -= k
            stiffness[b][a] -= k
        dt = 1 / rate
        matrix = [
            [
                dt * dt * 0.25 * stiffness[i][j]
                + (mass[i] + dt * 0.5 * damping[i] if i == j else 0.0)
                for j in range(n)
            ]
            for i in range(n)
        ]
        return cls(mass, damping, tuple(tuple(row) for row in stiffness), factor(matrix), dt)

    def vector(self, values, label, limit):
        if not isinstance(values, (tuple, list)) or len(values) != len(self.mass):
            raise BalagError("Reduced mechanics: vector geometry differs.")
        return tuple(finite(v, -limit, limit, label) for v in values)

    def energy(self, q, v):
        q = self.vector(q, "displacement/metres", 1e6)
        v = self.vector(v, "velocity/metres-second", 1e9)
        return 0.5 * (
            sum(m * x * x for m, x in zip(self.mass, v)) + dot(q, multiply(self.stiffness, q))
        )

    def step(self, q, v, force):
        q = self.vector(q, "displacement/metres", 1e6)
        v = self.vector(v, "velocity/metres-second", 1e9)
        force = self.vector(force, "force/newtons", 1e6)
        kq = multiply(self.stiffness, q)
        kv = multiply(self.stiffness, v)
        h = self.dt
        rhs = tuple(
            (m - h * 0.5 * d) * x - h * h * 0.25 * kvel - h * kpos + h * f
            for m, d, x, kvel, kpos, f in zip(self.mass, self.damping, v, kv, kq, force)
        )
        velocity = solve(self.lower, rhs)
        coordinate = tuple(x + h * 0.5 * (a + b) for x, a, b in zip(q, v, velocity))
        return self.vector(coordinate, "result displacement", 1e6), self.vector(
            velocity, "result velocity", 1e9
        )

    def balance(self, q, v, next_q, next_v, force):
        force = self.vector(force, "force/newtons", 1e6)
        mean = tuple((a + b) * 0.5 for a, b in zip(v, next_v))
        work = self.dt * dot(mean, force)
        loss = self.dt * sum(d * x * x for d, x in zip(self.damping, mean))
        change = self.energy(next_q, next_v) - self.energy(q, v)
        return {
            "energy_change_j": change,
            "input_work_j": work,
            "dissipation_j": loss,
            "residual_j": change - work + loss,
        }
