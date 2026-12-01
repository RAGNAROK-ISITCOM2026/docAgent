---
name: backend-api
description: DocAgent FastAPI conventions — endpoint shape, ACL ordering, job handoff, idempotency, error envelope, request context. Use when building or reviewing services/api.
---

# Backend API

Read `services/api/README.md` and the module README you are touching.

## Endpoint shape
- Versioned under `/api/v1`. Pydantic models validate input and output — no bare dicts.
- Scope every query by `tenant_id` in the query itself, not in a later filter.
- Check ACL before the work, re-check it on the result.
- Idempotency key wherever a retry could duplicate a job, an export, or an approval.
- Bounded timeout, bounded retry. A structured error envelope, never a raw traceback.

## Long work
Create the job, publish a reference to RabbitMQ, return the run id. Never do the work inline.
The message carries references — never document content or personal data.

## Request context
Every request carries `tenant_id`, `user_id`/`service_id`, `job_id`, `run_id`, `correlation_id`,
and they reach the logs and the job. They exist for security and audit only.

## Identity
Identity headers are trusted only from the proxy network; client-supplied values are stripped at
the edge. The API re-derives authorization itself and never trusts a role sent by the client.

## Modules
`policy`, `documents`, `privacy`, `realtime`, `llm` share one process but not their permissions.
A module imports another through its declared interface, never through its internals — that is what
makes a later extraction cheap.

## Never
Secrets in code, logs, or error messages. Personal data in a log line. A fallback that silently
changes provider, region, or retention.
