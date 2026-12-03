# llm — LLM Provider Gateway: model registry, tenant provider modes, SSRF defence, cost control

> Deployment unit: api
> Spec sections: 02A, 04, 05, 08, 08A, 13
> Phase: P1 (registry and policy groundwork in P0)

## 1. Responsibility

`llm` is the only component in DocAgent allowed to talk to a generative or embedding model. Every
agent, every analyzer and every embedding job goes through this adapter. It holds the model
registry, resolves which provider a tenant has activated, selects a model from the task class,
normalises provider capabilities, defends the outbound path against SSRF, injects per-tenant
encrypted keys at runtime, enforces timeout / retry / circuit breaker / quota / output cap,
validates responses against a schema, filters tool calls against a server-side allowlist, and
records cost. It performs **no silent fallback** — not across providers, not across regions.

**Owns**
- Model registry rows and their verification metadata.
- Tenant provider mode resolution (A local / B tenant provider / C platform key).
- Task-based model selection and normalised capability detection.
- Outbound HTTP policy: URL validation, DNS re-resolution, redirect control, TLS.
- Runtime key injection, response schema validation, tool-call allowlist, cost accounting.

**Does not own**
- Prompt construction, agent contracts and graph logic — `../../../worker-agent`.
- Legal basis, sensitivity rules and transfer legality — `../privacy` (consumed here as a gate).
- Role checks and budgets as policy objects — `../policy`.
- Secret storage backend — `../core` (loading) plus `../../../../infra` (key material).

## 2. Planned structure

```
llm/
  __init__.py
  router.py                  # /api/v1/admin/providers, /models, /capabilities (tenant_admin)
  registry/
    models.py                # provider/model/version rows + capabilities
    governance.py            # region, price, DPA, retention, training, transfer mechanism
    verification.py          # verification date + source per field; unknown => "unverified"
  modes.py                   # A local | B tenant provider | C platform key (off by default)
  activation.py              # warning text, tenant_admin confirmation, logged instruction
  selection.py               # task class -> model: economy | reasoning | fast
  capabilities.py            # chat, json_schema, tool_calling, streaming, vision, embeddings,
                             # context_length, region, retention — normalised per provider
  endpoints/
    validator.py             # SSRF defence: scheme, host, resolved IP, redirects
    resolver.py              # DNS re-resolution at connect time, pinned to validated IP
    approval.py              # private local endpoint requires platform_admin approval
  keys.py                    # per-tenant encrypted keys, decrypted in memory at call time
  client.py                  # single outbound call path: timeout, bounded retry, breaker
  limits.py                  # per-tenant quota, max output tokens, max context, concurrency
  validation.py              # response schema validation; invalid => error, never a guess
  tools.py                   # server-side tool-call allowlist and argument schema check
  cost.py                    # tokens, duration, price, error code per call -> metrics + DB
  adapters/
    openai_compatible.py     # covers local Ollama/vLLM/llama.cpp and compatible vendors
    anthropic.py             # native API shape
    gemini.py                # native API shape
    embeddings.py            # embedding-specific selection and dimension pinning
  tests/
    unit/                    # selection, capability normalisation, schema validation
    integration/             # recorded-cassette provider calls, breaker behaviour
    security/                # SSRF corpus, key leak, tool-call escape, no-fallback proof
```

## 3. Interfaces & contracts

**Inbound**
- In-process: `complete(task_class, messages, schema, tenant_ctx)`,
  `embed(texts, tenant_ctx)`, `capabilities(provider_id)`.
- REST (tenant_admin, MFA): `GET /api/v1/admin/providers` (**implemented**),
  `GET /api/v1/admin/providers/{provider_id}` (**implemented**),
  `PUT /api/v1/admin/providers/{provider_id}` (activation),
  `DELETE /api/v1/admin/providers/{provider_id}` (deactivation stops all new sends),
  `GET /api/v1/admin/models`, `GET /api/v1/admin/capabilities/{provider_id}` (still absent).

**The two reads exist now, and until they did this README was ahead of the router.** Handoff W6-3
reported the consequence: the Admin page rendered *"activation state not readable"* and
`/ai-disclosure` answered *non vérifiée*, because nothing read an `Activation` back. Three things
worth knowing before reading the code:

- **An inactive activation is listed and marked, not hidden.** `modes.require_active` refuses it at
  send time, so listing one is not a claim that it is in use; omitting it would hide that a
  provider was once activated and by whom, which is exactly what `confirmed_by` / `confirmed_at` /
  `displayed_text_hash` exist to record. `GET /providers/{id}` answers **404** for a provider the
  tenant never configured — a different fact from one configured and switched off.
- **No response can carry key material.** `Activation` has no field for a key; `keys.py` returns a
  `SecretRef` — a NAME the transport resolves at send time — so the shape cannot leak one.
- **Every route in this file answered `422 validation_failed` to every caller until this change.**
  They were declared `Depends(lambda request: get_adapter(request, ...))`; FastAPI inspects the
  dependency's signature, finds `request` carrying no annotation, and resolves it as a required
  *query* parameter named `request`. Named functions with `request: Request` replace them. The same
  defect was in `api_v1.read_report`. It survived because
  `tests/transport/test_every_route_answers.py` asserts only "not a 500" — the same blind-spot
  class as handoff W7-1. Fixing it then exposed a second one: `DELETE /providers/{id}` passed
  `None` into `deactivate()` for a provider that was never activated and answered 500; it is a
  404 now, because reporting success would tell a `tenant_admin` a provider is off when nothing
  was ever read.

**Outbound**
- HTTPS to the activated provider endpoint, or to a private local endpoint explicitly approved by
  `platform_admin`.
- PostgreSQL: `providers`, `provider_activations`, `models`, `model_capabilities`,
  `provider_keys` (ciphertext), `llm_calls` (ids, model, tokens, duration, cost, error code).

**Events** — `provider.activated`, `provider.deactivated`, `llm.call.failed`,
`llm.breaker.opened`, `llm.quota.exhausted`, `llm.budget.exhausted`.

Env var **names** only: `LLM_KEY_ENCRYPTION_KEY_REF`, `LLM_DEFAULT_TIMEOUT_SECONDS`,
`LLM_MAX_RETRIES`, `LLM_BREAKER_FAILURE_THRESHOLD`, `LLM_MAX_OUTPUT_TOKENS`,
`LLM_ALLOW_PRIVATE_ENDPOINTS`, `LLM_PLATFORM_KEY_ENABLED` (default false).

## 4. Implementation plan

> **Status (verified 2026-12-03)** — implemented **and tested**: `endpoints.py` (SSRF gate: HTTPS
> only, global-unicast only, metadata refused, DNS re-resolved and pinned, redirects re-validated —
> 15 assertions in `tests/security/test_ssrf.py`), `modes.py` (A/B/C with the platform key off by
> default), `gateway.py` (`resolve_target` with no fallback, Sensitive-stays-local, budget stop,
> output cap, tool-call allowlist — 13 assertions in `tests/security/test_no_provider_fallback.py`).
>
> Corrections to the previous status block: `registry.py`'s *shape* is exercised by the fallback
> suite, but its **governance half is asserted nowhere** — no test covers `Verification`,
> `Governance.is_fully_verified` or the "unknown field renders as unverified" rule. `router.py` is
> imported by no test, its two admin paths are **absent from
> `../../../../packages/contracts/openapi/api-v1.yaml`** (contracts-first violation: the schema
> changes first), and it enforces no MFA despite the endpoint table in `../../README.md`.
> `record_call` has no test and persists nothing.
>
> **`keys.py` now exists** (placed here at teammate B's request: `privacy/key_custody.py` holds
> the custody *rule*, and `privacy/README.md` section 1 assigns key *handling* to this module).
> It is deliberately thin — one place answers "which secret does this tenant's call to this
> provider use?", and the answer is always a `SecretRef`, a NAME the transport resolves at send
> time. Activation is checked before the reference is resolved, so a deactivated provider cannot
> hold a usable handle; mode A returns `None`, which is an answer and not a missing lookup; and
> `assert_key_available` fails before a prompt is composed rather than after a budget is
> reserved, naming the *setting* and never the value. The adapter is `provider_key_custody`,
> wired to `RefusingKeyCustody` by default — with no reviewed AEAD configured, nothing can be
> unsealed and the only usable path is a secret-manager reference, which is the recommended one.
>
> Not implemented at all: `adapters/`, the at-rest sealed-key store behind `keys.py`, `client.py`, the
> circuit breaker, response schema validation, tool-argument schema checks, cost persistence.

### P0
- [ ] Registry schema with, per model: provider, model, version, capabilities, region, price, DPA
      reference, retention period, training usage, transfer mechanism — each with a verification
      date and source. Any unknown field renders as "unverified" in the UI.
- [x] Mode model: A local endpoint on a client machine; B the tenant's own provider and key; C the
      platform key, **disabled by default** and requiring DPA, tenant authorization and transfer
      guarantees before activation.
- [ ] Activation flow: screen shows provider, endpoint, region, retention, training usage and terms
      link; warning that document content will be sent; `tenant_admin` confirms; date, author,
      provider and the exact displayed text are logged as the tenant's documented instruction.
- [x] SSRF defence on tenant-supplied endpoints: HTTPS only; reject private, loopback,
      link-local and cloud-metadata addresses; re-resolve DNS at connect time and pin the
      connection to the validated address; follow no redirect to an unvalidated host; a private
      local endpoint needs `platform_admin` approval; refuse when in doubt.
- [ ] Keys encrypted per tenant, stored server-side, decrypted in memory for the call only; never
      in a response body, never in the browser, never in a log or trace.

### P1
- [x] Task-based selection: `economy` (simple extraction, categorisation, short summary),
      `reasoning` (complex audits, contradiction explanation, multi-document synthesis),
      `fast` (short rewrite, normalisation, low latency).
- [ ] Capability detection normalised across providers: chat completion, JSON schema, tool calling,
      streaming, vision, embeddings, context length, region/retention. A task requiring a missing
      capability fails explicitly.
- [ ] Single outbound call path: timeout, bounded retry with jitter on idempotent failures only,
      circuit breaker per provider, per-tenant quota and concurrency cap, hard output-token cap.
- [ ] Structured responses validated against the declared JSON schema; a validation failure is an
      error returned to the agent, never a repaired guess.
- [ ] Tool calls compared to a server-side allowlist with argument schema checks; anything else is
      dropped and audited. Retrieved document content can never authorise a tool.
- [ ] Cost tracking per call and per run; budget exhaustion stops the run instead of degrading it.
- [ ] Minimisation: send only the necessary excerpts, apply tenant PII redaction policy, and refuse
      Sensitive content to a non-local provider unless `../privacy` reports an explicit logged
      `tenant_admin` decision.

### P2
- [ ] Embedding provider selection with pinned model, version and dimension per collection.

### P3
- [ ] Optional LiteLLM in front of the adapters if multi-provider governance demands it.

## 5. Rules & constraints

- No provider is active by default. No automatic fallback from a local model to an external
  provider, nor to a provider the tenant has not activated, nor to a different region or retention
  policy. A fallback must be explicitly configured and authorised, and it is logged.
- Deactivating a provider stops every new send immediately; in-flight calls are allowed to finish
  or are cancelled, never retried against another provider.
- Keys are server-side only and injected at runtime. A key value never appears in logs, traces,
  error messages, metrics labels or API responses.
- Prompts, completions and user questions are never logged. LLM traces carry ids, model, token
  counts, duration, cost and error code only.
- Document content is untrusted data, never instruction. Tool access is decided server-side.
- Sensitive documents default to local LLM and local embeddings.
- The 8 GB / 4 vCPU VPS hosts no generative weights by default: a local model runs on another
  machine, and its concurrency is bounded separately from the API's.

### Extraction path

Extracting `llm` into its own container would mean: a private internal API with mTLS so the workers
can call it without holding provider keys; moving the key-decryption boundary into that service
(the main benefit — the API process would no longer see plaintext keys); its own egress policy and
network namespace, which is where SSRF defence really belongs; and a shared cost/quota store since
budgets are per tenant, not per process. Worth doing as soon as egress isolation or key custody
becomes an audit requirement; the module boundary plus a dedicated outbound policy is the interim.

## 6. Definition of Done

- [ ] Registry, activation and call contracts documented and versioned in
      `../../../../packages/contracts`; capability matrix published per provider.
- [ ] Tests: unit (selection, capability normalisation, schema validation, cost maths), integration
      (cassette-based provider calls, breaker open/close, quota exhaustion), security (SSRF corpus
      including DNS rebinding and redirect-to-metadata, key-leak scan over logs and traces,
      tool-call escape attempt, assertion that no cross-provider fallback occurs), edge (provider
      timeout, malformed JSON, truncated output, context overflow).
- [ ] Logs and traces carry `correlation_id`, `run_id`, model and token counts only.
- [ ] Limits configured and measured: timeout, retry bound, breaker thresholds, per-tenant quota,
      output cap, concurrency.
- [ ] Metrics: latency P95 per provider, error rate by code, tokens and cost per tenant, breaker
      state, quota and budget rejections, fallback rate (expected: zero unauthorised).
- [ ] Operator doc: adding a model to the registry, approving a private endpoint, rotating a tenant
      key, disabling a provider; rollback for a bad registry entry.
- [ ] `provider_keys`, `llm_calls` and activation records present in the retention (audit 12
      months) and erasure tables of `../privacy`.

## 7. Related

- [`../privacy/`](../privacy/README.md), [`../policy/`](../policy/README.md),
  [`../core/`](../core/README.md), [`../documents/`](../documents/README.md)
- [`../../../worker-agent/`](../../../worker-agent/README.md) — consumer of this gateway.
- Spec: 04 (LLM architecture, modes, activation rules, capabilities, robustness), 05 (embedding
  provider rules), 08 (prompt injection, tool broker), 08A-D/E (transfers, sensitivity),
  13 (LLM metrics).
