"""Guarded serial checkpoint rendering; only absent original-clock work executes."""

import os
from pathlib import Path
import shutil
import uuid

from .authoring import _directory
from .errors import BalagError
from .job_transport import _publish_new
from .spatial_field_sequence import plan, semantic_id, child_plan, MAX_CHUNKS, MAX_BYTES
from .spatial_field_sequence_cache import initialize, locked, read_binding, _inspect
from .spatial_field_stream import same_source_plan
from .spatial_field_stream_export import read_export
from .spatial_field_stream_render import render as render_chunk


def render(job, profile, cache, *, stop_after_chunks=None):
    from .spatial_binaural import _guard

    _guard()  # Before paths, checkpoint mutation, numerical imports or native lookups.
    if stop_after_chunks is not None and (
        type(stop_after_chunks) is not int or not 0 <= stop_after_chunks <= MAX_CHUNKS
    ):
        raise BalagError("stop-after-chunks must be an integer0..128 or omitted.")
    value = plan(job, profile, max_bytes=4 * 1024**2)
    job = _directory(job)
    cache = Path(os.path.abspath(cache))
    if cache.is_relative_to(job):
        raise BalagError("Field sequence work must be outside the immutable source job.")
    initialize(cache, value)
    newly = []
    with locked(cache) as root:
        stored, _ = read_binding(root)
        if stored is None or semantic_id(stored) != semantic_id(value):
            raise BalagError("Field sequence cache source/profile/work changed before rendering.")
        state = _inspect(root)
        if not state["pending_indices"]:
            return {
                "execution": "not_started_complete_chunks",
                "newly_rendered_indices": [],
                "cache": state,
            }
        for index in state["pending_indices"]:
            if stop_after_chunks is not None and len(newly) >= stop_after_chunks:
                break
            row = stored["work"]["chunks"][index]
            maximum = row["work"]["budget"]["maximum_derivative_bytes"]
            if state["chunk_bytes"] + state["retained_incomplete_bytes"] + maximum > MAX_BYTES:
                raise BalagError(
                    "Retained incomplete work leaves insufficient sequence cache budget; preserve/archive it before resuming."
                )
            if shutil.disk_usage(root).free < 2 * maximum + 4 * 1024**2:
                raise BalagError(
                    "Insufficient disk for the next bounded field checkpoint and its temporary support."
                )
            attempt = root / "attempts" / ("render-" + uuid.uuid4().hex[:12])
            attempt.mkdir()
            output = attempt / "chunk"
            # A failure deliberately keeps this attempt and all previously completed chunks.
            render_chunk(job, row["profile"], output)
            record, actual = read_export(output)
            if not same_source_plan(actual, child_plan(stored, index)):
                raise BalagError(
                    "Rendered checkpoint differs from the planned original source/profile/work."
                )
            _publish_new(output, root / "bundle/chunks" / row["key"])
            attempt.rmdir()
            newly.append(index)
            state = _inspect(root)
            from .progress import emit

            emit("field-sequence", "complete", item="checkpoint:" + str(index))
    return {
        "execution": "paused_after_checkpoint" if state["pending_indices"] else "chunks_complete",
        "newly_rendered_indices": newly,
        "cache": state,
        "scope": "Closed field checkpoints only; continuous auditions/final sequence publication are separate.",
    }


def export(job, profile, cache, output, *, stop_after_chunks=None):
    """Public checkpoint/resume/final-publication path, preserving completed exports."""
    from .spatial_binaural import _guard

    _guard()
    from .spatial_field_sequence_export import (
        read_export as read_sequence,
        inspect_export,
        finalize,
        identity,
    )

    value = plan(job, profile, max_bytes=4 * 1024**2)
    output = Path(os.path.abspath(output))
    cache = Path(os.path.abspath(cache))
    _directory(output.parent)
    if (
        output.is_relative_to(_directory(job))
        or output.is_relative_to(cache)
        or cache.is_relative_to(output)
    ):
        raise BalagError(
            "Sequence cache/output must be disjoint and outside the immutable source job."
        )
    if output.exists() or output.is_symlink():
        record, stored = read_sequence(output)
        if semantic_id(stored) != semantic_id(value):
            raise BalagError(
                "Existing sequence binds different source/profile/work; use a new output."
            )
        return {
            "execution": "not_started_complete_export",
            "preserved_implementation": record["implementation"]["id"],
            "current_implementation": identity()["id"],
            "export": inspect_export(output),
        }
    result = render(job, profile, cache, stop_after_chunks=stop_after_chunks)
    if result["cache"]["pending_indices"]:
        return result
    # Revalidate source provenance immediately before final assembly/publication.
    if semantic_id(plan(job, profile, max_bytes=4 * 1024**2)) != semantic_id(value):
        raise BalagError("Canonical sequence source changed before publication.")
    return finalize(cache, output)
