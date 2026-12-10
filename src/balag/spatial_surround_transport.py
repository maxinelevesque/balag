"""Bounded closed12-file consumer surround capsules; no DSP/provider/source mutation."""

import gzip
import os
from pathlib import Path
import re
import tarfile
import tempfile

from . import jobs
from .authoring import _directory
from .errors import BalagError
from .job_transport import _publish_new
from .spatial_surround_export import read_export, FILES
from .spatial_surround import MAX_BYTES

NAMES = FILES | {"receipt.json"}


def export_capsule(directory, output):
    reader, members = read_export, NAMES
    source = _directory(directory)
    record, plan = reader(source)
    members = set(record["files"]) | {"receipt.json"}
    output = Path(os.path.abspath(output))
    parent = _directory(output.parent)
    if output.exists() or output.is_symlink() or output.is_relative_to(source):
        raise BalagError("Surround capsule requires a new file outside its immutable export.")
    with tempfile.TemporaryDirectory(prefix=".surround-pack-", dir=parent) as folder:
        frozen = Path(folder) / "export"
        frozen.mkdir()
        for name in sorted(members):
            with (frozen / name).open("xb") as target:
                jobs._hash_file(source / name, copy_to=target, maximum=MAX_BYTES)
        actual, actual_plan = reader(frozen)
        if actual != record or actual_plan != plan:
            raise BalagError("Surround export changed during capsule freezing.")
        packed = Path(folder) / "surround.tar.gz"
        with (
            packed.open("xb") as raw,
            gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as zipped,
        ):
            with tarfile.open(fileobj=zipped, mode="w|", format=tarfile.USTAR_FORMAT) as archive:
                for name in sorted(members):
                    member = tarfile.TarInfo(name)
                    member.size, member.mode = (frozen / name).stat().st_size, 0o600
                    with (frozen / name).open("rb") as stream:
                        archive.addfile(member, stream)
        metadata = jobs._hash_file(packed, maximum=MAX_BYTES)
        with output.open("xb") as target:
            try:
                copied = jobs._hash_file(packed, copy_to=target, maximum=MAX_BYTES)
                if copied != metadata:
                    raise BalagError("Surround capsule changed during transfer.")
            except BaseException:
                output.unlink(missing_ok=True)
                raise
    return {
        "contract": "spatial-surround-capsule-v1",
        "export_id": record["id"],
        "plan_id": plan["id"],
        **metadata,
    }


def import_capsule(archive_path, output, *, expected_export_id, expected_sha256):
    reader, members = read_export, NAMES
    if not all(
        isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v)
        for v in (expected_export_id, expected_sha256)
    ):
        raise BalagError("Surround import requires explicit export and archive SHA256 identities.")
    output = Path(os.path.abspath(output))
    parent = _directory(output.parent)
    if output.exists() or output.is_symlink():
        raise BalagError("Surround import requires a new destination.")
    with tempfile.TemporaryDirectory(prefix=".surround-import-", dir=parent) as folder:
        packed = Path(folder) / "incoming.tar.gz"
        with packed.open("xb") as target:
            row = jobs._hash_file(Path(archive_path), copy_to=target, maximum=MAX_BYTES)
        if row["sha256"] != expected_sha256:
            raise BalagError("Surround capsule differs from its explicit external SHA256.")
        staged = Path(folder) / "export"
        staged.mkdir()
        try:
            names, total = set(), 0
            with gzip.open(packed, "rb") as source:
                while True:
                    header = source.read(512)
                    if header == bytes(512):
                        padding = 512
                        while block := source.read(8192):
                            padding += len(block)
                            if padding > 10752 or any(block):
                                raise BalagError("Invalid surround capsule trailer.")
                        break
                    if len(header) != 512:
                        raise BalagError("Truncated surround capsule header.")
                    member = tarfile.TarInfo.frombuf(header, encoding="utf-8", errors="strict")
                    if (
                        member.name not in members
                        or member.name in names
                        or member.type != tarfile.REGTYPE
                        or not 0 < member.size <= MAX_BYTES
                        or (
                            member.uid,
                            member.gid,
                            member.uname,
                            member.gname,
                            member.mtime,
                            member.mode,
                        )
                        != (0, 0, "", "", 0, 0o600)
                    ):
                        raise BalagError("Invalid surround capsule member/inventory.")
                    names.add(member.name)
                    total += member.size
                    if total > MAX_BYTES:
                        raise BalagError("Surround capsule expansion exceeds512MiB.")
                    with (staged / member.name).open("xb") as target:
                        remaining = member.size
                        while remaining:
                            block = source.read(min(1024**2, remaining))
                            if not block:
                                raise BalagError("Truncated surround capsule data.")
                            target.write(block)
                            remaining -= len(block)
                    padding = source.read((-member.size) % 512)
                    if len(padding) != (-member.size) % 512 or any(padding):
                        raise BalagError("Invalid surround capsule member padding.")
            if names != members:
                raise BalagError("Surround capsule is missing required files.")
            record, plan = reader(staged)
            if record["id"] != expected_export_id:
                raise BalagError("Surround capsule differs from its explicit export identity.")
            _publish_new(staged, output)
        except (EOFError, tarfile.TarError, UnicodeError, OSError) as error:
            raise BalagError("Invalid surround capsule encoding or compressed stream.") from error
    return {
        "contract": "spatial-surround-import-v1",
        "export_id": record["id"],
        "plan_id": plan["id"],
        "files": len(names),
        "bytes": total,
    }
