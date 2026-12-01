---
name: vps-budget
description: The 8 GB / 4 vCPU envelope — capacity policy, concurrency limits, back-pressure, and when to move a component off the VPS. Use before adding a service, a container, a model, or a dependency that holds memory.
---

# VPS budget

Read `infra/README.md`.

Target: one Linux VPS, **8 GB RAM / 4 vCPU / 0 GPU**. This is an MVP or small asynchronous load
profile. It is **not** a high-availability architecture, and saying so plainly is part of the job.

## Standing limits
- Keep at least 1 GB of system RAM free.
- CPU priority to the API. OCR is queued at concurrency 1 with a per-file cap.
- No generative LLM weights on this VPS by default. A local LLM runs on another machine.
- Reduced PostgreSQL connection pool. Memory caps on Redis and queue limits on RabbitMQ.
- Tenant quotas: max file size, max pages, max duration.
- Back-pressure above the queue threshold — reject early rather than thrash.
- Every deployment unit declares a memory and CPU limit.

## Before you add anything
Measure it. A vendor benchmark is not a measurement on this host. Record peak RSS, pages per
minute, P50/P95/P99, error rate, and provider cost — then decide.

## Optional by default
Qdrant · a reranker · NLI · the GitHub documentation subgraph · a local Grafana/Loki stack.
Each stays off until the need is real and the cost is measured.

## When to move off the VPS
When the measured profile breaks the limits above, move Qdrant, Grafana/Loki, object storage, or
backups to a separate host — subject to the data-transfer checks in the observability and privacy
rules. Do not shrink a safety limit to make something fit.

## Deployment units
Six to eight at launch: `web` · `edge-auth` · `api` · `worker-ocr` · `worker-agent` ·
data services · observability. Extract a ninth only when it needs independent scaling, security,
availability, or release cadence.
