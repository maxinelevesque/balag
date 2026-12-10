"""Extend typed contributions with independent world fields and ordered masters.

This is a new compiled producer contract, not an invented ordinary-job receipt.
The accepted field interpolation/quantization and linked-master kernels are reused.
"""

import json
from pathlib import Path

from .errors import BalagError
from .project import digest
from .render_compile import CompiledSource, PCM_POLICY
from .render_plan import Gate, Input, MAX_PLAN_BYTES, Node, Plan, Ref, ValueType

CONTRACT = "compiled-spatial-production-v1"
FIELD_POLICY = "compiled-world-foa-original-clock-v1"
MASTER_POLICY = "compiled-linked-master-state-v1"
OPERATIONS = frozenset(("encode-field/v1", "validate-field/v1", "linked-master/v1", "validate-master/v1"))


def implementation():
    from .spatial_field_stream_render import identity
    from .spatial_master import implementation as master_implementation

    names = ("render_production_compile.py", "render_production_ops.py", "spatial_field_wave.py",
             "spatial_media.py", "spatial_master_stage.py", "spatial_ensemble_scene.py",
             "spatial_processed_scene.py", "spatial_stream_wave.py")
    return digest({"files": {name: (Path(__file__).parent / name).read_text() for name in names},
                   "field": identity(processed=True), "master": master_implementation()})


def production(compiled, scene, *, master_profile, checkpoint_frames=384000,
               until_frame=None, pose_id="forward"):
    from . import spatial_master as master
    from .spatial_ensemble_scene import normalize
    from .spatial_field_stream import chunk_profile, work_plan
    from .spatial_processed_scene import output_names

    if "production" in compiled.plan.provenance:
        raise BalagError("A compiled source cannot be spatially mastered twice.")
    if not isinstance(scene, dict) or scene.get("schema_version") != 8:
        raise BalagError("Compiled production requires an explicit ensemble scene8.")
    scene = normalize(scene)
    source_id = compiled.plan.provenance["source_id"]
    frames = round(scene["duration_seconds"] * 48000)
    if (type(checkpoint_frames) is not int or not 1 <= checkpoint_frames <= 384000
            or until_frame is not None and (type(until_frame) is not int or not 0 < until_frame <= frames)):
        raise BalagError("Compiled production requires bounded original-zero chunks.")
    end = frames if until_frame is None else until_frame
    if (end + checkpoint_frames - 1) // checkpoint_frames > 128:
        raise BalagError("Compiled production exceeds128original-zero chunks.")
    owned = {member: name for source in scene["sources"]
             for member, name in zip(source["signal"]["members"], output_names(source))}
    if (set(owned) != set(compiled.plan.outputs)
            or any(source["signal"]["source_id"] != source_id for source in scene["sources"])):
        raise BalagError("Compiled scene must own every complete contribution exactly once for its source.")
    expected = ValueType("pcm", 48000, 2, 0, frames)
    if any(value.type != expected for value in compiled.plan.outputs.values()):
        raise BalagError("Compiled production requires complete original-zero48kHzstereo contributions.")
    runtimes = {node.runtime for node in compiled.plan.nodes}
    if len(runtimes) != 1:
        raise BalagError("Compiled production requires one linked source runtime.")
    runtime = next(iter(runtimes))
    profile = master.normalize(master_profile)
    binding = master.binding({"source_id": source_id, "scene_id": digest(scene),
        "pose_id": pose_id, "layout_id": master.layout(profile)["id"]}, profile)
    code = implementation()
    chain = digest({"binding": binding, "field_master_implementation": code, "runtime": runtime,
                    "source_implementations": sorted({node.implementation for node in compiled.plan.nodes})})
    nodes = list(compiled.plan.nodes)

    def add(name, operation, inputs, gates, parameters, out, cost):
        nodes.append(Node(name, operation, code, runtime, inputs, tuple(gates), {"out": out}, parameters,
                          cost=cost))
        return Input(Ref(name), out)

    def checked(value, operation, policy, parameters):
        receipt = add("check/" + value.ref.node, operation, {"subject": value}, (), parameters,
                      ValueType("receipt", policy=policy), .1)
        return Gate(receipt.ref, policy)

    inputs = {owned[name]: value for name, value in compiled.plan.outputs.items()}
    gates = [Gate(Ref("check/" + value.ref.node), PCM_POLICY) for value in compiled.plan.outputs.values()]
    outputs, previous, previous_gate = {}, None, None
    for index, first in enumerate(range(0, end, checkpoint_frames)):
        last = min(first + checkpoint_frames, end)
        field_profile = chunk_profile(first, last, pose_id)
        work = work_plan(scene, field_profile, frames)
        field_geometry = ValueType("pcm", 48000, 4, first, last)
        field = add("field/" + str(index), "encode-field/v1", inputs, gates,
            {"scene": scene, "profile": field_profile, "work": work}, field_geometry, 3)
        field_gate = checked(field, "validate-field/v1", FIELD_POLICY, {})
        params = {"profile": profile, "binding": binding, "chain_id": chain,
                  "output_original_frames": [first, last]}
        mastered = add("master/" + str(index), "linked-master/v1",
            {"field": field, **({"predecessor": previous} if previous is not None else {})},
            [field_gate, *([previous_gate] if previous_gate is not None else [])], params,
            ValueType("master-block"), 1)
        previous_gate = checked(mastered, "validate-master/v1", MASTER_POLICY, params)
        previous = mastered
        outputs["master:" + str(index)] = mastered
    plan = Plan(tuple(nodes), outputs, {**compiled.plan.provenance,
        "production": {"contract": CONTRACT, "source_stage_plan_id": compiled.plan.identity,
                       "history_original_frames": [0, end], "scene_id": digest(scene),
                       "profile_id": digest(profile), "source_chain_id": chain},
        "scope": "Compiled processed contributions, world FOA chunks and exact linked-master state; programme/export qualification remains separate."})
    plan.ordered()
    if len(json.dumps(plan.document(), allow_nan=False).encode()) > MAX_PLAN_BYTES:
        raise BalagError("Compiled production exceeds its existing16MiBplan bound.")
    return CompiledSource(plan, compiled.fragments)
