"""Immutable hash-addressed inputs for the existing owned AWS Atmos bucket.

The delivery controller must reserve its approved budget before calling this
transport. Run beside the converter on the render host; no bulk WAV download is
required. Accept an already authenticated SDK client, never credentials in files
or source capsules. This helper neither creates nor retries encoding jobs.
"""

import base64
import hashlib
import os
from pathlib import Path
import re
import stat

MAX_BYTES = 1024**3
FORMATS = {"cbi16-pcm24-v1": "cbi16.wav", "picture-mp4-v1": "picture.mp4"}


class ContentNotFound(FileNotFoundError):
    """The exact object is absent; materialize its bytes before publication."""


def _status(error):
    return getattr(error, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")


def put_content(path, fact, client, *, bucket, format):
    """Reuse an exact server checksum or publish conditionally; return a URI/hash.

    PutObject is atomic; IfNoneMatch prevents replacing an existing object.
    A timeout remains uncertain. A later invocation checks the exact same key
    before sending bytes, without creating a replacement encoding request.
    https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html
    """
    account = re.fullmatch(r"balag-atmos-([0-9]{12})-us-east-2", bucket) if isinstance(bucket, str) else None
    if (account is None or format not in FORMATS or not isinstance(fact, dict)
            or set(fact) != {"bytes", "sha256"} or type(fact["bytes"]) is not int
            or not 0 < fact["bytes"] <= MAX_BYTES or not isinstance(fact["sha256"], str)
            or re.fullmatch(r"[a-f0-9]{64}", fact["sha256"]) is None):
        raise ValueError("Expected a bounded content witness and the existing owned Ohio bucket.")
    key = "input/content/" + fact["sha256"] + "/" + FORMATS[format]
    checksum = base64.b64encode(bytes.fromhex(fact["sha256"])).decode()
    metadata = {"sha256": fact["sha256"], "balag-format": format}
    location = {"Bucket": bucket, "Key": key, "ExpectedBucketOwner": account[1]}

    def existing():
        try:
            row = client.head_object(**location, ChecksumMode="ENABLED")
        except Exception as error:
            if _status(error) == 404:
                return False
            raise  # Forbidden, unavailable and unknown never mean absent.
        if (row.get("ContentLength") != fact["bytes"] or row.get("ChecksumSHA256") != checksum
                or row.get("Metadata") != metadata or row.get("ServerSideEncryption") != "AES256"):
            raise ValueError("Existing Atmos input conflicts with its content address; preserve it.")
        return True

    hit = existing()
    if not hit:
        if path is None:
            raise ContentNotFound("Atmos input is absent from its exact content address.")
        from balag.authoring import _directory

        path = Path(path)
        _directory(path.parent)
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
                before = os.fstat(stream.fileno())
                if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                        or before.st_size != fact["bytes"]):
                    raise ValueError("Atmos source differs from the prepared byte witness.")
                hashed = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
                if (hashed != fact["sha256"] or (before.st_size, before.st_mtime_ns)
                        != (after.st_size, after.st_mtime_ns)):
                    raise ValueError("Atmos source differs from the prepared byte witness.")
                stream.seek(0)  # Send the same opened file that was authenticated.
                row = client.put_object(**location, Body=stream, ContentLength=fact["bytes"],
                    ChecksumSHA256=checksum, ServerSideEncryption="AES256", Metadata=metadata,
                    IfNoneMatch="*")
            if row.get("ChecksumSHA256") != checksum:
                raise ValueError("S3 did not confirm the Atmos source checksum.")
        except Exception as error:
            if _status(error) not in (409, 412):
                raise
            # A concurrent identical writer may have closed the same object.
            # Never overwrite or blindly repeat a conflicted publication.
            hit = True
        if not existing():
            raise ValueError("Atmos input has no confirmed closed S3 object; recover its exact key.")
    return {"contract": "atmos-s3-content-v1", "uri": "s3://" + bucket + "/" + key,
            "file": fact, "format": format, "checksum_sha256_base64": checksum,
            "cache_hit": hit, "scope": "Exact server-confirmed immutable input, not an encoding job or Atmos acceptance."}
