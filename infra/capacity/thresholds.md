# infra/capacity/thresholds.md — queue depth, back-pressure and tenant quotas in force

> Status: **specified**, not calibrated. The values below are **initial settings chosen to be
> enforceable from day one**, not results. None has been validated against a measured arrival
> rate or a real corpus. They are deliberately conservative: a quota that is too tight produces a
> clear typed error, a quota that is too loose produces an OOM kill and a missed SLA.
>
> Where a value belongs: the **name** is in [`../env/`](../env/), the **number** is here, the
> **enforcement** is in `api` / `worker-*`. Never in two places with two values.

## 1. Back-pressure

| Setting | Variable | Initial value | Unit |
| --- | --- | --- | --- |
| Queue depth that triggers refusal | `QUEUE_BACKPRESSURE_THRESHOLD` | 200 | messages, per job queue |
| Queue hard length limit | `RABBITMQ_MAX_QUEUE_LENGTH` | 1000 | messages |
| Message TTL before dead-lettering | `RABBITMQ_MESSAGE_TTL_MS` | 86400000 | ms (24h) |
| DLQ suffix | `RABBITMQ_DLQ_SUFFIX` | `.dlq` | — |
| RabbitMQ memory high-watermark | erl arg `vm_memory_high_watermark` | 0.6 | fraction of the 384m limit |

**Behaviour above the threshold.** `api` refuses a new job with a **typed error** — an explicit
`429`-class back-pressure response naming the queue and a retry hint — and does **not** enqueue
it. It never silently lets the queue grow, never drops a message, and never accepts the job and
fails it later. The user-visible contract is "we did not take this job", which is recoverable;
"we took it and lost it" is not.

Why 200 and 1000 are different numbers: 200 is the *politeness* threshold where the platform
stops accepting work; 1000 is the *survival* limit where RabbitMQ itself starts rejecting, after
which messages dead-letter instead of consuming the 384m. With `worker-ocr` at concurrency 1,
200 queued documents is already hours of backlog — so 200 is a generous ceiling, not a tight one,
and it should come **down** once pages-per-minute is measured.

Reaching the hard limit or a growing DLQ is an **alert**, not a normal state
(see [`../observability/README.md`](../observability/README.md)).

## 2. Tenant quotas

| Quota | Variable | Initial value | Enforced at |
| --- | --- | --- | --- |
| Max upload size | `TENANT_MAX_UPLOAD_BYTES` | 52428800 (50 MB) | `web` (UI), `edge-auth` (`EDGE_MAX_BODY_SIZE`), `api` (authoritative) |
| Max pages per document | `TENANT_MAX_PAGES_PER_DOCUMENT` | 500 | `api` on accept |
| Max pages per OCR file | `OCR_MAX_PAGES_PER_FILE` | 500 | `worker-ocr` |
| Max job duration | `TENANT_MAX_JOB_DURATION_SECONDS` | 1800 (30 min) | `api` |
| Max OCR duration per file | `OCR_MAX_DURATION_SECONDS` | 1800 (30 min) | `worker-ocr` |
| Max concurrent agent runs | `AGENT_MAX_CONCURRENT_RUNS` | 2 | `worker-agent` |
| Max agent run duration | `AGENT_RUN_TIMEOUT_SECONDS` | 600 (10 min) | `worker-agent` |
| Max tool calls per run | `AGENT_MAX_TOOL_CALLS` | 25 | Tool Broker |
| OCR concurrency | `OCR_CONCURRENCY` | **1** | `compose.yaml`, not negotiable at P0 |
| OCR prefetch | `RABBITMQ_PREFETCH` (worker-ocr) | **1** | `compose.yaml` |

**The three limits that must agree, and the direction of each inequality:**

```
EDGE_MAX_BODY_SIZE          >=  TENANT_MAX_UPLOAD_BYTES        (the proxy must not cut a legal upload)
TENANT_MAX_PAGES_PER_DOCUMENT  ==  OCR_MAX_PAGES_PER_FILE      (accepting what OCR will refuse is a trap)
TENANT_MAX_JOB_DURATION_SECONDS >= OCR_MAX_DURATION_SECONDS    (the job may not expire before its worker)
WORKER_HEARTBEAT_MAX_AGE_SECONDS  >  longest single page batch (or a healthy worker is killed mid-job)
```

The last one is the easy mistake: `WORKER_HEARTBEAT_MAX_AGE_SECONDS` defaults to 120 while
`OCR_MAX_DURATION_SECONDS` is 1800. That is **only safe because the worker loop touches the
heartbeat per page, not per file**. If the OCR implementation cannot heartbeat inside a long
file, raise the max age above the longest page batch — do not weaken the probe.
Cross-referenced in [`../compose/healthchecks.md`](../compose/healthchecks.md) section 4.

## 3. Connection pools

| Setting | Variable | Initial value |
| --- | --- | --- |
| PostgreSQL server ceiling | `POSTGRES_MAX_CONNECTIONS` | 60 |
| `api` pool | `DATABASE_POOL_MAX` (api.env) | 20 |
| `worker-ocr` pool | `DATABASE_POOL_MAX` (worker-ocr.env) | 5 |
| `worker-agent` pool | `DATABASE_POOL_MAX` (worker-agent.env) | 8 |
| Redis cache ceiling | `REDIS_MAXMEMORY` | 128mb |
| Redis eviction | `REDIS_MAXMEMORY_POLICY` | `allkeys-lru` |

`20 + 5 + 8 = 33`, plus `migrations` and an operator session, leaves ~25 of 60 spare. PostgreSQL
is capped at 1024m; a connection is not free, so the pool is small on purpose and the API queues
internally rather than opening more.

Redis at 128mb inside a 192m limit leaves room for the process and the 16m tmpfs. `allkeys-lru`
is correct **because Redis holds nothing that is a source of truth** — eviction is expected
behaviour, not data loss. Every key carries a TTL, and the key is built from
`tenant_id + user_id + ACL version + corpus`; without that composite key, the code must not
cache at all, because a cache hit across an ACL change is an inter-tenant leak.

## 4. Timeouts and retries

| Setting | Initial value | Note |
| --- | --- | --- |
| `edge-auth` → upstream read timeout | 65s | above `api`'s own request ceiling |
| `api` request ceiling | 60s | long work is a job, never a request |
| WebSocket idle timeout | 300s | progress streaming |
| Job retry attempts | 3 | then DLQ, never an infinite loop |
| Retry backoff | exponential, 30s base, 10 min cap | jittered |
| `api` → antivirus timeout | 30s | **timeout = quarantine**, never accept |
| `worker-agent` → provider timeout | 120s per call | counts against `AGENT_RUN_TIMEOUT_SECONDS` |
| Graceful stop: workers | 60s | let the page in flight finish |
| Graceful stop: `postgres` | 60s | a clean checkpoint beats crash recovery |

**A timeout never degrades into acceptance.** Antivirus unavailable or slow → the document stays
in quarantine. Unknown sensitivity → treated as Sensitive. Provider timeout → the run fails with
a typed error; there is **no automatic fallback** to another provider, to an external provider, or
to a provider the tenant has not activated.

## 5. Rate limits at the edge

| Setting | Variable | Initial value |
| --- | --- | --- |
| Login attempts per IP | `EDGE_RATE_LIMIT_LOGIN_PER_MINUTE` | 10 |
| API requests per IP | `EDGE_RATE_LIMIT_API_PER_MINUTE` | 300 |
| Max request body | `EDGE_MAX_BODY_SIZE` | 52428800 (50 MB) |

Per-IP only, because the edge rate limiter runs *before* authentication and must not need an
identity to protect the login route. Per-tenant limits are the quotas in section 2, enforced by
`api` after the ACL and tenant filter are checked.

## 6. Provider budget

`PROVIDER_BUDGET_CEILING_REF` points at a per-tenant ceiling held in PostgreSQL, not at a number
in an env file — it changes per tenant and per contract. The requirement is that it is
**enforced, not merely logged**: a run that would exceed the ceiling is refused before the call
is made. Spend above budget is an alert; spend above ceiling is a refusal.

## 7. Calibration — not done

| Date | Commit | Setting changed | From → To | Evidence |
| --- | --- | --- | --- | --- |
| — | — | *nothing yet* | — | — |

To calibrate: measure the real arrival rate and pages-per-minute
([`budget.md`](./budget.md) section 4), then set `QUEUE_BACKPRESSURE_THRESHOLD` to the depth that
corresponds to the longest backlog a user will tolerate — likely well **below** 200 — and set the
page and duration caps from the P99 of the real corpus, not from a round number.

### Latency targets — not set

No API latency target is recorded anywhere in this repository. `scripts/load-test.sh` therefore
emits a `skip` check naming this gap rather than inventing an SLA, and `docs/runbooks/README.md`
lists an "API P95" alert whose threshold does not yet exist.

| Target | Variable | Value | Status |
| --- | --- | --- | --- |
| API P95 latency, read paths | `API_P95_READ_MS` | — | **TODO(measure)** — set from a baseline on the VPS, not from a round number |
| API P95 latency, write/accept | `API_P95_WRITE_MS` | — | **TODO(measure)** |
| Realtime first-event latency | `WS_FIRST_EVENT_P95_MS` | — | **TODO(measure)** |

A latency alert without a measured target either never fires or fires constantly, so these stay
empty until `scripts/load-test.sh` has run on the target VPS. Filling them in from a guess is
worse than leaving them blank: the blank is visible, a guess is not.
