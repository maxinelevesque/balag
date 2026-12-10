# Semantic source differences

`balag source diff BEFORE AFTER --bars 19-22 --tracks alto,copper --max-bytes 12000 --json`
compares ordinary materialized projects without importing a numeric/audio stack,
rendering, contacting a listener or executing their generators. The existing
`balag diff` audio/Git command keeps its contract.

Notes match by track and exact absolute quarter-note onset, not the renderer's
hit ordinal. Inserting an earlier attack therefore does not report every later
pitch as moved. Added/removed notes, pitch, gate, instrument, parameter, pan,
spelling and deterministic seed changes remain explicit. Historical hit ordinals
can change backend seeds when an earlier note is inserted; this is reported,
not silently called acoustically identical. Gain changes also have a per-track
summary in dB. Track/global control changes and instrument graphs have their own
change categories. Pitches and gates can be preserved even when gain changes.

Exact onset and duration pairs are reduced rationals `[numerator, denominator]`
in zero-based quarter-note time; source bar numbers remain one-based. Scope is
inclusive bars and known track IDs. Track/global control changes are still
reported when knots lie outside the requested bars because carried state matters.

`source_id` is the existing compiler identity. `music_id` hashes normalized
**declared inputs** excluding the descriptive title and sidecars; it includes
pattern names and unused declared patterns, so it is not an acoustic-equivalence
proof. Context annotations and small compositional fields are compared separately
from notes. Changed commentary does not become a heard musical result. Source
facts cannot establish rendered loudness, balance or listener preference.

The byte cap includes compact UTF-8 JSON and its final newline. A response always
contains the full summary and as much ordered detail as fits, plus `truncated`
and `omitted_changes`. If even the summary cannot fit, the command gives a clear
error. Narrow bars/tracks or raise the budget to inspect omitted changes. Maximum
budget is 1 MiB. Unlike paginated `balag context`, this first diff contract has no
cursor: narrower queries retrieve detail without pretending a partial list is
complete. Inputs are bounded regular files and unsafe metadata paths are refused.
