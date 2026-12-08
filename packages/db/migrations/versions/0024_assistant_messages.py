"""`assistant_messages`: the conversational assistant's turns, kept for 7 days.

Purpose:
  Store one row per chat turn so `POST /assistant/messages` can queue a reply that worker-agent
  reads over `/internal/v1` (RabbitMQ carries only the message id), and `GET
  /assistant/messages/{id}` can return it to the one user who asked (ADR 0023).

Tables and columns:
  assistant_messages(tenant_id, message_id, conversation_id, owner_subject, owner_user_id,
  owner_roles, acl_version, locale, document_id, role, reply_to, text, citations, action,
  served_blocks, model_id, state, error_code, attempt, created_at, answered_at, expires_at).
  `owner_roles` and `acl_version` snapshot the asker so the internal context read can rebuild
  their request context and re-check the document ACL as them (the export path does the same).

Personal data:
  YES. `text` is the user's own words or a generated reply that may quote a document;
  `owner_subject` is the forwarded user handle (pseudonymous, an email in some deployments);
  `citations` and `served_blocks` name document versions, pages and blocks (identifiers, no
  text). Registered as `postgres.assistant_messages` in `app/privacy/stores.py`.

Retention:
  7 days from creation. The API writes `expires_at = created_at + 7 days` explicitly (the CHECK
  forbids anything later) and every read excludes expired rows. Physical deletion is the
  retention sweep (`purge_stores.py`), which is NOT yet scheduled (docs/compliance/12, gap list).

Erasure:
  DELETE by document (`document_id`) and by subject (`owner_user_id`, the `users.user_id`
  resolved at insert, NOT NULL so no row escapes it), through `erasure_stores.py`; and by cascade
  when the document row or the user message a reply answers is deleted.

Tenant isolation:
  `tenant_id` leads the primary key, RLS is forced, and the document foreign key is composite on
  (tenant_id, document_id), so a turn can never name another tenant's document. Only the API role
  is granted access; `docagent_worker` gets nothing - the worker reads a turn through the API.

Expand/contract phase:
  Expand only. A new table; no existing table is altered.

Rollback plan:
  `downgrade` drops the table. Chat history is lost (it is a 7-day convenience store, not a record
  anything else depends on); in-flight `assistant.reply` deliveries then answer 404 and are
  dead-lettered by the worker's bounded redelivery rule. No other table references this one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import RESOURCE_ID_PATTERN, enforce_ids
from sqlalchemy.dialects import postgresql
from tenancy_rls import ROLE_API, drop_tenant_rls, enable_tenant_rls, grant

revision = "0024_assistant_messages"
down_revision = "0023_upload_sessions"
branch_labels = None
depends_on = None

ROLES = ("user", "assistant")
STATES = ("queued", "running", "answered", "failed", "unavailable")
MAX_USER_TEXT = 2000  # AssistantMessageRequest.message
MAX_REPLY_TEXT = 8000  # AssistantReply.text
_ID_COLUMNS = ("message_id", "conversation_id", "document_id", "reply_to")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"


def upgrade() -> None:
    op.create_table(
        "assistant_messages",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("message_id", sa.Text(), nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("owner_subject", sa.Text(), nullable=False),
        # NOT NULL: subject erasure deletes and PROVES on this column, so a row without it would
        # be invisible to an erasure that reports zero residuals. An asker with no `users` row is
        # refused by the API instead (fail closed, as export_artifacts' requester is).
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column(
            "owner_roles",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("acl_version", sa.Text(), nullable=True),
        sa.Column("locale", sa.Text(), nullable=True),
        sa.Column("document_id", sa.Text(), nullable=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("reply_to", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "citations", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("action", postgresql.JSONB(), nullable=True),
        sa.Column(
            "served_blocks",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now() + interval '7 days'"),
        ),
        sa.PrimaryKeyConstraint("tenant_id", "message_id", name="assistant_messages_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.document_id"],
            name="assistant_messages_document_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "reply_to"],
            ["assistant_messages.tenant_id", "assistant_messages.message_id"],
            name="assistant_messages_reply_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(_in_list("role", ROLES), name="assistant_messages_role_known"),
        sa.CheckConstraint(
            "locale IS NULL OR locale IN ('fr', 'ar', 'en')", name="assistant_messages_locale_known"
        ),
        sa.CheckConstraint(_in_list("state", STATES), name="assistant_messages_state_known"),
        # A reply answers exactly one user turn; a user turn answers nothing.
        sa.CheckConstraint(
            "(role = 'assistant') = (reply_to IS NOT NULL)",
            name="assistant_messages_reply_shape",
        ),
        sa.CheckConstraint(
            f"char_length(text) <= {MAX_REPLY_TEXT} "
            f"AND (role = 'assistant' OR char_length(text) <= {MAX_USER_TEXT})",
            name="assistant_messages_text_capped",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(citations) = 'array' AND jsonb_array_length(citations) <= 20",
            name="assistant_messages_citations_capped",
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code ~ '^[a-z0-9_.]{1,64}$'",
            name="assistant_messages_error_code_shape",
        ),
        sa.CheckConstraint(
            f"model_id IS NULL OR model_id ~ '{RESOURCE_ID_PATTERN}'",
            name="assistant_messages_model_id_shape",
        ),
        sa.CheckConstraint("attempt BETWEEN 1 AND 100", name="assistant_messages_attempt_range"),
        # The retention rule as a constraint, not a convention: no row can be kept past 7 days.
        sa.CheckConstraint(
            "expires_at <= created_at + interval '7 days'",
            name="assistant_messages_expiry_within_7_days",
        ),
    )
    enforce_ids("assistant_messages", *_ID_COLUMNS)
    enable_tenant_rls("assistant_messages")
    # One reply per user turn: a redelivered reply is acknowledged, never written twice.
    op.create_index(
        "assistant_messages_one_reply_idx",
        "assistant_messages",
        ["tenant_id", "reply_to"],
        unique=True,
        postgresql_where=sa.text("reply_to IS NOT NULL"),
    )
    op.create_index(
        "assistant_messages_conversation_idx",
        "assistant_messages",
        ["tenant_id", "owner_subject", "conversation_id", "created_at"],
    )
    op.create_index(
        "assistant_messages_document_idx", "assistant_messages", ["tenant_id", "document_id"]
    )
    op.create_index(
        "assistant_messages_owner_idx", "assistant_messages", ["tenant_id", "owner_user_id"]
    )
    op.create_index("assistant_messages_expiry_idx", "assistant_messages", ["expires_at"])
    # API only. worker-agent holds no database grant and reads a turn through /internal/v1.
    grant("assistant_messages", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")


def downgrade() -> None:
    drop_tenant_rls("assistant_messages")
    for index in (
        "assistant_messages_expiry_idx",
        "assistant_messages_owner_idx",
        "assistant_messages_document_idx",
        "assistant_messages_conversation_idx",
        "assistant_messages_one_reply_idx",
    ):
        op.drop_index(index, table_name="assistant_messages")
    op.drop_table("assistant_messages")
