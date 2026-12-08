# infra/compose/healthchecks.md — probes, timings and startup order

> Status: **specified**, not deployed. No probe has run in its target container image. The Alloy
> Bash probe logic was exercised against a local test HTTP server; the repository has no deployed
> stack, so every other "requires" below remains a request to the image author, not an observation.

## 1. Probe table

| Unit | Probe | Interval | Timeout | Retries | Start period | Worst case to unhealthy |
| --- | --- | --- | --- | --- | --- | --- |
| `edge-auth` | `wget --spider` on `http://127.0.0.1:8080/healthz` | 15s | 5s | 3 | 20s | 65s |
| `tinyauth` | `wget --spider` on `http://127.0.0.1:3000/api/health` — **TODO(probe)** | 15s | 5s | 3 | 15s | 60s |
| `web` | `node -e` HTTP GET `http://127.0.0.1:3000/healthz`, expect 200 | 15s | 5s | 3 | 40s | 85s |
| `api` | `python -c` HTTP GET `http://127.0.0.1:8000/readyz`, expect 200 | 10s | 3s | 3 | 30s | 60s |
| `worker-ocr` | heartbeat file age `< WORKER_HEARTBEAT_MAX_AGE_SECONDS` | 30s | 10s | 3 | 60s | 150s |
| `worker-agent` | heartbeat file age `< WORKER_HEARTBEAT_MAX_AGE_SECONDS` | 30s | 10s | 3 | 60s | 150s |
| `postgres` | `pg_isready -h 127.0.0.1 -U $POSTGRES_USER -d $POSTGRES_DB` | 10s | 5s | 5 | 20s | 70s |
| `redis` | `redis-cli -h 127.0.0.1 ping` piped to `grep -q PONG` | 10s | 3s | 3 | 10s | 40s |
| `rabbitmq` | `rabbitmq-diagnostics -q ping` | 30s | 10s | 5 | 60s | 210s |
| `versitygw` | `nc -z 127.0.0.1 $VGW_HEALTH_PORT` — **TODO(probe)**, see §3 | 15s | 5s | 4 | 20s | 80s |
| `alloy` | Bash TCP request to `/-/ready`; require HTTP 200 | 30s | 5s | 3 | 20s | 110s |
| `qdrant` *(profile)* | Bash TCP request to `/readyz`; require HTTP 200 | 30s | 5s | 3 | 30s | 120s |
| `migrations` | none — one-shot; success is exit code 0 | — | — | — | — | — |
| `obs-external-preflight` | none — one-shot; success is exit code 0 | — | — | — | — | — |

Start periods are deliberately asymmetric. `rabbitmq` gets 60s because an Erlang node boot plus
`vm_memory_high_watermark` evaluation is slow on a shared vCPU; `web` gets 40s because a Next.js
standalone server links its route manifest at start; `api` gets 30s because it declares the
RabbitMQ topology before reporting ready. A start period that is too short produces a restart
loop that looks like a bug in the application.

## 2. Why the probes avoid `curl`

Every container has `read_only: true`, drops all capabilities and runs non-root, and the runtime
stages carry no package manager. Adding `curl` to five images to run a healthcheck widens the
attack surface for no benefit, so each probe uses something the image already needs:

- `api` and `migrations` — the Python interpreter (`python -c`, `urllib.request`). The image's
  own `HEALTHCHECK` probes `/healthz` (liveness, touches nothing); compose overrides it with
  `/readyz` (readiness, touches the stores), because `depends_on` must gate on readiness.
- `web` — the Node runtime (`node -e`, `http.get`).
- `postgres`, `redis`, `rabbitmq` — the store's own client/diagnostic binary.
- `edge-auth`, `versitygw` — BusyBox `wget` / `nc`.
- `qdrant` — `bash`'s `/dev/tcp`, like `alloy`: the pinned v1.15.0 image has neither `wget` nor
  `curl` (verified from its image config, 2026-12-08). `/readyz` needs no API key.
- `alloy` — `/bin/bash`'s `/dev/tcp`; the pinned image does not include `wget`. The `$status`
  shell variable is written as `$$status` in Compose YAML so Compose passes it through unchanged.

### Probe binaries each image must provide — the contract with `infra/docker/`

| Image | Must contain in the **runtime** stage |
| --- | --- |
| `docagent/api` | `python`, plus `alembic` on `PATH` and an `alembic.ini` at the workdir |
| `docagent/web` | `node` |
| `docagent/worker-ocr` | `sh`, `date`, `stat` (coreutils), and a loop that touches `WORKER_HEARTBEAT_PATH` |
| `docagent/worker-agent` | same as `worker-ocr` |
| `docagent/edge-auth-{caddy,nginx}` | BusyBox `wget`; a `/healthz` route on plaintext 8080, unauthenticated, revealing nothing |
| third-party (`tinyauth`, `versitygw`) | `wget` or `nc` — **unverified**; if absent, the probe must be replaced, not dropped |
| `qdrant/qdrant:v1.15.0` | `bash`, `head`, `grep` (Debian bookworm base); probe `/readyz` over Bash `/dev/tcp`, requiring HTTP 200 |
| `grafana/alloy:v1.10.0` | `/bin/bash`; probe its `/-/ready` endpoint over Bash `/dev/tcp`, requiring HTTP 200 |

If a pinned third-party image lacks its probe binary, the fix is a different probe (or an
`api`-side startup check), never `test: ["NONE"]`.

## 3. The VersityGW probe is honestly incomplete

`README.md` asks for a "VersityGW bucket HEAD". An **unauthenticated** HEAD cannot distinguish
*the bucket exists* from *your SigV4 signature was rejected* — both are a 403 — and a healthcheck
cannot hold S3 credentials without putting them on a command line inside the container.

So the split is:

- **Container healthcheck** — a TCP connect. It proves the gateway process is listening, which is
  all `depends_on: service_healthy` actually needs in order to start `api`.
- **Acceptance probe** — a **signed `HEAD` on `S3_BUCKET_DOCUMENTS` and `S3_BUCKET_QUARANTINE`**,
  run by the deploy smoke check with the api identity's credentials. This is the one that proves
  storage works, and a deploy that fails it must roll back to the previous digest.
- **Readiness in `api`** — `api`'s own `/health/ready` performs a signed bucket HEAD on startup
  and reports not-ready on failure. That is what actually gates traffic.

Marked `TODO(probe)` in `compose.yaml`. Not fixed here because the exact flag and port names of
the pinned VersityGW release are unconfirmed offline.

## 4. Worker liveness: the heartbeat contract

Workers serve no HTTP, and "the process is running" is a useless liveness signal for a consumer
wedged on a dead AMQP channel or a page that never finishes. So:

- The worker loop **touches `WORKER_HEARTBEAT_PATH`** (`/scratch/healthz`, inside the tmpfs) at
  the top of every iteration, and at least every 30s while idle.
- The probe compares `stat -c %Y` against `date +%s` and fails above
  `WORKER_HEARTBEAT_MAX_AGE_SECONDS` (default 120).
- The max age must be **greater than** `OCR_MAX_DURATION_SECONDS` for a single page batch, or a
  legitimately long page kills a healthy worker mid-job. Reconcile both numbers in
  [`../capacity/thresholds.md`](../capacity/thresholds.md) whenever either changes.
- The file lives in tmpfs, so it cannot survive a restart and produce a false "healthy".

## 5. Startup order

```
postgres ─healthy─┐
                  ├─> migrations ─completed successfully─┐
redis ────healthy─┤                                      │
rabbitmq ─healthy─┤                                      ├─> api ─healthy─┬─> web ─healthy─┬─> edge-auth
versitygw healthy─┘                                      │                │               │
                                                         └────────────────┤               │
                                                                          ├─> worker-ocr  │
                                                                          └─> worker-agent│
                                                                                          │
alloy (no dependency, deliberately) ──────────────────────────────────────────────────────┘
```

Encoded with `depends_on` + `condition`:

| Service | Waits for |
| --- | --- |
| `migrations` | `postgres` healthy |
| `api` | `migrations` **completed successfully**, `redis` / `rabbitmq` / `versitygw` healthy |
| `web` | `api` healthy |
| `worker-ocr`, `worker-agent` | `api` healthy |
| `tinyauth` | nothing |
| `edge-auth` | `tinyauth`, `web` **and** `api` healthy |
| `alloy` | nothing |
| `alloy` under `obs-external` | `obs-external-preflight` completed successfully |

Two choices worth defending:

- **`api` waits on `migrations` completing, not merely starting.** A schema mismatch must stop
  the deploy, not surface as runtime 500s. `migrations` carries `restart: "no"`: a migration
  replayed by a crash-loop is a hazard, and a failed migration should hold the stack down.
- **`api` does not depend on `alloy`.** Telemetry is fail-open. A collector that cannot start
  must degrade observability, never block document processing. The cost is that the first seconds
  of `api` logs can be dropped; that is the right trade.

`edge-auth` waiting for `tinyauth`, `web` and `api` means a restart produces a short
connection-refused window rather than serving 502s to users with a valid session.

**`tinyauth` is a second container in the `edge-auth` unit**, not a ninth unit: a pinned upstream
image, never published, reachable only through the proxy under `/auth/`. The unit's 192m / 0.25 /
128 budget is *subdivided* — proxy 128m, Tinyauth 64m — not increased. If Tinyauth is down,
forward-auth returns neither 2xx nor 401/302, and both proxy configurations must therefore
**deny**: a broken identity service must not become an open door.

## 6. What a healthcheck here does *not* do

- It is **not** a dependency-liveness check. `api` reporting ready does not mean PostgreSQL is
  still up; that is the alerting layer's job ([`../observability/`](../observability/README.md)).
- It **never** carries a credential on a command line, and it never logs a response body —
  a health response body could contain personal data.
- It is **not** an autoscaler input. There is nothing to scale: this is a single VPS with no
  redundancy and no failover. A VPS reboot is an outage.
- `restart: unless-stopped` restarts an unhealthy-then-exited container; Compose does **not**
  restart a container that is merely unhealthy. Catching a wedged-but-alive worker is the
  heartbeat probe plus an alert, not Compose.

## 7. Acceptance evidence — not yet collected

To be filled in by the first real deploy, in [`../capacity/budget.md`](../capacity/budget.md):
time from `up -d` to all-healthy, per-unit restart count over 24h, flap rate per probe, and
whether any start period needed raising. Until then this table is a design, not a measurement.
