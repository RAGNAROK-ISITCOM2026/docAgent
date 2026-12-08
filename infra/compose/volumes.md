# infra/compose/volumes.md — named volumes, ownership, encryption and backup

> Status: **specified**, not deployed. No volume exists yet, no encryption has been verified on a
> real host, and **no restore drill has been run**. Do not read the "backup" column as evidence.

## 1. Volumes

| Volume (compose key) | Docker name | Owning unit | Mount point | Holds personal data | Encrypted at rest | Backed up |
| --- | --- | --- | --- | --- | --- | --- |
| `pg-data` | `docagent-pg-data` | `postgres` | `/var/lib/postgresql/data` | **yes** — source of truth | via data-root (§2) | **yes**, encrypted, off-VPS |
| `versity-data` | `docagent-versity-data` | `versitygw` | `/data` | **yes** — document bytes | via data-root (§2) | **yes**, encrypted, off-VPS |
| `rabbit-data` | `docagent-rabbit-data` | `rabbitmq` | `/var/lib/rabbitmq` | no — references only | via data-root (§2) | no (see §4) |
| `tinyauth-db` | `docagent-tinyauth-db` | `tinyauth` | `/var/lib/tinyauth` | **yes** — accounts, sessions | via data-root (§2) | **yes**, encrypted, off-VPS |
| `redis-data` | `docagent-redis-data` | `redis` | `/data` | no — empty by design (§4) | via data-root (§2) | no |
| `caddy-data` | `docagent-caddy-data` | `edge-auth` | `/data` | no — ACME account + certificates | via data-root (§2) | **yes** (private keys) |
| `caddy-config` | `docagent-caddy-config` | `edge-auth` | `/config` | no — autosaved proxy config | via data-root (§2) | no |
| `qdrant-data` *(profile `qdrant`)* | `docagent-qdrant-data` | `qdrant` | `/qdrant/storage` | **yes** — vectors are personal data | via data-root (§2) | **yes**, or rebuildable from `pg-data` (§5) |

No volume is shared between two units. No volume is a bind mount from a sensitive host path.
The only bind mounts in the stack are read-only configuration — the selected proxy's tree
(`apps/edge-auth/caddy/` **or** `apps/edge-auth/nginx/`, never both, since each image contains
only one proxy), `apps/edge-auth/tinyauth/`, and `infra/observability/alloy/config.alloy` — each
declared with `create_host_path: false` so a missing file fails loudly instead of being created
as a directory.

Mounting the proxy tree at `/etc/nginx` **shadows the image's own `/etc/nginx`**, so
`apps/edge-auth/nginx/` must be self-contained: it has to ship whatever `nginx.conf` includes
(`mime.types` in particular) rather than relying on the base layer. Noted for
`apps/edge-auth/`; not verified, because nothing has been built.

## 2. What "encrypted at rest" actually means here

There is **no per-volume encryption**. Every `local` volume lives under the Docker data root, so
encryption is a property of the underlying block device: the VPS disk (or a dedicated partition)
is **LUKS/dm-crypt** encrypted and the Docker data root sits on it.

Consequences an operator must accept:

- The key is unlocked at boot. A running VPS has the data in the clear to anyone with root; disk
  encryption protects against disk seizure, snapshot leakage and provider-side disposal, **not**
  against host compromise.
- If the data root is *not* on the encrypted device, every row in the table above is false.
  Verifying this is a P0 gate: **without verified encryption at rest, no real document is
  accepted** — the platform stays on synthetic fixtures.
- Verification is `scripts/vps-capacity-probe`'s sibling check, and it is **not yet run**.

## 3. Volume ownership and the non-root containers

Every container runs non-root with all capabilities dropped, so no entrypoint can `chown` a
volume at startup. Docker initializes a fresh named volume from the image's mount-point contents
**and ownership**, which is what makes this work for the pinned images: `postgres` (uid 70),
`redis` (999), `rabbitmq` (999). `versity-data` is marked `TODO(verify)` in compose.yaml because
that image's uid is not confirmed offline; if it is root, the operator must pre-create the volume
with the right ownership before first start, and the runbook must say so.

`qdrant-data` is that case, verified 2026-12-08 against the pinned v1.15.0 image config: the image
runs as root and does not create `/qdrant/storage`, so a fresh volume is root-owned and Qdrant,
running as 10007, cannot write it. Once, before the first start (rootless Docker: container root
is the runner user, so no host `sudo` is involved):

```sh
docker volume create docagent-qdrant-data
docker run --rm --user 0:0 --network none --entrypoint chown \
  -v docagent-qdrant-data:/qdrant/storage \
  qdrant/qdrant:v1.15.0@sha256:709bd2656bb929b745a956260f61a6395d09f8eed72c5bf2131985ae70f95974 \
  10007:10007 /qdrant/storage
```

Compose then warns that the volume "already exists but was not created by Docker Compose" and uses
it. `versity-data` was fixed the same way on the VPS (chown to 10006).

## 4. The two volumes that are deliberately not backed up

- **`rabbit-data`** — RabbitMQ carries *references* (`tenant_id`, `document_id`, `version_id`,
  `object_ref`, `job_id`, `run_id`, `correlation_id`), never document content. A lost queue
  means jobs are re-enqueued from PostgreSQL, which is the source of truth. Backing it up would
  add a store to the retention table for no recovery benefit. The DLQ is the exception worth
  watching: a growing DLQ is an alert, not a backup problem.
- **`redis-data`** — Redis is **cache only**: `--save ""` and `--appendonly no`, so this volume
  stays empty. It is mounted anyway so that an operator who ever enables RDB writes to a volume
  instead of growing the container's writable layer underneath a `read_only: true` rootfs. If
  persistence is ever switched on, Redis holds personal data and this row changes in the same
  change as the retention and erasure tables.

## 5. Retention, erasure and the backup register

Every volume holding personal data must appear in the retention and erasure tables in
[`../../db/`](../../db/README.md). Specifically:

- `pg-data` — the register itself; erasure is a transaction, not a file deletion.
- `versity-data` — erasure must delete the object **and** every version of it; a pointer removed
  from PostgreSQL while bytes remain is not erasure.
- `tinyauth-db` — accounts and sessions; erasing a user means this store too. Rotating
  `TINYAUTH_SESSION_SECRET` invalidates every session, which is the revocation lever.
- `qdrant-data` — **vectors are personal data**. Same ACL, same retention, same erasure as the
  document they came from. Qdrant is never the source of truth for ACL or versions, so the safe
  erasure path is: delete in PostgreSQL, delete the points, then re-verify absence by query. If
  Qdrant is treated as fully rebuildable from `pg-data`, say so explicitly and skip its backup —
  but then a rebuild must be timed and documented, not assumed.

**The erasure register is kept separately from the backups and replayed against any backup before
it returns to service.** A restored `versity-data` that resurrects an erased document is a breach.
That replay, like the restore itself, is owned by [`../backup/`](../backup/README.md) and has
**not been tested**.

Never report "erased" without proof. A failed store leaves the request open and access blocked.

## 6. tmpfs scratch (not volumes, listed so the memory maths is visible)

tmpfs pages are charged to the **container's memory cgroup**, so every size below is spent out of
that unit's `mem_limit`. This is the single most commonly missed line in the capacity budget.

| Unit | tmpfs mounts | Total | Share of `mem_limit` |
| --- | --- | --- | --- |
| `edge-auth` | `/tmp` 16m, `/run` 8m, `/var/run` 8m, `/var/cache/nginx` 16m | 48m | 48 / 128 |
| `tinyauth` | `/tmp` 8m | 8m | 8 / 64 |
| `web` | `/tmp` 64m | 64m | 64 / 768 |
| `api` | `/tmp` 128m | 128m | 128 / 1280 |
| `worker-ocr` | `/tmp` 64m, `/scratch` 448m | 512m | 512 / 1536 — leaves ~1024m of heap |
| `worker-agent` | `/tmp` 32m, `/scratch` 32m | 64m | 64 / 1536 |
| `postgres` | `/tmp` 64m, `/var/run/postgresql` 16m | 80m | 80 / 1024 |
| `redis` | `/tmp` 16m | 16m | 16 / 192 |
| `rabbitmq` | `/tmp` 32m, `/etc/rabbitmq` 8m | 40m | 40 / 384 |
| `versitygw` | `/tmp` 32m | 32m | 32 / 256 |
| `alloy` | `/tmp` 16m, `/var/lib/alloy/data` 64m | 80m | 80 / 192 |
| `qdrant` *(profile)* | `/tmp` 32m, `/qdrant/snapshots` 32m | 64m | 64 / 768 |

All scratch tmpfs are `noexec,nosuid,nodev`. Every OCR intermediate — rendered pages, crops,
temporary PDFs — lands in `worker-ocr`'s tmpfs and is destroyed with the container. Nothing
persists in a container layer, which is what `read_only: true` guarantees.

**Known risk.** `noexec` on `/tmp` and `/scratch` will break a native runtime that extracts
shared objects into a temporary directory — a real possibility for the OCR stack. The fix is a
dedicated, narrowly scoped non-`noexec` tmpfs (for example `/opt/ocr-runtime-cache`), **not**
removing `noexec` from the scratch mounts. This has not been tested because no image exists yet.
