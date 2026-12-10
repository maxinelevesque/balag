"""Local provider binding for atomic ownership plus durable, no-overwrite journal."""

import io
import json
import re


def claim(atomic, volume, *, app_id, description, request_id):
    from balag import render_ownership as owner, production_remote as controller

    def path(key):
        if re.fullmatch(r"render-(?:owner:[0-9]{6}|release:[a-f0-9]{32}|checkpoint:[0-9]{6})", key) is None:
            raise ValueError("Invalid immutable render journal key")
        return "/render-ownership/" + key.replace(":", "-") + ".json"

    def read(key):
        raw = bytearray()
        try:
            for block in volume.read_file(path(key)):
                raw.extend(block)
                if len(raw) > 8192:
                    raise ValueError("Render ownership journal exceeds8KiB")
        except FileNotFoundError:
            return None
        return json.loads(raw)

    def publish(key, value):
        raw = json.dumps(value, sort_keys=True, allow_nan=False).encode()
        if len(raw) > 8192:
            raise ValueError("Render ownership journal exceeds8KiB")
        try:
            with volume.batch_upload(force=False) as upload:
                upload.put_file(io.BytesIO(raw), path(key))
        except Exception:
            # A simultaneous reader can repair the same insertion. An existing
            # identical immutable record is the only accepted upload collision.
            if read(key) != value:
                raise
        if read(key) != value:
            raise ValueError("Render ownership journal publication differs")

    return owner.claim(owner.DurableStore(atomic, read, publish), app_id=app_id,
                       description=description, request_id=request_id, observe=controller._observe)
