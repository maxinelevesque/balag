"""Decoded loudness/true-peak metering of coded media with pinned ffmpeg settings.

Shared by delivery exports and audits; reads media only, never encodes Atmos.
"""
import json
import math
import re
import subprocess


def run(args):
    return subprocess.run(["nice", "-n", "10", "ffmpeg", "-hide_banner", "-nostdin",
                           "-threads", "1", "-filter_threads", "1", *map(str, args)],
                          capture_output=True, check=True, timeout=180)


def meter(path, *, audio_filter="anull", atmos=False, target_level=0):
    options = ["-drc_scale", "0", "-target_level", str(target_level)] if atmos else []
    result = run([*options,"-i",path,"-map","0:a:0","-vn","-af",
                  audio_filter+",loudnorm=I=-23:TP=-1.2:LRA=20:print_format=json", "-f","null","-"])
    value = json.loads(re.findall(r'\{[^{}]+\}', result.stderr.decode())[-1])
    output = {"lufs":float(value["input_i"]), "dbtp":float(value["input_tp"])}
    if not all(math.isfinite(v) for v in output.values()):
        raise ValueError("Unmeterable audio")
    return output
