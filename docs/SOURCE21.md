# Source21 connected voices

Source21 is an explicit source-version opt-in. Its schemas/CLI are enabled by
default; installed/native/tempo/pinned gate364passes28fixed/15independent checks.
Full compatibility372passes1,140current and27pinned historical tests after
correcting an obsolete future-version assertion in365.
Acceptance.
Earlier sources keep their own timing/render paths. Changing
implementation files invalidates old execution fingerprints; retained jobs should
be inspected/executed with their pinned implementation, not silently upgraded.

```sh
balag schema arrangement-v21 --json
balag --project examples/connected-night-drive context --bars 1-2 --detail notes --json
```

An optional track `voicing` resolves overlapping performed notes into actual
sounding ownership. Omitting it retains independent/source15 held-phrase behavior.
Written notes, performed key intervals, sounding slices and actual node lifetimes
remain distinct. Context exposes masked keys, returned notes and actual attacks.
Pitch values on notes are targets; glides belong to the voice plan.

A mono policy requires:

```toml
[tracks.voicing]
mode = "mono"
priority = "last"
retrigger = "legato"
repeat = "continue"
connect_touching = false
portamento = "fingered"
portamento_seconds = 0.08
release_limit_seconds = 0.4
```

`priority` is last/high/low, with latest performed onset then stable ID as ties.
At a boundary, released keys are removed and new keys added together. A masked
key makes no attack; releasing the winner can return to a still-held key.
`retrigger=always` starts a fresh voice at winner changes; `legato` continues the
voice through overlapping keys. Newly pressed same-pitch winners use
`repeat=continue/rearticulate`. Exact touching connects only when requested.
Fingered portamento requires positive key overlap. Always-portamento can carry
the previous sounding pitch across a gap; oscillator/envelope state does not
survive a freed node. Glides are linear semitones over explicit wall seconds,
including under tempo maps, and interruption starts at the instantaneous pitch.

Poly policy requires `mode="poly"`, `max_voices=1..32`,
`steal="released-first-oldest"`, and `release_limit_seconds=0..32`. Released tails
count toward the budget. Stealing chooses a released voice before a held one,
then oldest onset/slot. Simultaneous excess keys remain in the score but are
masked before attack. Slot reuse is a hard free and may truncate a tail.

Optional `damper` points contain rational `at_q=[numerator,denominator]` and
boolean `down`. They start at zero, strictly increase and remain within the
project. The pedal state at an exact key-release boundary is applied first.
Pedal-down holds the gate until up or piece end; down after a key release does
not resurrect the voice. This is sustain-gate behavior, not mechanical damping.

Limits: zero to4096 performed notes per allocated track,64held keys in mono,
256distinct owners/512pitch segments per continuous mono voice. Empty tracks
allocate no voices. Gates and updates use the backend's declared control quantum
(64processing frames for scsynth); source event ordering is exact quarters before
conversion through the tempo map. Node tails stop within the declared release
limit or piece end; downstream effects have their own tails. Crops preserve full
history and allocation/controls/implementation enter cache identity.

Continuing voices require a note-gated amplitude envelope. Existing captured
parameter/pitch-envelope restrictions and explicit held-phrase conflicts refuse.
Connected multisample allocation is not supported; leave `voicing` absent for its
existing independent/source15 path. There is no sample looping implied by ties.

Existing workbench articulation steps compile to these ordinary sources. Their
performance-bank reports measure the whole overlapping/continuing bank, with
source ownership; they do not invent isolated-note acoustics. Engineering audio
and node evidence do not establish model hearing or artistic preference.
