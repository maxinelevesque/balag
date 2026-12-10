"""Execute compiled source nodes using the accepted numerical kernels.

The caller owns admission, runtime/native bindings and unique attempt storage.
This module performs no source parsing and starts no concurrent workers itself.
"""

from dataclasses import dataclass
import os
from pathlib import Path

from .errors import BalagError
from .project import Project, digest
from .render_plan import computation_key


@dataclass(frozen=True)
class Audio:
    path: Path
    key: str
    witness: dict | None = None


@dataclass(frozen=True)
class Weighted:
    audio: Audio
    gain: float


class SourceOps:
    def __init__(self, compiled, *, asset_root, work, backend, runtime_id, gain_processor=None):
        from .render_compile import implementation

        self.compiled = compiled
        self.nodes = {n.id: n for n in compiled.plan.ordered()}
        expected_implementation = implementation()
        if any(n.implementation != expected_implementation or n.runtime != runtime_id for n in self.nodes.values()):
            raise BalagError("Compiled source operations differ from the installed implementation/runtime.")
        self.asset_root = Path(asset_root)
        self.work = Path(work)
        self.work.mkdir(parents=True, exist_ok=False)
        self.backend = backend
        self.runtime_id = runtime_id
        self.gain_processor = gain_processor
        self.traces = {}
        self.identities = {}

    def _project(self, timing):
        # Timing-only kernel context. No authored tracks, patterns or source load.
        return Project(self.asset_root, timing, {}, {}, [])

    def _gain(self, parameters):
        if self.gain_processor is not None:
            raise BalagError("Compiled gain processors are selected by the sealed operation policy.")
        if parameters["gain_backend"] == "streaming":
            from .gain_streaming import StreamingGainProcessor
            return StreamingGainProcessor()
        from .gain_automation import FfmpegGainProcessor
        return FfmpegGainProcessor()

    def execute(self, node, inputs, gates):
        """One logical operation; fused calls retain each returned node outcome."""
        from . import render_ir
        from .render_compile import IR_POLICY, PCM_POLICY

        self.check(node, inputs, gates)
        return self._execute(node, inputs, gates, render_ir, IR_POLICY, PCM_POLICY)

    def check(self, node, inputs, gates):
        """Every computation, including a cache hit, consumes its explicit gates."""
        if node.runtime != self.runtime_id or set(inputs) != set(node.inputs):
            raise BalagError("Compiled operation input/runtime binding differs.")
        if set(gates) != {(g.ref.node, g.ref.port) for g in node.gates}:
            raise BalagError("Compiled operation is missing an explicit validation gate.")
        for gate in node.gates:
            receipt = gates[(gate.ref.node, gate.ref.port)]
            validator = self.nodes[gate.ref.node]
            subject = validator.inputs["subject"].ref
            matching = [inputs[name] for name, value in node.inputs.items() if value.ref == subject]
            if (not isinstance(receipt, dict) or receipt.get("policy") != gate.policy
                    or receipt.get("outcome") != "passed" or len(matching) != 1
                    or receipt.get("binding") != _binding(matching[0])):
                raise BalagError("Compiled operation received a failing/foreign validation receipt.")

    def _execute(self, node, inputs, gates, render_ir, IR_POLICY, PCM_POLICY):
        p = node.parameters
        op = node.operation
        if op == "compiled-input/v1":
            return self.compiled.fragments[p["fragment_id"]]
        if op == "validate-ir/v1":
            subject = inputs["subject"]
            expected = self.nodes[node.inputs["subject"].ref.node].parameters["fragment_id"]
            render_ir.materialize(subject, expected_id=expected, asset_root=self.asset_root)
            return {"policy": IR_POLICY, "content": subject["id"], "outcome": "passed",
                    "binding": _binding(subject)}
        if op == "validate-pcm/v1":
            from .render_journal import _wav_receipt

            subject = inputs["subject"]
            geometry = node.inputs["subject"].type
            if geometry.start_frame != 0 or geometry.channels != 2:
                raise BalagError("Source validator requires full original-zero stereo history.")
            fd = os.open(subject.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fact = _wav_receipt(fd, subject.path.name, geometry.sample_rate, geometry.end_frame)
            finally:
                os.close(fd)
            return {"policy": PCM_POLICY, "content": fact, "outcome": "passed",
                    "binding": _binding(subject)}
        if op == "synthesize/v1":
            voice = inputs["voice"]
            target = self.work / (p["raw_key"] + ".wav")
            expected = self.nodes[node.inputs["voice"].ref.node].parameters["fragment_id"]
            render_ir.render_track(voice, expected_id=expected, asset_root=self.asset_root,
                                   output=target, backend=self.backend)
            return Audio(target, p["raw_key"])
        if op == "effects/v1":
            from .render8 import _process

            audio = inputs["audio"]
            detectors = {name.removeprefix("detector/"): {"path": value.path, "hash": value.key}
                         for name, value in inputs.items() if name.startswith("detector/")}
            path, key = _process(audio.path, audio.key, p["spec"], p["label"], self._project(p["timing"]),
                                 self.work, False, None, None, None, self.identities,
                                 detectors=detectors, traces=self.traces)
            return Audio(path, key)
        if op == "send/v1":
            from .bus_render import _GainCache

            audio, send = inputs["audio"], p["send"]
            if "automation" in send:
                geometry = node.inputs["audio"].type
                gains = _GainCache(self._gain(p), self.work, geometry.sample_rate, geometry.end_frame, False)
                path, key = gains.materialize(audio.path, audio.key, send["automation"])
                return Weighted(Audio(path, key), 1.0)
            return Weighted(audio, send["gain"])
        if op == "sum-senders/v1":
            from .bus_render import _audio_cache, _ffmpeg

            rate = p["timing"]["sample_rate"]
            frames = node.outputs["out"].end_frame
            arguments, filters = [], []
            for index, name in enumerate(p["sender_order"]):
                value = inputs[name]
                arguments += ["-i", str(value.audio.path)]
                filters.append(f"[{index}:a]volume={value.gain:.17g}:precision=double[s{index}]")
            members = "".join(f"[s{i}]" for i in range(len(inputs)))
            filters.append(f"{members}amix=inputs={len(inputs)}:normalize=0:dropout_transition=0,"
                           f"apad=whole_len={frames},atrim=end_sample={frames},asetpts=PTS-STARTPTS[bus]")
            # This key names new materialization; float operation/order is the existing bus kernel.
            key = computation_key(node, {name: digest({"audio": value.audio.key, "gain": value.gain})
                                         for name, value in inputs.items()})
            target = self.work / ("compiled-sum-" + key + ".wav")
            _audio_cache(target, False, [*_ffmpeg(), *arguments, "-filter_complex_threads", "1",
                                        "-filter_complex", ";".join(filters), "-map", "[bus]", "-ar", str(rate),
                                        "-ac", "2", "-c:a", "pcm_f32le", "-map_metadata", "-1"])
            return Audio(target, key)
        if op == "contribution/v1":
            from .bus_render import _GainCache, _audio_cache, _ffmpeg

            geometry = node.outputs["out"]
            gains = _GainCache(self._gain(p) if p["return_lane"] or p["master_lane"] else None,
                               self.work, geometry.sample_rate, geometry.end_frame, False)
            audio = inputs["audio"]
            if p["return_lane"]:
                path, key = gains.materialize(audio.path, audio.key, p["return_lane"])
                audio = Audio(path, key)
            key = computation_key(node, {"audio": audio.key})
            target = self.work / ("compiled-contribution-" + key + ".wav")
            filters = (f"volume={p['master_gain']}" if p["group"] == "track" else
                       f"volume={p['return_gain']:.17g},volume={p['master_gain']}")
            _audio_cache(target, False, [*_ffmpeg(), "-filter_threads", "1", "-i", str(audio.path),
                                        "-af", filters, "-c:a", "pcm_f32le"])
            if p["master_lane"]:
                target, key = gains.materialize(target, key, p["master_lane"])
            return Audio(target, key)
        raise BalagError("Unsupported compiled source operation: " + op)


def _binding(value):
    # Invocation-local identity; it is never a persisted byte-validation waiver.
    # Physical transport must authenticate bytes before constructing Audio values.
    if isinstance(value, Audio):
        return digest({"path": str(value.path), "key": value.key})
    if isinstance(value, dict):
        return digest(value)
    raise BalagError("Unsupported validation subject.")


def execute_serial(compiled, ops):
    """Qualification/reference executor, not the Modal orchestration adapter."""
    values = {}
    outcomes = []
    for node in compiled.plan.ordered():
        inputs = {name: values[(value.ref.node, value.ref.port)] for name, value in node.inputs.items()}
        gates = {(gate.ref.node, gate.ref.port): values[(gate.ref.node, gate.ref.port)] for gate in node.gates}
        result = ops.execute(node, inputs, gates)
        values[(node.id, "out")] = result
        outcomes.append(node.id)
    return {name: values[(value.ref.node, value.ref.port)] for name, value in compiled.plan.outputs.items()}, outcomes
