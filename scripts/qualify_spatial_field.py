"""Light serial provider controller; retain first field boundary before recovery."""

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def observe(app, description, wait=0):
    from balag.production_remote import _modal

    assert re.fullmatch(r"ap-[A-Za-z0-9]{22}", app) and description in (
        "balag-ci",
        "balag-spatial-field",
    )
    deadline = time.monotonic() + wait
    while True:
        result = subprocess.run(
            [*_modal(), "app", "info", app, "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=45,
        )
        value = (
            json.loads(result.stdout)
            if not result.returncode and len(result.stdout.encode()) < 1024**2
            else {}
        )
        assert value.get("app_id") == app and value.get("description") == description, (
            "Exact provider observation unavailable"
        )
        state = value["lifecycle"]["state"]
        row = {
            "app_id": app,
            "state": state,
            "description": description,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        if state == "stopped":
            return row
        assert (
            state in ("stopping...", "ephemeral", "ephemeral (detached)", "initializing...")
            and time.monotonic() < deadline
        ), row
        time.sleep(min(2, max(0, deadline - time.monotonic())))


def qualify(output, source):
    from balag import jobs
    from balag.bounded_io import read_json
    from balag.production_remote import _modal
    from scripts.spatial_field_cases import TARGET, CHECKS
    from scripts.spatial_reuse_support import sha, write
    from scripts.qualification_transport import unpack, pack
    from scripts.ci_stream import run_checked
    from scripts.build_studio_public_probe import LogTee
    from balag.project import digest

    target = read_json(ROOT / TARGET, 256 * 1024)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    work = output.parent / "spatial-field-control-work"
    work.mkdir()
    state = {
        "contract": "spatial-field-qualification-v1",
        "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
        "targets_sha256": sha(ROOT / TARGET),
        "checks": {},
        "outcome": "started",
        "all_checks_pass": False,
    }

    def save():
        row = {k: v for k, v in state.items() if k != "id"}
        state["id"] = digest(row)
        write(output / "attempt.json", state)

    def check(index, passed):
        name = CHECKS[index]
        state["checks"][name] = bool(passed)
        save()
        assert passed, name
        print(
            "BALAG_PROGRESS="
            + json.dumps(
                {
                    "schema_version": 1,
                    "phase": "field-qualification",
                    "state": "complete",
                    "item": name,
                    "current": len(state["checks"]),
                    "total": len(CHECKS),
                }
            ),
            flush=True,
        )

    save()
    write(output / "targets.json", target)
    try:
        from balag.spatial_field_render import identity

        assert jobs.implementation_identity() == target["source_implementation"]
        assert identity() == target["field_implementation"]
        assert all(sha(ROOT / n) == v for n, v in target["input_files_sha256"].items())
        assert jobs._hash_file(Path(source)) == {
            k: target["input"]["capsule"][k] for k in ("bytes", "sha256")
        }
        state["previous_provider_observation"] = observe(
            target["previous_provider"]["app_id"], "balag-ci"
        )
        check(0, True)
        for mode in ("first", "resume"):
            wire = output.parent / ("spatial-field-" + mode + ".tar.gz")
            command = [
                *_modal(),
                "run",
                "scripts/modal_spatial_field.py",
                "--source-checkpoint",
                str(source),
                "--mode",
                mode,
                "--output",
                str(wire),
            ]
            if mode == "resume":
                command += [
                    "--prior-attempt",
                    str(work / "first/child/attempt.json"),
                    "--forward-checkpoint",
                    str(work / "first/child/capsules/forward.tar.gz"),
                ]
            log_path = output / (mode + "-controller.log")
            with log_path.open("w") as log:
                with redirect_stdout(LogTee(log, sys.stdout)):
                    run_checked(
                        command,
                        cwd=ROOT,
                        env=dict(os.environ),
                        timeout=2700,
                        phase="field-controller-" + mode,
                    )
            unpack(wire, work / mode, state["source_commit"])
            boundary = read_json(work / mode / "attempt.json", 256 * 1024)
            child = read_json(work / mode / "child/attempt.json", 256 * 1024)
            assert (
                boundary["all_checks_pass"]
                and child["all_checks_pass"]
                and child["outcome"] == "complete"
            )
            apps = set(re.findall(r"ap-[A-Za-z0-9]{22}", log_path.read_text()))
            assert len(apps) == 1, apps
            state[mode] = {
                "boundary_id": boundary["id"],
                "child_id": child["id"],
                "wire": jobs._hash_file(wire),
                "app_id": apps.pop(),
                "provider_task_id": child["provider_task_id"],
                "cases": list(child["cases"]),
            }
            save()
            if mode == "first":
                state["first_provider_observation"] = observe(
                    state["first"]["app_id"], "balag-spatial-field", wait=60
                )
                save()
                print("SPATIAL_FIELD_DURABLE_FIRST=" + json.dumps(state["first"]), flush=True)
            else:
                assert state["resume"]["provider_task_id"] != state["first"]["provider_task_id"]
                assert state["resume"]["app_id"] != state["first"]["app_id"]
        first = read_json(work / "first/child/attempt.json", 256 * 1024)
        second = read_json(work / "resume/child/attempt.json", 256 * 1024)
        assert first["source_after"] == second["source_after"] == target["source"]
        assert second["restored"]["export_id"] == first["cases"]["forward"]["export_id"]
        assert first["capsules"]["forward"] == second["restored"]["capsule"]
        assert set(first["cases"]) == {"forward"} and set(second["cases"]) == {"left"}
        for index in range(1, len(CHECKS)):
            check(index, True)
        state.update(outcome="complete", all_checks_pass=True)
    except Exception as error:
        state.update(
            outcome="failed",
            error_type=type(error).__name__,
            error=str(error)[-1500:],
            traceback=traceback.format_exc()[-6000:],
        )
        raise
    finally:
        save()
        receipt = pack(
            output, output.parent / "spatial-field-control.tar.gz", state["source_commit"]
        )
        print("SPATIAL_FIELD_CONTROL_PACK=" + json.dumps(receipt), flush=True)
        assert not {"numpy", "scipy", "soundfile", "supriya", "modal"} & sys.modules.keys()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--source", required=True)
    qualify(**vars(parser.parse_args()))
