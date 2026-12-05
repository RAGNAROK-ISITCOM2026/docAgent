# 0002 - Publish the SSE resume cursor
Date: 2026-12-05
Reviewer: pending maintainer review
Verdict: MINOR
VERSION: 1.0.0 -> 1.1.0

## What changed

Published the existing optional `last_sequence` query parameter on
`GET /runs/{run_id}/events`, with a non-negative JavaScript-safe integer constraint and default of
zero. The API already accepted this parameter; the OpenAPI contract and browser BFF had not
exposed it.

## Why

The web client explicitly closes failed EventSource connections and creates a new one. A new
EventSource does not inherit the previous instance's `Last-Event-ID`, so without a query cursor the
API replays from the beginning instead of resuming after the last frame the client applied.

## Compatibility

MINOR under [`../versioning-and-deprecation.md`](../versioning-and-deprecation.md) section 2:
an optional query parameter is backward-compatible and existing clients may omit it.

## Consumers checked

- `services/api/app/realtime/ws_router.py` accepts the same bounded cursor and resumes the
  authorized event journal after it.
- `apps/web/hooks/use-run-stream.ts` now carries its last applied cursor on reconnect;
  `apps/web/app/api/runs/[runId]/events/route.ts` validates and forwards only that parameter.
- Generated TypeScript API types are regenerated from `openapi/api-v1.yaml`.
- No queue message, stored data shape, or worker contract changed.

## Privacy and security review

The parameter is a non-negative sequence number, not document content or a personal-data field.
The BFF rejects malformed and duplicate cursors and does not forward any other caller-supplied
query parameter. The API continues to authorize the run before replaying journal rows.

## Migration note

No migration required. Existing clients may omit `last_sequence` and continue to receive the
default replay behavior.

## Follow-up

Maintainer review and the contract-drift gate remain required before this contract change is
considered reviewed.
