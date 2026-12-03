# infra/backup/jobs/versity-volume.md — the POSIX volume behind VersityGW

> Status: **method specified, executable not written.** `scripts/backup-run.sh` dispatches to
> `infra/backup/jobs/objects.sh`, which does not exist. **[NEEDS-HOST]** to execute.

## Contract

| Field | Value |
| --- | --- |
| Scope | `objects` |
| Captures | originals, rendered pages, OCR artifacts, snapshots, exports |
| Method | volume snapshot, or verified file-level sync |
| Tools | `rsync`, `tar` |
| Env (names) | `S3_ENDPOINT`, `VGW_DATA_ROOT` |
| Personal data | **yes** → erasure replay applies on restore |
| Size floor | 1024 B |
| Window | daily 02:40 UTC (incremental), weekly full — last in the sequence |

## This volume is the single point of failure

The VersityGW *gateway* is stateless; the POSIX volume is not. Losing it loses every original,
every rendered page, every OCR artifact, every snapshot and every export. There is no second
copy on the VPS and no failover. This job is the only thing standing between a disk fault and
total document loss — which is why it is the largest, slowest and most important scope.

## Snapshot vs sync

**Prefer a filesystem snapshot** where the host provides one (LVM, ZFS, btrfs): it is atomic, so
no object can be captured half-written. Snapshot, then archive the snapshot, then release it.

**Fall back to file-level sync** otherwise, with one hard requirement: the sync is **verified**,
not assumed. A plain `rsync` of a tree being written to produces a backup that looks complete and
is not. Verification (below) is what makes the fallback acceptable.

Never back up through the S3 API. Listing a bucket to copy it is slower, spends the gateway's
256 MB budget, and gives no consistency guarantee the filesystem does not already give.

## Memory and CPU discipline

- **No compression** — originals and rendered pages are already compressed; zstd would spend
  0.5 CPU for nothing (`../scope.md` §5).
- `rsync` file-at-a-time, never a whole-tree manifest in memory. Ceiling 256 MB RSS.
- Runs last, so a multi-hour pass cannot delay `postgres`, `tinyauth` or `config`.
- Incremental daily, full weekly: a 50 GB full every night would not finish inside the window
  and would compete with the morning's API traffic.

## Verification

1. **Object count** in the archive equals `object_count` in the manifest.
2. **Per-object checksum** matches the manifest's checksum list — which lives *inside* the
   encrypted archive, never in the plaintext manifest (an object key is a filename, and
   filenames are personal data).

A mismatch in either is **FAILED**, not a warning. An unverified sync is not a backup.

## Restore caution

A full restore needs disk for a **second complete copy** of the tree. Confirm free space before
restore step 6 (`../restore/runbook.md` §6) — the volume that is the single point of failure is
also the one most likely to have no room for its own restore.

## Logging

`correlation_id`, scope, duration, archive bytes, object count, outcome. **Never** an object key,
a bucket path containing a document id, a filename, or a tenant name.

## Related

- [`../scope.md`](../scope.md) · [`../encryption.md`](../encryption.md) · [`../retention.md`](../retention.md)
- [`../restore/runbook.md`](../restore/runbook.md) step 6 · [`../restore/erasure-replay.md`](../restore/erasure-replay.md)
- [`../../compose/volumes.md`](../../compose/volumes.md) — the `versity-data` volume
