"""Declarative recipes compile atomically to ordinary, independently loadable source."""

import copy
from dataclasses import asdict
from fractions import Fraction as F
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from .authoring import (
    read_source,
    make_manifest,
    _dump_toml,
    _plain,
    _text_sources,
    _write_files,
    _publish_new,
    _directory,
)
from .bounded_io import read_json
from .context import validate_annotations
from .errors import BalagError
from .motifs import transform, read_motif, rational, _pitch, _name, _pair
from .music_schema import validate
from .notation import parse, midi
from .project import load, digest

MAX_RECIPE_BYTES = 512 * 1024
MAX_COMPILED_NOTES = 16384


def read_recipe(path):
    return read_json(path, MAX_RECIPE_BYTES)


def notation(notes, beats, expressive):
    """Encode exact one-bar note spans, or fail instead of moving/shortening them."""
    rows = sorted(notes, key=lambda n: (n.onset, n.id))
    if any(a.onset + a.duration > b.onset for a, b in zip(rows, rows[1:])):
        raise BalagError("Independent voices mapped onto one track overlap; use separate tracks.")

    visits = 0

    def divide(start, length, active, depth):
        nonlocal visits
        visits += 1
        if visits > 20000:
            raise BalagError("Exact notation search exceeds20000states; simplify its subdivision.")
        if not active:
            return "~"
        if len(active) == 1 and active[0].onset == start and active[0].duration == length:
            note = active[0]
            pitch = _name(note.pitch)
            if note.touch != 1 and not expressive:
                raise BalagError(
                    "Touch other than1 needs a source-v9+ base; no implicit runtime upgrade."
                )
            if expressive:
                touch = f"{note.touch:.6f}".rstrip("0").rstrip(".")
                if float(touch) != note.touch:
                    raise BalagError(
                        "Touch must be exactly representable with at most six decimals."
                    )
                pitch += "@" + touch
            return pitch
        if depth >= 10:
            return None
        for count in (2, 3):
            width = length / count
            groups = [[] for _ in range(count)]
            for note in active:
                index = int((note.onset - start) // width)
                if (
                    not 0 <= index < count
                    or note.onset + note.duration > start + (index + 1) * width
                ):
                    break
                groups[index].append(note)
            else:
                children = [
                    divide(start + i * width, width, group, depth + 1)
                    for i, group in enumerate(groups)
                ]
                if all(c is not None for c in children):
                    result = "[" + " ".join(children) + "]"
                    if len(result) > 16384:
                        raise BalagError(
                            "Compiled pattern exceeds16384bytes; simplify the subdivision."
                        )
                    return result
        return None

    result = divide(F(0), F(beats), rows, 0)
    if result is None:
        raise BalagError(
            "Exact note gates do not fit bounded binary/ternary mini-notation; no quantization or retriggering was applied."
        )
    actual = [
        (
            h.offset * beats,
            None if h.token == "x" else midi(h.token),
            h.length * beats,
            getattr(h, "touch", 1),
        )
        for h in parse(result)
    ]
    expected = [(n.onset, n.pitch, n.duration, n.touch) for n in rows]
    if actual != expected:
        raise BalagError("Compiled notation changed exact notes/gates/touch; output refused.")
    return result


def _selections(rows, project):
    selected = set()
    ids = {t["id"] for t in project.tracks}
    for row in rows:
        a, b = row["bars"]
        tracks = set(row.get("tracks", ids))
        if not 1 <= a <= b <= project.config["bars"] or tracks - ids:
            raise BalagError(
                "Selection references unknown tracks or bars outside the base project."
            )
        selected.update((t, bar) for t in tracks for bar in range(a, b + 1))
    return selected


def _note_bars(at, duration, beats):
    # Exact half-open span; a note ending on a bar line does not enter that bar.
    first = int(at // beats) + 1
    end = (at + duration) / beats
    last = (end.numerator + end.denominator - 1) // end.denominator
    return range(first, last + 1)


def _proof(project, selection):
    if project.config['schema_version'] >= 15:
        return [asdict(e) for e in project.events() if any(
            (e.track, bar) in selection for bar in _note_bars(F(*e.score_at_q), F(*e.score_gate_q), project.config['beats_per_bar']))]
    return [asdict(e) for e in project.events() if (e.track, e.bar) in selection]


def _retain(regions, track, removed):
    result = []
    for region in regions:
        keep = [
            bar
            for bar in range(region["bars"][0], region["bars"][1] + 1)
            if (track, bar) not in removed
        ]
        for bar in keep:
            if (
                result
                and result[-1]["bars"][1] == bar - 1
                and {k: v for k, v in result[-1].items() if k != "bars"}
                == {k: v for k, v in region.items() if k != "bars"}
            ):
                result[-1]["bars"][1] = bar
            else:
                result.append({**copy.deepcopy(region), "bars": [bar, bar]})
    return result


def build(recipe, base):
    _plain(recipe, allow_none=True)
    validate(recipe, "music")
    base = Path(base)
    original = load(base)
    data = read_source(base)
    data["config"].update(recipe.get("config", {}))
    tracks = {t["id"]: t for t in data["tracks"]}
    exact = data['config']['schema_version'] >= 15
    removed = _selections(recipe.get("replace", []), original)
    protected = _selections(recipe.get("protect", []), original)
    if recipe["mode"] == "patch" and not removed:
        raise BalagError("Patch mode requires explicit replacement bars/tracks.")
    if recipe["mode"] != "patch" and removed:
        raise BalagError("Replacement selections require patch mode.")
    if removed & protected:
        raise BalagError("Replacement overlaps a protected passage.")
    if protected:
        # Original config can contain compiler defaults; compare after staged load too.
        for key, value in recipe.get("config", {}).items():
            if key != "title" and original.config.get(key) != value:
                raise BalagError(
                    "Protected passages require unchanged timing/config; only title may change."
                )
    for t in tracks.values():
        t["regions"] = (
            [] if recipe["mode"] == "replace" else _retain(t.get("regions", []), t["id"], removed)
        )
    if exact:
        for track in tracks.values():
            retained = []
            for note in track.get('notes', []):
                covered = {(track['id'], bar) for bar in _note_bars(rational(note['at_q']), rational(note['duration_q']), original.config['beats_per_bar'])}
                if recipe['mode'] == 'replace':
                    continue
                if covered & removed:
                    if not covered <= removed:
                        raise BalagError('Replacement cuts through an exact note gate; select its complete bar span instead of implicitly trimming it.')
                else:
                    retained.append(note)
            track['notes'] = retained
    occupied = {
        (t["id"], bar)
        for t in tracks.values()
        for r in t["regions"]
        for bar in range(r["bars"][0], r["bars"][1] + 1)
    }
    if exact:
        occupied.update((track['id'], bar) for track in tracks.values() for note in track.get('notes', [])
                        for bar in _note_bars(rational(note['at_q']), rational(note['duration_q']), original.config['beats_per_bar']))
    for motif in recipe["motifs"].values():
        read_motif(motif)
    fields = recipe.get("fields", {})
    for field in fields.values():
        if any(_pitch(p) is None for p in field.values()):
            raise BalagError("Harmonic fields require pitched notes, not x.")
    placed = {}
    rows = {}
    lineage = []
    seen = set()
    placement_reports = []
    from dataclasses import replace

    beats = original.config["beats_per_bar"]
    for placement in recipe["placements"]:
        pid = placement["id"]
        if pid in seen:
            raise BalagError("Placement IDs must be unique.")
        seen.add(pid)
        if placement["motif"] not in recipe["motifs"]:
            raise BalagError("Unknown named motif in placement.")
        result = transform(recipe["motifs"][placement["motif"]], placement.get("operations", []))
        motif = read_motif(result["motif"])
        voices = {n.voice for n in motif.notes}
        if voices != set(placement["voices"]) or set(placement["voices"].values()) - tracks.keys():
            raise BalagError("Placement requires an exact voice-to-existing-track binding.")
        if "field" in placement:
            if placement["field"] not in fields:
                raise BalagError("Unknown named harmonic field.")
            field = fields[placement["field"]]
            if set(field) - voices:
                raise BalagError("Harmonic field references voices not present in this motif.")
            for voice in field:
                if len({n.pitch for n in motif.notes if n.voice == voice}) != 1:
                    raise BalagError(
                        "A field assignment needs a single source pitch per selected voice; use explicit substitution for melodic reharmonization."
                    )
            motif = replace(
                motif,
                notes=tuple(
                    replace(n, pitch=_pitch(field[n.voice])) if n.voice in field else n
                    for n in motif.notes
                ),
            )
        start = rational(placement["at_q"])
        if start < 0 or start + motif.length > data["config"]["bars"] * beats:
            raise BalagError("Placement falls outside project geometry.")
        if len(lineage) + len(motif.notes) > MAX_COMPILED_NOTES:
            raise BalagError("Recipe expands beyond16384notes.")
        for n in motif.notes:
            track = placement["voices"][n.voice]
            absolute = start + n.onset
            bar = int(absolute // beats) + 1
            offset = absolute % beats
            if not exact and offset + n.duration > beats:
                raise BalagError(
                    "A note crosses a bar; this source cannot tie gates across bars. No split/retrigger is implicit."
                )
            if any((track, covered) in occupied for covered in _note_bars(absolute, n.duration, beats)):
                raise BalagError(
                    f"Placement conflicts with retained track:{track}/bar:{bar}; declare replacement explicitly."
                )
            authored_id = pid + ":" + n.id
            lineage.append(
                {
                    "id": authored_id,
                    "placement": pid,
                    "motif": placement["motif"],
                    "origin_note": result["lineage"][n.id],
                    "track": track,
                    "onset_q": _pair(absolute),
                    "duration_q": _pair(n.duration),
                    "pitch": _name(n.pitch),
                    "touch": n.touch,
                }
            )
            rows.setdefault((track, bar), []).append(replace(n, id=authored_id, onset=offset))
            placed[authored_id] = (track, bar, absolute, n)
        placement_reports.append(
            {
                "id": pid,
                "motif": placement["motif"],
                "notes": len(motif.notes),
                "at_q": _pair(start),
                "length_q": _pair(motif.length),
                "operations": placement.get("operations", []),
                "field": placement.get("field"),
            }
        )
    if exact:
        seen_notes = {(t['id'], n['id']) for t in tracks.values() for n in t.get('notes', [])}
        for entry in lineage:
            note_id = 'n_' + hashlib.sha256(entry['id'].encode()).hexdigest()[:24]
            key = (entry['track'], note_id)
            if key in seen_notes:
                raise BalagError('Exact compiled note ID collision; output refused.')
            seen_notes.add(key)
            tracks[entry['track']]['notes'].append({'id': note_id, 'pitch': entry['pitch'],
                'at_q': entry['onset_q'], 'duration_q': entry['duration_q'], 'touch': entry['touch']})
            entry['event_id'] = f"track:{entry['track']}/note:{note_id}"
    else:
        for (track, bar), notes in sorted(rows.items()):
            pattern = notation(notes, beats, data["config"]["schema_version"] >= 9)
            name = "music_" + hashlib.sha256(pattern.encode()).hexdigest()[:24]
            if name in data["patterns"] and data["patterns"][name] != pattern:
                raise BalagError("Compiled pattern hash collision.")
            data["patterns"][name] = pattern
            tracks[track]["regions"].append({"bars": [bar, bar], "pattern": name})
    for track in tracks.values():
        track["regions"].sort(key=lambda r: r["bars"])
    files = {
        "balag.toml": _dump_toml(data["config"]),
        "patterns.toml": _dump_toml(data["patterns"]),
        "arrangement.toml": _dump_toml({"tracks": list(tracks.values())}),
    }
    files.update(
        {
            f"instruments/{name}.toml": _dump_toml(patch)
            for name, patch in data["instruments"].items()
        }
    )
    _text_sources(files)
    with tempfile.TemporaryDirectory(prefix="balag-music-check-") as tmp:
        _write_files(Path(tmp), files)
        project = load(tmp)
        if protected and _proof(original, protected) != _proof(project, protected):
            raise BalagError("Protected source events/controls changed; output refused.")
        events = {}
        for e in project.events():
            events.setdefault((e.track, e.bar), []).append(e)
        for entry in lineage:
            track, bar, absolute, n = placed[entry["id"]]
            if exact:
                event = next(e for e in events[(track, bar)] if e.id == entry['event_id'])
                if (F(*event.score_at_q) != absolute or F(*event.score_gate_q) != n.duration
                        or event.source_token != entry['pitch'] or event.written_touch != n.touch):
                    raise BalagError('Exact materialization changed a written note/gate/touch; output refused.')
                continue
            pitch = (
                440 * 2 ** ((n.pitch - 69) / 12)
                if n.pitch is not None
                else tracks[track].get("frequency", 110)
            )
            matches = [
                e
                for e in events[(track, bar)]
                if e.beat == (bar - 1 + float((absolute % beats) / beats)) * beats
                and e.frequency == pitch
                and e.duration_beats == float(n.duration / beats) * beats
                and getattr(e, "touch", 1) == n.touch
            ]
            if len(matches) != 1:
                raise BalagError(
                    "Authored note cannot bind uniquely to the exact compiled event; output refused."
                )
            entry["event_id"] = matches[0].id
        context = recipe.get("annotations", {"version": 1, "sections": []})
        validate_annotations(context, project)
    files["context.json"] = json.dumps(context, indent=2) + "\n"
    provenance = {
        "recipe_id": recipe["id"],
        "recipe_sha256": digest(recipe),
        "base_source_id": original.identity,
        "placements": placement_reports,
        "protected_events": len(_proof(original, protected)),
        "protected_events_sha256": digest(_proof(original, protected)),
        "scope": "Exact source/lineage preservation. No rendering, hearing or harmonic-quality claim.",
    }
    manifest = make_manifest(
        files,
        provenance=provenance,
        generator={
            "module": "balag.music_compile",
            "version": "music-authoring-v1",
            "implementation_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "helpers_sha256": {
                name: hashlib.sha256((Path(__file__).parent / name).read_bytes()).hexdigest()
                for name in (
                    "motifs.py",
                    "music_schema.py",
                    "authoring.py",
                    "notation.py",
                    "context.py",
                    "project.py",
                    "schemas.py",
                    "bounded_io.py",
                    *(['source15.py', 'performance15.py', 'musical_time.py'] if exact else []),
                    *(['sampler16.py', 'sample_map.py'] if data['config']['schema_version'] >= 16 else []),
                )
            },
        },
    )
    files["composition.json"] = json.dumps(manifest, indent=2) + "\n"
    files["music-recipe.json"] = json.dumps(recipe, indent=2) + "\n"
    files["authored-notes.json"] = (
        json.dumps({"version": "authored-notes-v1", "notes": lineage}, indent=2) + "\n"
    )
    receipt = {
        "version": "music-compile-v1",
        "recipe_id": recipe["id"],
        "recipe_sha256": digest(recipe),
        "composition_id": manifest["composition_id"],
        "source_id": project.identity,
        "base_source_id": original.identity,
        "notes": len(lineage),
        "placements": placement_reports,
        "protected_events": provenance["protected_events"],
        "protected_events_sha256": provenance["protected_events_sha256"],
        "scope": provenance["scope"],
        "assets": "Only source files are compiled. Existing owned runtime assets must be explicitly staged by the normal asset/job workflow.",
    }
    receipt["compile_id"] = digest(receipt)
    files["music-compile.json"] = json.dumps(receipt, indent=2) + "\n"
    return files, receipt


def compile_music(recipe, base, output):
    output = Path(os.path.abspath(output))
    _directory(output.parent)
    base = Path(os.path.abspath(base))
    if output == base or output.is_relative_to(base) or os.path.lexists(output):
        raise BalagError(
            "Choose a new output directory outside the base; accepted source is never overwritten."
        )
    files, receipt = build(recipe, base)
    stage = None
    try:
        stage = Path(tempfile.mkdtemp(prefix=".balag-music-", dir=output.parent))
        _write_files(stage, files)
        if load(stage).identity != receipt["source_id"]:
            raise BalagError("Staged source identity changed; publication refused.")
        _publish_new(stage, output)
        stage = None
        return receipt
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)


def inspect_music(recipe, base, max_bytes=12000):
    if type(max_bytes) is not int or not 1024 <= max_bytes <= 128 * 1024:
        raise BalagError("Inspection max-bytes must be1024..131072.")
    _, receipt = build(recipe, base)
    receipt["view_scope"] = "Bounded view; compile_id binds the complete receipt."

    def size():
        return len(
            (
                json.dumps(receipt, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                + "\n"
            ).encode()
        )

    while size() > max_bytes and receipt["placements"]:
        receipt["placements"].pop()
        receipt["truncated"] = True
    if size() > max_bytes:
        raise BalagError("Inspection framing exceeds max-bytes; choose a larger bound.")
    return receipt
