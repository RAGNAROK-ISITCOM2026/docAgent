# infra/backup/keys.md — custody, rotation, access list, break-glass

> Status: **specified, never exercised.** No key exists on this stack. No rotation has been
> performed and the break-glass procedure has never been rehearsed.
>
> **This file contains no key value, no token, no passphrase and no fingerprint of a real key.**
> Keys are handled by NAME only. A key value never enters this repository, a ticket, a chat, a
> log, a commit, a screenshot, a vendor support case, or shell history.
>
> Referenced as *planned* by [`../../docs/runbooks/13-key-rotation.md`](../../docs/runbooks/13-key-rotation.md);
> that runbook is the procedure, this file is the register and the policy.

## 1. The register

| Key | Name (reference) | Purpose | Where the value lives | Rotation | Status |
| --- | --- | --- | --- | --- | --- |
| Backup content key pair | `BACKUP_KEY_REF` | decrypts archives — **the key that can make data unrecoverable** | external secret store (OpenBao), never on the VPS disk | 12 months, or immediately on suspected exposure | **not created** |
| Backup recipient (public) | `BACKUP_RECIPIENT_REF` | archives are encrypted *to* this; safe to hold on the backup host | secret store; public half may sit in the job environment | with the pair | **not created** |
| Production storage key | `STORAGE_ENCRYPTION_KEY_REF` | object storage at rest. **Must never equal `BACKUP_KEY_REF`** | external secret store | 12 months | **not created** |
| Tinyauth session secret | `TINYAUTH_SESSION_SECRET` | session signing; rotation logs everyone out | secret store | 6 months | **not created** |
| Tenant provider keys | `TENANT_PROVIDER_KEY_REF` | per-tenant LLM provider credential (P1) | secret store, per tenant | per tenant contract | **not created** |

**Outside the repository and outside the database.** No key in a committed env file, no key in a
PostgreSQL table, no key in a compose file, no key baked into an image. `infra/env/*.env` is
git-ignored (`.gitignore:7`) and still must not hold a key value — it holds the **reference name**
that the job resolves at start-up.

## 2. Why the backup key is separated, stated once more

Two keys exist so that one compromise is not two. If the VPS disk and the archives shared a key,
an attacker with the host would own the recovery path as well as the live data, and there would
be nothing left to restore *from*. `scripts/backup-run.sh:406-414` refuses to write an archive
when `BACKUP_KEY_REF == STORAGE_ENCRYPTION_KEY_REF`.

The asymmetry runs the other way too, and it is the dangerous direction: **lose
`BACKUP_KEY_REF` and every archive ever taken becomes noise.** That is why §4 requires escrow
before the first archive, not after the first incident.

## 3. Access list

Access is to the **reference**, not the value, except for the two roles that must decrypt.

| Role | `BACKUP_KEY_REF` | `STORAGE_ENCRYPTION_KEY_REF` | Review cadence |
| --- | --- | --- | --- |
| Platform owner | read + rotate | read + rotate | — |
| Platform operator (on-call) | **break-glass only** (§5) | read | quarterly |
| Backup job service identity | encrypt-only, via `BACKUP_RECIPIENT_REF` | none | quarterly |
| Restore drill service identity | decrypt, **isolated targets only** | none | quarterly |
| `platform_admin` role in the app | **none** | none | — |
| Everyone else | none | none | — |

`platform_admin` has no key access, by the same principle that gives it no tenant content access
by default. A platform role is not a cryptographic role.

**Least privilege in practice:** the backup job can *encrypt* but cannot *decrypt*. It holds the
public recipient only. That means a compromised backup job cannot read its own history.

Every access grant, use and revocation is logged to the audit log with the actor pseudonym and
the key **name**. The value is never logged.

## 4. Escrow — required before the first archive

Because the backup key is the single point of unrecoverability:

1. The key is escrowed in the external secret store with **two independent recovery shares**.
2. Each share is held by a different person; neither share alone reconstructs the key.
3. The escrow is **verified by a rehearsal** — a decrypt of a throwaway test archive using only
   the escrowed shares — and the rehearsal is dated and recorded in §7.
4. **No real document is accepted before step 3 passes.** An unverified escrow is an untested
   backup key, which is the same risk class as no backup at all.

Steps 1–3 require a host and a secret store. **[NEEDS-HOST]**

## 5. Break-glass, with two-person control

Used only when the normal path is unavailable *and* a restore is required.

**Preconditions, all of them:**
- A declared SEV1/SEV2 incident with a ticket id.
- **Two authorised people present**, from the §3 table, neither of whom is the sole holder of
  both escrow shares.
- The target is an **isolated** restore target, proven distinct from live
  (`restore-drill.sh` step `preflight-isolation`).

**Procedure:**
1. Both people record the ticket id, the time, and the key **name** being opened.
2. Shares are combined in the secret store, never on a laptop, never in a shell.
3. The restore proceeds through [`restore/runbook.md`](restore/runbook.md). The erasure replay
   is **not** skippable during break-glass — an emergency does not suspend a subject's erasure.
4. On completion the key is **rotated** (§6) and the old reference retired. A break-glass open
   always ends in a rotation; that is what makes the open safe to perform.
5. Both people sign the entry in §7 and in the incident ticket.

**Never:** a single person opening escrow, a break-glass open to "check something", an open
against a live target, or an open whose rotation is deferred to later.

## 6. Rotation

Full procedure in [`../../docs/runbooks/13-key-rotation.md`](../../docs/runbooks/13-key-rotation.md).
The policy here:

- **Scheduled:** 12 months for backup and storage keys, 6 months for the session secret.
- **Unscheduled, immediately:** suspected exposure in a log, build log, commit, screenshot or
  vendor case; a break-glass open; departure of anyone on the §3 list.
- **Rotation adds a recipient; it does not re-encrypt history.** Old archives stay readable by
  the retiring key until they expire out of the 30-day window
  ([`retention.md`](retention.md)). The retiring key is therefore retained for **at least the
  retention window plus 7 days**, then destroyed — destroying it earlier makes in-window archives
  unrestorable.
- Rotation is complete only when a **restore drill against an archive written with the new key
  passes**. Until then both references are live and the old one is not destroyed.
- The `age` binary must be **pinned in `../docker/pins.lock`** before the first key operation;
  it is not pinned today, and an unpinned crypto tool is an unreviewed crypto tool.

## 7. Log — empty

Append-only. Never edit or delete a row; a removed row is a removed audit trail.

| Date | Action | Key (name) | Operator(s) | Ticket | Outcome |
| --- | --- | --- | --- | --- | --- |
| — | *nothing yet — no key exists* | — | — | — | — |

Escrow rehearsals, rotations and break-glass opens all land here. An unrecorded key operation
did not happen.

## 8. Related

- [`encryption.md`](encryption.md) — algorithm and envelope · [`scope.md`](scope.md) · [`retention.md`](retention.md)
- [`restore/runbook.md`](restore/runbook.md) · [`restore/erasure-replay.md`](restore/erasure-replay.md)
- [`../../docs/runbooks/13-key-rotation.md`](../../docs/runbooks/13-key-rotation.md) — the rotation procedure
- [`../../docs/runbooks/09-log-leak-incident.md`](../../docs/runbooks/09-log-leak-incident.md) — a key seen in a log
- [`../env/ops.env.example`](../env/ops.env.example) — the variable names, with no values
