# Optional Dolby Atmos delivery through AWS

balag can encode a saved 7.1.4 master into an official Dolby Atmos MP4 using
**AWS Elemental MediaConvert in your own AWS account**, run from a Modal worker.
This is optional: balag's own exports (multichannel masters, 5.1 E-AC-3 MP4,
stereo fold) need no AWS. Charges are billed to your account; a full-length
audio-only encode has cost on the order of a cent, plus small S3 transfer.

## What to install on another machine

Run `balag atmos check --json` first. It reports the engine version, local
worker preflight and ledger availability without contacting a provider. It
does not check credentials or grant approval to spend.

| Command | What happens | Installation |
|---|---|---|
| `balag atmos plan` | Verify metadata and write a request | Wheel or checkout |
| `balag atmos create` | Freeze a new handle and worker archive | Clean Git checkout |
| `balag atmos run` | Dispatch or recover that handle, potentially billable | Clean Git checkout |
| `balag atmos inspect` | Verify local status, optionally query Modal with `--live` | Wheel or checkout |
| `balag atmos extract` | Verify the archive and save its MP4 | Wheel or checkout |

For cloud work use a Linux checkout of [balag](https://github.com/maxinelevesque/balag).
Use the same revision for planning and capture. A wheel can plan and recover
files offline, but worker capture requires the committed engine, lockfile and
native sources. A demos checkout contains the music. From the engine root run

```sh
uv sync --locked
uv run --locked balag atmos check --json
```

On an installed wheel omit `uv run --locked` in the offline commands.
Existing `production atmos-request` and `production master-export-*` commands use
the same controller. Existing handles remain the source of truth for retries.

The audio input is a saved 48 kHz 7.1.4 programme on the Modal Volume
`balag-render-artifacts-v1`. Use the **same Modal workspace and environment**
that saved it. A programme manifest can travel between machines and supports
offline planning. It does not contain PCM. If you have only a score, first
[produce a saved master](PRODUCTION_WORKFLOW.md). A stereo mix, a downloaded
Atmos MP4 or a playback WAV cannot substitute for the saved programme.

## Prepare a request offline

Use a fresh output filename. Set `PROGRAMME_ID` to the independently recorded
programme hash, and `BUCKET` to the stack's scratch bucket. From a completed
graph use its directory and handle ID. Inspection is local.

```sh
mkdir -p .balag-cache
uv run --locked balag atmos plan \
  --graph "$GRAPH" --handle-id "$GRAPH_HANDLE_ID" \
  --programme-id "$PROGRAMME_ID" --bucket "$BUCKET" \
  --output .balag-cache/atmos-request.json --json
```

Alternatively replace `--graph "$GRAPH" --handle-id "$GRAPH_HANDLE_ID"` with
`--manifest /path/to/programme.json`. The CLI authenticates the v1 or v2 metadata
against the supplied ID. Both paths pin the source, scene, intent and selection.
The request is for official encoding. Planning neither reserves funds nor calls
a provider. Keep the request private as it contains the bucket name.

For a **no-spend test** with the separate demos checkout, run this command once.
The account number is deliberately fictitious. Do not submit this test request.

```sh
mkdir -p .balag-cache
uv run --locked balag atmos plan \
  --manifest ../balag-demos/cathedral-of-light/evidence/programme.json \
  --programme-id 6ce88ddea5f381fef301bbe37a9b08f163876dac70430dbbf1e36b9e06e0dfb4 \
  --bucket balag-atmos-000000000000-us-east-2 \
  --output .balag-cache/confluence-check.json --json
```

Expect `[0, 10240000]` and `Cathedral-of-Light-Confluence-Atmos.mp4`.
New programmes get a filename based on the programme ID. The selection must
start at zero and fit the 1 GiB CBI16 input limit. The converter rechecks the
actual master and its exact selection before uploading. Existing named
deliveries retain their specific frame counts.

## One-time setup

1. **Deploy the stack.** In CloudFormation, create a stack from
   [`infra/aws/atmos-pilot.json`](../infra/aws/atmos-pilot.json) in
   `us-east-2`, the region supported by the current worker. It creates a private, encrypted scratch bucket with one-day object
   expiry, one on-demand MediaConvert queue limited to one concurrent job, the
   MediaConvert service role and a limited IAM user `balag-atmos`. It creates
   no access key, job, server or reserved capacity.
2. **Create one access key** for `balag-atmos` (IAM → Users → Security
   credentials → "Application running outside AWS").
3. **Store it only as a Modal secret** named `balag-atmos-aws` with
   `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, using the Modal dashboard or
   `modal secret create` on your own machine. Do not put it in files, chat,
   command history or Git.
4. **Verify the identity** with one free STS call (no upload or encode):
   `uv run --with modal==1.6.4 modal run scripts/modal_atmos_identity.py --account ACCOUNT_ID`.
   Both `account_matches` and `principal_is_balag_atmos` must be `True`.
5. **Use one existing account ledger** at `.balag-cache/aws-atmos-budget.json`
   in the main checkout. Linked worktrees resolve it there. For a new account
   only, with explicit authorization for a US$10 ceiling, the initial contents
   are `{"ceiling_us_cents": 1000, "reservations": {}}`. Never reset an existing
   ledger or create a second allowance for another machine. Independent clones
   do not share files automatically. Keep one dispatch host or use the same
   locked storage. If the ledger is missing, spent or incompatible, stop before
   dispatch and reconcile with the account owner.
6. Consider an AWS Budgets alert as a delayed backstop.

The worker refuses any principal other than the configured account's
`balag-atmos` user before uploading. Use the named Modal secret. Never commit
keys, ledger files, provider handles or private requests.

## Capture, encode and recover

Run capture in the same clean revision that wrote the real request. This
command checks the ledger and packages the engine without calling a provider.

```sh
EXPORT="$PWD/.balag-cache/atmos-export"
uv run --locked balag atmos create \
  --request .balag-cache/atmos-request.json \
  --output "$EXPORT" --json
```

Set `EXPORT_ID` to the returned `handle_id`. **The next command is billable.**
It reserves US$2 against the existing ledger for one upload and encode including
storage and transfer. The reservation is a cap. Check authorization, available
budget and that prior audio workers have stopped before running it.

```sh
uv run --locked balag atmos run "$EXPORT" --handle-id "$EXPORT_ID" --json
```

Keep the entire handle and its ID. To check status, use the following command.
Omit `--live` for offline inspection.

```sh
uv run --locked balag atmos inspect "$EXPORT" --handle-id "$EXPORT_ID" --live --json
```

If interrupted, recover with the same handle and run command only after the
previous provider is confirmed stopped. Do not recreate the request on another
revision or machine to retry an uncertain submission. Implementation changes
can change request IDs. The worker reconciles the existing job and retains its
reservation. A missing or ambiguous submission never permits a second create.

When status reports `complete` and `official_media`, extract into a **new**
directory outside the handle. This step needs no credentials or provider calls.

```sh
uv run --locked balag atmos extract "$EXPORT" \
  --handle-id "$EXPORT_ID" --output atmos-delivery --json
ffprobe -v error -select_streams a:0 -show_entries stream=codec_name,profile,sample_rate,duration atmos-delivery/*.mp4
```

Extraction authenticates the returned archive, job, exact media filename,
size and SHA-256. A compatible FFmpeg build should identify Dolby Digital Plus
with Dolby Atmos. A reported 5.1 core is expected. Listen on an Atmos-capable
system to evaluate height placement.

## Rotating the key (about every 90 days)

1. Create a second access key for `balag-atmos`; keep the old one active.
2. Replace both values in the Modal secret `balag-atmos-aws`.
3. Re-run the identity check above.
4. Deactivate the old key, re-run the check, then delete the old key.

## Cleanup

Delete scratch objects after verified local recovery; the one-day expiry is a
fallback. The bucket is retained on stack deletion so an accidental teardown
cannot delete an unrecovered result; empty and delete it explicitly when done.
