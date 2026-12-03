# Error model — codes, retryability, and what a client may show a user

> Deployment unit: api, worker-ocr, worker-agent, web
> Spec sections: 08A, 12
> Phase: P0

**Status: specified.** The envelope and the code set are read from
[`../../packages/contracts/schemas/common/error.json`](../../packages/contracts/schemas/common/error.json)
and `../../services/shared/docagent_shared/errors.py`.

## 1. One envelope

`error.json` is the single error shape for every API response.

| Field | Required | Rule |
| --- | --- | --- |
| `code` | yes | A value from the closed 29-member enum below. Stable; it is the client's branch point. |
| `message` | yes | Client-safe, ≤512 characters. **Never** document content, an excerpt, a filename, an email, a prompt, a provider response or a connection string. |
| `retryable` | yes | `false` for every authorization, isolation and policy refusal: retrying cannot help. |
| `correlation_id` | yes | Ties the response to the journal without identifying a person. |
| `retry_after_seconds` | no | Integer ≥ 0, on a back-pressure or quota refusal. |
| `details` | no | **Identifiers, counts and field NAMES only.** The value type is restricted to string/number/boolean/null, and a detail that quoted the offending value would leak it. |

`additionalProperties: false`. There is no `stack`, no `provider_message`, no `raw`, no
`debug` field, and adding one is a review rejection: the envelope's whole purpose is that it can be
returned to a browser and written to a log without a second thought.

**`message` is a catalogue entry, not a formatted internal error.** The UI renders by `code`; the
`message` is a fixed client-safe summary. This is why a reviewer's refusal reason, a report section
title and a finding summary are all `*_key` i18n keys elsewhere in the contract set — a key cannot
carry an excerpt, a formatted string can.

## 2. The code set

Twenty-nine codes, grouped by what a client should do about them.

**Authorization and isolation — never retryable.**
`authorization_denied` · `tenant_isolation_violation` · `corpus_blocked` · `review_required`

**Document lifecycle — never retryable; the caller must change the request.**
`unsupported_media_type` · `payload_too_large` · `page_limit_exceeded` · `duration_limit_exceeded`
· `document_quarantined` · `field_invariant_violated` · `validation_failed` · `not_found` ·
`conflict`

**Fail-closed states — retryable only once the operator has fixed the cause.**
`antivirus_unavailable` (document stays quarantined) · `erasure_incomplete` (the rights request
stays open and access stays blocked)

**Capacity and budget — retryable, with `retry_after_seconds`.**
`quota_exceeded` · `back_pressure_active` · `retrieval_budget_exceeded` ·
`embedding_budget_exceeded` · `provider_budget_exceeded`

**Provider and endpoint.**
`provider_not_activated` (never retryable — there is **no** automatic fallback to a provider the
tenant has not activated) · `provider_unavailable` (retryable) · `endpoint_refused` (never
retryable: a tenant-supplied endpoint that failed the HTTPS / private-address / redirect rules is
refused, and in doubt refused again)

**Pipeline.**
`chunking_failed` · `embedding_failed` · `structure_selection_failed` · `no_evidence` ·
`render_failed` · `internal_error`

**`no_evidence` is a result, not a bug.** A section with no supporting evidence is returned with
`status: unsupported` and an i18n body key. The gap is reported; it is never filled with generated
prose.

## 3. Rules a client must implement

- **Branch on `code`, never on `message`.** The message text may change in a PATCH release; the
  code may not (see [`versioning-and-deprecation.md`](versioning-and-deprecation.md)).
- **Honour `retryable`.** Retrying a `false` is wasted load and, for an isolation refusal, noise in
  the security journal.
- **Never display `details` verbatim** without checking it against the catalogue. It holds field
  names, so it is safe, but it is not written for a reader.
- **A `404` on a document may mean "not yours".** `api-v1.yaml` returns `404` both for a document
  that does not exist and for one the caller may not read, deliberately and identically. A client
  must not infer existence from it, and must not offer a "request access" affordance that leaks
  the distinction back.
- **`correlation_id` is the thing to show a user who needs support.** It is not personal data and
  it is what an operator can trace.

## 4. Codes in events and agent outputs

The code set is reused, narrowed, in two other places — same values, no new ones:

- `agui-event.json` `error_code`: `^[a-z_]+$`, max 64. "Mirrors `common/error.json` codes. The code
  only — no provider message, no stack, no detail value."
- `_agent-envelope.json#/$defs/outcome` `error_code`: "From `common/error.json`. The code only."
  An `outcome` with status `refused`, `failed` or `partial` also requires a `reason_key`.

## 5. Gap — the enum and the exception hierarchy do not match

`error.json`'s description states the enum "Mirrors `docagent_shared.errors` so one failure has one
name everywhere." Measured against the tree, it does not.

`../../services/shared/docagent_shared/errors.py` defines **12** exception codes:
`authorization_denied`, `tenant_isolation_violation`, `corpus_blocked`,
`retrieval_budget_exceeded`, `no_evidence`, `chunking_failed`, `embedding_failed`,
`embedding_budget_exceeded`, `structure_selection_failed`, `render_failed`,
`field_invariant_violated`, plus the base class code `docagent_error`.

- **`docagent_error` is not in the enum.** The base exception's code cannot be represented in the
  wire envelope. Anything raised as the bare base class therefore has no valid `code` to serialise.
- **18 enum values have no exception class:** `antivirus_unavailable`, `back_pressure_active`,
  `conflict`, `document_quarantined`, `duration_limit_exceeded`, `endpoint_refused`,
  `erasure_incomplete`, `internal_error`, `not_found`, `page_limit_exceeded`, `payload_too_large`,
  `provider_budget_exceeded`, `provider_not_activated`, `provider_unavailable`, `quota_exceeded`,
  `review_required`, `unsupported_media_type`, `validation_failed`. Each is produced somewhere by a
  literal string rather than by the shared hierarchy, so "one failure has one name everywhere" is
  currently a goal, not a property.
- **Services also use code-shaped strings that are in neither set.** Observed in
  `../../services/api/app/` and `../../services/worker-ocr/`: `acl_denied`, `role_denied`,
  `corpus_denied`, `access_blocked`, `approval_required`, `antivirus_error`, `quarantine_required`,
  `storage_unavailable`, `ocr_engine_unavailable`, `ocr_page_failed`, `ocr_worker_error`,
  `source_rejected`, `page_cap_exceeded`, `size_cap_exceeded`, `page_budget_exceeded`,
  `duration_budget_exceeded`, `runtime_adapters_unavailable`, `heartbeat_unavailable`,
  `callback_unavailable`, `step_failed`, `jobs_failed`. Some are internal and never reach a
  response; the register cannot currently prove which, because nothing validates an outbound
  `code` against the enum.

**What this means for a reviewer.** The enum is strict, so a response built through the generated
model cannot carry an unlisted code. But nothing in `services/` imports the generated model (see
[`contract-register.md`](contract-register.md) section 6), so today the enum constrains the
*contract* and not the *traffic*. Closing this is a two-sided change — extend the hierarchy, or
narrow the enum, then validate on the way out — and needs a version decision plus a note in
[`review-notes/`](review-notes/).

## 6. Related

- [`rest-actions.md`](rest-actions.md) — the per-operation failure modes
- [`sse-and-agui-events.md`](sse-and-agui-events.md) · [`queue-contracts.md`](queue-contracts.md) · [`agent-contracts.md`](agent-contracts.md)
- [`versioning-and-deprecation.md`](versioning-and-deprecation.md) — how a code may be added or removed
- [`../../services/api/`](../../services/api/) · [`../../services/shared/`](../../services/shared/)
- [`../runbooks/09-log-leak-incident.md`](../runbooks/09-log-leak-incident.md) — what to do if an error line ever carries content
