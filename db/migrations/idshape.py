"""Resource-id column shape, shared by every migration.

[ADR 0019](../../docs/adr/0019-opaque-prefixed-resource-ids.md) makes a job, run, document and
rights-request id an **opaque prefixed string** — the API mints `job-<32 hex>`, `run-<32 hex>`,
`doc-<32 hex>`, `req-<32 hex>`, `cid-<32 hex>`. The ADR's Consequences section states the database
half: "nothing may store one in a `uuid` column; Postgres columns for these ids must be `text`
with a check constraint". `job-0a1b...` cannot occupy a `uuid` column, and parsing the prefix off
to make it fit is precisely what the ADR forbids.

So a resource id column is `text` with the contract's own pattern as a CHECK, and **no server
default**: the application mints the id, so a `gen_random_uuid()` default would produce a value of
the wrong shape and silently defeat the constraint on any insert that omitted the column.

### What is NOT a resource id

`tenant_id` and every `*_user_id` stay `uuid`. They are internal surrogate keys: the API never
mints them, they never appear in a contract as an opaque id, and the external handles live in
their own columns (`tenants.slug`, `users.external_subject`). `tenant_id` additionally carries the
row-level-security predicate, which casts `current_setting('docagent.tenant_id')` to `::uuid`
(`tenancy_rls.py`), so changing it is a separate decision with its own blast radius — not one to
take in passing. Likewise `block_id`, `step_id`, `entry_id` and `policy_id` are database-generated
and stay `uuid`.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# Byte-for-byte the contract's shape: `components.schemas.ResourceId` in
# packages/contracts/openapi/api-v1.yaml, and identity.json's tenant_id pattern before it.
RESOURCE_ID_PATTERN = "^[A-Za-z0-9_-]{1,64}$"

# A correlation id is NOT a resource id and must not share its constraint. The API accepts one
# from the edge's `X-Request-Id` after re-validating it against
# `services/api/app/core/identity.py:_REQUEST_ID_PATTERN`, which is this pattern: it allows a
# DOT and runs to 128 characters. Applying RESOURCE_ID_PATTERN here would reject a correlation
# id the API had already accepted, turning a legitimate request into a write failure - a
# constraint that is stricter than the code is not safety, it is an outage.
CORRELATION_ID_PATTERN = "^[A-Za-z0-9._-]{8,128}$"


def resource_id(name: str, *, nullable: bool = False, primary_key: bool = False) -> sa.Column:
    """One opaque resource-id column. `text`, no server default, shape enforced by `enforce_ids`."""
    return sa.Column(name, sa.Text(), nullable=nullable, primary_key=primary_key)


def enforce_ids(table: str, *columns: str) -> None:
    """Add the shape CHECK for each resource-id column on `table`.

    Emitted as a named constraint after `create_table` so the call site reads as a list of which
    columns on this table are resource ids — which is also the review question. The `IS NULL OR`
    guard makes one form correct for nullable and NOT NULL columns alike.
    """
    for column in columns:
        op.create_check_constraint(
            f"{table}_{column}_is_resource_id",
            table,
            f"{column} is null or {column} ~ '{RESOURCE_ID_PATTERN}'",
        )


def enforce_correlation_ids(table: str, *columns: str) -> None:
    """Add the wider correlation-id CHECK. See `CORRELATION_ID_PATTERN` for why it differs."""
    for column in columns:
        op.create_check_constraint(
            f"{table}_{column}_is_correlation_id",
            table,
            f"{column} is null or {column} ~ '{CORRELATION_ID_PATTERN}'",
        )


def drop_enforced_ids(table: str, *columns: str) -> None:
    """For a downgrade that keeps the table. A dropped table takes its constraints with it."""
    for column in columns:
        op.drop_constraint(f"{table}_{column}_is_resource_id", table, type_="check")


__all__ = [
    "CORRELATION_ID_PATTERN",
    "RESOURCE_ID_PATTERN",
    "drop_enforced_ids",
    "enforce_correlation_ids",
    "enforce_ids",
    "resource_id",
]
