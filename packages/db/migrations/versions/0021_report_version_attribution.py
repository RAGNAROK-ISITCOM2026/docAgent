"""Give `report_versions` the attribution columns a patched or restored version carries.

Purpose:
  `0018_run_outputs` created `report_versions` with the columns a GENERATED version needs. The
  report editor (`POST /reports/{run_id}/patch` and `/restore`, `services/api/app/jobs/patches.py`)
  appends versions that also record who decided, why, from which version a restore copied, and the
  patch id - the fields `jobs.schemas.ReportVersion` already has. Without columns for them the
  editor could only run on the in-memory store, and every reviewer decision was lost on restart.

Tables and columns:
  report_versions: + restored_from integer, + decided_by text, + reason_key text, + note text,
    + patch_id text. All nullable (version 1 has none of them).
  CHECKs: restored_from is set exactly when origin = 'restored'; restored_from < version; a
    patched or restored version names decided_by; reason_key is a catalogue key; note <= 1000
    characters; decided_by and patch_id bounded.

Personal data:
  YES. `decided_by` is a pseudonymous user identifier; `note` is the reviewer's own words (free
  text, never logged, repr-hidden in the model). `reason_key` and `patch_id` are not personal data.

Retention:
  Same as the row: `postgres.report_versions`, 30 days after the run ends, delete
  (db/schema/retention.md). No separate rule: the columns live and die with their version.

Erasure:
  Row delete, by cascade from the run and through the existing `report_versions` erasure spec for
  a document. For a subject request the rows a reviewer patched are deleted with the run they
  belong to; `decided_by` is not kept on its own anywhere (db/schema/erasure.md).

Tenant isolation:
  No new table. `report_versions` keeps its tenant-led key and FORCEd RLS policy from 0018.

Expand/contract phase:
  Expand. Nullable columns, CHECKs that every existing row (origin = 'generated', nothing
  attributed) already satisfies. No backfill.

Rollback plan:
  downgrade() refuses while any patched or restored version exists, because dropping the columns
  would leave versions that no longer say who decided them - an unattributable decision in the
  record. Export or delete those rows first (they are re-creatable only by the reviewer).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021_report_version_attribution"
down_revision = "0020_run_command_payload_and_activations"
branch_labels = None
depends_on = None

# Mirrors `jobs.schemas` (CatalogueKey, Identifier, the note cap). Written out, not imported: a
# migration must keep working when the application code it was written against has moved on.
CATALOGUE_KEY_SHAPE = "^[a-z0-9.]{1,128}$"
RESOURCE_ID_SHAPE = "^[A-Za-z0-9_-]{1,64}$"
NOTE_MAX_CHARS = 1000

CHECKS: tuple[tuple[str, str], ...] = (
    (
        "report_versions_restored_from_iff_restore",
        "(origin = 'restored') = (restored_from IS NOT NULL)",
    ),
    (
        "report_versions_restored_from_is_earlier",
        "restored_from IS NULL OR (restored_from >= 1 AND restored_from < version)",
    ),
    (
        "report_versions_decision_is_attributed",
        "origin = 'generated' OR decided_by IS NOT NULL",
    ),
    (
        "report_versions_reason_key_shape",
        f"reason_key IS NULL OR reason_key ~ '{CATALOGUE_KEY_SHAPE}'",
    ),
    (
        "report_versions_note_bounded",
        f"note IS NULL OR char_length(note) <= {NOTE_MAX_CHARS}",
    ),
    (
        "report_versions_decided_by_bounded",
        "decided_by IS NULL OR char_length(decided_by) BETWEEN 1 AND 128",
    ),
    (
        "report_versions_patch_id_shape",
        f"patch_id IS NULL OR patch_id ~ '{RESOURCE_ID_SHAPE}'",
    ),
)


def upgrade() -> None:
    op.add_column("report_versions", sa.Column("restored_from", sa.Integer(), nullable=True))
    op.add_column("report_versions", sa.Column("decided_by", sa.Text(), nullable=True))
    op.add_column("report_versions", sa.Column("reason_key", sa.Text(), nullable=True))
    op.add_column("report_versions", sa.Column("note", sa.Text(), nullable=True))
    op.add_column("report_versions", sa.Column("patch_id", sa.Text(), nullable=True))
    for name, condition in CHECKS:
        op.create_check_constraint(name, "report_versions", condition)


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM report_versions WHERE origin <> 'generated') THEN
            RAISE EXCEPTION
              'report_versions holds patched or restored versions; remove them before downgrading 0021';
          END IF;
        END $$;
        """
    )
    for name, _condition in reversed(CHECKS):
        op.drop_constraint(name, "report_versions", type_="check")
    for column in ("patch_id", "note", "reason_key", "decided_by", "restored_from"):
        op.drop_column("report_versions", column)
