"""Provider-neutral execution of compiled calls with one admitting coordinator."""

from .errors import BalagError
from .render_plan import _calls, lower


def drive(compiled, adapter, *, slots=3, cpu=6, memory_mib=9216, recover_only=False):
    from .render_plan import schedule

    calls = lower(compiled.plan)
    plan_id = compiled.plan.identity
    schedule(calls, slots=slots, cpu=cpu, memory_mib=memory_mib)  # Validate hard ceilings first.
    by_id, order = _calls(calls)
    children = {name: [] for name in by_id}
    for call in calls:
        for parent in call.dependencies:
            children[parent].append(call.id)
    tail = {}
    for call in reversed(order):
        tail[call.id] = call.cost + max((tail[c] for c in children[call.id]), default=0)
    values, completed, active = {}, set(), {}

    def checkpoint(outcome, dispatching=None):
        adapter.checkpoint({"plan_id": plan_id, "outcome": outcome,
                            "completed": sorted(completed), "active": dict(active), "dispatching": dispatching})

    def admit(call, result):
        outputs = adapter.admit(call, result)
        if set(outputs) != set(call.nodes) or set(outputs) & values.keys():
            raise BalagError("Compiled coordinator received foreign/duplicate logical outputs.")
        values.update(outputs)
        completed.add(call.id)

    def unchanged_plan():
        if compiled.plan.identity != plan_id:
            raise BalagError("Compiled plan changed during execution; refuse completion.")

    checkpoint("recovering")
    try:
        # Recovery is topological and finishes before any new provider submission.
        for call in order:
            if not set(call.dependencies) <= completed:
                continue
            result = adapter.recover(call, values)
            if result is not None:
                admit(call, result)
                checkpoint("recovered")
        if recover_only:
            unchanged_plan()
            checkpoint("recovered_closed_only")
            return {"plan_id": plan_id, "completed": sorted(completed),
                    "values": values, "outputs": {name: values[v.ref.node]
                    for name, v in compiled.plan.outputs.items() if v.ref.node in values},
                    "complete": len(completed) == len(calls)}
        while len(completed) != len(calls):
            ready = sorted((c for c in calls if c.id not in completed and c.id not in active
                            and set(c.dependencies) <= completed), key=lambda c: (-tail[c.id], c.id))
            batch = []
            reserved = list(active)
            for call in ready:
                if len(reserved) >= slots:
                    break
                if (sum(by_id[k].resources.cpu for k in reserved) + call.resources.cpu > cpu
                        or sum(by_id[k].resources.memory_mib for k in reserved)
                        + call.resources.memory_mib > memory_mib):
                    continue
                batch.append(call)
                reserved.append(call.id)
            if batch:
                # Preserve the whole uncertain wave, then publish all inputs in
                # a durable metadata transaction before any worker RPC.
                checkpoint("dispatching", [c.id for c in batch])
                adapter.prepare(batch, values)
            for call in batch:
                token = adapter.submit(call, values)
                if not isinstance(token, str) or not token or token in active.values():
                    raise BalagError("Invalid/duplicate compiled provider call identity.")
                active[call.id] = token
            if batch:
                checkpoint("running")
            if not active:
                raise BalagError("No executable compiled frontier within the resource budget.")
            name, result = adapter.wait(dict(active))
            if name not in active:
                raise BalagError("Unsolicited compiled provider result.")
            admit(by_id[name], result)
            del active[name]
            checkpoint("admitted")
        unchanged_plan()
        checkpoint("complete")
        return {"plan_id": plan_id, "completed": sorted(completed),
                "values": values, "outputs": {name: values[v.ref.node] for name, v in compiled.plan.outputs.items()}}
    except BaseException:
        checkpoint("uncertain")
        raise
