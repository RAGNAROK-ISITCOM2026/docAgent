# 0003 - Publish the RAG index message and reusable review decision
Date: 2026-12-05
Reviewer: pending maintainer review
Verdict: MINOR
VERSION: 1.1.0 -> 1.2.0

## What changed

- Added the reference-only `docagent.rag.index` queue schema. It contains document/version/hash
  references and an indexing profile id, never IR or chunk content.
- Added `schemas/review-decision.json` and made OpenAPI `ReviewDecision` reference it. The optional
  note is nullable to match the current API model and is stored, never logged.

## Why

The worker's RAG README described an index message but no versioned queue contract existed. The
Human Review decision was reusable only as an inline OpenAPI component. The web status also used
"Indexing allowed/not allowed" for the `rag_enabled` permission flag, which did not prove that an
index existed.

## Compatibility

MINOR: both schemas are additive. Existing review clients may omit `note`; the request and response
shape is otherwise unchanged. The new queue has no consumer and does not activate RAG indexing.

## Consumers checked

- `packages/contracts/tests/` checks all JSON references and the shared no-content queue guard.
- `services/api/app/jobs/schemas.py` retains the matching `ReviewDecision` runtime shape.
- `services/worker-agent/rag/README.md` documents that a future consumer must re-read current ACL,
  tenant opt-in, legal basis, sensitivity and retention; a queue message grants no authority.
- `apps/web` now labels the field as RAG access and states in English, French and Arabic that the
  indexing worker is not connected in this deployment.

## Privacy and security review

The queue message carries references only and is subject to the shared forbidden-content guard.
No new store, personal-data column, provider transfer or retention category is introduced. No
worker, Qdrant service, or external provider is enabled by this change.

## Migration note

No migration. Producers and consumers may ignore the new queue contract until the indexing job is
implemented and configured.

## Follow-up

Maintainer review and the contract-drift gate remain required. Implementing a consumer still
requires an authorized index store, embedding adapter, current-ACL/legal-basis checks, retention
and verified erasure.
