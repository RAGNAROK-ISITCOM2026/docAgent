# 0001 - Tinyauth over Keycloak
Status: accepted
Date: 2026-12-03
Deciders: architecture owner, security reviewer, infra-ops, privacy officer
Spec sections: 00, 01, 02A, 08, 11
Phase: P0

## Context

Spec section 08 is unambiguous about the VPS variant: identity is Tinyauth behind a reverse proxy
doing forward-auth, and *"elle n'utilise pas Keycloak dans cette variante"*. The section 01 diagram
carries the same note as a slogan — *"aucun Kev / Laya"* — alongside the matching storage choice
recorded in [`0002-versitygw-over-minio-aistor.md`](0002-versitygw-over-minio-aistor.md).

The force behind it is the deployment envelope of section 11: one Linux VPS, 8 GB RAM, 4 vCPU,
0 GPU, with a capacity policy that requires at least 1 GB of system RAM kept free and CPU priority
given to the API. Section 11 budgets the identity edge as *"service léger + volume SQLite
persistant"*. A JVM-based identity provider with realms, clients, mappers and its own relational
database does not fit that line item next to PostgreSQL, VersityGW, Redis, RabbitMQ, the API, the
web unit and an OCR worker — and the OCR worker is the component the budget is actually being
protected for, at concurrency 1 with a per-file cap.

What is *implemented* in this repository is the edge contract rather than a running deployment:
[`../../apps/edge-auth/`](../../apps/edge-auth/) holds the proxy and Tinyauth configuration, and
[`../../apps/edge-auth/policy/header-allowlist.md`](../../apps/edge-auth/policy/header-allowlist.md)
fixes which forwarded identity headers the API plane will accept. On the API side,
`services/api/app/core/identity.py` parses that forwarded identity, and the log allowlist
([`../../services/api/app/core/logging/allowlist.py`](../../services/api/app/core/logging/allowlist.py))
documents that `user_id` is pseudonymous and that an email is refused in that field.

Section 08 also leaves one thing genuinely open, and this ADR does not close it: MFA is mandatory
for `platform_admin` and `tenant_admin`, but the source itself flags *"support dans la version de
Tinyauth retenue à vérifier"*.

## Decision

The VPS variant authenticates browsers with Tinyauth behind a reverse proxy performing
forward-auth, and treats any future adoption of Keycloak as an IAM architecture change that needs
its own ADR superseding this one — not as a component that was always included.

## Options rejected

- **Keycloak** — the source removes it by name for this variant. On the operating side it would
  claim a large, mostly idle share of the 8 GB alongside its own datastore, against a policy that
  keeps 1 GB free and gives the CPU to the API; on the design side it brings realm, client and
  mapper configuration that nothing in the spec needs, since business authorisation is decided in
  FastAPI and not in tokens (see [`0012-deterministic-decision-maker.md`](0012-deterministic-decision-maker.md)
  for the companion rule that planning never grants a permission).
- **Authentication inside the FastAPI application** — would move session handling and credential
  verification into the same process as document and job handling, and would lose the property that
  makes forwarded identity safe at all: a trusted edge that strips every `Remote-*` header a client
  tried to inject. Section 08 requires that stripping to happen at the proxy.
- **A hosted external identity provider** — adds a sub-processor and an international-transfer
  analysis for authentication data before a single document is processed, and is absent from the
  source. It stays available as a future ADR, with the compliance work that implies.
- **No identity edge at all, mTLS between units only** — gives no browser session, no role for
  `reviewer` or `auditor` to hold, and no revocation path when a user leaves, which section 08
  requires (*"compte désactivé et sessions révoquées"*).

## Consequences

**Easier.** The identity edge is a small unit with a single SQLite volume, so the memory it holds is
predictable and the backup surface is one file. Business authorisation stays where the spec puts
it — the ACL predicate in
[`../../services/api/app/policy/acl.py`](../../services/api/app/policy/acl.py) — rather than being
split between token claims and application code.

**Harder.** Everything depends on the proxy being the only source of identity headers. If a
`Remote-*` header can reach the API from anywhere but the trusted proxy network, authentication is
bypassed outright. Tinyauth also offers fewer built-in features than Keycloak: no SAML, no
federation, no fine-grained admin console.

**Must now be watched.**
- MFA availability for `platform_admin` and `tenant_admin` in the retained Tinyauth version. This is
  **unverified**, and section 08 makes it mandatory, so it is an open obligation and not a detail.
- Header stripping and trusted-proxy configuration, asserted by
  [`../../apps/edge-auth/policy/header-allowlist.md`](../../apps/edge-auth/policy/header-allowlist.md)
  and the security suite under [`../../services/api/tests/security/`](../../services/api/tests/security/).
- `auth_denied` volume, which section 10 lists as a log category and the security dashboard watches.
- The Tinyauth SQLite volume: encrypted at rest per section 09, and present in the backup set
  described in [`../../infra/backup/README.md`](../../infra/backup/README.md), since losing it means
  losing every account.

## Compliance impact

Tinyauth holds account and session data, for which the operator is the controller under spec
section 08A-A (*"Comptes, sécurité et exploitation du service"*). That store is already named in the
retention table (accounts: period of use + 30 days) and in the erasure table (*"Tinyauth — compte et
sessions supprimés"*); see
[`../../services/api/app/privacy/retention.py`](../../services/api/app/privacy/retention.py),
[`../../packages/db/schema/retention.md`](../../packages/db/schema/retention.md) and
[`../../packages/db/schema/erasure.md`](../../packages/db/schema/erasure.md).

Because Tinyauth is self-hosted on the same VPS, this decision adds **no sub-processor and no
international transfer**. That is a substantive part of its value: choosing a hosted identity
provider instead would add both, and would require a DPIA screening update and tenant information
before activation. No DPIA screening change is triggered by this ADR.

## Verification

- [`../../apps/edge-auth/policy/header-allowlist.md`](../../apps/edge-auth/policy/header-allowlist.md)
  — the accepted forwarded-identity headers, and the rule that a new one needs an ADR.
- [`../../services/api/tests/security/`](../../services/api/tests/security/) — forwarded-identity
  and authorisation tests in the API security suite, run by
  [`../../scripts/test-security.sh`](../../scripts/test-security.sh).
- [`../../scripts/ci-verify-hardening.sh`](../../scripts/ci-verify-hardening.sh) — container and
  edge hardening assertions, against [`../../infra/docker/hardening.md`](../../infra/docker/hardening.md).
- [`../runbooks/13-key-rotation.md`](../runbooks/13-key-rotation.md) — session and key rotation.
- Open item, not yet verifiable: MFA support for administrator roles in the retained Tinyauth
  version. Until it is verified and recorded, section 08's MFA requirement is unmet.

## Related

- [`0008-six-to-eight-deployment-units.md`](0008-six-to-eight-deployment-units.md) — why `edge-auth`
  is one of the units that is *not* merged into the API
- [`../../apps/edge-auth/README.md`](../../apps/edge-auth/README.md) — the edge unit
- [`../../services/api/app/policy/README.md`](../../services/api/app/policy/README.md) — where
  business authorisation is decided instead
- [`../compliance/README.md`](../compliance/README.md) — controller/processor roles (spec 08A-A)
