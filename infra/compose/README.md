# infra/compose — The 6-8 deployment units and how they are composed

> Deployment unit: n-a (defines all of them)
> Spec sections: 02A, 09, 10, 11
> Phase: P0 (web, edge-auth, api, worker-ocr, data), P1 (worker-agent), P2 (qdrant profile)

## 0. Specified vs deployed — read this first

**Everything in this folder is *specified*. Nothing is *deployed*.**

The repository is pre-code: there is no application source, no `pyproject.toml`, no
`package.json`, and no built image. `compose.yaml` is therefore a **contract that the images must
satisfy**, not a description of a running system.

What has actually been verified, and how:

| Claim | Status |
| --- | --- |
| The seven compose files parse and merge | **verified** — `docker compose config` (v5.8.1) on three merge combinations: base+observability+prod, base+observability+dev, and all overlays with all three profiles enabled. Re-run after the `tinyauth` split. |
| Exactly one `ports:` entry exists, on `edge-auth` | **verified** by `jq` against the merged JSON, including the dev merge |
| No Docker socket, no sensitive host mount, no `privileged`, no `cap_add`, no moving tag | **verified** by `jq` against the merged JSON |
| Every service has `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, `mem_limit`, `cpus`, `pids_limit` | **verified** by `jq` (prod merge; dev deliberately relaxes `read_only` on four units) |
| `env/*.env.example` contain no values | **verified** — no line matches `^[A-Z_]+=.+` |
| Any healthcheck passes | **NOT verified.** No probe has ever run. No image exists. |
| The stack starts, or fits in 8 GB | **NOT verified.** The stack has never been started. `scripts/vps-capacity-probe` and `scripts/ocr-benchmark` have not been run. |
| Encryption at rest, restore drill, erasure replay | **NOT verified.** See [`volumes.md`](./volumes.md) section 2 and [`../backup/`](../backup/README.md). |

The validation ran against a copy of the files in a scratch directory with empty env files and
placeholder digests. It proves the YAML and the merge semantics are correct. It proves nothing
about the application.

## 1. Responsibility

This folder composes DocAgent's 14 logical services into **6 to 8 deployment units** on one VPS.
Service boundaries are modules and permissions in the code, not necessarily containers: grouping
several domains in one FastAPI process is deliberate, to avoid network and memory overhead. A
service is extracted only when it has an independent need for scaling, security, availability or
release cadence.

**Owns**
- The unit list and what each unit contains.
- Per-unit memory, CPU and PID limits that fit the 8 GB / 4 vCPU budget.
- The private network topology; only `edge-auth` publishes a port.
- Healthchecks, restart policy, named volumes, startup order.
- Compose profiles and overrides for optional units.
- `../env/*.env.example` (variable **names**) and `../capacity/` (the arithmetic).

**Does not own**
- The capacity numbers themselves — [`../README.md`](../README.md).
- Image contents, Dockerfiles and base-image pins — [`../docker/`](../docker/README.md).
- Proxy and Tinyauth configuration — `../../apps/edge-auth/`.
- The Alloy pipeline, dashboards and alert rules — [`../observability/`](../observability/README.md).
- Schema and migration contents — [`../../db/`](../../db/README.md).
- Host firewall rules and daemon configuration — `../../docs/runbooks/`.

## 2. Planned structure

```
infra/compose/
  README.md                       # this file
  compose.yaml                    # base: edge-auth, web, api, migrations, worker-ocr,
                                  #       worker-agent, postgres, redis, rabbitmq, versitygw
  compose.observability.yaml      # alloy collector on-VPS; always in the invocation
  compose.qdrant.yaml             # profile: qdrant — P2 only, after a benchmark and a re-budget
  compose.github-docs.yaml        # profile: github-docs — P3, read-only, off by default
  compose.obs-external.yaml       # profile: obs-external — ships telemetry off-VPS, gated
  compose.dev.yaml                # override: bind mounts, relaxed limits, synthetic fixtures
  compose.it.yaml                 # override: ephemeral, port-isolated integration stack (2.1)
  compose.prod.yaml               # override: image digests, rotation, strict posture
  networks.md                     # network matrix, egress per unit, the CI assertions
  volumes.md                      # named volumes: owner, encryption, backup, tmpfs budget
  healthchecks.md                 # probe, timings and startup order per unit
```

Siblings created in the same change:

```
infra/env/        api · worker-ocr · worker-agent · web · edge-auth · data · observability
                  (*.env.example — NAMES ONLY)
infra/capacity/   budget.md · thresholds.md
```

### 2.1 The integration-test overlay (`compose.it.yaml`)

Consumed by `scripts/test-integration.sh`, which layers it on `compose.yaml` under a unique
project name (`docagent-it-<pid>-<epoch>`) and tears the result down with
`down --remove-orphans --volumes` on every exit path. The overlay exists so that destructive
teardown is provably safe while a dev or prod stack keeps running on the same host.

Four isolations, verified by rendering `compose.yaml + compose.it.yaml`:

| Axis | Base stack | Overlay |
|---|---|---|
| Project | `docagent` | `name: docagent-it` floor, so a forgotten `-p` cannot resolve to `docagent` |
| Ports | `edge-auth` publishes host `443`/`80` | **nothing published** — `edge-auth`, `tinyauth` and `web` move to the `edge` profile and are not started |
| Volumes | `docagent-pg-data`, … | every data mount becomes `tmpfs`; the render declares **no named volume at all**, and the surviving `edge`-profile names are re-prefixed via `DOCAGENT_IT_VOLUME_PREFIX` |
| Networks | fixed `name:` + fixed `172.27–172.29` subnets | re-prefixed names, `/27` subnets in `172.30.240.0/24`, overridable per run |

Two mechanics drive those choices, both consequences of how Compose merges files:

- `ports:` is **concatenated** across files, never replaced. An overlay therefore cannot withdraw
  a published port; moving the publishing unit into an unselected profile is the only way. The
  default render contains 8 services and zero `ports:` entries.
- the top-level `tmpfs:` key is **also** concatenated, so the base `/scratch=448m` and `/tmp`
  sizes cannot be shrunk from here without creating a duplicate mount at the same target. The
  `worker-ocr` limit is budgeted around that: 512m of its 704m is inherited tmpfs. Data
  directories are replaced instead through `volumes:`, which Compose merges **by target**.

Nothing is relaxed. `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, the non-root `user:`,
explicit `mem_limit`/`cpus`/`pids_limit`, no Docker socket and no host mount all hold on all 8
services. Two controls are *tightened*: `docagent-egress` becomes `internal: true` and
`PROVIDER_EGRESS_ALLOWLIST` is emptied, so an integration run cannot reach a real LLM provider,
antivirus or OTLP endpoint — fail-closed quarantine is the expected outcome, not a defect.
`OCR_CONCURRENCY=1` is restated rather than inherited. Because the hardening block is restated
per service, the overlay is still correct if layered on `compose.dev.yaml` (it undoes
`read_only: false`); it is **never** combined with `compose.prod.yaml`.

Disposability: PostgreSQL's data directory is a 256m `tmpfs`, so `initdb` reruns per start and
every run begins on a provably empty database — which is what the erasure assertions need.
`fsync`/`full_page_writes`/`synchronous_commit` are off **only** because that directory is
destroyed at teardown; the `log_*` privacy flags are re-declared byte-for-byte from
`compose.yaml` (because `command:` is replaced, not merged) and are not optional. Healthcheck
intervals are 3–10s, `stop_grace_period` is 5s, `restart: "no"` lets a crash fail the gate
instead of looping, and `json-file` logging is capped at 4m × 2 so a looping suite cannot fill
the disk. No backup wiring.

Assumed budget: **~2.9 GB steady state** across api 512m, worker-ocr 704m, worker-agent 320m,
postgres 640m, rabbitmq 320m, versitygw 256m, redis 128m (plus a one-shot `migrations` 512m that
completes before api starts) — under half of prod's ~6.4 GB, leaving ≥ 1 GB free beside a mostly
idle dev stack on 8 GB. Running it beside a **full** dev stack is not budgeted: stop dev's
`web`/`api`/`worker-*` first. Enabling `--profile edge` is also outside the IT budget — those
three units keep their base limits and would re-publish host `443`/`80`, defeating the isolation.

Known gaps, not yet closed:

- `scripts/ci-verify-hardening.sh` does **not** render this overlay: its file list and
  `render_all` labels are hardcoded and omit `compose.it.yaml`. Adding an `it::compose.yaml
  compose.it.yaml` label would exercise it; its assertions pass today when run by hand.
- `scripts/test-integration.sh` curls `$API_BASE_URL/readyz` **from the host**, and its usage
  text claims "the ephemeral overlay owns the published port". Nothing is published here, by
  design — only `edge-auth` may publish, and only `443`/`80` (`compose-ports-edge-only`), so a
  published `api` port would fail the hardening gate. The readiness proof needs to run inside the
  network (`compose exec api …`), or the suites need to run as a container on
  `docagent-internal`. Until then `--api-base-url` has no reachable value.

## 3. Interfaces & contracts

### 3.1 Units and contents (spec 02A)

| Unit | Compose service(s) | Contains | Why grouped |
| --- | --- | --- | --- |
| `web` | `web` | Next.js app + BFF | UI and server-side session only |
| `edge-auth` | `edge-auth`, `tinyauth` | Reverse proxy + Tinyauth | Network boundary and identity; strips client `Remote-*` headers |
| `api` | `api`, `migrations` | FastAPI, Document Service, Privacy Service, ACL, WebSocket/AG-UI, LLM adapter | Avoid network and memory overhead; independent modules in code |
| `worker-ocr` | `worker-ocr` | LiteParse + OCRia-nano-1 | Isolate the CPU/RAM peak, one task at a time |
| `worker-agent` | `worker-agent`, `worker-export` | LangGraph + agents + retrieval; report export renderer | Async processing, own concurrency limits and tool allowlist |
| data | `postgres`, `redis`, `rabbitmq`, `versitygw` | Persistent stores and private queues | One trust zone, one network, no egress |
| observability | `alloy` | Alloy collector (Grafana/Loki/Prometheus external at start) | Keep memory headroom |
| `qdrant` *(optional)* | `qdrant` | Qdrant | In the ci-cd deploy since 2026-12-08 on the demo VPS only, under a demo re-budget with no RAG benchmark ([`../capacity/budget.md`](../capacity/budget.md) §3a) |
| `worker-github-docs` *(optional)* | `worker-github-docs` | Read-only documentation ingestion | P3, off by default |

`migrations` is a one-shot inside the `api` unit, not a ninth unit: same image, same identity,
and it completes before `api` starts. `tinyauth` is the second container of the `edge-auth`
unit — a pinned upstream image, never published, reachable only through the proxy under `/auth/`.
`worker-export` is the second container of the `worker-agent` unit: the same image started as
`docagent-export-worker`, split out so the renderer holds no LLM key, database grant, storage
credential or egress. None of these adds a unit; the count stays at **7 deployment units** (+2 optional profiles).

The API mounts `infra/llm/model-catalogue.json` read-only and loads it through
`LLM_MODEL_CATALOGUE_PATH`; the catalogue currently declares Anthropic, so Admin can list that
provider. A catalogue entry is not an activation or a working provider client: governance fields
remain unverified, provider keys stay server-side, and the Anthropic transport is not implemented.

**`worker-agent` is in the default `up` set (2026-12-05).** It used to sit behind the `workers`
profile because startup refused with `retrieval_stack_not_wired`. Retrieval is now in-document
lexical (BM25 over the run's own document blocks, read as the run's caller through
`GET /internal/v1/runs/{id}/evidence-blocks`), so it needs no embedder and no vector store. Since
2026-12-08 the deploy also runs the `qdrant` profile and the image carries a local embedder, so
`QDRANT_URL` (set by `compose.qdrant.yaml`) selects vector retrieval instead. Remaining refusals are configuration only (exit 78, variable named). With
`LLM_PLATFORM_KEY_ENABLED` off the worker still runs, deterministically, with no LLM call; CI
asserts worker-agent is present without a profile.

### 3.2 Per-unit limits — the committed table

| Unit | `mem_limit` | `cpus` | `cpu_shares` | `pids_limit` | Notes |
| --- | --- | --- | --- | --- | --- |
| `edge-auth` unit | **192m** | **0.25** | — | **128** | the capacity-table row, subdivided below |
| ├ `edge-auth` (proxy) | 128m | 0.15 | 1024 | 96 | TLS termination + forward-auth subrequest |
| └ `tinyauth` | 64m | 0.10 | 1024 | 32 | identity store, never published |
| `web` | 768m | 0.75 | 1024 | 256 | Bounded Next.js server workers |
| `api` | 1280m | 1.5 | **2048** | 512 | **CPU priority**: twice any other unit's weight |
| `worker-ocr` | 1536m | 1.0 | 256 | 256 | Concurrency 1; 512m of that is tmpfs |
| `worker-agent` unit | **1856m** | **0.75** | — | **256** | the capacity-table row, subdivided below |
| ├ `worker-agent` | 1536m | 0.5 | 512 | 192 | Provider I/O plus the local e5-small embedder (sized from a workstation measurement, not the VPS) |
| └ `worker-export` | 320m | 0.25 | 128 | 64 | WeasyPrint PDF + stdlib DOCX/JSON/CSV renderers, one export at a time; internal network only (ADR 0022) |
| `postgres` | 1024m | 0.75 | 1024 | 256 | Small connection pool |
| `redis` | 192m | 0.25 | 512 | 128 | `maxmemory` + eviction; cache-only |
| `rabbitmq` | 384m | 0.5 | 512 | 256 | High-watermark 0.6; queue limits + DLQ |
| `versitygw` | 256m | 0.5 | 512 | 128 | Gateway only; data on the POSIX volume |
| `alloy` | 192m | 0.25 | 128 | 128 | Light collection |
| `qdrant` *(profile)* | 768m | 0.5 | 256 | 256 | Deployed on the demo VPS; over-commits the host on paper (budget §3a) |
| `worker-github-docs` *(profile)* | 768m | 0.75 | 256 | 256 | Reuses `worker-agent`'s budget; no row of its own exists |

Total committed: **7680m of 8192m** without `qdrant` (512m free, **below** the 1024m floor), and
**8448m** with it as deployed since 2026-12-08 — over-committed on paper and accepted for the demo
VPS only on a measured ~4 GB of real use ([`../capacity/budget.md`](../capacity/budget.md) §3a).
Before 2026-12-08 the total was 6592m. The two containers of the `edge-auth` unit *share* its
192m / 0.25 / 128 row, and `worker-agent` and `worker-export` share the `worker-agent` unit's
1856m / 0.75 / 256 row; a unit budget is subdivided, never increased. `worker-export` went from
192m to 320m on 2026-12-08 for the WeasyPrint renderer, which grew the unit row and the total by
128m ([`../capacity/budget.md`](../capacity/budget.md) section 2).
Every number traces to [`../README.md`](../README.md) section 5; the arithmetic, the
`oom_score_adj` kill order and the recompute procedure are in
[`../capacity/budget.md`](../capacity/budget.md). `memswap_limit` equals `mem_limit` everywhere:
swap is disabled per container so a memory problem stays a memory problem.

CPU limits intentionally oversubscribe 4 vCPU; `cpus` is a burst ceiling and `cpu_shares` is the
weight under contention. **Re-derive every number from a fresh benchmark before changing one.**

### 3.3 Network

Three networks, documented in full in [`networks.md`](./networks.md):
`docagent-internal` (`internal: true`, every unit, **no route off-box at all**),
`docagent-edge` (`edge-auth` only, carries 443/80 and ACME), and `docagent-egress` (explicit
opt-in: `api`, `worker-agent`, plus `alloy` and `worker-github-docs` under their profiles).

The third network is a **deliberate deviation** from the two-network wording in the shared
conventions, because `internal: true` is absolute and would also block the antivirus scanner and
the tenant-activated provider endpoint that [`../README.md`](../README.md) section 3 requires.
The reasoning, and the `web`-can-reach-PostgreSQL limitation that Docker bridge networks impose,
are in [`networks.md`](./networks.md) sections 2 and 4.

Only `edge-auth` publishes a port. It listens on **8080/8443** inside the container so
`cap_drop: [ALL]` can hold, and the host maps 80→8080 and 443→8443.

Worker callbacks use two independent checks: the API allowlists each `Remote-Service` identity,
and `API_INTERNAL_PEER_CIDRS` admits only the pinned worker addresses. `worker-ocr` uses
`http://api:8000` and `worker-ocr`; the API allowlists it on the OCR callback surface.
`worker-agent` has the matching run-callback identity, and `worker-export` (172.28.0.233) the
export-route identity in `API_INTERNAL_EXPORT_SERVICE_IDS`. Do not replace these host `/32`s with a
trusted subnet or combine the per-surface identity allowlists.

### 3.4 Events

Workers consume `docagent.ocr`, `docagent.agent`, `docagent.export` and `docagent.privacy`; each
message carries `tenant_id`, `document_id`, `version_id`, `object_ref`, `job_id`, `run_id`,
`correlation_id` — **references only, never content**. Queue length limits, message TTL and the
DLQ are declared idempotently by `api` at startup from `RABBITMQ_MAX_QUEUE_LENGTH`,
`RABBITMQ_MESSAGE_TTL_MS` and `RABBITMQ_DLQ_SUFFIX`; the memory high-watermark is set in
`compose.yaml`. Moving the topology to a reviewed `definitions.json` is a P1 item.

### 3.5 Environment variable names

Values come from the secret store at runtime. The canonical names live in
[`../env/*.env.example`](../env/), one `KEY=` per line with a comment saying what it is and who
supplies it. Three names in the table below were spelled differently in an earlier draft of this
README; the canonical spelling is the one in the shared conventions, and the old spelling is set
nowhere:

| Earlier spelling | Canonical |
| --- | --- |
| `FORWARD_AUTH_URL` | `TINYAUTH_FORWARD_AUTH_URL` |
| `TINYAUTH_USERS_DB_PATH` | `TINYAUTH_DB_PATH` |
| `TRUSTED_PROXY_CIDRS` *(at the edge)* | `EDGE_TRUSTED_PROXY_CIDR` |
| `TRUSTED_PROXY_CIDRS` *(on `api`)* | `API_TRUSTED_PROXY_CIDRS` — matches `api.Dockerfile` |

At the edge the variable names the CIDR the *proxy* trusts; on `api` and `web` it answers a
different question — who may *present* forwarded identity to them. `api` uses
`API_TRUSTED_PROXY_CIDRS` (the spelling `api.Dockerfile` documents) and `web` keeps
`TRUSTED_PROXY_CIDRS`. Names introduced by this change, so other workers can match
them: `PRIVACY_LOG_REDACTION`, `WORKER_HEARTBEAT_PATH`, `WORKER_HEARTBEAT_MAX_AGE_SECONDS`,
`TENANT_MAX_UPLOAD_BYTES`, `TENANT_MAX_PAGES_PER_DOCUMENT`, `TENANT_MAX_JOB_DURATION_SECONDS`,
`EDGE_RATE_LIMIT_LOGIN_PER_MINUTE`, `EDGE_RATE_LIMIT_API_PER_MINUTE`, `STORAGE_ENCRYPTION_KEY_REF`,
`PROVIDER_EGRESS_ALLOWLIST`, `PROVIDER_BUDGET_CEILING_REF`, `TOOL_BROKER_ALLOWLIST_PATH`,
`VGW_HEALTH_PORT`, `EDGE_PROXY_CONFIG_TARGET`, `OFFVPS_*`, `OBS_EXTERNAL_*`.

### 3.6 Contract with `infra/docker/` (the image author)

- Build context is the **repo root**; Dockerfile is `infra/docker/<unit>.Dockerfile`.
- Local tag `docagent/<unit>:${GIT_SHA}`; build args `GIT_SHA`, `BASE_DIGEST`, `SOURCE_DATE_EPOCH`.
- Fixed non-root UID/GID, asserted again in compose: `web` 10001 · `api` 10002 ·
  `worker-ocr` 10003 · `worker-agent` 10004 · `edge-auth` 10005. Confirmed against the landed
  Dockerfiles. `worker-github-docs` is written as 10008 and marked `TODO(uid)`.
- **`edge-auth` is two targets, not one image.** `infra/docker/edge-auth.Dockerfile` has a
  `caddy` and an `nginx` target; compose builds `target: ${EDGE_PROXY:-caddy}` and tags
  `docagent/edge-auth-${EDGE_PROXY}`. In production the image name carries the variant too:
  `docagent/edge-auth-{caddy|nginx}:<git-sha>`, built locally on the VPS. CI builds the one
  variant named by `EDGE_PROXY` and publishes which one it built in `images.digests.env`.
- **A `dev` build stage must be added** for `web`, `api`, `worker-ocr` and `worker-agent`;
  `compose.dev.yaml` selects it with `build.target: dev`. **No such stage exists today** — the
  landed Dockerfiles have `builder`/`runtime` only, so the dev merge validates but would fail to
  build. This is the one open blocking mismatch.
- The `api` image must expose `alembic` on `PATH` with an `alembic.ini` at the workdir. It serves
  `/healthz` (liveness) and **`/readyz`** (readiness); compose gates `depends_on` on `/readyz`.
- Probe binaries per image are listed in [`healthchecks.md`](./healthchecks.md) section 2. They
  are a hard requirement: a missing probe binary means a different probe, never no probe.
- Third-party image pins live in `infra/docker/pins.lock` and reach compose through the
  `POSTGRES_IMAGE`, `REDIS_IMAGE`, `RABBITMQ_IMAGE`, `VERSITYGW_IMAGE`, `TINYAUTH_IMAGE`,
  `ALLOY_IMAGE`, `QDRANT_IMAGE` variables. `VERSITYGW_IMAGE` and `TINYAUTH_IMAGE` have **no
  default**: they fail loudly rather than guessing a version. The other defaults in
  `compose.yaml` match `pins.lock` section 2 exactly (postgres 17.6-alpine, redis 7.4-alpine,
  rabbitmq 4.1, alloy v1.10.0, qdrant v1.15.0); if one moves, both files move in the same commit.

### 3.7 Contract with `.github/` (the CI author)

- **No container registry for DocAgent images.** `build` and `deploy` run on the same
  self-hosted VPS runner, so the image built and scanned in stage 3 is already in the local
  Docker daemon when stage 4 runs compose. No `docker login`, no `docker push`, no `ghcr.io/...`
  or Docker Hub reference for any DocAgent unit, and no `packages:` permission in the workflow.
  Every DocAgent service in `compose.prod.yaml` therefore carries `pull_policy: never`: a missing
  image fails the deploy instead of reaching for the public Docker Hub namespace `docagent/...`,
  which is not ours. Only the third-party images are fetched, and only by digest.
- Production image name per unit is the same local tag the build stage produced,
  `docagent/<unit>:<git-sha>` — immutable per commit, and the only tag the build emits.
- The build stage writes one artifact, `infra/env/images.digests.env`, with exactly the variables
  listed in the header of [`compose.prod.yaml`](./compose.prod.yaml): `GIT_SHA`, `EDGE_PROXY` and
  the third-party digests from `pins.lock`. The name is historical — it no longer carries a
  DocAgent digest. Deploy consumes it with `--env-file`; **rollback is the same command with the
  previous run's file**, whose `GIT_SHA` names a tag still present in that daemon.
- Every variable uses `${VAR:?message}`, so a missing `GIT_SHA`, `EDGE_PROXY` or third-party
  digest aborts the deploy with a named error instead of falling back to a tag.
- Deploy must pass `--no-build`. `compose.yaml` keeps a `build:` block so CI can build, and an
  override cannot unset it.
- The four hardening assertions, as runnable `jq` one-liners against `docker compose config
  --format json`, are in [`networks.md`](./networks.md) section 1. They pass today.
- Compose validation in CI needs placeholder env files; it must **not** be made to pass by
  marking `env_file` optional.

## 4. Implementation plan

### P0
- [x] `compose.yaml` with `web`, `edge-auth`, `api`, `worker-ocr` and the data unit, each carrying
      explicit `mem_limit`, CPU share and PID limit.
- [x] Private network created; the no-published-port assertion written as a CI-runnable check and
      passing against the merged config.
- [x] Healthchecks for every unit, with the VersityGW probe split honestly into a container TCP
      check plus a signed bucket HEAD in the deploy smoke check.
- [x] `restart: unless-stopped` everywhere; `restart: "no"` on `migrations`, `seed` and the
      `obs-external` preflight.
- [x] Named volumes declared: `pg-data`, `versity-data`, `rabbit-data`, `tinyauth-db`,
      `redis-data`, `caddy-data`, `caddy-config`.
- [ ] `infra/docker/` must add a `dev` build stage to `web`, `api`, `worker-ocr`, `worker-agent`,
      or `compose.dev.yaml` cannot build. **Open mismatch.**
- [x] Startup order encoded with `depends_on` + `condition`: data → `migrations` → `api` → `web`
      → `edge-auth`; workers after `api` is healthy.
- [x] `compose.dev.yaml` and `compose.prod.yaml`; prod pins digests with `${VAR:?}`.
- [x] `../env/*.env.example` written with names only; no secret value in any compose file.
- [ ] Run `scripts/vps-capacity-probe` and `scripts/ocr-benchmark`; fill in the measurement log in
      [`../capacity/budget.md`](../capacity/budget.md) and re-derive every limit.
- [ ] Verify encryption at rest on the Docker data root ([`volumes.md`](./volumes.md) section 2).
- [ ] Set `"userland-proxy": false` on the host, or the per-IP rate limit is non-functional
      ([`networks.md`](./networks.md) section 7).
- [ ] CI: network-reachability matrix test, healthcheck and startup-order test, back-pressure
      integration test, inter-tenant leak test, log-leak test.
- [ ] Confirm the VersityGW flag/variable names and uid against the pinned release.
- [x] Ensure `infra/env/*.env` and `infra/env/images.digests.env` are git-ignored. The repo-root
      `.gitignore` line 7 ignores `infra/env/*.env` with an `!infra/env/*.env.example` negation
      on line 8; `git check-ignore -v` resolves both `infra/env/api.env` and
      `infra/env/images.digests.env` to that rule.

### P1
- [x] `worker-agent` with its own limits and prefetch (specified; the image does not exist).
- [x] Per-worker RabbitMQ prefetch so the OCR peak cannot starve the agent queue
      (`worker-ocr` prefetch pinned to 1 in `compose.yaml`).
- [ ] Split `docagent-internal` into `docagent-app` and `docagent-data` so `web` cannot reach a
      store at L3 ([`networks.md`](./networks.md) section 4).
- [ ] Move the RabbitMQ topology to a reviewed `definitions.json`.
- [ ] Move from `env_file` to file-based secrets rendered from OpenBao.

### P2
- [x] `compose.qdrant.yaml` behind the `qdrant` profile, with the re-budget requirement stated
      rather than silently applied.
- [ ] Re-budget and decide on-VPS vs external, with the measurement that justified it.

### P3
- [x] `compose.obs-external.yaml` with a fail-closed off-VPS preflight.
- [x] `compose.github-docs.yaml` behind the `github-docs` profile: read-only, no code execution,
      GitHub API egress only.

## 5. Rules & constraints

- 6-8 units maximum at launch. A ninth requires a written justification naming the independent
  scaling, security, availability or release need.
- Next.js never runs OCR, RAG batch or long generations. `web` has **no** queue, storage or
  database credential — verifiable by reading `../env/web.env.example`.
- **Only `edge-auth` is exposed.** Nothing else gets a `ports:` entry — not in dev, not on
  loopback, not for debugging. A habit formed in dev is the habit that ships.
- `edge-auth` strips every client-supplied `Remote-*` header; `web` and `api` accept forwarded
  identity only from `API_TRUSTED_PROXY_CIDRS` / `TRUSTED_PROXY_CIDRS` respectively.
- OCR concurrency is 1, with a per-file page cap and a duration cap. CPU priority goes to `api`.
- Back-pressure above `QUEUE_BACKPRESSURE_THRESHOLD`: `api` refuses with a typed error instead of
  letting the queue grow.
- Keep >= 1024m system RAM free. **Enabling `qdrant` or `github-docs` breaks that floor** and
  requires a re-budget first; neither file shrinks another unit silently. The demo VPS runs
  `qdrant` under the 2026-12-08 demo re-budget (`../capacity/budget.md` §3a).
- Optional units are off in a plain `up`: `qdrant`, `github-docs`, external observability. The
  ci-cd deploy passes `compose.qdrant.yaml` with `--profile qdrant` since 2026-12-08.
- Agents hold no general storage credentials; each unit has its own identity and distinct secrets.
- No Docker socket mount, no sensitive host mount, in any unit, for any reason — including
  logging and metrics. The consequence is that the collector reads OTLP rather than container
  stdout, and host metrics come from a host-level collector outside this stack.
- Redis is cache-only: `maxmemory` + `allkeys-lru`, persistence off, TTL on every key, and the key
  includes `tenant_id` + `user_id` + ACL version + corpus.
- PostgreSQL statement and parameter logging is **off** (`log_statement=none`,
  `log_parameter_max_length=0`, `log_min_error_statement=panic`): a logged bind parameter is
  document content in a log file. This holds in dev too.
- Fail closed. Antivirus unavailable → quarantine. Unknown sensitivity → Sensitive. No off-VPS
  checklist → no external shipping. No verified encryption at rest → no real documents.
- No secret value in any compose file. The Redis password is expanded by the container's own shell
  so it never appears in `docker compose config` or `docker inspect`.

### Unverified runtime assumptions — the honest list

Each of these is a reasonable choice that **no one has tested**, because no image exists and the
stack has never run. They are the first things to check on the first deploy:

1. `noexec` on `/tmp` and `/scratch` may break an OCR native runtime that extracts shared objects
   into a temporary directory. The fix is a narrow non-`noexec` tmpfs, not removing `noexec`.
2. `memswap_limit == mem_limit` assumes the kernel has swap accounting enabled.
3. tmpfs `uid=`/`gid=` mount options (`rabbitmq`'s `/etc/rabbitmq`, `alloy`'s storage path) are
   assumed to be honoured.
4. `user: "70:70"` / `"999:999"` rely on Docker copying the image mount-point's **ownership** into
   a fresh named volume. `versitygw` and `qdrant` uids are unconfirmed and marked `TODO(verify)`.
5. `rabbitmq`'s high-watermark via `RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS` is used so
   `/etc/rabbitmq` can stay an ephemeral tmpfs; it needs confirming on the pinned image.
6. Probe binaries (`wget`, `nc`) in the third-party images are assumed present.
7. VersityGW's command, flags and environment variable names are taken from its documented
   posix-gateway mode and are **not** confirmed against a running container.
8. Third-party image tags carry `TODO(pin)`: `pins.lock` is authoritative.

**Settled by the first VPS deploy (2026-12-04).** Four services crash-looped on `compose.yaml`
alone; the fixes were already proven in the local run (`compose.localhost-nginx.yaml`) and now live
in the base file, so the VPS no longer depends on an overlay it never loads:

- `postgres`: `/var/run/postgresql` tmpfs owned by uid 70 (it was root-owned: lock file EACCES).
- `rabbitmq`: a `/var/log/rabbitmq` tmpfs owned by 999 (boot fails on `cannot_log_to_file`).
- `versitygw`: `ROOT_ACCESS_KEY` / `ROOT_SECRET_KEY` bridged from `VGW_ROOT_*` (the names the
  binary reads), and `VGW_PORT` as a listen address. This answers item 7.
- `tinyauth`: `SECRET` from `TINYAUTH_SESSION_SECRET`, `APP_URL` from `EDGE_PUBLIC_HOSTNAME`,
  integer `LOG_LEVEL`, health path `/api/healthcheck`. `USERS` stays in the operator's
  `edge-auth.env` (a credential).

The same change pins the identity asserters to fixed `docagent-internal` addresses (`edge-auth`
`172.28.0.241`, `web` `172.28.0.242`; workers `.231`/`.232`) and sets `API_TRUSTED_PROXY_CIDRS`,
`API_INTERNAL_PEER_CIDRS`, `TRUSTED_PROXY_CIDRS`, `API_INTERNAL_URL`, `INTERNAL_API_URL`,
`OCR_QUEUE` and `AGENT_RUNS_QUEUE` in `compose.yaml`, because the env templates leave them blank.

`edge-auth` (caddy) was never started locally (the overlay runs nginx), so its first run was on the
VPS: the custom `caddy` binary carried a `cap_net_bind_service` file capability, and under
`cap_drop: [ALL]` the kernel refuses that exec (`Operation not permitted`). The capability is now
stripped in `infra/docker/edge-auth.Dockerfile`; the hardening baseline is unchanged.

## 6. Definition of Done

- [x] Unit contract documented and versioned; limits cite [`../README.md`](../README.md).
- [x] Compose config validation passes on three merge combinations; port-exposure, no-socket,
      no-privileged and no-moving-tag assertions pass against the merged JSON.
- [ ] Remaining tests: network-reachability matrix, healthcheck and startup-order, back-pressure
      integration, inter-tenant leak, log-leak. **None can run before the application exists.**
- [x] Logging posture set so no unit emits personal data: statement logging off in PostgreSQL,
      `PRIVACY_LOG_REDACTION=enforced` in production, no access-log content at the edge.
      *Enforcement lives in the application; this folder removes the ways to do it accidentally.*
- [x] Time, memory, retry and budget limits present on every unit
      ([`../capacity/thresholds.md`](../capacity/thresholds.md)).
- [ ] Metrics and acceptance evidence: steady-state RSS per unit and free system RAM. **Not
      collected — the measurement log is deliberately empty.**
- [ ] Operator doc with start/stop/rollback per unit and profile toggles — `docs/runbooks/`.
- [ ] Retention and erasure tables in [`../../db/`](../../db/README.md) updated for all eight
      named volumes ([`volumes.md`](./volumes.md) section 5).
- [ ] End-to-end erasure test, including the replay of the erasure register against a restored
      backup before it returns to service.

## 7. Related

- [`../README.md`](../README.md) — the capacity contract this folder enforces
- [`networks.md`](./networks.md) · [`volumes.md`](./volumes.md) · [`healthchecks.md`](./healthchecks.md)
- [`../capacity/budget.md`](../capacity/budget.md) · [`../capacity/thresholds.md`](../capacity/thresholds.md)
- [`../env/`](../env/) — variable names per unit, no values
- [`../docker/README.md`](../docker/README.md) — image and hardening standards
- [`../observability/README.md`](../observability/README.md) — collector, allowlist, off-VPS checklist
- [`../backup/README.md`](../backup/README.md) — which volumes are backed up, and the erasure replay
- [`../../apps/edge-auth/README.md`](../../apps/edge-auth/README.md) — Caddy and Nginx configuration
- [`../../db/README.md`](../../db/README.md) — per-store responsibilities, retention and erasure
- Spec: 02A (units table), 09 (stores), 10 (observability), 11 (limits)

## 8. Operator quick reference

Not a numbered contract section — just the commands, so they are not reconstructed from memory.

```sh
cd infra/compose

# production
docker compose -f compose.yaml -f compose.observability.yaml -f compose.prod.yaml \
  --env-file ../env/images.digests.env pull
docker compose -f compose.yaml -f compose.observability.yaml -f compose.prod.yaml \
  --env-file ../env/images.digests.env up -d --no-build

# rollback: identical, with the previous run's digest file
docker compose -f compose.yaml -f compose.observability.yaml -f compose.prod.yaml \
  --env-file ../env/images.digests.previous.env up -d --no-build

# development
docker compose -f compose.yaml -f compose.observability.yaml -f compose.dev.yaml up -d --build
docker compose -f compose.yaml -f compose.observability.yaml -f compose.dev.yaml \
  --profile seed run --rm seed

# validate without starting anything
docker compose -f compose.yaml -f compose.observability.yaml -f compose.prod.yaml \
  --env-file ../env/images.digests.env config --quiet
```

`compose.observability.yaml` is part of **every** invocation: `compose.prod.yaml` overrides the
`alloy` image, and omitting the observability file would leave a half-defined service.

### Switching the reverse proxy

**Exactly one proxy runs, and it is chosen at build time.**
`infra/docker/edge-auth.Dockerfile` has two targets, `caddy` (default) and `nginx`, each a
complete image with `EDGE_PROXY` baked in. So `EDGE_PROXY` is not a runtime toggle: it selects
the build target, the image repository name, and which config tree compose mounts. Only the
selected tree is mounted, because the Caddy image has no `/etc/nginx` and vice versa.

Switching is a deploy, not an edit:

1. **To Caddy** (default) — set in `../env/edge-auth.env`:
   `EDGE_PROXY=caddy`, `EDGE_PROXY_CONFIG_TARGET=/etc/caddy`, plus `EDGE_ACME_EMAIL`.
   Caddy obtains and renews certificates over ACME into the `caddy-data` volume.
2. **To Nginx** — set `EDGE_PROXY=nginx`, `EDGE_PROXY_CONFIG_TARGET=/etc/nginx`, and
   `EDGE_TLS_CERT_PATH` / `EDGE_TLS_KEY_PATH` for the operator-supplied certificate and key.
   **Nginx renews nothing** — renewal becomes the operator's job, and an expired certificate is
   an outage. Because the mount shadows the image's `/etc/nginx`, `apps/edge-auth/nginx/` must
   ship everything `nginx.conf` includes.
3. Rebuild or re-pull that variant, then recreate: `docker compose ... up -d edge-auth`.
   The two variables **must agree**; a mismatch mounts the wrong tree at the wrong path and the
   proxy fails to start — loudly, which is the intended failure mode.

`tinyauth` is unaffected by the switch: it is a separate pinned container in the same unit, and
both proxy implementations talk to the same `TINYAUTH_FORWARD_AUTH_URL`.

Both proxies must satisfy the same contract — strip every client `Remote-*` header, forward-auth
where anything other than 2xx/401/302 **denies**, the full security-header set, per-IP rate
limits, `X-Request-Id` seeded as `correlation_id`, and access logs with no personal data. That
contract is owned and implemented by
[`../../apps/edge-auth/`](../../apps/edge-auth/README.md); this folder only guarantees that one
variant is deployed, that its config tree is the matching one, and that neither can bind a
privileged port.
