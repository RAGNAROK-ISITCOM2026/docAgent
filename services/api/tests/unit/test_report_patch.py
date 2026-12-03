"""The report patch: the four properties that make a human decision a record rather than an edit.

Each test below pins one of the four claims `app/jobs/patches.py` makes in its module docstring,
because a claim in a comment is a claim nothing checks:

1. a reviewer cannot invent a citation — enforced by the ABSENCE of fields, so it is tested by
   asserting the absence and by asserting the citations are identical across a patch;
2. a rejected block stays in the record;
3. every decision is attributable;
4. versions are append-only, and a stale patch is refused rather than merged.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from docagent_shared.errors import FieldInvariantError
from factories import TENANT_A

from app.composition import InMemoryReportVersionRepository
from app.errors import Conflict, ValidationFailed
from app.jobs.patches import (
    apply_patch,
    exportable_section_ids,
    initial_version,
    restore_version,
    summarise,
)
from app.jobs.schemas import (
    BlockDecision,
    BlockPatch,
    Report,
    ReportPatchRequest,
    ReportRestoreRequest,
    ReportSection,
    ReportVersion,
    ReportVersionOrigin,
    ReportVersionSummary,
    SectionStatus,
)

NOW = datetime(2026, 12, 3, 18, 29, tzinfo=UTC)
LATER = datetime(2026, 12, 3, 19, 0, tzinfo=UTC)
REVIEWER = "user-reviewer"
RUN = "run-1"


def make_report(*section_ids: str) -> Report:
    return Report(
        run_id=RUN,
        structure_id="struct-1",
        template_id="tmpl-1",
        sections=tuple(
            ReportSection(
                section_id=section_id,
                kind="findings",
                title_key="report.section.findings",
                status=SectionStatus.SUPPORTED,
                body=f"body of {section_id}",
                citations=(
                    {
                        "document_id": "doc-1",
                        "version_id": "ver-1",
                        "source_hash": "sha256:" + "a" * 64,
                        "page_number": 2,
                        "block_id": "blk-9",
                    },
                ),
            )
            for section_id in section_ids
        ),
        generated_at=NOW,
    )


def accept(section_id: str) -> BlockPatch:
    return BlockPatch(
        section_id=section_id,
        decision=BlockDecision.ACCEPTED,
        reason_key="review.section.accepted",
    )


def reject(section_id: str) -> BlockPatch:
    return BlockPatch(
        section_id=section_id,
        decision=BlockDecision.REJECTED,
        reason_key="review.section.unsupported",
        note="the figure does not match the annexe",
    )


def patch_of(*decisions: BlockPatch, base: int = 1) -> ReportPatchRequest:
    return ReportPatchRequest(
        base_version=base, decisions=decisions, reason_key="review.pass.first"
    )


def patched(*decisions: BlockPatch, report: Report | None = None) -> ReportVersion:
    head = initial_version(report or make_report("sec-1", "sec-2"), created_at=NOW)
    return apply_patch(
        head, patch_of(*decisions), decided_by=REVIEWER, decided_at=LATER, patch_id="patch-1"
    )


# --- 1. a reviewer cannot invent a citation ------------------------------------------------------


@pytest.mark.parametrize("forbidden", ["body", "citations", "statement", "summary"])
def test_the_patch_vocabulary_has_no_field_for_authoring_content(forbidden: str) -> None:
    """The control is the absence of the field, so the absence is what is pinned.

    If a future change adds a `body` to `BlockPatch` "just for a small correction", this fails —
    which is the point. A reviewer with a text field can write a sentence no claim supports, and
    the citation invariant stops being a property of the shape and becomes a validator someone
    can relax. `extra="forbid"` makes a client-sent field a 422 as well; this asserts the field
    is not even declared.
    """
    assert forbidden not in BlockPatch.model_fields
    assert forbidden not in ReportPatchRequest.model_fields
    assert forbidden not in ReportRestoreRequest.model_fields


def test_a_patch_changes_no_body_and_no_citation() -> None:
    head = initial_version(make_report("sec-1", "sec-2"), created_at=NOW)
    after = apply_patch(
        head, patch_of(reject("sec-1")), decided_by=REVIEWER, decided_at=LATER, patch_id="p-1"
    )

    assert after.report == head.report
    assert [s.citations for s in after.report.sections] == [
        s.citations for s in head.report.sections
    ]


# --- 2. a rejected block stays in the record ----------------------------------------------------


def test_a_rejected_section_stays_in_the_report_with_its_reason() -> None:
    after = patched(reject("sec-1"))

    assert [s.section_id for s in after.report.sections] == ["sec-1", "sec-2"]
    state = next(d for d in after.decisions if d.section_id == "sec-1")
    assert state.decision is BlockDecision.REJECTED
    assert state.reason_key == "review.section.unsupported"
    assert state.excluded_from_export is True


def test_a_rejected_section_is_the_only_one_kept_out_of_an_export() -> None:
    after = patched(reject("sec-1"), accept("sec-2"))

    # A pending section stays exportable, because version 1 has every section pending and an
    # unreviewed report is exportable today. Only a rejection removes a section from the artefact.
    assert exportable_section_ids(after) == ("sec-2",)
    assert exportable_section_ids(initial_version(make_report("sec-1"), created_at=NOW)) == (
        "sec-1",
    )


def test_an_undecided_section_reads_as_pending_and_not_as_accepted() -> None:
    after = patched(accept("sec-1"))

    assert (
        next(d for d in after.decisions if d.section_id == "sec-2").decision
        is BlockDecision.PENDING
    )
    assert summarise(after).pending_count == 1


def test_a_later_patch_carries_an_earlier_decision_forward() -> None:
    first = patched(reject("sec-1"))
    second = apply_patch(
        first,
        patch_of(accept("sec-2"), base=2),
        decided_by="user-other",
        decided_at=LATER,
        patch_id="p-2",
    )

    # The first reviewer's rejection survives a second reviewer's unrelated decision, with its
    # original author: two decisions, two attributions, one version.
    rejected = next(d for d in second.decisions if d.section_id == "sec-1")
    assert rejected.decision is BlockDecision.REJECTED
    assert rejected.decided_by == REVIEWER
    assert next(d for d in second.decisions if d.section_id == "sec-2").decided_by == "user-other"


# --- 3. every decision is attributable -----------------------------------------------------------


def test_a_decision_records_who_and_when() -> None:
    state = next(d for d in patched(accept("sec-1")).decisions if d.section_id == "sec-1")

    assert state.decided_by == REVIEWER
    assert state.decided_at == LATER


def test_an_unattributed_patched_version_cannot_be_constructed() -> None:
    with pytest.raises(FieldInvariantError):
        ReportVersion(
            run_id=RUN,
            version=2,
            origin=ReportVersionOrigin.PATCHED,
            report=make_report("sec-1"),
            created_at=LATER,
            parent_version=1,
            decided_by=None,
        )


def test_a_generated_version_descends_from_nothing() -> None:
    with pytest.raises(FieldInvariantError):
        ReportVersion(
            run_id=RUN,
            version=2,
            origin=ReportVersionOrigin.GENERATED,
            report=make_report("sec-1"),
            created_at=NOW,
            parent_version=1,
        )


def test_only_version_one_may_have_no_parent() -> None:
    with pytest.raises(FieldInvariantError):
        ReportVersion(
            run_id=RUN,
            version=4,
            origin=ReportVersionOrigin.GENERATED,
            report=make_report("sec-1"),
            created_at=NOW,
        )


def test_restored_from_is_set_exactly_when_the_origin_is_a_restore() -> None:
    """A patch claiming `restored_from` would read as a restore in the history, and vice versa."""
    with pytest.raises(FieldInvariantError):
        ReportVersion(
            run_id=RUN,
            version=2,
            origin=ReportVersionOrigin.PATCHED,
            report=make_report("sec-1"),
            created_at=LATER,
            parent_version=1,
            decided_by=REVIEWER,
            restored_from=1,
        )

    with pytest.raises(FieldInvariantError):
        ReportVersion(
            run_id=RUN,
            version=2,
            origin=ReportVersionOrigin.RESTORED,
            report=make_report("sec-1"),
            created_at=LATER,
            parent_version=1,
            decided_by=REVIEWER,
        )


def test_a_restore_cannot_name_itself_or_a_later_version() -> None:
    with pytest.raises(FieldInvariantError):
        ReportVersion(
            run_id=RUN,
            version=2,
            origin=ReportVersionOrigin.RESTORED,
            report=make_report("sec-1"),
            created_at=LATER,
            parent_version=1,
            decided_by=REVIEWER,
            restored_from=2,
        )


# --- 4. append-only, and a stale patch is refused ------------------------------------------------


def test_a_patch_appends_the_next_version_and_names_its_parent() -> None:
    after = patched(accept("sec-1"))

    assert (after.version, after.parent_version) == (2, 1)
    assert after.origin is ReportVersionOrigin.PATCHED
    assert after.patch_id == "patch-1"


def test_a_patch_against_a_superseded_version_is_a_conflict_and_not_a_merge() -> None:
    head = patched(accept("sec-1"))  # head is now version 2

    with pytest.raises(Conflict):
        apply_patch(
            head,
            patch_of(reject("sec-1"), base=1),
            decided_by="user-other",
            decided_at=LATER,
            patch_id="p-stale",
        )


def test_a_decision_about_an_unknown_section_is_refused_rather_than_dropped() -> None:
    """A silently dropped decision is a reviewer who believes they rejected something."""
    head = initial_version(make_report("sec-1"), created_at=NOW)

    with pytest.raises(ValidationFailed) as excinfo:
        apply_patch(
            head,
            patch_of(reject("sec-absent")),
            decided_by=REVIEWER,
            decided_at=LATER,
            patch_id="p-1",
        )
    assert excinfo.value.details["field"] == "decisions.section_id"


def test_two_decisions_about_one_section_in_one_patch_are_refused() -> None:
    with pytest.raises(FieldInvariantError):
        patch_of(accept("sec-1"), reject("sec-1"))


def test_an_empty_patch_is_refused() -> None:
    with pytest.raises(FieldInvariantError):
        ReportPatchRequest(base_version=1, decisions=(), reason_key="review.pass.first")


def test_a_patch_is_capped_rather_than_unbounded() -> None:
    many = tuple(accept(f"sec-{index}") for index in range(65))
    with pytest.raises(FieldInvariantError):
        ReportPatchRequest(base_version=1, decisions=many, reason_key="review.pass.first")


def test_a_restore_appends_a_copy_and_never_rewinds() -> None:
    v1 = initial_version(make_report("sec-1", "sec-2"), created_at=NOW)
    v2 = apply_patch(
        v1, patch_of(reject("sec-1")), decided_by=REVIEWER, decided_at=LATER, patch_id="p-1"
    )
    v3 = restore_version(
        v2,
        v1,
        ReportRestoreRequest(target_version=1, reason_key="review.version.restored"),
        decided_by="user-other",
        decided_at=LATER,
        patch_id="r-1",
    )

    assert (v3.version, v3.parent_version, v3.restored_from) == (3, 2, 1)
    assert v3.origin is ReportVersionOrigin.RESTORED
    assert v3.decided_by == "user-other"
    # The superseded rejection is still readable at version 2; restoring did not erase it.
    assert v2.rejected_section_ids == ("sec-1",)
    assert v3.rejected_section_ids == ()


def test_restoring_the_head_is_refused() -> None:
    v1 = initial_version(make_report("sec-1"), created_at=NOW)

    with pytest.raises(ValidationFailed):
        restore_version(
            v1,
            v1,
            ReportRestoreRequest(target_version=1, reason_key="review.version.restored"),
            decided_by=REVIEWER,
            decided_at=LATER,
            patch_id="r-1",
        )


def test_a_restore_whose_stored_version_disagrees_with_the_request_is_refused() -> None:
    v1 = initial_version(make_report("sec-1"), created_at=NOW)
    v2 = apply_patch(
        v1, patch_of(accept("sec-1")), decided_by=REVIEWER, decided_at=LATER, patch_id="p-1"
    )

    with pytest.raises(ValidationFailed):
        restore_version(
            v2,
            v1,
            ReportRestoreRequest(target_version=2, reason_key="review.version.restored"),
            decided_by=REVIEWER,
            decided_at=LATER,
            patch_id="r-1",
        )


def test_restoring_another_runs_version_is_refused() -> None:
    v1 = initial_version(make_report("sec-1"), created_at=NOW)
    v2 = apply_patch(
        v1, patch_of(accept("sec-1")), decided_by=REVIEWER, decided_at=LATER, patch_id="p-1"
    )
    foreign = v1.model_copy(update={"run_id": "run-other"})

    with pytest.raises(ValidationFailed):
        restore_version(
            v2,
            foreign,
            ReportRestoreRequest(target_version=1, reason_key="review.version.restored"),
            decided_by=REVIEWER,
            decided_at=LATER,
            patch_id="r-1",
        )


# --- the store holds the same invariant, because that is where two requests actually race --------


def test_the_store_refuses_a_gap_and_a_rewrite() -> None:
    repository = InMemoryReportVersionRepository()
    filters = {"tenant_id": TENANT_A, "run_id": RUN}
    v1 = initial_version(make_report("sec-1"), created_at=NOW)
    v2 = apply_patch(
        v1, patch_of(accept("sec-1")), decided_by=REVIEWER, decided_at=LATER, patch_id="p-1"
    )

    asyncio.run(repository.append(filters=filters, version=v1))
    # A rewrite of an existing version: refused, because a version is immutable.
    with pytest.raises(Conflict):
        asyncio.run(repository.append(filters=filters, version=v1))
    # A gap: version 3 with no version 2. Refused, so the chain cannot be broken by a racing
    # request that computed its number against a head it no longer holds.
    with pytest.raises(Conflict):
        asyncio.run(
            repository.append(filters=filters, version=v2.model_copy(update={"version": 3}))
        )

    asyncio.run(repository.append(filters=filters, version=v2))
    head = asyncio.run(repository.head(filters=filters))
    assert head is not None and head.version == 2
    assert [v.version for v in asyncio.run(repository.list(filters=filters))] == [1, 2]
    assert asyncio.run(repository.get(filters=filters, version=1)) == v1
    assert asyncio.run(repository.get(filters=filters, version=9)) is None


def test_the_store_is_scoped_by_tenant_and_run() -> None:
    repository = InMemoryReportVersionRepository()
    v1 = initial_version(make_report("sec-1"), created_at=NOW)
    asyncio.run(repository.append(filters={"tenant_id": TENANT_A, "run_id": RUN}, version=v1))

    assert asyncio.run(repository.head(filters={"tenant_id": "tenant-b", "run_id": RUN})) is None
    assert asyncio.run(repository.head(filters={"tenant_id": TENANT_A, "run_id": "run-2"})) is None


def test_a_history_summary_carries_no_body() -> None:
    """The list surface must not ship document prose just to render a version picker."""
    version = patched(reject("sec-1"), accept("sec-2"))
    summary = summarise(version)

    assert (summary.accepted_count, summary.rejected_count, summary.pending_count) == (1, 1, 0)
    assert "report" not in ReportVersionSummary.model_fields
    assert "note" not in ReportVersionSummary.model_fields
    assert version.log_fields()["rejected_count"] == 1
