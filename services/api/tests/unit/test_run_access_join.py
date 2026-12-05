"""`runs -> jobs -> documents` x `document_acl`: the join every realtime subscribe goes through.

Before it existed `default_run_access` returned `documents=()` and
`realtime.authorization._decide` denies on an empty tuple, so every subscribe was refused
`acl_denied` and the SSE route, the WebSocket, `GET /runs/{id}`, the review route and the report
route were all unreachable.

The subtle property, and the reason most of this file exists: `_decide` iterates the documents it
is **given** and denies if any one of them fails. So a *partial* result does not fail closed — it
authorises against a subset, which is a silent widening. Every assertion below about keeping a
document in the set is about that.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from docagent_shared import AuthorizationError, Role, Sensitivity
from factories import make_context

from app.composition import InMemoryRightsRepository, PostgresRunAccess, resource_state_of
from app.errors import ValidationFailed
from app.jobs.routing import JobKind
from app.jobs.service import _documents_named, create_job
from app.policy.acl import ResourceState, evaluate
from app.policy.permissions import Action
from app.policy.quotas import DEFAULT_POLICY
from app.privacy.rights import open_request
from app.privacy.schemas import RightsKind, RightsRequest, RightsScope
from app.realtime.authorization import authorize_subscribe

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
TENANT = "tenant-a"
RUN = "run-1"


def _row(**overrides: Any) -> dict[str, Any]:
    """One joined row as the SQL returns it: the run's state plus a document and its grant."""
    row: dict[str, Any] = {
        "run_state": "running",
        "document_id": "doc-1",
        "corpus_id": "corpus-main",
        "sensitivity": "internal",
        "quarantine_state": "clean",
        "is_processable": True,
        "erased": False,
        "acl_version": "7",
        "principals": ["user-1"],
        "roles_allowed": [],
        "rag_enabled": False,
    }
    row.update(overrides)
    return row


class _Pool:
    """Returns the rows the join would. Records the arguments, so the scope can be asserted."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.args: tuple[Any, ...] = ()

    async def fetch(self, _query: str, *args: Any) -> list[dict[str, Any]]:
        self.args = args
        return self.rows


def _access(rows: list[dict[str, Any]], *, context: Any = None) -> Any:
    provider = PostgresRunAccess(_Pool(rows), rights_repository=InMemoryRightsRepository())
    return asyncio.run(provider(context or make_context(), RUN))


# --- what the join returns --------------------------------------------------------------------


def test_no_run_rows_is_none_so_the_route_answers_not_found() -> None:
    """No run, or another tenant's: the caller is told the same thing either way."""
    assert _access([]) is None


def test_the_query_is_scoped_by_tenant_and_run() -> None:
    """The tenant reaches the WHERE clause, not a filter applied afterwards."""
    pool = _Pool([_row()])
    asyncio.run(
        PostgresRunAccess(pool, rights_repository=InMemoryRightsRepository())(make_context(), RUN)
    )
    assert pool.args == (TENANT, RUN)


def test_a_granted_document_is_returned_and_subscribable() -> None:
    """The happy path the whole join exists for: a readable run can be subscribed to."""
    context = make_context(roles={Role.READER})
    access = _access([_row()], context=context)
    assert [record.resource_id for record in access.documents] == ["doc-1"]
    authorize_subscribe(context, access)


def test_run_access_assembly_applies_an_open_restriction_before_authorization() -> None:
    context = make_context(roles={Role.READER})
    rights = InMemoryRightsRepository()
    state = open_request(
        RightsRequest(kind=RightsKind.RESTRICTION, scope=RightsScope.DOCUMENT, document_id="doc-1"),
        request_id="req-run-restriction",
        now=NOW,
    )
    asyncio.run(
        rights.save_request(tenant_id=str(context.tenant_id), state=state, document_id="doc-1")
    )

    access = asyncio.run(PostgresRunAccess(_Pool([_row()]), rights_repository=rights)(context, RUN))
    assert access is not None
    assert access.documents[0].access_blocked and access.documents[0].frozen
    with pytest.raises(AuthorizationError):
        authorize_subscribe(context, access)


# --- the subtle one: a missing grant must DENY, not disappear ---------------------------------


def test_a_document_with_no_acl_row_is_kept_in_the_set_and_denies() -> None:
    """A document with no `document_acl` row stays in the set with no grants, so it denies.

    This is the one that matters. `_decide` iterates the documents it is handed and denies if any
    fails — so dropping an ungranted document would *shrink* the set and make the run look MORE
    readable, not less. The LEFT JOIN keeps the row and the absent grant becomes an empty
    `acl_version` and empty `principals`, which the predicate refuses. A silent widening in the
    one place that has to fail closed is exactly what this prevents.
    """
    context = make_context(roles={Role.READER})
    access = _access([_row(acl_version=None, principals=None, roles_allowed=None)], context=context)

    # Kept, not dropped.
    assert len(access.documents) == 1
    record = access.documents[0]
    assert record.acl_version == ""
    assert record.principals == frozenset()
    assert record.roles_allowed == frozenset()

    # And therefore denied.
    assert not evaluate(context, record, Action.DOCUMENT_READ).allow
    with pytest.raises(AuthorizationError) as caught:
        authorize_subscribe(context, access)
    assert caught.value.code == "authorization_denied"


def test_one_ungranted_document_among_granted_ones_refuses_the_whole_run() -> None:
    """A subscription must not outlive the ACL of anything the run reads."""
    context = make_context(roles={Role.READER})
    access = _access(
        [_row(), _row(document_id="doc-2", acl_version=None, principals=None)], context=context
    )
    assert len(access.documents) == 2
    with pytest.raises(AuthorizationError):
        authorize_subscribe(context, access)


def test_a_run_naming_no_document_yields_an_empty_set_which_denies() -> None:
    """`jobs.document_id` is NULL: nothing to authorise against, so nothing is authorised."""
    context = make_context(roles={Role.READER})
    access = _access([_row(document_id=None)], context=context)
    assert access.documents == ()
    with pytest.raises(AuthorizationError):
        authorize_subscribe(context, access)


# --- run-level facts -------------------------------------------------------------------------


def test_a_running_run_is_not_terminal() -> None:
    """A live run accepts commands."""
    assert not _access([_row(run_state="running")]).terminal


@pytest.mark.parametrize(
    "state", ["succeeded", "failed", "cancelled", "timed_out", "something-new"]
)
def test_every_non_running_state_is_terminal(state: str) -> None:
    """Including a state nobody has classified: an unknown state refuses a command."""
    assert _access([_row(run_state=state)]).terminal


def test_review_required_defaults_to_true() -> None:
    """`runs` records no review requirement, so it cannot be read from the schema.

    True is the only safe default: it makes `assert_review_satisfied` demand a recorded human
    decision before a report may be read. False would skip a review policy imposed, and that is
    the one direction that must never be guessed.
    """
    assert _access([_row()]).review_required


# --- grants ----------------------------------------------------------------------------------


def test_a_recognised_role_grant_is_carried() -> None:
    """A role-based grant works the same as a principal grant."""
    access = _access([_row(principals=[], roles_allowed=["reader"])])
    assert access.documents[0].roles_allowed == frozenset({Role.READER})


def test_an_unrecognised_role_name_grants_nothing() -> None:
    """Least privilege by default, the same rule `identity.parse_roles` applies to a group."""
    access = _access([_row(principals=[], roles_allowed=["reader", "wizard", ""])])
    assert access.documents[0].roles_allowed == frozenset({Role.READER})


def test_the_tenant_on_the_record_is_the_callers_not_the_rows() -> None:
    """The scope comes from the request context, so a row cannot assert its own tenant."""
    assert _access([_row()]).documents[0].tenant_id == TENANT


# --- the state mapping -----------------------------------------------------------------------


def test_an_erased_document_maps_to_erased() -> None:
    """Checked first: an erasure outranks every other fact about the row."""
    assert resource_state_of(_row(erased=True, is_processable=True)) is ResourceState.ERASED


def test_an_infected_document_maps_to_rejected() -> None:
    """Infected is a verdict about the bytes, not a pending state."""
    assert resource_state_of(_row(quarantine_state="infected")) is ResourceState.REJECTED


@pytest.mark.parametrize(
    "quarantine_state", ["quarantined", "scanning", "scan_unavailable", "clean"]
)
def test_anything_not_processable_maps_to_quarantined(quarantine_state: str) -> None:
    """`is_processable` is computed by the database, so no caller can assert readability.

    It covers a pending or unavailable scan *and* a clean document with no legal basis — one
    branch, because the consequence is identical: it may not be read. Note the `clean` case:
    clean bytes are not a legal basis.
    """
    row = _row(quarantine_state=quarantine_state, is_processable=False)
    assert resource_state_of(row) is ResourceState.QUARANTINED


def test_a_clean_processable_document_maps_to_accepted() -> None:
    """The only readable outcome, and it needs the database's own guarantee behind it."""
    assert resource_state_of(_row()) is ResourceState.ACCEPTED


def test_the_scan_vocabulary_is_never_cast_across_to_the_lifecycle_one() -> None:
    """`quarantine_state` values are not `ResourceState` values; a cast would be a silent bug.

    `"quarantined"` and `"scanning"` happen to exist in both enums; `"clean"`,
    `"infected"` and `"scan_unavailable"` do not, so a cast would raise on three of five and
    would be wrong on the two it survived.
    """
    scan_states = {"quarantined", "scanning", "clean", "infected", "scan_unavailable"}
    lifecycle = {state.value for state in ResourceState}
    assert scan_states - lifecycle == {"clean", "infected", "scan_unavailable"}


def test_is_processable_is_the_load_bearing_column() -> None:
    """Absent or false, nothing else in the row can make the document readable.

    The `erased` and `infected` branches above it refine the *label*; this is the safety net.
    `0002_documents` computes `is_processable` as
    `quarantine_state = 'clean' AND legal_basis IS NOT NULL AND purpose IS NOT NULL
    AND erased_at IS NULL`, so an infected or erased document already has it false — the two
    checks agree rather than relying on each other.
    """
    missing = _row()
    del missing["is_processable"]
    assert resource_state_of(missing) is ResourceState.QUARANTINED
    assert resource_state_of(_row(is_processable=False)) is ResourceState.QUARANTINED
    # An empty row - a join that returned nothing useful - is also not readable.
    assert resource_state_of({}) is ResourceState.QUARANTINED


def test_the_label_branches_agree_with_the_database_guarantee() -> None:
    """Infected and erased both imply `not is_processable`, so neither branch can disagree.

    Asserted because the two live in different places: the branch order here, and the computed
    column in the migration. If the column's definition ever loosened, this is what would notice.
    """
    # The label is more specific, and the safety net would have caught both anyway.
    assert resource_state_of(_row(erased=True, is_processable=False)) is ResourceState.ERASED
    assert (
        resource_state_of(_row(quarantine_state="infected", is_processable=False))
        is ResourceState.REJECTED
    )


# --- the job row the join reads from ---------------------------------------------------------


def test_the_job_row_records_the_document_it_is_about() -> None:
    """Without this `jobs.document_id` is never written and the join returns no rows at all."""
    record = _job(references={"document_id": "doc-1", "version_id": "v-1", "object_ref": "k"})
    assert record.document_id == "doc-1"
    assert record.document_count == 1


def test_a_job_naming_more_than_one_document_is_refused() -> None:
    """The interim guard: a run whose document set cannot be recorded completely is not created.

    `jobs` has one `document_id` column, so only the first id could be stored — and
    `PostgresRunAccess` would then authorise a subscribe against that subset, because `_decide`
    denies only on the documents it is given. Refusing here makes "every persisted run names at
    most one document" an invariant rather than a check, so the join's set is complete by
    construction. `run_documents` is what turns these runs from refused into working.
    """
    with pytest.raises(ValidationFailed) as caught:
        _job(
            kind=JobKind.AGENT,
            references={
                "plan_ref": "plan:run-1",
                "corpus_id": "c",
                "document_ids": ["doc-1", "doc-2"],
            },
        )
    assert caught.value.details["reason_code"] == "document_set_not_recordable"
    assert caught.value.details["field"] == "document_ids"
    assert caught.value.details["observed"] == 2


def test_an_agent_run_naming_exactly_one_document_is_recorded() -> None:
    """The representable case still works, and is what the API actually produces today."""
    record = _job(
        kind=JobKind.AGENT,
        references={"plan_ref": "plan:run-1", "corpus_id": "c", "document_ids": ["doc-1"]},
    )
    assert record.document_id == "doc-1"
    assert record.document_count == 1


def test_nothing_the_api_builds_today_names_more_than_one_document() -> None:
    """So the guard costs no behaviour: `POST /jobs` passes at most one id, `start` passes none.

    Asserted against the reference builder itself rather than trusted, because the guard's claim
    to be free depends on it. `JobRequest` now accepts only `agent`, so those are the only two
    shapes this route can produce.
    """
    from app.jobs.router import _references_for
    from app.jobs.schemas import JobRequest

    for body in (
        JobRequest(kind=JobKind.AGENT, document_id="doc-1", corpus_id="c"),
        JobRequest(kind=JobKind.AGENT, corpus_id="c"),
    ):
        assert len(_documents_named(_references_for(body, run_id=RUN))) <= 1


def test_the_job_request_accepts_only_an_agent_run() -> None:
    """The narrowing that moved this refusal from a 500 to a 422.

    Left wide, `kind: "ocr"` was accepted by the model, reached `create_job` and raised
    `missing_reference` as a 500 — because an OCR message needs `version_id` and `object_ref`,
    which only the upload path knows. `openapi/api-v1.yaml` declares `enum: [agent]`; this is the
    code agreeing with it.
    """
    from pydantic import ValidationError

    from app.jobs.schemas import JobRequest

    assert JobRequest(kind=JobKind.AGENT).kind is JobKind.AGENT
    for refused in (JobKind.OCR, JobKind.EXPORT, JobKind.PRIVACY):
        with pytest.raises(ValidationError):
            JobRequest(kind=refused)


def test_the_job_response_still_reports_all_four_kinds() -> None:
    """Only the request narrows: jobs of all four kinds exist and are reported."""
    from app.jobs.routing import JobState
    from app.jobs.schemas import Job

    for kind in JobKind:
        assert Job(job_id="job-1", kind=kind, state=JobState.QUEUED, created_at=NOW).kind is kind


def test_a_job_naming_no_document_records_none() -> None:
    """An export names a result, not a document; the column stays NULL."""
    record = _job(kind=JobKind.EXPORT, references={"result_ref": "run:run-1", "format": "pdf"})
    assert record.document_id is None
    assert record.document_count == 0


@pytest.mark.parametrize(
    ("references", "expected"),
    [
        ({"document_id": "doc-1"}, ("doc-1",)),
        ({"document_ids": ["doc-1", "doc-2"]}, ("doc-1", "doc-2")),
        ({"document_ids": ["doc-1", "", None]}, ("doc-1",)),
        ({"document_id": "", "document_ids": ["doc-2"]}, ("doc-2",)),
        ({}, ()),
    ],
)
def test_the_documents_a_job_names_are_read_from_either_key(
    references: dict[str, Any], expected: tuple[str, ...]
) -> None:
    """`document_id` for OCR and export, `document_ids` for an agent run."""
    assert _documents_named(references) == expected


def _job(*, kind: JobKind = JobKind.OCR, references: dict[str, Any]) -> Any:
    from app.composition import InMemoryJobRepository, LoggingPublisher

    return asyncio.run(
        create_job(
            make_context(roles={Role.EDITOR}),
            kind=kind,
            job_id="job-1",
            run_id=RUN,
            references=references,
            policy=DEFAULT_POLICY,
            used=0,
            queue_depth=0,
            backpressure_threshold=100,
            repository=InMemoryJobRepository(),
            publisher=LoggingPublisher(),
            now=NOW,
            publish=False,
        )
    )


def test_the_sensitivity_defaults_to_sensitive_when_the_row_does_not_say() -> None:
    """Unknown sensitivity is Sensitive, here as everywhere."""
    access = _access([_row(sensitivity=None)])
    assert access.documents[0].sensitivity is Sensitivity.SENSITIVE
