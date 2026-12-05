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

Current inventory, 855 tests across 39 modules (measured with
`pytest tests/unit --collect-only -q`). Teammate A added `test_antivirus_adapter.py`,
`test_upload_persistence.py`, `test_internal_surface.py` (since split into
`test_internal_identity.py`), `test_realtime_execution.py`, `test_composition_adapters.py` and
`test_broker_contract.py` during this wave and asked for them to be listed here.

| module | tests |
| --- | --- |
| `test_acl_predicate.py` | 15 |
| `test_acl_versions.py` | 15 |
| `test_antivirus_adapter.py` | 16 |
| `test_broker_contract.py` | 28 |
| `test_composition_adapters.py` | 16 |
| `test_context_and_settings.py` | 17 |
| `test_corpus_document_types.py` | 18 |
| `test_error_envelope.py` | 18 |
| `test_export_download.py` | 23 |
| `test_findings_and_analysis.py` | 26 |
| `test_internal_identity.py` | 35 |
| `test_jobs_idempotency.py` | 16 |
| `test_llm_key_reference.py` | 8 |
| `test_postgres_legal_basis_registry.py` | 4 |
| `test_postgres_rights_repository.py` | 7 |
| `test_privacy_erasure.py` | 17 |
| `test_privacy_erasure_executor.py` | 16 |
| `test_privacy_erasure_queue.py` | 37 |
| `test_privacy_legal_basis.py` | 25 |
| `test_privacy_restriction_acl.py` | 17 |
| `test_privacy_rights_checklists.py` | 58 |
| `test_privacy_store_adapters.py` | 57 |
| `test_provider_key_custody.py` | 43 |
| `test_quarantine.py` | 20 |
| `test_quota_usage_counter.py` | 12 |
| `test_quotas_backpressure.py` | 9 |
| `test_realtime_commands.py` | 24 |
| `test_realtime_events.py` | 29 |
| `test_realtime_execution.py` | 17 |
| `test_report_patch.py` | 28 |
| `test_retention_purge_job.py` | 20 |
| `test_roles.py` | 24 |
| `test_run_access_join.py` | 40 |
| `test_run_ledger.py` | 13 |
| `test_store_vocabulary.py` | 23 |
| `test_upload_caps.py` | 11 |
| `test_upload_objectstore.py` | 26 |
| `test_upload_persistence.py` | 10 |
| `test_versions_provenance.py` | 17 |

The router, middleware, identity-boundary and health tests are **not** here: they need an ASGI
client and live in `../transport/`. Keeping them apart is what lets this directory keep its "no
fastapi, no network" rule, which is why the rules are written as plain functions in the first
place.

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
