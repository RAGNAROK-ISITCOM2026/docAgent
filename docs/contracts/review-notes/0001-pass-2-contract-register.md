# 0001 - The prose contract register written against the committed schemas
Date: 2026-12-03
Reviewer: unassigned — **this note is not yet reviewed**
Verdict: PATCH (documentation only; no schema, no `VERSION`, no generated artefact touched)
VERSION: 1.0.0 -> 1.0.0 (unchanged)

## What changed

`docs/contracts/` held only `README.md`. The eleven documents its plan names, plus this
`review-notes/` folder, were written: the register index, the REST/SSE action table, the event
vocabulary, the queue contracts, the agent contracts, the Tool Broker contract, the error model,
the versioning and deprecation rules, the retrieval and Evidence Pack rules, the optional GitHub
subgraph rules, and the deprecation register.

Nothing under `packages/contracts/` was modified. No schema, no OpenAPI document, no generated
artefact, no `VERSION`. The register was **derived** from the committed tree, not proposed.

## Why

`packages/contracts/README.md` says the prose explanation and the review notes live in
`docs/contracts/`. Without them, the only account of *why* a schema has the shape it has was the
`description` field inside each schema — which a reviewer cannot read as a whole, and which cannot
state that a contract is missing. A register that lists only what exists hides exactly the facts a
reviewer needs.

## Compatibility

PATCH under [`../versioning-and-deprecation.md`](../versioning-and-deprecation.md) section 2:
documentation and description changes only. No field added or removed, no type narrowed, no enum
changed, no guard widened or tightened.

## Consumers checked

- `apps/web/lib/contracts.ts` and `packages/ui/src/contracts.ts` — both import only
  `@docagent/contracts/api-v1`. Unaffected.
- `services/api`, `services/worker-ocr`, `services/worker-agent` — **none imports
  `docagent_contracts`**. Confirmed by search across `services/` and `apps/`. The generated Python
  artefacts have no consumer at all.
- The `contract-drift` CI gate — unaffected; no generated file touched.

## Privacy and security review

No schema field changed, so no guard moved. Three guards were documented and their mirror sites
listed, because any future change to them must be applied to all of them:

- `queues/_queue-envelope.json#/$defs/noContentFields` (15 field names) is composed by all four
  queue schemas, by `schemas/agui-event.json`, and by `schemas/agents/structurer.in.json`, and is
  mirrored **by hand** as `FORBIDDEN_FIELDS` in `services/worker-agent/orchestrator/runs.py` and
  again in `services/worker-ocr/worker_ocr/jobs.py`. Five schema sites, two code sites.
- `schemas/execution-plan.json#/$defs/grantsNothing` (31 field names) applies at the plan root, in
  each step and in `decision`, and is mirrored in
  `services/worker-agent/orchestrator/decision.py`.
- `schemas/agents/verifier.out.json#/$defs/claimVerdict` forbids `support` and `inference_basis`,
  so a verdict cannot relabel how a claim was obtained.

The deliberate duplication in `runs.py` and `jobs.py` is recorded in
[`../queue-contracts.md`](../queue-contracts.md) section 5 with its reason: a pydantic
`ValidationError` echoes the rejected input, so a generated model refusing a message that carries
`question` or `ocr_text` would copy a user question or a document excerpt into the log line that
reports the refusal. Both modules therefore reject forbidden **field names** before any model sees
the payload, and `jobs.py` raises `from None` so pydantic's quoting message cannot propagate. The
cost — the guard living in three places — is accepted in exchange for a refusal that cannot leak.

No document content, excerpt, prompt, LLM response, filename, email or real datum appears in any
of the new documents. Secrets and tokens are referred to by variable name only.

## Migration note

Not applicable to a PATCH. No consumer action required.

## Follow-up — the gaps the register found

These are findings, not changes. Each needs its own note when addressed, and three of them need a
MAJOR/MINOR verdict before any code is written.

**Missing contracts**

1. `schemas/agents/evaluator.in.json` / `.out.json` — absent, while `evaluator` is a member of the
   closed `agent` enum in both `execution-plan.json#/$defs/step` and
   `agui-event.json#/$defs/serverEvent`. A valid plan can name a step whose contract is undefined.
2. Human Reviewer decision shape — exists only inline as `ReviewDecision` in `api-v1.yaml`; not a
   reusable schema, so `finding.json#review_record_id` and `export-manifest.json#review` point at
   nothing defined.
3. Tool Broker allowlist entry schema — absent. No Tool Broker exists either; the only bound on
   tool use is the numeric `AGENT_MAX_TOOL_CALLS` ceiling, with no schema check, no per-role
   allowlist, no timeout and no audit record.
4. Retrieval **request** schema — absent. `evidence-pack.json` describes the result only.
5. `queues/rag.index.json` — absent, and no queue name reserved.
6. `openapi/components/` — planned in `packages/contracts/README.md` section 2; the directory does
   not exist and the components are inline.
7. Ingestion/OCR and Retriever "agent in/out pairs" — a plan-versus-schema category mismatch
   rather than missing files: neither is in the `agent` enum, and their contracts exist as service
   contracts (`ocr.jobs.json` + `document-ir.json`; `evidence-pack.json`). The plan should be
   reconciled rather than satisfied with empty files.

**Published but unconsumed** — generate both artefacts, imported by nothing:
`identity.json`, `document-ir.json`, `evidence-pack.json`, `claim.json`, `finding.json`,
`export-manifest.json`, `agui-event.json`, all five agent pairs, `_agent-envelope.json`,
`export.jobs.json`, `privacy.erasure.json`. `finding.json` is the sharpest case: it is written and
no operation returns a finding.

**Schema / code divergences**

8. `structurer.out.json` versus `ReportStructure` (`services/shared/docagent_shared/report.py:75`):
   the model requires `intent` and `domain`, which the schema lacks; the schema requires
   `fallback_used` and `outcome`, which the model lacks. Both are strict, so neither absorbs the
   other. No round-trip in either direction. Also `SectionSpec` carries `evidence_query` — derived
   from the user's question, therefore personal data — which the strict `sectionSpec` excludes.
9. The AG-UI event has **three** definitions: `schemas/agui-event.json` (15 server-event
   properties, 5 required, field `step_id`, plus a client-command variant), the inline `AguiEvent`
   in `api-v1.yaml` (6 properties, field `step`), and the pydantic `AguiEvent` in
   `services/api/app/realtime/events.py` (7 properties, field `step`, no `emitted_at`). Every
   event the API currently produces would fail schema validation. Client commands are read as
   `{"type": ...}` rather than the contract's `{"command": ..., "correlation_id": ...,
   "idempotency_key": ...}`, so the "a retried approve must not approve twice" rule is contracted
   and not enforced on the wire. `command_accepted` is emitted and is in no enum.
10. `error.json`'s `code` enum (29 values) claims to mirror `docagent_shared.errors` (12 codes).
    `docagent_error` is not in the enum; 18 enum values have no exception class; and services use
    further code-shaped strings in neither set. Nothing validates an outbound `code` against the
    enum, because nothing imports the generated model.
11. Four operations are served and undocumented: `GET /admin/models`,
    `PUT /admin/providers/{provider_id}`, `DELETE /admin/providers/{provider_id}` and the
    WebSocket `/ws`. `README.md` section 6 requires none to exist.
12. Seven permission actions are defined and unreachable: `document:rectify`, `document:delete`,
    `qa:ask`, `quota:admin`, `acl:admin`, `audit:read`, `platform:operate`. `version:list` is
    granted and never demanded — the versions operation is gated by `document:read`.

**Packaging**

13. `generated/python/` has no `__init__.py` at the root that `pyproject.toml` maps to
    `docagent_contracts`, and `packages = ["docagent_contracts"]` declares no subpackages, so the
    `schemas` and `queues` subtrees are not declared. Nothing imports it, so the declaration has
    never had to work.

**Process**

14. Heartbeat is required by `docs/contracts/README.md` section 3 and exists in no event
    definition; `services/api/app/realtime/README.md` records it as not implemented.
15. Branch protection must still be configured to *require* the `contract-drift` gate. Until then
    the gate reports and does not block.
16. **This note has no reviewer.** Per [`README.md`](README.md) section 5, the author may not be
    the reviewer of record. It is incomplete until a reviewer is named.
