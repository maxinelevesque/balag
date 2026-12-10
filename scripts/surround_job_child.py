"""Isolated installed CLI entry for one derivative attempt; no checkout balag imports."""

import argparse
import os
from pathlib import Path
import sys


def run(installed, root, inputs, field, output, work):
    if os.environ.get("BALAG_AUDIO_WORKER") != "1":
        raise ValueError("Surround worker requires the authorized remote environment")
    installed, root = Path(installed).resolve(), Path(root).resolve()
    sys.path[:0] = [str(installed), str(root)]
    from balag.cli import parser, dispatch
    from balag.progress import observe
    import json
    from contextlib import nullcontext

    args = parser().parse_args(
        [
            "production",
            "surround-work",
            str(inputs),
            "--field-snapshot",
            str(field),
            "--output",
            str(output),
            "--work",
            str(work),
            "--json",
        ]
    )

    def progress(event, path):
        print("BALAG_PROGRESS=" + json.dumps(event), flush=True)

    selected = os.environ.get("BALAG_SURROUND_QUALIFICATION_CONTROL")
    fault = None
    if selected:
        from scripts.surround_finish_fault import FinishFault

        fault = FinishFault(root, json.loads(selected), Path(work).parent / "finish-control")
    with observe(progress), fault if fault else nullcontext():
        state = dispatch(args)
    if fault:
        fault.close(output, state)
    modules = {
        n: Path(m.__file__).resolve()
        for n, m in sys.modules.items()
        if (n == "balag" or n.startswith("balag.")) and getattr(m, "__file__", None)
    }
    if not modules or any(not p.is_relative_to(installed) for p in modules.values()):
        raise ValueError("Surround child imported balag outside its installed wheel")
    if state["contract"] != "production-surround-worker-result-v1":
        raise ValueError("Surround CLI returned an unrelated contract")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installed", "root", "inputs", "field", "output", "work"):
        parser.add_argument("--" + name, required=True)
    run(**vars(parser.parse_args()))
