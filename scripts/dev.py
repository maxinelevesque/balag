"""Common lightweight checks and static worker preflight. Never submits a job."""

import argparse
import ast
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def suites(root, selected=()):
    names = list(selected) or json.loads((root / "scripts/fast_checks.json").read_text())["suites"]
    if not names or len(names) != len(set(names)):
        raise ValueError("Choose a nonempty unique list of lightweight test modules")
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"test_[a-zA-Z0-9_]+", name):
            raise ValueError("Tests use module names such as test_processed_session_wire_source")
        path = root / "tests" / (name + ".py")
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing regular test module: " + name)
    return names


def check(root, selected=(), *, list_only=False):
    names = suites(root, selected)
    if list_only:
        print(json.dumps({"suites": names, "audio_workers": False}, indent=2))
        return
    # These suites use owned/mocked audio fixtures. Keep their lock/cache writes
    # out of the developer's production cache, including in a managed sandbox.
    with tempfile.TemporaryDirectory(prefix="balag-fast-checks-") as cache:
        env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root / "tests"))),
               "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "XDG_CACHE_HOME": cache}
        subprocess.run([sys.executable, "-m", "ruff", "check", "src", "tests", "scripts"],
                       cwd=root, env=env, check=True)
        for name in names:
            print("BALAG_CHECK=" + name, flush=True)
            subprocess.run(["nice", "-n", "10", sys.executable, "-m", "unittest", "discover",
                            "-s", "tests", "-p", name + ".py", "-v"], cwd=root, env=env,
                           check=True, timeout=300)


def source_file(root, name):
    from scripts.expanded_transport import _source_path
    _source_path(name)
    path = root / name
    current = root
    for part in Path(name).parts:
        current /= part
        if current.is_symlink():
            raise ValueError("Preflight source paths must not contain symlinks: " + name)
    if not path.is_file() or path.stat().st_size > 32 * 1024**2:
        raise ValueError("Missing or oversized preflight input: " + name)
    with path.open("rb") as stream:
        return path, {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def startup_imports(tree):
    result = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "scripts":
            result.update("scripts." + alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("scripts."):
            result.add(node.module)
        elif isinstance(node, ast.Import):
            result.update(alias.name for alias in node.names if alias.name.startswith("scripts."))
    return result


def preflight(root, worker, required=(), timeout=1800):
    from scripts.ci_stream import validate_stage
    validate_stage(timeout, "worker-preflight")
    if not isinstance(worker, str) or not worker.endswith(".py"):
        raise ValueError("Preflight requires an explicit Python worker entrypoint")
    files = {}
    for name in (worker, *required):
        _, files[name] = source_file(root, name)
    queue, visited, bundled, literals = [worker], set(), set(), set()
    while queue:
        name = queue.pop()
        if name in visited:
            continue
        if len(visited) >= 256:
            raise ValueError("Static startup closure exceeds 256 modules")
        path, files[name] = source_file(root, name)
        if path.stat().st_size > 2 * 1024**2:
            raise ValueError("Python startup module exceeds 2 MiB")
        tree = ast.parse(path.read_text(), filename=name)
        visited.add(name)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_local_python_source"):
                bundled.update(arg.value for arg in node.args if isinstance(arg, ast.Constant)
                               and isinstance(arg.value, str))
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and node.value.startswith("scripts/") and node.value.endswith(".py")):
                literals.add(node.value)
        queue.extend(module.replace(".", "/") + ".py" for module in startup_imports(tree))
    for name in sorted(literals):
        _, files[name] = source_file(root, name)
    modules = {name[:-3].replace("/", ".") for name in visited if name != worker}
    if bundled and modules - bundled:
        raise ValueError("Worker image omits static startup helpers: " + ", ".join(sorted(modules - bundled)))
    return {"worker": worker, "controller_timeout_seconds": timeout, "files": files,
            "static_startup_modules": sorted(modules), "declared_image_modules": sorted(bundled),
            "scope": "Static syntax, declared files/literal Python paths, unconditional scripts imports and shared deadline guard. Does not execute the worker, validate arbitrary dynamic imports/CLI combinations, render audio or query a provider."}


@contextmanager
def captured(root, archive, commit):
    if bool(archive) != bool(commit):
        raise ValueError("A captured archive and its full commit must be supplied together")
    if archive is None:
        yield root
        return
    from scripts.expanded_transport import extract_source
    path = Path(archive)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024**2:
        raise ValueError("Expected a bounded regular captured source archive")
    with tempfile.TemporaryDirectory(prefix="balag-worker-preflight-") as folder:
        destination = Path(folder) / "source"
        extract_source(path.read_bytes(), destination, expected_commit=commit)
        yield destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    item = actions.add_parser("check", help="Lint and run declared lightweight suites serially")
    item.add_argument("--suite", action="append", default=[])
    item.add_argument("--list", action="store_true")
    item = actions.add_parser("preflight", help="Inspect an exact worker/source capture without running it")
    item.add_argument("--worker", required=True)
    item.add_argument("--require", action="append", default=[])
    item.add_argument("--timeout", type=int, default=1800)
    item.add_argument("--archive")
    item.add_argument("--commit")
    item.add_argument("--details", action="store_true", help="Include the full checked-file inventory")
    args = parser.parse_args(argv)
    try:
        if args.action == "check":
            check(ROOT, args.suite, list_only=args.list)
        else:
            with captured(ROOT, args.archive, args.commit) as root:
                report = preflight(root, args.worker, args.require, args.timeout)
                report.update(source="captured-commit" if args.archive else "working-tree", commit=args.commit)
                if not args.details:
                    files = report.pop("files")
                    report.update(file_count=len(files), files_sha256=hashlib.sha256(
                        json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest())
                print(json.dumps(report, indent=2))
    except (ValueError, OSError, SyntaxError, subprocess.SubprocessError) as error:
        parser.exit(1, "balag dev: " + str(error) + "\n")


if __name__ == "__main__":
    main()
