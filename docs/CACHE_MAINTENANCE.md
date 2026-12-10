# Local qualification cache maintenance

Qualification runs can retain the original CI ZIP, an expanded transport archive
and expanded WAVs. These copies accumulate even when the final audition is a
small MP3. The cache also contains working sources, recovery checkpoints and
sole copies of renders: deleting the whole directory is inappropriate.

Use the standard-library-only compactor from the repository root. It streams
hashes and archive members without loading audio, importing numerical libraries
or running a renderer. It defaults to a read-only inventory:

```sh
nice -n 10 .venv/bin/python scripts/compact_qualification_cache.py
nice -n 10 .venv/bin/python scripts/compact_qualification_cache.py --apply
df -h .
du -sh .balag-cache
```

Only terminal historical `*-run<number>` directories with a retained ZIP whose
size and SHA-256 match `retention.json` qualify. Each expanded WAV or `.tar.gz`
under `files/` must independently match its ZIP member in size and SHA-256.
Failed runs qualify under the same exact-byte rule: their original evidence ZIP
and failure metadata survive. Running runs, all `spatial-*` directories, MP3s,
metadata, unmatched or edited files, sole copies and original ZIPs are preserved.
The default pass leaves nested transport expansions and scratch directories
alone. Symlinked paths and changed archives are refused.

For known, inactive verification scratch directories, opt in explicitly:

```sh
nice -n 10 .venv/bin/python scripts/compact_qualification_cache.py \
  --scratch workbench-resume335-smoke
nice -n 10 .venv/bin/python scripts/compact_qualification_cache.py \
  --scratch workbench-resume335-smoke --apply
```

Repeat `--scratch` for multiple immediate cache subdirectories. Spatial
directories are refused. This pass only removes WAVs and transport archives
whose exact bytes already have an original-ZIP binding in the recovery ledger.
It verifies the retained ZIP and member again, records each new path before
deleting it, and uses the same `--restore` command. Files with no binding remain.
Select inactive scratch directories; do not run cleanup against ongoing work.

Before removing any batch, the compactor durably records the recovery bindings
in `.balag-cache/historical-cache-compaction.json`. Preserve that ledger and its
listed original ZIPs together. Recovery is offline and does not depend on CI
artifact retention. For example, using a `file` entry from the ledger:

```sh
.venv/bin/python scripts/compact_qualification_cache.py \
  --restore physical-workbench-run401/files/relative/member.wav
```

The command verifies the original ZIP again, checks the recovered bytes and
refuses to overwrite different existing work. Restoring an already identical
file is a no-op. Run the compactor again to reclaim restored duplicates after
inspection. A rerun can also finish an interrupted batch; the ledger is written
before deletion so partially completed cleanup remains recoverable.

Use this compaction pass after retaining and auditing historical runs, and check
free disk space before fetching another large artifact. It does not enforce a
quota or remove unique evidence automatically. Expanding another archive can
temporarily require both the archive and its expanded size; allow for that peak
alongside other users of this shared filesystem.

Seven owned-byte controls cover offline restoration, preservation of modified
work/MP3s/metadata/spatial runs, refusal of altered archives and symlinked paths,
preservation of failed-run evidence while running runs remain untouched, and
preservation of preexisting temporary work:

```sh
PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests \
  -p test_qualification_cache_compaction.py -v
```

The 2026-12-02 cleanup removed 814 exact duplicate files across 37 historical
runs: 5,745,724,159 bytes (5.35 GiB). All retained ZIPs were rehashed after
compaction. An actual archived WAV was restored, matched to its recorded SHA-256
and compacted again. The local audit is
`.balag-cache/historical-cache-compaction-verification.json`; the recovery
bindings remain in the separate compaction ledger. The cache fell from about
34.3 GiB to 29.0 GiB, with about 13 GiB free on the shared filesystem immediately
after verification. Free space also changes with other sessions on the host.

A subsequent explicit scratch pass removed another 303 duplicate files,
1,963,068,851 bytes (1.83 GiB), from six historical verification directories.
An actual WAV was restored and compacted again, with all original ZIPs rehashed;
the audit is `.balag-cache/scratch-cache-compaction-verification.json`.
The two passes reclaimed 7.18 GiB altogether. About 14 GiB was free afterward.

After run583's complete independent spatial audit and observed provider stops,
an explicit pass removed nine extracted outer transport duplicates:
893,888,806bytes(0.83GiB). Original ZIP, unpacked checkpoint/audio evidence,
MP3 auditions and metadata remain. The same recovery ledger records every
removed ZIP member; an actual controller archive was restored offline,
verified and compacted again. Audit.
The default scanner still excludes spatial runs; this was a separately checked,
accepted/stopped run. The existing restore command also works for these ledgered
paths, for example `spatial-sequence-run583/files/spatial-sequence-control.tar.gz`.
The independent audio auditor reads the original ZIP directly and does not
require these duplicate transport copies.

After accepted609/619 and their independent audits, another default scan removed
25 terminal-run expanded WAV/archive duplicates,2,492,409,677bytes(2.32GiB).
All five original ZIPs and exact member bindings remain, including the failed595
raw evidence. MP3/MP4 auditions, metadata, active source/snapshot/session inputs
and the Linux adapter workspace are preserved. Free space rose to5.3GiB before
the separately verified surround-handle recovery used about1.1GiB. The ledger's
existing offline restore command recovers every removed member.
Audit.
