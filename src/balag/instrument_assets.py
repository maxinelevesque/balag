"""Pure shared discovery for immutable sample material consumed by a voice."""

from .errors import BalagError


def sample_ids(patch):
    result = set()
    if "sample" in patch:
        result.add(patch["sample"])
    excitation = patch.get("excitation", {})
    if excitation.get("kind") == "sample":
        result.add(excitation["sample"])
    granular = patch.get("granular", {})
    if "sample" in granular:
        result.add(granular["sample"])
    if 'multisample' in patch:
        from .sample_map import sample_ids as mapped_ids
        result.update(mapped_ids(patch['multisample']))
    return result


def playback_sample(patch):
    ids = sample_ids(patch)
    if len(ids) > 1:
        raise BalagError("This voice backend supports one immutable sample source per instrument.")
    return next(iter(ids), None)
