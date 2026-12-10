"""Saved compiled masters with their own deterministic producer/checkpoint ABI.

No legacy source/field/master receipts are fabricated. The publisher consumes
coordinator-admitted values and rechecks/copies the final PCM. Provider events
remain in the render's durable audit; they do not perturb programme content IDs.
"""

import json
from pathlib import Path
import shutil
import tempfile

from . import jobs, master_programme as programme, spatial_master as core
from .authoring import _directory
from .errors import BalagError
from .job_transport import _publish_new
from .project import digest
from .render_plan import from_document
from .spatial_master_stage import encoded, seal

CONTRACT = "master-programme-v2"
PRODUCER = "compiled-master-programme-chunk-v1"


def validate(value, expected_id):
    keys = {"contract", "source_id", "scene_id", "session_id", "intent_id", "selection",
            "profile", "channels", "sample_rate", "chunks", "compiled_plan", "id"}
    if (set(value) != keys or value["contract"] != CONTRACT or value["id"] != expected_id
            or digest({k: v for k, v in value.items() if k != "id"}) != expected_id
            or any(not programme._hash(value[k]) for k in ("source_id", "scene_id", "session_id", "intent_id", "id"))
            or not programme._range(value["selection"]) or value["sample_rate"] != 48000
            or not isinstance(value["chunks"], list) or not 1 <= len(value["chunks"]) <= programme.MAX_CHUNKS):
        raise BalagError("Invalid compiled saved-master programme.")
    profile = core.normalize(value["profile"])
    if profile["schema_version"] != 2 or value["channels"] != core.channels(profile):
        raise BalagError("Compiled programme requires the declared12-channel master layout.")
    document = value["compiled_plan"]
    plan = from_document(document, expected_id=document["id"])
    plan_id = plan.identity
    meta = plan.provenance["production"]
    if (meta["contract"] != "compiled-spatial-production-v1"
            or plan.provenance["source_id"] != value["source_id"] or meta["scene_id"] != value["scene_id"]
            or meta["profile_id"] != digest(profile)):
        raise BalagError("Compiled programme source/scene/profile differs from its sealed plan.")
    nodes = {node.id: node for node in plan.nodes}
    runtime = digest(plan.provenance["runtime_binding"])
    if any(node.runtime != runtime for node in plan.nodes):
        raise BalagError("Compiled programme requires its exact linked runtime.")
    previous, cursor, total = None, 0, 0
    if set(plan.outputs) != {"master:" + str(i) for i in range(len(value["chunks"]))}:
        raise BalagError("Compiled programme must retain every original-zero master block.")
    for index, row in enumerate(value["chunks"]):
        if set(row) != {"file", "producer"} or row["file"] != f"chunks/{index:04d}.wav":
            raise BalagError("Invalid compiled programme chunk members.")
        record = jobs._unseal(row["producer"], "id")
        expected = {"contract", "plan_id", "node_id", "implementation", "runtime", "frames", "profile_id",
                    "binding", "chain_id", "field", "pcm", "state_in", "state_out", "predecessor_id", "id"}
        node_id = "master/" + str(index)
        node = nodes[node_id]
        p = node.parameters
        if (set(record) != expected or record["contract"] != PRODUCER or record["plan_id"] != plan_id
                or record["node_id"] != node_id or plan.outputs["master:" + str(index)].ref.node != node_id
                or node.operation != "linked-master/v1" or record["implementation"] != node.implementation
                or record["runtime"] != node.runtime or not programme._hash(record["runtime"])
                or record["frames"] != p["output_original_frames"] or not programme._range(record["frames"])
                or record["frames"][0] != cursor or record["frames"][1]-cursor > 384000
                or record["profile_id"] != digest(profile) or p["profile"] != profile
                or record["binding"] != p["binding"] or record["chain_id"] != p["chain_id"]
                or record["chain_id"] != meta["source_chain_id"]
                or record["binding"]["source_id"] != value["source_id"]
                or record["binding"]["scene_id"] != value["scene_id"]
                or record["predecessor_id"] != (None if previous is None else previous["id"])):
            raise BalagError("Compiled programme producer/clock/lineage differs.")
        for name in ("field", "pcm"):
            fact = record[name]
            channels = 4 if name == "field" else 12
            if (set(fact) != {"bytes", "sha256"} or type(fact["bytes"]) is not int
                    or fact["bytes"] != 80 + (record["frames"][1]-cursor)*channels*4
                    or not programme._hash(fact["sha256"])):
                raise BalagError("Compiled programme has a foreign PCM witness.")
        for name in ("state_in", "state_out"):
            state = record[name]
            core.validate_state(state, profile, record["binding"], expected_implementation_id=state["implementation_id"])
        if (record["state_in"]["next_original_frame"] != cursor
                or record["state_out"]["next_original_frame"] != record["frames"][1]
                or record["state_in"]["implementation_id"] != record["state_out"]["implementation_id"]):
            raise BalagError("Compiled programme state/frame binding differs.")
        if previous is not None:
            if (record["state_in"] != previous["state_out"] or record["runtime"] != previous["runtime"]
                    or record["implementation"] != previous["implementation"]):
                raise BalagError("Compiled programme has a discontinuous master state/engine.")
        else:
            initial = core.initial_state(profile, record["binding"])
            initial["implementation_id"] = record["state_in"]["implementation_id"]
            initial["id"] = digest({k: v for k, v in initial.items() if k != "id"})
            if record["state_in"] != initial:
                raise BalagError("Compiled programme must begin with actual original-zero initial state.")
        previous, cursor = record, record["frames"][1]
        total += record["pcm"]["bytes"]
    if cursor != value["selection"][1] or meta["history_original_frames"] != [0, cursor] or total > programme.MAX_PCM_BYTES:
        raise BalagError("Compiled programme is incomplete or exceeds its16GiBPCM bound.")
    return value


def create(compiled, values, storage, output, *, session_id, intent_id, selection):
    from . import render_calls as calls
    from .render_production_ops import check_master_cause, inspect_master

    output = Path(output).absolute()
    _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise BalagError("Compiled programme output already exists; preserve it.")
    nodes = {node.id: node for node in compiled.plan.nodes}
    count = len(compiled.plan.outputs)
    needed = sum((nodes[f"master/{i}"].parameters["output_original_frames"][1]
                  - nodes[f"master/{i}"].parameters["output_original_frames"][0])*48 + 80 for i in range(count))
    if needed > programme.MAX_PCM_BYTES or shutil.disk_usage(output.parent).free < needed + 1024**3:
        raise BalagError("Compiled programme exceeds its PCM or scratch/headroom bound.")
    with tempfile.TemporaryDirectory(prefix=".compiled-programme-", dir=output.parent) as folder:
        staged = Path(folder) / "programme"
        (staged / "chunks").mkdir(parents=True)
        chunks, previous = [], None
        verified = {}
        for index in range(count):
            node = nodes["master/" + str(index)]
            block = calls._decode(values[node.id], Path(storage), compiled, verified, promoted=True)
            inputs = {k: calls._decode(values[v.ref.node], Path(storage), compiled, verified, promoted=True)
                      for k, v in node.inputs.items()}
            check_master_cause(node, inputs, block)
            fact = inspect_master(block, node.parameters)
            field = calls._decode(values[node.inputs["field"].ref.node], Path(storage), compiled, verified, promoted=True)
            name = f"chunks/{index:04d}.wav"
            with (staged / name).open("xb") as sink:
                actual = jobs._hash_file(block.audio.path, copy_to=sink, maximum=32*1024**2)
            if actual != fact["audio"]:
                raise BalagError("Compiled master changed during saved programme publication.")
            p = node.parameters
            producer = seal({"contract": PRODUCER, "plan_id": compiled.plan.identity, "node_id": node.id,
                "implementation": node.implementation, "runtime": node.runtime, "frames": p["output_original_frames"],
                "profile_id": digest(p["profile"]), "binding": p["binding"], "chain_id": block.chain_id,
                "field": jobs._hash_file(field.path, maximum=32*1024**2), "pcm": actual,
                "state_in": block.state_in, "state_out": block.state_out,
                "predecessor_id": None if previous is None else previous["id"]})
            chunks.append({"file": name, "producer": producer})
            previous = producer
        p = nodes["master/0"].parameters
        value = seal({"contract": CONTRACT, "source_id": p["binding"]["source_id"],
            "scene_id": p["binding"]["scene_id"], "session_id": session_id, "intent_id": intent_id,
            "selection": selection, "profile": p["profile"], "channels": core.channels(p["profile"]),
            "sample_rate": 48000, "chunks": chunks,
            "compiled_plan": json.loads(json.dumps(compiled.plan.document()))})
        validate(value, value["id"])
        raw = encoded(value)
        if len(raw) > programme.MAX_METADATA:
            raise BalagError("Compiled saved-master manifest exceeds8MiB.")
        (staged / "programme.json").write_bytes(raw)
        programme.read(staged, expected_id=value["id"])
        _publish_new(staged, output)
    return programme.summary(value)
