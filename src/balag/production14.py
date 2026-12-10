"""Pure versioned dynamics/depth controls and post-insert detector dependencies."""

import copy

from .errors import BalagError

CONTRACT = "dynamics-depth-v1"
ENABLED = {"compressor", "chorus", "stereo_motion", "diffuser", "reverb"}
BOUNDS = {
    "compressor": {
        "threshold_dbfs": (-60, 0, "dbfs", -18),
        "ratio": (1, 20, "dimensionless", 4),
        "knee_db": (0, 24, "db", 6),
        "attack_seconds": (0.0001, 1, "seconds", 0.01),
        "release_seconds": (0.001, 5, "seconds", 0.15),
        "makeup_gain_db": (-24, 24, "db", 0),
        "wet": (0, 1, "dimensionless", 1),
    },
    "chorus": {
        "delay_seconds": (0.001, 0.1, "seconds", 0.012),
        "depth_seconds": (0, 0.03, "seconds", 0.004),
        "rate_hz": (0.01, 8, "hz", 0.3),
        "stereo_phase_cycles": (0, 1, "dimensionless", 0.25),
        "wet": (0, 1, "dimensionless", 0.3),
        "output_gain_db": (-24, 12, "db", 0),
    },
    "diffuser": {
        "coefficient": (-0.8, 0.8, "dimensionless", 0.6),
        "stereo_offset_seconds": (0, 0.01, "seconds", 0.0004),
        "wet": (0, 1, "dimensionless", 0.5),
        "output_gain_db": (-24, 12, "db", 0),
    },
    "reverb": {
        "room_size": (0.5, 2, "dimensionless", 1),
        "predelay_seconds": (0, 0.1, "seconds", 0.015),
        "decay_seconds": (0.1, 12, "seconds", 2),
        "damping_hz": (100, 20000, "hz", 2000),
        "wet": (0, 1, "dimensionless", 0.25),
        "output_gain_db": (-24, 12, "db", 0),
    },
    "stereo_motion": {
        "position": (-1, 1, "dimensionless", 0),
        "depth": (0, 1, "dimensionless", 0.5),
        "rate_hz": (0.01, 8, "hz", 0.2),
        "phase_cycles": (0, 1, "dimensionless", 0),
        "wet": (0, 1, "dimensionless", 1),
    },
}
AUTOMATABLE = {
    "compressor": set(BOUNDS["compressor"]),
    "chorus": {"wet", "output_gain_db"},
    "diffuser": {"wet", "output_gain_db"},
    "reverb": {"wet", "output_gain_db"},
    "stereo_motion": {"position", "depth", "wet"},
}
REVERB_DELAYS = (0.0297, 0.0371, 0.0411, 0.0437)
DEFAULT_ALLPASS_DELAYS = (0.011, 0.017, 0.023, 0.031)


def add_schemas(result):
    from .schemas import ID, _number as n, _object as obj, _tuple

    new = []
    for kind, bounds in BOUNDS.items():
        if kind not in ENABLED:
            continue
        props = {"id": ID, "op": {"const": kind}}
        props.update({k: n(low, high) for k, (low, high, _, _) in bounds.items()})
        props["automation"] = obj(
            {
                k: {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 64,
                    "items": _tuple(n(1, 257), n(bounds[k][0], bounds[k][1])),
                }
                for k in sorted(AUTOMATABLE[kind])
            }
        )
        if kind == "compressor":
            props["sidechain_track"] = ID
        if kind == "chorus":
            props["voices"] = n(1, 4, integer=True)
        if kind == "diffuser":
            props["delays_seconds"] = {
                "type": "array",
                "minItems": 1,
                "maxItems": 8,
                "items": n(0.001, 0.2),
            }
        new.append(obj(props, ["id", "op"]))
    project = copy.deepcopy(result["project-v13"])
    project["properties"]["schema_version"]["const"] = 14
    arrangement = copy.deepcopy(result["arrangement-v13"])
    for effects in (
        project["properties"]["master_effects"],
        project["properties"]["buses"]["items"]["properties"]["effects"],
        arrangement["properties"]["tracks"]["items"]["properties"]["effects"],
    ):
        effects["items"]["oneOf"].extend(copy.deepcopy(new))
    result.update(
        {
            "project-v14": project,
            "arrangement-v14": arrangement,
            "instrument-v14": copy.deepcopy(result["instrument-v13"]),
        }
    )


def canonical_effects(effects, *, scope="track", sample_rate, bars, bar_seconds,
                      musical_time=None, beats_per_bar=None):
    from .automation8 import canonical_effects as legacy, compile_lane
    from .project import fields, identifier, number

    if not isinstance(effects, list) or len(effects) > 8:
        raise BalagError("Depth/dynamics chains require at most eight effects.")
    from .track_effects import validate_track_effects

    validate_track_effects([], sample_rate)
    result, ids = [], set()
    for original in effects:
        if not isinstance(original, dict):
            raise BalagError("An effect must be an explicit source table.")
        kind = original.get("op")
        if kind in ("colour_preamp", "tape_echo", "spectral_band", "convolve_ir"):
            from .source23 import canonical_effect
            item = canonical_effect(original, sample_rate=sample_rate, bars=bars,
                bar_seconds=bar_seconds, musical_time=musical_time, beats_per_bar=beats_per_bar)
        elif kind not in BOUNDS:
            item = legacy(
                [original], scope=scope, sample_rate=sample_rate, bars=bars, bar_seconds=bar_seconds,
                musical_time=musical_time, beats_per_bar=beats_per_bar
            )[0]
        else:
            if kind not in ENABLED:
                raise BalagError("Unsupported production effect in this schema build.")
            bounds = BOUNDS[kind]
            additional = (
                {"sidechain_track"}
                if kind == "compressor"
                else {"voices"}
                if kind == "chorus"
                else {"delays_seconds"}
                if kind == "diffuser"
                else set()
            )
            fields(
                original,
                {"id", "op", "automation"} | set(bounds) | additional,
                {"id", "op"},
                "depth/dynamics effect",
            )
            identifier(original["id"], "effect ID")
            item = {
                "id": original["id"],
                "op": kind,
                **{
                    k: float(number(original.get(k, default), k, low, high))
                    for k, (low, high, _, default) in bounds.items()
                },
            }
            if "sidechain_track" in original:
                item["sidechain_track"] = identifier(original["sidechain_track"], "detector track")
            if kind == "chorus":
                voices = original.get("voices", 3)
                if type(voices) is not int or not 1 <= voices <= 4:
                    raise BalagError("Chorus voices must be the integer1–4.")
                item["voices"] = voices
                if (
                    item["delay_seconds"] - item["depth_seconds"] < 1 / sample_rate
                    or item["delay_seconds"] + item["depth_seconds"] > 0.15
                ):
                    raise BalagError(
                        "Chorus delay extrema must stay positive and within0.15seconds."
                    )
            if kind == "diffuser":
                delays = original.get("delays_seconds", list(DEFAULT_ALLPASS_DELAYS))
                if not isinstance(delays, list) or not 1 <= len(delays) <= 8:
                    raise BalagError("A diffuser needs1–8literal delays.")
                item["delays_seconds"] = [
                    float(number(d, "allpass delay", 0.001, 0.2)) for d in delays
                ]
            if kind == "reverb" and item["damping_hz"] > 0.45 * sample_rate:
                raise BalagError("Reverb damping must not exceed0.45project sample rate.")
            if "automation" in original:
                lanes = original["automation"]
                if not isinstance(lanes, dict) or lanes.keys() - AUTOMATABLE[kind]:
                    raise BalagError("Unsupported depth/dynamics live geometry/topology target.")
                item["automation"] = {}
                for field, points in lanes.items():
                    low, high, unit, _ = bounds[field]
                    lane = compile_lane(
                        points,
                        bars=bars,
                        bar_seconds=bar_seconds,
                        sample_rate=sample_rate,
                        low=low,
                        high=high,
                        unit=unit,
                        musical_time=musical_time, beats_per_bar=beats_per_bar,
                    )
                    item["automation"][field] = [[p["bar"], p["value"]] for p in lane["points"]]
        if item["id"] in ids:
            raise BalagError("Effect IDs must be unique within the ordered chain.")
        ids.add(item["id"])
        result.append(item)
    return result


def effect_specs(effects, tempo, sample_rate, *, bars, bar_seconds, scope="track",
                 musical_time=None, beats_per_bar=None):
    from .automation8 import effect_specs as legacy, compile_lane

    chain = canonical_effects(
        effects, scope=scope, sample_rate=sample_rate, bars=bars, bar_seconds=bar_seconds,
        musical_time=musical_time, beats_per_bar=beats_per_bar
    )
    resolved = []
    for source in chain:
        if source["op"] in ("colour_preamp", "tape_echo", "spectral_band", "convolve_ir"):
            from .source23 import resolve_effect
            resolved.append(resolve_effect(source, sample_rate=sample_rate, bars=bars,
                bar_seconds=bar_seconds, musical_time=musical_time, beats_per_bar=beats_per_bar))
            continue
        if source["op"] not in BOUNDS:
            resolved.append(
                legacy(
                    [source], tempo, sample_rate, bars=bars, bar_seconds=bar_seconds, scope=scope,
                    musical_time=musical_time, beats_per_bar=beats_per_bar
                )["resolved_chain"][0]
            )
            continue
        item = copy.deepcopy(source)
        item["automation"] = {
            field: compile_lane(
                points,
                bars=bars,
                bar_seconds=bar_seconds,
                sample_rate=sample_rate,
                low=BOUNDS[source["op"]][field][0],
                high=BOUNDS[source["op"]][field][1],
                unit=BOUNDS[source["op"]][field][2],
                musical_time=musical_time, beats_per_bar=beats_per_bar,
            )
            for field, points in source.get("automation", {}).items()
        }
        if source["op"] == "diffuser":
            item["delay_frames"] = [
                [
                    max(1, round((delay + channel * source["stereo_offset_seconds"]) * sample_rate))
                    for channel in range(2)
                ]
                for delay in source["delays_seconds"]
            ]
        elif source["op"] == "reverb":
            item["delay_frames"] = [
                max(1, round(delay * source["room_size"] * sample_rate)) for delay in REVERB_DELAYS
            ]
            item["predelay_frames"] = round(source["predelay_seconds"] * sample_rate)
        resolved.append(item)
    return {
        "contract": CONTRACT,
        "chain": chain,
        "resolved_chain": resolved,
        "stage": "post_master_gain_pre_output"
        if scope == "master"
        else "post_event_gain_pan_pre_master_gain",
        "tail_policy": "continue_across_bars_truncate_at_project_end",
        "time_origin": "project_start",
        "detector_stage": "post_complete_track_inserts_pre_master_gain",
        "lookahead_latency_frames": 0,
    }


def detector_graph(project):
    """Track detector graph; bus/master references also validate without back edges."""
    names = [t["id"] for t in project.tracks]
    known = set(names)
    dependencies = {n: [] for n in names}
    count = 0
    bands = 0
    scopes = [(t["id"], t.get("effects", [])) for t in project.tracks]
    scopes += [(None, b.get("effects", [])) for b in project.config.get("buses", [])]
    scopes += [(None, project.config.get("master_effects", []))]
    for target, effects in scopes:
        for effect in effects:
            if effect["op"] not in ("compressor", "spectral_band"):
                continue
            if effect["op"] == "compressor":
                count += 1
            else:
                bands += 1
            source = effect.get("sidechain_track")
            if source is not None:
                if source not in known:
                    raise BalagError("Unknown sidechain detector track: " + source)
                if source == target:
                    raise BalagError(
                        "Explicit self sidechain is a cycle; omit sidechain_track for input detection."
                    )
                if target is not None and source not in dependencies[target]:
                    dependencies[target].append(source)
    if bands > 32:
        raise BalagError("At most32spectral bands per project keep state and summaries bounded.")
    if count > 32:
        raise BalagError("At most32compressors per project keep traces/artifacts bounded.")
    order, active, done = [], [], set()

    def visit(name):
        if name in active:
            raise BalagError("Sidechain cycle: " + " -> ".join([*active, name]))
        if name in done:
            return
        active.append(name)
        for source in sorted(dependencies[name], key=names.index):
            visit(source)
        active.pop()
        done.add(name)
        order.append(name)

    for name in names:
        visit(name)
    return {
        "contract": CONTRACT,
        "dependencies": dependencies,
        "processing_order": order,
        "detector_stage": "post_complete_track_inserts_pre_master_gain",
        "compressors": count,
        **({"spectral_bands": bands} if bands else {}),
    }


def selected_detectors(project, audible):
    graph = detector_graph(project)
    audible = set(audible)
    required = set(audible)
    active_buses = {
        bus for track in project.tracks if track["id"] in audible for bus in track.get("sends", {})
    }
    effects = list(project.config.get("master_effects", []))
    effects += [
        effect
        for bus in project.config.get("buses", [])
        if bus["id"] in active_buses
        for effect in bus.get("effects", [])
    ]
    required.update(e["sidechain_track"] for e in effects if e.get("sidechain_track"))

    def include(name):
        for dependency in graph["dependencies"][name]:
            if dependency not in required:
                required.add(dependency)
                include(dependency)

    for name in list(required):
        include(name)
    order = [name for name in graph["processing_order"] if name in required]
    return {
        **graph,
        "audible_tracks": [t["id"] for t in project.tracks if t["id"] in audible],
        "required_tracks": order,
        "detector_only_tracks": [n for n in order if n not in audible],
    }
