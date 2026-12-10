"""Compile validated source8–23 into explicit original-zero source operations.

This first executable graph ends at processed track/whole-return contributions.
Spatial, linked-master and codec nodes extend these typed outputs separately.
"""

from dataclasses import dataclass
from pathlib import Path

from . import render_ir
from .errors import BalagError
from .project import digest
from .render_plan import Gate, Input, Node, Plan, Ref, ValueType

PCM_POLICY = "stereo-original-history-v1"
IR_POLICY = "compiled-voice-ownership-v1"


@dataclass(frozen=True)
class CompiledSource:
    plan: Plan
    fragments: dict


def implementation():
    return digest({name: (Path(__file__).parent / name).read_text() for name in (
        "render_compile.py", "render_ir.py", "render_source_ops.py", "render8.py", "render14.py",
        "bus_render.py", "production14.py", "automation8.py", "routing.py",
        "depth14.py", "effects_dynamic.py", "track_effects.py", "mix.py",
        "gain_automation.py", "gain_streaming.py", "studio_stream23.py", "source23.py",
        "studio_preamp23.py", "studio_tape23.py", "studio_tape_stream23.py",
        "studio_band23.py", "studio_band_stream23.py", "studio_ir23.py", "ir_assets23.py",
        "studio_ir_stream23.py")})


def runtime_binding(backend_identity, ffmpeg_version):
    """Link actual dependencies once, without importing the numerical stack."""
    import importlib.metadata
    import platform

    return {"contract": "compiled-dsp-runtime-v1", "backend": backend_identity,
            "ffmpeg": ffmpeg_version, "python": platform.python_version(),
            "host": [platform.system(), platform.machine()],
            "libraries": {name: importlib.metadata.version(name) for name in ("numpy", "scipy", "soundfile")}}


def source(project, *, backend_identity, runtime_id, runtime=None, gain_backend="ffmpeg"):
    from .automation8 import context
    from .gain_automation import compile_gain_lane
    from .production14 import effect_specs as depth_specs
    from .automation8 import effect_specs as ordinary_specs
    from .routing import routing_specs

    if not 8 <= project.config["schema_version"] <= 23:
        raise BalagError("The compiled production graph requires source8–23.")
    if runtime is not None and (digest(runtime) != runtime_id or runtime.get("backend") != backend_identity):
        raise BalagError("Compiled source runtime binding differs from its actual linked identity.")
    if gain_backend not in ("ffmpeg", "streaming"):
        raise BalagError("Compiled gain backend must be explicitly ffmpeg or streaming.")
    fragments = render_ir.compile_tracks(project, backend_identity)
    rate = project.config["sample_rate"]
    frames = round(project.duration_seconds * rate)
    pcm = ValueType("pcm", rate, 2, 0, frames)
    ir_type = ValueType("compiled-track")
    weighted = ValueType("weighted-stereo")
    nodes = []
    code = implementation()
    timing = {key: project.config[key] for key in ("schema_version", "sample_rate", "tempo", "bars", "beats_per_bar")}
    if "tempo_map" in project.config:
        timing["tempo_map"] = project.config["tempo_map"]
    resolve = depth_specs if project.config["schema_version"] >= 14 else ordinary_specs

    def add(name, operation, inputs=None, gates=(), parameters=None, out=pcm, cost=1, fuse=True):
        node = Node(name, operation, code, runtime_id, inputs or {}, tuple(gates), {"out": out},
                    parameters or {}, cost=cost, fuse=fuse)
        nodes.append(node)
        return Input(Ref(name), out)

    def checked(value, policy=PCM_POLICY):
        receipt = add("check/" + value.ref.node, "validate-pcm/v1" if policy == PCM_POLICY else "validate-ir/v1",
                      {"subject": value}, parameters={"policy": policy},
                      out=ValueType("receipt", policy=policy), cost=0.1)
        return Gate(receipt.ref, policy)

    tracks = {t["id"]: t for t in project.tracks}
    raw, raw_checks, inserts, insert_checks = {}, {}, {}, {}
    for name, fragment in fragments.items():
        value = add("ir/" + name, "compiled-input/v1", parameters={"fragment_id": fragment["id"]},
                    out=ir_type, cost=0.01)
        gate = checked(value, IR_POLICY)
        raw[name] = add("raw/" + name, "synthesize/v1", {"voice": value}, [gate],
                        {"raw_key": fragment["raw_key"]}, cost=5)
        raw_checks[name] = checked(raw[name])
    # References can point forward: plan validation resolves the full typed graph.
    for name, track in tracks.items():
        spec = resolve(track.get("effects", []), project.config["tempo"], **context(project))
        detectors = sorted({e["sidechain_track"] for e in spec["chain"] if e.get("sidechain_track")})
        inputs = {"audio": raw[name], **{"detector/" + d: Input(Ref("insert/" + d), pcm) for d in detectors}}
        gates = [raw_checks[name], *[Gate(Ref("check/insert/" + d), PCM_POLICY) for d in detectors]]
        inserts[name] = add("insert/" + name, "effects/v1", inputs, gates,
                            {"spec": spec, "timing": timing, "label": "track:" + name}, cost=1.4)
        insert_checks[name] = checked(inserts[name])
    routes = routing_specs(project)
    returns, return_checks = {}, {}
    for bus_name, bus in routes["buses"].items():
        senders = sorted(name for name in tracks if bus_name in routes["sends"].get(name, {}))
        if not senders:
            continue
        sends = {}
        for name in senders:
            sends[name] = add("send/" + name + "/" + bus_name, "send/v1", {"audio": inserts[name]},
                              [insert_checks[name]], {"send": routes["sends"][name][bus_name], "gain_backend": gain_backend},
                              out=weighted, cost=0.2)
        summed = add("bus-input/" + bus_name, "sum-senders/v1", sends,
                     parameters={"timing": timing, "sender_order": senders}, cost=0.5)
        sum_check = checked(summed)
        detectors = sorted({e["sidechain_track"] for e in bus["effects"]["chain"]
                            if e.get("sidechain_track")})
        inputs = {"audio": summed, **{"detector/" + d: inserts[d] for d in detectors}}
        gates = [sum_check, *[insert_checks[d] for d in detectors]]
        returns[bus_name] = add("return-fx/" + bus_name, "effects/v1", inputs, gates,
                                {"spec": bus["effects"], "timing": timing, "label": "bus:" + bus_name}, cost=2)
        return_checks[bus_name] = checked(returns[bus_name])
    lane = (compile_gain_lane(project.config["master_gain_automation"], **context(project), low=-60, high=12)
            if "master_gain_automation" in project.config else None)
    outputs = {}
    for group, values, checks in (("track", inserts, insert_checks), ("bus", returns, return_checks)):
        for name, value in values.items():
            bus = routes["buses"][name] if group == "bus" else None
            # Return automation replaces its static return gain, as in render8.
            parameters = {"timing": timing, "group": group, "gain_backend": gain_backend,
                          "master_gain": 1.0 if lane else 10 ** (project.config["master_gain_db"] / 20),
                          "master_lane": lane, "return_lane": bus.get("return_automation") if bus else None,
                          "return_gain": (10 ** (bus["gain_db"] / 20)
                                          if bus and "return_automation" not in bus else 1.0)}
            contribution = add("contribution/" + group + "/" + name, "contribution/v1",
                               {"audio": value}, [checks[name]], parameters, cost=0.5)
            checked(contribution)
            outputs[group + ":" + name] = contribution
    plan = Plan(tuple(nodes), outputs, {"source_id": project.identity,
                **({"runtime_binding": runtime} if runtime is not None else {}),
                "scope": "full-history processed contributions; spatial/master/codec extension pending"})
    plan.ordered()
    return CompiledSource(plan, {v["id"]: v for v in fragments.values()})
