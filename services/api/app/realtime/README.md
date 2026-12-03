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
  commands.py              # start | approve | reject | cancel: pydantic-validated, exactly-once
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
  suggestion), `cancel` (stop a run). The frame is
  `{command, run_id, correlation_id, idempotency_key, reason_key?, sent_at?}` exactly as
  `packages/contracts/schemas/agui-event.json#/$defs/clientCommand` declares it; `idempotency_key`
  is mandatory on all four, and `reject` additionally requires `reason_key`. The answer is a
  `commandAck`, not an `AguiEvent`. A replay returns the first ack and runs nothing.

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

> **Status (verified 2026-12-03)** — implemented **and tested**: `events.py` (AG-UI envelope that
> forbids content — `extra="forbid"` proven against 8 content field names), `authorization.py`
> (per-run checks, cross-tenant refusal, reviewer-only approve, terminal-run refusal, the
> un-skippable review gate), `service.py` (journal written before fan-out and surviving a fan-out
> failure, bounded resume returning only the gap).
>
> **`commands.py` (new, 2026-12-03)** — closes the double-approve defect. A command frame is now
> pydantic-validated against the contract, authorized, and executed **exactly once** per
> `idempotency_key`; a retry returns a byte-identical `CommandAck` without re-running the command,
> so one reviewer decision can no longer apply a human-review gate twice. Order is
> `validate -> authorize -> replay check -> execute once -> remember`: authorization runs on
> *every* frame including replays, so a revoked permission refuses the retry. 24 assertions in
> `tests/unit/test_realtime_commands.py`, four mutants killed. The idempotency store is
> `../jobs/idempotency.py`, reused — there is deliberately no second mechanism.
>
> **Source of truth for the command shape**: `../../../../packages/contracts/schemas/agui-event.json`
> (`$defs/clientCommand`). The previous `{"type": ...}` wire shape was invented by the router and
> matched neither the schema nor `openapi/api-v1.yaml`; it is gone. `idempotency_key` is now
> required for **all four** commands in the schema (it was conditional on approve/reject) — `start`
> duplicates a run as expensively as `approve` duplicates a decision. A new `$defs/commandAck`
> replaces the undeclared `{"event": "command_accepted"}` the router used to send, which was in no
> enum; an ack is not a run event, so it stays out of the `AguiEvent` enum.
>
> Still open: `ws_router.py` itself is imported by **no test** (needs `httpx`), so the handshake
> refusal and the SSE generator remain unproven — the command logic it now delegates to *is*
> proven. The **`AguiEvent` envelope still does not satisfy its schema**: the contract requires
> `emitted_at` and names the step field `step_id`, while `AguiEvent` has `step`, no `emitted_at`,
> and `extra="forbid"`. That is the next divergence to close and it is deliberately out of this
> change. The event-type enum *does* match; the P1 item below listing `run.started` /
> `finding.created` / `suggestion.created` is stale README prose, not a code gap.
>
> Not implemented at all: heartbeat (`REALTIME_PING_INTERVAL` / `REALTIME_IDLE_TIMEOUT` are read
> into `Settings` and then used by nothing), per-connection back-pressure accounting, the
> connection caps, the subscription registry with its ACL-version re-check, and the Redis
> subscriber.

### P0
- [ ] Authenticate the handshake from trusted-proxy identity headers only; reject anonymous
      upgrades and log the attempt as a security event.
- [ ] Authorize per run on `subscribe`, and re-check on every ACL version change broadcast by
      `../policy`; drop subscriptions that no longer pass.
- [x] Append every event to `run_events` **before** publishing to Redis; the journal is the contract.
- [x] Monotonic `sequence` per `run_id`; clients reconnect with `last_sequence` and get the gap.
- [ ] Heartbeat with `REALTIME_PING_INTERVAL` / `REALTIME_IDLE_TIMEOUT`; close cleanly with a code
      the client can distinguish from a network failure.
- [ ] Backpressure: bounded per-connection send queue; a slow consumer is disconnected with a
      resumable code rather than allowed to grow API memory.
- [ ] Connection limits: `REALTIME_MAX_CONNECTIONS_PER_USER`, `..._PER_TENANT`, `..._PER_PROCESS`.
- [x] Commands validated with Pydantic, authorized through `../policy`, and idempotent by
      `command_id`; `approve` re-checks permission **at approval time**. *(`commands.py`;
      `test_a_replayed_approve_approves_exactly_once`, `test_three_retries_still_execute_once`,
      `test_the_same_key_with_a_different_command_is_a_conflict`,
      `test_a_command_without_an_idempotency_key_is_refused`,
      `test_authorization_is_rechecked_on_the_replay_not_served_from_the_store`. The contract names
      the field `idempotency_key`, not `command_id`.)*
- [x] Event payloads carry ids, statuses, counts and timings only — no document text, no prompt, no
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
