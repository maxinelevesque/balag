"""Bounded provider-neutral scheduling of existing processed-session components.

This module schedules dependencies, not audio or trust. Provider adapters must
validate actual closed artifacts before commit returns, persist checkpoints, and
recover/observe their exact prior provider before starting another invocation.
"""

from copy import deepcopy
from pathlib import Path

from . import jobs, spatial_processed_session as session
from .errors import BalagError
from .project import digest

CONTRACT = "processed-render-graph-v1"
MAX_CHILDREN = 3  # One coordinator plus these children: four workers total.
_PRIORITY = {"master": 0, "receiver": 1, "field": 2, "source": 3}


def describe(directory, *, expected_session_id):
    _, config, intent, state = session._read(directory, expected_session_id)
    nodes = [
        {
            "key": key,
            "kind": kind,
            "item": item,
            "dependencies": session._dependencies(intent, kind, item),
        }
        for key, kind, item in session._specs(intent)
    ]
    plan = jobs._seal(
        {
            "contract": CONTRACT,
            "session_id": config["id"],
            "intent_id": intent["id"],
            "executor_id": digest(Path(__file__).read_text()),
            "nodes": nodes,
        },
        "id",
    )
    validate(plan)
    return {
        "plan": plan,
        "recorded_completed": list(state["packets"]),
        "scope": "Dependency plan and recorded progress only. No provider observation or artifact-byte verification.",
    }


def validate(plan):
    try:
        jobs._unseal(plan, "id")
        if (
            set(plan) != {"contract", "session_id", "intent_id", "executor_id", "nodes", "id"}
            or plan["contract"] != CONTRACT
            or plan["executor_id"] != digest(Path(__file__).read_text())
            or any(not session._hash(plan[k]) for k in ("session_id", "intent_id", "id"))
            or not isinstance(plan["nodes"], list)
            or not 1 <= len(plan["nodes"]) <= 416
        ):
            raise BalagError("Invalid processed graph identity or bounds.")
        seen = set()
        for row in plan["nodes"]:
            if (
                not isinstance(row, dict)
                or set(row) != {"key", "kind", "item", "dependencies"}
                or row["kind"] not in _PRIORITY
                or not isinstance(row["key"], str)
                or row["key"] in seen
                or not isinstance(row["dependencies"], list)
                or any(not isinstance(d, str) or d not in seen for d in row["dependencies"])
                or len(set(row["dependencies"])) != len(row["dependencies"])
            ):
                raise BalagError("Processed graph is not a unique topological component order.")
            kind, item = row["kind"], row["item"]
            if kind == "source":
                if not session._hash(item) or row["dependencies"] or row["key"] != "source-" + item:
                    raise BalagError("Invalid source graph node.")
            else:
                if (
                    type(item) is not int
                    or not 0 <= item < 128
                    or row["key"] != kind + "-" + str(item)
                ):
                    raise BalagError("Invalid indexed graph node.")
                if kind == "field":
                    if len(row["dependencies"]) != 1 or not row["dependencies"][0].startswith(
                        "source-"
                    ):
                        raise BalagError("Field nodes require their exact source dependency.")
                if kind == "master" and row["dependencies"] != ["field-" + str(item)] + (
                    ["master-" + str(item - 1)] if item else []
                ):
                    raise BalagError("Master nodes require the exact field and predecessor.")
                if kind == "receiver" and row["dependencies"] != ["master-" + str(item)]:
                    raise BalagError("Receiver nodes require their exact master.")
            seen.add(row["key"])
        return plan
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise BalagError("Invalid processed render graph.") from error


def ready(plan, completed=(), active=(), *, slots=MAX_CHILDREN):
    validate(plan)
    if type(slots) is not int or not 1 <= slots <= MAX_CHILDREN:
        raise BalagError("Graph accepts one to three child slots plus its coordinator.")
    completed, active = set(completed), set(active)
    rows = {r["key"]: r for r in plan["nodes"]}
    if (
        completed & active
        or not completed | active <= rows.keys()
        or len(active) > slots
        or any(not set(rows[k]["dependencies"]) <= completed for k in completed | active)
    ):
        raise BalagError("Graph progress has unknown, overlapping or unfulfilled dependencies.")
    if any(sum(rows[k]["kind"] == kind for k in active) > 1 for kind in ("source", "master")):
        raise BalagError("Source-cache producers and stateful masters retain single ownership.")
    available = [
        r
        for r in plan["nodes"]
        if r["key"] not in completed | active and set(r["dependencies"]) <= completed
    ]
    available.sort(key=lambda r: (_PRIORITY[r["kind"]], str(r["item"]).zfill(64)))
    selected = []
    owned = {rows[k]["kind"] for k in active}
    for row in available:
        if len(active) + len(selected) >= slots:
            break
        if row["kind"] in ("source", "master") and row["kind"] in owned:
            continue
        selected.append(deepcopy(row))
        owned.add(row["kind"])
    return selected


def drive(plan, *, completed=(), submit, wait, commit, checkpoint, slots=MAX_CHILDREN):
    """One coordinator, bounded in-flight calls, and admission before progress.

    submit(node) returns a nonsecret provider call ID. wait(active) returns one
    (stage_key, result) for a terminal call. commit(node,result) authenticates and
    durably admits the actual artifact, then returns. Checkpoints record pending
    submission before a provider call; exceptions never cause an automatic retry.
    Initial completed stages must be verified by the adapter, not a ready flag.
    """
    validate(plan)
    completed = set(completed)
    active = {}
    rows = {r["key"]: r for r in plan["nodes"]}
    dispatching = None

    def save(outcome):
        checkpoint(
            {
                "contract": "processed-graph-progress-v1",
                "plan_id": plan["id"],
                "completed": sorted(completed),
                "active": dict(active),
                "dispatching": dispatching,
                "outcome": outcome,
            }
        )

    ready(plan, completed, slots=slots)
    save("started")
    try:
        while len(completed) < len(rows):
            for node in ready(plan, completed, active, slots=slots):
                key = node["key"]
                dispatching = key
                save("dispatching")
                call = submit(deepcopy(node))
                if (
                    not isinstance(call, str)
                    or not 1 <= len(call) <= 256
                    or any(c.isspace() or ord(c) < 32 for c in call)
                    or call in active.values()
                ):
                    raise BalagError(
                        "Graph submission requires a unique nonsecret provider call ID."
                    )
                active[key] = call
                dispatching = None
                save("running")
            if not active:
                raise BalagError("Incomplete graph has no executable dependency frontier.")
            key, result = wait(dict(active))
            if key not in active:
                raise BalagError("Provider returned an unknown or duplicate graph result.")
            commit(deepcopy(rows[key]), result)
            # A failed admission keeps the stage active/uncertain in its checkpoint.
            del active[key]
            completed.add(key)
            save("running")
        save("complete")
        return {
            "contract": "processed-graph-result-v1",
            "plan_id": plan["id"],
            "completed": len(completed),
            "child_limit": slots,
            "outcome": "complete",
        }
    except BaseException:
        save("uncertain")
        raise


def work(directory, *, expected_session_id, source_jobs=(), adapter, slots=MAX_CHILDREN):
    """Coordinate real component adoption using the existing session contracts.

    The remote adapter submits private component attempts and returns terminal
    capsule locators. It must enforce exact-provider ownership/recovery before
    entering this operation. Children never mutate the canonical session ledger.
    Raw prefill shares the same child budget and must finish before source tasks.
    """
    import uuid
    from . import processed_validation as validation
    from .processed_window_worker import lease, _guard
    from .authoring import _directory

    root = _directory(directory)
    with lease(root / "control.lock"), validation.scope() as proof:
        root, config, intent, state = session._read(root, expected_session_id)
        packets = deepcopy(state["packets"])
        specs = session._specs(intent)
        # Recover locally closed publications first, before any provider access.
        for spec in specs:
            key, kind, item = spec
            if key in packets:
                session._finish(root, config, intent, packets, spec)
            elif session._path(root, kind, item).exists() and all(
                k in packets for k in session._dependencies(intent, kind, item)
            ):
                if (
                    kind != "source"
                    or "render" in jobs.status(session._path(root, kind, item))["verified_stages"]
                ):
                    session._finish(root, config, intent, packets, spec)
        plan = describe(root, expected_session_id=expected_session_id)["plan"]
        if len(packets) == len(specs):
            with proof.fresh():
                return {
                    **session.inspect(root, expected_id=expected_session_id, verify=True),
                    "execution": "not_started_complete_graph",
                    "graph_id": plan["id"],
                }
        _guard()
        if config["executor_sha256"] != session.implementation() or intent[
            "implementation"
        ] != session._planner_implementation(intent):
            raise BalagError("Unfinished graph requires its pinned session/planner implementation.")
        session._admit(root, intent)
        session._inputs(root, intent, source_jobs)
        if len(list((root / "attempts").iterdir())) >= session.MAX_ATTEMPTS:
            raise BalagError(
                "Processed graph retains at most64attempts; archive evidence before continuing."
            )
        attempt = uuid.uuid4().hex + ".json"

        def checkpoint(value):
            session._write(root / "attempts", attempt, {**value, "session_id": expected_session_id})
            if hasattr(adapter, "checkpoint"):
                adapter.checkpoint(deepcopy(value))

        def submit(node):
            # Pass value copies. The provider derives declared causal inputs from
            # these immutable bindings, never a mutable coordinator progress file.
            dependencies = {k: deepcopy(packets[k]) for k in node["dependencies"]}
            return adapter.submit(
                node,
                root=root,
                config=deepcopy(config),
                intent=deepcopy(intent),
                dependencies=dependencies,
            )

        def commit(node, result):
            nonlocal packets
            if not isinstance(result, dict) or set(result) != {"archive", "artifact_id", "sha256"}:
                raise BalagError(
                    "Graph result must locate one externally bound closed component capsule."
                )
            session._adopt_locked(
                root,
                result["archive"],
                expected_id=expected_session_id,
                stage=node["key"],
                expected_artifact_id=result["artifact_id"],
                expected_sha256=result["sha256"],
                verified_batch=True,
            )
            _, _, _, current = session._read(root, expected_session_id)
            packets = deepcopy(current["packets"])
            if node["key"] not in packets:
                raise BalagError("Graph admission did not publish its component progress.")

        if hasattr(adapter, "recover"):
            rows = {row["key"]: row for row in plan["nodes"]}
            for key, result in adapter.recover(
                root=root, config=deepcopy(config), intent=deepcopy(intent)
            ):
                if key not in rows or key in packets:
                    raise BalagError("Recovered graph result is unknown or already admitted.")
                commit(rows[key], result)

        result = drive(
            plan,
            completed=packets,
            submit=submit,
            wait=adapter.wait,
            commit=commit,
            checkpoint=checkpoint,
            slots=slots,
        )
        with proof.fresh():
            verified = session.inspect(root, expected_id=expected_session_id, verify=True)
        return {
            **verified,
            "execution": "complete_graph",
            "graph_id": plan["id"],
            "scheduler": result,
            "validation": proof.report(),
        }
