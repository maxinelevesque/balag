import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

from balag.errors import BalagError
from balag.score_import import read_score


def score(body, *, extra="", part_id="P1", declaration="", title="Study"):
    return (f'<?xml version="1.0" encoding="UTF-8"?>{extra}'
            '<score-partwise version="4.0">'
            f'<work><work-title>{title}</work-title></work>'
            '<identification><creator type="composer">Test Composer</creator>'
            '<creator type="lyricist">Another Creator</creator></identification>'
            '<part-list>'
            f'<score-part id="{part_id}"><part-name>Violin</part-name>{declaration}</score-part>'
            '</part-list>'
            f'<part id="{part_id}">{body}</part></score-partwise>').encode()


def attrs(divisions=2, *, beats=4, beat_type=4, fifths=0, mode="major", extra=""):
    return (f'<attributes><divisions>{divisions}</divisions>'
            f'<key><fifths>{fifths}</fifths><mode>{mode}</mode></key>'
            f'<time><beats>{beats}</beats><beat-type>{beat_type}</beat-type></time>'
            f'{extra}</attributes>')


def note(duration=2, *, step="C", alter="", octave=4, voice="1", staff="1", extra="", pitch=True):
    pitch_xml = (f'<pitch><step>{step}</step>{"<alter>" + str(alter) + "</alter>" if alter != "" else ""}'
                 f'<octave>{octave}</octave></pitch>') if pitch else '<rest/>'
    duration_xml = f'<duration>{duration}</duration>' if duration is not None else ''
    return (f'<note>{extra}{pitch_xml}{duration_xml}'
            f'<voice>{voice}</voice><staff>{staff}</staff></note>')


def mxl(xml, *, rootfile="scores/main.musicxml", extras=(), container=None):
    data = io.BytesIO()
    if container is None:
        container = ('<?xml version="1.0"?>'
                     '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                     f'<rootfiles><rootfile full-path="{rootfile}" '
                     'media-type="application/vnd.recordare.musicxml+xml"/></rootfiles>'
                     '</container>').encode()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("META-INF/container.xml", container)
        archive.writestr(rootfile, xml)
        for name, payload in extras:
            archive.writestr(name, payload)
    return data.getvalue()


class ScoreImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def read(self, data, *, suffix=".musicxml", source_id="fixture"):
        path = self.root / ("score" + suffix)
        path.write_bytes(data)
        return read_score(path, source_id=source_id)

    def test_exact_fractions_divisions_change_and_metadata(self):
        xml = score('<measure number="a">' + attrs(6, beats=1, beat_type=4)
                    + note(2) + '<attributes><divisions>8</divisions></attributes>'
                    + note(4, step="D") + '</measure>'
                    + '<measure number="b">' + note(8, step="E") + '</measure>')
        value = self.read(xml)
        self.assertEqual(value["schema_version"], 1)
        self.assertEqual(value["format"], "score-study-v1")
        self.assertEqual(value["score_id"], "fixture")
        self.assertEqual(value["title"], "Study")
        self.assertEqual(value["composers"], ["Test Composer"])
        self.assertEqual(value["source_sha256"], hashlib.sha256(xml).hexdigest())
        self.assertEqual(value["notation_sha256"], hashlib.sha256(xml).hexdigest())
        self.assertEqual(value["reading_order"], "notated; repeats unexpanded")
        part = value["parts"][0]
        self.assertEqual([event["duration_q"] for event in part["events"]], ["1/3", "1/2", "1"])
        self.assertEqual([event["onset_q"] for event in part["events"]], ["0", "1/3", "0"])
        self.assertEqual([event["t_q"] for event in part["events"]], ["0", "1/3", "1"])
        self.assertEqual(part["measures"][0]["actual_duration_q"], "5/6")
        self.assertEqual(part["measures"][0]["advance_q"], "1")
        self.assertEqual(part["measures"][0]["contexts"][1], {"onset_q": "1/3", "divisions": 8})
        self.assertTrue(any("underfull" in warning for warning in value["warnings"]))
        self.assertEqual(part["events"][0]["id"], "fixture/P1/m1/e1")
        self.assertEqual(part["events"][2]["id"], "fixture/P1/m2/e1")
        self.assertEqual(part["events"][2]["measure_number"], "b")
        # The representation has no Fraction objects or floating-point time fields.
        self.assertEqual(json.loads(json.dumps(value)), value)

    def test_backups_forward_voices_chords_and_global_clock(self):
        body = ('<measure number="1">' + attrs(2) + note(4)
                + note(4, step="E", extra="<chord/>")
                + note(4, step="G") + '<backup><duration>8</duration></backup>'
                + note(6, step="C", octave=3, voice="2", staff="2")
                + '<forward><duration>2</duration><voice>2</voice></forward></measure>'
                + '<measure number="2">' + note(8) + '</measure>')
        value = self.read(score(body))
        events = value["parts"][0]["events"]
        self.assertEqual([event["onset_q"] for event in events], ["0", "0", "2", "0", "0"])
        self.assertEqual([event["t_q"] for event in events], ["0", "0", "2", "0", "4"])
        self.assertEqual(events[3]["voice"], "2")
        self.assertEqual(events[3]["staff"], "2")
        self.assertTrue(events[1]["chord"])
        self.assertEqual(value["parts"][0]["measures"][0]["actual_duration_q"], "4")

    def test_grace_ties_rest_unpitched_slur_and_fermata(self):
        body = ('<measure number="1">' + attrs(2, beats=2)
                + note(None, step="D", extra="<grace/>")
                + note(None, step="F", extra="<grace/><chord/>")
                + note(2, extra='<tie type="start"/><notations><tied type="start"/>'
                       '<slur type="start" number="2"/><fermata/></notations>')
                + note(2, extra='<tie type="stop"/><notations><tied type="stop"/></notations>')
                + '</measure><measure number="2">' + note(2, pitch=False)
                + '<note><unpitched><display-step>C</display-step><display-octave>5</display-octave>'
                '</unpitched><duration>2</duration></note></measure>')
        value = self.read(score(body))
        events = value["parts"][0]["events"]
        self.assertEqual([event["duration_q"] for event in events[:4]], ["0", "0", "1", "1"])
        self.assertEqual([event["onset_q"] for event in events[:4]], ["0", "0", "0", "1"])
        self.assertEqual([event["attack"] for event in events], [False, False, True, False, False, True])
        self.assertEqual(events[2]["ties"], ["start"])
        self.assertEqual(events[3]["ties"], ["stop"])
        self.assertEqual(events[2]["slurs"], [{"type": "start", "number": "2"}])
        self.assertTrue(events[2]["fermata"])
        self.assertEqual(events[4]["kind"], "rest")
        self.assertIsNone(events[4]["pitch"])
        self.assertEqual(events[5]["kind"], "unpitched")
        self.assertIsNone(events[5]["pitch"])
        self.assertEqual(events[5]["voice"], "1")
        self.assertEqual(events[5]["staff"], "1")

    def test_pickup_keys_meters_repeats_and_unchanged_written_pitch(self):
        transpose = '<transpose><diatonic>-1</diatonic><chromatic>-2.0</chromatic></transpose>'
        body = ('<measure number="0" implicit="yes">' + attrs(2, beats=3, beat_type=8,
                                                                  fifths=-2, mode="minor", extra=transpose)
                + '<barline location="left"><repeat direction="forward"/></barline>'
                + note(1, step="B", alter="-1.0") + '</measure>'
                + '<measure number="1">' + note(3, step="F", alter="2")
                + '<barline><ending number="1" type="stop"/><repeat direction="backward" times="2"/>'
                '</barline></measure>'
                + '<measure number="2">' + attrs(4, beats=2, fifths=1) + note(8) + '</measure>')
        part = self.read(score(body))["parts"][0]
        self.assertEqual(part["pitch_basis"], "written")
        self.assertEqual(part["transpose"], -2)
        self.assertEqual(part["events"][0]["pitch"], {"step": "B", "alter": -1, "octave": 4, "midi": 70})
        self.assertEqual(part["events"][1]["pitch"], {"step": "F", "alter": 2, "octave": 4, "midi": 67})
        measures = part["measures"]
        self.assertEqual([m["start_q"] for m in measures], ["0", "1/2", "2"])
        self.assertEqual(measures[0]["advance_q"], "1/2")
        self.assertEqual(measures[0]["key"], {"fifths": -2, "mode": "minor"})
        self.assertEqual(measures[1]["key"], measures[0]["key"])
        self.assertEqual(measures[1]["meter"], {"beats": 3, "beat_type": 8})
        self.assertEqual(measures[2]["meter"], {"beats": 2, "beat_type": 4})
        self.assertEqual(measures[0]["repeat_markers"], [{"kind": "repeat", "direction": "forward", "location": "left"}])
        self.assertEqual(measures[1]["repeat_markers"][0], {"kind": "repeat", "direction": "backward", "location": "right", "times": 2})

    def test_midmeasure_context_preserved_and_overfull_warned(self):
        body = ('<measure number="1">' + attrs(2, beats=1) + note(2)
                + '<attributes><key><fifths>3</fifths></key>'
                '<time><beats>2</beats><beat-type>4</beat-type></time>'
                '<transpose><chromatic>12</chromatic></transpose></attributes>'
                + note(2) + '</measure><measure number="2">' + note(4) + '</measure>')
        value = self.read(score(body))
        part = value["parts"][0]
        measure = part["measures"][0]
        self.assertEqual(measure["meter"], {"beats": 1, "beat_type": 4})
        self.assertEqual(measure["key"], {"fifths": 0, "mode": "major"})
        self.assertEqual(measure["contexts"][1], {
            "onset_q": "1", "key": {"fifths": 3, "mode": None},
            "meter": {"beats": 2, "beat_type": 4}, "transpose": 12,
            "transpose_details": {"chromatic": 12, "octave_change": 0, "diatonic": None},
        })
        self.assertEqual(part["transpose"], 0)
        self.assertEqual(part["measures"][1]["meter"], {"beats": 2, "beat_type": 4})
        self.assertEqual(part["measures"][1]["key"], {"fifths": 3, "mode": None})
        self.assertTrue(any("overfull" in warning for warning in value["warnings"]))
        self.assertTrue(any("within the measure" in warning for warning in value["warnings"]))
        self.assertTrue(any("changes transposition" in warning for warning in value["warnings"]))

    def test_mxl_uses_declared_rootfile_and_hashes_original_bytes(self):
        xml = score('<measure number="1">' + attrs(2) + note(8) + '</measure>')
        packed = mxl(xml, extras=[("unselected.xml", b"not the score"), ("images/cover.bin", b"image")])
        first = self.read(packed, suffix=".mxl")
        second = self.read(packed, suffix=".mxl")
        self.assertEqual(first, second)
        self.assertEqual(first["source_sha256"], hashlib.sha256(packed).hexdigest())
        self.assertEqual(first["notation_sha256"], hashlib.sha256(xml).hexdigest())
        self.assertNotIn(str(self.root), json.dumps(first))
        self.assertEqual(first["parts"], self.read(xml)["parts"])

    def test_external_doctype_and_builtin_entities_do_not_fetch(self):
        doctype = ('<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
                   '"https://invalid.example/partwise.dtd">')
        value = self.read(score('<measure number="1">' + attrs(2) + note(8) + '</measure>',
                                extra=doctype, title="A &amp; B"))
        self.assertEqual(value["title"], "A & B")

    def test_entities_internal_subsets_and_undefined_references_refused(self):
        body = '<measure number="1">' + attrs(2) + note(8) + '</measure>'
        for extra, title in [
            ('<!DOCTYPE score-partwise [<!ENTITY x "expanded">]>', "&x;"),
            ('<!DOCTYPE score-partwise [<!ENTITY x SYSTEM "file:///private/secret">]>', "&x;"),
            ('<!DOCTYPE score-partwise [<!ATTLIST part id CDATA #IMPLIED>]>', "Study"),
            ('<!DOCTYPE score-partwise SYSTEM "https://invalid.example/test.dtd">', "&external;"),
            ("", "&undefined;"),
        ]:
            with self.subTest(extra=extra), self.assertRaises(BalagError):
                self.read(score(body, extra=extra, title=title))

    def test_invalid_timing_and_malformed_fields_fail_safely(self):
        cases = [
            '<measure number="1">' + attrs(2) + '<backup><duration>1</duration></backup></measure>',
            '<measure number="1">' + attrs(0) + note(2) + '</measure>',
            '<measure number="1">' + attrs(2) + note(-1) + '</measure>',
            '<measure number="1">' + note(2) + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, extra="<chord/>") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2) + '<backup><duration>2</duration></backup>'
            + note(2, extra="<chord/>") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2) + note(2, voice="2", extra="<chord/>") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, pitch=False) + note(2, extra="<chord/>") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, extra="<grace/>") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, step="H") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, octave=20) + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, alter="0.5") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, alter="-0.5") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, alter="3") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, extra='<tie type="bogus"/>') + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, voice="") + '</measure>',
            '<measure number="1">' + attrs(2) + note(2, staff="not-a-staff") + '</measure>',
        ]
        for body in cases:
            with self.subTest(body=body), self.assertRaises(BalagError) as failure:
                self.read(score(body))
            self.assertNotIn(str(self.root), str(failure.exception))

    def test_corrupt_roots_and_non_scalar_notation_are_explicitly_unsupported(self):
        for data in [b"not xml", b"<score-timewise/>", b"<something/>", b"<score-partwise/>",
                     b'<?xml version="1.0" encoding="nonexistent"?><score-partwise/>']:
            with self.subTest(data=data), self.assertRaises(BalagError):
                self.read(data)
        for attributes in [
            '<attributes><divisions>2</divisions><time><beats>3+2</beats><beat-type>8</beat-type></time></attributes>',
            '<attributes><key><key-step>C</key-step><key-alter>0.5</key-alter></key></attributes>',
            '<attributes><key number="2"><fifths>1</fifths></key></attributes>',
            '<attributes><transpose number="2"><chromatic>2</chromatic></transpose></attributes>',
            '<attributes><transpose><chromatic>0.5</chromatic></transpose></attributes>',
            '<attributes><transpose><chromatic>0</chromatic><double/></transpose></attributes>',
        ]:
            with self.subTest(attributes=attributes), self.assertRaises(BalagError):
                self.read(score('<measure number="1">' + attributes + '</measure>'))

    def test_mxl_unsafe_members_and_duplicate_or_link_entries_refused(self):
        xml = score('<measure number="1">' + attrs(2) + note(8) + '</measure>')
        for name in ("../escape.xml", "/absolute.xml", "C:/escape.xml", "x\\evil.xml", "x//y", "x/./y"):
            with self.subTest(name=name), self.assertRaises(BalagError):
                self.read(mxl(xml, extras=[(name, b"bad")]), suffix=".mxl")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            duplicate = mxl(xml, extras=[("scores/main.musicxml", xml)])
        with self.assertRaises(BalagError):
            self.read(duplicate, suffix=".mxl")
        link = zipfile.ZipInfo("linked.xml")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(BalagError):
            self.read(mxl(xml, extras=[(link, b"elsewhere")]), suffix=".mxl")
        with self.assertRaises(BalagError):
            self.read(b"PK broken", suffix=".mxl")
        with self.assertRaises(BalagError):
            self.read(mxl(xml, rootfile="../escape.xml"), suffix=".mxl")

    def test_mxl_missing_rootfile_and_corrupt_member_refused(self):
        xml = score('<measure number="1">' + attrs(2) + note(8) + '</measure>')
        for container in [
            b'<container><rootfiles><rootfile full-path="missing.xml"/></rootfiles></container>',
            b'<container><rootfiles><rootfile full-path="scores/main.musicxml" media-type="image/png"/></rootfiles></container>',
            b'<wrong-root/>',
        ]:
            with self.subTest(container=container), self.assertRaises(BalagError):
                self.read(mxl(xml, container=container), suffix=".mxl")
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="score.xml"/></rootfiles></container>')
            archive.writestr("score.xml", xml)
            archive.writestr("unused.bin", b"UNUSED_MEMBER_BYTES")
        corrupt = data.getvalue().replace(b"UNUSED_MEMBER_BYTES", b"CORRUPT_MEMBER_____")
        with self.assertRaises(BalagError):
            self.read(corrupt, suffix=".mxl")
        # Invalid deflate streams raise zlib.error rather than BadZipFile.
        packed = mxl(xml, extras=[("unused.bin", b"invalid deflate target")])
        with zipfile.ZipFile(io.BytesIO(packed)) as archive:
            info = archive.getinfo("unused.bin")
            offset = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
        corrupt = packed[:offset] + b"\xff\xff" + packed[offset + 2:]
        with self.assertRaises(BalagError):
            self.read(corrupt, suffix=".mxl")

    def test_all_resource_bounds_and_regular_file_policy(self):
        xml = score('<measure number="1">' + attrs(2) + note(8) + '</measure>')
        for name, limit in [("MAX_SOURCE_BYTES", 10), ("MAX_XML_BYTES", 10),
                            ("MAX_XML_NODES", 5), ("MAX_XML_DEPTH", 2), ("MAX_EVENTS", 0)]:
            with self.subTest(bound=name), patch("balag.score_import." + name, limit), self.assertRaises(BalagError):
                self.read(xml)
        packed = mxl(xml)
        for name, limit in [("MAX_ZIP_MEMBERS", 1), ("MAX_EXPANDED_BYTES", 10)]:
            with self.subTest(bound=name), patch("balag.score_import." + name, limit), self.assertRaises(BalagError):
                self.read(packed, suffix=".mxl")
        # Many unrelated division denominators must not grow giant rational
        # clocks/serialized integers even within the XML node/event limits.
        coprime_timing = '<measure number="1" implicit="yes">'
        for division in (101, 103, 107, 109, 113, 127):
            coprime_timing += f'<attributes><divisions>{division}</divisions></attributes>' + note(1)
        coprime_timing += '</measure>'
        with patch("balag.score_import.MAX_TIME_BITS", 32), self.assertRaises(BalagError):
            self.read(score(coprime_timing))
        target = self.root / "actual.xml"
        target.write_bytes(xml)
        link = self.root / "link.xml"
        link.symlink_to(target)
        with self.assertRaises(BalagError):
            read_score(link, source_id="fixture")
        for identifier in ("", "../secret", "/absolute", "has space", "x" * 129, None):
            with self.subTest(identifier=identifier), self.assertRaises(BalagError):
                read_score(target, source_id=identifier)

    def test_different_part_spans_warn_and_order_follows_part_list(self):
        xml = ('<score-partwise><part-list><score-part id="P1"><part-name>Violin</part-name></score-part>'
               '<score-part id="P2"><part-name>Viola</part-name></score-part></part-list>'
               '<part id="P2"><measure number="1" implicit="yes">' + attrs(2) + note(2)
               + '</measure></part><part id="P1"><measure number="1">' + attrs(2) + note(8)
               + '</measure></part></score-partwise>').encode()
        value = self.read(xml)
        self.assertEqual([part["id"] for part in value["parts"]], ["P1", "P2"])
        self.assertTrue(any("Part measure spans differ" in warning for warning in value["warnings"]))

    def test_import_is_stdlib_only_in_fresh_process(self):
        # Import checks matter here: score study must work on the small VM without
        # importing numerical/audio stacks as a side effect.
        code = ("import sys; import balag.score_import; "
                "assert not any(x in sys.modules for x in "
                "('numpy', 'scipy', 'librosa', 'music21', 'matplotlib', 'supriya'))")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
