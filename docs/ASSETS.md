# Local samples and references

`balag.assets` is a Python 3.11 standard-library asset layer. It does not render
tracks, provide CLI commands, search for references, or call generation APIs.
Every function takes an explicit project root. Relative source paths and record
paths are relative to that root, not the shell's working directory.

```python
from pathlib import Path
from balag.assets import import_sample, load_asset, verify_sample_source

root = Path("/path/to/project")
sample = import_sample(root, Path("my-kick.wav"), provenance={"license": "own recording"})
sample = load_asset(root, sample["id"])
path = root / sample["path"]
verify_sample_source(root, path)  # also required when loading source-file samples
```

## Public functions

```python
import_sample(project_root: Path, source: Path, *,
              provenance: Mapping[str, Any] | None = None) -> dict[str, Any]
add_candidate(project_root: Path, source: Path, *,
              provenance: Mapping[str, Any] | None = None) -> dict[str, Any]
promote_candidate(project_root: Path, candidate_id: str) -> dict[str, Any]
load_asset(project_root: Path, asset_id: str) -> dict[str, Any]
verify_sample_source(project_root: Path, source: Path) -> str
process_sample(project_root: Path, source: Path,
               operations: Sequence[Mapping[str, Any]], *, ffmpeg: str = "ffmpeg",
               timeout: float = 120.0, sample_rate: int = 48000,
               candidate: bool = False) -> dict[str, Any]
add_reference(project_root: Path, source: Path | str) -> dict[str, Any]
```

Each import returns a JSON-compatible record with `id`, `kind`, `sha256`,
`path`, `size_bytes`, `created_at`, `provenance`, and `processing_chain`.
Import IDs identify provenance records; SHA256 identifies bytes. Repeated
imports reuse a blob and keep separate origin records. Local origin paths are
recorded only in local JSON. Caller-supplied provenance is nested in `details`
and must contain finite JSON values.

Samples live in `.balag-cache/samples/<sha256>.<ext>`; scratch candidates live
in `.balag-cache/candidates/`. Both use `.balag-cache/manifest.json`.
References live in `refs-cache/audio/` with `refs-cache/manifest.json`.
Both cache roots get their own `.gitignore`. Copied blobs are read-only and
never overwritten; existing corrupt blobs cause an error. Manifests are updated
atomically under a local file lock. Keep the manifests with the cache: they
record provenance and reference exclusions. This module uses POSIX `fcntl`
locks, matching the project's Linux host.

Imports preserve original bytes, format, and channel count. They require a
nonempty local file; decoding/format support is checked by the eventual audio
consumer. Use `process_sample(..., operations=[])` to normalize an imported
file to mono PCM16 WAV for single-channel sample playback.

`add_candidate` accepts an already-local generated file without calling its
provider. `promote_candidate` copies scratch bytes into samples and preserves
their provenance and processing history. Scratch and promoted copies are
independent; keepers do not depend on retaining scratch files.

## Reference exclusion

References are analysis-only. Import, scratch import, promotion, processing,
and sample loads all reject files whose resolved path has a `refs-cache`
ancestor, including symlink aliases. They also reject SHA256 matches against
the project's and containing projects' reference manifests and cache files,
including manually cached files. Renaming or copying reference bytes does not
make them sample material. Reference manifests retain the exclusion even when
a reference blob is missing. A malformed manifest fails closed.

The project/compiler must call `verify_sample_source` when loading any sample
path. `load_asset` does this for sample and candidate IDs and also verifies
their immutable SHA256. Check again at use time: adding a reference can
disqualify an existing sample. This is byte-identity protection, not an audio
fingerprinting system; independently transformed reference copies cannot be
recognized by SHA256. This API will not transform reference input.

## Sample processing

`process_sample` uses the shared runtime's memory guard, thread limits, and
`nice -n 10` before running ffmpeg with an argv list, timeout, one decoder,
encoder and filter thread, and file-only input protocols. There is no shell
or caller-supplied filter expression. Output is nonempty mono PCM16 WAV;
`sample_rate` is an integer from 8000 through 192000, default 48000 Hz.
No processing or conversion happens during a plain import.

Operations run in list order after resampling to the output rate:

| Operation | Meaning |
| --- | --- |
| `{"op": "reverse"}` | Reverse all remaining audio; ffmpeg buffers the clip, so use short samples. |
| `{"op": "rate", "factor": 0.5}` | Varispeed; factors 0.25–4. Twice the factor means twice the speed and one octave higher. |
| `{"op": "pitch", "semitones": 12}` | Shift ±24 semitones using rate conversion and compensating `atempo` stages to approximately preserve duration. |
| `{"op": "trim", "start": 0.1, "end": 0.4}` | Keep seconds `[start, end)` of audio at this point in the chain; `start` defaults to zero, `end` is required, timestamps reset afterward. Limits: 0–86400 seconds. |
| `{"op": "filter", "kind": "lowpass", "hz": 1000}` | Two-pole lowpass; `highpass` is also supported. Cutoff must be above zero and below half the output sample rate. |

Unknown operations/fields, nonfinite numbers, and invalid ranges are rejected
before spawning a process. Integer rate rounding limits pitch accuracy to the
output sample-rate resolution. Each ffmpeg call appends its normalized
operations and output format/rate/channel count to `processing_chain`;
processing cached samples carries forward prior history. `candidate=True`
puts the result in scratch. Tool versions can affect processing bytes; the
immutable cached result is authoritative. Real ffmpeg processing and scsynth
sample-playback contract tests run serially with the numerical memory guard.

## Analysis-only reference profiles

`balag ref targets <reference-ID> --output /tmp/profile.json` decodes a bounded
reference inside `refs-cache/analysis` and exports reusable numeric targets plus
tempo/activity/pitch-class estimates. Decoded derivatives and byte-identical
copies are excluded from sample material by the same cache rules. Details and
limitations are in [ANALYSIS.md](ANALYSIS.md). No listener API or reference sample
reuse is involved.

## Reference audio and providers

`add_reference` accepts a local audio file only. balag does not download audio
from URLs; obtain a reference with whatever tool you are entitled to use, then
pass its path. A URL is refused before anything runs. Older manifests may still
contain `youtube` provenance records; they remain readable.

`SampleGenerationProvider` is a protocol with `name: str` and:

```python
generate(self, prompt: str, *, duration_seconds: float, count: int,
         seed: int | None, output_dir: Path) -> Sequence[GeneratedCandidate]
```

`GeneratedCandidate` holds `path: Path` and `provenance: Mapping[str, Any]`.
`UnsupportedSampleGenerationProvider` always raises `UnsupportedProviderError`;
no real API provider or reference-search stub is advertised. Callers must obtain
consent before paid generation and must ensure outbound request privacy. Import
candidate results explicitly with `add_candidate`.

Expected validation/input/tool errors use `AssetError` (`ValueError`);
reference exclusions use its `ReferenceAudioError` subclass. The shared runtime
raises `BalagError` for memory limits and ffmpeg failure/timeout. Missing files
and OS failures can also surface as `OSError`.

Run the isolated, mocked-tool tests:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p test_assets.py
```
