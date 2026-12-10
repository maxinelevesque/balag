# Expressive controls — source v9

This opt-in adds reusable segment envelopes, broader modulation, keyboard/touch
expression and bounded macros. Runs54–55verify actualv9audio/receipts, authenticated packs and full current/
historical compatibility at source5e5c52a. See synthesis-phase1-v1/ACCEPTANCE.md. Source v1–v8 keep their meanings.

```sh
balag schema instrument-v9 --json
balag --project examples/expression-controls-study score --json
balag --project examples/expression-controls-study context --bars 1-3 --detail overview --max-bytes 12000 --json
```

The16-second bank has isolated register/touch strikes, a delayed-vibrato held
voice, and a seeded pad. `examples/expression-phrase-study` preserves the literal
notes/gates and tempo of MovementII's gold-thread bars105–108, isolated with a new
patch and two tail bars. It does not claim to be an unchanged full-arrangement
crop. Existing accepted music stays untouched.

## Segment envelopes

```toml
[envelope]
type = "reference"
name = "body"

[envelopes.body]
type = "segments"
gate = "note"
levels = [0, 1, 0.7, 0.5, 0]
seconds = [0.06, 0.2, 0.3, 0.8]
curves = ["linear", -4, "linear", -4]
sustain_node = 2
```

Levels are dimensionless0–1. There are1–16segments, exactly one more level than
seconds, exactly one curve per segment,0.0001–32seconds per segment and at most
64seconds total. Curves are `linear` or a numeric factor between-12and12: negative
curves rise/decay quickly toward the destination; positive curves change later.
Numeric zero is linear. Segment definitions are literal; existing onset-captured
ADSR/percussive parameter references retain their older contract.

`gate="one_shot"` runs all segments once and holds its final value for modulation.
It forbids a sustain node. A one-shot amplitude envelope frees its voice at the
end. `gate="note"` reaches and holds the interior, zero-based `sustain_node` level.
Note-off captures the current value even during attack, then runs the segments
starting at that node toward the final level. It does not finish the attack first.
Amplitude envelopes must start and finish at zero; they can appear inline as
`type="segments"` or reference a named definition in `envelopes`. Referencing a
definition reuses its shape, not a global stateful envelope instance.

A modulation source can reference the same named definitions. Note-gated timbre
envelopes require note-gated amplitude so the voice survives until gate-off.
Project-time envelopes must be one-shot: project time has no per-note gate.
Envelope/input timing is source-owned seconds; the backend uses64-frame controls
for timbre and audio-rate amplitude, with up to128frames of event/control timing
tolerance. Full performances process before crop. Releases truncate at project end.

## Touch and keyboard expression

Write `C4@0.7` or `x@0.25` in the existing nested/repeated pattern grammar. The
suffix is a finite0–1performance value with at most six decimals; it adds no timing
slots. It overrides a region's optional `touch`, then a track's `touch`, then1.
Touch is separate from event gain. It changes sound only through authored routes;
it does not silently multiply amplitude. Context notes, score and semantic diff
expose it explicitly. Old versions reject this new suffix.

```toml
[modulators.hand]
shape = "touch"
curve = 1.3

[modulators.register]
shape = "key"
center_midi = 60
span_semitones = 12
```

Touch returns `touch ** curve` (curve0.125–8). Keyboard returns the original,
unmodulated pitch's distance from `center_midi`, divided by `span_semitones`,
clamped to-1–1. `x` uses its track frequency. Neither changes gain implicitly.

## Sources, routing and macros

Other source shapes: `sine`, `triangle`, `ramp`, `square`, `step`, `sample_hold`,
`random_linear`, and `envelope`. Sources use `time_origin="note"` or `"project"`.
Note time restarts per voice; project time continues across notes and crops.
Waveforms require exactly one of `rate_hz` or `period_beats`; tempo conversion is
inspectable. Rates mean cycles/second for waves and steps/second for step/random
streams. Step sources cycle through1–64declared-1–1values. The default wave phase
is0: sine0, triangle-1, ramp-1, square+1. Step/random use integer step counters.
The optional `phase_cycles` offsets that counter/phase.

Random sources require an explicit0–65535seed, mixed with project seed. They hash
a time-step counter; sample/hold holds that value, and random-linear interpolates
adjacent values. A note reset repeats its declared stream; use project origin for
a shared continuing stream. This does not consume the oscillator/noise RNG.
The SC backend uses its core Hasher; repeatability is within the bound runtime,
not a promise that different backends return identical random numbers.

Wave sources support `delay_seconds` and `fade_seconds` (0–32each). The waveform's
clock starts after the delay and fades from zero to full depth. For delayed
vibrato, use a sine source routed to `$pitch_semitones`. Current backend rates must
remain below control-rate Nyquist (sample_rate/128). Abrupt steps/squares are
control signals, not bandlimited audio oscillators.

```toml
[modulators.vibrato]
shape = "sine"
time_origin = "note"
rate_hz = 5.5
delay_seconds = 0.4
fade_seconds = 0.6

[[modulation_routes]]
id = "vibrato"
source = "vibrato"
target = "$pitch_semitones"
mode = "add"
amount = "$param:vibrato-depth"
```

Add routes compute `target + offset + amount*source` in target units. Multiply
routes compute `target * (offset + amount*source)` in dimensionless factors.
Default offset is0for addition,1for multiplication. Amount/offset may reference a
declared parameter in the required unit. Multiple routes are ordered and allowed
on the same target. A voice can target named graph parameters, `$amplitude`
(factor0–4, base1), or `$pitch_semitones` (offset-48–48, base0). Pitch converts to a
frequency ratio before the graph; keyboard scaling still reads the original pitch.
Onset-captured envelope inputs are not eligible for continuous routes.

The exact order is onset/continuous parameter bases → legacy sine routes (their
existing per-route clamp) → macro overrides → ordered v9 add/multiply routes →
one final clamp per target. New routes' amount/offset references read the
post-macro parameter bases; they do not create feedback through another route.
There are at most16sources and32routes. Raw parameters remain available.

A macro is an existing declared parameter, with its declared unit/min/max/default,
plus `macros.NAME.routes=[{target="cutoff",minimum=200,maximum=5000},…]`.
Each route linearly maps the normalized/clamped macro to an explicit target range
inside that parameter's bounds; reversed endpoints are allowed. Targets override
their old bases. Targets must be unique non-macro parameters; cycles and competing
macro writers are refused. Macro controls can use ordinary onset/continuous lanes.
Modulation cannot target a macro after expansion. Named units/from/to expansions
appear in bounded context and score output, and participate in cache identity.

## Verification and audition

Source checks cover units/references, touch and exact rational time, invalid
shapes/cycles, release capture reference math, context/format/diff and preservation
of the MovementII phrase. Remote known-signal tests check actual release levels,
macro/route order, touch/key scaling, wave shapes/delayed vibrato, note/project
origins, bright-to-warm strikes, repeatability/seed changes and exact full-context
crops. All five tests pass in targeted run54, with results and authenticated pack
recorded under experiments/synthesis-phase1-v1. Full run55compatibility passes.

The existing authorized worker can prepare the bank and fixed-note A/B audition:

```sh
uvx --from 'modal>=1.0,<2' modal run scripts/modal_music_pack.py \
  --expression --output .balag-cache/EXPRESSION_AUDITION.tar.gz
```

The pack contains source-bound job checkpoints (canonical audio, stems, numbers,
images), standalone listening derivatives, and a fixed-note baseline/alternate
pair matched by linear stereo gain to a common safe loudness. Canonical dynamics
are untouched; receipts bind actual gains, headroom, source/runtime and audio
hashes. Ordinary later failures retain completed checkpoints in a failed pack;
that is not successful acceptance. No listener or sample-generation API is called.

For faster Phase1 correction cycles, `synthesis.yml` offers a manual phase1-only
workflow: the allowlisted known-signal suite followed by the audition pack. It
reports targeted scope explicitly and does not substitute for full current-code,
historical-reproduction and musical compatibility checks at acceptance. It uses
the existing serial worker/artifact storage; dispatch only after any live heavy
workflow becomes terminal. The targeted route passes onrun54.

Authenticate a downloaded pack against its CI source commit and logged archive
SHA256 using only bounded stdlib/source inspection:

```sh
uv run python scripts/verify_expression_audition.py --archive EXPRESSION_AUDITION.tar.gz \
  --output NEW_VERIFIED_DIRECTORY --commit FULL_SOURCE_COMMIT --sha256 LOGGED_ARCHIVE_SHA256
```

This checks exact intended example/baseline sources, completed job/stage/runtime
chains, canonical numbers, render sourceversion, standalone derivative bytes and
matched stereo gain/headroom receipts. Its header reader refuses links, extension
records, traversal, duplicates and oversized expansion. Existing output is never
replaced. Actual signal/gain checks are remote evidence; this verifier does not
hear audio or recompute loudness locally.
