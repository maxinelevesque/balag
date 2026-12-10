"""Numerical/image A/B reports for audio files and immutable Git source revisions."""

from contextlib import ExitStack
from pathlib import Path

from .errors import BalagError
from .runtime import serial_audio_job

METRICS = ("integrated_lufs", "true_peak_dbtp", "crest_db", "stereo_correlation", "rms_dbfs")


def metric_delta(before, after):
    result = {
        key: after.get(key) - before.get(key)
        if before.get(key) is not None and after.get(key) is not None
        else None
        for key in METRICS
    }
    left, right = before.get("band_energy", {}), after.get("band_energy", {})
    result["band_energy"] = {
        key: right[key] - left[key] if left[key] is not None and right[key] is not None else None
        for key in sorted(left.keys() & right.keys())
    }
    return result


def _targets(before, after, targets):
    if targets is None:
        return {}
    from .analysis import score_targets

    left, right = score_targets(before, targets), score_targets(after, targets)
    a, b = left["mean_distance"], right["mean_distance"]
    return {
        "before": left,
        "after": right,
        "distance_change": b - a if a is not None and b is not None else None,
    }


@serial_audio_job
def compare_files(before, after, *, image=None, targets=None):
    from .analysis import analyze_file
    from .views import difference_view

    if not Path(before).is_file() or not Path(after).is_file():
        raise BalagError(
            "Audio diff needs two existing files; use --revisions to compare Git source."
        )
    left, right = analyze_file(before), analyze_file(after)
    result = {
        "schema_version": 1,
        "kind": "audio",
        "before": left,
        "after": right,
        "delta": metric_delta(left, right),
        "targets": _targets(left, right, targets),
    }
    if image:
        result["image"] = difference_view(before, after, image)
    return result


@serial_audio_job
def compare_revisions(
    root, before, after, *, bars=None, solo=None, stems=False, image=None, targets=None
):
    from .analysis import analyze_render
    from .render import render
    from .revisions import materialize, source_changes
    from .views import difference_view

    cache = Path(root).resolve() / ".balag-cache/renders"
    with ExitStack() as context:
        left, left_source = context.enter_context(materialize(root, before))
        right, right_source = context.enter_context(materialize(root, after))
        a = render(left, bars=bars, solo=solo, stems=stems, cache_directory=cache)
        b = render(right, bars=bars, solo=solo, stems=stems, cache_directory=cache)
        old, new = analyze_render(a, project=left), analyze_render(b, project=right)
        result = {
            "schema_version": 1,
            "kind": "revisions",
            "sources": {"before": left_source, "after": right_source},
            "source_changes": source_changes(left, right),
            "renders": {"before": a, "after": b},
            "before": old,
            "after": new,
            "delta": metric_delta(old["mix"], new["mix"]),
            "targets": _targets(old["mix"], new["mix"], targets),
            "stem_delta": {
                track: metric_delta(old["stems"][track], new["stems"][track])
                for track in sorted(old["stems"].keys() & new["stems"].keys())
            },
            "limitations": [
                "Measured differences are not listener preferences.",
                "Current installed backend renders both revisions; historical engine versions are not executed.",
            ],
        }
        if old.get('schema_version') == 4 or new.get('schema_version') == 4:
            left_returns, right_returns = old.get('bus_stems', {}), new.get('bus_stems', {})
            result['bus_stem_delta'] = {
                bus: metric_delta(left_returns[bus], right_returns[bus])
                for bus in sorted(left_returns.keys() & right_returns.keys())}
        if image:
            same_grid = (left.config["tempo"], left.config["beats_per_bar"]) == (
                right.config["tempo"],
                right.config["beats_per_bar"],
            )
            result["image"] = difference_view(
                a["mix"],
                b["mix"],
                image,
                project=right if same_grid else None,
                manifest=b if same_grid else None,
            )
        return result


def compare_sources(root, before, after):
    from .revisions import materialize, source_changes

    with materialize(root, before) as (left, a), materialize(root, after) as (right, b):
        return {
            "schema_version": 1,
            "kind": "source-revisions",
            "sources": {"before": a, "after": b},
            "source_changes": source_changes(left, right),
        }
