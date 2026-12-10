"""Typed logical render DAG and conservative physical-call lowering.

No provider calls or numerical imports. Data inputs and validation gates stay
separate; fusion cannot introduce a new external prerequisite or a phase barrier.
The scheduler is critical-path list scheduling under explicit resource limits,
not an assertion of optimal scheduling or measured render performance.
"""

from dataclasses import asdict, dataclass, field, fields
import heapq
import json
import math
import re

from .errors import BalagError
from .project import digest

MAX_NODES = 8192
MAX_PLAN_BYTES = 16 * 1024 * 1024
MAX_WORKERS = 8
NAME = re.compile(r"[a-zA-Z0-9_:/.-]{1,160}\Z")


@dataclass(frozen=True)
class ValueType:
    kind: str
    sample_rate: int = 0
    channels: int = 0
    start_frame: int = 0
    end_frame: int = 0
    policy: str = ""


@dataclass(frozen=True)
class Ref:
    node: str
    port: str = "out"


@dataclass(frozen=True)
class Input:
    ref: Ref
    type: ValueType


@dataclass(frozen=True)
class Gate:
    ref: Ref
    policy: str


@dataclass(frozen=True)
class Resources:
    cpu: float = 2
    memory_mib: int = 3072
    provider: str = "modal"


@dataclass(frozen=True)
class Node:
    id: str
    operation: str
    implementation: str
    runtime: str
    inputs: dict[str, Input] = field(default_factory=dict)
    gates: tuple[Gate, ...] = ()
    outputs: dict[str, ValueType] = field(default_factory=dict)
    parameters: dict = field(default_factory=dict)
    resources: Resources = field(default_factory=Resources)
    cost: float = 1  # Explicit scheduling weight, not seconds without measurements.
    fuse: bool = True

    @property
    def dependencies(self):
        return frozenset([v.ref.node for v in self.inputs.values()]
                         + [gate.ref.node for gate in self.gates])


@dataclass(frozen=True)
class Call:
    id: str
    nodes: tuple[str, ...]
    dependencies: tuple[str, ...]
    resources: Resources
    cost: float


@dataclass(frozen=True)
class Plan:
    nodes: tuple[Node, ...]
    outputs: dict[str, Input]
    provenance: dict = field(default_factory=dict)

    @property
    def identity(self):
        self.ordered()
        return digest({"contract": "render-logical-plan-v1", **asdict(self)})

    def document(self):
        return {"contract": "render-logical-plan-v1", **asdict(self), "id": self.identity}

    def ordered(self):
        """Validate closed typed edges and produce a bounded deterministic order."""
        if not isinstance(self.nodes, tuple) or not 1 <= len(self.nodes) <= MAX_NODES:
            raise BalagError("Render plan exceeds its logical-node bound.")
        by_id = {}
        for node in self.nodes:
            if (not isinstance(node, Node) or type(node.id) is not str or not NAME.fullmatch(node.id)
                    or node.id in by_id or type(node.operation) is not str
                    or not NAME.fullmatch(node.operation)
                    or type(node.implementation) is not str or not node.implementation
                    or type(node.runtime) is not str or not node.runtime
                    or type(node.fuse) is not bool
                    or type(node.cost) not in (int, float) or not math.isfinite(node.cost)
                    or node.cost <= 0 or type(node.inputs) is not dict
                    or type(node.gates) is not tuple or type(node.outputs) is not dict
                    or type(node.parameters) is not dict or not node.outputs):
                raise BalagError("Invalid or duplicate logical render node.")
            r = node.resources
            if (not isinstance(r, Resources) or type(r.cpu) not in (int, float)
                    or not math.isfinite(r.cpu) or not 0 < r.cpu <= 2
                    or type(r.memory_mib) is not int or not 1 <= r.memory_mib <= 3072
                    or r.provider not in ("modal", "external")):
                raise BalagError("Render node exceeds the standard resource policy.")
            # Parameters must be finite portable JSON, never provider/backend objects.
            try:
                digest(node.parameters)
            except (ValueError, TypeError) as exc:
                raise BalagError("Render parameters must be portable finite values.") from exc
            for name, port in node.outputs.items():
                _port(name, port)
            by_id[node.id] = node
        dependents = {name: [] for name in by_id}
        remaining = {}
        for node in self.nodes:
            for name, value in node.inputs.items():
                _input(name, value, by_id)
            for gate in node.gates:
                if (not isinstance(gate, Gate) or type(gate.policy) is not str or not gate.policy
                        or _resolve(gate.ref, by_id) != ValueType("receipt", policy=gate.policy)):
                    raise BalagError("Render validation gate has the wrong receipt policy.")
            remaining[node.id] = len(node.dependencies)
            for dependency in node.dependencies:
                dependents[dependency].append(node.id)
        if type(self.outputs) is not dict or type(self.provenance) is not dict:
            raise BalagError("Invalid render output/provenance mapping.")
        for name, value in self.outputs.items():
            _input(name, value, by_id)
        ready = [name for name, count in remaining.items() if count == 0]
        heapq.heapify(ready)
        result = []
        while ready:
            name = heapq.heappop(ready)
            result.append(by_id[name])
            for child in dependents[name]:
                remaining[child] -= 1
                if remaining[child] == 0:
                    heapq.heappush(ready, child)
        if len(result) != len(self.nodes):
            raise BalagError("Render computation/validation graph contains a cycle.")
        return tuple(result)


def _port(name, port):
    if (type(name) is not str or not NAME.fullmatch(name) or not isinstance(port, ValueType)
            or type(port.kind) is not str or not NAME.fullmatch(port.kind) or type(port.policy) is not str
            or any(type(v) is not int for v in (port.sample_rate, port.channels,
                                               port.start_frame, port.end_frame))):
        raise BalagError("Invalid render output type.")
    if port.kind == "pcm":
        if (not 8000 <= port.sample_rate <= 384000 or not 1 <= port.channels <= 64
                or not 0 <= port.start_frame < port.end_frame <= 6144 * port.sample_rate
                or port.policy):
            raise BalagError("Invalid PCM original-frame geometry.")
    elif (any((port.sample_rate, port.channels, port.start_frame, port.end_frame))
          or (bool(port.policy) != (port.kind == "receipt"))):
        raise BalagError("Non-PCM types cannot carry PCM geometry; receipts need a policy.")


def _resolve(ref, nodes):
    if not isinstance(ref, Ref) or ref.node not in nodes or ref.port not in nodes[ref.node].outputs:
        raise BalagError("Render edge names a missing node/output.")
    return nodes[ref.node].outputs[ref.port]


def _input(name, value, nodes):
    if (type(name) is not str or not NAME.fullmatch(name) or not isinstance(value, Input)
            or _resolve(value.ref, nodes) != value.type):
        raise BalagError("Render data edge has an incompatible output type/clock.")


CHAIN_OPERATIONS = frozenset(("linked-master/v1", "validate-master/v1"))
MAX_CHAIN_NODES = 64


def lower(plan, *, fuse=True, max_fused_nodes=16, chains=CHAIN_OPERATIONS, max_chain_nodes=MAX_CHAIN_NODES):
    """Fuse compatible adjacent operations without adding dependencies.

    A later node joins a call only if its prerequisites already belong to that
    call or were required before the call began. Every logical node remains in
    the call's ordered membership. Stateful/remote-publication boundaries opt out.

    Ordered chains (``chains``; linked mastering by default) are the one
    exception: a chain node may join a call made only of chain nodes that
    already holds one of its prerequisites, even when it brings a new external
    input. That call then waits for all its inputs, so its first member starts
    later; this pays off because each chain step is small next to per-call
    overhead, and the chain is strictly serial anyway (design decision, 2026-12-09).
    """
    if (type(fuse) is not bool or type(max_fused_nodes) is not int or not 1 <= max_fused_nodes <= 64
            or type(max_chain_nodes) is not int or not 1 <= max_chain_nodes <= 64
            or not isinstance(chains, frozenset)):
        raise BalagError("Invalid physical fusion policy.")
    ordered = plan.ordered()
    groups, owner = [], {}
    by_id = {node.id: node for node in ordered}
    for node in ordered:
        candidates = {owner[d] for d in node.dependencies} if fuse and node.fuse else set()
        selected = None
        for index in sorted(candidates, reverse=True):
            members = groups[index]
            first = by_id[members[0]]
            external = set().union(*(by_id[m].dependencies for m in members)) - set(members)
            same = first.resources == node.resources and first.runtime == node.runtime
            if (len(members) < max_fused_nodes and first.fuse
                    and all(by_id[m].fuse for m in members)
                    and same and node.dependencies <= set(members) | external):
                selected = index
                break
            if (node.operation in chains and len(members) < max_chain_nodes and same
                    and all(by_id[m].operation in chains and by_id[m].fuse for m in members)
                    and node.dependencies & set(members)):
                selected = index
                break
        if selected is None:
            selected = len(groups)
            groups.append([])
        groups[selected].append(node.id)
        owner[node.id] = selected
    calls = []
    for index, members in enumerate(groups):
        dependencies = {owner[d] for m in members for d in by_id[m].dependencies
                        if owner[d] != index}
        calls.append(Call(f"call:{index}", tuple(members),
                          tuple(f"call:{i}" for i in sorted(dependencies)),
                          by_id[members[0]].resources,
                          sum(by_id[m].cost for m in members)))
    # Check the quotient as well as the logical DAG; a fusion bug must fail closed.
    _calls(calls)
    return tuple(calls)


def _calls(calls):
    if not calls or len(calls) > MAX_NODES or len({c.id for c in calls}) != len(calls):
        raise BalagError("Invalid physical call collection.")
    by_id = {c.id: c for c in calls}
    done = set()
    result = []
    for _ in range(len(calls)):
        ready = [c for c in calls if c.id not in done and set(c.dependencies) <= done]
        if not ready:
            raise BalagError("Physical render plan contains a cycle/missing dependency.")
        for call in ready:
            if (type(call.cost) not in (int, float) or not math.isfinite(call.cost)
                    or call.cost <= 0):
                raise BalagError("Invalid physical scheduling weight.")
            done.add(call.id)
            result.append(call)
        if len(done) == len(calls):
            return by_id, tuple(result)
    raise BalagError("Physical render graph did not close.")


def schedule(calls, *, slots=3, cpu=6, memory_mib=9216):
    """Deterministic bounded schedule for inspection and priority calculation.

    Weights include no implied provider startup/transfer cost. External-provider
    operations remain explicit and cannot be mistaken for free Modal capacity.
    """
    if (type(slots) is not int or not 1 <= slots <= MAX_WORKERS
            or type(cpu) not in (int, float) or not math.isfinite(cpu) or not 0 < cpu <= 2*MAX_WORKERS
            or type(memory_mib) is not int or not 1 <= memory_mib <= 3072*MAX_WORKERS):
        raise BalagError("Schedule exceeds eight standard child allocations.")
    by_id, order = _calls(calls)
    if any(c.resources.provider != "modal" for c in calls):
        raise BalagError("External calls require a separately authorized provider scheduler.")
    if any(c.resources.cpu > cpu or c.resources.memory_mib > memory_mib for c in calls):
        raise BalagError("A render call cannot fit the scheduling budget.")
    children = {name: [] for name in by_id}
    for call in calls:
        for dependency in call.dependencies:
            children[dependency].append(call.id)
    tail = {}
    for call in reversed(order):
        tail[call.id] = call.cost + max((tail[c] for c in children[call.id]), default=0)
    done, started, running, spans = set(), set(), [], []
    time = 0
    while len(done) < len(calls):
        ready = sorted((c for c in calls if c.id not in started and set(c.dependencies) <= done),
                       key=lambda c: (-tail[c.id], c.id))
        for call in ready:
            if len(running) >= slots:
                break
            if (sum(by_id[s["call"]].resources.cpu for s in running) + call.resources.cpu > cpu
                    or sum(by_id[s["call"]].resources.memory_mib for s in running)
                    + call.resources.memory_mib > memory_mib):
                continue
            slot = next(i for i in range(slots) if i not in {s["slot"] for s in running})
            span = {"call": call.id, "slot": slot, "start": time, "end": time + call.cost}
            spans.append(span)
            running.append(span)
            started.add(call.id)
        if not running:
            raise BalagError("No executable frontier within the render resource budget.")
        time = min(span["end"] for span in running)
        for span in list(running):
            if span["end"] == time:
                done.add(span["call"])
                running.remove(span)
    return {"contract": "render-schedule-v1", "spans": spans, "cost": time,
            "critical_path_cost": max(tail.values()), "slots": slots,
            "units": "declared_weights_not_measured_seconds"}


def computation_key(node, input_content_ids):
    """DSP keys consume actual content, never receipt IDs or whole-plan provenance.

    Input bytes must still be authenticated by the executor. Passing a changed
    gate policy changes plan identity and required checks, not unrelated PCM keys.
    """
    if set(input_content_ids) != set(node.inputs) or any(
        type(v) is not str or len(v) != 64 or any(c not in "0123456789abcdef" for c in v)
        for v in input_content_ids.values()
    ):
        raise BalagError("Computation keys need every actual input content identity.")
    return digest({"operation": node.operation, "implementation": node.implementation,
                   "runtime": node.runtime, "parameters": node.parameters,
                   "inputs": input_content_ids, "outputs": {k: asdict(v) for k, v in node.outputs.items()}})


def from_document(value, *, expected_id):
    """Read a sealed portable plan; never reconstruct arbitrary named classes."""
    try:
        if (type(value) is not dict or set(value) != {"contract", "nodes", "outputs", "provenance", "id"}
                or value["contract"] != "render-logical-plan-v1" or value["id"] != expected_id
                or digest({k: v for k, v in value.items() if k != "id"}) != expected_id
                or len(json.dumps(value, allow_nan=False).encode()) > MAX_PLAN_BYTES
                or type(value["nodes"]) is not list or not 1 <= len(value["nodes"]) <= MAX_NODES):
            raise BalagError("Render plan differs from its sealed identity/bound.")

        def build(cls, body, **overrides):
            if type(body) is not dict or set(body) != {f.name for f in fields(cls)}:
                raise BalagError("Portable render plan has unknown/missing typed fields.")
            return cls(**(body | overrides))

        def data(body):
            return build(Input, body, ref=build(Ref, body["ref"]), type=build(ValueType, body["type"]))

        nodes = []
        for row in value["nodes"]:
            nodes.append(build(Node, row,
                inputs={name: data(body) for name, body in row["inputs"].items()},
                gates=tuple(build(Gate, gate, ref=build(Ref, gate["ref"])) for gate in row["gates"]),
                outputs={name: build(ValueType, body) for name, body in row["outputs"].items()},
                resources=build(Resources, row["resources"])))
        result = Plan(tuple(nodes), {name: data(body) for name, body in value["outputs"].items()}, value["provenance"])
        if result.identity != expected_id:
            raise BalagError("Portable render plan changed during typed materialization.")
        return result
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError) as exc:
        raise BalagError("Invalid portable typed render plan.") from exc
