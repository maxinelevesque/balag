"""Ordered mixed production chains with explicit detector/cache/trace bindings."""

import os
from pathlib import Path
import tempfile

from . import jobs
from .automation8 import context, effect_specs as legacy_specs
from .bounded_io import read_json
from .depth14 import StreamingDepthProcessor
from .errors import BalagError
from .production14 import BOUNDS
from .project import digest
from .progress import operation


def process_chain(
    source,
    upstream,
    spec,
    label,
    project,
    cache,
    refresh,
    track_processor,
    mix_processor,
    effect_processor,
    identities,
    *,
    legacy_process,
    depth_processor=None,
    detectors=None,
    traces=None,
):
    processor = depth_processor or StreamingDepthProcessor()
    identity = processor.identity()
    identities[label + ":depth"] = identity
    current, key = source, upstream
    pending = []
    detectors = detectors or {}
    traces = {} if traces is None else traces

    def legacy_group():
        nonlocal current, key
        if not pending:
            return
        compiled = legacy_specs(
            pending,
            project.config["tempo"],
            **context(project),
            scope="master" if label == "master" else "track",
        )
        current, key = legacy_process(
            current,
            key,
            compiled,
            label,
            project,
            cache,
            refresh,
            track_processor,
            mix_processor,
            effect_processor,
            identities,
        )
        pending.clear()

    for original, effect in zip(spec["chain"], spec["resolved_chain"], strict=True):
        studio = effect["op"] in ("colour_preamp", "tape_echo", "spectral_band", "convolve_ir")
        if effect["op"] not in BOUNDS and not studio:
            pending.append(original)
            continue
        legacy_group()
        impulse = None
        if effect["op"] == "convolve_ir":
            from .source23 import materialize
            effect, impulse = materialize(project,effect)
        active_processor, active_identity = processor, identity
        if studio:
            from .studio_stream23 import StreamingStudioProcessor
            active_processor = StreamingStudioProcessor()
            active_identity = active_processor.identity()
            identities[label + ":studio"] = active_identity
        detector = detectors.get(effect.get("sidechain_track"))
        if effect.get("sidechain_track") and detector is None:
            raise BalagError("Required post-insert detector is not materialized.")
        binding = {
            "upstream": key,
            "effect": effect,
            "detector_upstream": detector["hash"] if detector else None,
            "detector_stage": "post_complete_track_inserts_pre_master_gain",
            "processor": active_identity,
            "frames": round(
                project.duration_seconds * project.config["sample_rate"]
            ),
            "sample_rate": project.config["sample_rate"],
            "pipeline": digest(Path(__file__).read_text()),
        }
        key = digest(binding)
        output = cache / ("fx8-" + key + ".wav")
        receipt_path = cache / ("fx14-" + key + ".receipt.json")
        trace_path = (
            cache / ("fx14-" + key + ".gain.json") if effect["op"] == "compressor" else None
        )
        cached = False
        receipt = None
        if not refresh and receipt_path.exists() and output.exists():
            receipt = read_json(receipt_path, jobs.MAX_METADATA)
            if (
                receipt.get("receipt_id")
                != digest({k: v for k, v in receipt.items() if k != "receipt_id"})
                or receipt.get("binding") != binding
                or studio and receipt.get("contract") != "studio-stage-cache-v1"
            ):
                raise BalagError("Depth cache receipt identity differs from its bound inputs.")
            if jobs._hash_file(output) != receipt["audio"] or (
                trace_path is not None and jobs._hash_file(trace_path) != receipt["trace"]
            ):
                raise BalagError("Depth audio/trace cache bytes changed; refuse corrupt reuse.")
            cached = True
        with operation(
            "effect-chain", item=label + ":" + effect["id"], cache_path=output, cached=cached
        ):
            if not cached:
                if (
                    output.is_symlink()
                    or receipt_path.is_symlink()
                    or trace_path is not None
                    and trace_path.is_symlink()
                ):
                    raise BalagError("Depth cache must use regular files.")
                with tempfile.TemporaryDirectory(prefix=".depth-", dir=cache) as directory:
                    work = Path(directory)
                    temporary = work / "stage.wav"
                    temporary_trace = work / "gain.json" if trace_path is not None else None
                    summary = active_processor.process(
                        current,
                        temporary,
                        effect,
                        binding["sample_rate"],
                        binding["frames"],
                        detector=detector["path"] if detector else None,
                        trace=temporary_trace,
                        **({"impulse": impulse} if impulse is not None else {}),
                    )
                    receipt = {
                        "contract": "studio-stage-cache-v1" if studio else "depth-stage-cache-v1",
                        "binding": binding,
                        "audio": jobs._hash_file(temporary),
                        "trace": jobs._hash_file(temporary_trace) if temporary_trace else None,
                        "summary": summary,
                    }
                    receipt["receipt_id"] = digest(receipt)
                    if temporary_trace is not None:
                        temporary_trace.replace(trace_path)
                    temporary.replace(output)
                    from .render_journal import _atomic_json

                    descriptor = os.open(cache, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        _atomic_json(descriptor, receipt_path.name, receipt, jobs.MAX_METADATA)
                    finally:
                        os.close(descriptor)
        record = {
            "effect_id": effect["id"],
            "op": effect["op"],
            "upstream": binding["upstream"],
            "detector_track": effect.get("sidechain_track"),
            "detector_upstream": binding["detector_upstream"],
            "cache_key": key,
            "receipt_id": receipt["receipt_id"],
            "summary": receipt["summary"],
        }
        if trace_path is not None:
            record.update(
                trace_artifact="gain-" + key[:24] + ".json",
                trace_path=str(trace_path),
                trace_sha256=receipt["trace"]["sha256"],
            )
        traces[label + "/" + effect["id"]] = record
        current = output
    legacy_group()
    return current, key
