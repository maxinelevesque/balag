"""Append-only full-history renderer artifacts under an actual runtime namespace.

One render owner controls publications. Workers may publish distinct immutable
objects with shared byte reservations. Volume commit/reload belongs to the
provider adapter. All reads authenticate closed bytes; a ready record is a locator.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
import stat
import uuid

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .render_journal import MAX_FILE_BYTES, MAX_ENTRIES

# Shared durable storage has its own approved cap; legacy per-job pools stay20GiB.
MAX_CACHE_BYTES = 32 * 1024**3

HASH = re.compile(r"[a-f0-9]{64}\Z")
NAME = re.compile(r"(?:(?:[a-f0-9]{64}|(?:fx8|gain|bus-input|obj)-[a-f0-9]{64})\.wav|meta-[a-f0-9]{64}\.json)\Z")
SIDE = re.compile(r"fx14-[a-f0-9]{64}\.(?:receipt|gain)\.json\Z")
CONTRACT = "render-artifact-v1"
_BUDGET = ContextVar("render_cache_publication_budget", default=None)
_AUTHENTICATED = None  # Process-wide on purpose: worker DSP runs in a copied native context.


@contextmanager
def authenticate_once():
    """One worker invocation: bytes this process already hashed or wrote are not hashed again.

    Approved one-pass publication (DESIGN, 2026-12-09). Outside this scope, and
    in every other process, each read authenticates actual bytes as before.
    Entries are absolute paths with their exact witness and are never persisted.
    Compiled workers execute one call at a time; nesting is refused.
    """
    global _AUTHENTICATED
    if _AUTHENTICATED is not None:
        raise BalagError("Nested one-pass authentication scope.")
    _AUTHENTICATED = {}
    try:
        yield
    finally:
        _AUTHENTICATED = None


def known(path, fact):
    seen = _AUTHENTICATED
    if seen is None or not isinstance(fact, dict):
        return False
    path = os.path.abspath(path)
    if seen.get(path) != (fact.get("bytes"), fact.get("sha256")):
        return False
    try:
        return os.lstat(path).st_size == fact["bytes"]  # Cheap truncation/replacement guard.
    except OSError:
        return False


def remember(path, fact):
    seen = _AUTHENTICATED
    if seen is not None:
        seen[os.path.abspath(path)] = (fact["bytes"], fact["sha256"])


def forget(path):
    seen = _AUTHENTICATED
    if seen is not None:
        seen.pop(os.path.abspath(path), None)


class Reservations:
    """Small atomic byte grants for concurrent publishers, never a file lock.

    A fresh owned attempt inventories once. Grants are append-only; incomplete
    writes keep their reservation. The next stopped-owner attempt recounts bytes.
    The mutable head is only a hint; atomic absent insertion arbitrates grants.
    """
    def __init__(self, store, scope):
        if type(scope) is not str or re.fullmatch('[a-f0-9]{32}', scope) is None:
            raise BalagError("Invalid renderer cache reservation scope.")
        self.store, self.prefix, self.cursor = store, 'render-cache-budget:' + scope + ':', 0

    @classmethod
    def start(cls, store, scope, used):
        budget = cls(store, scope)
        if type(used) is not int or not 0 <= used <= MAX_CACHE_BYTES:
            raise BalagError("Renderer cache exceeds its32GiBbudget before publication.")
        if not store.put(budget.prefix+'0', {'used': used}, skip_if_exists=True):
            raise BalagError("Cache reservation scope already exists; preserve it.")
        return budget

    def reserve(self, size):
        if type(size) is not int or not 0 < size <= MAX_CACHE_BYTES:
            raise BalagError("Invalid renderer publication byte reservation.")
        hint = self.store.get(self.prefix+'head')
        if hint is not None:
            if type(hint) is not int or not 0 <= hint <= 65536:
                raise BalagError("Invalid renderer cache reservation head.")
            self.cursor = max(self.cursor, hint)
        current = self.store.get(self.prefix+str(self.cursor))
        for _ in range(65536-self.cursor):
            if (type(current) is not dict or set(current) != {'used'}
                    or type(current['used']) is not int or not 0 <= current['used'] <= MAX_CACHE_BYTES):
                raise BalagError("Missing or invalid renderer cache reservation.")
            if current['used'] + size > MAX_CACHE_BYTES:
                raise BalagError("Durable renderer cache exceeds its32GiBbudget; explicit retention cleanup required.")
            self.cursor += 1
            following = {'used': current['used']+size}
            if self.store.put(self.prefix+str(self.cursor), following, skip_if_exists=True):
                # A stale writer can regress this hint without losing a grant.
                self.store.put(self.prefix+'head', self.cursor)
                return
            following = self.store.get(self.prefix+str(self.cursor))
            if type(following) is not dict or type(following.get('used')) is not int or following['used'] < current['used']:
                raise BalagError("Cache reservation has uncertain/conflicting visibility.")
            current = following
        raise BalagError("Renderer cache reservation count exceeds65536.")


@contextmanager
def publication_budget(root, reserve):
    token = _BUDGET.set((Path(root).resolve(), reserve))
    try:
        yield
    finally:
        _BUDGET.reset(token)


def reserve_bytes(root, size):
    budget = _BUDGET.get()
    if budget is not None:
        if Path(root).resolve() != budget[0]:
            raise BalagError("Publication differs from its reserved cache root.")
        budget[1](size)
    elif sum(p.stat().st_size for p in Path(root).rglob('*') if p.is_file()) + size > MAX_CACHE_BYTES:
        raise BalagError("Durable renderer cache exceeds its32GiBbudget; explicit retention cleanup required.")


def publish_closed(path, raw):
    """Expose a complete owned marker; concurrent writers share one staging name."""
    path = Path(path)
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    temporary = path.with_name('.'+path.name+'.partial')
    with temporary.open('xb') as stream:
        stream.write(raw)
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    os.rename(temporary, path)  # Both names belong to this unique physical writer.


class Store:
    def __init__(self, root, binding):
        # Resolve the provider-selected mount alias once. Interior links remain
        # forbidden by every closed read. No caller-supplied member paths resolve.
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve(strict=True)
        self.binding = binding
        self.namespace = digest(binding)
        self.directory = self.root / self.namespace
        self.directory.mkdir(exist_ok=True)
        _directory(self.directory)
        self.hits = self.published = self.copied_bytes = 0

    def _metadata(self, ready):
        """Closed locator/manifest only; this does not authenticate payload bytes."""
        jobs._hash_file(ready, maximum=4096)
        locator = jobs._unseal(read_json(ready, 4096), "id")
        if (
            set(locator) != {"contract", "key", "slot", "artifact_id", "id"}
            or locator["contract"] != "render-artifact-publication-v1"
            or not isinstance(locator["key"], str)
            or HASH.fullmatch(locator["key"]) is None
            or not isinstance(locator["slot"], str)
            or re.fullmatch(locator["key"] + r"-[a-f0-9]{32}", locator["slot"]) is None
            or ready.name != locator["slot"] + ".ready.json"
        ):
            raise BalagError("Invalid renderer artifact publication.")
        folder = _directory(self.directory / locator["slot"])
        value = jobs._unseal(read_json(folder / "artifact.json", 65536), "id")
        if (
            set(value) != {"contract", "binding", "name", "files", "id"}
            or value["contract"] != CONTRACT
            or value["binding"] != self.binding
            or value["id"] != locator["artifact_id"]
            or not isinstance(value["name"], str)
            or NAME.fullmatch(value["name"]) is None
            or digest(value["name"]) != locator["key"]
            or not isinstance(value["files"], dict)
            or not 1 <= len(value["files"]) <= 3
            or value["name"] not in value["files"]
        ):
            raise BalagError("Foreign renderer artifact namespace or members.")
        if set(p.name for p in folder.iterdir()) != {"artifact.json", *value["files"]}:
            raise BalagError("Unregistered renderer artifact member.")
        jobs._hash_file(folder / "artifact.json", maximum=65536)
        for name, fact in value["files"].items():
            if name != value["name"]:
                expected = value["name"].removeprefix("fx8-").removesuffix(".wav")
                if not value["name"].startswith("fx8-") or name not in (
                    "fx14-" + expected + ".receipt.json",
                    "fx14-" + expected + ".gain.json",
                ):
                    raise BalagError("Foreign paired renderer metadata.")
            if (not isinstance(fact, dict) or set(fact) != {'bytes','sha256'}
                    or type(fact['bytes']) is not int or not 0 < fact['bytes'] <= MAX_FILE_BYTES
                    or not isinstance(fact['sha256'], str) or not HASH.fullmatch(fact['sha256'])):
                raise BalagError('Invalid renderer artifact witness.')
            try:
                info = (folder/name).lstat()
            except OSError:
                raise BalagError('Renderer artifact bytes changed; refuse reuse.') from None
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != fact['bytes']:
                raise BalagError("Renderer artifact bytes changed; refuse reuse.")
        if value["name"].startswith(("obj-", "meta-")) and value["files"][value["name"]]["sha256"] != value["name"].split("-", 1)[1].split(".")[0]:
            raise BalagError("Content-addressed artifact name differs from its actual bytes.")
        return folder, value

    def _read(self, ready):
        folder, value = self._metadata(ready)
        for name, fact in value['files'].items():
            if known(folder/name, fact):
                continue
            if jobs._hash_file(folder/name, maximum=MAX_FILE_BYTES) != fact:
                raise BalagError('Renderer artifact bytes changed; refuse reuse.')
            remember(folder/name, fact)
        return folder, value

    def lookup(self, name):
        if not isinstance(name, str) or NAME.fullmatch(name) is None:
            raise BalagError("Only complete reusable renderer stages are cacheable.")
        candidates = sorted(self.directory.glob(digest(name) + "-*.ready.json"))
        if len(candidates) > 8:
            raise BalagError("Renderer key publication count exceeds8.")
        found = None
        for candidate in candidates:
            folder, value = self._read(candidate)
            if value["name"] != name or found and value != found[1]:
                raise BalagError("Same renderer key has conflicting content; preserve both.")
            found = folder, value
        return found

    def hydrate(self, destination, *, raw_keys=None):
        destination = _directory(destination)
        records = sorted(self.directory.glob("*.ready.json"))
        if len(records) > MAX_ENTRIES:
            raise BalagError("Renderer cache inventory exceeds its bound.")
        names = set()
        for record in records:
            # Authenticate metadata before selecting. Actual bytes are read by lookup.
            locator = jobs._unseal(read_json(record, 4096), "id")
            slot = locator.get("slot")
            if (
                not isinstance(slot, str)
                or re.fullmatch(r"[a-f0-9]{64}-[a-f0-9]{32}", slot) is None
            ):
                raise BalagError("Invalid renderer artifact locator.")
            value = read_json(self.directory / slot / "artifact.json", 65536)
            name = value.get("name")
            if not isinstance(name, str) or NAME.fullmatch(name) is None:
                raise BalagError("Invalid renderer artifact name.")
            if (
                raw_keys is not None
                and HASH.fullmatch(name.removesuffix(".wav"))
                and name[:-4] not in raw_keys
            ):
                continue
            names.add(name)
        copied = []
        for name in sorted(names):
            folder, value = self.lookup(name)
            for member, fact in value["files"].items():
                target = destination / member
                if target.exists() or target.is_symlink():
                    if jobs._hash_file(target, maximum=MAX_FILE_BYTES) != fact:
                        raise BalagError("Local renderer cache conflicts with durable bytes.")
                else:
                    with target.open("xb") as sink:
                        if (
                            jobs._hash_file(folder / member, copy_to=sink, maximum=MAX_FILE_BYTES)
                            != fact
                        ):
                            raise BalagError("Renderer artifact changed during hydration.")
                    self.copied_bytes += fact["bytes"]
                copied.append(member)
            self.hits += 1
        return copied

    def publish(self, name, members, *, expected_facts=None, move=False):
        if NAME.fullmatch(name) is None or name not in members or not 1 <= len(members) <= 3:
            raise BalagError("Invalid reusable renderer artifact members.")
        # Validate member roles before writing anything to the cache.
        key = name.removeprefix("fx8-").removesuffix(".wav")
        allowed = {name}
        if name.startswith("fx8-"):
            allowed |= {"fx14-" + key + ".receipt.json", "fx14-" + key + ".gain.json"}
        if set(members) - allowed:
            raise BalagError("Invalid paired renderer metadata.")
        facts = {}
        for n, p in members.items():
            wanted = (expected_facts or {}).get(n)
            facts[n] = wanted if wanted is not None and known(p, wanted) else jobs._hash_file(p, maximum=MAX_FILE_BYTES)
        if expected_facts is not None and facts != expected_facts:
            raise BalagError("Renderer publication differs from its admitted content witness.")
        if name.startswith(("obj-", "meta-")) and facts[name]["sha256"] != name.split("-", 1)[1].split(".")[0]:
            raise BalagError("Content-addressed artifact name differs from its actual bytes.")
        value = jobs._seal(
            {"contract": CONTRACT, "binding": self.binding, "name": name, "files": facts}, "id"
        )
        previous = self.lookup(name)
        if previous:
            if previous[1] != value:
                raise BalagError("Same renderer key has different content; no replacement.")
            return False
        slot = digest(name) + "-" + uuid.uuid4().hex
        ready = jobs._seal(
            {"contract": "render-artifact-publication-v1", "key": digest(name),
             "slot": slot, "artifact_id": value["id"]}, "id")
        raw_value = (json.dumps(value)+'\n').encode()
        raw_ready = json.dumps(ready).encode()
        reserve_bytes(self.root, sum(f['bytes'] for f in facts.values()) + len(raw_value) + len(raw_ready))
        folder = self.directory / slot
        folder.mkdir()  # Unique physical owner; no shared mutable catalogue.
        for member, path in members.items():
            if move and known(path, facts[member]):
                # The producer's own file, hashed while written: move it, never copy or re-hash.
                os.rename(path, folder / member)
                forget(path)
                remember(folder / member, facts[member])
                continue
            with (folder / member).open("xb") as sink:
                if jobs._hash_file(path, copy_to=sink, maximum=MAX_FILE_BYTES) != facts[member]:
                    raise BalagError("Renderer stage changed during publication.")
            remember(folder / member, facts[member])
        (folder / "artifact.json").write_bytes(raw_value)
        path = self.directory / (slot + ".ready.json")
        publish_closed(path, raw_ready)
        self._read(path)
        self.published += 1
        return True

    def snapshot(self):
        return {
            "namespace": self.namespace,
            "hydrated_artifacts": self.hits,
            "published_artifacts": self.published,
            "copied_bytes": self.copied_bytes,
        }
