# 0008 - Six to eight deployment units for fourteen logical services
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, infra-ops, backend lead, security reviewer
Spec sections: 00, 01, 02, 02A, 07, 11, 14
Phase: P0

## Context

Section 02A describes fourteen logical services and then, in the same section, refuses to deploy
fourteen containers: *"Le VPS 8 Go / 4 vCPU ne doit pas héberger chaque sous-domaine comme un
service lourd indépendant. La séparation ci-dessus définit les responsabilités et contrats ; au
lancement, plusieurs domaines peuvent être regroupés dans les mêmes processus FastAPI/worker, tout
en gardant des modules et permissions séparés."* Its recommendation is explicit: adopt the
boundaries now, start with **six to eight deployment units**, and *"extraire un service seulement
lorsqu'il a un besoin indépendant de scaling, de sécurité, de disponibilité ou de cycle de
livraison."* It closes with a warning aimed at the agentic layer: *"Ne pas transformer chaque agent
en microservice réseau : les agents sont d'abord des nœuds LangGraph avec contrats et permissions
propres."*

Section 02A's own table gives the grouping, and the repository follows it exactly:

| Unit | Grouped content | Repository |
|---|---|---|
| `web` | Next.js / BFF | [`../../apps/web/`](../../apps/web/) |
| `edge-auth` | reverse proxy + Tinyauth | [`../../apps/edge-auth/`](../../apps/edge-auth/) |
| `api` | FastAPI, Document Service, Privacy Service, ACL, WebSocket/AG-UI, LLM adapter | [`../../services/api/app/`](../../services/api/app/) |
| `worker-ocr` | LiteParse + OCRia-nano-1 | [`../../services/worker-ocr/`](../../services/worker-ocr/) |
| `worker-agent` | LangGraph + agents + retrieval/export | [`../../services/worker-agent/`](../../services/worker-agent/) |
| data services | PostgreSQL, Redis, RabbitMQ, VersityGW | [`../../infra/compose/`](../../infra/compose/) |
| observability | Alloy locally, Grafana stack external | [`../../infra/observability/`](../../infra/observability/) |

The module boundaries inside the `api` unit are real, not notional: `documents/`, `privacy/`,
`policy/`, `jobs/`, `realtime/`, `llm/` and `core/` each have their own README and their own
responsibilities, and the ACL predicate they all call is a single module
([`../../services/api/app/policy/acl.py`](../../services/api/app/policy/acl.py)) rather than a
convention. The same holds in `worker-agent`, where `orchestrator/`, `agents/`, `rag/`, `export/`
and `github_docs/` are separate modules; the agents are LangGraph nodes, exactly as section 02A
insists, and not network services.

The split that *is* kept at the process level is the one that matters for this host: OCR is its own
unit. Section 11 restricts it to concurrency 1 because it is the peak CPU and RAM consumer, and that
restriction is only enforceable if it is a separate process with its own limits.

## Decision

The fourteen logical services of section 02A are deployed as six to eight units at launch, following
section 02A's own grouping table, with module and permission boundaries preserved inside each unit;
a service is extracted into its own unit only when it has an independent scaling, security,
availability or release-cadence need, and never because an individual agent "should be a service".

## Options rejected

- **Fourteen containers, one per logical service** — fourteen runtimes, fourteen memory baselines
  and thirteen network hops for work that is mostly in-process, on a host that must keep 1 GB free
  and give the CPU to the API. Section 02A rules it out directly.
- **One monolith, including OCR** — would put the peak CPU and RAM consumer in the same process as
  the API, making the concurrency-1 limit and the "CPU priority to the API" policy unenforceable. A
  single OCR job could then stall request handling.
- **One agent per network microservice** — named and refused by section 02A. Agents are bounded by
  contract, allowlist and budget, not by a port; turning each into a service would multiply the
  runtime cost and create a new tool-invocation surface where the Tool Broker is the one gate.
- **Extracting the Realtime Gateway immediately** — section 02A plans it as *"Module du conteneur API
  au MVP ; extraction plus tard si charge élevée"*. Extraction is a real option, with high connection
  load as its trigger, and it is deferred until that load is measured, not until it is imagined.
- **Collapsing `edge-auth` into the API unit** — would destroy the property
  [`0001-tinyauth-over-keycloak.md`](0001-tinyauth-over-keycloak.md) depends on: a trusted boundary
  that strips client-injected identity headers before anything else sees them. This is the
  "independent security need" test passing, so the unit stays separate.
- **Collapsing `web` into the API unit** — section 02 draws the boundary firmly: *"ne pas exécuter
  OCR, RAG batch ou longues générations dans une route Next.js"*. Keeping them separate keeps the BFF
  from acquiring heavy work by accident.

## Consequences

**Easier.** The memory baseline is small enough to fit the envelope, and the in-process calls that
would otherwise be REST hops cost nothing. Because the boundaries exist as modules with their own
contracts, extracting one later is a packaging change rather than a redesign — which is what makes
"start grouped" a reversible decision instead of a trap.

**Harder.** A module boundary is weaker than a process boundary and must be defended in review: a
direct import across two modules that are meant to speak through a contract will work, and will erase
the boundary silently. Shared-process failure modes are also shared: a memory leak in the LLM adapter
is an API outage, which is why [`../runbooks/04-api-memory-pressure.md`](../runbooks/04-api-memory-pressure.md)
exists.

**Must now be watched.**
- Per-unit RSS against [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md), with
  observations in [`../../infra/capacity/probe-log.md`](../../infra/capacity/probe-log.md).
- API P95 latency, which is the first thing to degrade when a co-located module gets greedy.
- WebSocket connection count, the stated trigger for extracting the Realtime Gateway.
- Container hardening per unit — non-root, read-only or temporary filesystem, CPU/RAM/PID limits, no
  Docker socket, no sensitive host mount, closed egress except explicit destinations:
  [`../../infra/docker/hardening.md`](../../infra/docker/hardening.md), asserted by
  [`../../scripts/ci-verify-hardening.sh`](../../scripts/ci-verify-hardening.sh).

## Compliance impact

Grouping services does **not** group their permissions. Section 02A requires that modules keep
separate permissions, and section 08 requires distinct service identities and secrets per worker, so
the `worker-agent` unit must not be able to read what only the API may read, and no worker holds
general storage credentials. Co-location is a deployment economy, never an authorisation shortcut.

This decision adds no store, no sub-processor and no transfer, and triggers no DPIA screening change.
The one unit that does involve a transfer question is observability, because section 10 gates an
external Grafana/Loki stack on a DPA, a documented region, encryption, restricted access and proven
erasure — recorded separately in
[`0018-externalise-observability-stack-deferred.md`](0018-externalise-observability-stack-deferred.md).

Extracting a service later is an ADR under the rules in [`README.md`](README.md), since it changes a
deployment unit; if the extraction moves data off the VPS it also needs the transfer analysis and a
DPIA screening update.

## Verification

- [`../../infra/compose/README.md`](../../infra/compose/README.md) and the overlays in
  [`../../infra/compose/`](../../infra/compose/) — the units as actually composed, including the
  optional overlays for Qdrant, observability and the GitHub subgraph.
- [`../../infra/docker/hardening.md`](../../infra/docker/hardening.md) +
  [`../../scripts/ci-verify-hardening.sh`](../../scripts/ci-verify-hardening.sh) — per-unit isolation.
- [`../../infra/capacity/budget.md`](../../infra/capacity/budget.md) and
  [`../../scripts/vps-capacity-probe.sh`](../../scripts/vps-capacity-probe.sh) — the envelope this
  grouping is justified by.
- [`../../scripts/smoke-test.sh`](../../scripts/smoke-test.sh) and
  [`../../scripts/test-integration.sh`](../../scripts/test-integration.sh) — the units talking to
  each other across their real contracts.
- [`../runbooks/01-deploy-and-rollback.md`](../runbooks/01-deploy-and-rollback.md) — deploying and
  rolling back a unit.

## A contradiction in the source, recorded rather than resolved

The source is not consistent about the progress-streaming protocol. Section 01 shows
*"BFF · SSE"*, section 02 lists *"Dashboard d'exécution des jobs et flux SSE/AG-UI"* and section 12
asks for *"Lire les événements SSE"*, while section 02A specifies a **Realtime Gateway** with
*"WebSocket · AG-UI events"*, *"WebSocket bidirectionnel"* and start/approve/reject/cancel commands.

Those are different protocols with different capabilities: the approve/reject/cancel commands
section 02A requires need a bidirectional channel, which SSE does not provide. This repository
follows section 02A and the project rule that progress streams back over WebSocket/AG-UI, so
WebSocket is the channel that carries interaction.

**The transport question is not settled in code, and this ADR does not claim it is.**
[`../../services/api/app/realtime/ws_router.py`](../../services/api/app/realtime/ws_router.py)
currently serves *both* shapes — an SSE stream at `GET /runs/{run_id}/events` and a WebSocket at
`/ws` — and the wire shape of the AG-UI event itself is **not yet consistent** across the JSON
Schema, the OpenAPI document and the Pydantic models, so an event the API emits today would not
survive schema validation. Reconciling those three is contract work owned by
[`../../packages/contracts/`](../../packages/contracts/) and
[`../contracts/README.md`](../contracts/README.md), not a reopening of this decision: the channel
for interaction is WebSocket either way. This note records the discrepancy so the choice is
traceable; the source itself is read-only and is not edited to match.

## Related

- [`0001-tinyauth-over-keycloak.md`](0001-tinyauth-over-keycloak.md) — why `edge-auth` stays separate
- [`0004-no-generative-llm-weights-on-the-vps.md`](0004-no-generative-llm-weights-on-the-vps.md) —
  why the LLM adapter can live in the API unit at all
- [`0012-deterministic-decision-maker.md`](0012-deterministic-decision-maker.md) — agents as graph
  nodes, not services
- [`../architecture/README.md`](../architecture/README.md) — the architecture these units realise
- [`../../services/api/app/realtime/README.md`](../../services/api/app/realtime/README.md) — the
  realtime module (spec 02A, 07)
