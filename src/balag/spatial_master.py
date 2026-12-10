"""Explicit 5.1/7.1.4 linked master with portable original-clock binary64 state.

Separate from canonical stereo mastering and unmastered field coefficients.
Only the worker entry processes PCM; profile/state/math inspection is pure.
"""

from copy import deepcopy
import hashlib
import math
from pathlib import Path

from .errors import BalagError
from .project import digest

CHANNELS = ["FL", "FR", "FC", "LFE", "SL", "SR"]
IMMERSIVE_CHANNELS = ["FL", "FR", "FC", "LFE", "SL", "SR", "RL", "RR", "TFL", "TFR", "TRL", "TRR"]
MAINS = (0, 1, 2, 4, 5)
MAX_FRAMES = 28800000
BLOCK_FRAMES = 8192
BOUNDS = {"pre_gain_db": (-24, 48), "highpass_hz": (10, 200),
          "threshold_dbfs": (-60, 0), "ratio": (1, 12), "knee_db": (0, 24),
          "attack_seconds": (.0001, 1), "release_seconds": (.001, 5),
          "drive_db": (0, 24), "saturation_output_gain_db": (-24, 0), "post_gain_db": (-24, 12)}
POLICY = {
    "stage": "after-world-field-decode-and-final-5.1-fold-before-codecs-and-headphone-receiver-v1",
    "source_master_gain": "already-in-processed-sources-do-not-repeat",
    "filter": "per-main-RBJ-Butterworth-highpass-transposed-DFII-binary64-v1",
    "detector": "maximum-absolute-filtered-main-sample-peak-onepole-attack-release-v1",
    "link": "one-common-soft-knee-gain-applied-to-all-five-mains-v1",
    "saturation": "per-main-tanh-after-linked-gain-no-oversampling-v1",
    "lfe": "require-input-digital-silence-output-positive-zero-excluded-from-detector-v1",
    "clock": "original-project-zero-only-or-exact-bound-checkpoint-v1",
    "state": "selected-pose-bound-binary64-JSON-roundtrip-state-between-arbitrary-blocks-v2",
    "quantization": "input-float32-to-binary64-filter-detector-gain-tanh-round-once-to-float32-v1",
}


def default_profile():
    return {"schema_version": 1, "id": "honey-linked-spatial-master",
            "pre_gain_db": 0, "highpass_hz": 26, "threshold_dbfs": -10,
            "ratio": 1.6, "knee_db": 6, "attack_seconds": .03, "release_seconds": .2,
            "drive_db": 0, "saturation_output_gain_db": -2.5, "post_gain_db": 0}


def immersive_profile():
    return {**default_profile(), "schema_version": 2, "speaker_layout": "7.1.4"}


def channels(profile=None):
    return IMMERSIVE_CHANNELS[:] if profile is not None and profile.get("schema_version") == 2 else CHANNELS[:]


def policy(profile):
    if profile["schema_version"] == 1:
        return deepcopy(POLICY)
    return {**POLICY,
            "stage": "after-world-field-decode-to-7.1.4-before-codecs-v1",
            "link": "one-common-soft-knee-gain-applied-to-all-eleven-mains-v1",
            "state": "selected-pose-and-7.1.4-layout-bound-binary64-JSON-v3"}


def normalize(value):
    import re
    version = value.get("schema_version") if isinstance(value, dict) else None
    expected = immersive_profile() if version == 2 else default_profile()
    if (not isinstance(value, dict) or set(value) != set(expected)
            or type(version) is not int or version not in (1, 2)
            or (version == 2 and value["speaker_layout"] != "7.1.4")
            or not isinstance(value["id"], str) or re.fullmatch(r"[a-z][a-z0-9-]{0,47}", value["id"]) is None):
        raise BalagError("Spatial master requires its explicit closed version1profile.")
    for field, (low, high) in BOUNDS.items():
        if type(value[field]) not in (int, float) or not math.isfinite(value[field]) or not low <= value[field] <= high:
            raise BalagError("Spatial master field out of bounds: " + field)
    return deepcopy(value)


def layout(profile=None):
    from .spatial_surround import field_matrix
    if profile is not None and profile["schema_version"] == 2:
        from .spatial_speaker_delivery import layout as speakers
        from .spatial_field_math import decoder
        rows = iter(decoder(speakers())["matrix_speaker_by_acn"])
        value = {"kind": "world-7.1.4-mode-match-without-fold-v1", "channels": channels(profile),
                 "matrix_12_by_acn": [[0.0]*4 if i == 3 else next(rows) for i in range(12)],
                 "lfe": "digital-silence-v1"}
        return {**value, "id": digest(value)}
    value = {"kind": "world-7.1.4-mode-match-and-601-fold-to-5.1-v1", "channels": CHANNELS[:],
             "matrix_6_by_acn": field_matrix(0), "lfe": "digital-silence-v1"}
    return {**value, "id": digest(value)}


def implementation():
    names = ("spatial_master.py", "spatial_surround.py", "spatial_field_math.py", "spatial_speaker_delivery.py",
             "kernels.py")
    files = {n: hashlib.sha256((Path(__file__).parent / n).read_bytes()).hexdigest() for n in names}
    return {"contract": "spatial-linked-master-implementation-v2", "files_sha256": files, "id": digest(files)}


def binding(value, profile=None):
    import re
    if (not isinstance(value, dict) or set(value) != {"source_id", "scene_id", "layout_id", "pose_id"}
            or any(not isinstance(value[k], str) or re.fullmatch(r"[a-f0-9]{64}", value[k]) is None
                   for k in ("source_id", "scene_id", "layout_id"))
            or not isinstance(value["pose_id"], str) or re.fullmatch(r"[a-z][a-z0-9-]{0,47}", value["pose_id"]) is None
            or value["layout_id"] != layout(profile)["id"]):
        raise BalagError("Spatial master state requires exact source/scene/selected-pose/final-layout bindings.")
    return deepcopy(value)


def initial_state(profile, source):
    profile = normalize(profile)
    source = binding(source, profile)
    value = {"contract": "spatial-linked-master-state-v3" if profile["schema_version"] == 2 else "spatial-linked-master-state-v2", "implementation_id": implementation()["id"],
             "profile_id": digest(profile), "binding": source,
             "next_original_frame": 0, "history_original_frames": [0, 0],
             "highpass_state": [[0.0, 0.0] for _ in channels(profile)], "envelope": 0.0,
             "statistics": {"frames": 0, "maximum_reduction_db": 0.0,
                            "maximum_input_sample_peak": 0.0, "maximum_output_sample_peak": 0.0}}
    return {**value, "id": digest(value)}


def validate_state(value, profile, source, *, expected_implementation_id=None):
    try:
        return _validate_state(value, profile, source, expected_implementation_id=expected_implementation_id)
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise BalagError("Invalid spatial master checkpoint shape or finite state.") from error


def _validate_state(value, profile, source, *, expected_implementation_id=None):
    import re
    profile = normalize(profile)
    source = binding(source, profile)
    expected = implementation()["id"] if expected_implementation_id is None else expected_implementation_id
    if not isinstance(expected, str) or re.fullmatch(r"[a-f0-9]{64}", expected) is None:
        raise BalagError("Spatial master inspection requires an explicit implementation SHA256.")
    if (not isinstance(value, dict) or set(value) != set(initial_state(profile, source))
            or value.get("id") != digest({k: v for k, v in value.items() if k != "id"})
            or value["contract"] != initial_state(profile, source)["contract"]
            or value["implementation_id"] != expected or value["profile_id"] != digest(profile)
            or value["binding"] != source or type(value["next_original_frame"]) is not int
            or not 0 <= value["next_original_frame"] <= MAX_FRAMES
            or not isinstance(value["history_original_frames"], list) or len(value["history_original_frames"]) != 2
            or any(type(f) is not int for f in value["history_original_frames"])
            or value["history_original_frames"] != [0, value["next_original_frame"]]):
        raise BalagError("Spatial master checkpoint source/profile/implementation/original history differs.")
    filters = value["highpass_state"]
    if (not isinstance(filters, list) or len(filters) != len(channels(profile))
            or any(not isinstance(row, list) or len(row) != 2
                   or any(type(x) not in (int, float) or not math.isfinite(x) or abs(x) > 1e12 for x in row) for row in filters)
            or filters[3] != [0, 0] or type(value["envelope"]) not in (int, float)
            or not math.isfinite(value["envelope"]) or not 0 <= value["envelope"] <= 1e12):
        raise BalagError("Spatial master checkpoint has invalid filter/detector state.")
    stats = value["statistics"]
    if (not isinstance(stats, dict) or set(stats) != set(initial_state(profile, source)["statistics"])
            or type(stats["frames"]) is not int or stats["frames"] != value["next_original_frame"]
            or any(type(stats[k]) not in (int, float) or not math.isfinite(stats[k]) or not 0 <= stats[k] <= 1e12
                   for k in stats if k != "frames")
            or stats["maximum_output_sample_peak"] >= 10**(-1/20)):
        raise BalagError("Spatial master checkpoint statistics/clock/headroom differ.")
    return deepcopy(value)


def reduction_db(envelope, threshold, ratio, knee):
    """Scalar soft-knee law, matching the declared linked compressor semantics."""
    over = 20 * math.log10(max(envelope, 1e-8)) - threshold
    slope = 1 / ratio - 1
    if knee > 0 and -knee/2 < over < knee/2:
        return slope * (over + knee/2)**2 / (2*knee)
    return slope * max(over, 0)


def highpass_coefficients(frequency):
    omega = 2 * math.pi * frequency / 48000
    cosine, alpha = math.cos(omega), math.sin(omega) / math.sqrt(2)
    divisor = 1 + alpha
    return ([(1+cosine)/2/divisor, -(1+cosine)/divisor, (1+cosine)/2/divisor],
            [1.0, -2*cosine/divisor, (1-alpha)/divisor])


class SpatialMaster:
    """Worker-only bounded PCM stream. Failed blocks never advance the state."""

    def __init__(self, profile, source, *, state=None):
        from .spatial_binaural import _guard
        _guard()  # Before input inspection or any PCM processing.
        self._profile = normalize(profile)
        self._binding = binding(source, self._profile)
        self._state = (initial_state(self._profile, self._binding) if state is None
                       else validate_state(state, self._profile, self._binding))

    def checkpoint(self):
        return deepcopy(self._state)

    def process_block(self, raw, *, first_original_frame):
        from .spatial_binaural import _guard
        _guard()
        count = len(channels(self._profile))
        stride = count*4
        mains = MAINS if count == 6 else tuple(i for i in range(count) if i != 3)
        if (type(first_original_frame) is not int or first_original_frame != self._state["next_original_frame"]
                or not isinstance(raw, bytes) or not raw or len(raw) % stride or len(raw) > BLOCK_FRAMES * stride
                or first_original_frame + len(raw)//stride > MAX_FRAMES):
            raise BalagError("Spatial master block requires bounded contiguous original-clock final-layout float32 PCM.")
        p, state = self._profile, deepcopy(self._state)
        filters, stats = state["highpass_state"], state["statistics"]
        b, a = highpass_coefficients(p["highpass_hz"])
        pre = 10**(p["pre_gain_db"]/20)
        drive = 10**(p["drive_db"]/20)
        output_gain = 10**((p["saturation_output_gain_db"]+p["post_gain_db"])/20)
        attack = math.exp(-1/(p["attack_seconds"]*48000))
        release = math.exp(-1/(p["release_seconds"]*48000))
        from .kernels import master_block
        keys = ("maximum_input_sample_peak", "maximum_output_sample_peak", "maximum_reduction_db")
        status, output, updated, envelope, peaks = master_block(
            raw, count, mains, b, a, (pre, drive, output_gain, attack, release, p["threshold_dbfs"], p["ratio"],
                                      p["knee_db"], 10**(-1/20)),
            filters, state["envelope"], [stats[k] for k in keys])
        if status == 1:
            raise BalagError("Spatial master requires finite input with exactly silent LFE.")
        if status:
            raise BalagError("Spatial master output exceeds the fixed-1dBFS sample-headroom bound.")
        for channel in mains:
            filters[channel] = updated[channel]
        for key, value in zip(keys, peaks):
            if value != stats[key]:  # Keep the original object unless the reference loop would replace it.
                stats[key] = value
        state["envelope"] = envelope
        state["next_original_frame"] += len(raw)//stride
        state["history_original_frames"] = [0, state["next_original_frame"]]
        stats["frames"] = state["next_original_frame"]
        state["id"] = digest({k: v for k, v in state.items() if k != "id"})
        self._state = validate_state(state, self._profile, self._binding)
        return output
