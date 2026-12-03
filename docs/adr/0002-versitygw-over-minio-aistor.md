# 0002 - VersityGW over MinIO/AIStor
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, infra-ops, security reviewer, privacy officer
Spec sections: 00, 01, 09, 11
Phase: P0

## Context

Spec section 09 names the object store and closes the question in the same breath: *"La passerelle
VersityGW est le choix du fichier source. Les anciens choix MinIO/AIStor ne sont pas substitués
ici."* The section 01 diagram repeats it as *"aucun Kev / Laya"*, pairing it with the identity
choice in [`0001-tinyauth-over-keycloak.md`](0001-tinyauth-over-keycloak.md).

VersityGW is an S3-compatible gateway over a POSIX filesystem. That shape matters on this host:
section 11 budgets it as *"Gateway sur volume POSIX persistant"* and immediately flags the risk it
creates — *"Volume unique = point de défaillance ; backup/restore testés"*. The gateway keeps no
separate object database of its own; the bytes are files on a volume, which means the recovery story
is a filesystem recovery story and the backup story is a filesystem backup story.

What it holds, per section 09, is every heavy artefact: originals, rendered pages, OCR artefacts,
export files and object snapshots. What it must never hold is business workflow state as the only
copy — that belongs to PostgreSQL
([`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md)).

Nothing here is *deployed*. What exists in the repository is the deployment and operational
contract: the data-services unit in [`../../infra/compose/`](../../infra/compose/), the backup and
restore procedure in [`../../infra/backup/README.md`](../../infra/backup/README.md), and the restore
drill script [`../../scripts/restore-drill.sh`](../../scripts/restore-drill.sh).

## Decision

DocAgent stores originals, rendered pages, OCR artefacts, snapshots and exports in VersityGW as an
S3-compatible gateway over a persistent POSIX volume, and does not substitute MinIO or AIStor for it.

## Options rejected

- **MinIO / AIStor** — explicitly removed by the source for this variant. Beyond that, the
  licensing and packaging of the MinIO lineage has moved more than once, which is a poor property
  for the one component that holds the only copy of a tenant's documents, and the erasure obligation
  in section 08A-G (*"Suppression de toutes les versions"*) is easier to prove against a filesystem
  tree than against an opaque object backend.
- **A cloud object store (S3, R2, or equivalent)** — would move document bytes off the VPS and
  therefore add a sub-processor, a documented region and a transfer analysis under section 08A-D,
  before the first real document. Section 09 does allow storage to be externalised later, but
  section 10 gates it: *"stockage ou backup hors VPS : DPA signé, région documentée et validée,
  chiffrement, accès restreint et effacement prouvé avant activation."* That is a different ADR,
  with that work done first.
- **Plain filesystem access with no S3 API** — would couple the API, the OCR worker and the export
  worker to a shared host path, losing the signed-URL and versioned-object semantics the export
  contract in section 12 depends on (*"lien de téléchargement temporaire : durée courte, lié à
  l'utilisateur, révocable"*), and losing the ability to move to a different S3 implementation
  without touching application code.
- **Storing document bytes in PostgreSQL as large objects** — section 09 forbids it in the "do not
  store here" column for PostgreSQL (*"PDF/images binaires ni cache éphémère"*), and it would put
  OCR-sized payloads through the connection pool the capacity policy is trying to keep small.

## Consequences

**Easier.** The storage layer speaks S3, so the OCR worker, the export worker and the API all use
one object adapter, and swapping the implementation later is an infrastructure change rather than an
application rewrite. Erasure is inspectable: deleting every version of a document is a set of object
deletions that can be listed and re-run, which is what section 08A-G requires (*"idempotente et
relancée"*).

**Harder.** The single POSIX volume is a single point of failure, and the gateway does not replicate
for us. Until a restore has actually been performed and timed, the durability of every document in
the system is an assumption. Capacity is also now a disk question as much as a RAM question:
originals plus rendered pages plus OCR artefacts plus exports plus snapshots is several multiples of
the uploaded bytes.

**Must now be watched.**
- Disk headroom on the object volume, tracked in
  [`../../infra/capacity/thresholds.md`](../../infra/capacity/thresholds.md) with observed values in
  [`../../infra/capacity/probe-log.md`](../../infra/capacity/probe-log.md).
- Backup freshness and, more importantly, **restore success** — an untested backup is not a backup.
  [`../../scripts/restore-drill.sh`](../../scripts/restore-drill.sh) and
  [`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md).
- Export lifetime and link revocation: the retention table caps the export file at 7 days and the
  signed link at 15 minutes.
- Encryption at rest on the volume, and a **separate** key for the backups, per section 09. Section
  09 is categorical: *"Sans chiffrement au repos vérifié, pas de document réel."*

## Compliance impact

VersityGW holds document content, which is the most sensitive category in the system. It is named in
the retention table (originals and artefacts follow the document's tenant-defined period; exports 7
days, link 15 minutes) and in the erasure table (*"Suppression de toutes les versions : originaux,
pages, artefacts OCR, snapshots et exports ; liens révoqués"*). See
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

Because the gateway runs on the same VPS, this decision adds **no sub-processor and no international
transfer**, and triggers no DPIA screening change. The backup destination is a separate question: if
backups leave the VPS, that is a sub-processor with a region, a DPA, encryption and proven erasure,
and it needs its own record — the same gate section 10 applies to externalised observability in
[`0018-externalise-observability-stack-deferred.md`](0018-externalise-observability-stack-deferred.md).

Two obligations are **not met by storage configuration alone** and are recorded here so they are not
mistaken for solved: a backup retained on a 30-day rolling window still contains documents an
erasure request has already removed from the active stores, so section 08A-G requires the erasure
register to be kept separately and **replayed before any restored copy is returned to service**; and
an export already downloaded by a recipient is covered by the Article 19 notification duty, not by
deleting the object.

## Verification

- [`../../infra/backup/README.md`](../../infra/backup/README.md) — what is backed up, with which key,
  and where.
- [`../../scripts/restore-drill.sh`](../../scripts/restore-drill.sh) and
  [`../runbooks/02-restore-from-backup.md`](../runbooks/02-restore-from-backup.md) — the drill that
  turns the backup from a hope into a measurement, with its date recorded.
- [`../../scripts/erasure-e2e-test.sh`](../../scripts/erasure-e2e-test.sh) — the end-to-end erasure
  test required by the Definition of Done: no trace of the test document in any active store.
- [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md) — the per-store erasure checklist the
  object store must satisfy.

## Related

- [`0010-postgresql-as-single-source-of-truth.md`](0010-postgresql-as-single-source-of-truth.md) —
  why workflow state does not live in the object store
- [`0006-redis-is-cache-only.md`](0006-redis-is-cache-only.md) — the companion rule for the cache
- [`../../db/README.md`](../../db/README.md) — store roles and encryption
- [`../compliance/README.md`](../compliance/README.md) — retention, erasure and transfers (spec 08A)
