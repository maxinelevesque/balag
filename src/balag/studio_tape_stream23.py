"""Wet-only bounded feedback kernel using the existing studio file processor."""

import math

from .errors import BalagError


class TapeKernel:
    def __init__(self, effect, sample_rate, np, lfilter):
        self.effect = effect
        self.np, self.lfilter = np, lfilter
        self.rate = sample_rate * effect["oversample"]
        geometry = effect["studio"]
        self.chunk_frames = geometry["chunk_frames"]
        self.history = np.zeros((geometry["ring_frames"], 2), dtype="float64")
        self.state = np.zeros((1, 2), dtype="float64")
        self.pole = geometry["damping_pole"]
        self.next_frame = 0

    def process(self, block, start):
        from .studio_stream23 import values

        np, effect = self.np, self.effect
        count = len(block)
        if start != self.next_frame or not 1 <= count <= self.chunk_frames:
            raise BalagError("Tape kernel needs ordered bounded complete-history chunks.")
        positions = np.arange(count, dtype="float64") + start
        seconds = positions / self.rate
        delay = np.full(count, effect["delay_seconds"], dtype="float64")
        for prefix in ("wow", "flutter"):
            delay += effect[prefix + "_depth_seconds"] * np.sin(
                2 * math.pi * (effect[prefix + "_hz"] * seconds + effect["phase_cycles"])
            )
        wanted = positions - delay * self.rate
        left = np.floor(wanted).astype("int64")
        fraction = wanted - left
        if np.any(left + 1 >= start) or np.any(left < start - len(self.history)):
            raise BalagError("Tape fractional reads must refer only to retained prior samples.")
        a, b = np.zeros_like(block), np.zeros_like(block)
        valid = left >= 0
        a[valid] = self.history[left[valid] % len(self.history)]
        valid = left + 1 >= 0
        b[valid] = self.history[(left[valid] + 1) % len(self.history)]
        delayed = a + (b - a) * fraction[:, None]
        wet, self.state = self.lfilter(
            [1 - self.pole], [1, -self.pole], delayed, axis=0, zi=self.state
        )
        output_positions = positions / effect["oversample"]
        feedback = values(effect, "feedback", output_positions, np)
        drive = 10 ** (values(effect, "drive_db", output_positions, np) / 20)
        write = np.tanh(drive[:, None] * (block + feedback[:, None] * wet)) / drive[:, None]
        if (
            not np.isfinite(write).all()
            or not np.isfinite(wet).all()
            or not np.isfinite(self.state).all()
        ):
            raise BalagError("Tape wet processing produced nonfinite state/audio.")
        indices = np.arange(start, start + count, dtype="int64") % len(self.history)
        self.history[indices] = write
        self.next_frame += count
        return wet

    def summary(self):
        return {
            "ring_frames": len(self.history),
            "chunk_frames": self.chunk_frames,
            "state_bytes": int(self.history.nbytes + self.state.nbytes),
            "processed_frames": self.next_frame,
            "feedback_state": "nonlinear_write_damped_fractional_read_independent_channels",
        }
