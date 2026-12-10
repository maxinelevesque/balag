"""One owned AWS Atmos pilot; durable reservation, no automatic job retry.

AWS responses/config stay in ignored caches. This is an integration driver,
not a general Atmos exporter. The source is the retained eight-second master.
"""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import wave

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".balag-cache/aws-atmos-pilot-v1"
PRIVATE = ROOT / ".balag-cache/aws-private"
LEDGER = ROOT / ".balag-cache/aws-atmos-budget.json"
REGION = "us-east-2"
MASTER_SHA = "c99b67c0208a7a2dd2a45a1591b36772d6db5749f85f39ec2bc27d8b21a93a90"
ORDER = ["L", "R", "C", "LFE", "Ls", "Rs", "Lrs", "Rrs",
         "Lw", "Rw", "Ltf", "Rtf", "Ltm", "Rtm", "Ltr", "Rtr"]
MAP = [0, 1, 2, 3, 4, 5, 6, 7, None, None, 8, 9, None, None, 10, 11]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def reserve(path, intent, *, scope="one eight-second encode plus scratch/transfer", us_cents=50):
    """Reserve a bounded envelope once; never release it speculatively."""
    if type(us_cents) is not int or not 50 <= us_cents <= 1000:
        raise ValueError("Reservation must be50..1000whole US cents")
    with path.with_suffix(".lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = json.loads(path.read_text()) if path.exists() else {
            "ceiling_us_cents": 1000, "reservations": {}}
        if data["ceiling_us_cents"] != 1000:
            raise ValueError("Unexpected budget ceiling")
        if intent in data["reservations"]:
            raise ValueError("Submission already reserved; recover it, never resubmit")
        if sum(row["us_cents"] for row in data["reservations"].values()) + us_cents > 1000:
            raise ValueError("Total AWS authorization exhausted")
        data["reservations"][intent] = {
            "us_cents": us_cents, "scope": scope,
            "state": "submission-started-or-unknown"}
        save(path, data)


def aws(arguments, receipt, *, work=WORK):
    env = os.environ.copy()
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_ROLE_ARN",
                "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
                "AWS_CONTAINER_CREDENTIALS_FULL_URI"):
        env.pop(key, None)
    env.update(AWS_CONFIG_FILE=str(PRIVATE / "config"),
               AWS_SHARED_CREDENTIALS_FILE=str(PRIVATE / "credentials"),
               AWS_LOGIN_CACHE_DIRECTORY=str(PRIVATE / "login-cache"),
               AWS_EC2_METADATA_DISABLED="true", AWS_PAGER="", AWS_MAX_ATTEMPTS="1",
               AWS_CLI_AUTO_PROMPT="off")
    cmd = [str(ROOT / ".balag-cache/aws-tools/bin/aws"), "--profile", "balag-atmos",
           "--region", REGION, "--output", "json", "--no-cli-pager", *arguments]
    deadline = 120
    if arguments[:2] == ["s3api", "put-object"]:
        body = Path(arguments[arguments.index("--body")+1])
        if body.is_symlink() or not body.is_file() or not 0 < body.stat().st_size <= 768*1024**2:
            raise ValueError("S3 source upload requires a bounded regular file")
        deadline = 900
    try:
        result = subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=deadline)
    except subprocess.TimeoutExpired:
        save(work / receipt, {"returncode":None,"timed_out":True,
            "operation":arguments[:2],"deadline_seconds":deadline})
        raise
    save(work / receipt, {"returncode": result.returncode,
                          "stdout": result.stdout, "stderr": result.stderr})
    if result.returncode:
        raise RuntimeError("AWS operation failed; inspect ignored receipt " + receipt)
    return json.loads(result.stdout) if result.stdout.strip() else {}


def remap(data, channels=12):
    if channels != 12 or len(data) % 36:
        raise ValueError("Expected complete twelve-channel PCM24 frames")
    # Exact byte transposition, without resynthesis, scaling or an upmix.
    out = bytearray(len(data) // 36 * 48)
    for target, source in enumerate(MAP):
        if source is None:
            continue
        for byte in range(3):
            out[target*3+byte::48] = data[source*3+byte::36]
    return bytes(out)


def validate_job(job, *, work=WORK):
    """Validate input shapes directly; CLI output-skeleton generation is broken here."""
    model = json.loads((ROOT / ".balag-cache/aws-tools/share/aws-cli/v2/current/dist/"
                        "awscli/botocore/data/mediaconvert/2017-08-29/service-2.json").read_text())
    shapes = model["shapes"]

    def check(name, value, path):
        shape = shapes[name]
        kind = shape["type"]
        expected = {"structure": dict, "map": dict, "list": list, "string": str,
                    "integer": int, "long": int, "boolean": bool,
                    "double": (int, float), "float": (int, float)}[kind]
        if not isinstance(value, expected) or (kind in ("integer", "long") and type(value) is bool):
            raise ValueError("Invalid input type at " + path)
        if "enum" in shape and value not in shape["enum"]:
            raise ValueError("Invalid input enum at " + path)
        bound = len(value) if kind in ("structure", "map", "list", "string") else value
        if "min" in shape and bound < shape["min"] or "max" in shape and bound > shape["max"]:
            raise ValueError("Invalid input bounds at " + path)
        if kind == "structure":
            if set(shape.get("required", [])) - value.keys() or value.keys() - shape["members"].keys():
                raise ValueError("Missing or unknown input member at " + path)
            for key, item in value.items():
                check(shape["members"][key]["shape"], item, path + "." + key)
        elif kind == "map":
            for key, item in value.items():
                check(shape["key"]["shape"], key, path + ".key")
                check(shape["value"]["shape"], item, path + ".value")
        elif kind == "list":
            for item in value:
                check(shape["member"]["shape"], item, path + "[]")
    check(model["operations"]["CreateJob"]["input"]["shape"], job, "CreateJob")
    save(work / "input-model-validation.json", {"pass": True,
         "scope": "Installed SDK input types, members, enums and bounds; not service-side validation"})


def prepare():
    original = (WORK / "owned-master.wav").read_bytes()
    if digest(original) != MASTER_SHA:
        raise ValueError("Retained owned source hash differs")
    with wave.open(str(WORK / "owned-master.wav"), "rb") as source:
        if source.getparams()[:4] != (12, 3, 48000, 384000):
            raise ValueError("Owned master geometry differs")
        pcm = source.readframes(384000)
    output = remap(pcm)
    proofs = []
    for target, source in enumerate(MAP):
        got = b"".join(output[target*3+i::48] for i in range(3))
        expected = (b"".join(pcm[source*3+i::36] for i in range(3))
                    if source is not None else bytes(len(got)))
        if got != expected:
            raise ValueError("Physical channel mapping differs")
        proofs.append({"channel": ORDER[target], "source_index": source,
                       "bytes_sha256": digest(got), "silent": not any(got)})
    with wave.open(str(WORK / "cbi16.wav"), "wb") as dest:
        dest.setparams((16, 3, 48000, 384000, "NONE", "not compressed"))
        dest.writeframes(output)
    save(WORK / "source-audit.json", {
        "original_sha256": MASTER_SHA, "source_frames": 384000, "sample_rate": 48000,
        "order": ORDER, "mapping": proofs,
        "cbi16_sha256": digest((WORK / "cbi16.wav").read_bytes()),
        "scope": "Static floor/height PCM byte preservation; no ADM or device acceptance"})


def identity(*, work=WORK):
    data = aws(["sts", "get-caller-identity"], "identity.json", work=work)
    if not data["Arn"].endswith(":user/balag-atmos"):
        raise ValueError("Reject root or any unexpected identity before service access")
    return data["Account"]


def request(account):
    bucket = "balag-atmos-" + account + "-" + REGION
    prefix = "s3://" + bucket
    settings = {
        "TimecodeConfig": {"Source": "ZEROBASED"},
        "Inputs": [{"FileInput": prefix + "/input/pilot-v1/black.mp4",
                    "InputClippings": [{"StartTimecode": "00:00:00:00", "EndTimecode": "00:00:07:23"}],
                    "TimecodeSource": "ZEROBASED", "VideoSelector": {},
                    "AudioSelectors": {"Immersive": {
                        "ExternalAudioFileInput": prefix + "/input/pilot-v1/cbi16.wav",
                        "SelectorType": "TRACK", "Tracks": [1]}}}],
        "OutputGroups": [{"Name": "File Group", "OutputGroupSettings": {
            "Type": "FILE_GROUP_SETTINGS", "FileGroupSettings": {
                "Destination": prefix + "/output/pilot-v1/owned-atmos"}},
            "Outputs": [{"ContainerSettings": {"Container": "MP4",
                "Mp4Settings": {"MoovPlacement": "PROGRESSIVE_DOWNLOAD"}},
                "VideoDescription": {"Width": 320, "Height": 180,
                    "CodecSettings": {"Codec": "H_264", "H264Settings": {
                        "RateControlMode": "CBR", "Bitrate": 100000,
                        "QualityTuningLevel": "SINGLE_PASS", "FramerateControl": "SPECIFIED",
                        "FramerateNumerator": 24, "FramerateDenominator": 1}}},
                "AudioDescriptions": [{"AudioSourceName": "Immersive", "CodecSettings": {
                    "Codec": "EAC3_ATMOS", "Eac3AtmosSettings": {
                        "Bitrate": 768000, "SampleRate": 48000,
                        "CodingMode": "CODING_MODE_7_1_4", "BitstreamMode": "COMPLETE_MAIN",
                        "DialogueIntelligence": "DISABLED", "MeteringMode": "ITU_BS_1770_4",
                        "DynamicRangeControl": "SPECIFIED",
                        "DynamicRangeCompressionLine": "NONE",
                        "DynamicRangeCompressionRf": "NONE"}}}]}]}]}
    token = digest(json.dumps(settings, sort_keys=True).encode())
    return {"Role": "arn:aws:iam::" + account + ":role/balag-atmos-mediaconvert-" + REGION,
            "Queue": "arn:aws:mediaconvert:" + REGION + ":" + account + ":queues/balag-atmos-pilot",
            "ClientRequestToken": token, "UserMetadata": {"balag_intent": token},
            "Settings": settings, "StatusUpdateInterval": "SECONDS_60"}, bucket


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "submit", "recover", "cleanup"))
    action = parser.parse_args().action
    WORK.mkdir(parents=True, exist_ok=True)
    if action == "prepare":
        prepare()
        print("Owned source remapped byte-exact to documented CBI16 order")
        return
    account = identity()
    job, bucket = request(account)
    if action == "submit":
        # Recheck all frozen source bytes before reserving/submitting.
        prepare()
        save(WORK / "request.json", job)
        validate_job(job)
        # Refuse to overlap an unknown or active job in this dedicated queue.
        for status in ("SUBMITTED", "PROGRESSING"):
            prior = aws(["mediaconvert", "list-jobs", "--queue", job["Queue"],
                         "--status", status], "prior-" + status + ".json")
            if prior.get("Jobs"):
                raise ValueError("Queue has an active job; recover before another submission")
        reserve(LEDGER, job["ClientRequestToken"])
        for name in ("cbi16.wav", "black.mp4"):
            aws(["s3api", "put-object", "--bucket", bucket, "--key", "input/pilot-v1/" + name,
                 "--body", str(WORK / name)], "upload-" + name + ".json")
        result = aws(["mediaconvert", "create-job", "--cli-input-json",
                      "file://" + str(WORK / "request.json")], "create-job.json")
        save(WORK / "job.json", result["Job"])
        print("Submitted exactly one pilot job:", result["Job"]["Id"])
    elif action == "recover":
        saved = json.loads((WORK / "job.json").read_text()) if (WORK / "job.json").exists() else None
        if not saved or saved.get("UserMetadata", {}).get("balag_intent") != job["ClientRequestToken"]:
            listed = aws(["mediaconvert", "list-jobs", "--queue", job["Queue"]], "recover-list.json")
            matches = [j for j in listed.get("Jobs", [])
                       if j.get("UserMetadata", {}).get("balag_intent") == job["ClientRequestToken"]]
            if len(matches) != 1:
                raise ValueError("No unique recoverable job; never automatically resubmit")
            save(WORK / "job.json", matches[0])
        saved = json.loads((WORK / "job.json").read_text())
        current = aws(["mediaconvert", "get-job", "--id", saved["Id"]], "get-job.json")["Job"]
        with LEDGER.with_suffix(".lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ledger = json.loads(LEDGER.read_text())
            row = ledger["reservations"][job["ClientRequestToken"]]
            row.update(state=current["Status"], job_id=current["Id"])
            save(LEDGER, ledger)
        print("Pilot job", current["Id"], current["Status"])
        if current["Status"] == "COMPLETE":
            if (WORK / "decoded-audit.json").exists() and (WORK / "owned-atmos.mp4").exists():
                audit = json.loads((WORK / "decoded-audit.json").read_text())
                if audit.get("pass") and audit.get("sha256") == digest((WORK / "owned-atmos.mp4").read_bytes()):
                    print("Verified local delivery retained; no download needed")
                    return
            aws(["s3api", "get-object", "--bucket", bucket, "--key", "output/pilot-v1/owned-atmos.mp4",
                 str(WORK / "owned-atmos.mp4")], "download.json")
            print("Downloaded official encoder output; device acceptance still pending")
        elif current["Status"] == "ERROR":
            print("Encoder error:", current.get("ErrorCode"), current.get("ErrorMessage"))
    elif action == "cleanup":
        if not (WORK / "decoded-audit.json").exists():
            raise ValueError("Require recovered output audit before deleting scratch inputs")
        audit = json.loads((WORK / "decoded-audit.json").read_text())
        if not audit.get("pass") or audit.get("sha256") != digest((WORK / "owned-atmos.mp4").read_bytes()):
            raise ValueError("Recovered output no longer matches its passing audit")
        for key in ("input/pilot-v1/cbi16.wav", "input/pilot-v1/black.mp4",
                    "output/pilot-v1/owned-atmos.mp4"):
            aws(["s3api", "delete-object", "--bucket", bucket, "--key", key],
                "delete-" + Path(key).name + ".json")
        print("Recovered pilot scratch objects deleted")


if __name__ == "__main__":
    main()
