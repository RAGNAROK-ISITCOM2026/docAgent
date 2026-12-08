# 0023 - A conversational assistant answers through the worker, unreviewed, and only proposes
Status: accepted
Date: 2026-12-08
Deciders: maintainer
Spec sections: 04, 06, 07, 08, 08A-D, 09, 11
Phase: P1

## Context

The French design source ([`../../docagent.html`](../../docagent.html)) specifies agents that
produce cited, human-reviewed reports. Users also need quick answers: "what is in this document",
"where do I review", "how do I export". The web unit ships a floating assistant UI (commit
`e97d681`) that needed a backend. The lead published the public contract in
`packages/contracts/openapi/api-v1.yaml` 1.7.0 (`/assistant/messages`, `AssistantMessage`,
`AssistantReply`, `AssistantAction`) before this record.

Constraints that shape the decision, as *implemented* before it:

- The API holds no LLM key. Only worker-agent calls a provider, through
  `orchestrator/adapters/anthropic_extractor.py` and the platform-key reference
  (`llm_keys.py`, mode `C_platform_key`), with the target resolved by the API
  (`jobs/run_command.py:resolve_llm_target`).
- RabbitMQ carries references only (`queues/_queue-envelope.json`).
- Every formal report requires a recorded human review (ADR 0013), and the Decision Maker can never
  remove it (ADR 0012).
- The VPS is already over its 1 GB free-RAM floor ([`../../infra/capacity/budget.md`](../../infra/capacity/budget.md)
  section 2); a new container is not affordable.

## Decision

Chat replies are produced by worker-agent, inside its existing process, by the tenant's activated
provider (mode `C_platform_key`), are labelled AI and NOT human-reviewed, and may only PROPOSE one
action from a closed allowlist, which the user executes with their own rights.

Concretely (*implemented* in this change):

- `POST /api/v1/assistant/messages` (role gate `qa:ask`; with `document_id`, the document is read
  under the caller's ACL **before** anything is stored) stores the user's turn in
  `assistant_messages` (migration `0024`) and publishes `assistant.reply` carrying
  `{identity, message_id, attempt}` only. Before it is stored: its own quotas
  (`assistant_messages_per_hour`, 300/hour per tenant, and `assistant_messages_per_user_hour`,
  60/hour per user), the tenant's daily LLM ceiling (`llm_cost_micros_per_day`,
  `llm_tokens_per_day`, read before publishing; an unreadable counter refuses), and back-pressure
  on `assistant.reply`'s OWN depth. The queue is declared `x-overflow: reject-publish`, so a full
  queue fails the publish and the turn settles `failed: publish_failed`. An asker with no `users`
  row is refused (`asker_not_registered`, nothing stored), because `owner_user_id` is the
  subject-erasure key and is NOT NULL. A conversation is about one document (or none): a message
  naming a different document in an existing conversation is refused
  (`conversation_document_mismatch`).
- worker-agent polls `assistant.reply` alternately with `agent.run` in the same loop
  (`AgentRunWorker.run(side=...)`), prefetch 1 on each, so neither queue starves the other.
- The worker reads `GET /internal/v1/assistant/messages/{id}/context` as the agent service: the
  user's words, the last 10 turns of that conversation (same tenant, same user, SAME document, each
  turn's document re-checked as still readable and not frozen), the user's roles (as recorded at
  send time; roles arrive per request from `edge-auth` and the API stores none) after re-checking
  that the user is still a member of the tenant, and
  locale, the LLM target resolved exactly like a run's, and — only if the user may read the
  document NOW — at most 40 blocks / 24 000 characters of it, chosen by lexical overlap with the
  question. The API records which blocks it served.
- The model must answer STRICT JSON `{text, citations: [block_id], action | null}`
  (`output_config` json_schema). Citations are kept only for served blocks; an action only if its
  kind and values are allowlisted (worker) and every id it names is readable by the user now (API).
  Anything else is dropped, never stored.
- Failures settle the turn with a code: `unavailable` (no activation, refused target, document no
  longer readable, provider refusal) or `failed` (invalid model output, truncation, budget, a
  transient fault that survived one retry). A transient fault is retried once, bounded by the
  broker's `redelivered` flag, never by `attempt`.

### Why chat skips review when reports do not

A report is a deliverable: it can be exported and can affect a person, so ADR 0013 makes a recorded
human decision mandatory and nothing here changes that. A chat reply is a conversational aid shown
only to the user who asked, labelled `reviewed: false` in the contract and in the UI. It cannot
settle a run, cannot be exported, grants nothing, and its proposed action is a button the user
must click — which then goes through the normal, reviewed paths (`start_analysis` creates a run
that will itself require review; `export` exports only an approved report).

### Sensitivity of a document-less chat

The provider gate (`llm/gateway.py`) refuses Sensitive content to an external provider. A chat
with a document carries that document's sensitivity. A chat with no document carries only the
user's own words, sent deliberately, and is resolved at `confidential` (Personal). This is a
judgement, not a measurement: a user can type special-category data into a chat box, and nothing
classifies it. The privacy notice must say that chat text goes to the activated provider.

## Options rejected

- **The API calls the provider directly** — puts a provider key in the request-path process and
  makes the browser plane a provider client; refused by the maintainer and by CLAUDE.md section 1.
- **A separate assistant container** — independent scaling is not needed at hackathon load, and
  the VPS has no RAM row for it (budget.md); the worker already holds the client and the key path.
- **Reviewed chat** — a human gate on every chat message makes the feature unusable, and the
  reply has no consequence that review exists to control.
- **Letting the assistant execute actions** — it would act on instructions that can come from
  document text (prompt injection); proposals plus a user click keep authority with the user.
- **Streaming tokens over WebSocket** — the contract is request/poll; streaming adds a content
  path through the realtime plane, whose events carry identifiers only.

## Consequences

- Easier: users get quick, cited answers and navigation help; the UI shows `reviewed: false`.
- Harder: a second queue in one process. A long run delays chat (and a chat call, at most
  two 40 s provider attempts plus two 10 s internal calls, under ~100 s, delays the next run
  poll); the heartbeat is touched before and after each assistant poll so the 120 s liveness
  check holds. Measured on neither the workstation nor the VPS.
- A turn still `queued` or `running` 10 minutes after it was sent is settled
  `failed: reply_timed_out` the next time it is read (by the user or the worker).
- Provider spend: one call per message, `max_tokens` <= 4096 with `output_config.effort = "low"`
  (thinking tokens count toward `max_tokens`), priced and logged
  (`assistant.llm.call`: ids, model, tokens, duration, cost). The worker reports each call's
  tokens and cost with the reply (or the refusal) and the API adds them to the tenant's daily
  counters, which gate the next message. Recording fails open (the money is spent); the gate
  fails closed.
- The worker refuses to start if `assistant.reply` does not exist; the API declares it at startup
  and the worker depends on a healthy API (compose), and `scripts/broker-topology.sh` lists it.
- Watch: `assistant.settled` rates by `error_code`, `assistant.llm.call` cost, queue depth of
  `assistant.reply` and its DLQ.

## Compliance impact

- New store `assistant_messages` (personal data: the user's words, replies that may quote a
  document, the asker's handle, cited block ids): **7 days**. `expires_at = created_at + 7 days`
  is written by the API and CHECK-capped; every read excludes expired rows. Physical deletion is
  the retention sweep (`purge_stores.py`), which is **not yet scheduled** (see the "No retention
  purge job" gap in `docs/compliance/12-dpia-screening.md`), so expired rows stay on disk,
  unreadable, until it runs. Erased by document and by subject (`owner_user_id` NOT NULL, so no
  row escapes the subject plan). The legal basis and purpose for chat are **not validated**: the
  register lists `contract` as a proposal that the operator and tenant must confirm. Registered in
  [`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md),
  [`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md) and
  `services/api/app/privacy/` (retention, stores, checklists, erasure and purge specs).
- New transfer: the user's message, up to 10 previous turns and up to 24 000 characters of a
  document the user may read go to the activated provider (Anthropic, platform key), the same
  sub-processor and region as agent runs; no new sub-processor. Sensitive documents follow the
  existing provider gate.
- DPIA screening entry: [`../compliance/12-dpia-screening.md`](../compliance/12-dpia-screening.md)
  section 4; sensitivity note: [`../compliance/08-data-sensitivity-policy.md`](../compliance/08-data-sensitivity-policy.md)
  section 6.

## Verification

- `services/api/tests/transport/test_assistant.py` — validation, own-message-only, cross-tenant
  404, document ACL refused before storing, quota, revoked grant at context time, citation and
  action filtering, refusal codes, write-once reply, no message text in logs.
- `services/worker-agent/orchestrator/tests/test_assistant.py` — fake model: happy path, invalid
  JSON settles `failed`, injected block text yields no out-of-allowlist action, provider refusal
  settles `unavailable`, redelivery bounded, loop alternation.
- `packages/db/tests` — migration declarations and both registers.
- Not verified: a real Anthropic call (no key is used in tests), the Docker image, and latency or
  memory on the VPS.

## Related

- [`README.md`](README.md) — the ADR rules and lifecycle
- [`index.md`](index.md) — the decision index
- [`0013-mandatory-human-review.md`](0013-mandatory-human-review.md) — unchanged for reports
- [`../contracts/review-notes/0007-assistant-messages.md`](../contracts/review-notes/0007-assistant-messages.md)
