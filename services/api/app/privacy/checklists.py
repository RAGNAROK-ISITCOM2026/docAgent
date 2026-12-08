"""What each of the six data-subject rights owes, per store.

Three rights used to share one checklist and the other three got an empty one, which made
`recompute` report an art. 15 / 20 / 21 request as `completed` on the spot and put the statutory
deadline out of reach. Every kind now has its own list, derived from `retention.RETENTION_TABLE`,
and a kind with no list raises instead of completing: an empty checklist is an untracked
obligation, never a finished one.

The lists below are *obligations*, not SQL. `action` says what the store owes in the vocabulary of
`packages/contracts/openapi/api-v1.yaml` (`delete | anonymise | pseudonymise | replay-on-restore |
not-applicable`); `not-applicable` means "this store is not mutated by this right", which is the
truth for a read-side right and for a document frozen in place. It never means "skipped": the
store still has to report a timed result before the request can close.

Every one of the 17 stores in the retention table is accounted for in every list below - either as
an entry, or in the `# out:` note that says why the right does not reach it. An unexplained
absence is the bug this module exists to make impossible.
"""

from __future__ import annotations

from typing import Final

from ..errors import ValidationFailed
from .retention import ALL_STORES, rule_for
from .schemas import RightsKind, StoreAction
from .stores import NOT_PROVISIONED

# Rights that mutate or freeze data across the stores, and therefore block access while open.
# Rectification is here because the superseded value has to leave the index and the exports
# before the document may be read again.
MUTATING_KINDS: Final[frozenset[RightsKind]] = frozenset(
    {RightsKind.ERASURE, RightsKind.RECTIFICATION, RightsKind.RESTRICTION}
)

# Read-side rights: no store is mutated, so the subject's own access is never blocked by them.
READ_SIDE_KINDS: Final[frozenset[RightsKind]] = frozenset(
    {RightsKind.ACCESS, RightsKind.PORTABILITY}
)

# An open request of one of these denies reads (`AclRecord.access_blocked`) or forbids LLM, RAG
# and export (`AclRecord.frozen`). See `policy/acl.py` steps 3a and 3b.
ACCESS_BLOCKING_KINDS: Final[frozenset[RightsKind]] = frozenset(
    {RightsKind.ERASURE, RightsKind.RECTIFICATION, RightsKind.RESTRICTION, RightsKind.OBJECTION}
)

FREEZING_KINDS: Final[frozenset[RightsKind]] = frozenset(
    {RightsKind.RESTRICTION, RightsKind.OBJECTION}
)

_NA: Final = StoreAction.NOT_APPLICABLE
_DELETE: Final = StoreAction.DELETE


# --------------------------------------------------------------------------------------------
# Art. 15 - access. A copy of the personal data, plus the information about the processing.
# No store is mutated, so every action is `not-applicable`; the proof is that the store was
# searched at a point in time and reported how many records it contributed.
# --------------------------------------------------------------------------------------------
_ACCESS: Final[tuple[tuple[str, StoreAction], ...]] = (
    # in: the inventory of the subject's documents is the primary record about them.
    ("postgres.documents", _NA),
    # in: every version is separate personal data, not a duplicate of the current one.
    ("postgres.document_versions", _NA),
    # in: an upload still in quarantine is personal data the subject is owed a copy of; it is
    # not yet reachable through postgres.documents.
    ("postgres.upload_sessions", _NA),
    # in: retention.md classifies idempotency_key as personal data because the client string can
    # embed a file name, so it is searched and reported rather than assumed harmless.
    ("postgres.idempotency_keys", _NA),
    # in: art. 15(1) covers who accessed the subject's data. Exported as pseudonyms, which is
    # all the journal ever held.
    ("postgres.audit_journal", _NA),
    # in: a report quotes the subject's document, a finding is an assertion ABOUT them, and a
    # claim repeats what the document said. Art. 15 reaches inferred and derived data, not only
    # what was provided — a conclusion drawn about someone is the part they are most likely to
    # want to see.
    ("postgres.report_versions", _NA),
    ("postgres.findings", _NA),
    ("postgres.run_analyses", _NA),
    # in: the document bytes themselves - the copy the right is actually about.
    ("objects.versity_gw", _NA),
    # in: copies already rendered. The subject is owed the list and the content.
    ("objects.exports", _NA),
    ("postgres.export_artifacts", _NA),
    # in: the subject's own questions to the assistant and the replies, which may quote a
    # document about them. Held 7 days, but while held they are owed like any other copy.
    ("postgres.assistant_messages", _NA),
    # in: vectors are personal data. The subject is owed their existence and scope even where a
    # raw embedding is not a meaningful thing to hand over.
    ("qdrant.chunks", _NA),
    # out: langgraph.checkpoints - removed with its retention rule. No relation, no writer, and
    #      an erasure proof over a table that does not exist. While it was listed here, no art. 15
    #      request could ever complete, because nothing could report a timed, counted result for
    #      it. See `retention.py` for when it may return.
    # in: the account record, when the subject is a platform user rather than only a person
    # named inside a document.
    ("identity.tinyauth", _NA),
    # out: postgres.run_events - 0003_jobs_runs constrains it to an event type, a code-shaped
    #      detail_code and a payload reference. There is no subject data in it to copy.
    # out: postgres.agui_event_journal - the same reasoning: codes, an opaque run id and a
    #      progress ratio, with no content column at all, and gone in 7 days.
    # out: redis.cache - a cache of results already exported from the source of truth, with a
    #      one-hour TTL. Copying it would hand over the same data twice.
    # out: rabbitmq.queues - references only, never content (CLAUDE.md section 5).
    # out: worker.tempfs - destroyed at the end of the job, so there is nothing durable to search.
    # out: logs.technical - identifiers and codes only. Content is never logged, so a hit would
    #      be an incident to escalate, not an export to assemble.
    # out: backups.rolling - a point-in-time copy of stores already exported. Art. 15 is a right
    #      to the data, not to every generation of its backup.
    # out: provider.external - we hold no copy there. Art. 15(1)(c) is satisfied by naming the
    #      recipient in the notice, not by exporting from the provider.
)


# --------------------------------------------------------------------------------------------
# Art. 20 - portability. Narrower than access on purpose: only data the subject *provided*,
# processed on consent or contract, in a structured machine-readable form. Inferred data and
# other people's data are out of scope, and saying so is part of the answer.
# --------------------------------------------------------------------------------------------
_PORTABILITY: Final[tuple[tuple[str, StoreAction], ...]] = (
    # in: the subject's own uploads - provided data, held on the contract basis.
    ("postgres.documents", _NA),
    # in: each uploaded version was provided by the subject.
    ("postgres.document_versions", _NA),
    # in: an in-flight upload is provided data that has not reached postgres.documents yet.
    ("postgres.upload_sessions", _NA),
    # in: the uploaded bytes are the portable artefact itself, in the format they arrived in.
    ("objects.versity_gw", _NA),
    # in: the account data the subject supplied.
    ("identity.tinyauth", _NA),
    # out: postgres.audit_journal - security evidence kept on the legal-obligation basis, and
    #      observed rather than provided. Art. 20 reaches neither.
    # out: postgres.idempotency_keys - plumbing emitted by the client library, not data provided
    #      for processing, and gone in 24 hours.
    # out: postgres.run_events - platform-generated counters and codes.
    # out: postgres.agui_event_journal - platform-generated transport events; nothing in it
    #      was provided by the subject.
    # out: postgres.report_versions, postgres.findings, postgres.run_analyses - DocAgent
    #      concluded these, the subject did not provide them. Art. 20 excludes derived data for
    #      the same reason it excludes objects.exports and qdrant.chunks below. They are still
    #      fully covered by art. 15 access, which is the right that reaches an inference.
    # out: objects.exports, postgres.export_artifacts - a rendered export is DocAgent's derived
    #      output, not provided data.
    # out: postgres.assistant_messages - a 7-day chat convenience; the user's words in it are
    #      provided, but portability targets data held for the service's purpose, and the
    #      replies are generated. Fully covered by art. 15 access while held.
    # out: qdrant.chunks - embeddings are inferred by the platform, and a vector is not an
    #      interoperable format. Art. 20 excludes derived data.
    # out: redis.cache - derived copy with a one-hour TTL.
    # out: rabbitmq.queues - references only.
    # out: langgraph.checkpoints - removed entirely; see `retention.py`.
    # out: worker.tempfs - ephemeral, destroyed at the end of the job.
    # out: logs.technical - observed identifiers, never provided content.
    # out: backups.rolling - a copy of the stores above; it adds nothing the subject provided.
    # out: provider.external - we hold nothing there to port.
)


# --------------------------------------------------------------------------------------------
# Art. 21 - objection. Processing stops and the document is frozen: no LLM, no RAG, no export.
# The source of truth is NOT deleted - that would be erasure, which the subject did not ask for
# - so it carries `not-applicable` and the freeze is enforced by `AclRecord.frozen`. A derived or
# queued copy is different: leaving it in place *is* continued processing, so it is deleted.
# --------------------------------------------------------------------------------------------
_OBJECTION: Final[tuple[tuple[str, StoreAction], ...]] = (
    # in, frozen in place: deleting the document would exceed the request.
    ("postgres.documents", _NA),
    ("postgres.document_versions", _NA),
    # in, frozen in place: the bytes stay; every read path is blocked by the ACL flag.
    ("objects.versity_gw", _NA),
    # in, untouched: the journal has to record that the objection was honoured, so it is listed
    # and declared rather than quietly left out.
    ("postgres.audit_journal", _NA),
    # in, delete: a vector left in the index keeps answering questions about the subject.
    ("qdrant.chunks", _DELETE),
    # in, delete: a cached result keeps being served. TTL expiry is not a stop.
    ("redis.cache", _DELETE),
    # in, delete: a queued job would resume processing the moment a worker picks it up.
    ("rabbitmq.queues", _DELETE),
    # out: langgraph.checkpoints - removed with its retention rule. It declared `_DELETE` for a
    #      store no migration creates and nothing writes, so the step could never be discharged
    #      and every art. 21 request stayed open for ever. Note for anyone tempted to re-add it as
    #      `_NA` instead: on a mutating right `store_proven` returns True for `not-applicable` on
    #      `state=done` alone, with no timestamp and no count, so `_NA` is the one value that
    #      would let a phantom store report itself handled.
    #      `_assert_unprovisioned_stays_unprovable` below refuses that edit at import.
    # in, delete: scratch files feed a resumed run.
    ("worker.tempfs", _DELETE),
    # in, delete: "no export" has to cover the files already rendered and their links.
    ("objects.exports", _DELETE),
    ("postgres.export_artifacts", _DELETE),
    # in, delete: DocAgent's conclusions about the subject, and the same reasoning as
    # objects.exports rather than as postgres.documents. The document is the subject's and is
    # frozen in place; a report, a finding and a claim are what the processing PRODUCED, so
    # leaving them is leaving the output of the processing being objected to. A standing
    # finding also keeps asserting something about the person every time a surface renders it.
    ("postgres.report_versions", _DELETE),
    ("postgres.findings", _DELETE),
    ("postgres.run_analyses", _DELETE),
    # in, delete: an assistant reply about the frozen document is output of the processing
    # objected to, and a stored conversation keeps quoting it.
    ("postgres.assistant_messages", _DELETE),
    # out: postgres.upload_sessions - an incomplete upload is not being processed; it either
    #      completes into postgres.documents, which is covered above, or is purged at 7 days.
    # out: postgres.idempotency_keys - a key starts no processing by itself and expires in 24 h.
    # out: postgres.run_events - evidence of past runs, not a path that can resume one.
    # out: postgres.agui_event_journal - a replay journal of events already delivered; it
    #      starts no processing, and the freeze stops the run that would append to it.
    # out: logs.technical - identifiers only; stopping processing does not require touching it.
    # out: backups.rolling - a restore replays the restriction and erasure register before the
    #      data is reachable again, so a frozen document cannot come back unfrozen.
    # out: provider.external - processing stops there by not calling it again; we hold no copy.
)


def _every_store(
    entries: tuple[tuple[str, StoreAction], ...],
) -> tuple[tuple[str, StoreAction], ...]:
    """Fail closed on a typo: a checklist may only name stores the retention table knows."""
    for store, _ in entries:
        rule_for(store)  # raises `validation_failed` for an unregistered store
    return entries


# The three mutating kinds keep the full table with the action the retention register declares:
# an erasure that skipped a store could not be proven, and the suite asserts that coverage.
_FULL_TABLE: Final[tuple[tuple[str, StoreAction], ...]] = tuple(
    (store, rule_for(store).erasure_action) for store in ALL_STORES
)

CHECKLISTS: Final[dict[RightsKind, tuple[tuple[str, StoreAction], ...]]] = {
    RightsKind.ERASURE: _FULL_TABLE,
    RightsKind.RECTIFICATION: _FULL_TABLE,
    RightsKind.RESTRICTION: _FULL_TABLE,
    RightsKind.ACCESS: _every_store(_ACCESS),
    RightsKind.PORTABILITY: _every_store(_PORTABILITY),
    RightsKind.OBJECTION: _every_store(_OBJECTION),
}


def _assert_unprovisioned_stays_unprovable() -> None:
    """A store that does not exist may never carry an action that proves itself.

    `rights.store_proven` short-circuits to True for `NOT_APPLICABLE` on a **mutating** right, on
    `state=done` alone - no timestamp, no residual count. That is correct for a document frozen in
    place, and catastrophic for a store nobody has built: it would report the step handled without
    anything having been done. So for every store in `stores.NOT_PROVISIONED`, `not-applicable` is
    refused on the four mutating rights.

    Checked at import, because the edit this prevents looks like a tidy-up.
    """
    for kind, entries in CHECKLISTS.items():
        if kind in READ_SIDE_KINDS:
            # Read-side proof ignores the action and still requires a timed, counted result.
            continue
        for store, action in entries:
            if store in NOT_PROVISIONED and action is StoreAction.NOT_APPLICABLE:
                raise ValidationFailed(
                    "an unprovisioned store may not be not-applicable on a mutating right",
                    store=store,
                    kind=kind.value,
                )


_assert_unprovisioned_stays_unprovable()


def checklist_for(kind: RightsKind) -> tuple[tuple[str, StoreAction], ...]:
    """The stores this kind owes a result for. An unlisted kind raises rather than completing."""
    entries = CHECKLISTS.get(kind)
    if not entries:
        # A seventh right added without a checklist must not report itself fulfilled.
        raise ValidationFailed(
            "rights kind has no store checklist", kind=getattr(kind, "value", str(kind))
        )
    return entries


__all__ = [
    "ACCESS_BLOCKING_KINDS",
    "CHECKLISTS",
    "FREEZING_KINDS",
    "MUTATING_KINDS",
    "READ_SIDE_KINDS",
    "checklist_for",
]
