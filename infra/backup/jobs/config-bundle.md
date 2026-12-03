# infra/backup/jobs/config-bundle.md — the only scope with no personal data

> Status: **method specified, executable not written.** `scripts/backup-run.sh` dispatches to
> `infra/backup/jobs/config.sh`, which does not exist. **[NEEDS-HOST]** to execute.

## Contract

| Field | Value |
| --- | --- |
| Scope | `config` |
| Captures | compose files, collector config, log allowlist, tool allowlist, `pins.lock` |
| Method | versioned bundle (`tar` + zstd) |
| Tools | `tar` |
| Env (names) | *none* |
| Personal data | **no** — the only scope exempt from erasure replay |
| Size floor | 1024 B |
| Window | daily 02:30 UTC |

## What goes in

| Path | Why |
| --- | --- |
| `infra/compose/*.yaml` | the deployment contract the data was written under |
| `infra/observability/alloy/config.alloy` | the collector config in force |
| `infra/observability/allowlist.json` | the log field allowlist in force |
| `infra/docker/pins.lock` | the exact image digests running |
| the agent tool allowlist | which tools the broker permitted |

The point is not disaster recovery of text files — those are in git. The point is **answering
"what was the configuration when this archive was taken?"** A restored database under a different
allowlist, a different tool allowlist or different image digests is not the system that produced
the data. Restore step 9 verifies the bundle renders and that `pins.lock` digests match.

## What must never go in

**No `infra/env/*.env`.** Those are the rendered files holding real values. They are git-ignored
(`.gitignore:7`) for the same reason they are excluded here: a config bundle containing an env
file is a backup of your secrets, encrypted with a key whose whole purpose is to be recoverable
by an operator under stress.

Also excluded: anything under a data volume, any log file, any staging directory.

Only `*.env.example` files — names with empty values — are in scope, and only because they are
already committed.

## Verification

1. `tar` listing parses and contains every expected path.
2. `docker compose config` renders from the bundled compose files (**static render, no daemon
   action, nothing started**).
3. `pins.lock` digests match the digests recorded in the manifest.

A bundle that cannot render is **FAILED** — a config backup you cannot read is a file, not a
backup.

## Memory discipline

A few MB (`../scope.md` §5). Trivial, and it runs third precisely because it is cheap: if the
expensive `objects` pass fails, the config bundle for that day already exists.

## Why it is backed up daily if it rarely changes

So every archive set is self-describing. A `postgres` archive whose matching config bundle is
three weeks stale cannot answer which allowlist was in force. Cheap daily beats clever.

## Logging

`correlation_id`, scope, duration, archive bytes, file count, outcome. The bundle carries no
personal data, so the usual prohibition is easy here — but **never** log a rendered env value,
and never log the contents of a bundled file.

## Related

- [`../scope.md`](../scope.md) · [`../encryption.md`](../encryption.md) · [`../retention.md`](../retention.md)
- [`../restore/runbook.md`](../restore/runbook.md) step 9
- [`../../observability/allowlist.json`](../../observability/allowlist.json) · [`../../docker/pins.lock`](../../docker/pins.lock)
