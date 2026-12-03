# unit — rule-level tests for the api unit

> Deployment unit: api
> Spec sections: 08, 08A, 12
> Phase: P0

## 1. Responsibility

Assertions on the rules in isolation: the role matrix (`app.policy.permissions`), the ACL predicate
(`app.policy.acl`), upload caps (`app.documents.validation`), the quarantine gate
(`app.documents.quarantine`), the error envelope (`app.errors`), quotas and back-pressure
(`app.policy.quotas`, `app.policy.backpressure`), idempotency and the queue payload guard
(`app.jobs.idempotency`, `app.core.broker`), retention and erasure proof (`app.privacy`),
versions and provenance (`app.documents.versions`), and AG-UI events (`app.realtime`).

## 2. Planned structure

One module per rule area, named `test_<area>.py`. Builders come from `../factories.py`.

## 3. Interfaces & contracts

Imports only `app/*` plain-Python modules, `docagent_shared` and `pydantic`. No fastapi (installed
but deliberately unused here), no database, no network. `test_error_envelope.py` reads
`packages/contracts/schemas/common/error.json` directly, so a code that drifts from the contract
fails here.

## 4. Implementation plan

### P0
- [x] roles, ACL, caps, quarantine, envelope, quotas, idempotency, erasure, events, versions
- [ ] router-level tests (fastapi 0.165 is installed; `httpx`, which `TestClient` imports, is not)

## 5. Rules & constraints

Fixtures use synthetic markers only; no real personal data. A failing security assertion is fixed
on the other side of the check, never by weakening the test.

## 6. Definition of Done

- [x] Green with `pydantic` and `pytest` alone

## 7. Related

- [`../README.md`](../README.md) · [`../../app/README.md`](../../app/README.md)
