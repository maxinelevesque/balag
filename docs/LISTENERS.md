# Real audio listeners

The current Codex subscription/T3 agent surface has no verified audio-input
route. See access investigation for the exact evidence
and app-server caveat. Audio APIs are a separate, billed service.

OpenAI Chat Completions `input_audio` was exercised against `gpt-audio-1.5` and
`gpt-audio`, with actual audio tokens in the usage response. Only generated,
short synthetic clips were sent, without filenames, source titles, hypotheses,
score, or personal data. No transcription or spectrogram is represented as
hearing. The legacy `Listener` Protocol and its screening results remain intact.
The prepared-audio interface below integrates Chat/Realtime transport and
keyless Gemini planning. Gemini's independent control is implemented and tested
offline; live access, listening quality and separate spending approval are still
pending. Sample generation is not wired.

## Prepared-audio interface (2026-11-23)

Prepare original rendered audio with [audio prepare](PREPARATION.md), then plan
a request without a key, conversion, file writes, numerical imports or network:

```sh
uv run balag listen /path/to/prepared --prepared --provider openai-chat --ask 'What sounds are audible?' --json
uv run balag listen /path/to/prepared --prepared --provider openai-realtime --ask 'What sounds are audible?' --plan --json
uv run balag listen /path/to/prepared --prepared --provider gemini --ask 'What sounds are audible?' --plan --json
```

Each plan verifies the immutable receipt and actual mono PCM16/24 kHz samples,
binds their hashes plus the question, provider/profile and implementation, and
reports the whole request's conservative allowance against the shared ledger.
`--variant quiet` selects the stored quiet preparation. It never transforms the
audio. Default behavior with `--prepared` is planning; `--normalize` and model
overrides are refused. Plans contain no source filenames or personal metadata.

Submitting one OpenAI request requires explicit `--execute` and a **new** private
`--output` directory, as well as the existing private key and sufficient approved
budget. This is an API action; the commands above are planning only. No live
request was made while integrating this interface. Gemini general execution
refuses before reading a key; its proposed three-call control has its own narrow
approval gate, not blanket provider permission.

Results keep original output items and commentary separately, select one valid
final answer, and never repair JSON or join commentary into an answer. Ambiguity
is `invalid_answer`; transport failures retain at least the reservation and any
known higher cost. Unknown usage retains the allowance. Provider/route, exact
input identity, usage, status and experimental-unqualified scope are explicit.
Realtime uses manual turns and one post-response auxiliary audio retrieval;
retrieval metadata does not establish perception. No result grants eligibility.

The shared ledger path/lock remain compatible with legacy calls. New prepared
updates reject pipes/symlinks, strictly bound JSON/file size, take the shared
lock and atomically write mode-600 records. A duplicate request is refused,
including after failure; this path never substitutes cached answers for a fresh
observation. Private response evidence is saved before ledger settlement so a
settlement error cannot discard the paid answer; a storage error still attempts
ledger retention. Never-attempted reservations alone can be released.

Executed diagnostics remain reproducible at their pinned commits. The reused
transport helper files match `8543e0f`; the new `prepared-listener-v1` service has
its own identities and does not reinterpret old experiments. The legacy raw-file
command documented below preserves its previous behavior. The milestone still
uses its original failed-screen guard.

The bounded independent-provider plan is in
GEMINI_CONTROL_PROPOSAL.md. It uses already
confirmed speech/music and numerical silence, requests no new audition, and
cannot run without a separate private provider approval. It has not been run.

## Credentials and budget

Keys come from the process environment. To bind a key privately on a development machine:

```sh
bash scripts/store-listener-key
scripts/with-listener-key uv run balag budget --authorize-usd 5 --json
```

The first command reads hidden input directly from the terminal. It atomically
saves a Bash-quoted export in `${XDG_CONFIG_HOME:-~/.config}/balag/listener.env`
(mode 600, directory 700). The wrapper checks ownership and mode, then exports
the variable without displaying it. Neither file is in the repository. Do not
paste a key into a command argument, chat, source, or shell history.

T3's private secret card did save an opaque `secretRef`; this tool version only
exposes consumers for webhook signatures, not local environment bindings.
The interactive helper supplied the actual execution-environment binding.
No attempt was made to read T3's secret store.

The project owner approved **US$5 total for OpenAI audio**, not sample generation. The
shared ledger lives in `${XDG_STATE_HOME:-~/.local/state}/balag/openai-budget.json`,
not in any project. Before a request the runner reserves a deliberately high
cost (1000 audio input tokens/second plus a text-byte allowance and capped text
output, all charged at the higher audio token rates). It then accounts reported
usage at $32/$64 per million input/output tokens, even when text/cache pricing
is cheaper. This is a conservative local guard, not a provider billing limit or
a guarantee about other processes using the same API account.

There are **no automatic network retries**. A failed/uncertain request retains
its reservation. A successful identical request returns its saved response;
reusing it is not an independent trial. File locks protect concurrent ledger
updates. The cap cannot be raised above $5 by this CLI. Check the ledger before
any new paid experiment. Don't erase/reset it to get around the cap.

```sh
scripts/with-listener-key uv run balag listen /tmp/4-bars.wav --ask 'Describe the audible balance; flag uncertainty.' --json
scripts/with-listener-key uv run balag listen /tmp/A.wav /tmp/B.wav --ask 'Which groove is clearer? Choose A or B.' --normalize --json
```

Clips must be at most 16 seconds each; render 4–8 bars first. The runner strips
metadata and converts both candidates identically to stereo PCM16 at 24 kHz.
`--normalize` loudness-matches each candidate to -18 integrated LUFS. Neutral
labels are A and B. Responses contain structured feedback, raw text, model,
usage and a request hash. Timestamps and confidence are model claims, not facts.

The provider supports separate audio parts and an experimental sequential
presentation (two clips with a 0.5-second gap and explicit time spans). Neither
presentation established reliable hearing on this run.

## Audiometry and milestone

`audiometry prepare|run|report` uses a fixed seed and known-answer synthetic
pitch, bass-pulse-presence and strong-distortion probes. Model eligibility
requires at least 3/4 in **each** category. This small coarse screen does not
establish musical taste, fine masking perception, onset acuity or general
reliability. It is a minimum guard, not a claim of validated audiometry.

```sh
scripts/with-listener-key uv run balag --project examples/techno audiometry run --json
uv run balag --project examples/techno audiometry report --json
uv run balag --project examples/techno milestone status --json
```

The milestone protocol was fixed before first baseline analysis. It combines
four numeric targets with three blind, loudness-matched pairwise windows per
transition. Numeric mean distance must decrease each time; the new version
must win at least two windows. All targets must pass at the end of three
transitions. Randomization is seeded and results are saved before continuing.
`milestone record LABEL`, `critique LABEL`, and `compare PREVIOUS CURRENT`
operate on immutable snapshots. Critique/comparison refuse to use a listener
that failed screening. Changing the protocol in an existing run is an error.

Both OpenAI models failed the initial screen. An audit verified answer keys
from WAV samples. A sequential diagnostic motivated one declared holdout:
8 balanced trials per category, seed 20261114, at least 6/8 each, no further
reseeding/model fishing. That holdout failed too. Original, diagnostic and
holdout evidence are preserved separately in
listener-trials.json.
The CLI does not silently promote the diagnostic into eligibility.

No further listener calls are currently justified on these results. A next
listener/provider or revised audiometry research needs an explicit new plan;
the milestone remains incomplete. The thresholds have not been relaxed.

API sources, checked 2026-11-13:
[Audio input schema](https://developers.openai.com/api/docs/guides/audio-chat-completions),
[GPT-Audio-1.5 pricing](https://developers.openai.com/api/docs/models/gpt-audio-1.5).

## Subsequent joint debugging and model inventory

The project owner confirmed the converted pulse-B stimulus is clearly audible. A later
fixed eight-call diagnostic used explicit `observe` and `compare` task prompts,
retaining the original `legacy` prompt/cache identities for reproducibility.
Observation missed pulse B; identical A/A and B/B controls invented preferences;
AB/BA reversal was inconsistent. These results remain diagnostic only. They add
US$0.06528 conservative accounting, for a cumulative US$0.53984 / US$5.
The earlier screening and holdout results are not overwritten or promoted.

The Python provider now accepts `OpenAIAudio(task="observe")` (one candidate)
and `OpenAIAudio(task="compare", presentation="separate" | "sequential")`
(two candidates). The CLI and milestone continue using legacy behavior until
a new workflow is validated. `scripts/listener_controls.py` replays the declared
controls from the locally auditioned stimulus copies and resumes saved results;
it never retries a paid request automatically. Do not treat a replayed cached
response as independent evidence.

See debugging record and
OpenAI model/music inventory. The inventory research
made no inference calls; read-only model listing is not proof a model can be
invoked or judge music. No Gemini calls or new provider approval occurred.
