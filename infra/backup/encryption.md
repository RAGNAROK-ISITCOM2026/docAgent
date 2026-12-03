# infra/backup/encryption.md — algorithm, envelope format, and the key separation rule

> Status: **specified, never executed.** No archive has been encrypted. No key exists on this
> stack. This file contains **no key value and no key material** — keys appear only by the NAME
> that resolves them from the secret store.
>
> Required by `scripts/backup-run.sh` (`REQUIRED_DOCS`, `:137`). Key custody, rotation and
> break-glass live in [`keys.md`](keys.md); this file is the cryptography.

## 1. The rule that outranks the algorithm

**The backup key is distinct from the production encryption key.** Compromising the live disk or
the object-storage key must not open the archives, and compromising the backup key must not open
live data. `scripts/backup-run.sh:406-414` enforces exactly this, statically, before a byte is
written: `BACKUP_KEY_REF` must be set, and it must **not** be the same reference as
`STORAGE_ENCRYPTION_KEY_REF`. Equal references is a `fail`, not a warning.

This is also the key that can make data **unrecoverable**. Losing the production key costs you
availability; losing the backup key costs you the ability to restore at all. See
[`../../docs/runbooks/13-key-rotation.md`](../../docs/runbooks/13-key-rotation.md) — that file's
point of no return is this key.

## 2. Algorithm

| Layer | Choice | Why |
| --- | --- | --- |
| Content encryption | **AES-256-GCM**, 96-bit random nonce per archive, 128-bit tag | AEAD: integrity comes free, so a truncated or tampered archive fails to decrypt instead of decrypting to garbage. A 96-bit nonce is the GCM-native size; never reuse one. |
| Key wrapping | **X25519 + HKDF-SHA256**, recipient-based envelope (`age` v1 format) | Lets the archive be encrypted to a *public* recipient, so the backup host never holds the decryption key. Rotation adds a recipient instead of re-encrypting history. |
| Archive digest | **SHA-256** over the ciphertext, written to a sidecar `.sha256` | Integrity check *before* decryption, so `archive-integrity` can fail fast without touching the key. |
| Compression | zstd level 3, **before** encryption | Encrypted bytes do not compress. Level 3 is chosen for CPU, not ratio: the job has 0.5 CPU (`scope.md` §5). |

**Order is fixed: compress → encrypt → digest.** Digesting the ciphertext (not the plaintext)
means integrity can be verified by a party who cannot decrypt, which is what the off-VPS
destination is.

**No compression of `objects`.** Already-compressed media gains nothing and costs CPU
(`scope.md` §5).

## 3. Envelope format

One archive per scope per run. Layout under the staging directory:

```
<BACKUP_STAGING_DIR>/<run-id>/
  manifest.json                  # plaintext, no personal data — see §4
  postgres.dump.zst.age          # ciphertext
  postgres.dump.zst.age.sha256   # digest of the line above
  objects.tar.age
  objects.tar.age.sha256
  tinyauth.sqlite.zst.age
  tinyauth.sqlite.zst.age.sha256
  config.tar.zst.age
  config.tar.zst.age.sha256
  qdrant.snapshot.tar.age        # only when the qdrant profile is enabled
  qdrant.snapshot.tar.age.sha256
```

`<run-id>` is `YYYYMMDDTHHMMSSZ-<correlation_id>`. It carries a timestamp and a correlation id
and **nothing else** — no tenant name, no hostname, no subject reference. A directory listing at
the destination must not reveal who the customers are.

### Why the digest is a separate file and not a manifest field

So `archive-integrity` (`restore-drill.sh` step 3) can verify one archive without parsing or
trusting the manifest, and so a corrupted manifest cannot silently invalidate every checksum at
once.

## 4. The manifest

Plaintext on purpose: a restore needs to know what it is restoring *before* it can decrypt
anything. It therefore carries **counts and identifiers only**.

| Field | Example shape | Personal data |
| --- | --- | --- |
| `run_id`, `correlation_id`, `created_at` | opaque id, RFC 3339 | no |
| `scope`, `method`, `tool_versions` | `postgres`, `pg_dump 17.6` | no |
| `archive_bytes`, `archive_sha256` | integer, hex | no |
| `table_count`, `row_count_total` | integer | no |
| `object_count`, `object_bytes_total` | integer | no |
| `point_count_per_collection` | `{"<collection>": 12345}` | no |
| `key_ref` | the **NAME** in `BACKUP_KEY_REF` | no — a name, never a value |
| `erasure_register_high_water` | the register's latest `verified_at` at archive time | no |

**Forbidden in the manifest:** any filename, object key, bucket path containing a document id,
tenant display name, email, subject reference, or SQL text. The per-object checksum list lives
*inside* the encrypted archive, not in the plaintext manifest — an object key is a filename, and
filenames are personal data here.

`erasure_register_high_water` is what makes the replay bounded: it is the watermark
[`restore/erasure-replay.md`](restore/erasure-replay.md) fetches from.

## 5. Variable names

Values are resolved by the job's own secret store and are **never** read, printed, logged or
written to a file by any script in this repository.

| Name | Meaning |
| --- | --- |
| `BACKUP_KEY_REF` | names the backup key pair. **Must differ from `STORAGE_ENCRYPTION_KEY_REF`.** |
| `BACKUP_RECIPIENT_REF` | names the public recipient archives are encrypted *to* |
| `STORAGE_ENCRYPTION_KEY_REF` | the production object-storage key. Named here only to assert the inequality. |
| `BACKUP_DESTINATION_URL` | off-VPS destination; `https` or `ssh`, no userinfo |
| `BACKUP_STAGING_DIR` | staging path, outside the repo and outside the data volume |

`BACKUP_KEY_REF`, `BACKUP_DESTINATION_URL` and `BACKUP_STAGING_DIR` are declared as names with
empty values in [`../env/ops.env.example`](../env/ops.env.example) (`:12-18`);
`STORAGE_ENCRYPTION_KEY_REF` in [`../env/api.env.example`](../env/api.env.example) (`:59`).
**`BACKUP_RECIPIENT_REF` is introduced by this document and is not yet declared in any
`*.env.example`** — add it to `ops.env.example` in the change that implements the jobs, or the
encrypt-only split in [`keys.md`](keys.md) §3 has no variable to carry it.

## 6. Encryption at rest, underneath all of this

Archive encryption does not replace volume encryption. Per the project's fail-closed rule, **no
real document is accepted without verified encryption at rest** on the data volume
(`../compose/volumes.md` §2). Archive encryption protects the copy in flight and at the
destination; volume encryption protects the original. Both, or neither counts. Verifying the
volume is **[NEEDS-HOST]** and is tracked unticked in `../README.md` §4.

## 7. What is NOT claimed

- No archive has been encrypted, decrypted or restored. The algorithm choice is a specification.
- No key has been generated, wrapped, rotated or escrowed.
- The `age` v1 format is named as the envelope contract; the binary is **not pinned** in
  `../docker/pins.lock` yet, and must be before the first run (`keys.md` §6).

## 8. Related

- [`keys.md`](keys.md) — custody, rotation schedule, access list, break-glass
- [`scope.md`](scope.md) — what each archive contains · [`retention.md`](retention.md) — how long it is kept
- [`restore/runbook.md`](restore/runbook.md) · [`restore/erasure-replay.md`](restore/erasure-replay.md)
- [`../../docs/runbooks/13-key-rotation.md`](../../docs/runbooks/13-key-rotation.md)
- [`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) — the backups row
