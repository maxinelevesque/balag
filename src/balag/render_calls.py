"""Closed compiled-call inputs/results with shared immutable artifact references.

Workers write private results; only a coordinator admits them. Artifacts remain
relative to one provider-selected storage root. No source archive, parser, shared
mutable scratch or persisted byte-validation waiver crosses this boundary.
"""

from dataclasses import asdict
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import time

from . import jobs
from .authoring import _directory
from .bounded_io import read_json
from .errors import BalagError
from .project import digest
from .render_compile import CompiledSource
from .render_plan import from_document, lower
from .render_source_ops import Audio, SourceOps, Weighted

MAX_META = 16 * 1024**2
MAX_FILE = 256 * 1024**2
MAX_CALL_BYTES = 4 * 1024**3
HASH = re.compile(r"[a-f0-9]{64}\Z")
PART = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")


def implementation():
    return digest(Path(__file__).read_text())


def save(path, value):
    from .render_artifact_cache import publish_closed

    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_META:
        raise BalagError("Compiled-call metadata exceeds16MiB.")
    publish_closed(path, raw)


def _path(root, name):
    if (type(name) is not str or not name or PurePosixPath(name).is_absolute()
            or any(not PART.fullmatch(p) or p in (".", "..") for p in name.split("/"))):
        raise BalagError("Invalid immutable compiled artifact locator.")
    path = root.joinpath(*name.split("/"))
    _directory(path.parent)  # Reject interior links, not just the final entry.
    return path


def _sealed(path, expected_id=None):
    value = jobs._unseal(read_json(path, MAX_META), "id")
    if expected_id is not None and value["id"] != expected_id:
        raise BalagError("Foreign compiled-call metadata identity.")
    return value


def _call(compiled, call_id):
    calls = {c.id: c for c in lower(compiled.plan)}
    if call_id not in calls:
        raise BalagError("Unknown compiled physical call.")
    return calls[call_id]


def external_refs(compiled, call):
    nodes = {n.id: n for n in compiled.plan.nodes}
    return {v.ref.node for name in call.nodes for v in nodes[name].inputs.values()
            if v.ref.node not in call.nodes} | {
        g.ref.node for name in call.nodes for g in nodes[name].gates if g.ref.node not in call.nodes}


def write_compiled(compiled, directory):
    """Persist the compiler output once; no PCM or original source tree."""
    root = Path(directory)
    root.mkdir()
    save(root / "plan.json", compiled.plan.document())
    (root / "fragments").mkdir()
    for key, fragment in compiled.fragments.items():
        if not HASH.fullmatch(key) or fragment["id"] != key:
            raise BalagError("Invalid compiled voice locator.")
        save(root / "fragments" / (key + ".json"), fragment)
    return compiled.plan.identity


class Fragments:
    """Load only requested voices; one worker invocation memoizes its own inputs."""
    def __init__(self, directory):
        self.root = _directory(directory)
        self.values = {}

    def __getitem__(self, key):
        if type(key) is not str or not HASH.fullmatch(key):
            raise BalagError("Invalid compiled voice identity.")
        if key not in self.values:
            self.values[key] = _sealed(self.root / (key + ".json"), key)
        return self.values[key]


def read_compiled(directory, *, expected_id):
    root = _directory(directory)
    plan = from_document(read_json(root / "plan.json", MAX_META), expected_id=expected_id)
    return CompiledSource(plan, Fragments(root / "fragments"))


def task_document(compiled, call_id, values, *, cache_policy=None):
    """Seal an RPC-sized exact frontier; bulk audio remains a content reference."""
    call = _call(compiled, call_id)
    names = external_refs(compiled, call)
    if not names <= values.keys():
        raise BalagError("Compiled call dependencies are not admitted.")
    extra = {"cache_policy": cache_policy} if cache_policy is not None else {}
    value = jobs._seal({"contract": "compiled-call-task-v2" if extra else "compiled-call-task-v1", "plan_id": compiled.plan.identity,
                       "call": json.loads(json.dumps(asdict(call))),
                       "inputs": {name: values[name] for name in sorted(names)},
                       "producer_id": implementation(), **extra}, "id")
    _document(value, value['id'])
    return value


def capture(compiled, call_id, values, directory, *, cache_policy=None):
    value = task_document(compiled, call_id, values, cache_policy=cache_policy)
    root = Path(directory)
    root.mkdir(parents=True)
    save(root/'task.json', value)
    return value


def _document(value, expected_id):
    try:
        if len(json.dumps(value, allow_nan=False).encode()) > MAX_META:
            raise BalagError("Compiled RPC document exceeds16MiB.")
    except (TypeError, ValueError, RecursionError) as exc:
        raise BalagError("Compiled RPC document must be bounded finite JSON.") from exc
    value = jobs._unseal(value, 'id')
    if value['id'] != expected_id:
        raise BalagError("Foreign compiled RPC document identity.")
    return value


def read_task(compiled, directory, *, expected_id):
    root = _directory(directory)
    return check_task_document(compiled, read_json(root/'task.json', MAX_META), expected_id=expected_id)


def check_task_document(compiled, value, *, expected_id):
    task = _document(value, expected_id)
    cached = task.get("contract") == "compiled-call-task-v2"
    expected = {"contract", "plan_id", "call", "inputs", "producer_id", "id"} | ({"cache_policy"} if cached else set())
    if (set(task) != expected
            or task["contract"] not in ("compiled-call-task-v1", "compiled-call-task-v2") or task["plan_id"] != compiled.plan.identity
            or task["producer_id"] != implementation() or type(task["call"]) is not dict):
        raise BalagError("Foreign compiled-call plan/implementation.")
    call = _call(compiled, task["call"].get("id"))
    if (task["call"] != json.loads(json.dumps(asdict(call)))
            or set(task["inputs"]) != external_refs(compiled, call)):
        raise BalagError("Compiled call differs from its exact frontier.")
    if cached:
        policy = task["cache_policy"]
        if (not isinstance(policy, dict) or set(policy) != {"allowed_misses"}
                or policy["allowed_misses"] is not None and (not isinstance(policy["allowed_misses"], list)
                or len(policy["allowed_misses"]) > len(compiled.plan.nodes)
                or any(type(name) is not str for name in policy["allowed_misses"])
                or not set(policy["allowed_misses"]) <= {n.id for n in compiled.plan.nodes})):
            raise BalagError("Invalid compiled cache/producer policy.")
    return task, call


def check_dispatch_wave(value, task, *, expected_id, execution, request_id, call_id, slot, attempt):
    """Bind an RPC input to the atomic pre-dispatch transaction and byte budget."""
    value = _document(value, expected_id)
    if (set(value) != {'contract', 'attempt', 'execution', 'request_id', 'tasks', 'id'}
            or value['contract'] != 'compiled-dispatch-wave-v1'
            or value['execution'] != execution or value['request_id'] != request_id
            or value['attempt'] != attempt or re.fullmatch('[a-f0-9]{32}', attempt or '') is None
            or not isinstance(value['tasks'], dict)
            or value['tasks'].get(call_id) != {'slot': slot, 'task': task}):
        raise BalagError('RPC task differs from its durable dispatch wave or byte budget.')
    return value


def _audio_record(value, root, output, copied):
    path = value.path.absolute()
    if path in copied:
        return {**copied[path], "key": value.key}
    if path.is_relative_to(root):
        # An inherited artifact remains a reference, never a new PCM copy.
        fact = jobs._hash_file(path, maximum=MAX_FILE)
        name = str(path.relative_to(root))
    else:
        name = str((output / ("audio-" + str(len(copied)) + ".wav")).relative_to(root))
        size = path.lstat().st_size
        if size > MAX_FILE or size + sum(p.stat().st_size for p in output.iterdir() if p.is_file()) > MAX_CALL_BYTES:
            raise BalagError("Compiled call would exceed its closed-artifact budget.")
        with (root / name).open("xb") as target:
            fact = jobs._hash_file(path, copy_to=target, maximum=MAX_FILE)
        from .render_artifact_cache import remember
        remember(root / name, fact)  # Hashed while written; one pass within this invocation.
    record = {"kind": "audio", "file": name, "fact": fact, "key": value.key}
    copied[path] = record
    return record


def _encode(value, root, output, copied):
    from .render_production_ops import MasterBlock

    if isinstance(value, MasterBlock):
        return {"kind": "master-block", "audio": _audio_record(value.audio, root, output, copied),
                "state_in": value.state_in, "state_out": value.state_out, "chain_id": value.chain_id}
    if isinstance(value, Audio):
        return _audio_record(value, root, output, copied)
    if isinstance(value, Weighted):
        return {"kind": "weighted", "audio": _audio_record(value.audio, root, output, copied), "gain": value.gain}
    if isinstance(value, dict):
        if value.get("contract") == "compiled-raw-track-v1":
            return {"kind": "voice", "fragment_id": value["id"]}
        return {"kind": "receipt", "value": value}
    raise BalagError("Unsupported compiled-call output value.")


def _decode(value, root, compiled, verified, *, promoted=False):
    if not isinstance(value, dict):
        raise BalagError("Invalid compiled artifact value.")
    kind = value.get("kind")
    if kind == "master-block":
        from .render_production_ops import MasterBlock

        if (set(value) != {"kind", "audio", "state_in", "state_out", "chain_id"}
                or not isinstance(value["state_in"], dict) or not isinstance(value["state_out"], dict)
                or type(value["chain_id"]) is not str or not HASH.fullmatch(value["chain_id"])):
            raise BalagError("Invalid compiled master/checkpoint reference.")
        audio = _decode(value["audio"], root, compiled, verified, promoted=promoted)
        if not isinstance(audio, Audio):
            raise BalagError("Compiled master requires one PCM artifact.")
        return MasterBlock(audio, value["state_in"], value["state_out"], value["chain_id"])
    if kind == "audio":
        if (set(value) != {"kind", "file", "fact", "key"} or type(value["key"]) is not str
                or not HASH.fullmatch(value["key"])):
            raise BalagError("Invalid compiled PCM reference.")
        if (isinstance(value.get('fact'), dict)
                and value['file'] == 'renderer-stages/content-by-hash/obj-' + str(value['fact'].get('sha256')) + '.wav'):
            from .render_node_cache import Cache
            canonical = Cache(root).object(value['fact'])
            if canonical is None:
                raise BalagError("Content-addressed compiled audio is missing.")
            verified[value['file']] = value['fact']
            return Audio(canonical, value['key'], value['fact'])
        path = _path(root, value["file"])
        if promoted and not path.exists() and not path.is_symlink():
            from .render_node_cache import Cache

            canonical = Cache(root).object(value["fact"])
            if canonical is None:
                raise BalagError("Compiled artifact is missing from private and canonical storage.")
            verified[value["file"]] = value["fact"]
            return Audio(canonical, value["key"], value["fact"])
        if value["file"] not in verified:
            from .render_artifact_cache import known, remember
            verified[value["file"]] = (value["fact"] if known(path, value["fact"])
                                       else jobs._hash_file(path, maximum=MAX_FILE))
            remember(path, verified[value["file"]])
        if verified[value["file"]] != value["fact"]:
            raise BalagError("Compiled artifact bytes differ from their immutable witness.")
        return Audio(path, value["key"], value["fact"])
    if kind == "weighted":
        if (set(value) != {"kind", "audio", "gain"} or type(value["gain"]) not in (int, float)
                or not math.isfinite(value["gain"]) or not 0 <= value["gain"] <= 4):
            raise BalagError("Invalid compiled weighted sender.")
        return Weighted(_decode(value["audio"], root, compiled, verified, promoted=promoted), value["gain"])
    if kind == "voice" and set(value) == {"kind", "fragment_id"}:
        return compiled.fragments[value["fragment_id"]]
    if kind == "receipt" and set(value) == {"kind", "value"} and isinstance(value["value"], dict):
        return value["value"]
    raise BalagError("Unknown compiled artifact value type.")


def execute(compiled, directory, *, expected_id, storage, output, work, backend, runtime_id, asset_root):
    """Run one physical call, retaining logical outcomes in a private closed result."""
    root = _directory(storage)
    output = Path(output).absolute()
    if not output.is_relative_to(root):
        raise BalagError("Compiled results must belong to the selected artifact store.")
    task, call = read_task(compiled, directory, expected_id=expected_id)
    output.mkdir()
    factory = SourceOps
    if "production" in compiled.plan.provenance:
        from .render_production_ops import ProductionOps
        factory = ProductionOps
    ops = factory(compiled, asset_root=asset_root, work=work, backend=backend, runtime_id=runtime_id)
    cached = task["contract"] == "compiled-call-task-v2"
    if cached:
        from .render_node_cache import Cache

        cache = Cache(root, asset_root=asset_root)
    verified = {}
    values = {name: _decode(value, root, compiled, verified, promoted=cached) for name, value in task["inputs"].items()}
    nodes = ops.nodes
    events = []
    started = time.time_ns()
    # Re-run incoming validation against newly materialized subjects. Old path
    # bindings are invocation-local; old content/policy must agree with the fresh check.
    for name in task["inputs"]:
        node = nodes[name]
        if node.operation.startswith("validate-"):
            inputs = {k: values[v.ref.node] for k, v in node.inputs.items()}
            fresh = ops.execute(node, inputs, {})
            if {k: v for k, v in fresh.items() if k != "binding"} != {
                k: v for k, v in values[name].items() if k != "binding"}:
                raise BalagError("Transferred validation receipt differs from freshly checked content.")
            values[name] = fresh
            events.append({"node": name, "event": "materialization-revalidated"})
    cache_records = {}
    for name in call.nodes:
        node = nodes[name]
        before = time.time_ns()
        inputs = {k: values[v.ref.node] for k, v in node.inputs.items()}
        gates = {(g.ref.node, g.ref.port): values[g.ref.node] for g in node.gates}
        if cached:
            allowed = task["cache_policy"]["allowed_misses"]
            result, record = cache.run(node, inputs, gates, ops, require_hit=allowed is not None and name not in allowed)
            if record is not None:
                cache_records[name] = record
        else:
            result = ops.execute(node, inputs, gates)
        values[name] = result
        events.append({"node": name, "event": "executed", "started_utc_ns": before, "finished_utc_ns": time.time_ns()})
    copied = {}
    outputs = {name: _encode(values[name], root, output, copied) for name in call.nodes}
    # Depth/studio sidecars are retained alongside their logical chain output.
    sidecars = {}
    for path in sorted(Path(work).glob("fx14-*.json")):
        destination = output / path.name
        with destination.open("xb") as target:
            sidecars[path.name] = jobs._hash_file(path, copy_to=target, maximum=MAX_FILE)
    used = sum(p.stat().st_size for p in output.iterdir() if p.is_file())
    if used > MAX_CALL_BYTES:
        raise BalagError("Compiled call exceeds its4GiBclosed-artifact budget.")
    value = jobs._seal({"contract": "compiled-call-result-v2" if cached else "compiled-call-result-v1", "task_id": task["id"],
                       "plan_id": task["plan_id"], "call_id": call.id, "producer_id": implementation(),
                       "outputs": outputs, "sidecars": sidecars, "events": events,
                       **({"cache_records": cache_records} if cached else {}),
                       "provider_task_id": os.environ.get("MODAL_TASK_ID", "missing"),
                       "started_utc_ns": started, "finished_utc_ns": time.time_ns()}, "id")
    save(output / "result.json", value)  # Closed marker is written last.
    return value


def read_result(compiled, directory, *, task_directory, expected_task_id, expected_result_id, storage):
    """Coordinator admission reads actual bytes, never a successful worker flag."""
    return _materialize_result(compiled, directory, task_directory=task_directory,
        expected_task_id=expected_task_id, expected_result_id=expected_result_id, storage=storage)["result"]


def _verified_identity(value):
    """Project freshly materialized content, without opening the same file again.

    Only the closed read below supplies these values. This is not a persisted
    validation waiver or a path/stat cache; every new admission reads actual bytes.
    """
    from .render_production_ops import MasterBlock

    if isinstance(value, MasterBlock):
        return digest({"audio": _verified_identity(value.audio), "state_in": value.state_in,
                       "state_out": value.state_out, "chain_id": value.chain_id})
    if isinstance(value, Weighted):
        return digest({"audio": _verified_identity(value.audio), "gain": value.gain})
    if isinstance(value, Audio) and value.witness is not None:
        return digest({"content": value.witness, "semantic_key": value.key})
    raise BalagError("A materialized content identity requires authenticated audio.")


def _materialize_result(compiled, directory, *, task_directory, expected_task_id, expected_result_id, storage):
    """Keep typed values and lookups alive through this single admission operation."""
    root, folder = _directory(storage), _directory(directory)
    task, call = read_task(compiled, task_directory, expected_id=expected_task_id)
    value = _sealed(folder / "result.json", expected_result_id)
    cached = task["contract"] == "compiled-call-task-v2"
    if (set(value) != {"contract", "task_id", "plan_id", "call_id", "producer_id", "outputs", "sidecars",
                      "events", "provider_task_id", "started_utc_ns", "finished_utc_ns", "id"} | ({"cache_records"} if cached else set())
            or value["contract"] != ("compiled-call-result-v2" if cached else "compiled-call-result-v1") or value["task_id"] != task["id"]
            or value["plan_id"] != task["plan_id"] or value["call_id"] != call.id
            or value["producer_id"] != implementation() or set(value["outputs"]) != set(call.nodes)):
        raise BalagError("Foreign compiled-call result or logical membership.")
    verified = {}
    decoded = {name: _decode(row, root, compiled, verified, promoted=cached) for name, row in value["outputs"].items()}
    allowed_files = {"result.json"}
    inherited = {}
    input_values = {name: _decode(row, root, compiled, inherited, promoted=cached)
                    for name, row in task["inputs"].items()}
    from .render_production_ops import MasterBlock
    for typed in input_values.values():
        audio = typed.audio if isinstance(typed, (Weighted, MasterBlock)) else typed
        if isinstance(audio, Audio):
            inherited[str(audio.path.relative_to(root))] = audio.witness
    cache_files, cache_keys, cache_hits = {}, {}, {}
    cache = None
    if cached:
        from .render_node_cache import Cache, OPS

        cache = Cache(root, asset_root=root / "unused-admission-assets")
        nodes = {n.id: n for n in compiled.plan.nodes}
        if set(value["cache_records"]) != {n for n in call.nodes if nodes[n].operation in OPS}:
            raise BalagError("Missing/foreign logical cache outcomes.")
        causal = dict(input_values)
        for name in call.nodes:
            node = nodes[name]
            if name in value["cache_records"]:
                record = value["cache_records"][name]
                inputs = {k: causal[v.ref.node] for k, v in node.inputs.items()}
                # Raw keys are verified by the linked worker before lookup. Its
                # sealed plan fixes this projection; asset byte checks remain at execution.
                if node.operation == "synthesize/v1":
                    voice = inputs["voice"]
                    if voice["raw_key"] != node.parameters["raw_key"]:
                        raise BalagError("Cached raw projection differs from its sealed node.")
                    key = digest({"operation": node.operation, "implementation": node.implementation,
                        "runtime": node.runtime, "raw_key": voice["raw_key"],
                        "outputs": {k: asdict(v) for k, v in node.outputs.items()}})
                else:
                    from .render_plan import computation_key
                    key = computation_key(node, {k: _verified_identity(v) for k, v in inputs.items()})
                if (not isinstance(record, dict) or set(record) != {"key", "status", "sidecars", "traces", "identities"}
                        or record["key"] != key or record["status"] not in ("hit", "miss")):
                    raise BalagError("Foreign compiled computation/cache outcome.")
                if record["status"] == "hit":
                    found = cache.lookup(node, key)
                    if found is None or _verified_identity(found[1]) != _verified_identity(decoded[name]):
                        raise BalagError("Cached output differs from its bound computation.")
                    cache_hits[name] = found
                    from .render_production_ops import MasterBlock
                    audio = found[1].audio if isinstance(found[1], (Weighted, MasterBlock)) else found[1]
                    cache_files[str(audio.path.relative_to(root))] = cache.fact(audio.path)
                    cache_files['renderer-stages/content-by-hash/obj-' + audio.witness['sha256'] + '.wav'] = audio.witness
                elif task["cache_policy"]["allowed_misses"] is not None and name not in task["cache_policy"]["allowed_misses"]:
                    raise BalagError("Denied producer ran despite required cached reuse.")
                cache_keys[name] = key
            causal[name] = decoded[name]
    for name, fact in verified.items():
        if name.startswith('renderer-stages/content-by-hash/'):
            if inherited.get(name) != fact and cache_files.get(name) != fact:
                raise BalagError("Unbound content-addressed compiled output.")
            continue
        path = _path(root, name)
        if path.parent == folder:
            if path.exists():
                allowed_files.add(path.name)
        elif inherited.get(name) != fact and cache_files.get(name) != fact:
            raise BalagError("Compiled result refers to an unbound external artifact.")
    for name, fact in value["sidecars"].items():
        if re.fullmatch(r"fx14-[a-f0-9]{64}\.(?:receipt|gain)\.json", name) is None:
            raise BalagError("Foreign compiled effect diagnostics.")
        path = folder / name
        if cached and not path.exists() and not path.is_symlink():
            path = cache.object(fact, metadata=True)
            if path is None:
                raise BalagError("Missing compiled effect diagnostics.")
        else:
            allowed_files.add(name)
        if jobs._hash_file(path, maximum=MAX_FILE) != fact:
            raise BalagError("Compiled effect diagnostics changed.")
    if set(p.name for p in folder.iterdir()) != allowed_files:
        raise BalagError("Unregistered compiled-call result member.")
    nodes = {n.id: n for n in compiled.plan.nodes}
    geometry_checked = set()
    for name, result in decoded.items():
        kind = nodes[name].outputs["out"].kind
        from .render_production_ops import MasterBlock, check_master_cause, inspect_field, inspect_master

        if (kind not in ("pcm", "weighted-stereo", "compiled-track", "receipt", "master-block")
                or (kind == "master-block" and not isinstance(result, MasterBlock))
                or (kind == "pcm" and not isinstance(result, Audio))
                or (kind == "weighted-stereo" and not isinstance(result, Weighted))
                or (kind == "compiled-track" and not isinstance(result, dict))
                or (kind == "receipt" and (not isinstance(result, dict)
                    or result.get("policy") != nodes[name].outputs["out"].policy
                    or result.get("outcome") != "passed"))):
            raise BalagError("Compiled result violates its declared output type.")
        if kind == "compiled-track" and result.get("id") != nodes[name].parameters["fragment_id"]:
            raise BalagError("Compiled result returned a different voice projection.")
        if kind == "master-block":
            inspect_master(result, nodes[name].parameters)
            causal_values = {**input_values, **decoded}
            check_master_cause(nodes[name], {k: causal_values[v.ref.node]
                                            for k, v in nodes[name].inputs.items()}, result)
        if kind == "pcm":
            from .render_journal import _wav_receipt

            geometry = nodes[name].outputs["out"]
            signature = (result.path, geometry)
            if signature not in geometry_checked:
                if geometry.channels == 4 and nodes[name].operation == "encode-field/v1":
                    inspect_field(result, geometry)
                else:
                    if geometry.start_frame != 0 or geometry.channels != 2:
                        raise BalagError("Compiled source result requires original-zero stereo history.")
                    fd = os.open(result.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        _wav_receipt(fd, result.path.name, geometry.sample_rate, geometry.end_frame)
                    finally:
                        os.close(fd)
                geometry_checked.add(signature)
    executed = [e.get("node") for e in value["events"] if e.get("event") == "executed"]
    if executed != list(call.nodes):
        raise BalagError("Compiled call has missing/reordered logical outcomes.")
    return {"result": value, "task": task, "call": call, "outputs": decoded,
            "inputs": input_values, "cache": cache, "keys": cache_keys, "hits": cache_hits}


def promote_result(compiled, directory, *, task_directory, expected_task_id, expected_result_id,
                   storage, asset_root, prune=True, owned=False):
    """Admit a closed call, promote content once, then release private copies.

    V2 readers can satisfy a released private locator only with the exact canonical
    content witness. Existing corrupt files still fail; no persisted pass is trusted.
    """
    root, folder = _directory(storage), _directory(directory)
    materialized = _materialize_result(compiled, folder, task_directory=task_directory,
        expected_task_id=expected_task_id, expected_result_id=expected_result_id, storage=root)
    result = materialized["result"]
    if result["contract"] != "compiled-call-result-v2":
        raise BalagError("Only explicit cached-call v2results can be promoted.")
    call, cache = materialized["call"], materialized["cache"]
    cache.asset_root = Path(asset_root)
    values = dict(materialized["inputs"])
    nodes = {n.id: n for n in compiled.plan.nodes}
    outputs = {}
    for name in call.nodes:
        node = nodes[name]
        value = materialized["outputs"][name]
        record = result["cache_records"].get(name)
        if record:
            inputs = {k: values[v.ref.node] for k, v in node.inputs.items()}
            # Raw projections still link against actual assets. Other keys were
            # derived above from the freshly authenticated typed input values.
            key = (cache.key(node, inputs) if node.operation == "synthesize/v1"
                   else materialized["keys"][name])
            if key != record["key"]:
                raise BalagError("Computation cache key changed before promotion.")
            previous = materialized["hits"].get(name)
            if previous is None:
                previous = cache.lookup(node, key)
            if previous is not None:
                entry, existing = previous
                if (_verified_identity(existing) != _verified_identity(value)
                        or entry["traces"] != record["traces"] or entry["identities"] != record["identities"]
                        or set(entry["sidecars"]) != set(record["sidecars"])
                        or any(result["sidecars"].get(n) != fact for n, fact in entry["sidecars"].items())):
                    raise BalagError("Closed computation differs from its existing canonical publication.")
                outputs[name] = entry["output"]
                values[name] = value
                continue
            # Recovery can find already promoted sidecars after private release.
            needed = []
            for member in record["sidecars"]:
                path = folder / member
                if not path.exists():
                    source = cache.object(result["sidecars"][member], metadata=True)
                    if source is None:
                        raise BalagError("Promoted diagnostics are missing.")
                    with path.open("xb") as sink:
                        jobs._hash_file(source, copy_to=sink, maximum=MAX_FILE)
                    needed.append(path)
            # ``owned``: this invocation produced these files and may move them into the store.
            outputs[name] = cache.publish(node, key, value, record, folder, move=owned)
            for path in needed:
                path.unlink()
        else:
            outputs[name] = result["outputs"][name]
        values[name] = value
    if prune:
        release_private(folder, storage=root, expected_result_id=expected_result_id)
    return outputs


def release_private(directory, *, storage, expected_result_id):
    """Release exact duplicates only after the provider commits canonical bytes."""
    from .render_node_cache import Cache
    folder = _directory(directory)
    result = _sealed(folder/'result.json', expected_result_id)
    if result['contract'] != 'compiled-call-result-v2':
        return
    cache = Cache(storage)
    for path in list(folder.glob('audio-*.wav')):
        fact = cache.fact(path)
        if cache.object(fact) is None:
            raise BalagError("Private audio has no authenticated canonical object.")
        path.unlink()
    for name, fact in result['sidecars'].items():
        path = folder/name
        if path.exists():
            if cache.object(fact, metadata=True) is None:
                raise BalagError("Private diagnostics have no canonical object.")
            path.unlink()


def _content_references(value):
    """Compare closed values independently of physical audio placement."""
    if isinstance(value, dict):
        return {k: _content_references(v) for k, v in value.items()
                if not (value.get('kind') == 'audio' and k == 'file')}
    if isinstance(value, list):
        return [_content_references(v) for v in value]
    return value


def publish_result(compiled, directory, *, task_directory, expected_task_id,
                   expected_result_id, storage, asset_root, owned=False):
    """Worker validates/publishes bytes, then closes a small completion manifest."""
    folder = _directory(directory)
    result = _sealed(folder/'result.json', expected_result_id)
    started = time.time_ns()
    if result['contract'] == 'compiled-call-result-v2':
        outputs = promote_result(compiled, folder, task_directory=task_directory,
            expected_task_id=expected_task_id, expected_result_id=expected_result_id,
            storage=storage, asset_root=asset_root, prune=False, owned=owned)
    else:
        outputs = read_result(compiled, folder, task_directory=task_directory,
            expected_task_id=expected_task_id, expected_result_id=expected_result_id,
            storage=storage)['outputs']
    value = jobs._seal({'contract': 'compiled-worker-publication-v1',
        'plan_id': result['plan_id'], 'call_id': result['call_id'],
        'task_id': expected_task_id, 'result_id': expected_result_id,
        'validator_id': implementation(), 'outputs': outputs,
        'started_utc_ns': started, 'finished_utc_ns': time.time_ns()}, 'id')
    save(folder.parent/'publication.json', value)
    return value


def read_published(compiled, directory, *, task_directory, expected_task_id,
                   expected_result_id, expected_publication_id):
    """Coordinator checks bounded metadata; consumers authenticate audio bytes."""
    folder = _directory(directory)
    task = read_json(_directory(task_directory)/'task.json', MAX_META)
    result = _sealed(folder/'result.json', expected_result_id)
    value = _sealed(folder.parent/'publication.json', expected_publication_id)
    return check_published_documents(compiled, task, result, value,
        expected_task_id=expected_task_id, expected_result_id=expected_result_id,
        expected_publication_id=expected_publication_id)


def check_published_documents(compiled, task, result, value, *, expected_task_id,
                              expected_result_id, expected_publication_id):
    """Same closed metadata contract over RPC, without coordinator filesystem IO."""
    task, call = check_task_document(compiled, task, expected_id=expected_task_id)
    result, value = _document(result, expected_result_id), _document(value, expected_publication_id)
    if (set(value) != {'contract', 'plan_id', 'call_id', 'task_id', 'result_id', 'validator_id',
                      'outputs', 'started_utc_ns', 'finished_utc_ns', 'id'}
            or value['contract'] != 'compiled-worker-publication-v1'
            or value['plan_id'] != task['plan_id'] or value['call_id'] != call.id
            or value['task_id'] != task['id'] or value['result_id'] != result['id']
            or value['validator_id'] != implementation()
            or result['producer_id'] != implementation() or result['task_id'] != task['id']
            or result['plan_id'] != task['plan_id'] or result['call_id'] != call.id
            or set(value['outputs']) != set(call.nodes)
            or _content_references(value['outputs']) != _content_references(result['outputs'])
            or type(value['started_utc_ns']) is not int or type(value['finished_utc_ns']) is not int
            or not 0 < value['started_utc_ns'] <= value['finished_utc_ns']):
        raise BalagError("Foreign worker publication or unbound logical outputs.")
    return value
