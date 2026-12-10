# Listener audio preparation

`audio prepare` is offline. It does not call a model, authorize spending,
produce samples from references, or record a human observation.

```sh
uv run balag --project song audio prepare /path/to/original-render.wav --output /path/to/prepared --json
uv run balag audio inspect /path/to/prepared --json
```

The new `listener-mono-v1` contract is separate from the frozen stereo/JSON
audiometry pilot. It preserves the original file and publishes a directory
containing `nominal.wav`, `quiet.wav` and an immutable `preparation.json` receipt.
Use a new directory when the input, parameters or implementation change.
Repeating the same preparation verifies the stored hashes and reuses it;
corrupt or incompatible output is refused rather than silently overwritten.

## Conversion and numerical gates

- Local mono/stereo sources only, 8..96 kHz, 0.5..16 seconds and at most 64 MiB.
  Known reference paths/bytes in the current project or its ancestors are
  rejected by the same guard as sample loading. References retain their separate
  analysis-only `ref targets` path.
- Stereo downmix is `(L + R) / 2`. The source remains stereo on disk. Antiphase
  cancellation can make mono silent; undefined loudness fails preparation.
- Resample once to 24 kHz float. Canonical frame count is the nearest integer
  to `source_frames * 24000 / source_rate`, rounding halves up. At most one
  boundary sample is trimmed/padded, and that adjustment is recorded.
- Measure integrated LUFS after downmix/resampling. Apply one constant linear
  gain to nominal **-20 LUFS** by default. There is no compressor, limiter,
  dynamic normalization or automatic peak repair.
- Convert nominal to mono PCM16 little-endian WAV with metadata removed and
  dither disabled. Quiet is **-3 dB** from the same unquantized nominal float,
  then independently quantized. Both have exactly the same frame count.
- Re-measure the actual PCM16 files. LUFS must be within **0.25 dB** of each
  declared target and measured true peak at or below **-1 dBTP** by default.
  Unquantized nominal must also meet the peak ceiling, preventing integer
  conversion from hiding clipping. Nonfinite data, silence, excessive gain,
  infeasible peak/level combinations and format/frame changes fail.

Flags `--target-lufs`, `--peak-ceiling-dbtp` and `--quiet-gain-db` explicitly
choose a new preparation. The target range is -36..-8 LUFS, ceiling -12..0 dBTP,
quiet gain -24..-0.5 dB. These are input-preparation settings, not edits to a
composition or the milestone's frozen numeric targets. Meter definitions and
reported precision remain those in [ANALYSIS.md](ANALYSIS.md).

## Receipt, integrity and limits

The preparation ID binds source bytes, settings, supplied finite JSON provenance,
implementation/analysis hashes, ffmpeg build and numerical package versions.
The receipt records original and converted measurements, gain, exact frames,
WAV/decoded-PCM SHA256s and the two final assets. Asset paths are relative, and
temporary absolute filenames are omitted. A receipt content hash detects
accidental edits; it is an integrity check, not a cryptographic authority.

Publication is atomic after all gates pass. Failures clean temporary output and
never publish a numerically ready directory. `audio inspect` checks receipt
consistency and both actual WAV/PCM hashes with stdlib only, without importing
numpy/scipy/soundfile or contacting a provider. It does not re-run a meter or
turn stored measurements into a new independent measurement.

Every result is **numerically prepared, human unchecked**. Human QA needs a
separate observation bound to the exact prepared PCM and planned experiment.
Neither compilation, meters, pictures nor integrity hashes establish audibility,
model hearing, listener eligibility, musical quality or preference.

## First musical pair and remote execution

The committed source pair under `experiments/musical-context-source-v1/` is
four bars at 132 BPM. It inherits the source-audited recipe without modifying
the old pilot. The caption experiment's music input is condition 0, selected
before rendering, audition or model replies. No post-hoc input selection.

`scripts/build_music_pack.py --output DIR` renders the pair with a shared track
cache, preserves original stereo WAVs, prepares four nominal/quiet assets and
copies the two nominal files under opaque A/B audition labels. Its public
audition questions contain no answer key; private provenance/mapping is separate.
It makes no listener requests and leaves human QA pending. Start with this pair
before expanding to all 24 assets.

When local RAM is below the 1500 MiB guard, run the integration tests and pack
builder on the existing 3 GiB Modal CI worker. CI uploads a private
`musical-context-pack` artifact, retained 14 days. Its archive SHA256 and source
commit are logged; verify them and unpack bounded regular files before audition.
Only committed source is sent to the worker; caches, keys and `.env` are excluded.
No OpenAI listener key is supplied to CI. Artifact transport is infrastructure,
not evidence of musical perception.
