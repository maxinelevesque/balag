"""Bootstrap-safe bounded snapshot file bindings; no balag, audio or provider imports."""

import hashlib
from pathlib import Path
import re
import stat


def bindings(directory):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Surround attachment requires a real snapshot directory")
    rows = {}
    for path in sorted(directory.rglob("*")):
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            if path.relative_to(directory).as_posix() not in ("content", "chunks"):
                raise ValueError("Unexpected surround snapshot directory")
            continue
        name = path.relative_to(directory).as_posix()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not 0 < info.st_size <= 128 * 1024**2
            or not re.fullmatch(
                r"manifest\.json|content/(plan\.json|receipt\.json|stereo\.mp3|binaural\.mp3|ATTRIBUTION\.txt)|chunks/frames-[0-9]{8}-[0-9]{8}\.tar\.gz",
                name,
            )
        ):
            raise ValueError("Invalid surround snapshot attachment member")
        with path.open("rb") as source:
            rows[name] = {
                "bytes": info.st_size,
                "sha256": hashlib.file_digest(source, "sha256").hexdigest(),
            }
            after = path.lstat()
            if any(
                getattr(info, k) != getattr(after, k)
                for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            ):
                raise ValueError("Surround attachment changed during binding")
    required = {
        "manifest.json",
        *(
            "content/" + n
            for n in ("plan.json", "receipt.json", "stereo.mp3", "binaural.mp3", "ATTRIBUTION.txt")
        ),
    }
    if (
        not required <= rows.keys()
        or not 7 <= len(rows) <= 134
        or sum(x["bytes"] for x in rows.values()) > 512 * 1024**2
    ):
        raise ValueError("Surround attachment exceeds fixed snapshot bounds")
    return rows
