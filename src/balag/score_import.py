"""Bounded, stdlib-only extraction of written MusicXML pitch and notated time.

This is a notation study reader, not a playback engine or harmonic analyst.
Times are exact quarter-note fractions. Repeats and ties remain structural.
"""

from fractions import Fraction
import hashlib
import io
from pathlib import Path
import re
import stat
import zipfile
import zlib
from xml.parsers import expat
from xml.etree import ElementTree as ET

from .bounded_io import read_regular
from .errors import BalagError


MAX_SOURCE_BYTES = 4 * 1024 * 1024
MAX_XML_BYTES = 8 * 1024 * 1024
MAX_ZIP_MEMBERS = 64
MAX_EXPANDED_BYTES = 16 * 1024 * 1024
MAX_XML_NODES = 100_000
MAX_XML_DEPTH = 64
MAX_EVENTS = 50_000
MAX_WARNINGS = 1024
MAX_TIME_BITS = 256
_IDENTIFIER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}\Z")
_INTEGER = re.compile(r"[+-]?[0-9]{1,12}\Z")
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\Z")
_PITCH_CLASS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _children(element, name):
    return [child for child in element if _tag(child) == name]


def _one(element, name, *, required=False):
    children = _children(element, name)
    if len(children) > 1 or (required and not children):
        raise BalagError(f"MusicXML needs exactly one {name} here; check the score notation.")
    return children[0] if children else None


def _text(element, *, maximum=1024):
    value = "" if element is None else " ".join("".join(element.itertext()).split())
    if len(value) > maximum:
        raise BalagError("MusicXML contains an oversized text field; use a smaller score export.")
    return value


def _integer(text, label, *, minimum=None, maximum=None):
    value = text.strip() if isinstance(text, str) else ""
    if not _INTEGER.fullmatch(value):
        raise BalagError(f"MusicXML {label} must be an integer in this notation reader.")
    number = int(value)
    if ((minimum is not None and number < minimum)
            or (maximum is not None and number > maximum)):
        raise BalagError(f"MusicXML {label} is outside this notation reader's supported bounds.")
    return number


def _int_child(element, name, *, required=False, default=None, minimum=None, maximum=None):
    child = _one(element, name, required=required)
    if child is None:
        return default
    return _integer(child.text, name, minimum=minimum, maximum=maximum)


def _rational(value):
    _bounded_time(value)
    return str(value)


def _bounded_time(value):
    if value.numerator.bit_length() > MAX_TIME_BITS or value.denominator.bit_length() > MAX_TIME_BITS:
        raise BalagError("MusicXML timing fractions exceed the bounded precision limit; export consistent divisions.")
    return value


def _integral_decimal(text, label):
    value = (text or "").strip()
    if len(value) > 32 or not _DECIMAL.fullmatch(value):
        raise BalagError(f"MusicXML {label} must be a supported integer decimal.")
    whole, _, fraction = value.partition(".")
    if any(digit != "0" for digit in fraction):
        raise BalagError(f"Microtonal MusicXML {label} is unsupported; it will not be rounded.")
    return int(whole) if whole not in ("", "+", "-") else 0


class _Warnings:
    def __init__(self):
        self.items = []
        self.seen = set()

    def add(self, message):
        if message in self.seen:
            return
        if len(self.items) < MAX_WARNINGS:
            self.items.append(message)
            self.seen.add(message)
        elif len(self.items) == MAX_WARNINGS:
            self.items.append("Additional notation warnings were suppressed by the bounded reader.")


def _parse_xml(data):
    """Build a bounded tree; Expat never resolves external DTDs or entities."""
    if not data or len(data) > MAX_XML_BYTES:
        raise BalagError("MusicXML must be nonempty and at most 8 MiB after decoding its archive.")
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    depth = 0
    nodes = 0

    def start(name, attributes):
        nonlocal depth, nodes
        depth += 1
        nodes += 1
        if depth > MAX_XML_DEPTH or nodes > MAX_XML_NODES:
            raise BalagError("MusicXML exceeds the bounded node/depth limits; export a smaller excerpt.")
        builder.start(name, attributes)

    def end(name):
        nonlocal depth
        builder.end(name)
        depth -= 1

    def doctype(_name, _system, _public, internal_subset):
        if internal_subset:
            raise BalagError("MusicXML internal DTD subsets/entities are refused; export plain MusicXML.")

    def entity(*_args):
        raise BalagError("MusicXML entity declarations/references are refused; export plain MusicXML.")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = doctype
    parser.EntityDeclHandler = entity
    parser.SkippedEntityHandler = entity
    parser.ExternalEntityRefHandler = entity
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        for offset in range(0, len(data), 64 * 1024):
            parser.Parse(data[offset:offset + 64 * 1024], False)
        parser.Parse(b"", True)
        return builder.close()
    except (expat.ExpatError, ValueError, LookupError, RecursionError):
        raise BalagError("Malformed MusicXML; export a valid score-partwise XML or MXL file.") from None


def _zip_path(name, *, directory=False):
    if (not isinstance(name, str) or not name or len(name) > 1024
            or "\x00" in name or "\\" in name or name.startswith("/")
            or re.match(r"^[A-Za-z]:", name)):
        raise BalagError("MXL contains an unsafe archive path; export a fresh MusicXML file.")
    path = name[:-1] if directory and name.endswith("/") else name
    if any(component in ("", ".", "..") for component in path.split("/")):
        raise BalagError("MXL contains an unsafe archive path; export a fresh MusicXML file.")
    return name


def _read_member(archive, info, remaining):
    if info.file_size > remaining:
        raise BalagError("MXL exceeds the bounded expanded-size limits; export a smaller excerpt.")
    chunks = []
    size = 0
    with archive.open(info) as member:
        while True:
            chunk = member.read(min(64 * 1024, remaining - size + 1))
            if not chunk:
                break
            size += len(chunk)
            if size > remaining or size > info.file_size:
                raise BalagError("MXL exceeds its declared or bounded expanded size.")
            chunks.append(chunk)
    if size != info.file_size:
        raise BalagError("MXL has an inconsistent member size; export a fresh MusicXML file.")
    return b"".join(chunks)


def _decode_source(raw, *, is_mxl, warnings):
    if not is_mxl:
        return raw
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            if not infos or len(infos) > MAX_ZIP_MEMBERS:
                raise BalagError("MXL must contain between 1 and 64 bounded archive members.")
            names = {}
            total = 0
            for info in infos:
                _zip_path(info.filename, directory=info.is_dir())
                if info.orig_filename != info.filename or info.filename in names:
                    raise BalagError("MXL contains duplicate or truncated member names; export it again.")
                file_type = stat.S_IFMT(info.external_attr >> 16)
                accepted_type = stat.S_IFDIR if info.is_dir() else stat.S_IFREG
                if file_type not in (0, accepted_type):
                    raise BalagError("MXL links and special-file entries are refused; use regular score files.")
                if info.flag_bits & 1:
                    raise BalagError("Encrypted MXL members are unsupported; export an unencrypted score.")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise BalagError("MXL needs stored/deflate compression; export ordinary compressed MusicXML.")
                if info.file_size < 0 or (info.is_dir() and info.file_size):
                    raise BalagError("MXL has an invalid directory/member size; export it again.")
                total += info.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise BalagError("MXL exceeds the 16 MiB total expanded-size limit.")
                names[info.filename] = info
            container_info = names.get("META-INF/container.xml")
            if container_info is None or container_info.is_dir() or container_info.file_size > 256 * 1024:
                raise BalagError("MXL needs a bounded META-INF/container.xml rootfile declaration.")
            container = _parse_xml(_read_member(archive, container_info, 256 * 1024))
            if _tag(container) != "container":
                raise BalagError("MXL container.xml must have a container root.")
            rootfiles = _one(container, "rootfiles", required=True)
            candidates = [item for item in _children(rootfiles, "rootfile")
                          if item.get("media-type") in (None, "application/vnd.recordare.musicxml+xml")]
            if not candidates:
                raise BalagError("MXL container.xml does not declare a MusicXML rootfile.")
            selected = _zip_path(candidates[0].get("full-path"))
            selected_info = names.get(selected)
            if selected_info is None or selected_info.is_dir() or selected == "META-INF/container.xml":
                raise BalagError("MXL rootfile is missing or invalid; export the score again.")
            if selected_info.file_size > MAX_XML_BYTES:
                raise BalagError("MXL score XML exceeds the 8 MiB decoded-size limit.")
            if len(candidates) > 1:
                warnings.add("MXL declares multiple MusicXML rootfiles; the first declared score was selected.")
            # Verify all regular members, including CRC and actual expansion bounds.
            # Only the selected score survives beyond this loop; nothing is extracted.
            expanded = 0
            result = None
            for info in infos:
                data = _read_member(archive, info, MAX_EXPANDED_BYTES - expanded)
                expanded += len(data)
                if info.filename == selected:
                    result = data
            return result
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, RuntimeError,
            NotImplementedError, ValueError, zlib.error):
        raise BalagError("Malformed or unsupported MXL archive; export a fresh MusicXML file.") from None


def _meter(element):
    if _one(element, "senza-misura") is not None:
        if _children(element, "beats") or _children(element, "beat-type"):
            raise BalagError("MusicXML combines measured and unmeasured time ambiguously.")
        return None
    beats = _int_child(element, "beats", required=True, minimum=1, maximum=128)
    beat_type = _int_child(element, "beat-type", required=True, minimum=1, maximum=1024)
    return {"beats": beats, "beat_type": beat_type}


def _key(element):
    if any(_tag(child) in ("key-step", "key-alter", "key-accidental") for child in element):
        raise BalagError("Nontraditional MusicXML key signatures are unsupported; preserve a conventional export.")
    fifths = _int_child(element, "fifths", required=True, minimum=-14, maximum=14)
    mode = _text(_one(element, "mode"), maximum=64) or None
    return {"fifths": fifths, "mode": mode}


def _transpose(element):
    chromatic = _integral_decimal(_one(element, "chromatic", required=True).text, "transposition")
    if not -96 <= chromatic <= 96:
        raise BalagError("MusicXML transposition is outside this notation reader's supported bounds.")
    octave = _int_child(element, "octave-change", default=0, minimum=-8, maximum=8)
    diatonic = _int_child(element, "diatonic", minimum=-56, maximum=56)
    if _one(element, "double") is not None:
        raise BalagError("MusicXML octave-doubling transposition is unsupported; export explicit separate voices.")
    return chromatic + 12 * octave, {
        "chromatic": chromatic, "octave_change": octave, "diatonic": diatonic,
    }


def _pitch(element):
    step = _text(_one(element, "step", required=True), maximum=1)
    if step not in _PITCH_CLASS:
        raise BalagError("MusicXML pitch step must be A through G.")
    alter_element = _one(element, "alter")
    alter = 0
    if alter_element is not None:
        alter = _integral_decimal(alter_element.text, "pitch alteration")
        if not -2 <= alter <= 2:
            raise BalagError("MusicXML pitch alterations beyond double flats/sharps are unsupported.")
    octave = _int_child(element, "octave", required=True, minimum=0, maximum=9)
    return {"step": step, "alter": alter, "octave": octave,
            "midi": 12 * (octave + 1) + _PITCH_CLASS[step] + alter}


def _duration(element, divisions):
    if divisions is None:
        raise BalagError("MusicXML needs positive divisions before timed notes, backups or forwards.")
    value = _int_child(element, "duration", required=True, minimum=1, maximum=1_000_000_000)
    return Fraction(value, divisions)


def _label(element, name, default):
    child = _one(element, name)
    value = _text(child, maximum=64) if child is not None else default
    if not value:
        raise BalagError(f"MusicXML {name} cannot be empty.")
    return value


def _note(element, *, source_id, part_id, measure_index, measure_number, note_index,
          cursor, start, divisions, anchor, warnings):
    voice = _label(element, "voice", "1")
    staff = _label(element, "staff", "1")
    _integer(staff, "staff", minimum=1, maximum=1024)
    grace = _one(element, "grace") is not None
    chord = _one(element, "chord") is not None
    if grace:
        if _one(element, "duration") is not None:
            raise BalagError("Grace-note duration is ambiguous; export grace notes without duration elements.")
        duration = Fraction(0)
        warnings.add("Grace notes have zero notated duration; performed grace timing is not inferred.")
    else:
        duration = _duration(element, divisions)
    kinds = [(name, _one(element, name)) for name in ("pitch", "rest", "unpitched")]
    present = [(name, child) for name, child in kinds if child is not None]
    if len(present) != 1:
        raise BalagError("Each MusicXML note needs exactly one pitch, rest or unpitched element.")
    kind, pitch_element = present[0]
    kind = "note" if kind == "pitch" else kind
    pitch = _pitch(pitch_element) if kind == "note" else None
    if chord:
        if (anchor is None or anchor[1:] != (voice, staff, grace) or kind == "rest"):
            raise BalagError("MusicXML chord needs a preceding note in the same voice/staff and grace state.")
        onset = anchor[0]
    else:
        onset = cursor
    ties = set()
    for tie in _children(element, "tie"):
        value = tie.get("type")
        if value not in ("start", "stop"):
            raise BalagError("MusicXML tie type must be start or stop.")
        ties.add(value)
    slurs = []
    fermata = False
    for notations in _children(element, "notations"):
        for notation in notations:
            name = _tag(notation)
            if name == "tied":
                value = notation.get("type")
                if value in ("start", "stop"):
                    ties.add(value)
                elif value == "continue":
                    ties.update(("start", "stop"))
                else:
                    warnings.add("A visual tied marking with unsupported type was not interpreted as a sounding tie.")
            elif name == "slur":
                slurs.append({"type": notation.get("type"), "number": notation.get("number", "1")})
            elif name == "fermata":
                fermata = True
                warnings.add("Fermatas are retained as notation without extending notated duration.")
            elif name in ("ornaments", "articulations", "technical", "arpeggiate", "glissando", "slide"):
                warnings.add("Ornaments, articulations and playing techniques are not expanded into performed notes.")
    event = {
        "id": f"{source_id}/{part_id}/m{measure_index}/e{note_index}",
        "measure_index": measure_index, "measure_number": measure_number,
        "onset_q": _rational(onset), "t_q": _rational(start + onset),
        "duration_q": _rational(duration), "voice": voice, "staff": staff,
        "kind": kind, "pitch": pitch, "grace": grace, "chord": chord,
        "ties": sorted(ties), "attack": kind != "rest" and not grace and "stop" not in ties,
    }
    if fermata:
        event["fermata"] = True
    if slurs:
        event["slurs"] = slurs
    if _one(element, "cue") is not None:
        event["cue"] = True
        warnings.add("Cue notes are retained as written notation; sounding instrumentation is not inferred.")
    if kind == "unpitched":
        warnings.add("Unpitched notes are retained without an inferred harmonic pitch.")
    new_anchor = (anchor if chord else (onset, voice, staff, grace)) if kind != "rest" else None
    return event, cursor if chord or grace else cursor + duration, onset + duration, new_anchor


def _barline(element):
    result = []
    location = element.get("location", "right")
    for repeat in _children(element, "repeat"):
        direction = repeat.get("direction")
        if direction not in ("forward", "backward"):
            raise BalagError("MusicXML repeat direction must be forward or backward.")
        marker = {"kind": "repeat", "direction": direction, "location": location}
        if repeat.get("times") is not None:
            marker["times"] = _integer(repeat.get("times"), "repeat times", minimum=1, maximum=1000)
        result.append(marker)
    for ending in _children(element, "ending"):
        result.append({"kind": "ending", "number": ending.get("number"),
                       "type": ending.get("type"), "location": location})
    for name in ("segno", "coda"):
        if _children(element, name):
            result.append({"kind": name, "location": location})
    return result


def _part(element, *, part_id, name, source_id, warnings, event_count):
    events = []
    measures = []
    divisions = None
    key = None
    meter = None
    transpose = 0
    initial_transpose = 0
    time = Fraction(0)
    for index, measure in enumerate(_children(element, "measure"), 1):
        number = measure.get("number", str(index))
        if not number or len(number) > 128:
            raise BalagError("MusicXML measure numbers must be nonempty bounded strings.")
        if measure.get("number") is None:
            warnings.add(f"Part {part_id} measure {index} has no printed number; its index is used.")
        implicit_value = measure.get("implicit", "no")
        if implicit_value not in ("yes", "no"):
            raise BalagError("MusicXML measure implicit must be yes or no.")
        implicit = implicit_value == "yes"
        cursor = Fraction(0)
        extent = Fraction(0)
        anchor = None
        note_index = 0
        start_meter = meter
        start_key = key
        contexts = []
        markers = []
        for item in measure:
            tag = _tag(item)
            if tag == "attributes":
                context = {"onset_q": _rational(cursor)}
                if _children(item, "divisions"):
                    divisions = _int_child(item, "divisions", required=True, minimum=1, maximum=1_000_000)
                    context["divisions"] = divisions
                for attr_name, reader in (("key", _key), ("time", _meter)):
                    values = _children(item, attr_name)
                    if len(values) > 1 or (values and values[0].get("number") is not None):
                        raise BalagError("Staff-specific or multiple MusicXML key/time declarations are unsupported.")
                    if values:
                        value = reader(values[0])
                        output_name = "meter" if attr_name == "time" else "key"
                        context[output_name] = value
                        if attr_name == "time":
                            meter = value
                            if cursor == 0:
                                start_meter = meter
                        else:
                            key = value
                            if cursor == 0:
                                start_key = key
                        if cursor != 0:
                            warnings.add(f"Part {part_id} measure {index} changes {output_name} within the measure; contexts preserve it.")
                transposes = _children(item, "transpose")
                if len(transposes) > 1 or (transposes and transposes[0].get("number") is not None):
                    raise BalagError("Staff-specific or multiple MusicXML transpositions are unsupported.")
                if transposes:
                    previous = transpose
                    transpose, details = _transpose(transposes[0])
                    context["transpose"] = transpose
                    context["transpose_details"] = details
                    if index == 1 and cursor == 0 and note_index == 0:
                        initial_transpose = transpose
                    elif transpose != previous:
                        warnings.add(f"Part {part_id} changes transposition; contexts preserve it and part.transpose gives the initial value.")
                if len(context) > 1:
                    contexts.append(context)
            elif tag == "note":
                note_index += 1
                event_count[0] += 1
                if event_count[0] > MAX_EVENTS:
                    raise BalagError("MusicXML exceeds the 50,000-event limit; export a smaller excerpt.")
                event, cursor, end, anchor = _note(
                    item, source_id=source_id, part_id=part_id, measure_index=index,
                    measure_number=number, note_index=note_index, cursor=cursor, start=time,
                    divisions=divisions, anchor=anchor, warnings=warnings,
                )
                extent = max(extent, cursor, end)
                events.append(event)
            elif tag in ("backup", "forward"):
                duration = _duration(item, divisions)
                cursor += duration if tag == "forward" else -duration
                _bounded_time(cursor)
                if cursor < 0:
                    raise BalagError("MusicXML backup moves before the measure start; repair its voice timing.")
                extent = max(extent, cursor)
                anchor = None
            elif tag == "barline":
                markers.extend(_barline(item))
            elif tag in ("direction", "sound", "harmony", "figured-bass"):
                warnings.add("Directions, dynamics, playback instructions and harmonic labels are not interpreted.")
        nominal = (Fraction(start_meter["beats"] * 4, start_meter["beat_type"])
                   if start_meter is not None else None)
        if implicit or nominal is None:
            advance = extent
        else:
            advance = max(extent, nominal)
            if extent < nominal:
                warnings.add(f"Part {part_id} measure {index} is underfull ({extent} versus nominal {nominal} quarters); advance uses the nominal span.")
            elif extent > nominal:
                warnings.add(f"Part {part_id} measure {index} is overfull ({extent} versus nominal {nominal} quarters); advance uses actual notation.")
        if measure.get("non-controlling") == "yes":
            warnings.add(f"Part {part_id} measure {index} is non-controlling; its independent notated clock is retained.")
        result = {
            "index": index, "number": number, "start_q": _rational(time),
            "actual_duration_q": _rational(extent), "advance_q": _rational(advance),
            "meter": start_meter, "key": start_key, "repeat_markers": markers, "implicit": implicit,
        }
        if contexts:
            result["contexts"] = contexts
        if nominal is None:
            warnings.add(f"Part {part_id} measure {index} has no measured meter; advance uses actual notation.")
        measures.append(result)
        time = _bounded_time(time + advance)
    if not measures:
        raise BalagError("MusicXML parts must contain measures; export a nonempty score excerpt.")
    return {"id": part_id, "name": name, "events": events, "measures": measures,
            "pitch_basis": "written", "transpose": initial_transpose}


def read_score(path, *, source_id: str) -> dict:
    """Read one bounded MusicXML/MXL score into portable score-study-v1 data."""
    if not isinstance(source_id, str) or not _IDENTIFIER.fullmatch(source_id):
        raise BalagError("Score source_id needs 1–128 portable identifier characters (letters, digits, _, ., :, -).")
    raw = read_regular(path, MAX_SOURCE_BYTES)
    warnings = _Warnings()
    xml = _decode_source(raw, is_mxl=Path(path).suffix.lower() == ".mxl" or raw.startswith(b"PK"),
                         warnings=warnings)
    root = _parse_xml(xml)
    if _tag(root) == "score-timewise":
        raise BalagError("MusicXML score-timewise is unsupported; export score-partwise MusicXML instead.")
    if _tag(root) != "score-partwise":
        raise BalagError("Expected a MusicXML score-partwise root; export a notation score.")
    part_list = _one(root, "part-list", required=True)
    declarations = _children(part_list, "score-part")
    actual_parts = _children(root, "part")
    if not declarations or len(declarations) > 256:
        raise BalagError("MusicXML needs 1–256 explicitly declared parts.")
    actual = {}
    for element in actual_parts:
        part_id = element.get("id")
        if part_id in actual:
            raise BalagError("MusicXML repeats a part ID; export unique declared part IDs.")
        actual[part_id] = element
    declared = set()
    parts = []
    event_count = [0]
    for declaration in declarations:
        part_id = declaration.get("id")
        if not isinstance(part_id, str) or not _IDENTIFIER.fullmatch(part_id) or part_id in declared:
            raise BalagError("MusicXML part IDs must be unique bounded portable identifiers.")
        declared.add(part_id)
        if part_id not in actual:
            raise BalagError("A declared MusicXML part is missing its measures; export the complete excerpt.")
        name = _text(_one(declaration, "part-name")) or part_id
        parts.append(_part(actual[part_id], part_id=part_id, name=name, source_id=source_id,
                           warnings=warnings, event_count=event_count))
    if set(actual) != declared:
        raise BalagError("MusicXML contains an undeclared part; repair its part-list.")
    spans = [[(m["start_q"], m["advance_q"]) for m in part["measures"]] for part in parts]
    if any(span != spans[0] for span in spans[1:]):
        warnings.add("Part measure spans differ; cross-part vertical alignment must not be assumed.")
    movement = _text(_one(root, "movement-title"))
    work = _one(root, "work")
    work_title = _text(_one(work, "work-title")) if work is not None else ""
    identification = _one(root, "identification")
    composers = []
    if identification is not None:
        for creator in _children(identification, "creator"):
            if creator.get("type") == "composer":
                value = _text(creator)
                if value and value not in composers:
                    composers.append(value)
    return {
        "schema_version": 1, "format": "score-study-v1", "score_id": source_id,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "notation_sha256": hashlib.sha256(xml).hexdigest(),
        "title": movement or work_title, "composers": composers,
        "reading_order": "notated; repeats unexpanded", "parts": parts, "warnings": warnings.items,
    }
