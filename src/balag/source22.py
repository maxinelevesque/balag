"""Explicit physical-keybed source adapter; legacy paths retain their semantics."""
from dataclasses import dataclass, replace
import math

from .errors import BalagError
from .keybed22 import compile_keybed
from .performance15 import TrackPerformance

MODEL = "tine_bank_v1"
# Default-enabled candidate for the installed-wheel and compatibility gates.
# Acceptance is recorded separately in the phase 4 evidence, never inferred here.
ENABLED = True


def enabled():
    return ENABLED


# Source field -> reference parameter and its native bounded interval.
FIELDS = {
    "tine_mass_kg": ("tine_mass", .001, .1), "bar_mass_kg": ("bar_mass", .001, .2),
    "bar_frequency_ratio": ("bar_ratio", 1.05, 8),
    "tine_bar_coupling_fraction": ("coupling", 0, 2),
    "held_t60_seconds": ("held_t60", .01, 30), "released_t60_seconds": ("released_t60", .01, 30),
    "bar_t60_seconds": ("bar_t60", .01, 30), "hammer_impulse_ns": ("impulse", 1e-6, .01),
    "hammer_seconds": ("hammer_seconds", .0001, .005), "touch_exponent": ("touch_exponent", .25, 4),
    "pickup_flux_wb": ("flux", 1e-7, .001), "pickup_gap_m": ("gap", .00025, .01),
    "pickup_offset_m": ("offset", -.004, .004),
}
BODY = {"mass_kg": ("mass", .01, 10), "frequency_hz": ("frequency", 20, 2000),
        "t60_seconds": ("t60", .01, 30), "coupling_fraction": ("coupling", 0, .05)}


def tine_schema():
    from .schemas import ID, _number, _object
    physical = {name: _number(low, high) for name, (_, low, high) in FIELDS.items()}
    physical.update(model={"const": MODEL}, output_volts_per_fs=_number(.001, 10),
                    body=_object({name: _number(low, high) for name, (_, low, high) in BODY.items()}, tuple(BODY)))
    return _object({"id": ID, "mechanical": _object(physical, tuple(physical)),
                    "envelope": _object({"type": {"const": "mechanical"}}, ("type",)),
                    "quality": _object({"oversample": {"enum": [1, 2, 4]}}, ("oversample",))},
                   ("id", "mechanical", "envelope", "quality"))


def instrument_schema():
    from .modal_source22 import instrument_schema as modal_schema
    return {'oneOf':[tine_schema(),modal_schema()]}


def default_instrument(name):
    """Emit an explicit candidate declaration; no listening/recipe qualification."""
    from .tine22 import TineParameters
    from .tine_bank22 import BodyParameters
    from dataclasses import asdict
    p, b = asdict(TineParameters()), asdict(BodyParameters())
    return {"id": name, "envelope": {"type":"mechanical"}, "quality":{"oversample":1},
            "mechanical": {"model":MODEL, "output_volts_per_fs":.1,
                **{name:p[target] for name,(target,_,_) in FIELDS.items()},
                "body":{name:b[target] for name,(target,_,_) in BODY.items()}}}


def document(name):
    from .source21 import document as previous
    from .keybed22 import schema as keybed_schema
    if name not in ("project-v22", "arrangement-v22", "instrument-v22"):
        raise BalagError("Unknown source22 document.")
    value = previous(name.replace("-v22", "-v21"))
    if name == "project-v22":
        value["properties"]["schema_version"]["const"] = 22
    elif name == "arrangement-v22":
        v = value["properties"]["tracks"]["items"]["properties"]["voicing"]
        v["oneOf"].append(keybed_schema())
    else:
        value = {"oneOf": [value, instrument_schema()]}
    value.update({"$id": "urn:balag:schema:" + name.replace("-v22", ":22"),
                  "title": "balag " + name.replace("-v22", " v22"),
                  "$comment": "Explicit coupled physical banks; bounded reduced mechanics, not hardware fitting."})
    return value


def parameters(patch, frequency, *, rate=384000):
    from .modal22 import MODEL as modal_model
    if patch['mechanical']['model'] == modal_model:
        from .modal_source22 import parameters as modal_parameters
        return modal_parameters(patch,frequency,rate)
    from .tine22 import TineParameters
    from .tine_bank22 import BodyParameters
    from .circuit18 import native_control
    m = patch["mechanical"]
    p = TineParameters(frequency=native_control(frequency, 40, 2000), **{
        target: native_control(m[name], low, high) for name, (target, low, high) in FIELDS.items()})
    b = BodyParameters(**{target: native_control(m["body"][name], low, high)
                         for name, (target, low, high) in BODY.items()})
    p.validate()
    b.validate()
    return p, b


def validate_instrument(patch, label, sample_rate):
    from jsonschema import Draft202012Validator
    error = next(Draft202012Validator(instrument_schema()).iter_errors(patch), None)
    if error:
        while error.context:
            error = max(error.context,key=lambda e:len(e.absolute_path))
        raise BalagError(label + ": " + error.message[:500])
    validate_frequency(patch,220,sample_rate*patch['quality']['oversample'])


def validate_frequency(patch,frequency,rate):
    p,_ = parameters(patch,frequency,rate=rate)
    if patch['mechanical']['model'] == MODEL:
        p.system(rate,open_damper=True)
    else:
        p.validate(rate)


@dataclass(frozen=True)
class MechanicalPerformance(TrackPerformance):
    mechanical: object

    @property
    def original(self):
        return self.mechanical.original

    @property
    def execution_identity(self):
        return self.mechanical.execution_identity

    def describe(self):
        return self.mechanical.describe() | {"plan_id": self.identity,
                                            "notes": self.original.describe()["notes"]}


def connect(project, plans):
    result = dict(plans)
    for track in project.tracks:
        patch = project.instruments[track["instrument"]]
        physical = "mechanical" in patch
        if not physical and track.get("voicing", {}).get("mode") == "mechanical_keys":
            raise BalagError("Mechanical key voicing requires its physical instrument.")
        if not physical:
            continue
        if track.get("voicing", {}).get("mode") != "mechanical_keys":
            raise BalagError("Physical instruments require explicit mechanical_keys voicing.")
        if any(track.get(k) for k in ("parameters", "parameter_automation", "continuous_parameters", "gain_automation")):
            raise BalagError("Physical-bank geometry is captured; use touched strikes and downstream gain automation.")
        original = plans[track["id"]]
        if original.duration_seconds > 600:
            raise BalagError("This physical-bank contract bounds a complete performance to600seconds.")
        # Touch changes the force pulse. Track gain is a single post-pickup
        # electrical gain; changing it must not change hammer energy/timbre.
        gain = 10 ** (track.get("gain_db", -12) / 20)
        if any(abs(n.amplitude-gain) > 1e-12 for n in original.notes):
            raise BalagError("Per-note gain is not a hammer control; use touch or a downstream gain lane.")
        keybed = compile_keybed(original, track["voicing"])
        for key in keybed.keys:
            validate_frequency(patch,440*2**((key-69)/12),project.config["sample_rate"]*patch["quality"]["oversample"])
        delivery(keybed, project.config["sample_rate"], patch["quality"]["oversample"])
        result[track["id"]] = MechanicalPerformance(original.track_id, original.source_id,
            original.document_id, original.duration_seconds, original.notes,
            original.attacks, original.musical_time, keybed)
    return result


def delivery(keybed, rate, oversample):
    """Explicit processing-block grid; refuse ambiguous same-key updates.

    Commands are placed on declared processing-block boundaries after preroll,
    so scsynth's sub-block n_set aperture is never an implicit timing policy.
    """
    processing = rate * oversample
    # The same constant is declared by the backend. Round project offsets then
    # add a whole-block preroll chosen by the physical renderer.
    quantum = 64
    result = {}
    for update in keybed.updates:
        frame = round(update.seconds * processing / quantum) * quantum
        ident = (frame, update.key)
        if ident in result and result[ident] != update:
            raise BalagError("Mechanical key controls collide on a64processing-frame block; increase note spacing or rate/quality.")
        result[ident] = update
    return tuple((frame, update) for (frame, _), update in sorted(result.items()))


def events(project, resolved=None):
    from .source21 import events as previous
    resolved = project.performed() if resolved is None else resolved
    base = {name: getattr(plan, "original", plan) if isinstance(plan, MechanicalPerformance) else plan
            for name, plan in resolved.items()}
    result = []
    for row in previous(project, base):
        if isinstance(resolved[row.track], MechanicalPerformance):
            row = replace(row, voice_id="bank:"+row.track, voice_onset_seconds=0.,
                          voice_gate_off_seconds=row.end_seconds, connection="mechanical_key",
                          attack_expected=row.touch > 0)
        result.append(row)
    return result


def expected_attacks(keybed, rate, oversample):
    """Actual nonzero hammer-force starts on the declared delivery grid."""
    return tuple(frame/(rate*oversample) for frame,row in delivery(keybed,rate,oversample)
                 if row.struck_note_id is not None and row.touch > 0)


def note_rows(project, bounds, selected, *, include_derived=False):
    from .source21 import note_rows as previous
    physical = {t['id'] for t in project.tracks if 'mechanical' in project.instruments[t['instrument']]}
    yield from previous(project, bounds, set(selected)-physical, include_derived=include_derived)
    first, last = project.seconds_at_bar(bounds[0]), project.seconds_at_bar(bounds[1]+1)
    for event in events(project):
        if event.track not in selected or event.track not in physical or event.onset_seconds >= last:
            continue
        row = {'anchor':'note:'+event.id, 'source_ref':event.id, 'track':event.track,
               'instrument':event.instrument, 'bar':event.bar, 'token':event.source_token,
               'offset_qn':list(event.score_at_q), 'duration_qn':list(event.score_gate_q),
               'performed_offset_qn':list(event.performed_at_q), 'performed_duration_qn':list(event.performed_gate_q),
               'performed_seconds':[event.onset_seconds,event.end_seconds], 'touch':event.touch,
               'written_touch':event.written_touch, 'touch_clipped':event.touch_clipped,
               'voice_id':event.voice_id, 'voice_gate_off_seconds':event.end_seconds,
               'connection':'mechanical_key', 'attack_expected':event.attack_expected,
               'bank_stop_seconds':project.duration_seconds, 'estimated_end_seconds':project.duration_seconds,
               'overlap':'onset_in_range' if event.onset_seconds >= first else 'shared_bank_history',
               'estimate':'Shared mechanical state may outlive a key gate; no additive note tail or measured audibility is inferred.'}
        if include_derived:
            rate = project.config['sample_rate']
            row['derived'] = {'midi':round(69+12*math.log2(event.frequency/440)),
                'frequency_hz':event.frequency, 'offset_seconds':event.onset_seconds,
                'duration_seconds':event.end_seconds-event.onset_seconds,
                'offset_frame':round(event.onset_seconds*rate),
                'duration_frames':round(event.end_seconds*rate)-round(event.onset_seconds*rate)}
        yield row
