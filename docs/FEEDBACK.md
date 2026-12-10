# Feedback bound to an audition

`balag feedback` records observations against an existing canonical job render.
Recording is source-only and never calls a listener, renders audio or starts a
remote job. It rejects a missing or corrupt render stage. Author kind is a
declaration, and does not establish model hearing or artistic truth.

```json
{
  "schema_version": 1,
  "author_kind": "human",
  "observations": [
    {
      "id": "suspension",
      "seconds": [18.5, 20],
      "tracks": ["lead"],
      "phrase_refs": ["track:lead/phrase:lean"],
      "text": "Let this suspension lean longer before its resolution."
    }
  ]
}
```

```sh
balag schema feedback --json
balag feedback record observations.json --job JOB --output NEW_FEEDBACK.json --json
balag feedback inspect NEW_FEEDBACK.json --job JOB --max-bytes 6000 --json
# A later record embeds the entire verified previous history:
balag feedback record later.json --job JOB --previous NEW_FEEDBACK.json --output LATER_FEEDBACK.json --json
```

Seconds are relative to the **canonical audition file**, including cropped jobs.
The packet also records resolved absolute project seconds using that source's
tempo map. Optional inclusive source bars must lie within the audition selection
and intersect supplied seconds. Track, stable note and source15 phrase references
must exist within the selected source; phrase/note landmarks outside the audition
are rejected. At least one seconds/bar/note/phrase address is required per
observation. Addresses provide source context, not a claim that a voice was audible.

The immutable packet binds job ID, normalized source ID, exact canonical render
receipt and mix hash, selection and frame geometry. Changing the original project
does not change its job snapshot. Replacing that job's canonical render gives
`stale`; unavailable/corrupt job evidence gives `unavailable`. Inspection without
a job explicitly says `unverified_against_job`. Inspection does not rewrite the
packet or silently attach it to a new source.

Every packet has a valid explicit UTC ISO `recorded_at` timestamp. Inspection
includes that timestamp and labels each history entry individually: a current
latest observation can coexist with stale feedback from an older render. Seals
and static resolved-address shapes are checked throughout the history. Whenever
the exact parent job is available, both inspection and protected revision creation
re-resolve its addresses against that source; a resealed packet with altered
absolute seconds is not accepted as current revision feedback.

Inputs are strict bounded JSON, with up to128 uniquely identified observations
and4000characters per text. Complete packet plus embedded history must fit256KiB;
at most eight previous records can be embedded. All historical seals are checked.
Publishing atomically creates a new private file and never overwrites an older
packet. Bounded inspection may omit observations and reports their count, while
the full file and history remain intact. No registry, cloud storage or mutable
global feedback database is introduced.

Eight source-only feedback tests use explicitly silent byte fixtures. Public
protected variants, remote audition/status/restore/resume and canonical comparison
publication now have actual120evidence; see [production workflow](PRODUCTION_WORKFLOW.md).
Source assertions, byte-bound feedback and model hearing remain distinct. Exact
cache planning and final compatibility/audit govern the remaining Phase2gate.
