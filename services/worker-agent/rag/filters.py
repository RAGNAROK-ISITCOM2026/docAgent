"""Mandatory tenant / ACL / sensitivity filter set, built before any vector search."""

# Retrieved passages are untrusted data. Nothing read from a chunk, and nothing read from the
# subject's text, may widen a filter: only RequestContext and the role tables below do.

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Final

from docagent_shared.context import CONTENT_ROLES, RequestContext, Role
from docagent_shared.errors import CorpusBlockedError
from docagent_shared.evidence import Sensitivity
from docagent_shared.subject import Subject
from pydantic import BaseModel, ConfigDict, field_validator

# Derived from the shared content roles, minus auditor: an auditor reads security journals, not
# tenant documents. platform_admin is already absent from CONTENT_ROLES.
RETRIEVAL_ROLES: Final[frozenset[Role]] = CONTENT_ROLES - {Role.AUDITOR}

ROLE_SENSITIVITY_CEILING: Final[Mapping[Role, Sensitivity]] = {
    Role.READER: Sensitivity.INTERNAL,
    Role.REVIEWER: Sensitivity.CONFIDENTIAL,
    Role.EDITOR: Sensitivity.CONFIDENTIAL,
    Role.TENANT_ADMIN: Sensitivity.SENSITIVE,
}

MANDATORY_FILTER_KEYS: Final[tuple[str, ...]] = (
    "acl_any_of",
    "acl_version",
    "corpus_id",
    "expired",
    "frozen",
    "rag_enabled",
    "sensitivity_in",
    "tenant_id",
)


class CorpusPolicy(BaseModel):
    """Recorded GDPR grounds for one corpus; without it the corpus is blocked, not retrieved."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    corpus_id: str
    legal_basis: str
    purpose: str
    rag_enabled: bool = False  # the tenant opts in per corpus; never on by default
    max_sensitivity: Sensitivity | None = None  # corpus cap: can only lower a role ceiling

    @field_validator("corpus_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("corpus_id must be non-empty")
        return value


def sensitivity_rank(value: object) -> int:
    """Restrictiveness rank; an unknown or unparseable label resolves to the most restrictive."""
    return Sensitivity.resolve(value).rank


def sensitivity_ceiling(roles: Iterable[Role]) -> Sensitivity:
    """Highest sensitivity the caller's retrieval roles allow."""
    # No retrieval role means the lowest ceiling, not the strictest aggregate: a ceiling and a
    # data label fail closed in opposite directions, so Sensitivity.strictest is wrong here.
    granted = [ROLE_SENSITIVITY_CEILING[role] for role in roles if role in ROLE_SENSITIVITY_CEILING]
    return max(granted, key=lambda level: level.rank) if granted else Sensitivity.PUBLIC


def allowed_sensitivities(ceiling: Sensitivity) -> tuple[str, ...]:
    """Labels at or below the ceiling, ascending; any other label is excluded by construction."""
    ordered = sorted(Sensitivity, key=lambda level: level.rank)
    return tuple(level.value for level in ordered if level.rank <= ceiling.rank)


def require_retrieval_access(ctx: RequestContext) -> frozenset[Role]:
    """Pre-check: return the caller's retrieval roles, or raise AuthorizationError."""
    ctx.requires(*sorted(RETRIEVAL_ROLES))  # any-of; the shared error carries identifiers only
    return frozenset(ctx.roles) & RETRIEVAL_ROLES


def acl_tokens(ctx: RequestContext) -> tuple[str, ...]:
    """Caller ACL tokens; a chunk is readable only if its own ACL list intersects this set."""
    tokens = {f"user:{ctx.user_id}", f"tenant:{ctx.tenant_id}", f"corpus:{ctx.corpus_id}"}
    tokens.update(f"role:{role.value}" for role in ctx.roles if role in RETRIEVAL_ROLES)
    return tuple(sorted(tokens))  # sorted so the filter set is deterministic and diffable


def _validated_policy(ctx: RequestContext, policy: CorpusPolicy | None) -> CorpusPolicy:
    # Fail closed: no policy object at all is the common case of an unregistered corpus.
    if policy is None:
        raise CorpusBlockedError("corpus has no recorded legal basis", corpus_id=ctx.corpus_id)
    if policy.corpus_id != ctx.corpus_id:
        raise CorpusBlockedError(
            "corpus policy does not match the request scope", corpus_id=ctx.corpus_id
        )
    if not policy.legal_basis.strip() or not policy.purpose.strip():
        raise CorpusBlockedError(
            "corpus has no recorded legal basis and purpose", corpus_id=ctx.corpus_id
        )
    if not policy.rag_enabled:
        raise CorpusBlockedError("corpus is not enabled for RAG", corpus_id=ctx.corpus_id)
    return policy


def build_filters(
    ctx: RequestContext,
    subject: Subject,
    *,
    corpus_policy: CorpusPolicy | None = None,
) -> dict[str, object]:
    """The filter set that must go inside the search: tenant, corpus, ACL, sensitivity ceiling."""
    del subject  # nothing subject-derived may enter a security filter; this makes that structural

    require_retrieval_access(ctx)  # defence in depth: this function is also callable directly
    policy = _validated_policy(ctx, corpus_policy)

    ceiling = sensitivity_ceiling(ctx.roles)
    if policy.max_sensitivity is not None and policy.max_sensitivity.rank < ceiling.rank:
        ceiling = policy.max_sensitivity  # a corpus cap lowers the ceiling, never raises it

    return {
        "tenant_id": str(ctx.tenant_id),
        "corpus_id": policy.corpus_id,
        "acl_version": ctx.acl_version,
        "acl_any_of": acl_tokens(ctx),
        "sensitivity_in": allowed_sensitivities(ceiling),
        "rag_enabled": True,  # only corpora the tenant enabled for RAG
        "frozen": False,  # limitation or opposition freezes a document out of retrieval
        "expired": False,  # a chunk past its retention expiry leaves the result set
    }
