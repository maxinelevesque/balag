"""Isolated installed CLI entry for one derivative attempt; no checkout balag imports."""

import argparse
import os
from pathlib import Path
import sys


def run(installed, root, inputs, source, output, work):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Field worker requires the authorized remote environment")
    installed, root = Path(installed).resolve(), Path(root).resolve()
    sys.path[:0] = [str(installed), str(root)]
    from balag.cli import parser, dispatch
    from balag.progress import observe
    import json

    args = parser().parse_args(
        [
            "production",
            "field-work",
            str(inputs),
            "--source-capsule",
            str(source),
            "--output",
            str(output),
            "--work",
            str(work),
            "--json",
        ]
    )
    control = os.environ.get("BALAG_FIELD_QUALIFICATION_CONTROL")
    fault = None
    if control:
        from scripts.field_finish_fault import FinishFault

        fault = FinishFault(json.loads(control), Path(work).parent / "finish-fault-support")

    def progress(event, path):
        print("BALAG_PROGRESS=" + json.dumps(event), flush=True)
        if fault:
            fault.observe(event)

    try:
        with observe(progress):
            state = dispatch(args)
        if fault:
            fault.close(output, state)
    finally:
        if fault:
            fault.restore_path()
    modules = {
        n: Path(m.__file__).resolve()
        for n, m in sys.modules.items()
        if (n == "balag" or n.startswith("balag.")) and getattr(m, "__file__", None)
    }
    if not modules or any(not p.is_relative_to(installed) for p in modules.values()):
        raise ValueError("Field child imported balag outside its installed wheel")
    if state["contract"] != "production-field-worker-result-v1":
        raise ValueError("Field CLI returned an unrelated contract")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installed", "root", "inputs", "source", "output", "work"):
        parser.add_argument("--" + name, required=True)
    run(**vars(parser.parse_args()))
