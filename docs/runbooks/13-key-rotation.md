# 13 - Key rotation
Status: untested
Severity: SEV2

> Deployment unit: all (per key)
> Spec sections: 08A, 09, 11
> Phase: P0 (disk-encryption and backup keys), P1 (per-tenant provider keys)

**State: written, never executed.** No key exists on this stack yet: `infra/backup/keys.md` and
`infra/backup/encryption.md` are *planned*, the break-glass procedure has never been rehearsed, and
no rotation has been performed. Severity is **SEV1** when the rotation is a response to a suspected
compromise.

Two rules govern every step. **First: this runbook never prints, echoes, copies or pastes a key
value.** Keys are handled by **NAME** — `BACKUP_KEY_REF`, `TENANT_PROVIDER_KEY_REF`,
`TINYAUTH_SESSION_SECRET` — and values move between the secret store and the host only, never
through a ticket, a chat, a log, a commit, or your shell history.

**Second: the backups key is the one that can make data unrecoverable.** Rotate it wrongly and you
do not lose availability for an hour; you lose the ability to restore at all. That is this file's
point of no return.

## Symptoms

Use this when:

- A scheduled rotation is due (per `infra/backup/keys.md` once written).
- A key or token is suspected exposed — in a log ([`09-log-leak-incident.md`](09-log-leak-incident.md)),
  in a build log, in a commit, in a screenshot, or in a vendor support case.
- `scripts/provider-registry-verify.sh` reports the **`key material`** gate: a field holding
  anything but an `UPPER_SNAKE_CASE` secret name, or **any secret-shaped string anywhere in the
  snapshot**. It reports the JSON path and field name and **never prints the value** — do the same.
- An operator with key access leaves, or a `platform_admin` exception expires.
- A fork pull request executed on the self-hosted runner — assume the runner credential leaked
  ([`15-ci-cd-and-self-hosted-runner.md`](15-ci-cd-and-self-hosted-runner.md)).

## Impact

| Key, by NAME | Rotating it costs | The trap |
| --- | --- | --- |
| `TENANT_PROVIDER_KEY_REF` (per tenant, mode A/B) | agent runs fail until the new key is in place | the key belongs to the **tenant**; the operator cannot mint it |
| Platform provider key (mode C) | every mode C tenant | requires `platform_key_enabled` true and a DPA |
| `TINYAUTH_SESSION_SECRET` | **every session is invalidated**; everyone re-authenticates | do it deliberately, not during an incident you are investigating with a session |
| Data-store credentials (`DATABASE_URL`, `REDIS_URL`, `RABBITMQ_URL`, S3) | a restart of the units that hold them | rotate the store and the clients in one window, or you get a partial outage |
| Disk-encryption key | the volumes must be re-keyed; a window with the data at rest unavailable | **no verified encryption at rest → no real documents**; verify after, not before |
| `BACKUP_KEY_REF` | nothing immediately | **old archives stay encrypted with the old key.** Destroying it destroys the restore path |
| Runner registration token | CI only; never the stack | short-lived; it is pasted at a prompt and never stored |

The backup key is **distinct from the production key by requirement**: compromising the live disk
key must not open the archives. That separation is also why rotating one does not rotate the other,
and why the two rotations have different safe orders.

## Checks

Read-only and ordered. Nothing is rotated before step 6.

1. **Name the key and its scope.** Which NAME, which unit(s) read it, which tenant(s) it affects,
   and where custody lives (outside the repository, outside the database).
2. **Decide whether this is scheduled or a compromise.** A compromise changes the order: revoke
   first, availability second. A scheduled rotation does the opposite.
3. **Confirm there is no key material in the repository.** A real secret inside the repo is a
   stop-the-line event: remove it, **then rotate everything it contained.**
   ```
   git status --short                         # no .env file should appear
   scripts/ci-verify-env-examples.sh --json   # examples carry NAMES, never values
   scripts/ci-verify-hardening.sh --json
   ```
4. **For a provider key, verify the registry holds only a NAME.**
   ```
   scripts/provider-registry-verify.sh --from-db --json
   scripts/provider-registry-verify.sh --list-fields
   ```
   The `key material` gate must pass.
5. **For the backup key, inventory what the old key still protects.** This is the check that
   prevents the irreversible mistake. Retention is a **30-day rolling window**, so archives
   encrypted with the old key exist for up to 30 days after rotation.
   ```
   scripts/backup-run.sh --list-scopes --json
   scripts/backup-run.sh --scope all --plan --json
   ```
   Record the newest and oldest archive set still encrypted with the outgoing key, and the date
   the last of them expires.
6. **Confirm the restore path works with the key you have now**, before changing anything. A
   rotation performed on top of a broken restore path hides two faults at once.
   ```
   scripts/restore-drill.sh --target <isolated> --plan --json
   ```
7. **Confirm custody and two-person control.** Key access is a restricted, reviewed list; the
   break-glass procedure is two-person. If you are rotating alone, stop and get the second person.

## Actions

Smallest reversible step first. Pick the sub-procedure; do not improvise across them.

### A. Provider key (per tenant)

1. The **tenant** issues the new key at the provider and places it in the secret store under the
   same NAME. The operator never sees the value.
2. Restart `worker-agent` to pick it up; expected observation: a synthetic run succeeds, and the
   LLM span shows no auth error code.
3. The tenant revokes the old key **at the provider** — that is the only revocation that matters.
4. Confirm the registry is unchanged except `verification_date`/`verification_source` if the record
   was re-verified. Do **not** set `fallback_to` to cover the gap: no silent fallback
   ([`07-llm-provider-outage.md`](07-llm-provider-outage.md)).

### B. Session secret

1. Announce the re-authentication window; it logs everyone out.
2. Replace `TINYAUTH_SESSION_SECRET` in the env file **outside the repository**, restart the
   `edge-auth` unit. Expected observation: existing sessions are refused, a fresh login succeeds,
   and `scripts/smoke-test.sh --json` passes — including that a forged `Remote-User` /
   `Remote-Groups` request on the protected route is **denied**.

### C. Store credentials

1. Create the new credential alongside the old one so both are valid.
2. Update the env files for `api`, `worker-ocr`, `worker-agent`, `migrations`; restart them.
   Expected observation: pool counts recover and `scripts/smoke-test.sh --json` passes.
3. Only then remove the old credential at the store. Overlap first, revoke second.

### D. Disk-encryption key

1. Schedule a maintenance window; this is not an on-call action.
2. Re-key the volumes per the host's encryption procedure, with the stack stopped.
3. **Verify encryption at rest afterwards and record the evidence.** Fail closed: without verified
   encryption at rest, the platform does not accept real documents.

### E. Backup key — the careful one

1. **Generate the new key and start writing new archives with it.** Keep the old key in custody.
   ```
   scripts/backup-run.sh --scope all --target <name> --yes --correlation-id <id>
   ```
   Expected observation: the run manifest records success per scope, and each archive verifies —
   the `postgres` verification decrypts to a stream, runs `pg_restore --list` and compares the
   table count to the manifest.
2. **Prove you can restore an archive written with the new key**, on an isolated target:
   ```
   scripts/restore-drill.sh --target <isolated> --operator <role-label> --yes \
     --archive-set <new-id> --correlation-id <id>
   ```
   Remember this includes `erasure-register-fetch`, `erasure-replay` and
   `erasure-replay-verify` — the replay is mandatory even in a drill
   ([`02-restore-from-backup.md`](02-restore-from-backup.md)).
3. **Keep the old key in custody until the last archive encrypted with it has expired** out of the
   30-day window, or has been re-encrypted. Write the expiry date into the rotation record.
4. **Only after that date, retire the old key** — and even then, retire it to the documented
   custody end-state rather than destroying it on the spot.

### Always

- Never log, echo, print or paste a key value. Never put one in a commit, a ticket, or a chat.
- Never reuse the production key for backups, or vice versa.
- Never rotate a key to "fix" an unrelated fault; a rotation is a change with its own blast radius.

## Rollback

| Sub-procedure | How to undo |
| --- | --- |
| A | The tenant re-issues; the old key is already revoked at the provider and cannot be restored |
| B | Restore the previous secret and restart `edge-auth`; sessions issued in between are invalidated again |
| C | Both credentials are valid during the overlap, so revert the env files and restart. After step C3, the old credential is gone |
| D | Re-key back, with the stack stopped. Only possible while both keys are in custody |
| E | Keep writing with the old key and re-verify a restore. Only possible **while the old key still exists** |

**Point of no return: destroying or losing the old backup key before the last archive encrypted
with it has expired or been re-encrypted.** Those archives become permanently undecryptable, the
restore path for that window disappears, and an availability breach is one hardware fault away
([`11-data-breach-response.md`](11-data-breach-response.md)). The 30-day rolling window is the
minimum custody period, and the dated restore drill from step E2 is the only evidence that the new
key actually works.

Secondary points of no return: revoking a provider key at the provider (only the tenant can
re-issue); removing the old store credential at the store (step C3); and re-keying a volume
without the previous key still in custody.

## Escalation

| Trigger | Call | Hand over |
| --- | --- | --- |
| A key value appeared in a log, a commit, a ticket or a build output | security, **SEV1** | the key **NAME** and where it appeared — never the value; rotate immediately |
| `key material` gate reports a secret-shaped string | security, SEV1 | the JSON path and field name from the gate output |
| The old backup key cannot be found while archives still depend on it | platform owner + DPO, **SEV1** | affected archive sets and their expiry dates; this is a restore-capability loss |
| A restore with the new key fails | platform owner, SEV1 | keep the old key; do not proceed with the rotation |
| Encryption at rest cannot be verified after a re-key | platform owner + DPO, SEV1 | fail closed: no real documents until verified |
| Runner credential compromise | security, SEV1 | assume the VPS is compromised; `15-ci-cd-and-self-hosted-runner.md` |
| Break-glass access needed | platform owner + a second authorised role | two-person control; record both identities and the reason |
| A tenant cannot or will not rotate an exposed provider key | `tenant_admin` + DPO | an exposed key is a breach of their corpus; deactivation may be the only control |

Order of escalation: [`00-escalation-and-oncall.md`](00-escalation-and-oncall.md).

## Evidence to keep

- Key **NAME**, scope, reason (scheduled / suspected compromise), authorising role, and the two
  people present for a break-glass.
- Rotation timeline in UTC: new key in place, clients restarted, old key revoked or retired.
- **For the backup key**: the archive sets still protected by the old key, the expiry date of the
  last one, and the date the old key was retired.
- The restore drill that proved the new key works: `scripts/restore-drill.sh --json`, duration,
  and the drill-log entry.
- `scripts/backup-run.sh --json` run manifests for the first archives under the new key.
- `scripts/smoke-test.sh --json`, `scripts/provider-registry-verify.sh --json`,
  `scripts/ci-verify-env-examples.sh --json` after the rotation.
- For a compromise: where the value appeared, the window of exposure, and the breach assessment
  reference.
- Encryption-at-rest verification evidence after a disk re-key.

Retention: 12 months for the rotation record; the backup-key custody record is kept for the life of
the archives it protects plus the retention window. **NAMES, dates, identifiers and outcomes only
— never a key value, not even a truncated one, and not even a fingerprint pasted "for
convenience".**
