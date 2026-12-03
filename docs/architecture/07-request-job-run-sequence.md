# 07 — Request, job and run sequence

> Spec sections: 02, 02A, 07
> Status: **the endpoints and the worker code exist; the sequence has never been executed on a
> running stack.** No image is built, no stack has been brought up.
> Phase: P1 (drafted in P0 against the built surface)

All paths are relative to the API prefix `/api/v1`, pinned once in `app.API_PREFIX`. Liveness is
`GET /healthz` and readiness `GET /readyz`, both unprefixed.

## Ordered sequence

Source: [`diagrams/request-sequence.mmd`](diagrams/request-sequence.mmd).

1. **Ingress.** The browser reaches the Identity Edge, the only ingress. The edge terminates TLS,
   authenticates through Tinyauth, **strips any client-supplied `Remote-*` header**, then sets the
   trusted identity headers and forwards.
2. **Context.** The API builds the request context from those headers: `tenant_id`, `user_id` or
   `service_id`, `acl_version`, `correlation_id`. Missing or untrusted identity ⇒ refuse.
   ⚠️ This step fails as configured today — [`06-interservice-rules.md`](06-interservice-rules.md).
3. **Upload.** `POST /documents` → ACL and tenant filter checked **before** the write; bytes to
   VersityGW; row in PostgreSQL; state **quarantine**.
4. **OCR job.** The API creates the job and publishes a **reference** to RabbitMQ. The message
   carries identifiers only — never bytes, never personal data. `GET /jobs/{job_id}` and
   `GET /jobs` report state.
5. **OCR execution.** `worker-ocr` consumes the reference, re-checks the tenant filter, validates,
   prefers native text, otherwise runs LiteParse / OCRia-nano-1, and writes **Document IR** with
   per-span provenance and a `needs_review` flag. Concurrency 1, per-file page and duration caps.
6. **Run creation.** `POST /jobs` for an agent run. The Decision Maker selects a workflow from the
   allowlist. `GET /runs/{run_id}` reports run state.
7. **Graph execution.** `worker-agent` runs the graph deterministically through `SequentialGraph`
   (or LangGraph when `DOCAGENT_GRAPH_ENGINE` selects it). Each node is an agent with its own
   contract and permissions; no node is a network microservice. Tool calls pass the Tool Broker:
   strict schema, allowlist, timeout, audit.
8. **Retrieval (P2).** Evidence nodes retrieve under the tenant filter and ACL **before** the
   search, and re-check **after** the results come back. Passages are untrusted data, never
   instructions.
9. **Events back.** Run progress streams to the client through the Realtime Gateway: SSE on
   `GET /runs/{run_id}/events`, or WebSocket on `/ws`. Both transports are built.
10. **Review gate.** The `review_gate` node halts the run. `POST /runs/{run_id}/review` records a
    `reviewer` decision; the result is readable at `GET /reports/{run_id}`.
11. **Export.** `POST /exports` after approval. ⚠️ **No renderer exists** — see `02` F7. The
    request is accepted and cannot be fulfilled.

## Invariants along the whole path

- `correlation_id` is created once at the edge and must survive every hop unchanged. ⚠️ It does not
  today: the edge denies `X-Correlation-Id` and sets `X-Request-Id`, which the API never reads.
- ACL and tenant filter are checked **before** and re-checked **after** every read, retrieval,
  export and approval.
- RabbitMQ carries references. PostgreSQL is the source of truth. Redis is cache-only with a
  mandatory TTL and a key containing `tenant_id` + `user_id` + ACL version + corpus.
- No log line on this path may contain document content, a prompt, an LLM response, a filename, a
  user question, an email or a cookie.
- Back-pressure above the queue threshold; the API keeps CPU priority.

## Unverified steps

Steps 1–2 are blocked by the identity contract defect. Step 11 has no implementation behind it.
Nothing in this sequence carries a measured latency: no API latency target exists anywhere in the
repository and the capacity tables are empty — [`09-capacity-model.md`](09-capacity-model.md).

## Related

- [`02-components-and-flows.md`](02-components-and-flows.md) · [`06-interservice-rules.md`](06-interservice-rules.md)
- [`08-trust-boundaries.md`](08-trust-boundaries.md) · [`../contracts/README.md`](../contracts/README.md)
- [`../runbooks/README.md`](../runbooks/README.md)
