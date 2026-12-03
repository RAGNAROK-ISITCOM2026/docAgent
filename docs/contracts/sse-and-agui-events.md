# SSE and AG-UI events — vocabulary, ordering, reconnection, and the three definitions problem

> Deployment unit: api (realtime), web (BFF and browser client)
> Spec sections: 07, 12
> Phase: P0-P1

**Status: specified; partially implemented.** The vocabulary below is read from
[`../../packages/contracts/schemas/agui-event.json`](../../packages/contracts/schemas/agui-event.json),
`../../packages/contracts/openapi/api-v1.yaml` and `../../services/api/app/realtime/`. No stream
has been observed on a deployed stack.

## 1. The rule the whole channel exists to obey

An AG-UI event carries **identifiers, state, progress and codes only**. Never a section body,
a passage, a claim statement, a prompt, a model output, a filename or the user's question. The
browser renders content by fetching the authorised REST resource; the stream only says what is
happening. Two mechanisms enforce it rather than ask for it:

- `agui-event.json` composes `../queues/_queue-envelope.json#/$defs/noContentFields` — the *same*
  guard the message bus uses. One definition, so the two channels cannot drift apart.
- the runtime model `services/api/app/realtime/events.py` is `extra="forbid"`, which makes
  attaching a step's output to an event impossible rather than discouraged.

A consequence worth stating plainly: a captured event transcript is worthless to an attacker, and
therefore safe to keep as a durable journal.

## 2. Server events

Nine event names, a closed enum in all three definitions:

| Event | Emitted when | Carries beyond the common fields |
| --- | --- | --- |
| `run_accepted` | the run is created and authorised | `job_id`, `state` |
| `plan_validated` | the execution plan passed validation | `review_required` |
| `step_started` | a graph node begins | `step_id`, `agent` |
| `step_progress` | progress within a node | `step_id`, `progress` (0..1) |
| `step_finished` | a node completed | `step_id`, `metrics` |
| `step_failed` | a node failed | `step_id`, `error_code`, `retryable`, `reason_key` |
| `approval_required` | the run stops for a human | `review_required`, `review_record_id` |
| `run_completed` | the run finished | `state`, `metrics` |
| `run_cancelled` | the run was cancelled | `reason_key` |

Common required fields in the schema: `event`, `run_id`, `correlation_id`, `sequence`,
`emitted_at`.

- `progress` is the fraction **of the step**, not of the document. A page count would hint at the
  content, so it is not a page count.
- `reason_key` and `error_code` are catalogue keys (`^[a-z0-9._]+$`, `^[a-z_]+$`). A key cannot
  carry an excerpt; a formatted message could.
- `metrics` is restricted to `duration_ms`, `tool_calls_used`, `steps_done`, `steps_total` —
  counters and durations, allowed because none of them reconstructs content.
- `agent` is the closed enum `structurer, analyzer, auditor, editor, verifier, evaluator`. Note
  that `evaluator` can be announced here while no Evaluator contract exists — see
  [`agent-contracts.md`](agent-contracts.md) section 7.

## 3. Client commands

`agui-event.json#/$defs/clientCommand` is a closed enum: `start`, `approve`, `reject`, `cancel`.
The socket is not a generic RPC channel, and a command never carries a permission, a tool name or
a budget. Required: `command`, `run_id`, `correlation_id`. Conditionally required:

- `reason_key` for `reject` — a refusal without a reason cannot be audited;
- `idempotency_key` for `approve` and `reject` — a retried approve must not approve twice.

Every command is re-authorised **at the moment it arrives**, not when the UI offered it.
`services/api/app/realtime/authorization.py` maps `start → job:create`, `approve → run:review`,
`reject → run:review`, and `cancel` to its own action; the run ACL is re-checked on each.

## 4. Ordering, reconnection, heartbeat

- **`sequence` is monotonic per run.** It lets a client detect a *gap* after a reconnect instead of
  silently missing a step. SSE frames carry it as the `id:` field.
- **The journal is the contract.** An event is appended to PostgreSQL `run_events` **before** it is
  published. Redis is only the transport: `services/api/app/realtime/service.py` treats a fan-out
  failure as a degradation, not an error, because the journal already holds the truth. Qdrant and
  Redis are never the source of truth for run history.
- **Resume is bounded.** `MAX_RESUME_EVENTS = 500`. A client further behind than that reloads
  rather than growing API memory. Resume is authorised again (`authorize_subscribe`) before any
  row is returned, so a revoked ACL cannot be replayed around.
- **Resume parameters.** SSE takes `last_sequence` as a query parameter; the WebSocket takes it in
  a `subscribe` message.
- **Heartbeat is not implemented and not in any contract.** `README.md` section 3 requires the
  event vocabulary to cover heartbeat, and `services/api/app/realtime/README.md` records that
  heartbeat is "not implemented at all" with `REALTIME_PING_INTERVAL` and `REALTIME_IDLE_TIMEOUT`
  read but unused. There is no `heartbeat`, `ping` or `keepalive` member in any of the three event
  definitions, and the SSE generator emits no keep-alive comment: it polls the journal on an
  interval instead. A client must therefore not rely on stream liveness as a signal.

## 5. Gap — one wire shape, three definitions

This is the most consequential finding in the folder, because the single-source-of-truth rule in
`../../packages/contracts/README.md` section 5 exists precisely to prevent it.

| | `schemas/agui-event.json` | `api-v1.yaml` inline `AguiEvent` | `app/realtime/events.py` `AguiEvent` |
| --- | --- | --- | --- |
| Properties | 15 on the server-event variant | 6 | 7 |
| Required | `event`, `run_id`, `correlation_id`, `sequence`, `emitted_at` | `event`, `run_id` | `event`, `run_id` |
| Step field name | `step_id` | `step` | `step` |
| Has `emitted_at` | yes | no | no |
| Has `job_id`, `agent`, `state`, `review_required`, `review_record_id`, `retryable`, `metrics` | yes | no | no |
| Client commands | yes, a second closed variant | no | no — commands are parsed ad hoc |
| `noContentFields` guard | yes | no | by `extra="forbid"` |

Consequences a consumer must know about today:

1. **`api-v1.yaml` does not `$ref` the schema file.** It declares its own object. The generated
   TypeScript therefore describes the 6-property inline shape, not the 15-property contract, so a
   browser typed against `@docagent/contracts/api-v1` cannot see `sequence`'s siblings.
2. **`step_id` versus `step`.** The contract names the field `step_id`; the runtime emits `step`.
   A client validating against `agui-event.json` rejects a real event, and a client written
   against the runtime rejects a contract-valid one.
3. **`emitted_at` and `correlation_id` are required by the contract and optional at runtime**
   (`correlation_id` defaults to `None`, `emitted_at` does not exist). Every event the API
   currently produces would fail schema validation.
4. **Client commands are not validated against the contract.** `app/realtime/ws_router.py` reads
   `{"type": ..., "run_id": ..., "last_sequence": ...}`. The contract requires `command` (not
   `type`), `correlation_id`, and an `idempotency_key` on `approve`/`reject`. So the
   "a retried approve must not approve twice" rule is stated in the contract and **not enforced on
   the wire**.
5. **Two event names exist only at runtime.** The WebSocket replies `command_accepted`, and uses
   `step_failed` as a generic validation-rejection reply. `command_accepted` is in no enum.

Fixing this is a contract change, not a code tidy-up: it needs a version decision under
[`versioning-and-deprecation.md`](versioning-and-deprecation.md) and a note in
[`review-notes/`](review-notes/).

## 6. Related

- [`contract-register.md`](contract-register.md) · [`rest-actions.md`](rest-actions.md) · [`error-model.md`](error-model.md)
- [`queue-contracts.md`](queue-contracts.md) — the `noContentFields` guard this channel shares
- [`../../services/api/`](../../services/api/) — `app/realtime/`, the SSE and WebSocket routes
- [`../../apps/web/`](../../apps/web/) — the browser client and the BFF
- [`../architecture/README.md`](../architecture/README.md) — the run sequence (spec 07)
