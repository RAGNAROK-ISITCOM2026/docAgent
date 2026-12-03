# infra — Infrastructure index and the VPS capacity contract

> Deployment unit: n-a (describes all of them)
> Spec sections: 02A, 09, 10, 11, 14
> Phase: P0 (contract), P1-P3 (revisions after measurement)

## 1. Responsibility

`infra/` holds the deployment description of DocAgent: how the 14 logical services collapse
into 6-8 deployment units, what each unit is allowed to consume on a single Linux VPS, how
images are built, how the platform is observed, and how it is backed up and restored. It is
the single place where the **capacity contract** lives: the numbers every other folder is
allowed to assume. No application code lives here.

**Owns**
- The VPS capacity contract: 8 GB RAM / 4 vCPU / 0 GPU, one OCR worker at start, no generative
  LLM weights on this VPS by default.
- The per-component initial policy table and its watch-points (spec 11).
- The move-off-VPS decision rule for Qdrant, Grafana/Loki and object storage/backup.
- Index and ownership map of `compose/`, `docker/`, `observability/`, `backup/`.
- Environment variable **names** required by each unit (never values).

**Does not own**
- Compose files and per-unit limits — `infra/compose/`.
- Image build standards, hardening, scanning, SBOM — `infra/docker/`.
- Dashboards, log allowlist, alert rules — `infra/observability/`.
- Backup/restore procedures and the erasure replay rule — `infra/backup/`.
- Schema, retention and erasure tables — `db/`.
- Operational scripts (capacity probe, benchmarks, drills) — `scripts/`.

## 2. Planned structure

```
infra/
  README.md             # this file: index + capacity contract
  compose/              # deployment units, limits, networks, profiles
  docker/               # image build standards and hardening baseline
  observability/        # logs, metrics, traces, dashboards, log allowlist
  backup/               # backup scope, encryption, retention, restore drills
  env/                  # variable NAMES only, never a value; one file per unit
    api.env.example
    worker-ocr.env.example
    worker-agent.env.example   # also used by worker-github-docs (profile github-docs)
    web.env.example
    edge-auth.env.example
    data.env.example           # postgres, redis, rabbitmq, versitygw bootstrap credentials
    observability.env.example  # alloy, plus the off-VPS checklist gate
  capacity/
    budget.md           # RAM/CPU allocation per unit, recomputed after each benchmark
    thresholds.md       # queue depth, back-pressure, quota values in force
    probe-log.md        # append-only capacity probe evidence
  gates/
    gate-inter-tenant.md   # tenant-leak-test.sh execution records (append-only)
    gate-erasure-e2e.md    # erasure-e2e-test.sh execution records (append-only)
```

Not committed, generated at deploy time and **must be git-ignored**:
`env/*.env` (rendered from the secret store by the operator) and `env/images.digests.env`
(written by the CI build stage; see `compose/compose.prod.yaml`). Both are covered by the
repo-root `.gitignore` line 7, with `!infra/env/*.env.example` on line 8 keeping the templates
committed.

## 3. Interfaces & contracts

**Inbound** — only `edge-auth` is reachable from the internet (443/TCP). Everything else is on a
private internal network with no published port.

**Outbound** — closed by default per unit. Explicitly required destinations only:
`worker-agent` to the tenant-activated LLM/embedding endpoint; `api` to the antivirus scanner;
`observability` collector to the external Grafana stack when externalized; `backup` to its
off-VPS destination. `worker-ocr` needs no egress at all.

**Events** — RabbitMQ carries durable job events (`docagent.ocr`, `docagent.agent`,
`docagent.export`, `docagent.privacy`) as **references only**: `tenant_id`, `document_id`,
`version_id`, `object_ref`, `job_id`, `run_id`, `correlation_id`. Never document content.

**Capacity contract consumed by other folders** — any folder sizing a pool, a concurrency, a
timeout or a payload cap must cite this file rather than invent a number.

## 4. Implementation plan

### P0
- [ ] Freeze the capacity contract numbers in `capacity/budget.md` and reference them from every
      compose file.
- [x] Write `env/*.env.example` with variable **names** only; CI fails if a value-looking string
      appears.
- [ ] Run `scripts/vps-capacity-probe` on an idle stack and record baseline RSS per unit.
- [ ] Run `scripts/ocr-benchmark` on a representative French / Modern Standard Arabic / bilingual
      corpus; record pages-per-minute, peak RSS and per-page duration.
- [x] Set and document the queue-depth back-pressure threshold and the per-tenant quotas
      (max size, max pages, max duration) in `capacity/thresholds.md`.
- [ ] Verify encryption at rest on every data volume; without verified encryption, no real
      document is accepted.
- [ ] First restore drill executed and signed off (see `backup/`).

### P1
- [ ] Re-measure after the LLM adapter lands; confirm the API plane still holds its RAM budget
      under agent load.
- [ ] Add per-tenant provider budget caps and confirm they are enforced, not only logged.

### P2
- [ ] Decide Qdrant: on-VPS with a small corpus and one embedding profile, or external. Record
      the measurement that justified the decision.

### P3
- [ ] Multi-tenant load test; publish P50/P95/P99 and the saturation point.
- [ ] Externalize Grafana/Loki if the VPS is tight; re-run the off-VPS checklist first.

## 5. Rules & constraints

**Capacity contract (spec 11).** Target profile: Linux VPS, 8 GB RAM, 4 vCPU, 0 GPU, a single OCR
worker at start, and **no generative LLM weights on this VPS by default** — a local LLM runs on
another machine controlled by the tenant, or the tenant selects any provider.

| Component | Initial policy | Watch-point |
| --- | --- | --- |
| Next.js + FastAPI | Separate services, bounded web workers | Protect the API plane's memory |
| PostgreSQL | Reduced connection pool | Automatic backups off-VPS |
| Tinyauth | Light service + persistent SQLite volume | Trustworthy forwarded headers, trusted proxies |
| VersityGW | Gateway on a persistent POSIX volume | Single volume = single point of failure; backup/restore tested |
| Redis + RabbitMQ | Memory cap and queue limits | Redis cache-only; durable queue and DLQ |
| OCR worker | Initial concurrency = 1 | Real RAM/CPU benchmark and per-page duration |
| Qdrant | Optional / externalizable | Enable only if RAG is needed and resources measured |
| Grafana / Loki | Light collection or external stack | Do not overload the VPS |

**Capacity policy.**
- Keep at least **1 GB of system RAM free** in the initial profile.
- CPU priority to the API; OCR is queued with **concurrency 1** and a per-file cap.
- Apply tenant quotas: maximum size, maximum page count, maximum duration.
- Apply **back-pressure** once the queue exceeds the operational threshold — reject or defer with
  a typed error, never silently grow the queue.
- Measure P50/P95/P99 latency, peak RSS, pages-per-minute throughput, error rate and provider
  cost. A number that is not measured is not a budget.

**This profile is an MVP / small asynchronous load. It is NOT a high-availability architecture.**
There is no redundancy, no failover, no multi-node quorum; a VPS reboot is an outage and the
single VersityGW volume is a single point of failure. Say so in the operator doc; do not let a
dashboard imply otherwise.

**Move-off-VPS decision rule.** Move a component off the VPS when it breaches the contract, not
when it feels heavy. Concretely, externalize when any of these holds for 7 consecutive days at
normal load: free system RAM drops below 1 GB, the component's peak RSS exceeds its budgeted
share, API P95 degrades beyond its target because of that component, or its disk growth projects
to fill the volume within 90 days.
- **Qdrant** — externalize before enabling a second embedding profile, a reranker, or a corpus
  beyond the benchmarked size. Never run an unmeasured reranker or embedding model locally.
- **Grafana/Loki** — keep only the Alloy collector on the VPS; move the stack out as soon as
  retention or query load competes with the API for memory.
- **Storage / backup** — the backup destination is off-VPS from day one; VersityGW data moves out
  when volume growth or restore time exceeds the agreed objective.

Externalizing any of Grafana, Loki, Qdrant, storage or backup is gated on the privacy checklist
in `observability/README.md`: signed DPA, documented and validated region, encryption, restricted
access and proven erasure **before** activation. Fail closed: no checklist, no activation.

## 6. Definition of Done

- [ ] Capacity contract documented and versioned; every unit's limits cite it.
- [ ] Tests: capacity probe, OCR benchmark, back-pressure test, restore drill, log-leak test and
      inter-tenant leak test all green in CI.
- [ ] Logs carry `correlation_id` / `run_id` and no personal data.
- [ ] Time, memory, retry and budget limits set for every unit and enforced.
- [ ] Metrics and acceptance evidence recorded: P50/P95/P99, peak RSS, pages/min, error rate,
      provider cost.
- [ ] Operator doc and rollback procedure available for every unit.
- [ ] Retention and erasure tables in `db/` updated for every new store introduced here.

## 7. Related

- [`compose/`](./compose/README.md) — deployment units, limits, networks, profiles
- [`docker/`](./docker/README.md) — image build and hardening standards
- [`gates/`](./gates/README.md) — live gate execution records; an unattempted attack is not a
  passed one
- [`observability/`](./observability/README.md) — spec 10 pipeline and logging prohibition
- [`backup/`](./backup/README.md) — backup scope, retention, restore drills
- [`../db/`](../db/README.md) — PostgreSQL source of truth, per-store responsibilities
- [`../scripts/`](../scripts/README.md) — capacity probe, benchmarks, drills
- Spec: 02A (logical services vs deployment units), 09 (data architecture), 10 (observability),
  11 (deployment constraints), 14 (roadmap and Definition of Done)
