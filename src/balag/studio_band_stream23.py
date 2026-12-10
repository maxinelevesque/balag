"""Wet-only fixed-band filtering with explicit linked detector/gain state."""

from .errors import BalagError


class BandKernel:
    chunk_frames = 8192

    def __init__(self, effect, sample_rate, np, lfilter):
        self.effect, self.rate, self.np, self.lfilter = effect, sample_rate, np, lfilter
        self.audio_state = np.zeros((2, 2), dtype="float64")
        self.detector_state = np.zeros((2, 2), dtype="float64")
        self.envelope = 0.0
        self.next_frame = 0
        self.minimum_gain = float("inf")
        self.maximum_gain = -float("inf")
        self.total_gain = 0.0
        self.maximum_envelope = 0.0

    def process(self, block, start, detector=None):
        from .studio_stream23 import values

        np, e = self.np, self.effect
        if start != self.next_frame or not 1 <= len(block) <= self.chunk_frames:
            raise BalagError("Spectral kernel needs ordered bounded full-history chunks.")
        detector = block if detector is None else detector
        if detector.shape != block.shape or not np.isfinite(detector).all():
            raise BalagError("Spectral detector must be aligned finite stereo audio.")
        b, a = e["studio"]["b"], e["studio"]["a"]
        band, self.audio_state = self.lfilter(b, a, block, axis=0, zi=self.audio_state)
        detected, self.detector_state = self.lfilter(b, a, detector, axis=0, zi=self.detector_state)
        positions = np.arange(len(block), dtype="float64") + start
        target = np.max(np.abs(detected), axis=1)
        attack = np.exp(-1 / (values(e, "attack_seconds", positions, np) * self.rate))
        release = np.exp(-1 / (values(e, "release_seconds", positions, np) * self.rate))
        envelope = np.empty(len(block), dtype="float64")
        previous = self.envelope
        for i, t in enumerate(target):
            pole = attack[i] if t > previous else release[i]
            previous = float(t + pole * (previous - t))
            envelope[i] = previous
        self.envelope = previous
        dbfs = 20 * np.log10(np.maximum(envelope, 1e-8))
        amount = np.clip(
            (dbfs - values(e, "threshold_dbfs", positions, np))
            / values(e, "transition_db", positions, np),
            0,
            1,
        )
        gain = values(e, "gain_db", positions, np) + values(e, "range_db", positions, np) * amount
        delta = 10 ** (gain / 20) - 1
        wet = block.copy()
        active = delta != 0
        wet[active] += band[active] * delta[active, None]
        if not all(
            np.isfinite(v).all()
            for v in (band, detected, envelope, gain, wet, self.audio_state, self.detector_state)
        ):
            raise BalagError("Spectral processing produced nonfinite audio/state.")
        self.minimum_gain = min(self.minimum_gain, float(gain.min()))
        self.maximum_gain = max(self.maximum_gain, float(gain.max()))
        self.total_gain += float(gain.sum())
        self.maximum_envelope = max(self.maximum_envelope, float(envelope.max()))
        self.next_frame += len(block)
        return wet

    def summary(self):
        return {
            "processed_frames": self.next_frame,
            "state_bytes": int(self.audio_state.nbytes + self.detector_state.nbytes + 8),
            "minimum_gain_db": self.minimum_gain,
            "maximum_gain_db": self.maximum_gain,
            "mean_gain_db": self.total_gain / self.next_frame,
            "maximum_detector_envelope": self.maximum_envelope,
            "final_detector_envelope": self.envelope,
            "detector": (
                {"kind": "post_insert_track", "track": self.effect["sidechain_track"]}
                if "sidechain_track" in self.effect
                else {"kind": "stage_input"}
            ),
            "state": "separate_fixed_audio_and_detector_filters_linked_peak_attack_release",
        }
