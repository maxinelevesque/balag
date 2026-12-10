"""Bounded live CI logs with a process-group deadline; standard library only."""
import json
import math
import os
import re
import selectors
import signal
import subprocess
import time


def validate_stage(timeout, phase):
    if (not isinstance(phase, str) or not re.fullmatch('[a-z][a-z0-9_-]{0,63}', phase)
            or type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 3600):
        raise ValueError('CI stage requires a bounded deadline and path-free phase ID')


def run_checked(command, *, cwd, env, timeout, phase):
    validate_stage(timeout, phase)
    started = time.monotonic()
    deadline = started + timeout
    print('BALAG_PROGRESS=' + json.dumps({'schema_version': 1, 'phase': phase, 'state': 'started'}), flush=True)
    process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True)
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    pending, total = bytearray(), 0
    complete = False
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            for key, _ in selector.select(min(1, remaining)):
                block = os.read(key.fd, 4096)
                if not block:
                    selector.unregister(key.fileobj)
                    break
                total += len(block)
                if total > 8 * 1024 * 1024:
                    raise RuntimeError('CI stage exceeded8MiB of diagnostic output')
                pending.extend(block)
                while True:
                    newline = pending.find(b'\n')
                    if 0 <= newline <= 16384:
                        print(bytes(pending[:newline]).decode(errors='replace'), flush=True)
                        del pending[:newline + 1]
                    elif len(pending) > 16384:
                        print(bytes(pending[:16384]).decode(errors='replace') + ' [continued]', flush=True)
                        del pending[:16384]
                    else:
                        break
        if pending:
            print(pending.decode(errors='replace'), flush=True)
        code = process.wait(timeout=max(0.001, deadline - time.monotonic()))
        if code:
            raise RuntimeError('CI stage ' + phase + ' failed with exit ' + str(code))
        complete = True
        print('BALAG_PROGRESS=' + json.dumps({'schema_version': 1, 'phase': phase, 'state': 'complete',
              'elapsed_seconds': round(time.monotonic() - started, 3)}), flush=True)
    finally:
        if not complete:
            # Also kill descendants if the group leader has already exited.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        selector.close()
        process.stdout.close()
