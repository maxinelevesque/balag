"""Pure closed observations of actual canonical stereo projection moments."""

from copy import deepcopy
import math
import re

from .errors import BalagError
from .project import digest
from .spatial_projection_scene import POINT, output_names, mapping

HASH = re.compile(r"[a-f0-9]{64}\Z")
CONTRACT = "canonical-output-projection-observation-v1"


def observation(source, files, frames, pcm_sha256, energies, cross, half_sum, equal):
    """Seal measured moments; callers must obtain them from the actual PCM."""
    if (type(frames) is not int or not 1 <= frames <= 28800000 or type(equal) is not bool
            or not isinstance(pcm_sha256, str) or not HASH.fullmatch(pcm_sha256)
            or not isinstance(energies, list) or len(energies) != 2
            or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in [*energies, half_sum])
            or type(cross) not in (int, float) or not math.isfinite(cross)):
        raise BalagError("Projection moments require actual finite stereo energies and a bounded PCM binding.")
    if set(files) != set(output_names(source)):
        raise BalagError("Projection moments do not close over selected canonical outputs.")
    for row in files.values():
        if (not isinstance(row, dict) or set(row) != {"bytes", "sha256"} or type(row["bytes"]) is not int
                or not 0 < row["bytes"] <= 256 * 1024**2 or not isinstance(row["sha256"], str)
                or not HASH.fullmatch(row["sha256"])):
            raise BalagError("Projection input file binding is invalid.")
    left, right = energies
    reference = max(left, right, 1e-300)
    if (abs(cross) > math.sqrt(left) * math.sqrt(right) * (1 + 1e-10) + 1e-300
            or not math.isclose(half_sum, .25 * (left + right + 2 * cross), rel_tol=1e-10, abs_tol=reference * 1e-10)):
        raise BalagError("Projection moments violate measured channel/cross-energy identities.")
    if equal and (left != right or left != cross or left != half_sum):
        raise BalagError("Exact equal-channel projection moments disagree.")
    if source["projection"]["kind"] == POINT and not equal:
        raise BalagError("A point projection needs actual identical stereo channels.")
    mean = .5 * (left + right)
    correlation = max(-1., min(1., cross / math.sqrt(left) / math.sqrt(right))) if left > 0 and right > 0 else None
    ratio = min(1., half_sum / mean) if mean > 0 else None
    reason = "no-input-energy" if mean == 0 else "complete-coincident-cancellation" if half_sum == 0 else None
    loss = 10 * math.log10(ratio) if ratio is not None and ratio > 0 else None
    row = {"contract": CONTRACT, "logical_source_id": source["id"], "signal": deepcopy(source["signal"]),
        "projection": deepcopy(source["projection"]), "input_files": deepcopy(files), "file_frames": [0, frames],
        "input_f64_stereo_pcm_sha256": pcm_sha256, "input_energy": energies, "input_cross_energy": cross,
        "input_equal_channels": equal, "input_correlation": correlation,
        "correlation_unavailable_reason": None if correlation is not None else "one-or-both-input-channels-silent",
        "mean_channel_energy": mean, "coincident_half_sum_energy": half_sum, "coincident_energy_ratio": ratio,
        "coincident_ratio_unavailable_reason": "no-input-energy" if ratio is None else None,
        "coincident_loss_db": loss, "coincident_loss_unavailable_reason": reason,
        "emitted_leg_energy": [left] if source["projection"]["kind"] == POINT else [.25 * left, .25 * right],
        "scope": "Actual selected-output digital energy/correlation and declared linear projection; no loudness, hearing or internal nonlinear attribution."}
    return {**row, "id": digest(row)}


def validate(record, source, files, frames):
    if not isinstance(record, dict):
        raise BalagError("Projection observation is missing.")
    try:
        expected = observation(source, files, frames, record["input_f64_stereo_pcm_sha256"], record["input_energy"],
                               record["input_cross_energy"], record["coincident_half_sum_energy"], record["input_equal_channels"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise BalagError("Projection observation has invalid closed moments/bindings.") from exc
    if record != expected:
        raise BalagError("Projection observation differs from measured moments, selected output or normalization.")
    return record


def validate_receipt(receipt, scene, files, frames):
    rows = receipt.get("sources")
    if not isinstance(rows, dict) or set(rows) != {s["id"] for s in scene["sources"]}:
        raise BalagError("Projection receiver observations do not close over logical sources.")
    for source in scene["sources"]:
        row = rows[source["id"]]
        if (not isinstance(row, dict) or set(row) != {"signal", "projection", "emitter_mapping", "projection_input",
                "held_final_kernel_tail_peak_bound", "observed"} or row["signal"] != source["signal"]
                or row["projection"] != source["projection"] or row["emitter_mapping"] != mapping(source)):
            raise BalagError("Projection receiver has a different channel mapping or source ownership.")
        tail = row["held_final_kernel_tail_peak_bound"]
        if type(tail) not in (int, float) or not math.isfinite(tail) or not 0 <= tail <= 1e-7:
            raise BalagError("Projection receiver lacks a qualified quiet finite tail bound.")
        if not set(output_names(source)) <= files.keys():
            raise BalagError("Projection observation names an unavailable canonical output.")
        selected = {n: files[n] for n in output_names(source)}
        validate(row["projection_input"], source, selected, frames)
    return receipt
