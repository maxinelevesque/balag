"""Bounded full-IR overlap-add with explicit causal coefficient resampling."""

import hashlib
import io
import resource

from .errors import BalagError
from .studio_ir23 import BLOCK_FRAMES


class IRKernel:
    chunk_frames = BLOCK_FRAMES

    def __init__(self, effect, sample_rate, raw, np, sf):
        from scipy.fft import rfft, irfft
        from scipy.signal import firwin, upfirdn

        self.effect, self.np, self.rfft, self.irfft = effect, np, rfft, irfft
        material = effect["studio"]["material"]
        g = material["processing"]
        if g["output_rate"] != sample_rate:
            raise BalagError("IR kernel rate differs from its material conversion descriptor.")
        h, rate = sf.read(io.BytesIO(raw), dtype="float64", always_2d=True)
        source = material["source_geometry"]
        if (h.shape, rate) != (
            (source["frames"], source["channels"]),
            source["sample_rate"],
        ) or not np.isfinite(h).all():
            raise BalagError("Decoded IR differs from its finite bound geometry.")
        if h.shape[1] == 1:
            h = np.repeat(h, 2, axis=1)
        self.fir_sha256 = None
        if g["fir_taps"] > 1:
            factor = max(g["up"], g["down"])
            # Filter normalization is fixed coefficient design, independent of IR.
            fir = (
                firwin(g["fir_taps"], 1 / factor, window=("kaiser", 8.6), fs=2, scale=True)
                * g["down"]
            )
            self.fir_sha256 = hashlib.sha256(np.asarray(fir, dtype="<f8").tobytes()).hexdigest()
            h = upfirdn(fir, h, up=g["up"], down=g["down"], axis=0, mode="constant", cval=0)
        if h.shape != (g["converted_frames"], 2) or not np.isfinite(h).all():
            raise BalagError("Converted IR has unexpected finite support/geometry.")
        self.ir = h
        self.effective_sha256 = hashlib.sha256(np.asarray(h, dtype="<f8").tobytes()).hexdigest()
        self.identity = bool(
            np.all(h[0] == 1) and np.count_nonzero(h[1:]) == 0 and g["fir_taps"] == 1
        )
        self.nfft = g["fft_frames"]
        self.spectrum = (
            None if self.identity else rfft(h, n=self.nfft, axis=0, norm="backward", workers=1)
        )
        self.overlap = np.zeros((0 if self.identity else len(h) - 1, 2), dtype="float64")
        self.next_frame = 0

    def process(self, block, start):
        from .studio_stream23 import values

        np = self.np
        count = len(block)
        if start != self.next_frame or not 1 <= count <= self.chunk_frames:
            raise BalagError("IR kernel needs ordered bounded full-history chunks.")
        if self.identity:
            wet = block.copy()
        else:
            transformed = self.rfft(block, n=self.nfft, axis=0, norm="backward", workers=1)
            transformed *= self.spectrum
            full = self.irfft(transformed, n=self.nfft, axis=0, norm="backward", workers=1)[
                : count + len(self.ir) - 1
            ]
            full[: len(self.overlap)] += self.overlap
            wet = full[:count].copy()
            self.overlap = full[count : count + len(self.ir) - 1].copy()
        positions = np.arange(count, dtype="float64") + start
        wet *= 10 ** (values(self.effect, "ir_gain_db", positions, np) / 20)[:, None]
        if not np.isfinite(wet).all() or not np.isfinite(self.overlap).all():
            raise BalagError("IR convolution produced nonfinite audio/state.")
        self.next_frame += count
        return wet

    def summary(self):
        g = self.effect["studio"]["material"]["processing"]
        return {
            "processed_frames": self.next_frame,
            "source_ir_sha256": self.effect["studio"]["material"]["sha256"],
            "effective_ir_sha256": self.effective_sha256,
            "effective_ir_frames": len(self.ir),
            "effective_encoding": "stereo_interleaved_little_endian_float64",
            "resampling_fir_sha256": self.fir_sha256,
            "conversion": g,
            "literal_unit_impulse_identity": self.identity,
            "fft_frames": self.nfft,
            "persistent_array_bytes": int(
                self.ir.nbytes
                + self.overlap.nbytes
                + (self.spectrum.nbytes if self.spectrum is not None else 0)
            ),
            "array_shapes": {
                "ir": list(self.ir.shape),
                "overlap": list(self.overlap.shape),
                "spectrum": list(self.spectrum.shape) if self.spectrum is not None else None,
            },
            "process_peak_rss_bytes": int(
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
            ),
            "scope": "Persistent arrays and whole-process high-water RSS are different resource measurements.",
        }
