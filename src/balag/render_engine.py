"""Immutable compiled engines and one native activation per warm worker.

Native context is entered and closed in its own Context. Each method executes in
a copy, so ContextVar bindings work when Modal calls arrive on different threads.
"""

from contextlib import ExitStack
from contextvars import Context
from pathlib import Path
import re
import shutil

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError

CONTRACT = "compiled-engine-v2"
HASH = re.compile(r"[a-f0-9]{64}\Z")


def native_inventory(directory):
    from . import circuit_native2 as native

    root = _directory(directory)
    bundle = native.read(root)
    files = {path.name: jobs._hash_file(path, maximum=4*1024**2) for path in root.iterdir()}
    return {"manifest_id": bundle.id, "models": list(bundle.models), "files": files}


def read(directory, *, expected_id):
    root = _directory(directory)
    value = jobs._unseal(read_json(root / "request.json", 65536), "id")
    if (set(value) != {"contract", "source_commit", "engine", "runtime_id", "native", "id"}
            or value["contract"] != CONTRACT or value["id"] != expected_id
            or not isinstance(value["runtime_id"], str) or not HASH.fullmatch(value["runtime_id"])
            or not isinstance(value["source_commit"], str)
            or re.fullmatch(r"[a-f0-9]{40}", value["source_commit"]) is None
            or jobs._hash_file(root / "engine.tar.gz", maximum=32*1024**2) != value["engine"]):
        raise BalagError("Compiled engine/runtime/archive binding differs.")
    wanted = {"request.json", "engine.tar.gz"}
    if value["native"] is not None:
        if native_inventory(root / "native") != value["native"]:
            raise BalagError("Compiled native engine inventory differs.")
        wanted.add("native")
    if {path.name for path in root.iterdir()} != wanted:
        raise BalagError("Unregistered compiled engine member.")
    return value


def publish(storage, archive, commit, runtime_id, *, native_directory=None):
    import hashlib
    from .render_calls import save

    native = native_inventory(native_directory) if native_directory is not None else None
    value = jobs._seal({"contract": CONTRACT, "source_commit": commit,
        "engine": {"bytes": len(archive), "sha256": hashlib.sha256(archive).hexdigest()},
        "runtime_id": runtime_id, "native": native}, "id")
    base = Path(storage) / "compiled-engines" / value["id"]
    if not base.exists():
        base.mkdir(parents=True)
        (base / "engine.tar.gz").write_bytes(archive)
        if native is not None:
            shutil.copytree(native_directory, base / "native")
            if native_inventory(base / "native") != native:
                raise BalagError("Native engine changed during publication.")
        save(base / "request.json", value)  # Closed marker last; no Volume rename.
    if read(base, expected_id=value["id"]) != value:
        raise BalagError("Existing compiled engine conflicts; preserve it.")
    return value["id"]


class NativeRuntime:
    def __init__(self, directory=None, *, parent=None):
        self.directory = directory
        self.parent = parent
        self.context = Context()
        self.stack = ExitStack()

    def __enter__(self):
        if self.directory is not None:
            from .circuit_runtime import binding
            try:
                self.context.run(self.stack.enter_context, binding(self.directory, parent=self.parent))
            except BaseException:
                self.context.run(self.stack.close)
                raise
        return self

    def run(self, function, *args, **kwargs):
        return self.context.copy().run(function, *args, **kwargs)

    def __exit__(self, *args):
        self.context.run(self.stack.close)


def materialize_assets(source, inventory, output):
    """Authenticate authored assets once into private, writable worker scratch.

    Backends may generate recipe-derived tables beside these inputs. Such caches
    must never write into the shared immutable Volume or another worker's root.
    """
    import tempfile
    from .render_calls import _path
    from .job_transport import _publish_new

    source = _directory(source)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    _directory(output.parent)
    if not isinstance(inventory, dict) or len(inventory) > 512:
        raise BalagError("Compiled asset inventory exceeds its input bound.")
    total = 0
    with tempfile.TemporaryDirectory(prefix=".compiled-assets-", dir=output.parent) as folder:
        staged = Path(folder) / "assets"
        staged.mkdir()
        for name, fact in inventory.items():
            path = _path(source, name)
            target = staged / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as sink:
                actual = jobs._hash_file(path, copy_to=sink, maximum=256*1024**2)
            if actual != fact:
                raise BalagError("Compiled authored asset differs from its immutable input witness.")
            total += actual["bytes"]
            if total > 512*1024**2:
                raise BalagError("Compiled authored assets exceed512MiB.")
            target.chmod(0o400)
        _publish_new(staged, output)
    return output
