"""The three stores an agent run writes into: reports, findings, analyses.

WHY THESE THREE, TOGETHER
--------------------------
`composition.py` registered `report_repository`, `finding_repository` and `analysis_repository`
as in-memory and **provisional**, for one stated reason: "no `findings`, `run_analyses` or
`report_versions` table exists". That is the whole blocker, and it sits upstream of more than it
looks — `/analysis/{document_id}` and `/audit/{run_id}` render nothing, an export has no report
to render, and any agent that did run would lose its output on the next restart.

They land in one revision because they are one fact: what a run produced. Splitting them would
leave a release where a report exists and the findings that contest it do not.

PERSONAL DATA, AND WHERE IT IS DECLARED
----------------------------------------
Two of these hold document-derived prose and are **personal data**:

* `findings.summary` / `findings.resolution_note` — the model marks both `repr=False`, and this
  table is the reason: they are stored and rendered, never logged.
* `run_analyses.claims` — a claim quotes what a document said.

`report_versions.report` holds generated sections derived from the same source. All three are
therefore registered in `app/privacy/stores.py` and appear in the retention and erasure tables
in this same change, as section 3 of CLAUDE.md requires. They cascade from their run, and their
run from its job and document — but each is its own policy unit, for the same reason
`postgres.document_versions` is: cascading from a document does not make it the same personal
data.

WHY JSONB FOR THE NESTED PARTS
-------------------------------
`sections`, `evidence`, `claims`, `coverage` and `decisions` are validated nested models with
their own contract schemas. Flattening them into tables would restate a published schema in DDL
and give it a second place to drift. What is promoted to real columns is exactly what is queried
or constrained: a finding's type, severity and status (the audit surface filters on them), its
run, and the ids. The payload keeps its shape; the queryable facts get columns.

Evidence is NOT optional: `Finding` refuses an empty tuple so a finding can always be contested,
and `findings_evidence_present` enforces the same thing one layer down, where a writer that
skipped the model cannot bypass it.

Purpose:
  Persist what an agent run produced -- report versions, findings, analyses -- so the three
  provisional in-memory repositories in composition.py can become real.

Tables and columns:
  report_versions(tenant_id, run_id, version, origin, parent_version, report jsonb, decisions
  jsonb, created_at); findings(tenant_id, finding_id, run_id, type, severity, status,
  summary_key, resolution_key, summary, resolution_note, evidence jsonb, claim_ids jsonb,
  confidence, detected_by, detected_at, requires_human_review, review_record_id, resolved_at);
  run_analyses(tenant_id, run_id, claims jsonb, coverage jsonb, language, created_at).
  Each has a composite FK (tenant_id, run_id) -> runs ON DELETE CASCADE and a resource-id shape
  CHECK on run_id (`enforce_ids`). No existing table is altered.

Personal data:
  YES. `report_versions.report`, `findings.summary`, `findings.resolution_note`,
  `findings.evidence` and `run_analyses.claims` hold document-derived or reviewer-written prose.

Retention:
  Legal basis: contract. 30 days, then delete, for all three tables -- `RETENTION_TABLE` in
  services/api/app/privacy/retention.py -- and earlier by cascade from `runs` when the run or
  its document is erased.

Erasure:
  Row delete per document through runs -> jobs -> document_id, with a count(*) verification per
  table (services/api/app/privacy/erasure_stores.py `_run_output_spec`); the rows also go by the
  ON DELETE CASCADE from `runs`. Subject scope is refused (`scope_not_supported`) until a
  subject-to-document mapping exists.

Tenant isolation:
  All three tables carry tenant_id leading their primary key, have RLS ENABLED and FORCED via
  `enable_tenant_rls`, and reference runs through a composite (tenant_id, run_id) FK, so a
  parent run in another tenant is structurally impossible.

Expand/contract phase:
  Expand only. Three new tables; nothing existing is altered.

Rollback plan:
  `downgrade()` drops the policies, indexes and the three tables. Data lost: every report
  version, finding and analysis written since the upgrade. Dump the three tables first if they
  must survive.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from idshape import enforce_ids
from sqlalchemy.dialects import postgresql
from tenancy_rls import (
    ROLE_API,
    ROLE_AUDITOR,
    ROLE_WORKER,
    drop_tenant_rls,
    enable_tenant_rls,
    grant,
)

revision = "0018_run_outputs"
down_revision = "0017_run_projection_and_review"
branch_labels = None
depends_on = None

# All five mirror `app/jobs/schemas.py`. Written out rather than imported: a migration must keep
# working when the application code it was written against has moved on.
REPORT_ORIGINS = ("generated", "patched", "restored")
FINDING_TYPES = (
    "contradiction",
    "unsupported_statement",
    "missing_mandatory_field",
    "inconsistent_amount",
    "inconsistent_date",
    "expired_validity",
    "duplicate_clause",
    "unsigned_document",
    "illegible_page",
    "outdated_reference",
    "incomplete_procedure",
    "policy_violation",
    "formatting_defect",
    "other",
)
SEVERITIES = ("info", "low", "medium", "high", "critical")
FINDING_STATUSES = ("open", "acknowledged", "resolved", "dismissed", "false_positive")
DETECTED_BY = ("auditor", "verifier", "analyzer", "human", "rule")

# ADR 0019: resource ids are opaque. The shape `runs_run_id_is_resource_id` already applies.
RESOURCE_ID_SHAPE = "^[A-Za-z0-9_-]{1,64}$"
# A catalogue key, never free text: it is rendered, so prose here could smuggle generated text
# into the interface as a label.
CATALOGUE_KEY_SHAPE = "^[a-z0-9.]{1,128}$"


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{value}'" for value in values) + ")"


def upgrade() -> None:
    # ---------------------------------------------------------------- report_versions
    op.create_table(
        "report_versions",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        # NULL only for version 1, which the run generated. Enforced below.
        sa.Column("parent_version", sa.Integer(), nullable=True),
        sa.Column("report", postgresql.JSONB(), nullable=False),
        sa.Column(
            "decisions", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("tenant_id", "run_id", "version", name="report_versions_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="report_versions_run_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("version >= 1", name="report_versions_version_positive"),
        sa.CheckConstraint(_in_list("origin", REPORT_ORIGINS), name="report_versions_origin_known"),
        # A version descends from an EARLIER one, and only version 1 descends from nothing. Both
        # halves matter: without the first a cycle is representable, without the second a
        # generated report could claim a parent it never had.
        sa.CheckConstraint(
            "(version = 1 AND parent_version IS NULL) "
            "OR (version > 1 AND parent_version IS NOT NULL AND parent_version < version)",
            name="report_versions_parent_is_earlier",
        ),
    )
    enforce_ids("report_versions", "run_id")
    enable_tenant_rls("report_versions")
    # No UPDATE: a report version is immutable. A correction is a new version with
    # `origin = 'patched'`, which is what makes a document's history defensible.
    #
    # DELETE *is* granted, and the distinction matters: immutability is a rule about EDITING a
    # version, never about keeping one for ever. `postgres.report_versions` carries a 30-day
    # retention rule and a DELETE erasure action, so withholding the privilege would leave an
    # erasure unable to discharge its own step -- a right defeated by a grant.
    grant("report_versions", ROLE_API, "SELECT, INSERT, DELETE")
    grant("report_versions", ROLE_WORKER, "SELECT")
    grant("report_versions", ROLE_AUDITOR, "SELECT")

    # ------------------------------------------------------------------------ findings
    op.create_table(
        "findings",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("finding_id", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="open"),
        sa.Column("summary_key", sa.Text(), nullable=False),
        sa.Column("resolution_key", sa.Text(), nullable=True),
        # PERSONAL DATA. Document-derived or reviewer-written prose: stored, rendered, never
        # logged. `Finding` marks both `repr=False` for the same reason.
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column(
            "claim_ids", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("detected_by", sa.Text(), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requires_human_review", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("review_record_id", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "finding_id", name="findings_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="findings_run_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            f"finding_id ~ '{RESOURCE_ID_SHAPE}'", name="findings_id_is_resource_id"
        ),
        sa.CheckConstraint(_in_list("type", FINDING_TYPES), name="findings_type_known"),
        sa.CheckConstraint(_in_list("severity", SEVERITIES), name="findings_severity_known"),
        sa.CheckConstraint(_in_list("status", FINDING_STATUSES), name="findings_status_known"),
        sa.CheckConstraint(_in_list("detected_by", DETECTED_BY), name="findings_detector_known"),
        sa.CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0", name="findings_confidence_is_a_fraction"
        ),
        sa.CheckConstraint(
            f"summary_key ~ '{CATALOGUE_KEY_SHAPE}'", name="findings_summary_key_is_a_key"
        ),
        sa.CheckConstraint(
            f"resolution_key IS NULL OR resolution_key ~ '{CATALOGUE_KEY_SHAPE}'",
            name="findings_resolution_key_is_a_key",
        ),
        # The model's own invariant, one layer down where a writer cannot skip it: a finding that
        # points at no page and no block cannot be contested, and an uncontestable finding about
        # a person is exactly what must not be storable.
        sa.CheckConstraint(
            "jsonb_typeof(evidence) = 'array' AND jsonb_array_length(evidence) >= 1",
            name="findings_evidence_present",
        ),
        # A resolved finding records when. Left unconstrained, "resolved" becomes a label with no
        # event behind it.
        sa.CheckConstraint(
            "status NOT IN ('resolved', 'dismissed', 'false_positive') OR resolved_at IS NOT NULL",
            name="findings_resolution_has_a_time",
        ),
    )
    op.create_index("findings_run_idx", "findings", ["tenant_id", "run_id", "severity"])
    op.create_index(
        "findings_open_idx",
        "findings",
        ["tenant_id", "detected_at"],
        postgresql_where=sa.text("status = 'open'"),
    )
    enforce_ids("findings", "run_id")
    enable_tenant_rls("findings")
    # The api writes findings on the worker's behalf over /internal/v1, and a reviewer updates
    # their status. UPDATE is granted for that and for nothing else.
    # DELETE for the same reason as report_versions: the retention rule says DELETE, so the
    # privilege has to exist or an erasure cannot prove its own step.
    grant("findings", ROLE_API, "SELECT, INSERT, UPDATE, DELETE")
    grant("findings", ROLE_WORKER, "SELECT")
    grant("findings", ROLE_AUDITOR, "SELECT")

    # -------------------------------------------------------------------- run_analyses
    op.create_table(
        "run_analyses",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        # PERSONAL DATA: a claim quotes what a document said, with the provenance proving it.
        sa.Column(
            "claims", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "coverage", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("tenant_id", "run_id", name="run_analyses_pk"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["runs.tenant_id", "runs.run_id"],
            name="run_analyses_run_fk",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("jsonb_typeof(claims) = 'array'", name="run_analyses_claims_is_array"),
        sa.CheckConstraint(
            "jsonb_typeof(coverage) = 'object'", name="run_analyses_coverage_is_object"
        ),
        # A BCP-47 tag, bounded. The Analyzer reports the language it worked in; it is not prose.
        sa.CheckConstraint(
            "language IS NULL OR language ~ '^[A-Za-z0-9-]{2,32}$'",
            name="run_analyses_language_is_a_tag",
        ),
    )
    enforce_ids("run_analyses", "run_id")
    enable_tenant_rls("run_analyses")
    grant("run_analyses", ROLE_API, "SELECT, INSERT, DELETE")
    grant("run_analyses", ROLE_WORKER, "SELECT")
    grant("run_analyses", ROLE_AUDITOR, "SELECT")
    # No UPDATE: one analysis per run, written once. Re-analysing is a new run, not an
    # overwrite of the record of what the last one concluded. DELETE is granted for erasure.


def downgrade() -> None:
    drop_tenant_rls("run_analyses")
    op.drop_table("run_analyses")
    drop_tenant_rls("findings")
    op.drop_index("findings_open_idx", table_name="findings")
    op.drop_index("findings_run_idx", table_name="findings")
    op.drop_table("findings")
    drop_tenant_rls("report_versions")
    op.drop_table("report_versions")
