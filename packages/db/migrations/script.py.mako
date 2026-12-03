"""${message}

Purpose:
  TODO(purpose) one sentence: the domain and the intent, not the mechanism.

Tables and columns:
  TODO(tables) every table and column this revision creates or alters.

Personal data:
  TODO(personal-data) YES or NO. Unknown sensitivity is treated as Sensitive, so an
  unanswered question is not a NO.

Retention:
  TODO(retention) duration, clock start and end-of-life action per personal-data column,
  mirrored as a row in db/schema/retention.md citing this revision id.

Erasure:
  TODO(erasure) erasure action and verification query per personal-data column, mirrored as a
  row in db/schema/erasure.md citing this revision id.

Tenant isolation:
  TODO(isolation) tenant_id NOT NULL, composite foreign keys, RLS policy, index prefix.

Expand/contract phase:
  TODO(phase) expand | backfill | contract.

Rollback plan:
  TODO(rollback) the authoritative recovery path, not just "downgrade".
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = None
depends_on = None


def upgrade() -> None:
    raise NotImplementedError


def downgrade() -> None:
    raise NotImplementedError
