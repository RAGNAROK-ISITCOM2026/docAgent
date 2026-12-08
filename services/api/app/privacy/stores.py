"""The canonical store registry: one store, three names, one place.

DocAgent names its stores in three vocabularies, and until this module they disagreed:

1. **The policy id** — `postgres.documents`, the unit `retention.py` assigns a duration and an
   erasure action to, and the unit a rights checklist reports a proof for. Fine-grained *by
   necessity*: `postgres.documents` keeps 30 days and is deleted, `postgres.audit_journal` keeps
   12 months and is pseudonymised. Collapsing them would destroy the distinction the whole
   retention table exists to make.
2. **The store family** — `PostgreSQL`, the `Store` column of `db/schema/retention.md` and
   `db/schema/erasure.md`. Coarse *by necessity*: it names the infrastructure component, which is
   what decides the credential, the tool and the shape of the verification query.
3. **The runtime id** — `postgres-audit`, the ids `scripts/erasure-e2e-test.sh` enumerates and
   proves against a live stack. Coarse, but split differently again: it separates
   `objects-documents` from `objects-quarantine` because the gate checks two key prefixes, and it
   carries `exported-copies` for the art. 19 obligation, which is not a store we hold at all.

None of the three is wrong and none of them reduces to another, so the fix is not to pick one: it
is to make the mapping **explicit, total and tested**. A store missing from any vocabulary is a
store whose erasure nobody can prove, which is exactly the failure this registry makes loud.

The registry is validated against `RETENTION_TABLE` at import. Drift raises immediately rather
than at the moment someone needs a proof.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from ..errors import ValidationFailed
from .retention import ALL_STORES


@dataclass(frozen=True, slots=True)
class StoreIdentity:
    """One store under all three names, plus why it is its own policy unit."""

    policy_id: str
    family: str
    runtime_ids: tuple[str, ...]
    why: str


# Canonical family labels. The `Store` column in the two registers carries markdown noise and
# parenthetical notes ("Qdrant *(optional, P2)*", "Object storage (VersityGW)"), so comparisons go
# through `normalise_family` rather than matching prose.
FAMILY_POSTGRES: Final = "PostgreSQL"
FAMILY_OBJECTS: Final = "Object storage"
FAMILY_QDRANT: Final = "Qdrant"
FAMILY_REDIS: Final = "Redis"
FAMILY_RABBITMQ: Final = "RabbitMQ"
FAMILY_WORKER_TEMP: Final = "Worker temp"
FAMILY_LOGS: Final = "Logs / traces"
FAMILY_IDENTITY: Final = "Tinyauth"
FAMILY_BACKUPS: Final = "Backups"
FAMILY_PROVIDER: Final = "Provider"


STORE_REGISTRY: Final[tuple[StoreIdentity, ...]] = (
    StoreIdentity(
        "postgres.documents",
        FAMILY_POSTGRES,
        ("postgres",),
        "the document inventory; 30 days, row delete",
    ),
    StoreIdentity(
        "postgres.document_versions",
        FAMILY_POSTGRES,
        ("postgres",),
        "versions cascade from the document but are separate personal data",
    ),
    StoreIdentity(
        "postgres.report_versions",
        FAMILY_POSTGRES,
        ("postgres",),
        "a report's sections are generated FROM a document and quote it, so a report is "
        "personal data in its own right; immutable by design, so erasure deletes the row "
        "rather than editing it",
    ),
    StoreIdentity(
        "postgres.findings",
        FAMILY_POSTGRES,
        ("postgres",),
        "`summary` and `resolution_note` are document-derived or reviewer-written prose, and "
        "`evidence` names the exact page and block - a finding is an assertion ABOUT someone, "
        "erased with the document it contests",
    ),
    StoreIdentity(
        "postgres.run_analyses",
        FAMILY_POSTGRES,
        ("postgres",),
        "a claim quotes what the document said; its own unit rather than part of the run, "
        "because a run's measurements are retained and its claims are not",
    ),
    StoreIdentity(
        "postgres.export_artifacts",
        FAMILY_POSTGRES,
        ("postgres",),
        "a rendered export quotes the report it was built from and records who requested it; "
        "the bytes live in the row (0022) because no object eraser exists to prove them gone",
    ),
    StoreIdentity(
        "postgres.assistant_messages",
        FAMILY_POSTGRES,
        ("postgres",),
        "assistant chat turns (0024): the user's words and a generated reply that may quote a "
        "document; 7 days, erased by document and by subject",
    ),
    StoreIdentity(
        "postgres.upload_sessions",
        FAMILY_POSTGRES,
        ("postgres", "objects-quarantine"),
        "a shorter 7-day life than the document, and its bytes sit under the quarantine prefix, "
        "which the e2e gate proves separately from the document prefix",
    ),
    StoreIdentity(
        "postgres.run_events",
        FAMILY_POSTGRES,
        ("postgres",),
        "worker progress journal: 90 days, append-only, codes not content",
    ),
    StoreIdentity(
        "postgres.agui_event_journal",
        FAMILY_POSTGRES,
        ("postgres",),
        "AG-UI resume journal: 7 days, a different duration and producer from run_events",
    ),
    StoreIdentity(
        "postgres.idempotency_keys",
        FAMILY_POSTGRES,
        ("postgres",),
        "24-hour life; client text that can embed a file name",
    ),
    StoreIdentity(
        "postgres.audit_journal",
        FAMILY_POSTGRES,
        ("postgres-audit",),
        "12 months and PSEUDONYMISE, not delete: a security journal is retained under the "
        "legal-obligation basis, so it can never share a policy unit with the document tables",
    ),
    StoreIdentity(
        "objects.versity_gw",
        FAMILY_OBJECTS,
        ("objects-documents", "objects-quarantine"),
        "document bytes, rendered pages and Document IR payloads, every object version",
    ),
    StoreIdentity(
        "objects.exports",
        FAMILY_OBJECTS,
        ("objects-exports", "exported-copies"),
        "exports have their own 7-day life and their own art. 19 obligation: a copy already "
        "delivered is not ours to delete, so its recipients are informed instead",
    ),
    StoreIdentity(
        "qdrant.chunks",
        FAMILY_QDRANT,
        ("qdrant",),
        "vectors are personal data: real point deletion, with a control search as the proof",
    ),
    StoreIdentity(
        "redis.cache",
        FAMILY_REDIS,
        ("redis",),
        "cache only, TTL mandatory; TTL expiry alone is not erasure",
    ),
    StoreIdentity(
        "rabbitmq.queues",
        FAMILY_RABBITMQ,
        ("rabbitmq",),
        "references only; a queued job would otherwise resume processing",
    ),
    # `langgraph.checkpoints` / family `LangGraph` / runtime id `checkpoints` was here and is
    # removed with its retention rule. See the note in `retention.py`: no relation, no writer, and
    # an erasure proof over a table that does not exist. Removing it drops the counts from
    # 18 policy ids / 11 families / 15 runtime ids to 17 / 10 / 14.
    StoreIdentity(
        "worker.tempfs",
        FAMILY_WORKER_TEMP,
        ("worker-temp",),
        "scratch files destroyed at end of job; owned by the worker, not the API",
    ),
    StoreIdentity(
        "logs.technical",
        FAMILY_LOGS,
        ("logs-traces",),
        "identifiers and codes only: a content hit here is an incident, not a cleanup task",
    ),
    StoreIdentity(
        "identity.tinyauth",
        FAMILY_IDENTITY,
        ("identity",),
        "account rows and sessions, outside PostgreSQL and under a different credential",
    ),
    StoreIdentity(
        "backups.rolling",
        FAMILY_BACKUPS,
        ("backups",),
        "immutable snapshots: REPLAY_ON_RESTORE, the only store whose proof is a register entry",
    ),
    StoreIdentity(
        "provider.external",
        FAMILY_PROVIDER,
        ("provider",),
        "a third party's copy: deletion depends on the provider's API and the activated mode",
    ),
)

# Policy ids that are declared here but whose store **does not exist yet**.
#
# **Empty, and that is the correct state.** It is not dead code: it is the mechanism that makes a
# declared-but-absent store report `store_not_provisioned` instead of reporting itself erased, and
# it is paired with `checklists._assert_unprovisioned_stays_unprovable()`, which refuses at import
# to let such a store be marked `not-applicable` on a mutating right - the one action that would
# prove itself on `state=done` alone, with no timestamp and no residual count.
#
# `langgraph.checkpoints` was the only entry and has been removed outright instead, because
# "declared but unprovable" is a transitional state, not a destination: while it sat on the
# checklists no subject request of any kind could reach `completed`, which made the arts. 15 and
# 16 one-month deadlines unmeetable by construction. A false completion and a permanent
# incompletion are both failures; the row had to go, not be relabelled.
#
# Add an id here only as a deliberate, temporary statement that a store is declared and cannot be
# proven - never as a way to make a sweep look finished. The permanent fix is always to build the
# store with a runnable proof, or to delete its rows.
NOT_PROVISIONED: Final[frozenset[str]] = frozenset()


ALL_FAMILIES: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(entry.family for entry in STORE_REGISTRY)
)

ALL_RUNTIME_IDS: Final[tuple[str, ...]] = tuple(
    dict.fromkeys(runtime for entry in STORE_REGISTRY for runtime in entry.runtime_ids)
)

_BY_POLICY_ID: Final[dict[str, StoreIdentity]] = {
    entry.policy_id: entry for entry in STORE_REGISTRY
}


def normalise_family(label: str) -> str:
    """Lowercase, keep only `a-z`.

    This is **byte-for-byte the normalisation `scripts/erasure-e2e-test.sh` applies**
    (`tr 'A-Z' 'a-z' | tr -cd 'a-z'`), deliberately. A family label here that normalises to
    something that gate cannot classify turns the release gate red, so the comparison has to use
    the gate's own rule rather than a tidier one of our own.
    """
    return re.sub(r"[^a-z]", "", label.lower())


_BY_FAMILY_KEY: Final[dict[str, str]] = {
    normalise_family(family): family for family in ALL_FAMILIES
}


def identity_of(policy_id: str) -> StoreIdentity:
    entry = _BY_POLICY_ID.get(policy_id)
    if entry is None:
        # Fail closed: a store with no canonical identity cannot have its erasure proven.
        raise ValidationFailed("store is not in the canonical registry", store=policy_id)
    return entry


def is_provisioned(policy_id: str) -> bool:
    """False for a store that is declared but does not exist. Raises for an unknown id."""
    identity_of(policy_id)  # fails closed for a store outside the canonical registry
    return policy_id not in NOT_PROVISIONED


def family_of(policy_id: str) -> str:
    return identity_of(policy_id).family


def runtime_ids_of(policy_id: str) -> tuple[str, ...]:
    return identity_of(policy_id).runtime_ids


def policy_ids_for_family(family: str) -> tuple[str, ...]:
    key = normalise_family(family)
    return tuple(
        entry.policy_id for entry in STORE_REGISTRY if normalise_family(entry.family) == key
    )


def policy_ids_for_runtime(runtime_id: str) -> tuple[str, ...]:
    return tuple(entry.policy_id for entry in STORE_REGISTRY if runtime_id in entry.runtime_ids)


def resolve_family(label: str) -> str | None:
    """The canonical family a register cell names, or None if it names none of them."""
    return _BY_FAMILY_KEY.get(normalise_family(label))


# Runtime-id -> policy ids. Derived, never hand-written: a hand-written copy is the thing that
# drifted. `erasure_queue.QUEUE_STORE_ALIAS` is this mapping.
RUNTIME_TO_POLICY_IDS: Final[dict[str, tuple[str, ...]]] = {
    runtime: policy_ids_for_runtime(runtime) for runtime in ALL_RUNTIME_IDS
}


def _validate_registry() -> None:
    """Checked at import, because a registry that disagrees with the retention table is worse
    than no registry: it would hand out a confident answer for a store with no duration."""
    registered = {entry.policy_id for entry in STORE_REGISTRY}
    retained = set(ALL_STORES)
    missing = retained - registered
    extra = registered - retained
    if missing or extra:
        raise ValidationFailed(
            "the store registry and the retention table disagree",
            store=",".join(sorted(missing | extra))[:128],
            dropped_count=len(missing | extra),
        )
    if len(registered) != len(STORE_REGISTRY):
        raise ValidationFailed("a policy id appears twice in the store registry")


_validate_registry()


__all__ = [
    "ALL_FAMILIES",
    "ALL_RUNTIME_IDS",
    "NOT_PROVISIONED",
    "RUNTIME_TO_POLICY_IDS",
    "STORE_REGISTRY",
    "StoreIdentity",
    "family_of",
    "identity_of",
    "is_provisioned",
    "normalise_family",
    "policy_ids_for_family",
    "policy_ids_for_runtime",
    "resolve_family",
    "runtime_ids_of",
]
