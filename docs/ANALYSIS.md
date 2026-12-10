# Numbers, images and revision comparisons

All analysis is offline and requires no listener API. Numerical imports and audio
tools require at least 1500 MiB available RAM. One nonblocking host-user lock
serializes cooperating balag jobs, including across worktrees. A busy job returns
an actionable error; it does not wait in the background. Linux `fcntl`, thread
limits and memory guards apply. The file bound is 28.8 million frames
(ten minutes at 48 kHz); files above 14.4 million frames require at least
2500 MiB available before the audio allocation. Welch/RMS processing stays
block-bounded. Reference-profile decoding retains its separate 300-second cap. Long shell commands should use `nice -n 10`.

## Numeric reports and targets

```sh
uv run balag --project examples/techno render --stems --json > /tmp/render.json
uv run balag --project examples/techno analyze --manifest /tmp/render.json --json
uv run balag analyze /path/to/audio.wav --targets /path/to/targets.json --json
```

Reports include integrated LUFS, true peak, RMS/crest, stereo correlation and
normalized channel-power band energy. Undefined measurements are JSON null;
missing target metrics fail and leave the aggregate distance null. Target
intervals are inclusive and use `(distance outside interval)/(interval width)`;
point targets use `max(abs(target), 1)` as scale. Smaller is closer to target.
Targets can be a flat metric-to-interval object or an exported reference profile:

```json
{"integrated_lufs": [-14, -11], "band_energy.sub20_60": [0.1, 0.3]}
```

`schema targets` describes this structure. The milestone's fixed protocol remains
separate. These numbers do not establish listener preference. Timing checks use
the declared score; spectral overlap is a proxy, not measured audible masking.

For source-v2 render manifests, `mix` metrics and target scores describe the
processed master. A separate `dry_mix` report describes audio before master
effects. Stems include master gain but precede effects, sum to `dry_mix`, and
carry that stage explicitly. Their band overlap is a pre-effect proxy; it cannot
describe interactions introduced by the nonlinear master chain. V1 report shape
and additive-stem behavior remain unchanged.

Source v5 uses render/report schema 3. Stems include track inserts and master
gain, and sum to `dry_mix` (also exposed as `pre_master_mix`) before master
effects. These mixes may already contain saturation, filters and echoes from
track inserts. Timing checks still compare original score note onsets; they do
not predict delay taps or undo attack reshaping. See [INSERTS.md](INSERTS.md).

Source v6 uses render/report schema 4. Direct `stems` and shared `bus_stems`
are separate groups; their combined sum is `dry_mix` / `pre_master_mix` before
master effects. The combined overlap matrix uses `track:` and `bus:` prefixes,
including when the IDs match. Shared returns have no individual-track timing
attribution. A track solo includes its own sends, so it usually differs from its
exported direct stem. No nonlinear return is allocated back to source tracks.

Source v7 keeps those contribution stages and report schema 4. Its routing
metadata carries per-sample send and return curves; these may reshape attacks or
tails without creating score events. Track gain and graph-parameter lanes from
earlier versions remain onset-sampled. See [ROUTING_AUTOMATION.md](ROUTING_AUTOMATION.md).

Source v8 retains report schema 4 and the same direct/return stages. Master gain
curves apply to the complete sum and every exported contribution before master
effects. Reports retain master/continuous-control metadata and backend timing.
ADSR slot lengths are gate durations; release tails may extend beyond the piano
roll slots. Instrument controls and automated filter coefficients have a 64-frame
backend quantum; these do not imply sample-accurate synth events.

## Images

```sh
uv run balag --project examples/techno view cqt --manifest /tmp/render.json --output /tmp/cqt.png --json
uv run balag view diff /tmp/before.wav --against /tmp/after.wav --output /tmp/diff.svg --json
```

Kinds: `spectrogram`, `cqt`, `piano-roll`, `energy`, `masking`, `vectorscope`,
`similarity`, `diff`. Export PNG, SVG or PDF. Temporal project views label score
bars, including cropped renders. A stale project/render hash is rejected instead
of drawing the wrong score. Piano roll is declared score data, not transcription;
energy/masking require a manifest with stems.
V2 energy/masking titles and metadata label those stems as before master effects;
v5 also identifies their track-insert stage. V6 includes direct and return
groups with separate labels and exports both contribution-stage declarations.
Other audio views use the processed mix unless an explicit audio file is supplied.

The STFT spectrogram displays mean channel PSD with sparse, bounded Hann frames.
The CQT uses a variable-length Hann complex kernel per semitone, default C1 up to
the guarded Nyquist limit, eight requested octaves and at most 512 time frames.
Its normalization makes an interior on-bin sine of peak amplitude A measure
approximately A². These overlapping bins are not additive energy or PSD.
Channels are measured separately before averaging power, preserving antiphase
audio. Serial polyphase decimation caps analysis rate at 16 kHz, so high-frequency
content above its Nyquist limit is omitted; use STFT for the full source range.
Padded edges attenuate levels and sparse frames can miss brief events. Metadata
records exact time centers, windows, rate limits and units.

Image diff displays before, after and after-minus-before spectral dB over their
common time prefix. The files must have equal sample rates. It aligns from file
start with no warping or loudness matching; gain/timing changes appear directly.
Numeric reports still cover each complete file. The image is not a quality score.

## Git source comparisons

```sh
# Run from a project directory or name its path within a Git repository:
uv run balag --project examples/techno diff HEAD WORKTREE --source-only --json
uv run balag --project examples/techno diff HEAD~1 HEAD --revisions --bars 9-16 --stems --image /tmp/revision-diff.png --output /tmp/revision-diff.json --json

# Existing audio files:
uv run balag diff /tmp/before.wav /tmp/after.wav --targets /tmp/targets.json --json
```

Revision mode accepts local commit-ish names and the literal `WORKTREE`. It copies
only `balag.toml`, `patterns.toml`, `arrangement.toml`, and `instruments/*.toml`
into temporary directories. It supports project subdirectories and dirty source,
leaves the checkout/index untouched, rejects source symlinks and never executes
historical project code. Source snapshots are limited to 256 files and 8 MiB.
`--source-only` reports config, stable object IDs and addressed event changes
without numerical imports or rendering. Event address lists are bounded.

`--revisions` renders both snapshots with the installed engine, using the caller
project's persistent render cache. It records exact commit/source/sample hashes,
source changes, mix deltas, optional stem deltas and target-distance changes.
`--bars`/`--solo` constrain audio; source changes still cover the complete project.
Master-gain and master-effect edits reuse track renders. V2 comparisons retain
both processed and dry reports plus the stem-stage declaration; stem deltas are
before master effects. V5 comparisons retain insert-stage metadata; insert edits
reuse raw synthesis and master edits reuse inserted tracks. V6 bus changes are
reported by stable bus ID; send edits reuse inserted tracks and return/master
gain edits reuse processed buses. Numerical revision reports use a separate
`bus_stem_delta` map alongside direct `stem_delta` entries. Sample instruments need the original
verified local sample cache and manifest; a Git commit alone does not contain
those bytes. Missing samples fail with restoration guidance. Candidate/reference
audio cannot substitute. Historical engine versions are never run.

## Reference profiles

```sh
uv run balag --project examples/techno ref add /path/to/local-reference.flac --json
# Use the returned reference ID:
uv run balag --project examples/techno ref targets reference-ID --tempo 132 --output /tmp/reference-profile.json --json
uv run balag analyze /tmp/render.wav --targets /tmp/reference-profile.json --json
```

Profiles accept at most 300 seconds, decode to stereo 48 kHz float WAV inside
`refs-cache/analysis`, and cache by source bytes, decoder, analysis implementation,
library versions and options. Both original and derived audio stay analysis-only;
reference caches are ignored by Git. Content checks catch changed cached audio.
JSON profiles may be exported without audio. `--no-tonal` skips CQT work.

Suggested intervals are LUFS ±1 and each normalized band proportion ±0.05,
clipped to [0,1]. Silent/unavailable metrics yield no suggested interval. Silence
may yield an empty target map, which cannot be used as a scoring specification.
These suggestions describe a starting point and do not change frozen protocols.

Density is windowed RMS, activity relative to the file's peak RMS and RMS-rise
onset counts. Windows are two seconds, or four bars if `--tempo` is supplied;
`--beats-per-bar` defaults to four. Independent pulse-tempo candidates use novelty
autocorrelation from 50–220 BPM. Strength is uncalibrated; half/double tempo is
ambiguous, and steady/sparse audio can return null. Supplied tempo is recorded
separately and does not become an inferred tempo.

Optional pitch-class proportions sum overlapping CQT amplitude² by note class.
The dominant class is not a key estimate; `key_estimate` stays null. Harmonics and
percussion bias this profile. There is no section or instrument transcription,
reference search, perceptual masking model, or listening judgment in this path.
