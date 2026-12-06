"""Store the run command's payload inline, and give provider activations their audit columns.

Purpose:
  `run_commands` was designed to hold `payload_ref` (the user's question in object storage) and
  no code ever wrote either the row or the object, so `GET /internal/v1/runs/{id}/command` could
  only 404 and no agent run could start. The command is small - a question of at most 2000
  characters plus the policy snapshot and the plan - so it is stored inline in a bounded `payload`
  jsonb, read by the API only. `provider_activations` lacked the fields `llm.modes.Activation`
  records (endpoint, DPA flag, the hash of the text shown, retention days, who confirmed), so an
  activation could not be persisted and every restart deactivated every provider.

Tables and columns:
  run_commands: + payload jsonb (nullable); payload_ref becomes nullable; CHECK exactly one of
    payload / payload_ref; CHECK octet_length(payload::text) <= 16384.
  provider_activations: + endpoint_url text, + dpa_on_file boolean NOT NULL DEFAULT false,
    + displayed_text_hash text, + retention_days integer, + confirmed_by text.

Personal data:
  YES. run_commands.payload holds the user's question (free text, personal data, possibly
  special-category by content) and the caller's roles. It is never logged, never sent on the
  queue, and the worker role loses SELECT on the table in this revision: the worker reads the
  command only through the API's internal route. provider_activations.confirmed_by is a
  pseudonymous user identifier; the other new columns are configuration, not personal data.

Retention:
  run_commands.payload: 7 days after the run ends, the table's existing rule (RUN_COMMAND_DAYS
  in 0009), delete. provider_activations.confirmed_by: life of the tenant + 36 months like the
  rest of the row, anonymised with the user. Registered in db/schema/retention.md.

Erasure:
  run_commands.payload: row delete, by cascade from the run and directly on an erasure of the
  subject's runs; the payload is inline, so deleting the row is the whole erasure - there is no
  object left behind. provider_activations.confirmed_by: anonymised with the user, never deleted
  with a subject request (it is the tenant's transfer authorisation record). Registered in
  db/schema/erasure.md.

Tenant isolation:
  No new table. Both tables keep tenant_id-led keys and the FORCEd docagent.tenant_id policy.
  Revoking the worker's SELECT/UPDATE on run_commands narrows the set of roles that can read a
  question to the API.

Expand/contract phase:
  Expand. New nullable columns and relaxed NOT NULL with a stricter CHECK; no backfill (no row
  was ever written to run_commands, and provider_activations rows keep defaults).

Rollback plan:
  Reversible while no inline payload is stored. downgrade() refuses when any run_commands row has
  a payload, because restoring `payload_ref NOT NULL` would need an object that was never
  written; drain or let the 7-day retention expire first. Dropping the activation columns loses
  the recorded endpoint and confirmation of every activation, which deactivates nothing by
  itself but leaves rows the API cannot re-read: re-activate providers after a downgrade.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from tenancy_rls import ROLE_WORKER, grant

revision = "0020_run_command_payload_and_activations"
down_revision = "0019_rights_request_intake"
branch_labels = None
depends_on = None

MAX_PAYLOAD_OCTETS = 16_384


def upgrade() -> None:
    op.add_column("run_commands", sa.Column("payload", sa.dialects.postgresql.JSONB(), nullable=True))
    op.alter_column("run_commands", "payload_ref", existing_type=sa.Text(), nullable=True)
    op.drop_constraint("run_commands_payload_is_ref", "run_commands", type_="check")
    op.create_check_constraint(
        "run_commands_payload_is_ref",
        "run_commands",
        "payload_ref is null or length(payload_ref) between 1 and 512",
    )
    op.create_check_constraint(
        "run_commands_payload_xor_ref",
        "run_commands",
        "(payload is null) <> (payload_ref is null)",
    )
    # Bounded so the column cannot quietly become a document store.
    op.create_check_constraint(
        "run_commands_payload_bounded",
        "run_commands",
        f"payload is null or octet_length(payload::text) <= {MAX_PAYLOAD_OCTETS}",
    )
    # The worker reads its command through GET /internal/v1/runs/{id}/command, never the table.
    op.execute(f"REVOKE SELECT, UPDATE ON run_commands FROM {ROLE_WORKER}")

    op.add_column("provider_activations", sa.Column("endpoint_url", sa.Text(), nullable=True))
    op.add_column(
        "provider_activations",
        sa.Column("dpa_on_file", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "provider_activations", sa.Column("displayed_text_hash", sa.Text(), nullable=True)
    )
    op.add_column("provider_activations", sa.Column("retention_days", sa.Integer(), nullable=True))
    op.add_column("provider_activations", sa.Column("confirmed_by", sa.Text(), nullable=True))
    op.create_check_constraint(
        "provider_activations_endpoint_bounded",
        "provider_activations",
        "endpoint_url is null or (length(endpoint_url) between 9 and 512 "
        "and endpoint_url like 'https://%')",
    )
    op.create_check_constraint(
        "provider_activations_text_hash_shape",
        "provider_activations",
        "displayed_text_hash is null or displayed_text_hash ~ '^[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        "provider_activations_retention_non_negative",
        "provider_activations",
        "retention_days is null or retention_days >= 0",
    )
    op.create_check_constraint(
        "provider_activations_confirmed_by_bounded",
        "provider_activations",
        "confirmed_by is null or length(confirmed_by) between 1 and 128",
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM run_commands WHERE payload IS NOT NULL) THEN
            RAISE EXCEPTION
              'run_commands holds inline payloads; let them expire before downgrading 0020';
          END IF;
        END $$;
        """
    )
    for name in (
        "provider_activations_confirmed_by_bounded",
        "provider_activations_retention_non_negative",
        "provider_activations_text_hash_shape",
        "provider_activations_endpoint_bounded",
    ):
        op.drop_constraint(name, "provider_activations", type_="check")
    for column in ("confirmed_by", "retention_days", "displayed_text_hash", "dpa_on_file",
                   "endpoint_url"):
        op.drop_column("provider_activations", column)

    grant("run_commands", ROLE_WORKER, "SELECT, UPDATE")
    op.drop_constraint("run_commands_payload_bounded", "run_commands", type_="check")
    op.drop_constraint("run_commands_payload_xor_ref", "run_commands", type_="check")
    op.drop_constraint("run_commands_payload_is_ref", "run_commands", type_="check")
    op.alter_column("run_commands", "payload_ref", existing_type=sa.Text(), nullable=False)
    op.create_check_constraint(
        "run_commands_payload_is_ref",
        "run_commands",
        "length(payload_ref) between 1 and 512",
    )
    op.drop_column("run_commands", "payload")
