# 0003 - Tenant legal-basis administration
Date: 2026-12-05
Reviewer: Pending independent maintainer review; not yet approved
Verdict: MINOR
VERSION: 1.2.0 -> 1.3.0

## What changed

Added `GET`, `PUT` and `DELETE /privacy/legal-basis/{document_type}/{basis_ref}` with strict
request and response schemas for a tenant's art. 6 basis, allowed-purpose codes, opaque proof
references, and registration/withdrawal timestamps.

## Why

The upload gate reads a tenant-scoped PostgreSQL register, but the API had no tenant-admin path to
record or withdraw an entry. An absent entry correctly blocks uploads; the new operations allow a
tenant to configure the register without weakening that gate.

## Compatibility

MINOR under `packages/contracts/README.md` section 5: adding operations and schemas is
backward-compatible. No existing request or response field is removed, narrowed, or made
required.

## Consumers checked

- `services/api/app/privacy/router.py` implements the operations.
- `services/api/app/privacy/legal_basis.py` provides tenant-scoped database operations.
- `apps/web` and `packages/ui` consume the generated OpenAPI type surface; no UI operation was
  added in this change.
- API contract tests and the generated-model drift check remain required before release.

## Privacy and security review

The schemas carry administrative codes and opaque references, not document content, prompts,
personal data, or secrets. Tenant identity and actor identity are derived from the trusted proxy
and rechecked against active tenant-admin membership in the SQL operation. Queries bind the
tenant id and never log `basis_ref`, proof references, or submitted values. No content guard was
widened.

## Migration note

No schema migration is introduced by this contract change. The API uses the existing
`legal_basis_per_document_type` table from migration `0016_legal_basis_register`. Deployment and
live-database verification are not asserted here.

## Follow-up

An independent maintainer must review this note and the implementation. Tenant/controller and
DPO or lawyer sign-off remains separate from the API's technical record. Specific-purpose
justification and art. 9/10 conditions remain outside these schemas.
