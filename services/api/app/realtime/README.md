# realtime — Realtime Gateway: authenticated WebSocket, AG-UI event stream, run commands

> Deployment unit: api
> Spec sections: 02A, 07, 09, 10, 12
> Phase: P0-P1

## 1. Responsibility

`realtime` is the live channel between a run executing in the workers and the user watching it. It
accepts an authenticated WebSocket connection, authorizes it **per run**, accepts the interaction
commands `start`, `approve`, `reject`, `cancel`, and streams AG-UI events back. It treats Redis as a
fan-out transport for notifications and PostgreSQL as the durable event journal: a client that
reconnects replays from the journal, never from Redis. It runs no business logic of its own — a
command is validated, authorized and turned into a state change or a queue message.

**Owns**
- WebSocket endpoint, handshake authentication and per-run authorization.
- The AG-UI event envelope and its sequence numbering.
- Command handling (`start` / `approve` / `reject` / `cancel`) and their idempotency.
- Heartbeat, idle timeout, reconnection with resume-from-sequence.
- Backpressure policy per connection and per process.

**Does not own**
- Browser session and identity — `../../../../apps/edge-auth` and the Next.js BFF.
- Role and ACL decisions — `../policy`.
- Run execution, step semantics and checkpoints — `../../../worker-agent/orchestrator`.
- Approval persistence and version effects — `../documents` and `../policy`.

## 2. Planned structure

```
realtime/
  __init__.py
  ws_router.py             # WS /api/v1/ws ; SSE fallback GET /api/v1/runs/{run_id}/events
  handshake.py             # identity from trusted proxy headers, subprotocol negotiation
  authorization.py         # per-run check on connect and re-check on every subscribe
  subscriptions.py         # run_id -> connection registry, per-connection limits
  commands.py              # start | approve | reject | cancel, validated and idempotent
  events.py                # AG-UI envelope, event type enum, sequence numbers
  journal.py               # PostgreSQL run_events: append-only durable source of truth
  fanout.py                # Redis pub/sub consumer; notification transport only
  resume.py                # replay from last_sequence on reconnect, bounded window
  heartbeat.py             # ping/pong, idle timeout, clock skew tolerance
  backpressure.py          # per-connection queue bounds, slow-consumer disconnect
  tests/
    unit/                  # envelope, sequencing, command validation
    integration/           # journal append -> fanout -> client receive -> resume
    security/              # cross-run subscribe, cross-tenant subscribe, unauthenticated connect
```

## 3. Interfaces & contracts

**Inbound**
- `WS /api/v1/ws` — one connection per browser tab; client sends
  `{"type": "subscribe", "run_id": "..."}` then commands.
- `GET /api/v1/runs/{run_id}/events` — SSE fallback for environments where WS is blocked.
- Commands: `start` (create/resume a run), `approve`, `reject` (reviewer/editor decision on a
  suggestion), `cancel` (stop a run). Each carries an `Idempotency-Key`-equivalent `command_id`.

**Outbound**
- PostgreSQL `run_events` (append-only, `(run_id, sequence)` unique) and `run_commands`.
- Redis pub/sub channel `rt:{tenant_id}:{run_id}` — notification only, TTL on any key used.
- RabbitMQ: `start` and `cancel` publish to `docagent.agent.v1` / control queue.

**Events** — AG-UI envelope, for illustration only:

```
{ "run_id": "...", "sequence": 128,        # monotonic per run, used for resume
  "type": "step.completed",                # AG-UI event type from the shared enum
  "tenant_id": "...", "correlation_id": "...",
  "payload": { "step": "auditor", "status": "ok" } }   # no document content, ever
```

## 4. Implementation plan

> **Status (this change)** — implemented: `events.py` (AG-UI envelope that forbids content),
> `authorization.py` (per-run checks, approval re-checked at approval time), `service.py`
> (journal before fan-out, bounded resume), `ws_router.py`. Not yet: heartbeat, per-connection
> back-pressure accounting, and the Redis subscriber.

### P0
- [ ] Authenticate the handshake from trusted-proxy identity headers only; reject anonymous
      upgrades and log the attempt as a security event.
- [ ] Authorize per run on `subscribe`, and re-check on every ACL version change broadcast by
      `../policy`; drop subscriptions that no longer pass.
- [ ] Append every event to `run_events` **before** publishing to Redis; the journal is the contract.
- [ ] Monotonic `sequence` per `run_id`; clients reconnect with `last_sequence` and get the gap.
- [ ] Heartbeat with `REALTIME_PING_INTERVAL` / `REALTIME_IDLE_TIMEOUT`; close cleanly with a code
      the client can distinguish from a network failure.
- [ ] Backpressure: bounded per-connection send queue; a slow consumer is disconnected with a
      resumable code rather than allowed to grow API memory.
- [ ] Connection limits: `REALTIME_MAX_CONNECTIONS_PER_USER`, `..._PER_TENANT`, `..._PER_PROCESS`.
- [ ] Commands validated with Pydantic, authorized through `../policy`, and idempotent by
      `command_id`; `approve` re-checks permission **at approval time**.
- [ ] Event payloads carry ids, statuses, counts and timings only — no document text, no prompt, no
      LLM response.

### P1
- [ ] Full AG-UI event set for the agent graph: `run.started`, `plan.selected`, `step.started`,
      `step.completed`, `finding.created`, `suggestion.created`, `review.required`, `run.finished`,
      `run.failed`.
- [ ] Human-in-the-loop interrupt: a run waiting on review emits `review.required` and resumes only
      on an authorized decision.

### P2
- [ ] Retrieval progress events (candidates, reranked, evidence pack size) without passage text.

### P3
- [ ] Measure connection count, memory per connection and event rate; document the extraction
      decision.

## 5. Rules & constraints

- Identity headers are trusted only from the proxy network; a WebSocket upgrade from elsewhere with
  `Remote-*` headers is treated as spoofing.
- Authorization is per run, not per session: holding a connection grants nothing.
- PostgreSQL is the durable journal; Redis is a transport. If Redis is unavailable the stream
  degrades to journal polling — it never becomes the source of truth.
- Approval permission is checked at the moment of approval, and a human review imposed by policy
  cannot be bypassed by a command.
- Events never carry document content, excerpts, prompts, LLM responses or user questions; the
  client fetches content through `../documents` under ACL.
- Bounded everything: send queues, connection counts, resume window, event payload size. The API
  process must stay inside its RAM budget with every connection open.

### Extraction path

Extracting `realtime` into its own container would mean: a dedicated WebSocket process behind the
same proxy with sticky-free routing (possible because resume is journal-based, not memory-based);
read-only PostgreSQL access to `run_events` plus a narrow RPC or queue for commands, since commands
must still pass through `../policy`; and its own Redis subscriber plus per-process connection
budget. This is the most likely first extraction, because connection count scales with users while
the rest of the API scales with requests. Trigger: connection memory or event fan-out starts
competing with API request handling.

## 6. Definition of Done

- [ ] AG-UI event enum and envelope documented and versioned in `../../../../packages/contracts`;
      the SSE fallback uses the same envelope.
- [ ] Tests: unit (sequencing, envelope, command validation), integration (append → fan-out →
      receive → reconnect → resume with no gap and no duplicate), security (cross-run and
      cross-tenant subscribe, unauthenticated upgrade, approval after permission revoked), edge
      (Redis down, worker crash mid-run, 1000 queued events, slow consumer).
- [ ] Logs carry `correlation_id`, `run_id` and pseudonymised user id; no content, no payload dump.
- [ ] Limits configured and measured: ping interval, idle timeout, send queue depth, connection
      caps, resume window, bounded retries on command publish.
- [ ] Metrics: open connections, events/s, resume rate, slow-consumer disconnects, journal lag.
- [ ] Operator doc: draining connections for a deploy, rollback to SSE-only mode.
- [ ] `run_events`, `run_commands` and the Redis channels listed in the retention (logs 30 days,
      Redis 1 hour) and erasure tables of `../privacy`.

## 7. Related

- [`../policy/`](../policy/README.md), [`../documents/`](../documents/README.md),
  [`../core/`](../core/README.md), [`../../../worker-agent/`](../../../worker-agent/README.md)
- [`../../../../apps/web`](../../../../apps/web) — AG-UI client and run dashboard.
- Spec: 02A-4 (Realtime Gateway), 07 (graph execution and human interrupts), 09 (Redis vs
  PostgreSQL roles), 10 (logging rules), 12 (event and decision contracts).
