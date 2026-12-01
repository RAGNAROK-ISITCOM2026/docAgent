# infra/compose — The 6-8 deployment units and how they are composed

> Deployment unit: n-a (defines all of them)
> Spec sections: 02A, 09, 10, 11
> Phase: P0 (web, edge-auth, api, worker-ocr, data), P1 (worker-agent), P2 (qdrant profile)

## 1. Responsibility

This folder composes DocAgent's 14 logical services into **6 to 8 deployment units** on one VPS.
Service boundaries are modules and permissions in the code, not necessarily containers: grouping
several domains in one FastAPI process is deliberate, to avoid network and memory overhead. A
service is extracted only when it has an independent need for scaling, security, availability or
release cadence.

**Owns**
- The unit list and what each unit contains.
- Per-unit memory and CPU limits that fit the 8 GB / 4 vCPU budget.
- The private internal network topology; only `edge-auth` publishes a port.
- Healthchecks, restart policy, named volumes, startup order.
- Compose profiles and overrides for optional units.

**Does not own**
- The capacity numbers themselves — `infra/README.md`.
- Image contents and hardening flags — `infra/docker/`.
- Dashboards and alert rules — `infra/observability/`.
- Schema and migrations — `db/`.

## 2. Planned structure

```
infra/compose/
  README.md                       # this file
  compose.yaml                    # base: web, edge-auth, api, worker-ocr, worker-agent, data
  compose.observability.yaml      # Alloy collector on-VPS (always), local stack optional
  compose.qdrant.yaml             # profile: qdrant — P2 only, after benchmark
  compose.github-docs.yaml        # profile: github-docs — isolated read-only worker, off by default
  compose.obs-external.yaml       # profile: obs-external — collector ships to external Grafana
  compose.dev.yaml                # override: bind mounts, relaxed limits, seeded fixtures
  compose.prod.yaml               # override: pinned digests, read-only rootfs, strict limits
  networks.md                     # network matrix: who may talk to whom, and egress per unit
  volumes.md                      # named volumes, owning unit, encryption and backup status
  healthchecks.md                 # probe, interval, timeout, retries, start period per unit
```

## 3. Interfaces & contracts

**Units and contents (spec 02A).**

| Unit | Contains | Why grouped |
| --- | --- | --- |
| `web` | Next.js app + BFF | UI and server-side session only |
| `edge-auth` | Reverse proxy + Tinyauth | Network boundary and identity; strips client `Remote-*` headers |
| `api` | FastAPI, Document Service, Privacy Service, ACL, WebSocket/AG-UI, LLM adapter | Avoid network and memory overhead; independent modules in code |
| `worker-ocr` | LiteParse + OCRia-nano-1 | Isolate the CPU/RAM peak, one task at a time |
| `worker-agent` | LangGraph + agents + retrieval + export | Async processing, own concurrency limits and tool allowlist |
| `data` | PostgreSQL, Redis, RabbitMQ, VersityGW | Persistent stores and private queues |
| `observability` | Alloy collector (Grafana/Loki/Prometheus external at start) | Keep memory headroom |
| `qdrant` *(optional)* | Qdrant | Enabled only after a measured RAG benchmark |

**Per-unit limits (indicative starting budget, ~8 GB total, >= 1 GB left free).**

| Unit | Memory limit | CPU limit | Notes |
| --- | --- | --- | --- |
| `edge-auth` | 192 MB | 0.25 | TLS termination + forward-auth |
| `web` | 768 MB | 0.75 | Bounded Next.js server workers |
| `api` | 1.25 GB | 1.5 | **CPU priority**: highest share, never starved by workers |
| `worker-ocr` | 1.5 GB | 1.0 | Concurrency 1; per-file page and duration cap |
| `worker-agent` | 768 MB | 0.75 | Mostly I/O against the LLM provider |
| PostgreSQL | 1 GB | 0.75 | Small connection pool |
| Redis | 192 MB | 0.25 | `maxmemory` + eviction; cache-only |
| RabbitMQ | 384 MB | 0.5 | Memory high-watermark + queue length limits |
| VersityGW | 256 MB | 0.5 | Gateway only; data on the POSIX volume |
| Alloy collector | 192 MB | 0.25 | Light collection |
| Qdrant *(if local)* | 768 MB | 0.5 | Requires re-budgeting the units above |

CPU limits intentionally oversubscribe 4 vCPU; relative shares (not hard pinning) give the API
priority while leaving workers useful time. Re-derive every number from a fresh benchmark before
changing one.

**Network.** One private internal bridge network, `docagent-internal`, with no published ports.
`edge-auth` additionally joins an edge network and is the only unit publishing `443`. `web` may
reach `api`; `api` may reach the data unit and the antivirus scanner; workers may reach the data
unit and, for `worker-agent` only, the tenant-activated provider endpoint. Data services accept
connections only from `api` and the workers. Egress is denied by default per unit.

**Events.** Workers consume `docagent.ocr`, `docagent.agent`, `docagent.export` and
`docagent.privacy`; each message carries `tenant_id`, `document_id`, `version_id`, `object_ref`,
`job_id`, `run_id`, `correlation_id` — references only, never content.

**Environment variable names only** (values come from the secret store at runtime):
`DATABASE_URL`, `DATABASE_POOL_MAX`, `REDIS_URL`, `REDIS_MAXMEMORY`, `RABBITMQ_URL`,
`RABBITMQ_PREFETCH`, `S3_ENDPOINT`, `S3_BUCKET_DOCUMENTS`, `S3_BUCKET_QUARANTINE`,
`S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `TINYAUTH_USERS_DB_PATH`, `TRUSTED_PROXY_CIDRS`,
`FORWARD_AUTH_URL`, `API_INTERNAL_URL`, `OCR_CONCURRENCY`, `OCR_MAX_PAGES_PER_FILE`,
`OCR_MAX_DURATION_SECONDS`, `AGENT_MAX_CONCURRENT_RUNS`, `QUEUE_BACKPRESSURE_THRESHOLD`,
`ANTIVIRUS_ENDPOINT`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_SERVICE_NAME`, `LOG_LEVEL`,
`QDRANT_URL` *(profile)*, `GITHUB_DOCS_ENABLED` *(profile, default off)*.

## 4. Implementation plan

### P0
- [ ] Write `compose.yaml` with `web`, `edge-auth`, `api`, `worker-ocr` and the data unit, each
      carrying explicit `mem_limit`, CPU share and PID limit.
- [ ] Create the private network; assert with a test that no unit except `edge-auth` publishes a
      port.
- [ ] Add healthchecks: `api` readiness endpoint, PostgreSQL ready probe, Redis ping, RabbitMQ
      ping, VersityGW bucket HEAD, `web` HTTP probe, Tinyauth HTTP probe.
- [ ] Set `restart: unless-stopped` on every unit; no `always` on one-shot migration containers.
- [ ] Declare named volumes: `pg-data`, `versity-data`, `rabbit-data`, `tinyauth-db`,
      `redis-data` (if any persistence at all), each on the encrypted disk.
- [ ] Encode startup order with `depends_on` + `condition: service_healthy`: data → migrations →
      `api` → `web` → `edge-auth`; workers after `api` is healthy.
- [ ] Write `compose.dev.yaml` and `compose.prod.yaml` overrides; prod pins image digests.
- [ ] Document `env/*.env.example` names and wire them; no secret value in any compose file.

### P1
- [ ] Add `worker-agent` with its own limits, prefetch and tool-broker configuration.
- [ ] Separate RabbitMQ prefetch per worker so the OCR peak cannot starve the agent queue.

### P2
- [ ] Add `compose.qdrant.yaml` behind the `qdrant` profile; re-budget memory before enabling.

### P3
- [ ] Add `compose.obs-external.yaml` (`obs-external` profile) and `compose.github-docs.yaml`
      (`github-docs` profile, read-only, no code execution, no egress except the GitHub API).

## 5. Rules & constraints

- 6-8 units maximum at launch. Adding a ninth requires a written justification naming the
  independent scaling, security, availability or release need.
- Next.js never runs OCR, RAG batch or long generations. `web` has no queue credentials and no
  storage credentials.
- Only `edge-auth` is exposed. Nothing else gets a `ports:` entry — not even for debugging.
- `edge-auth` strips every client-supplied `Remote-*` header; `web` and `api` accept forwarded
  identity only from `TRUSTED_PROXY_CIDRS`.
- OCR concurrency is 1 at start, with a per-file page cap and a duration cap. CPU priority goes
  to `api`.
- Back-pressure above `QUEUE_BACKPRESSURE_THRESHOLD`: the API refuses new jobs with a typed error
  instead of letting the queue grow.
- Keep >= 1 GB system RAM free. Enabling an optional profile means re-deriving the table above.
- Optional units are off by default: `qdrant`, `github-docs`, external observability.
- Agents hold no general storage credentials; each unit has its own identity and distinct secrets.
- No Docker socket mount, no sensitive host mount, in any unit (enforced in `infra/docker/`).

## 6. Definition of Done

- [ ] Unit contract documented and versioned; limits cite `infra/README.md`.
- [ ] Tests: compose config validation, port-exposure test, network-reachability matrix test,
      healthcheck and startup-order test, back-pressure integration test.
- [ ] Logs from every unit carry `correlation_id` and contain no personal data.
- [ ] Time, memory, retry and budget limits present on each unit.
- [ ] Metrics and acceptance evidence recorded: steady-state RSS per unit, free system RAM.
- [ ] Operator doc with start/stop/rollback per unit, including profile toggles.
- [ ] Retention and erasure tables updated for every named volume introduced here.

## 7. Related

- [`../README.md`](../README.md) — capacity contract
- [`../docker/README.md`](../docker/README.md) — image and hardening standards
- [`../observability/README.md`](../observability/README.md) — collector and dashboards
- [`../backup/README.md`](../backup/README.md) — which volumes are backed up
- [`../../db/README.md`](../../db/README.md) — per-store responsibilities
- Spec: 02A (units table), 09 (stores), 10 (observability), 11 (limits)
