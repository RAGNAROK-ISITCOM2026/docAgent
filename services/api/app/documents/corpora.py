"""`/api/v1/admin/corpora` — the configuration path that lets a tenant upload anything at all.

Every upload is gated on a legal basis, the register of bases is keyed by *document type*, and
the upload route resolves that type from the corpus server-side (`privacy.legal_basis`). With no
mapping configured, `resolve_document_type` raises `corpus_blocked` — correct fail-closed
behaviour, and the reason no document could be accepted until this surface existed. The gate is
unchanged here: this adds the way to *configure* it, not a way around it.

Two reasons it sits behind `tenant_admin` rather than `editor`:

* **The document type selects which legal basis governs a corpus.** That is a GDPR control, so
  its input must not come from the party it constrains — the same reason the upload route reads
  the type from the corpus instead of accepting a form field.
* **Re-mapping is allowed and loud.** A corpus can be re-pointed at a different document type,
  because an operator who classified one wrongly must be able to correct it, and B's repository
  logs that as a security event. Silent re-mapping would let a corpus quietly acquire a different
  legal basis.

Deactivating keeps the row. "Never configured" and "configured, then stopped" are different facts
about a tenant, and only the second has an audit trail worth keeping.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, ConfigDict, StringConstraints

from ..core.deps import ContextDep, get_corpus_document_types
from ..core.logging import StructuredLogger
from ..errors import NotFound
from ..policy import Action, Role, require_permission, require_roles

router = APIRouter(prefix="/admin/corpora", tags=["admin"])
_log = StructuredLogger()

# Mirrors `corpus_document_types_type_is_code` in `0008_acl_and_corpus` and B's
# `DOCUMENT_TYPE_SHAPE`. A code from the tenant's own vocabulary — never a string lifted out of a
# document, which is what keeps a filename or a sentence out of this column.
DocumentType = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")]
CorpusId = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CorpusMappingRequest(_Model):
    """The body of a configure. `corpus_id` is in the path, so it cannot disagree with itself."""

    document_type: DocumentType


class CorpusMapping(_Model):
    """What a tenant admin sees back. Codes and a flag; nothing derived from a document."""

    corpus_id: CorpusId
    document_type: DocumentType
    active: bool


class CorpusMappingPage(_Model):
    items: tuple[CorpusMapping, ...]


def _authorize(context: Any) -> None:
    """`tenant_admin` only, and the permission is checked as well as the role.

    `ACL_ADMIN` rather than a new action: this decides which legal basis governs a corpus, the
    same class of authority as editing an ACL, and the matrix already grants it to `tenant_admin`
    alone. `platform_admin` holds no content action and so cannot reach this — an operator must
    not be able to decide a tenant's legal basis for them.
    """
    require_roles(context, Role.TENANT_ADMIN)
    require_permission(context, Action.ACL_ADMIN)


@router.get("", response_model=CorpusMappingPage, summary="List configured corpora")
async def list_corpora(
    context: ContextDep,
    repository: Annotated[object, Depends(get_corpus_document_types)],
) -> CorpusMappingPage:
    """Every mapping this tenant has, active or not. The query is tenant-scoped in the statement."""
    _authorize(context)
    mappings = await repository.list_for_tenant(tenant_id=str(context.tenant_id))  # type: ignore[attr-defined]
    return CorpusMappingPage(
        items=tuple(
            CorpusMapping(
                corpus_id=mapping.corpus_id,
                document_type=mapping.document_type,
                active=mapping.active,
            )
            for mapping in mappings
        )
    )


@router.put(
    "/{corpus_id}",
    response_model=CorpusMapping,
    summary="Map a corpus to the document type whose legal basis governs it",
)
async def configure_corpus(
    context: ContextDep,
    corpus_id: Annotated[str, Path(max_length=64)],
    body: CorpusMappingRequest,
    repository: Annotated[object, Depends(get_corpus_document_types)],
) -> CorpusMapping:
    """Idempotent on `(tenant, corpus)`: a repeat with the same type changes nothing.

    `PUT` rather than `POST` for exactly that reason — the caller names the resource and the
    outcome is the same however many times it arrives, so no `Idempotency-Key` is needed.

    This grants nothing. A corpus with a document type still uploads nothing until a legal basis
    is registered for that type, is active, and covers the purpose; `configure` only makes the
    corpus *resolvable*. "Configured" and "permitted" are two facts, and B's fixture seeds an
    inactive corpus precisely so they cannot collapse into one.
    """
    _authorize(context)
    mapping = await repository.configure(  # type: ignore[attr-defined]
        tenant_id=str(context.tenant_id),
        corpus_id=corpus_id,
        document_type=body.document_type,
        # The repository resolves this trusted subject to the tenant-scoped UUID user key.
        actor_external_subject=context.user_id,
    )
    _log.info(
        "admin.corpus.configured",
        corpus_id=mapping.corpus_id,
        kind=mapping.document_type,
        tenant_id=str(context.tenant_id),
    )
    return CorpusMapping(
        corpus_id=mapping.corpus_id, document_type=mapping.document_type, active=mapping.active
    )


@router.delete(
    "/{corpus_id}",
    response_model=CorpusMapping,
    summary="Stop a corpus accepting uploads",
    responses={404: {"description": "The corpus is not configured for this tenant"}},
)
async def deactivate_corpus(
    context: ContextDep,
    corpus_id: Annotated[str, Path(max_length=64)],
    repository: Annotated[object, Depends(get_corpus_document_types)],
) -> CorpusMapping:
    """Takes effect on the next upload: `document_type_for` has `active` in its WHERE clause.

    The row is kept and the mapping comes back with `active=false`, because the record of what a
    corpus *was* configured as is what an auditor needs and a deleted row answers no questions.
    An unconfigured corpus is a 404 from B's repository, not a silent success.
    """
    _authorize(context)
    await repository.deactivate(  # type: ignore[attr-defined]
        tenant_id=str(context.tenant_id),
        corpus_id=corpus_id,
        actor_external_subject=context.user_id,
    )
    mappings = await repository.list_for_tenant(tenant_id=str(context.tenant_id))  # type: ignore[attr-defined]
    stopped = next((mapping for mapping in mappings if mapping.corpus_id == corpus_id), None)
    if stopped is None:
        # The row was deactivated a moment ago, so its absence means it was erased between the
        # two calls. Report what is true rather than inventing a document type.
        raise NotFound("corpus is not configured for this tenant", corpus_id=corpus_id)
    return CorpusMapping(
        corpus_id=corpus_id, document_type=stopped.document_type, active=stopped.active
    )


__all__ = ["CorpusMapping", "CorpusMappingPage", "CorpusMappingRequest", "router"]
