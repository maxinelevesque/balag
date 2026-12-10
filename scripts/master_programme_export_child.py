"""Installed saved-master consumer; durable programme cache, no source restoration."""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import time
import uuid


def cached_programme(cache, expected_id, first_input=None):
    """Closed immutable objects plus append-only publication, without FS rename.

    The caller commits the owned Volume before another invocation reloads it.
    Neither an unfinished directory nor a completion record replaces byte checks.
    """
    from balag import master_programme as programme, jobs
    from balag.bounded_io import read_json
    from balag.errors import BalagError
    from balag.spatial_master_stage import seal

    if not programme._hash(expected_id):
        raise BalagError("A programme content identity is required.")
    cache = Path(cache)
    cache.mkdir(exist_ok=True, parents=True)
    cache = cache.resolve(strict=True)
    records = sorted(cache.glob(expected_id + "-*.ready.json"))
    if len(records) > 64:
        raise BalagError("Programme publication inventory exceeds64entries.")
    for path in records:
        jobs._hash_file(path, maximum=4096)
        value = jobs._unseal(read_json(path, 4096), "id")
        slot = path.name.removesuffix(".ready.json")
        suffix = slot.removeprefix(expected_id + "-")
        if (
            set(value) != {"contract", "programme_id", "object", "id"}
            or value["contract"] != "master-programme-publication-v1"
            or value["programme_id"] != expected_id
            or value["object"] != slot
            or len(suffix) != 32
            or any(c not in "0123456789abcdef" for c in suffix)
        ):
            raise BalagError("Foreign programme cache publication.")
        target = cache / slot
        programme.read(target, expected_id=expected_id)
        return target, True
    if first_input is None:
        raise BalagError(
            "Programme is absent from durable storage; provide its first authenticated upload."
        )
    value = programme.read(first_input, expected_id=expected_id)
    needed = programme.summary(value)["pcm_bytes"] + programme.MAX_METADATA
    used = sum(p.stat().st_size for p in cache.rglob("*") if p.is_file())
    if used + needed > 16 * 1024**3:
        raise BalagError(
            "Programme cache exceeds its16GiBbudget; retain pinned objects and perform explicit cleanup."
        )
    slot = expected_id + "-" + uuid.uuid4().hex
    target = cache / slot
    # copytree's exclusive mkdir refuses collisions; no existing object is changed.
    shutil.copytree(first_input, target)
    programme.read(target, expected_id=expected_id)
    value = seal(
        {"contract": "master-programme-publication-v1", "programme_id": expected_id, "object": slot}
    )
    with (cache / (slot + ".ready.json")).open("x") as stream:
        json.dump(value, stream)
    return target, False


def main():
    p = argparse.ArgumentParser()
    for name in ("installed", "cache", "programme-id", "output"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--input")
    p.add_argument("--prepare-only", action="store_true")
    a = p.parse_args()
    sys.path[:0] = [a.installed, str(Path(__file__).resolve().parents[1])]
    import balag

    assert Path(balag.__file__).parent == Path(a.installed) / "balag"
    from scripts.honey_immersive_consumer import encode_programme

    t = time.monotonic()
    times = {}
    target, hit = cached_programme(a.cache, a.programme_id, a.input)
    times["cache_lookup_or_publish_seconds"] = time.monotonic() - t
    output = Path(a.output)
    output.mkdir()
    if a.prepare_only:
        (output / "prepared.json").write_text(
            json.dumps({"programme_id": a.programme_id, "programme_cache_hit": hit, "times": times})
            + "\n"
        )
        return
    t = time.monotonic()
    encoded = encode_programme(target, output / "review.zip", expected_id=a.programme_id)
    times["consumer_seconds"] = time.monotonic() - t
    state = {
        "contract": "master-programme-export-result-v1",
        "programme_id": a.programme_id,
        "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
        "programme_cache_hit": hit,
        "times": times,
        "review": encoded,
        "provider_task_id": os.environ["MODAL_TASK_ID"],
        "source_restore": "not_started",
        "master_processing": "not_started",
        "scope": "Actual saved-master verification and codec export; no new source/field/master DSP or musical preference.",
    }
    (output / "attempt.json").write_text(json.dumps(state, indent=2) + "\n")


if __name__ == "__main__":
    main()
