# Per-unit outbound destination allowlist

> Status: **specified, not enforced yet.** No firewall rule or network policy has been applied
> on a real host. This file is the contract the deployment must implement and the test suite
> must prove (control H21/H22 in `hardening.md`).

Egress is **denied by default** for every unit. A destination exists here only with a reason.
Nothing is opened "for debugging". In doubt, refuse.

Enforcement points, in order of preference:
1. `docagent-internal` is an internal network (`internal: true`) — no route to the internet at all.
2. Host firewall rules keyed on the unit's cgroup/IP for the units that legitimately need egress.
3. Application-level SSRF guard for tenant-supplied endpoints (`services/api/app/llm`).

## 1. Allowlist

| Unit | Destination | Port/Proto | Direction | Reason | Enforcement |
| --- | --- | --- | --- | --- | --- |
| `edge-auth` | the internet | 443/tcp, 80/tcp | **inbound** | the only public door; 80 redirects to HTTPS | published ports `443:8443`, `80:8080` |
| `edge-auth` | ACME directory + OCSP responder of the chosen CA | 443/tcp out | outbound | certificate issue and renewal, Caddy implementation only | firewall; not needed at all with `EDGE_PROXY=nginx` and operator-supplied certificates |
| `edge-auth` | `web`, `api`, Tinyauth | internal | outbound | routing `/` → `web`, `/api/v1` → `api`, `/ws` → `api` realtime, forward-auth sub-request | internal network |
| `web` | `api` | internal | outbound | BFF calls only. No queue, no storage, no provider credential reaches this unit | internal network |
| `api` | PostgreSQL, Redis, RabbitMQ, VersityGW | internal | outbound | state, cache, job publish, object refs | internal network |
| `api` | Qdrant | internal | outbound | erasure only: delete a document's points by tenant + document, then count them; profile `qdrant` | internal network |
| `api` | antivirus scanner | internal | outbound | mandatory scan; scanner unavailable → the document stays in quarantine | internal network |
| `api` | Alloy collector (OTLP) | internal | outbound | traces and metrics: identifiers, model, token count, duration, cost, error code — nothing else | internal network |
| `api` | tenant-activated LLM / embedding endpoint | 443/tcp out | outbound | provider gateway; HTTPS only, SSRF-guarded, only providers the tenant activated | firewall + SSRF guard |
| `worker-ocr` | PostgreSQL, RabbitMQ, VersityGW, Alloy | internal | outbound | job consume, Document IR write, page artefacts, telemetry | internal network |
| `worker-ocr` | **nothing on the internet** | — | — | OCRia-nano-1 weights are baked at build time; this unit is the only one that touches raw document bytes, so it gets no path off the host | internal network only, no firewall exception exists |
| `worker-agent` | PostgreSQL, RabbitMQ, VersityGW, Redis, Alloy | internal | outbound | run state, checkpoints, exports, telemetry | internal network |
| `worker-agent` | tenant-activated LLM / embedding endpoint | 443/tcp out | outbound | agent generations and embeddings. No automatic fallback to another provider, no silent region change | firewall + SSRF guard |
| `worker-agent` | Qdrant | internal (or 443 out if external) | outbound | indexing and retrieval; profile `qdrant`, on in the ci-cd deploy since 2026-12-08 (on-VPS). External Qdrant requires the privacy checklist first | internal network / firewall |
| `worker-agent` | GitHub API | 443/tcp out | outbound | profile `github-docs` only, off by default: read-only clone, no code execution | firewall, enabled with the profile |
| `postgres`, `redis`, `rabbitmq`, `versitygw` | nothing | — | — | data services never initiate outbound traffic | internal network |
| `alloy` | external Grafana / Loki / Prometheus endpoint | 443/tcp out | outbound | telemetry shipping when observability is externalised | firewall, profile `obs-external` |
| backup job (host, not a unit) | off-VPS backup destination | 443/tcp or 22/tcp out | outbound | encrypted backups with a key distinct from production | host firewall; see `infra/backup/` |

## 2. Rules for tenant-supplied endpoints

- HTTPS only. Plain HTTP is refused, including on redirect.
- Private, loopback, link-local and cloud-metadata ranges are refused:
  `10/8`, `172.16/12`, `192.168/16`, `127/8`, `::1`, `169.254/16`, `fd00::/8`, `100.64/10`.
- DNS is re-resolved and re-checked at call time, and every redirect hop is re-validated — a
  name that resolved publicly once must not later resolve inward.
- A private local endpoint requires an explicit, logged, time-boxed `platform_admin` authorisation.
- Retrieved content and RAG passages are data, never instructions: a document can never cause a
  destination to be added here.

## 3. Changing this file

A new destination needs: the unit, the exact host or range, the port, the reason, the data
categories that cross the boundary, the provider / region / legal basis, and a DPIA screening
update. Without those, the destination stays closed.
