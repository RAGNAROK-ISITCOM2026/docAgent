# infra/backup/restore/drill-log.md — restore drill evidence (append-only)

Written by `scripts/restore-drill.sh` step `drill-record`, one record per drill, oldest first.
**Never edit, reorder or delete a record.** This is the evidence that the restore procedure in
[`runbook.md`](runbook.md) works, and the measurement from which the recovery objective is
derived (`runbook.md` §5).

A drill that did not complete is recorded as **FAILED** with the step it stopped at. A drill that
could not start is recorded as `unattempted`. Neither is ever omitted: a missing record is how an
evidence trail stops being evidence, and a restore procedure with no dated entry is treated as
broken.

**A drill is PASSED only when all sixteen mandatory steps passed**, including
`erasure-replay-verify` with **zero residuals across every target** and
`tenant-isolation-check` with no cross-tenant access. A drill that restored the data but could
not verify the erasure replay is FAILED — absence of proof is a failure, not a partial success.

Records carry step names, counts, byte totals, durations and outcomes only: **no subject
identifier, no filename, no object key, no excerpt, no environment value, no key material.**

## Record format

```
## <RFC3339 timestamp> — PASSED | FAILED | unattempted

- commit: `<sha>`
- operator: <name or service identity>
- scope: all | postgres | objects | tinyauth | qdrant | config
- archive set: <run-id>   (archive timestamp: <RFC3339>)
- target: <isolated target name>   (isolation verified: yes)
- duration: <seconds> total
- steps: <n> passed / <n> failed / <n> not applicable
- per-step duration: preflight-isolation <s>, archive-select <s>, ...
- verify-counts: tables <n>, rows <n>, objects <n>, points <n> — all match manifest: yes|no
- erasure replay: entries fetched <n>, replayed <n>, suspended <n>
- erasure replay verify: residual count <n> across <n> targets   (PASS requires 0)
- tenant isolation: <n> attempts, <n> succeeded   (PASS requires 0)
- access released: yes|no   (no = copy quarantined)
- isolated target destroyed: yes|no
- defects found: <count> — <issue references>
- raw: <path to the drill output, outside the repository>
```

## First restore drill — the P0 gate

Not executed. **[NEEDS-HOST]**

The platform does not accept real documents until a full drill with the erasure replay step
included has passed and been recorded here (`../README.md` §4, §5). Three prerequisites are
missing and are **not** host problems — they are unwritten executables that
`scripts/restore-drill.sh:134-146` binds its steps to:

| Missing | Needed by step |
| --- | --- |
| `infra/backup/jobs/{postgres,objects,tinyauth,qdrant,config}.sh` | 5-9 |
| `infra/backup/restore/verify-counts.sh` | 10 |
| `infra/backup/restore/erasure-replay.sh` | 11-13 |

The drill correctly reports these as missing prerequisites rather than passing without them.

## Records — empty

| Date | Outcome | Scope | Duration | Residuals | Defects |
| --- | --- | --- | --- | --- | --- |
| — | *nothing yet — no backup has ever been taken* | — | — | — | — |

No archive exists, so no restore is possible. Keep this table empty until a drill has run.
