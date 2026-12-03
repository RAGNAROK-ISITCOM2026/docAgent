# 02 — Components and flows

> Spec sections: 01, 02, 02A
> Status: **components built as listed in `03`; flows not exercised end to end on a running stack.**
> Phase: P0 (flows revisited in P1/P2)

## How to read the diagrams

Every arrow here is a **logical** relation — a dependency or a handoff. An arrow is never a
timeline and never means two tasks run at the same time. The animated arrows in the French source
spec carry that ambiguity; this folder does not reproduce it. Concurrency lives only in
[`09-capacity-model.md`](09-capacity-model.md), which states it as a number.

## Component map

Source: [`diagrams/components.mmd`](diagrams/components.mmd).

```
browser ─▶ Identity Edge ─▶ Web/BFF ─▶ API & Policy ─┬─▶ PostgreSQL   (source of truth)
                                                      ├─▶ Redis        (cache only, TTL always)
                                                      ├─▶ VersityGW    (document bytes)
                                                      └─▶ RabbitMQ     (job references only)
                                                             │
                                          worker-ocr ◀───────┤
                                          worker-agent ◀─────┘
                                                 │
                        Realtime Gateway ◀── run events ──┘ ─▶ browser (SSE and/or WS)
```

## The flows

Each flow is a chain of responsibilities, not a schedule.

**F1 — Upload.** Browser → Edge → Web/BFF → `POST /documents`. The API checks ACL and tenant
filter, records the document, stores bytes in VersityGW, and puts it in **quarantine**. Antivirus
unavailable ⇒ it stays there. Unknown sensitivity ⇒ treated as Sensitive.

**F2 — OCR → Document IR.** The API creates an OCR job and publishes a **reference** to RabbitMQ;
never content, never personal data. `worker-ocr` validates, prefers native text over OCR, falls
back to LiteParse / OCRia-nano-1, and writes Document IR with per-span provenance plus a
`needs_review` flag. Concurrency is 1 at start with a per-file cap.

**F3 — Run planning.** `POST /jobs` creates a run. The Decision Maker selects a workflow from the
allowlisted set. It never grants a permission and never removes a policy-imposed review.

**F4 — Agent execution.** `worker-agent` executes the graph deterministically. Today that graph is
the Structurer-centred report pipeline (`03` divergence 2), driven by `SequentialGraph` unless
`DOCAGENT_GRAPH_ENGINE` selects LangGraph (`03` divergence 1).

**F5 — Evidence (P2).** RAG retrieval runs under the tenant filter and ACL **before** the search
and re-checks the results **after**, then assembles an Evidence Pack. Only corpora whose RAG the
tenant enabled are indexed. Passages are untrusted data.

**F6 — Review.** `review_gate` halts the run. `POST /runs/{run_id}/review` records a `reviewer`
decision. Progress reaches the browser through the Realtime Gateway — SSE at
`GET /runs/{run_id}/events`, WebSocket at `/ws`; both transports exist.

**F7 — Export.** `POST /exports` on an approved run. ⚠️ No renderer exists: `worker-agent/export/`
holds only `report.py` and `citations.py`, while spec 02A §11 promises PDF, DOCX, JSON and CSV.
The endpoint accepts a request nothing can fulfil.

Source: [`diagrams/flows.mmd`](diagrams/flows.mmd).

## What the Web tier must never do

Next.js drives UX and the BFF only. It never runs OCR, a RAG batch, or a long generation. FastAPI
creates the job, RabbitMQ makes it durable, a worker executes, events stream back.

## Related

- [`07-request-job-run-sequence.md`](07-request-job-run-sequence.md) — the same path, ordered
- [`05-data-boundaries.md`](05-data-boundaries.md) · [`06-interservice-rules.md`](06-interservice-rules.md)
- [`../contracts/README.md`](../contracts/README.md) — the event vocabulary
