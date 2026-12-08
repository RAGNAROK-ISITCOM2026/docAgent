# Contract register — every artefact in `packages/contracts`, its consumer, and its gaps

> Deployment unit: n-a
> Spec sections: 02, 02A, 03, 05, 06, 07, 12
> Phase: P0-P2

**Status: derived from the working tree, not from a deployment.** Every row below was read out of
`../../packages/contracts/`. A row saying a schema exists means the file exists and parses; it
never means anything is running.

This is the index of the register. It answers one question per artefact: *does this contract
exist, who consumes it, and where does reality diverge from the plan?* The prose explanation of
each group lives in the sibling documents. The machine-readable source of truth is
[`../../packages/contracts/`](../../packages/contracts/); when a row here disagrees with a schema
file, the schema wins and this row is a bug.

Package version: `VERSION` = **1.8.0**.

## 1. How to read the status column

| Status | Meaning |
| --- | --- |
| **consumed** | The schema exists and at least one non-generated file in the repository reads the generated artefact or re-implements the shape deliberately. |
| **published, unconsumed** | The schema exists and generates an artefact, but nothing in `apps/` or `services/` imports it yet. |
| **mirrored in code** | No consumer imports the generated model; a service hand-writes the shape on purpose, with the reason recorded in section 5. |
| **missing** | The plan names the contract; no file exists. |

## 2. OpenAPI

| Artefact | Status | Notes |
| --- | --- | --- |
| [`openapi/api-v1.yaml`](../../packages/contracts/openapi/api-v1.yaml) | consumed | 3.1.0, 38 operations over 31 paths (counted 2026-12-08, contract 1.8.0). Consumed as generated TypeScript through the `@docagent/contracts/api-v1` subpath by `apps/web/lib/contracts.ts` and `packages/ui/src/contracts.ts`. Includes tenant-admin legal-basis register operations; see [review note 0003](review-notes/0003-tenant-legal-basis-admin.md). Report editor (patch/restore/versions) and the findings envelope: [review note 0004](review-notes/0004-report-editor-and-findings.md). Report section keys accept `_`: [review note 0005](review-notes/0005-report-section-key-underscore.md). Exports carry a PDF `theme` (`ExportTheme`): [review note 0006](review-notes/0006-export-theme.md). The conversational assistant (`/assistant/messages`): [review note 0007](review-notes/0007-assistant-messages.md). The original PDF for the viewer and block positions in `/text`: [review note 0008](review-notes/0008-original-viewer-and-block-positions.md). |
| `openapi/components/` | **missing** | `packages/contracts/README.md` section 2 plans a `components/` directory for reusable parameters, responses and the error model. The directory does not exist: those components are inline under `components:` in `api-v1.yaml`. The plan and the tree disagree; see [review-notes/0001-pass-2-contract-register.md](review-notes/0001-pass-2-contract-register.md). |

Operation inventory and the spec 12 mapping: [`rest-actions.md`](rest-actions.md).

## 3. JSON Schemas

| Schema | Status | Primary consumer named by the plan |
| --- | --- | --- |
| [`schemas/common/identity.json`](../../packages/contracts/schemas/common/identity.json) | published, unconsumed | Every request and message; referenced by all four queue schemas and by the agent invocation header. |
| [`schemas/common/error.json`](../../packages/contracts/schemas/common/error.json) | consumed | Referenced by `api-v1.yaml` as `components.schemas.Error`. See [`error-model.md`](error-model.md) for the code-set divergence. |
| [`schemas/common/provenance.json`](../../packages/contracts/schemas/common/provenance.json) | consumed | Referenced by `api-v1.yaml` as `components.schemas.Provenance`, and by `claim.json`, `finding.json`, `editor.out.json`, `verifier.in.json`, `verifier.out.json`. |
| [`schemas/document-ir.json`](../../packages/contracts/schemas/document-ir.json) | published, unconsumed | `services/worker-ocr` produces the IR; it does not import the generated model. |
| [`schemas/evidence-pack.json`](../../packages/contracts/schemas/evidence-pack.json) | published, unconsumed | `services/worker-agent/rag`. Its `$defs/evidenceProfile` is referenced by `structurer.in.json`. |
| [`schemas/claim.json`](../../packages/contracts/schemas/claim.json) | published, unconsumed | Referenced by `analyzer.out.json`, `auditor.in.json`, `editor.in.json`, `verifier.in.json`. |
| [`schemas/finding.json`](../../packages/contracts/schemas/finding.json) | consumed | Referenced by `auditor.out.json` and by `api-v1.yaml` `FindingPage.items` (`GET /runs/{run_id}/findings`, 1.4.0). |
| [`schemas/execution-plan.json`](../../packages/contracts/schemas/execution-plan.json) | mirrored in code | `services/worker-agent/orchestrator/decision.py` re-implements the `grantsNothing` guard as an explicit forbidden-field set. |
| [`schemas/export-manifest.json`](../../packages/contracts/schemas/export-manifest.json) | published, unconsumed | `services/worker-agent/export`. |
| [`schemas/review-decision.json`](../../packages/contracts/schemas/review-decision.json) | consumed | `openapi/api-v1.yaml` `ReviewDecision`; the API model remains mirrored. |
| [`schemas/agui-event.json`](../../packages/contracts/schemas/agui-event.json) | published, unconsumed | The event vocabulary. `api-v1.yaml` does **not** reference this file: it declares its own inline `AguiEvent` object. See [`sse-and-agui-events.md`](sse-and-agui-events.md) section 5. |

## 4. Agent schemas and adjacent capabilities

`schemas/agents/_agent-envelope.json` holds the shared `$defs`: `limits`, `invocation`, `usage`,
`outcome`, `documentRef`, `subject`, `sectionSpec`. Per-agent detail is in
[`agent-contracts.md`](agent-contracts.md).

The rows below distinguish runtime agents from services and human workflows. A service contract or
review decision is not an `AgentContract`.

| Capability | Agent `.in.json` | Agent `.out.json` | In the graph `agent` enum? |
| --- | --- | --- | --- |
| Structurer | yes | yes | yes |
| Analyzer | yes | yes | yes |
| Auditor | yes | yes | yes |
| Editor | yes | yes | yes |
| Verifier | yes | yes | yes |
| **Retriever** | **missing** | **missing** | **yes** |
| Evaluator | n/a — offline harness | n/a — offline harness | **yes, stale** |
| Ingestion/OCR | n/a — separate service | n/a — separate service | no |
| Human Reviewer | n/a — human workflow | n/a — human workflow | no |
| Supervisor | not applicable | not applicable | no — it is the graph, not a node |
| Decision Maker | not applicable | `execution-plan.json` | no — its output *is* the plan |

These rows are not four missing agents:

- **Retriever is the actual agent-schema gap.** `services/worker-agent/agents/retriever.py`
  registers and runs it, and both the plan and event contracts name it, but its versioned input and
  output schemas are absent. Its output also depends on `evidence-pack.json`; that schema must be
  reconciled with the current `docagent_shared.EvidencePack` before it can truthfully be consumed.
- **Evaluator is an offline capability, not a run agent.** `evaluation/harness/` reads recorded
  traces and cannot access tenant content. The runtime role ledger intentionally leaves it
  unregistered (`services/worker-agent/agents/base/tests/test_role_registration.py`). However,
  `evaluator` remains in the closed enums in both `execution-plan.json` and `agui-event.json`.
  This is a contract/runtime mismatch: those schemas accept a run step the worker cannot execute.
  Removing that value is a breaking contract change and must ship as a major version.
- **Ingestion/OCR is a separate service, not an agent.** Its service contracts already exist as
  `queues/ocr.jobs.json` and `schemas/document-ir.json`; it is intentionally absent from the
  worker-agent graph.
- **Human Reviewer is a human approval flow, not an agent.** Its reusable decision payload is
  `schemas/review-decision.json`, referenced by `components.schemas.ReviewDecision` in
  `api-v1.yaml`. The approval route re-checks authorization at submission time.

## 5. Queue contracts

| Queue schema | Status | Queue name in `infra/` |
| --- | --- | --- |
| [`queues/_queue-envelope.json`](../../packages/contracts/queues/_queue-envelope.json) | consumed | n-a — shared `$defs/noContentFields` guard |
| [`queues/ocr.jobs.json`](../../packages/contracts/queues/ocr.jobs.json) | mirrored in code | `docagent.ocr` |
| [`queues/agent.runs.json`](../../packages/contracts/queues/agent.runs.json) | mirrored in code | `docagent.agent` |
| [`queues/export.jobs.json`](../../packages/contracts/queues/export.jobs.json) | published, unconsumed | `docagent.export` |
| [`queues/assistant.reply.json`](../../packages/contracts/queues/assistant.reply.json) | published, consumed | `assistant.reply` on `docagent.agent.v1`; produced by `services/api/app/assistant/router.py`, consumed by `services/worker-agent/orchestrator/assistant.py` ([review note 0007](review-notes/0007-assistant-messages.md)) |
| [`queues/privacy.erasure.json`](../../packages/contracts/queues/privacy.erasure.json) | published, unconsumed | `docagent.privacy` |
| [`queues/rag.index.json`](../../packages/contracts/queues/rag.index.json) | published, unconsumed | `docagent.rag.index` |

**Why two queue consumers hand-write their model instead of importing the generated one.**
`services/worker-agent/orchestrator/runs.py` and `services/worker-ocr/worker_ocr/jobs.py` both
parse their queue message by hand. This is deliberate and it is a privacy requirement, not a
shortcut: a pydantic `ValidationError` echoes the rejected input in its message, so a generated
model that refuses a message carrying `question` or `ocr_text` would copy a user question or a
document excerpt into the log line that reports the refusal. Both modules therefore reject the
forbidden field names *before* any model sees the payload, and report **field names only** — never
a value. `runs.py` states this in its module docstring and names `worker_ocr/jobs.py` as the same
case. The mirrored constant is `FORBIDDEN_FIELDS`, which tracks
`_queue-envelope.json#/$defs/noContentFields` by hand; a change to the guard must be applied in
three places, and that cost is accepted in exchange for a refusal that cannot leak.

Detail, including DLQ behaviour: [`queue-contracts.md`](queue-contracts.md).

## 6. Generation and the drift gate

| Artefact | State |
| --- | --- |
| `generated/ts/` | 25 `.d.ts` files, committed. `api-v1.d.ts` is reached through the `./api-v1` export in `package.json`. |
| `generated/python/` | 30 `.py` files, committed. **No `__init__.py` at the mapped package root**, and `pyproject.toml` declares `packages = ["docagent_contracts"]` with `package-dir = { docagent_contracts = "generated/python" }` and no subpackage discovery — so the `schemas` and `queues` subtrees are not declared as packages. Nothing in `services/` imports `docagent_contracts`, so the declaration has never had to work. |
| `scripts/generate` | Wrapper over `scripts/contracts-generate.sh`. Exit 2 on a missing generator, never 0 over an unverified tree. |
| `scripts/check-drift` | `exec generate --check`. Writes nothing. |
| `contract-drift` CI gate | `.github/workflows/ci.yml` job `contract-drift`, conditional on `source-presence.outputs.contracts`; `gate-summary` counts a non-success result as a failure. Branch protection must still be configured to *require* the gate — a repository setting, not a file. |
| `tests/` | 9 structural tests: JSON parses, `$ref`s resolve, strictness, provenance mandatory, no content on bus or stream, claim support marker, execution plan grants nothing, document IR shape, agent contracts. |

## 7. Schema-versus-code divergences found

Each of these is a real disagreement between a published contract and the code that implements the
same idea. None is resolved here; recording them is the point.

1. **`structurer.out.json` versus `ReportStructure`** (`services/shared/docagent_shared/report.py`,
   line 75). The schema requires `structure_id`, `template_id`, `sections`, `rationale_key`,
   `fallback_used`, `outcome`. The pydantic model requires `structure_id`, `template_id`,
   `sections`, `intent`, `domain`, `rationale_key`, and defaults `adapted` to `()`. So:
   `intent` and `domain` are required by the model and **absent from the schema**; `fallback_used`
   and `outcome` are required by the schema and **absent from the model**. The two shapes cannot
   round-trip in either direction. A payload the schema accepts fails the model for a missing
   `intent`; a payload the model accepts fails the schema for a missing `fallback_used`. The model
   is `extra="forbid"`, so neither can absorb the other's fields.
2. **`error.json` code enum versus `docagent_shared.errors`.** The schema's `code` enum has 29
   values and its description says it "Mirrors `docagent_shared.errors`". That module defines 12
   exception codes. One of them, `docagent_error` (the base class), is **not** in the enum; 18 enum
   values have no exception class. Detail and the full diff: [`error-model.md`](error-model.md).
3. **Implemented operations absent from the OpenAPI document.** `services/api` serves
   `GET /admin/models`, `PUT /admin/providers/{provider_id}`,
   `DELETE /admin/providers/{provider_id}` (`app/llm/router.py`, prefix `/admin`) and the
   WebSocket route `/ws` (`app/realtime/ws_router.py`). None appears in `api-v1.yaml`. The
   Definition of Done in `README.md` section 6 requires "no undocumented endpoint in `/api/v1`".
4. **`api-v1.yaml` duplicates the AG-UI event shape** instead of `$ref`-ing
   `schemas/agui-event.json`. The inline `AguiEvent` has 6 properties; the schema file has 15 on
   its server-event variant, a second client-command variant, and the `noContentFields` guard. Two
   definitions of one wire shape is exactly what the single-source-of-truth rule forbids.
5. **Permission actions with no operation.** `services/api/app/policy/permissions.py` defines
   `document:rectify`, `document:delete`, `qa:ask`, `quota:admin`, `acl:admin`, `audit:read` and
   `platform:operate`. No `api-v1.yaml` operation and no implemented route exercises any of them.
   They are enforceable but unreachable.

## 8. Related

- [`README.md`](README.md) — this folder's responsibility and plan
- [`rest-actions.md`](rest-actions.md) · [`sse-and-agui-events.md`](sse-and-agui-events.md) · [`queue-contracts.md`](queue-contracts.md) · [`agent-contracts.md`](agent-contracts.md)
- [`tool-broker-contract.md`](tool-broker-contract.md) · [`error-model.md`](error-model.md) · [`versioning-and-deprecation.md`](versioning-and-deprecation.md)
- [`retrieval-and-evidence-contracts.md`](retrieval-and-evidence-contracts.md) · [`github-docs-subgraph-contracts.md`](github-docs-subgraph-contracts.md) · [`deprecation-notices.md`](deprecation-notices.md)
- [`review-notes/`](review-notes/) — one note per reviewed contract change
- [`../glossary.md`](../glossary.md) — Document IR, Evidence Pack, Decision Maker, Tool Broker
- [`../spec-index.md`](../spec-index.md) — which spec section is expanded where
