---
name: contracts-first
description: Change the schema before the code — OpenAPI and JSON Schema as single source of truth, generation, versioning, drift checks. Use whenever an interface between two components changes.
---

# Contracts first

`packages/contracts/` is the single source of truth. Read its README before changing an interface.

## Order of work
1. Change the schema in `packages/contracts`.
2. Regenerate TypeScript types and Pydantic models.
3. Change the implementations on both sides.
4. Update `docs/contracts/` if the human-readable meaning changed.

Writing the payload shape by hand on either side is the mistake this skill exists to prevent.

## What is under contract
The `/api/v1` OpenAPI document · Document IR · Evidence Pack · claims · findings · the execution
plan · agent inputs and outputs · export manifests · AG-UI events · queue messages.

## Versioning
Semantic versions. Add optional fields freely. Removing or re-typing a field, or tightening a
constraint, is a breaking change: ship it behind a new version and keep the old one until every
consumer has moved. Mark the old one deprecated with a date, not with silence.

## Checks
CI fails when generated artefacts drift from the schemas, and when a schema changes without a
version bump. A contract change without a test that exercises it is not done.
