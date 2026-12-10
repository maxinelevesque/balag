"""Per-node reuse over the existing bounded immutable renderer artifact store.

Readers authenticate actual content; workers publish closed content and
computation indexes. Validation nodes always execute. Cache lifetime
and publication are independent of a whole plan, source label or physical call.
"""

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid

from . import jobs, render_ir
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .render_artifact_cache import Store, known, publish_closed, remember, reserve_bytes
from .render_plan import computation_key
from .render_source_ops import Audio, Weighted

OPS = frozenset(("synthesize/v1", "effects/v1", "send/v1", "sum-senders/v1", "contribution/v1",
                 "encode-field/v1", "linked-master/v1"))
HASH = re.compile(r"[a-f0-9]{64}\Z")
SIDE = re.compile(r"fx14-[a-f0-9]{64}\.(?:receipt|gain)\.json\Z")
MAX_META = 1024**2


class Cache:
    def __init__(self, storage, *, asset_root=None):
        self.storage = _directory(storage)
        self.asset_root = Path(asset_root) if asset_root is not None else self.storage
        self.root = self.storage / "renderer-stages"
        self.blobs = Store(self.root, {"contract": "compiled-content-objects-v1"})
        self.legacy_index = self.root / "compiled-node-index-v1"
        self.index = self.root / "compiled-node-index-v2"
        self.index.mkdir(exist_ok=True)
        _directory(self.index)
        self._facts = {}  # Invocation-local, never serialized or retained across workers.
        self._moved = {}  # Producer files this invocation moved into the store: path -> witness.

    def fact(self, path):
        path = Path(path)
        _directory(path.parent)
        info = path.lstat()
        before = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BalagError("Compiled content requires an unlinked regular file.")
        previous = self._facts.get(path)
        if previous and previous[0] == before:
            return previous[1]
        actual = jobs._hash_file(path, maximum=256*1024**2)
        remember(path, actual)
        after = path.lstat()
        if before != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_nlink):
            raise BalagError("Compiled content changed during authentication.")
        self._facts[path] = (before, actual)
        return actual

    def object(self, fact, *, metadata=False):
        if (type(fact) is not dict or set(fact) != {"bytes", "sha256"}
                or type(fact["bytes"]) is not int or not 0 < fact["bytes"] <= 256*1024**2
                or type(fact["sha256"]) is not str or not HASH.fullmatch(fact["sha256"])):
            raise BalagError("Invalid compiled content witness.")
        name = ("meta-" if metadata else "obj-") + fact["sha256"] + (".json" if metadata else ".wav")
        found = self.blobs.lookup(name)
        if found is None:
            return None
        folder, value = found
        if value["files"][name] != fact:
            raise BalagError("Canonical compiled content differs from its witness.")
        return folder / name

    def promote_file(self, path, *, metadata=False, expected=None, move=False):
        local = os.path.abspath(path)
        moved = self._moved.get(local)
        if moved is not None and not os.path.lexists(local):
            # Several logical outputs of one call can share a producer file (e.g. a
            # weighted send of a return). The first publication moved it; later
            # references resolve the same authenticated canonical object.
            if expected is not None and moved != expected:
                raise BalagError("Compiled content changed after admission.")
            found = self.object(moved, metadata=metadata)
            if found is None:
                raise BalagError("Moved compiled content is missing from the store.")
            return found, moved
        fact = expected if expected is not None and known(path, expected) else self.fact(path)
        if expected is not None and fact != expected:
            raise BalagError("Compiled content changed after admission.")
        name = ("meta-" if metadata else "obj-") + fact["sha256"] + (".json" if metadata else ".wav")
        self.blobs.publish(name, {name: Path(path)}, expected_facts={name: fact}, move=move)
        if move and not os.path.lexists(local):
            self._moved[local] = fact
        return self.object(fact, metadata=metadata), fact

    def canonical(self, value, *, move=False):
        from .render_production_ops import MasterBlock

        if isinstance(value, MasterBlock):
            return {"kind": "master-block", "audio": self.canonical(value.audio, move=move), "state_in": value.state_in,
                    "state_out": value.state_out, "chain_id": value.chain_id}
        if isinstance(value, Weighted):
            return {"kind": "weighted", "audio": self.canonical(value.audio, move=move), "gain": value.gain}
        if not isinstance(value, Audio):
            raise BalagError("Only computed audio/sender values are cacheable.")
        _, fact = self.promote_file(value.path, expected=value.witness, move=move)
        # Stable by content even if two workers publish identical bytes into
        # different unique physical slots. Never hash a locator into identity.
        return {"kind": "audio", "file": "renderer-stages/content-by-hash/obj-" + fact['sha256'] + ".wav",
                "fact": fact, "key": value.key}

    def identity(self, value):
        from .render_production_ops import MasterBlock

        if isinstance(value, MasterBlock):
            return digest({"audio": self.identity(value.audio), "state_in": value.state_in,
                           "state_out": value.state_out, "chain_id": value.chain_id})
        if isinstance(value, Weighted):
            return digest({"audio": self.identity(value.audio), "gain": value.gain})
        if isinstance(value, Audio):
            fact = self.fact(value.path)
            if value.witness is not None and fact != value.witness:
                raise BalagError("Compiled input changed after materialization.")
            return digest({"content": fact, "semantic_key": value.key})
        raise BalagError("Unprojected data cannot enter a compiled DSP computation key.")

    def key(self, node, inputs, *, backend=None):
        if node.operation not in OPS:
            return None
        if node.operation == "synthesize/v1":
            voice = inputs["voice"]
            if node.parameters["raw_key"] != voice["raw_key"]:
                raise BalagError("Raw cache key differs from the compiled projection.")
            render_ir.link_track(voice, expected_id=voice["id"], asset_root=self.asset_root,
                backend_identity=backend.identity() if backend is not None else voice["backend"])
            # Preserve the original audible raw key, excluding whole-source labels.
            return digest({"operation": node.operation, "implementation": node.implementation,
                           "runtime": node.runtime, "raw_key": voice["raw_key"],
                           "outputs": {k: asdict(v) for k, v in node.outputs.items()}})
        return computation_key(node, {name: self.identity(value) for name, value in inputs.items()})

    def signature(self, node, key):
        return {"key": key, "operation": node.operation, "implementation": node.implementation,
                "runtime": node.runtime, "outputs": {k: asdict(v) for k, v in node.outputs.items()}}

    def lookup(self, node, key):
        from .render_calls import _decode

        found = None
        candidates = sorted([*self.index.glob(key + "-*.ready.json"),
                             *self.legacy_index.glob(key + "-*.ready.json")])
        if len(candidates) > 8:
            raise BalagError("Compiled computation retains at most8publications.")
        for path in candidates:
            jobs._hash_file(path, maximum=4096)
            row = jobs._unseal(read_json(path, 4096), "id")
            if (set(row) != {"contract", "key", "entry", "slot", "id"}
                    or row["contract"] != "compiled-node-publication-v1" or row["key"] != key
                    or path.name != key + "-" + row["slot"] + ".ready.json"
                    or re.fullmatch("[a-f0-9]{32}", row["slot"]) is None):
                raise BalagError("Foreign compiled computation publication.")
            entry_path = self.object(row["entry"], metadata=True)
            if entry_path is None:
                raise BalagError("Published computation is missing its closed metadata.")
            entry = jobs._unseal(read_json(entry_path, MAX_META), "id")
            if (set(entry) != {"contract", "signature", "output", "sidecars", "traces", "identities", "id"}
                    or entry["contract"] not in ("compiled-node-cache-v1", "compiled-node-cache-v2")
                    or entry["signature"] != self.signature(node, key)):
                raise BalagError("Foreign compiled computation/runtime binding.")
            if found is not None and not self.same_entry(entry, found[0]):
                raise BalagError("Conflicting compiled computation outputs; preserve both.")
            output = _decode(entry["output"], self.storage, None, {})
            if node.operation == "linked-master/v1":
                from .render_production_ops import inspect_master
                inspect_master(output, node.parameters)
            else:
                geometry = node.outputs["out"] if node.outputs["out"].kind == "pcm" else node.inputs["audio"].type
                self.check_geometry(output.audio if isinstance(output, Weighted) else output, geometry)
            for name, fact in entry["sidecars"].items():
                if SIDE.fullmatch(name) is None or self.object(fact, metadata=True) is None:
                    raise BalagError("Missing/foreign compiled effect diagnostics.")
            found = entry, output
        return found

    @staticmethod
    def same_entry(a, b):
        def content(value):
            if isinstance(value, dict):
                return {k: content(v) for k, v in value.items()
                        if not (value.get('kind') == 'audio' and k == 'file')}
            if isinstance(value, list):
                return [content(v) for v in value]
            return value
        # Only the entry ABI/ID and physical audio locator differ between v1/v2.
        return content({k: v for k, v in a.items() if k not in ('id', 'contract')}) == content(
            {k: v for k, v in b.items() if k not in ('id', 'contract')})

    def check_geometry(self, audio, geometry):
        from .render_journal import _wav_receipt

        if geometry.channels == 4:
            from .render_production_ops import inspect_field
            return inspect_field(audio, geometry)
        if not isinstance(audio, Audio) or geometry.channels != 2 or geometry.start_frame != 0:
            raise BalagError("Compiled source cache requires original-zero stereo PCM.")
        fd = os.open(audio.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _wav_receipt(fd, audio.path.name, geometry.sample_rate, geometry.end_frame)
        finally:
            os.close(fd)

    def run(self, node, inputs, gates, ops, *, require_hit=False):
        ops.check(node, inputs, gates)
        if ops.gain_processor is not None:
            raise BalagError("Cached compiled work cannot inherit an unbound gain processor.")
        key = self.key(node, inputs, backend=ops.backend)
        if key is None:
            return ops.execute(node, inputs, gates), None
        found = self.lookup(node, key)
        if found:
            entry, output = found
            for name, fact in entry["sidecars"].items():
                source, target = self.object(fact, metadata=True), ops.work / name
                if target.exists():
                    if self.fact(target) != fact:
                        raise BalagError("Cached effect diagnostics conflict with invocation state.")
                else:
                    with target.open("xb") as sink:
                        if jobs._hash_file(source, copy_to=sink, maximum=256*1024**2) != fact:
                            raise BalagError("Effect diagnostics changed during materialization.")
            for label, record in entry["traces"].items():
                ops.traces[label] = dict(record)
                if record.get("trace_artifact"):
                    ops.traces[label]["trace_path"] = str(ops.work / ("fx14-" + record["cache_key"] + ".gain.json"))
            ops.identities.update(entry["identities"])
            return output, {"key": key, "status": "hit", "sidecars": list(entry["sidecars"]),
                            "traces": entry["traces"], "identities": entry["identities"]}
        if require_hit:
            raise BalagError("Required compiled node cache entry is missing; producer is denied.")
        before_traces, before_ids = dict(ops.traces), dict(ops.identities)
        before_files = {p.name for p in ops.work.glob("fx14-*.json")}
        output = ops.execute(node, inputs, gates)
        traces = {label: {k: v for k, v in record.items() if k != "trace_path"}
                  for label, record in ops.traces.items() if before_traces.get(label) != record}
        names = {p.name for p in ops.work.glob("fx14-*.json")} - before_files
        for record in traces.values():
            names.add("fx14-" + record["cache_key"] + ".receipt.json")
            if record.get("trace_artifact"):
                names.add("fx14-" + record["cache_key"] + ".gain.json")
        return output, {"key": key, "status": "miss", "sidecars": sorted(names), "traces": traces,
                        "identities": {k: v for k, v in ops.identities.items() if before_ids.get(k) != v}}

    def publish(self, node, key, output, record, sidecar_root, *, move=False):
        """Publish content and a closed immutable computation index.

        ``move`` is only for the producing worker's own just-written outputs.
        """
        from .render_calls import save

        canonical = self.canonical(output, move=move)
        sidecars = {}
        for name in record["sidecars"]:
            if SIDE.fullmatch(name) is None:
                raise BalagError("Foreign computation diagnostics.")
            path = Path(sidecar_root) / name
            if path.exists():
                _, sidecars[name] = self.promote_file(path, metadata=True, move=move)
            else:
                raise BalagError("Computation diagnostics must be materialized before publication.")
        entry = jobs._seal({"contract": "compiled-node-cache-v2", "signature": self.signature(node, key),
            "output": canonical, "sidecars": sidecars, "traces": record["traces"], "identities": record["identities"]}, "id")
        previous = self.lookup(node, key)
        if previous:
            if not self.same_entry(previous[0], entry):
                raise BalagError("Same compiled computation has different content; no replacement.")
            return canonical
        # The shared capped root includes PCM, metadata and computation indexes.
        raw = json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > MAX_META:
            raise BalagError("Compiled computation metadata exceeds its bounded cache budget.")
        with tempfile.TemporaryDirectory(prefix=".node-publication-", dir=self.storage) as directory:
            source = Path(directory) / "entry.json"
            save(source, entry)
            _, fact = self.promote_file(source, metadata=True, move=move)
        slot = uuid.uuid4().hex
        locator = jobs._seal({"contract": "compiled-node-publication-v1",
             "key": key, "entry": fact, "slot": slot}, "id")
        raw = json.dumps(locator, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        if len(raw) > 4096:
            raise BalagError("Computation publication exceeds4KiB.")
        reserve_bytes(self.root, len(raw))
        publish_closed(self.index / (key + "-" + slot + ".ready.json"), raw)
        self.lookup(node, key)
        return canonical

    def snapshot(self, destination, computations, *, max_bytes=128*1024**2):
        """Copy only selected closed computations and their content references.

        Qualification scratch, not a whole-cache backup or retention waiver.
        Authenticate every selected entry before copying; copy publication markers
        last and independently reopen the resulting subset. Original objects stay.
        """
        from .render_calls import _path

        target = _directory(destination)
        if (target.is_relative_to(self.storage) or self.storage.is_relative_to(target)
                or (target/'renderer-stages').exists()
                or type(max_bytes) is not int or not 1 <= max_bytes <= 128*1024**2):
            raise BalagError("Cache snapshot needs fresh independent scratch and at most128MiB.")
        computations = tuple(computations)
        if not 1 <= len(computations) <= 8192:
            raise BalagError("Cache snapshot exceeds8192computation roots.")
        selected = {}

        def member(path, maximum):
            name = str(path.relative_to(self.storage))
            fact = jobs._hash_file(path, maximum=maximum)
            if name in selected and selected[name] != fact:
                raise BalagError("Cache snapshot content changed during selection.")
            selected[name] = fact

        def artifact(path):
            if path.parent.parent != self.blobs.directory:
                raise BalagError("Snapshot content is outside the compiled namespace.")
            ready = self.blobs.directory/(path.parent.name+'.ready.json')
            folder, value = self.blobs._read(ready)
            if path.name not in value['files']:
                raise BalagError("Snapshot refers to an unregistered content member.")
            for name in ('artifact.json', *value['files']):
                member(folder/name, 256*1024**2)
            member(ready, 4096)

        def output(value):
            if value['kind'] in ('weighted', 'master-block'):
                output(value['audio'])
            elif value['kind'] == 'audio':
                if value['file'].startswith('renderer-stages/content-by-hash/'):
                    artifact(self.object(value['fact']))
                else:
                    artifact(_path(self.storage, value['file']))
            else:
                raise BalagError("Snapshot output is not closed computed audio.")

        roots = {}
        for node, key in computations:
            found = self.lookup(node, key)
            if found is None:
                raise BalagError("Snapshot requires every selected computation to exist.")
            roots[key] = node
            entry, _ = found
            output(entry['output'])
            for fact in entry['sidecars'].values():
                artifact(self.object(fact, metadata=True))
            for ready in sorted([*self.index.glob(key+'-*.ready.json'), *self.legacy_index.glob(key+'-*.ready.json')]):
                locator = jobs._unseal(read_json(ready, 4096), 'id')
                artifact(self.object(locator['entry'], metadata=True))
                member(ready, 4096)
        size = sum(f['bytes'] for f in selected.values())
        if size > max_bytes:
            raise BalagError("Selected cache snapshot exceeds its byte budget; original cache retained.")
        # Every blob and index locator keeps its exact original relative path.
        # Markers follow their objects even if publication is interrupted.
        names = sorted(selected, key=lambda n: (n.endswith('.ready.json'), n))
        for name in names:
            path = target/name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as sink:
                if jobs._hash_file(self.storage/name, copy_to=sink, maximum=256*1024**2) != selected[name]:
                    raise BalagError("Selected cache content changed during snapshot copy.")
        copied = Cache(target)
        for key, node in roots.items():
            if copied.lookup(node, key) is None:
                raise BalagError("Copied cache computation did not reopen.")
        return {'computations': len(roots), 'files': len(selected), 'bytes': size,
                'scope': 'Selected closed computation/content references only; unrelated cache and original objects are untouched.'}
