"""Passive exact file inventories including ordinary zero-byte job locks."""

import hashlib
from pathlib import Path
import stat


def filemap(directory):
    from balag import jobs

    directory = Path(directory)
    result = {}
    for path in sorted(directory.rglob("*")):
        attributes = path.lstat()
        if stat.S_ISDIR(attributes.st_mode):
            continue
        assert stat.S_ISREG(attributes.st_mode) and attributes.st_nlink == 1
        name = path.relative_to(directory).as_posix()
        if attributes.st_size == 0:
            assert name in ("job.lock", "cache.lock")
            result[name] = {"bytes": 0, "sha256": hashlib.sha256(b"").hexdigest()}
        else:
            result[name] = jobs._hash_file(path)
    return result
