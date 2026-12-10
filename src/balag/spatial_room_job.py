"""Remote ordinary-job adapter over the qualified bounded static room engine."""

import importlib.metadata
import json
from pathlib import Path
import sys
import tempfile

from .errors import BalagError
from .project import digest
from .spatial_binaural import _guard


def response_runtime():
    return {"numpy": importlib.metadata.version("numpy"), "python": sys.version}


def validate_receipt(paths, receipt, request, pose_id):
    """Passive typed closure over the qualified music receipt and actual RIRs."""
    from . import jobs, spatial_room_bundle as bundle
    from .bounded_io import read_json
    from .spatial_room_render import identity as music_identity
    from .spatial_room_scene import PROBE_AMPLITUDE
    from .spatial_reports import measurements

    scene = request["spatial"]["scene"]
    if (receipt.get("room") != scene["room"] or receipt.get("receiver") != scene["receiver"]
            or receipt.get("room_implementation") != music_identity()
            or type(receipt.get("dropped_tail_sample_peak")) not in (int, float)
            or not 0 <= receipt["dropped_tail_sample_peak"] <= 1e-7):
        raise BalagError("Room job differs from its qualified engine/room/tail policy.")
    legacy = dict(receipt)
    original_id = legacy.pop("room_render_receipt_id", None)
    legacy["implementation"] = legacy.pop("room_implementation")
    legacy["contract"] = "spatial-early-room-music-v1"
    for name in ("filter_metadata", "response_runtime", "response_bundle", "id"):
        legacy.pop(name, None)
    if digest(legacy) != original_id:
        raise BalagError("Room production wrapper differs from its underlying qualified music receipt.")
    runtime = receipt.get("response_runtime")
    if (not isinstance(runtime, dict) or set(runtime) != {"numpy", "python"}
            or receipt.get("runtime", {}).get("python") != runtime["python"]
            or receipt.get("runtime", {}).get("libraries", {}).get("numpy") != runtime["numpy"]):
        raise BalagError("Room response and convolution runtimes differ.")
    with bundle.opened(paths["responses"], scene, pose_id, expected_runtime=runtime,
                       expected_filter_metadata=receipt["filter_metadata"]) as (manifest, responses):
        if receipt.get("response_bundle") != {"manifest_id": manifest["id"], **jobs._hash_file(paths["responses"])}:
            raise BalagError("Room music is bound to a different response bundle.")
        if set(receipt.get("sources", {})) != {s["id"] for s in scene["sources"]}:
            raise BalagError("Room music must retain observations for every point object.")
        for source in scene["sources"]:
            row = receipt["sources"][source["id"]]
            response = read_json(responses[source["id"]].with_suffix(".receipt.json"), 512 * 1024)
            expected = {"id": response["id"], "response_id": response["response_id"],
                "wav_sha256": response["file_sha256"], "pcm_sha256": response["pcm_sha256"],
                "scene_id": request["spatial"]["scene_id"], "source_id": source["id"], "pose_id": pose_id,
                "receiver_kind": "measured_head", "role": "model-generated-directional-room-response",
                "probe_amplitude_divisor": PROBE_AMPLITUDE}
            if row.get("response") != expected or row.get("tracks") != source["signal"]["tracks"]:
                raise BalagError("Room music source differs from its actual typed response/track partition.")
    measurements(receipt)


def render_pose(scene, pose_id, job, sofa, paths, *, response_bundle=None):
    _guard()
    from . import jobs, job_spatial, spatial_room_bundle as bundle
    from .bounded_io import read_json
    from .spatial_room_response import render_response
    from .spatial_room_render import render_music
    from .spatial_room_scene import normalize
    from .spatial_sofa import SofaFilters

    request = jobs._request(Path(job))
    if request.get("spatial", {}).get("scene") != normalize(scene):
        raise BalagError("Room job scene must match its immutable ordinary receiver request.")
    with SofaFilters(sofa, 48000) as receiver:
        metadata = receiver.metadata
    runtime = response_runtime()
    with tempfile.TemporaryDirectory(prefix=".room-job-", dir=Path(paths["audio"]).parent) as temporary:
        if response_bundle is None:
            responses = {}
            for source in scene["sources"]:
                wav = Path(temporary) / (source["id"] + ".wav")
                render_response(scene, source["id"], pose_id, sofa, wav)
                responses[source["id"]] = wav.with_suffix(".receipt.json")
            manifest = bundle.pack(scene, pose_id, responses, paths["responses"], runtime=runtime, filter_metadata=metadata)
        else:
            jobs._hash_file(Path(response_bundle), maximum=bundle.MAX_BYTES)
            if Path(paths["responses"]).exists() or Path(paths["responses"]).is_symlink():
                raise BalagError("Room job requires new response/output files.")
            with Path(paths["responses"]).open("xb") as destination, Path(response_bundle).open("rb") as source:
                copied = 0
                while block := source.read(65536):
                    copied += len(block)
                    if copied > bundle.MAX_BYTES:
                        raise BalagError("Room response copy exceeds its16MiB bound.")
                    destination.write(block)
            manifest = bundle.inspect(paths["responses"], scene, pose_id,
                                      expected_runtime=runtime, expected_filter_metadata=metadata)
        with bundle.opened(paths["responses"], scene, pose_id, expected_runtime=runtime,
                           expected_filter_metadata=metadata) as (_, responses):
            record = render_music(scene, pose_id, job, responses, paths["audio"])
    record.update(room_render_receipt_id=record["id"], room_implementation=record["implementation"],
                  implementation=job_spatial.implementation(), contract="spatial-room-production-render-v1",
                  filter_metadata=metadata, response_runtime=runtime,
                  response_bundle={"manifest_id": manifest["id"], **jobs._hash_file(paths["responses"])})
    record["id"] = digest({k: v for k, v in record.items() if k != "id"})
    Path(paths["receipt"]).write_text(json.dumps(record, indent=2, allow_nan=False) + "\n")
    if read_json(paths["receipt"], 512 * 1024) != record:
        raise BalagError("Room job receipt changed during publication.")
    return record
