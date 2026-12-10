"""Compiled spatial operations over actual contribution PCM, with no source load."""

from contextlib import ExitStack
from dataclasses import dataclass
import math
import struct

from .errors import BalagError
from .project import digest
from .render_compile import CompiledSource
from .render_plan import Plan
from .render_source_ops import Audio, SourceOps, _binding


@dataclass(frozen=True)
class MasterBlock:
    audio: Audio
    state_in: dict
    state_out: dict
    chain_id: str


def binding(value):
    if isinstance(value, MasterBlock):
        return digest({"audio": _binding(value.audio), "state_in": value.state_in,
                       "state_out": value.state_out, "chain_id": value.chain_id})
    return _binding(value)


def inspect_field(audio, geometry):
    from .spatial_field_wave import inspect

    if (not isinstance(audio, Audio) or geometry.channels != 4 or geometry.sample_rate != 48000
            or not 0 <= geometry.start_frame < geometry.end_frame
            or geometry.end_frame - geometry.start_frame > 384000):
        raise BalagError("Compiled field requires a bounded original-clock FOA block.")
    fact = inspect(audio.path, geometry.end_frame - geometry.start_frame, 4, channel_mask=0)
    # No numerical imports in closed admission. Geometry/hash alone cannot show finiteness.
    with audio.path.open("rb") as stream:
        stream.seek(80)
        while raw := stream.read(64 * 1024):
            if any(not math.isfinite(row[0]) for row in struct.iter_unpack("<f", raw)):
                raise BalagError("Compiled field contains nonfinite PCM.")
    return {k: fact[k] for k in ("bytes", "sha256")}


def inspect_master(block, parameters):
    from . import spatial_master as core
    from .spatial_master_stage import speaker_info

    if not isinstance(block, MasterBlock) or block.chain_id != parameters["chain_id"]:
        raise BalagError("Compiled master has a foreign source/runtime chain.")
    profile, source = parameters["profile"], parameters["binding"]
    core.validate_state(block.state_in, profile, source)
    core.validate_state(block.state_out, profile, source)
    first, last = parameters["output_original_frames"]
    if (block.state_in["next_original_frame"] != first or block.state_out["next_original_frame"] != last
            or not 0 < last - first <= 384000):
        raise BalagError("Compiled master checkpoint disagrees with its original interval.")
    fact = speaker_info(block.audio.path, last - first, profile)
    return {"audio": {k: fact[k] for k in ("bytes", "sha256")},
            "state_in_id": block.state_in["id"], "state_out_id": block.state_out["id"],
            "chain_id": block.chain_id}


def check_master_cause(node, inputs, block):
    """Admission binds actual incoming state, not just its valid clock/binding."""
    from . import spatial_master as core

    p = node.parameters
    first = p["output_original_frames"][0]
    if first == 0:
        if "predecessor" in inputs:
            raise BalagError("Original-zero master cannot inherit a predecessor.")
        incoming = core.initial_state(p["profile"], p["binding"])
    else:
        previous = inputs.get("predecessor")
        if not isinstance(previous, MasterBlock) or previous.chain_id != p["chain_id"]:
            raise BalagError("Compiled master admission requires its actual predecessor.")
        incoming = previous.state_out
    if block.state_in != incoming:
        raise BalagError("Compiled master state input differs from the exact causal predecessor.")


class ProductionOps:
    def __init__(self, compiled, **kwargs):
        from .render_production_compile import CONTRACT, OPERATIONS, implementation

        if compiled.plan.provenance.get("production", {}).get("contract") != CONTRACT:
            raise BalagError("Unknown compiled production contract.")
        self.nodes = {node.id: node for node in compiled.plan.ordered()}
        own = [node for node in self.nodes.values() if node.operation in OPERATIONS]
        code = implementation()
        if any(node.implementation != code or node.runtime != kwargs["runtime_id"] for node in own):
            raise BalagError("Compiled spatial operations differ from installed implementation/runtime.")
        source_nodes = tuple(node for node in self.nodes.values() if node.operation not in OPERATIONS)
        subset = CompiledSource(Plan(source_nodes, {}), compiled.fragments)
        self.source = SourceOps(subset, **kwargs)
        self.work, self.backend = self.source.work, self.source.backend
        self.traces, self.identities = self.source.traces, self.source.identities
        self.runtime_id, self.gain_processor = self.source.runtime_id, self.source.gain_processor

    def check(self, node, inputs, gates):
        if node.id in self.source.nodes:
            return self.source.check(node, inputs, gates)
        if node.runtime != self.runtime_id or set(inputs) != set(node.inputs):
            raise BalagError("Compiled spatial input/runtime differs.")
        if set(gates) != {(gate.ref.node, gate.ref.port) for gate in node.gates}:
            raise BalagError("Compiled spatial operation is missing its validation gates.")
        for gate in node.gates:
            receipt = gates[(gate.ref.node, gate.ref.port)]
            subject = self.nodes[gate.ref.node].inputs["subject"].ref
            matches = [inputs[name] for name, value in node.inputs.items() if value.ref == subject]
            if (not isinstance(receipt, dict) or receipt.get("policy") != gate.policy
                    or receipt.get("outcome") != "passed" or len(matches) != 1
                    or receipt.get("binding") != binding(matches[0])):
                raise BalagError("Compiled spatial operation received a foreign validation receipt.")

    def execute(self, node, inputs, gates):
        if node.id in self.source.nodes:
            return self.source.execute(node, inputs, gates)
        self.check(node, inputs, gates)
        if node.operation == "encode-field/v1":
            return self.field(node, inputs)
        if node.operation == "linked-master/v1":
            return self.master(node, inputs)
        if node.operation in ("validate-field/v1", "validate-master/v1"):
            subject = inputs["subject"]
            content = (inspect_field(subject, node.inputs["subject"].type)
                       if node.operation == "validate-field/v1" else inspect_master(subject, node.parameters))
            return {"policy": node.outputs["out"].policy, "content": content,
                    "outcome": "passed", "binding": binding(subject)}
        raise BalagError("Unsupported compiled spatial operation.")

    def field(self, node, inputs):
        from .spatial_binaural import _guard
        _guard()
        import numpy as np
        import soundfile as sf
        from .spatial_field_stream import _legs
        from .spatial_field_stream_render import _control_cache, _copy_pcm, _encode, _writer

        p = node.parameters
        value = {**p, "clock": {"source_clock": {"original_frame_at_file_zero": 0}}}
        key = digest({"operation": node.operation, "implementation": node.implementation,
                      "runtime": node.runtime, "parameters": p,
                      "inputs": {name: audio.key for name, audio in inputs.items()}})
        support = self.work / ("field-support-" + key)
        support.mkdir()
        first, last = p["profile"]["output_frames"]
        target = self.work / ("compiled-field-" + key + ".wav")
        with ExitStack() as stack:
            readers = {}
            points = {name for leg in _legs(p["scene"]) if leg["requires_identical_stereo"] for name in leg["files"]}
            for name, audio in inputs.items():
                reader = stack.enter_context(sf.SoundFile(audio.path))
                if (reader.frames, reader.channels, reader.samplerate) != (p["work"]["source_frames"], 2, 48000):
                    raise BalagError("Compiled field source geometry changed.")
                if name in points:
                    # Check the complete source, as the qualified field reader does.
                    for block in reader.blocks(blocksize=8192, dtype="float64", always_2d=True):
                        if not np.isfinite(block).all() or not np.array_equal(block[:, 0], block[:, 1]):
                            raise BalagError("Point projection requires finite identical stereo.")
                readers[name] = reader
            _encode(value, readers, support, _control_cache(value))
        with (support / "field.wav").open("rb") as source, _writer(target, last - first, 4, 0) as output:
            _copy_pcm(source, output, first - p["work"]["source_support_frames"][0], last - first, 4)
        return Audio(target, key)

    def master(self, node, inputs):
        from .spatial_binaural import _guard
        _guard()
        import numpy as np
        from . import spatial_master as core
        from .spatial_master_stage import speaker_header

        p = node.parameters
        profile, source = p["profile"], p["binding"]
        first, last = p["output_original_frames"]
        previous = inputs.get("predecessor")
        if first == 0:
            if previous is not None:
                raise BalagError("Original-zero compiled master cannot have a predecessor.")
            incoming = core.initial_state(profile, source)
        else:
            if previous is None or previous.chain_id != p["chain_id"]:
                raise BalagError("Compiled master requires its exact predecessor chain.")
            incoming = previous.state_out
            core.validate_state(incoming, profile, source)
            if incoming["next_original_frame"] != first:
                raise BalagError("Compiled master predecessor is not contiguous.")
        key = digest({"operation": node.operation, "implementation": node.implementation,
                      "runtime": node.runtime, "parameters": p, "field": inputs["field"].key,
                      "state_in": incoming["id"]})
        target = self.work / ("compiled-master-" + key + ".wav")
        processor = core.SpatialMaster(profile, source, state=incoming)
        count = len(core.channels(profile))
        matrix = core.layout(profile)["matrix_6_by_acn" if count == 6 else "matrix_12_by_acn"]
        with inputs["field"].path.open("rb") as field, target.open("xb") as output:
            field.seek(80)
            output.write(speaker_header(last - first, profile))
            for frame in range(first, last, core.BLOCK_FRAMES):
                frames = min(core.BLOCK_FRAMES, last - frame)
                raw = field.read(frames * 16)
                if len(raw) != frames * 16:
                    raise BalagError("Truncated compiled field during mastering.")
                fields = np.frombuffer(raw, dtype="<f4").reshape(frames, 4).astype(np.float64)
                if not np.isfinite(fields).all():
                    raise BalagError("Nonfinite compiled field during mastering.")
                decoded = np.empty((frames, count), dtype="<f4")
                for channel, weights in enumerate(matrix):
                    column = fields[:, 0] * weights[0]
                    for k in range(1, 4):
                        column += fields[:, k] * weights[k]
                    decoded[:, channel] = column
                decoded[:, 3] = 0
                output.write(processor.process_block(decoded.tobytes(), first_original_frame=frame))
            if field.read(1):
                raise BalagError("Compiled field exceeds its declared master interval.")
        return MasterBlock(Audio(target, key), incoming, processor.checkpoint(), p["chain_id"])
