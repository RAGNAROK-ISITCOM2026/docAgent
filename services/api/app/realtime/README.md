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
  execution.py             # the Executor behind those commands: what they actually DO
  events.py                # AG-UI envelope, event type enum, sequence numbers
  journal.py               # PostgreSQL run_events: append-only durable source of truth
  fanout.py                # Redis pub/sub consumer; notification transport only
                           #   (publish side: composition.RedisFanout, best effort by contract)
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

**Events** — the AG-UI envelope is
`../../../../packages/contracts/schemas/agui-event.json#/$defs/serverEvent`, and `events.py`
mirrors it field for field with `extra="forbid"`:

```
required:  event  run_id  correlation_id  sequence  emitted_at
optional:  job_id  step_id  agent  progress  state  review_required  review_record_id
           reason_key  error_code  retryable  metrics{duration_ms, tool_calls_used,
                                                      steps_done, steps_total}
```

`sequence` is the **resume cursor**: monotonic per run, assigned by the journal, and sent as the
SSE `id:` so a reconnecting client replays the gap after `last_sequence` instead of silently
missing a step. `tenant_id` is **not** in the envelope — it is a column on the journal row and is
stripped before any frame reaches a client, on both transports. There is no `payload` field and no
free-text field of any kind, which is what makes the whole stream journallable.

Eight of the optional fields are **live-only**: `agui_event_journal` (migration 0007) has no
column for `job_id`, `agent`, `state`, `review_required`, `review_record_id`, `reason_key`,
`retryable` or `metrics`, so a replayed stream is narrower than the live one. That is the right
direction for a 7-day transport journal whose job is to fill a reconnection gap — the
authoritative trail is `audit_log` — but it is a real asymmetry, recorded here rather than
assumed.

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
> **`execution.py` (new, wave 1) — the commands now actually do something.** `ws_router` called
> `dispatch(...)` **without** `execute=`, so the branch in `commands.dispatch` that runs the
> command never fired. Every `start`, `approve`, `reject` and `cancel` was validated, authorized,
> **memoised as executed** and acknowledged with `command_ack` while nothing happened — and
> because the acknowledgement was remembered, a correct retry replayed the fake answer instead of
> repairing it. A reviewer's approval was permanently recorded as done and was not done. The
> `Executor` type alias (`commands.py`) now has an implementation, `ws_router` builds it once per
> socket and passes it, and each command has one side effect and one AG-UI event:
> `start` creates an agent job on exactly the path `POST /jobs` takes (same quota, same
> back-pressure, same row-before-publish) → `run_accepted`; `cancel` records the run state and
> publishes nothing, because a "stop" on the bus would race the work it is trying to stop →
> `run_cancelled`; `approve`/`reject` record the decision through `RunRepository.record_review`
> → `step_finished` with `review.approved` / `review.rejected` in the step key rather than in free
> text. 11 assertions in `tests/unit/test_realtime_execution.py`.
> The decision is attributed to `context.user_id`, on the socket and on `POST /runs/{id}/review`
> alike; `reviewed_by` is required and a blank one is refused `authorization_denied`
> (`reason_code=reviewer_missing`) instead of being stored as `"unknown"`.
>
> **`emit()` has a production caller.** It previously had none, so `run_events` was never written
> and the SSE generator (`ws_router.py`) looped on `asyncio.sleep(1.0)` emitting nothing for the
> life of the connection. It is now called by the command executor and by all three
> `/internal/v1` worker callbacks, so the journal fills and the stream has something to replay.
> The generator also gained a 900 s bounded lifetime (the client resumes from `last_sequence`, so
> recycling costs nothing and a forgotten tab stops pinning a worker) and a `: keepalive` comment
> frame, which carries no data by construction.
>
> **`composition.RedisFanout` is the publish side.** Consistent with "Redis is cache-only":
> pub/sub stores nothing at all. The journal is written *first*; a fan-out failure logs
> `realtime.fanout.degraded` and is tolerated, because a reconnecting client replays from
> PostgreSQL. The channel is `rt:<tenant_id>:<run_id>`, so a subscriber cannot listen to another
> tenant's run.
>
> **`AguiEvent` now satisfies its schema (wave 2).** It did not: the app had `step`, the contract
> had `step_id` plus nine fields the app lacked, and the contract required `correlation_id`,
> `sequence` and `emitted_at` where the app defaulted them. The lead ruled that the contract wins
> and the app moves, for three reasons worth keeping: `agui-event.json` is what the generated
> TypeScript derives from, so `apps/web/lib/agui.ts` already validated against that shape;
> `step_id` matches the repository's `*_id` convention; and `emitted_at`, `review_required` and
> `review_record_id` are what a reviewer's audit trail needs. Measured clean on all five drift
> axes (field names, both required directions, enum value sets).
>
> Three consequences that were not obvious from the rename:
> * The executor's step keys moved from `review.approved` to `review_approved` — `step_id` is
>   `^[a-z0-9_-]+$`, so the dotted form the browser would have *refused* was being sent on exactly
>   the events that tell a reviewer their decision landed.
> * `correlation_id` becoming required removes a latent stream death: the journal row round-trips
>   back through `AguiEvent` on resume, so a row written without one was a row the SSE generator
>   refused mid-stream.
> * `/internal/v1` now validates the stream-bound callback fields against the envelope's own
>   types at the boundary. Both callbacks write their domain row *before* they journal, so a value
>   the route accepted and the envelope then refused would have left the run or the document
>   updated, no event emitted, and a 500 on the wire.
>
> **The WebSocket subscribe branch no longer bypasses the envelope.** It did
> `send_json(row)` on the raw journal row while the SSE path beside it validated the same row, so
> the socket shipped `tenant_id` to the browser and would have streamed any column later added to
> the journal unexamined. Both transports now go through one `_event_of(row)` helper. This also
> became unavoidable rather than merely desirable: the row carries an aware `datetime` for
> `emitted_at`, which `json.dumps` cannot serialise.
>
> **Heartbeat, back-pressure, connection caps, the subscription registry and the Redis
> subscriber are now implemented (2026-12-06).** The socket is three tasks — receive, send,
> heartbeat — and one `RealtimeHub` per process:
>
> * `subscriptions.RealtimeHub` registers each connection, enforces
>   `REALTIME_MAX_CONNECTIONS_PER_USER` / `..._PER_TENANT` / `..._PER_PROCESS` (a refused upgrade
>   closes `1013` with `reason_code=connection_limit`), tracks which run each connection may
>   receive, stamps the `acl_version` it was authorized under, and owns one bounded `SendQueue`
>   per connection.
> * `backpressure.SendQueue` is a bounded deque plus an `asyncio.Event`, not an `asyncio.Queue`:
>   `close()` must wake a consumer parked in `get()` (every close path does), and no frame may be
>   lost to a timeout race because the sender never cancels its read. A full queue is a **slow
>   consumer**, closed with `1013`; the drop is logged as `realtime.slow_consumer`.
> * `heartbeat.Heartbeat` pings every `REALTIME_PING_INTERVAL` and closes a peer that sent nothing
>   for `REALTIME_IDLE_TIMEOUT` with `1001`. Both are monotonic-clock measurements; only an
>   *inbound* frame resets the idle clock, so a vanished peer cannot look alive. A client `ping`
>   is answered `pong`; a malformed frame is refused as `validation_failed` without dropping the
>   socket.
> * `fanout.RedisFanoutSubscriber` consumes `rt:*` and routes into the hub. It retries forever and
>   is best effort by contract: while it is down the client still replays from PostgreSQL, and
>   every later subscribe re-authorizes against the stored ACL version. The SSE fallback still
>   polls the journal — that is the documented degraded mode, not a new gap.
> * An ACL bump notifies the hub (`AclVersionRegistry(..., notifier=hub)`): every connection on the
>   tenant stamped with an older version has its subscriptions dropped and is closed `1008`, so a
>   socket opened before a revocation cannot keep receiving after it.
>
> Every outbound frame — replay, ack, refusal, ping — goes through the one bounded queue, so a
> slow client cannot make one path grow memory while another is bounded. The send loop dedupes by
> `(run_id, sequence)`: a local publish and the Redis copy of the same event arrive twice, and the
> second is dropped.
>
> The event-type enum matches the contract; the P1 item below listing `run.started` /
> `finding.created` / `suggestion.created` is stale README prose, not a code gap.

The counter-intuitive part is worth keeping in mind when extending it: `_decide` denies only on
>
> **`run_access_provider` is now real** (`composition.PostgresRunAccess`): `runs -> jobs ->
documents` with `document_acl` beside it. Its absence was not a missing feature but a broken
surface — it returned `documents=()`, `authorization._decide` denies on an empty tuple, and so
every subscribe was refused `acl_denied` and the SSE route, the WebSocket, `GET /runs/{id}`, the
review route and the report route were all unreachable.

The counter-intuitive part is worth keeping in mind when extending it: `_decide` denies only on
the documents it is **given**, so a *partial* document set authorises against a subset and is a
silent widening. Every join after `runs` is therefore a LEFT JOIN — a document with no grant row
comes back with no grants and denies, instead of disappearing from the set. The paths the join
cannot see are listed in `composition.PostgresRunAccess`'s docstring; the one that can over-grant
today is a run naming more than one document, because `jobs` has a single `document_id` column.

`run_repository` and the rest are registered but provisional: `runs` has no column
> for a review decision and no join to the documents a run touched, so `default_run_access`
> returns an empty `documents` tuple — and `authorization._decide` *denies* on an empty set rather
> than defaulting to allow, which is the fail-closed direction. Real per-run document ACLs need
> the migrations listed in `../composition.py`.

### P0
- [x] Authenticate the handshake from trusted-proxy identity headers only; reject anonymous
      upgrades and log the attempt as a security event. *(`core.identity` middleware, before the
      router; `test_an_upgrade_from_an_untrusted_peer_is_closed_with_1008`.)*
- [x] Authorize per run on `subscribe`, and re-check on every ACL version change broadcast by
      `../policy`; drop subscriptions that no longer pass. *(`authorization.authorize_subscribe` on
      every subscribe; `AclVersionRegistry(notifier=hub)` closes stale connections with `1008`.)*
- [x] Append every event to `run_events` **before** publishing to Redis; the journal is the contract.
- [x] Monotonic `sequence` per `run_id`; clients reconnect with `last_sequence` and get the gap.
- [x] Heartbeat with `REALTIME_PING_INTERVAL` / `REALTIME_IDLE_TIMEOUT`; close cleanly with a code
      the client can distinguish from a network failure. *(`heartbeat.py`; idle close is `1001`, a
      client `ping` is answered `pong`.)*
- [x] Backpressure: bounded per-connection send queue; a slow consumer is disconnected with a
      resumable code rather than allowed to grow API memory. *(`backpressure.py`; close `1013`.)*
- [x] Connection limits: `REALTIME_MAX_CONNECTIONS_PER_USER`, `..._PER_TENANT`, `..._PER_PROCESS`.
      *(`subscriptions.RealtimeHub.open`; refused upgrade closes `1013` with
      `reason_code=connection_limit`.)*
- [x] Commands validated with Pydantic, authorized through `../policy`, and idempotent by
      `command_id`; `approve` re-checks permission **at approval time**. *(`commands.py`;
      `test_a_replayed_approve_approves_exactly_once`, `test_three_retries_still_execute_once`,
      `test_the_same_key_with_a_different_command_is_a_conflict`,
      `test_a_command_without_an_idempotency_key_is_refused`,
      `test_authorization_is_rechecked_on_the_replay_not_served_from_the_store`. The contract names
      the field `idempotency_key`, not `command_id`.)*
- [x] Event payloads carry ids, statuses, counts and timings only — no document text, no prompt, no
      LLM response. *(asserted on the journal row the executor writes, not only on the envelope.)*
- [x] A command has an effect: the `Executor` is implemented and passed, so `command_ack` means
      the command ran. A replay still runs it zero extra times.
- [x] Every event the API itself emits is appended to the journal through `emit()` — the command
      executor and the three `/internal/v1` worker callbacks are its callers.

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
  degrades to journal polling — it never becomes the source of truth. The journal is appended
  **before** the fan-out, and a fan-out failure is logged and tolerated for exactly that reason.
- An acknowledgement must never outrun the effect. The idempotency record is written *after* the
  command has run, so a crash between the two re-runs the command rather than memoising a lie.
- An SSE connection is bounded (900 s) and resumable; the resume window is 500 events. A client
  further behind reloads instead of growing API memory.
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

- [x] AG-UI event enum and envelope documented and versioned in `../../../../packages/contracts`;
      the SSE fallback uses the same envelope. *(`schemas/agui-event.json#/$defs/serverEvent`;
      `events.py` mirrors it field for field and the drift gate measures it on five axes. Both
      transports build their frame from the one `AguiEvent`, so SSE and WebSocket cannot
      disagree about the same journal row.)*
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
