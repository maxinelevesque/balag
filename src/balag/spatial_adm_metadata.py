"""Bounded static ADM metadata candidate; no PCM conversion or Atmos claim.

Implements the declared 7.1-bed/four-height-object adaptation of speaker PCM.
The official Dolby Master ADM Profile v1.1 and EBU Tech3285s6 are the references.
Actual BWF/container, schema and Dolby interoperability qualification are separate.
"""

from copy import deepcopy
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
import hashlib
from pathlib import Path
import struct
from xml.etree import ElementTree as ET

from .errors import BalagError
from .project import digest

NAMESPACE = "urn:ebu:metadata-schema:ebuCore_2016"
PROFILE_PDF_SHA256 = "941fac8269e0fa185c3e968f83e080512e45d862d750b3dcbdf6183b9940f0d0"
MAX_FRAMES = 1440000
MAX_METADATA_BYTES = 128 * 1024

# These are Dolby room-role coordinates, not transformed physical speaker rays.
# Source directions remain in the parent speaker plan; do not overwrite them.
_ROLES = (
    ("L", "RoomCentricLeft", "RC_L", (-1, 1, 0)),
    ("R", "RoomCentricRight", "RC_R", (1, 1, 0)),
    ("C", "RoomCentricCenter", "RC_C", (0, 1, 0)),
    ("LFE", "RoomCentricLFE", "RC_LFE", (-1, 1, -1)),
    ("Ls", "RoomCentricLeftSideSurround", "RC_Lss", (-1, 0, 0)),
    ("Rs", "RoomCentricRightSideSurround", "RC_Rss", (1, 0, 0)),
    ("Lb", "RoomCentricLeftRearSurround", "RC_Lrs", (-1, -1, 0)),
    ("Rb", "RoomCentricRightRearSurround", "RC_Rrs", (1, -1, 0)),
    ("Tfl", "TopFrontLeft", None, (-1, 1, 1)),
    ("Tfr", "TopFrontRight", None, (1, 1, 1)),
    ("Tbl", "TopRearLeft", None, (-1, -1, 1)),
    ("Tbr", "TopRearRight", None, (1, -1, 1)),
)


def identity():
    files = {Path(__file__).name: hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    value = {"contract": "spatial-static-ADM-metadata-v1", "files_sha256": files}
    return {**value, "id": digest(value)}


def timestamp(frames):
    """Nine decimal places keep timing error below 0.000024 samples at48kHz."""
    if type(frames) is not int or not 0 <= frames <= MAX_FRAMES:
        raise BalagError("Static ADM metadata requires0..1440000integer48kHzframes.")
    with localcontext() as context:
        context.prec = 32
        seconds = (Decimal(frames) / 48000).quantize(Decimal("0.000000001"), ROUND_HALF_EVEN)
    # This bounded profile never reaches one minute.
    return "00:00:" + format(seconds, "012.9f")


def routes():
    result = []
    for index, (label, name, speaker_label, position) in enumerate(_ROLES):
        group = 0 if index < 8 else index - 7
        type_label = "0001" if index < 8 else "0003"
        suffix = type_label + format(0x1001 + index, "04x")
        result.append(
            {
                "track_index": index + 1,
                "source_channel_label": label,
                "source_file": label.lower() + ".wav",
                "type_label": type_label,
                "type_definition": "DirectSpeakers" if index < 8 else "Objects",
                "group": group,
                "channel_name": name,
                "speaker_label": speaker_label,
                "room_position": list(position),
                "channel_id": "AC_" + suffix,
                "stream_id": "AS_" + suffix,
                "track_id": "AT_" + suffix + "_01",
                "uid": "ATU_" + format(index + 1, "08x"),
                "pack_id": "AP_" + type_label + format(0x1001 + group, "04x"),
                # The bed occupies AO1001..1008; objects start at the profile's100b.
                "object_id": "AO_" + format(0x1001 if group == 0 else 0x100A + group, "04x"),
                "content_id": "ACO_" + format(0x1001 + group, "04x"),
            }
        )
    return deepcopy(result)


def _sub(parent, tag, text=None, **attributes):
    element = ET.SubElement(parent, tag, attributes)
    if text is not None:
        element.text = str(text)
    return element


def axml(frames):
    if type(frames) is not int or not 1 <= frames <= MAX_FRAMES:
        raise BalagError("Static ADM metadata requires1..1440000integer48kHzframes.")
    rows = routes()
    duration = timestamp(frames)
    zero = timestamp(0)
    root = ET.Element("ebuCoreMain", {"xmlns": NAMESPACE})
    extended = _sub(_sub(_sub(root, "coreMetadata"), "format"), "audioFormatExtended")
    programme = _sub(
        extended,
        "audioProgramme",
        audioProgrammeID="APR_1001",
        # Conventional Dolby programme name also enables MediaInfo's profile checker.
        # The name itself is not evidence of profile or encoder acceptance.
        audioProgrammeName="Atmos_Master",
        start=zero,
        end=duration,
    )
    for group in range(5):
        members = [r for r in rows if r["group"] == group]
        first = members[0]
        name = "balag-7.1-bed" if group == 0 else "balag-" + first["source_channel_label"]
        _sub(programme, "audioContentIDRef", first["content_id"])
        content = _sub(
            extended,
            "audioContent",
            audioContentID=first["content_id"],
            audioContentName=name,
        )
        _sub(content, "dialogue", "2", mixedContentKind="0")
        _sub(content, "audioObjectIDRef", first["object_id"])
        obj = _sub(
            extended,
            "audioObject",
            audioObjectID=first["object_id"],
            audioObjectName=name,
            start="00:00:00.00000",  # Required literal in Dolby profile table2-22.
            duration=duration,
        )
        _sub(obj, "audioPackFormatIDRef", first["pack_id"])
        for row in members:
            _sub(obj, "audioTrackUIDRef", row["uid"])
        pack = _sub(
            extended,
            "audioPackFormat",
            audioPackFormatID=first["pack_id"],
            audioPackFormatName=name,
            typeLabel=first["type_label"],
            typeDefinition=first["type_definition"],
        )
        for row in members:
            _sub(pack, "audioChannelFormatIDRef", row["channel_id"])
    for row in rows:
        channel = _sub(
            extended,
            "audioChannelFormat",
            audioChannelFormatID=row["channel_id"],
            audioChannelFormatName=row["channel_name"],
            typeLabel=row["type_label"],
            typeDefinition=row["type_definition"],
        )
        attributes = {"audioBlockFormatID": "AB_" + row["channel_id"][3:] + "_00000001"}
        if row["type_definition"] == "Objects":
            attributes.update(rtime=zero, duration=duration)
        block = _sub(channel, "audioBlockFormat", **attributes)
        _sub(block, "cartesian", "1")
        if row["speaker_label"] is not None:
            _sub(block, "speakerLabel", row["speaker_label"])
        for coordinate, number in zip(("X", "Y", "Z"), row["room_position"]):
            _sub(block, "position", str(number), coordinate=coordinate)
        if row["type_definition"] == "Objects":
            _sub(block, "jumpPosition", "1", interpolationLength="0.000000")
        stream_name = "PCM_" + row["channel_name"]
        stream = _sub(
            extended,
            "audioStreamFormat",
            audioStreamFormatID=row["stream_id"],
            audioStreamFormatName=stream_name,
            formatLabel="0001",
            formatDefinition="PCM",
        )
        _sub(stream, "audioChannelFormatIDRef", row["channel_id"])
        _sub(stream, "audioPackFormatIDRef", row["pack_id"])
        _sub(stream, "audioTrackFormatIDRef", row["track_id"])
        track = _sub(
            extended,
            "audioTrackFormat",
            audioTrackFormatID=row["track_id"],
            audioTrackFormatName=stream_name,
            formatLabel="0001",
            formatDefinition="PCM",
        )
        _sub(track, "audioStreamFormatIDRef", row["stream_id"])
        uid = _sub(extended, "audioTrackUID", UID=row["uid"], sampleRate="48000", bitDepth="24")
        _sub(uid, "audioTrackFormatIDRef", row["track_id"])
        _sub(uid, "audioPackFormatIDRef", row["pack_id"])
    order = (
        "audioProgramme",
        "audioContent",
        "audioObject",
        "audioPackFormat",
        "audioChannelFormat",
        "audioStreamFormat",
        "audioTrackFormat",
        "audioTrackUID",
    )
    extended[:] = sorted(extended, key=lambda element: order.index(element.tag))
    ET.indent(root, space="  ")
    result = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    if len(result) > MAX_METADATA_BYTES:
        raise BalagError("Static ADM metadata exceeds its128KiBbound.")
    return result


def chna():
    """BS.2088 channel assignment:12 one-based tracks,40byte UID records."""
    result = struct.pack("<HH", 12, 12)
    for row in routes():
        result += struct.pack(
            "<H12s14s11sB",
            row["track_index"],
            row["uid"].encode("ascii"),
            row["track_id"].encode("ascii"),
            row["pack_id"].encode("ascii"),
            0,
        )
    return result


def dbmd():
    """EBUTech3285s6 Audio Info only; no proprietary Atmos encoder extensions.

    Unknown float measurements explicitly use the standard's unavailable exponent
    sentinel, not fabricated zero-dB measurements. No dialogue/true-peak estimate,
    personal information, registered tool identity or wall-clock date is invented.
    This baseline chunk still requires actual Dolby-tool interoperability tests.
    """
    unavailable = struct.pack("<I", 0x7FC00000)
    payload = bytes((0, 34)) + unavailable * 6 + bytes(2 + 4 + 16 + 22)
    assert len(payload) == 70
    checksum = (-(len(payload) + sum(payload))) & 0xFF
    result = struct.pack("<I", 0x01000006) + bytes((8,))
    result += struct.pack("<H", len(payload)) + payload + bytes((checksum, 0))
    # The DBMD specification includes optional even-size padding in its chunk.
    return result + bytes(len(result) % 2)


def metadata(frames):
    """Return bounded metadata payloads only; this is not an ADM BWF export."""
    return {"axml": axml(frames), "chna": chna(), "dbmd": dbmd()}
