"""Private graph attempts over existing source/field/master/receiver capsules.

Children receive only closed causal inputs and publish a new closed capsule.
They never read or mutate the coordinator's canonical session or progress file.
"""

import os
from pathlib import Path
import tempfile
import time

from . import jobs, spatial_processed_session as session
from .authoring import _directory
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .project import digest

TASK = "processed-graph-component-v1"
RESULT = "processed-graph-component-result-v1"
MAX_INPUT = 514 * 1024**2
MAX_META = 1024**2


def implementation():
    return digest(Path(__file__).read_text())


def capture(directory, node, output, *, expected_session_id):
    root, config, intent, state = session._read(directory, expected_session_id)
    spec = next((row for row in session._specs(intent) if row[0] == node["key"]), None)
    if spec is None:
        raise BalagError("Unknown graph component stage.")
    key, kind, item = spec
    expected = {
        "key": key,
        "kind": kind,
        "item": item,
        "dependencies": session._dependencies(intent, kind, item),
    }
    if node != expected or any(k not in state["packets"] for k in node["dependencies"]):
        raise BalagError("Graph component differs from its exact causal frontier.")
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.is_relative_to(root) or root.is_relative_to(output):
        raise BalagError("Private component inputs must be outside the canonical session.")
    output.mkdir()
    capsules = {}
    if kind == "source":
        pack, _, identity, _ = session._transport("source")
        row = pack(session._path(root, kind, item), output / "job.tar.gz")
        capsules["job"] = {
            "file": "job.tar.gz",
            "kind": "source",
            "artifact_id": row[identity],
            "bytes": row["bytes"],
            "sha256": row["sha256"],
        }
    else:
        for i, dependency in enumerate(node["dependencies"]):
            row = state["packets"][dependency]["capsule"]
            name = "dependency-" + str(i) + ".tar.gz"
            with (output / name).open("xb") as sink:
                actual = jobs._hash_file(
                    root / "packets" / (dependency + ".tar.gz"), copy_to=sink, maximum=512 * 1024**2
                )
            if actual != {k: row[k] for k in ("bytes", "sha256")}:
                raise BalagError("Graph dependency capsule changed during capture.")
            capsules[dependency] = {**row, "file": name}
    receiver_files = config["receiver_files"] if kind in ("field", "receiver") else {}
    for name, fact in receiver_files.items():
        target = output / "receiver" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = read_regular(root / "receiver" / name, 2 * 1024**2)
        target.write_bytes(raw)
        if jobs._hash_file(target, maximum=2 * 1024**2) != fact:
            raise BalagError("Graph receiver changed during capture.")
    args = {}
    if kind == "field":
        args = {"scene": intent["scene"], "profile": intent["chunks"][item]["profile"]}
    if kind == "master":
        args = {"profile": intent["master_profile"]}
    if kind == "receiver":
        args = {"profile": config["receiver_profile"]}
    value = jobs._seal(
        {
            "contract": TASK,
            "session_id": config["id"],
            "intent_id": intent["id"],
            "source_id": intent["source_id"],
            "node": expected,
            "capsules": capsules,
            "receiver_files": receiver_files,
            "arguments": args,
            "producer_id": implementation(),
        },
        "id",
    )
    (output / "task.json").write_bytes(session.master.encoded(value))
    read_task(output, expected_id=value["id"])
    return value


def read_task(directory, *, expected_id):
    root = _directory(directory)
    try:
        jobs._hash_file(root / "task.json", maximum=MAX_META)
        value = jobs._unseal(read_json(root / "task.json", MAX_META), "id")
        if (
            set(value)
            != {
                "contract",
                "session_id",
                "intent_id",
                "source_id",
                "node",
                "capsules",
                "receiver_files",
                "arguments",
                "producer_id",
                "id",
            }
            or value["contract"] != TASK
            or value["id"] != expected_id
            or value["producer_id"] != implementation()
            or not all(
                session._hash(value[k]) for k in ("session_id", "intent_id", "source_id", "id")
            )
        ):
            raise BalagError("Invalid component task identity.")
        node = value["node"]
        if (
            set(node) != {"key", "kind", "item", "dependencies"}
            or node["kind"] not in ("source", "field", "master", "receiver")
            or not isinstance(node["dependencies"], list)
        ):
            raise BalagError("Invalid component task node.")
        kind, item = node["kind"], node["item"]
        if kind == "source":
            roles = ["job"]
            if not session._hash(item) or node["dependencies"]:
                raise BalagError("Invalid source component task.")
        else:
            if type(item) is not int or not 0 <= item < 128:
                raise BalagError("Invalid component index.")
            roles = node["dependencies"]
            if kind == "field" and (len(roles) != 1 or not roles[0].startswith("source-")):
                raise BalagError("Invalid field component dependencies.")
            if kind == "master" and roles != ["field-" + str(item)] + (
                ["master-" + str(item - 1)] if item else []
            ):
                raise BalagError("Invalid ordered master component dependencies.")
            if kind == "receiver" and roles != ["master-" + str(item)]:
                raise BalagError("Invalid receiver component dependencies.")
        if node["key"] != kind + "-" + str(item) or set(value["capsules"]) != set(roles):
            raise BalagError("Component capsule roles differ from its node.")
        wanted = {"task.json"}
        total = 0
        for index, role in enumerate(roles):
            row = value["capsules"][role]
            name = "job.tar.gz" if role == "job" else "dependency-" + str(index) + ".tar.gz"
            expected_kind = "source" if role == "job" else role.split("-")[0]
            if (
                set(row) != {"file", "kind", "artifact_id", "bytes", "sha256"}
                or row["file"] != name
                or row["kind"] != expected_kind
                or not session._hash(row["artifact_id"])
                or not session._hash(row["sha256"])
            ):
                raise BalagError("Invalid component capsule locator.")
            fact = jobs._hash_file(root / name, maximum=512 * 1024**2)
            if fact != {k: row[k] for k in ("bytes", "sha256")}:
                raise BalagError("Component input capsule bytes changed.")
            wanted.add(name)
            total += fact["bytes"]
        if kind in ("field", "receiver"):
            if session.receiver_inputs(root / "receiver") != value["receiver_files"]:
                raise BalagError("Component receiver differs from its declared snapshot.")
        elif value["receiver_files"]:
            raise BalagError("Unexpected component receiver snapshot.")
        for name, fact in value["receiver_files"].items():
            wanted.add("receiver/" + name)
            total += fact["bytes"]
        if total > MAX_INPUT:
            raise BalagError("Component input exceeds its aggregate byte bound.")
        actual = set()
        directories = {
            str(parent) for name in wanted for parent in Path(name).parents if str(parent) != "."
        }
        for path in root.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                if path.relative_to(root).as_posix() not in directories:
                    raise BalagError("Unregistered component input directory.")
                continue
            actual.add(path.relative_to(root).as_posix())
        if actual != wanted:
            raise BalagError("Unregistered component input member.")
        expected_args = {
            "field": {"scene", "profile"},
            "master": {"profile"},
            "receiver": {"profile"},
            "source": set(),
        }[kind]
        if set(value["arguments"]) != expected_args:
            raise BalagError("Component arguments differ from its declared role.")
        return value
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as error:
        raise BalagError("Invalid closed component task.") from error


def execute(directory, output, *, expected_id, cache_directory):
    from .processed_window_worker import _guard

    _guard()
    root = _directory(directory)
    task = read_task(root, expected_id=expected_id)
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    if output.is_relative_to(root) or root.is_relative_to(output):
        raise BalagError("Component output must be outside its immutable inputs.")
    output.mkdir()
    kind = task["node"]["kind"]
    with tempfile.TemporaryDirectory(prefix=".component-", dir=output.parent) as folder:
        work = Path(folder)
        inputs = {}
        for index, (role, row) in enumerate(task["capsules"].items()):
            _, unpack, identity, _ = session._transport(row["kind"])
            target = work / ("input-" + str(index))
            unpack(
                root / row["file"],
                target,
                **{"expected_" + identity: row["artifact_id"], "expected_sha256": row["sha256"]},
            )
            inputs[role] = target
        started = time.time_ns()
        if kind == "source":
            from .processed_cached_worker import execute as render_source

            artifact = inputs["job"]
            detail = render_source(artifact, work / "pool", cache_directory)
        elif kind == "field":
            from .spatial_field_stream_render import render_processed

            artifact = work / "field"
            detail = render_processed(
                next(iter(inputs.values())),
                task["arguments"]["scene"],
                task["arguments"]["profile"],
                root / "receiver",
                artifact,
            )
        elif kind == "master":
            from .spatial_master_stage_render import render

            index = task["node"]["item"]
            artifact = work / "master"
            previous = inputs.get("master-" + str(index - 1))
            previous_id = task["capsules"].get("master-" + str(index - 1), {}).get("artifact_id")
            detail = render(
                inputs["field-" + str(index)],
                task["arguments"]["profile"],
                artifact,
                predecessor=previous,
                predecessor_id=previous_id,
            )
        else:
            from .spatial_master_receiver_render import render

            artifact = work / "receiver"
            detail = render(
                next(iter(inputs.values())),
                root / "receiver",
                artifact,
                profile=task["arguments"]["profile"],
            )
        finished = time.time_ns()
        pack, _, identity, _ = session._transport(kind)
        capsule = pack(artifact, output / "packet.tar.gz")
        if read_task(root, expected_id=expected_id) != task:
            raise BalagError("Component inputs changed during execution.")
        value = jobs._seal(
            {
                "contract": RESULT,
                "task_id": task["id"],
                "session_id": task["session_id"],
                "stage": task["node"]["key"],
                "kind": kind,
                "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
                "provider_task_id": os.environ["MODAL_TASK_ID"],
                "producer_id": implementation(),
                "capsule": {
                    "artifact_id": capsule[identity],
                    "sha256": capsule["sha256"],
                    "bytes": capsule["bytes"],
                },
                "detail": {
                    "result": detail,
                    "render_started_utc_ns": started,
                    "render_finished_utc_ns": finished,
                },
            },
            "id",
        )
        (output / "result.json").write_bytes(session.master.encoded(value))
    read_result(
        output,
        expected_task_id=task["id"],
        expected_result_id=value["id"],
        expected_commit=value["source_commit"],
    )
    return value


def read_result(directory, *, expected_task_id, expected_result_id, expected_commit):
    root = _directory(directory)
    jobs._hash_file(root / "result.json", maximum=MAX_META)
    value = jobs._unseal(read_json(root / "result.json", MAX_META), "id")
    if (
        set(value)
        != {
            "contract",
            "task_id",
            "session_id",
            "stage",
            "kind",
            "source_commit",
            "provider_task_id",
            "producer_id",
            "capsule",
            "detail",
            "id",
        }
        or value["contract"] != RESULT
        or value["task_id"] != expected_task_id
        or value["id"] != expected_result_id
        or value["source_commit"] != expected_commit
        or value["producer_id"] != implementation()
        or value["kind"] not in ("source", "field", "master", "receiver")
        or set(p.name for p in root.iterdir()) != {"result.json", "packet.tar.gz"}
    ):
        raise BalagError("Foreign or incomplete component result.")
    fact = jobs._hash_file(root / "packet.tar.gz", maximum=512 * 1024**2)
    if fact != {k: value["capsule"][k] for k in ("bytes", "sha256")} or not session._hash(
        value["capsule"]["artifact_id"]
    ):
        raise BalagError("Component result capsule bytes changed.")
    return {
        "archive": root / "packet.tar.gz",
        "artifact_id": value["capsule"]["artifact_id"],
        "sha256": value["capsule"]["sha256"],
    }


def matches(task, node, config, intent, packets):
    """Value-only recovery filter; acceptance still requires closed readers/adoption."""
    if (
        task.get("session_id") != config["id"]
        or task.get("intent_id") != intent["id"]
        or task.get("source_id") != intent["source_id"]
        or task.get("node") != node
        or task.get("producer_id") != implementation()
    ):
        return False
    kind, item = node["kind"], node["item"]
    if any(k not in packets for k in node["dependencies"]):
        return False
    if kind == "source":
        if task.get("capsules", {}).get("job", {}).get("artifact_id") != item:
            return False
    else:
        if set(task.get("capsules", {})) != set(node["dependencies"]):
            return False
        for key in node["dependencies"]:
            if {k: v for k, v in task["capsules"][key].items() if k != "file"} != packets[key][
                "capsule"
            ]:
                return False
    receiver = config["receiver_files"] if kind in ("field", "receiver") else {}
    args = {}
    if kind == "field":
        args = {"scene": intent["scene"], "profile": intent["chunks"][item]["profile"]}
    if kind == "master":
        args = {"profile": intent["master_profile"]}
    if kind == "receiver":
        args = {"profile": config["receiver_profile"]}
    return task.get("receiver_files") == receiver and task.get("arguments") == args
