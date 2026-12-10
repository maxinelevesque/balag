"""Guarded immutable master chunks over verified field components/predecessors."""
from pathlib import Path
import shutil
import tempfile
import uuid

from .errors import BalagError
from . import spatial_master as core, spatial_master_stage as stage


def render(field, profile, output, *, output_frames=None, predecessor=None, predecessor_id=None):
    from .spatial_binaural import _guard
    _guard()
    from .authoring import _directory
    from .job_transport import _publish_new
    from .spatial_field_stream_export import read_export as read_field
    from .spatial_field_export import write_json
    from .bounded_io import read_json
    from .runtime import audio_job

    field_root = _directory(field)
    record, field_plan = read_field(field_root)
    profile = core.normalize(read_json(profile, 16384) if isinstance(profile, (str, Path)) else profile)
    selected = stage._selection(output_frames, field_plan["profile"]["output_frames"])
    output = Path(output).absolute()
    _directory(output.parent)
    if output.is_relative_to(field_root) or (predecessor is not None and output.is_relative_to(_directory(predecessor))):
        raise BalagError("Master outputs must be outside immutable input exports.")
    if output.exists() or output.is_symlink():
        old, value = stage.read_export(output)
        if (value["field_export_id"] != record["id"] or value["profile_id"] != stage.digest(profile)
                or value["output_original_frames"] != selected or value["predecessor_id"] != predecessor_id):
            raise BalagError("Existing master export binds another source/profile/clock/predecessor.")
        if predecessor_id is not None:
            if predecessor is None or stage.read_export(predecessor)[0]["id"] != predecessor_id:
                raise BalagError("Completed master request has a different predecessor.")
        return {"execution": "not_started_complete_export", "preserved_implementation": old["implementation"]["id"],
                "export": stage.inspect_export(output, max_bytes=131072)}
    value = stage.plan(field_root, profile, output_frames=selected, predecessor=predecessor, predecessor_id=predecessor_id)
    temporary = Path(tempfile.mkdtemp(prefix=".master-stage-", dir=output.parent))
    try:
        with audio_job():
            first, last = selected
            write_json(temporary / "plan.json", value, maximum=stage.MAX_METADATA)
            write_json(temporary / "field-proof.json", stage._field_proof(record, field_plan), maximum=stage.MAX_METADATA)
            shutil.copyfile(field_root / "field.wav", temporary / "input-field.wav")
            if first == 0:
                incoming = core.initial_state(profile, value["source_binding"])
                write_json(temporary / "state-in.json", incoming)
                parent = {"contract": "spatial-master-predecessor-v1", "export_id": None, "receipt": None}
                prefix = b""
            else:
                parent_record, _ = stage.read_export(predecessor)
                if parent_record["id"] != predecessor_id:
                    raise BalagError("Master predecessor changed after planning.")
                shutil.copyfile(Path(predecessor) / "state-out.json", temporary / "state-in.json")
                incoming = read_json(temporary / "state-in.json", stage.MAX_METADATA)
                prefix = stage._history(Path(predecessor) / "tail.f32", min(stage.HISTORY, first), profile)
                parent = {"contract": "spatial-master-predecessor-v1", "export_id": predecessor_id, "receipt": parent_record}
            write_json(temporary / "predecessor.json", parent, maximum=stage.MAX_METADATA)
            (temporary / "prefix.f32").write_bytes(prefix)
            processor = core.SpatialMaster(profile, value["source_binding"], state=incoming)
            channels = len(core.channels(profile))
            stride = channels*4
            matrix = value["layout"]["matrix_6_by_acn" if channels == 6 else "matrix_12_by_acn"]
            import numpy as np
            header = stage.field_header(field_plan["profile"]["output_frames"][1]-field_plan["profile"]["output_frames"][0], 4, channel_mask=0)
            history = prefix
            with (temporary / "input-field.wav").open("rb") as source, (temporary / "speakers.wav").open("xb") as target:
                source.seek(len(header)+(first-value["source_field_frames"][0])*16)
                target.write(stage.speaker_header(last-first, profile))
                for frame in range(first, last, core.BLOCK_FRAMES):
                    count = min(core.BLOCK_FRAMES, last-frame)
                    raw = source.read(count*16)
                    if len(raw) != count*16:
                        raise BalagError("Truncated source field during mastering.")
                    fields = np.frombuffer(raw, dtype="<f4").reshape(count,4).astype(np.float64)
                    if not np.isfinite(fields).all():
                        raise BalagError("Master source field contains nonfinite PCM.")
                    decoded = np.empty((count,channels), dtype="<f4")
                    for channel, weights in enumerate(matrix):
                        column = fields[:,0]*weights[0]
                        for k in range(1,4):
                            column += fields[:,k]*weights[k]
                        decoded[:,channel] = column
                    decoded[:,3] = 0
                    mastered = processor.process_block(decoded.tobytes(), first_original_frame=frame)
                    target.write(mastered)
                    history = (history+mastered)[-stage.HISTORY*stride:]
            (temporary / "tail.f32").write_bytes(history)
            final = processor.checkpoint()
            write_json(temporary / "state-out.json", final)
            receipt = stage.seal({"contract": stage.CONTRACT, "plan_id": value["id"], "implementation": value["implementation"],
                "source_binding": value["source_binding"], "source_chain_id":value["source_chain_id"], "profile_id": value["profile_id"], "output_original_frames": selected,
                "state_in_id": incoming["id"], "state_out_id": final["id"],
                "files": {n:stage.file_fact(temporary / n) for n in sorted(stage.FILES)},
                "speaker_geometry": stage.speaker_info(temporary / "speakers.wav", last-first, profile), "statistics": final["statistics"],
                "scope": "Actual final-layout master PCM, state and speaker history over verified field component and predecessor. No headphone/codec or musical acceptance."})
            write_json(temporary / "receipt.json", receipt, maximum=stage.MAX_METADATA)
            stage.read_export(temporary)
            # Recheck the original complete field and predecessor as well as the
            # frozen consumed component before publishing the new immutable stage.
            if read_field(field_root) != (record,field_plan):
                raise BalagError("Source field changed during mastering.")
            if predecessor is not None and stage.read_export(predecessor)[0]["id"] != predecessor_id:
                raise BalagError("Master predecessor changed during processing.")
        _publish_new(temporary, output)
    except BaseException:
        if temporary.exists():
            temporary.rename(output.with_name(output.name+"-incomplete-"+uuid.uuid4().hex[:12]))
        raise
    return {"execution": "complete", "export": stage.inspect_export(output, max_bytes=131072)}
