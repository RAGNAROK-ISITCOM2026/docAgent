"""PostgreSQL intake for rights requests.

Requests are durably recorded as `received` with pending store steps. Work and proof updates
remain blocked until an identity-verification path exists.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from docagent_shared import TenantIsolationError

from ..errors import Conflict
from .schemas import (
    RequestState,
    RightsKind,
    RightsRequestState,
    StoreAction,
    StoreErasureState,
    StoreState,
)
from .service import RightsRepositoryUnavailable

_INSERT_REQUEST = """
    INSERT INTO rights_requests (
        tenant_id, request_id, request_type, state, subject_reference,
        identity_verified, received_at, correlation_id, created_by_role,
        request_scope, target_document_id
    )
    VALUES ($1::uuid, $2, $3, 'received', $4, false, $5, $6, 'tenant_admin', $7, $8)
    ON CONFLICT (tenant_id, request_id) DO NOTHING
    RETURNING tenant_id::text AS tenant_id, request_id, request_type, request_scope,
              target_document_id, subject_reference
"""

_REQUEST_BY_ID = """
    SELECT tenant_id::text AS tenant_id, request_id, request_type, request_scope,
           target_document_id, subject_reference
      FROM rights_requests
     WHERE tenant_id = $1::uuid
       AND request_id = $2
"""

_INSERT_STEP = """
    INSERT INTO rights_request_steps (
        tenant_id, request_id, seq, store, action, state, verification_ref,
        verified, verification_result_count, attempts, max_attempts
    )
    VALUES ($1::uuid, $2, $3, $4, $5, 'pending', $6, false, NULL, 0, 5)
    ON CONFLICT (tenant_id, request_id, store, action) DO NOTHING
"""

_SELECT_REQUESTS = """
    SELECT r.tenant_id::text AS tenant_id, r.request_id, r.request_type,
           r.request_scope, r.target_document_id, r.received_at, r.due_at,
           r.state AS request_state,
           s.store, s.action, s.state AS store_state, s.verified_at,
           s.verification_result_count
      FROM rights_requests AS r
      LEFT JOIN rights_request_steps AS s
        ON s.tenant_id = r.tenant_id
       AND s.request_id = r.request_id
     WHERE r.tenant_id = $1::uuid
       AND r.request_id = $2
     ORDER BY s.seq
"""

_LIST_REQUESTS = """
    SELECT r.tenant_id::text AS tenant_id, r.request_id, r.request_type,
           r.request_scope, r.target_document_id, r.received_at, r.due_at,
           r.state AS request_state,
           s.store, s.action, s.state AS store_state, s.verified_at,
           s.verification_result_count
      FROM rights_requests AS r
      LEFT JOIN rights_request_steps AS s
        ON s.tenant_id = r.tenant_id
       AND s.request_id = r.request_id
     WHERE r.tenant_id = $1::uuid
       AND ($2::text IS NULL OR r.target_document_id IS NULL OR r.target_document_id = $2)
     ORDER BY r.received_at, r.request_id, s.seq
"""


class PostgresRightsRepository:
    """Persist request intake while refusing unverified work or completion claims."""

    __slots__ = ("_source",)

    def __init__(self, source: Callable[[str], Any]) -> None:
        self._source = source

    async def save_request(
        self,
        *,
        tenant_id: str,
        state: RightsRequestState,
        document_id: str | None,
        scope: str,
        subject_ref: str | None,
        correlation_id: str,
    ) -> None:
        if not tenant_id or not correlation_id:
            raise Conflict("rights request cannot be stored without request context")
        if scope not in {"document", "subject", "corpus"}:
            raise Conflict("rights request scope is invalid")
        if (scope == "document") != (document_id is not None):
            raise Conflict("document-scoped request must identify exactly one document")
        if scope == "subject" and not subject_ref:
            raise Conflict("subject-scoped request must identify its subject")
        if state.state is not RequestState.OPEN or any(
            item.state is not StoreState.PENDING for item in state.stores
        ):
            raise Conflict("identity verification is required before rights work can start")

        async with self._source(tenant_id) as connection:
            row = await connection.fetchrow(
                _INSERT_REQUEST,
                tenant_id,
                str(state.request_id),
                state.kind.value,
                subject_ref,
                state.opened_at,
                correlation_id,
                scope,
                document_id,
            )
            if row is None:
                row = await connection.fetchrow(_REQUEST_BY_ID, tenant_id, str(state.request_id))
                if row is None or not _matches_request(
                    row,
                    tenant_id=tenant_id,
                    state=state,
                    scope=scope,
                    document_id=document_id,
                    subject_ref=subject_ref,
                ):
                    raise Conflict("rights request identifier is already in use")
                return
            _check_tenant(tenant_id, row)
            for sequence, item in enumerate(state.stores):
                await connection.execute(
                    _INSERT_STEP,
                    tenant_id,
                    str(state.request_id),
                    sequence,
                    item.store,
                    item.action.value.replace("-", "_"),
                    f"db/schema/erasure.md#{item.store}",
                )

    async def get(self, *, filters: Mapping[str, Any]) -> RightsRequestState | None:
        tenant_id = _scoped_tenant(filters)
        request_id = str(filters.get("request_id", ""))
        if not request_id:
            raise Conflict("rights request query requires a request id")
        async with self._source(tenant_id) as connection:
            rows = await connection.fetch(_SELECT_REQUESTS, tenant_id, request_id)
        states = _states_from_rows(tenant_id, rows)
        return states[0] if states else None

    async def list(self, *, filters: Mapping[str, Any]) -> Sequence[RightsRequestState]:
        tenant_id = _scoped_tenant(filters)
        document_id = filters.get("document_id")
        async with self._source(tenant_id) as connection:
            rows = await connection.fetch(
                _LIST_REQUESTS,
                tenant_id,
                str(document_id) if document_id is not None else None,
            )
        return tuple(_states_from_rows(tenant_id, rows))

    async def save(self, *, tenant_id: str, state: RightsRequestState) -> None:
        if not tenant_id:
            raise Conflict("rights request update requires a tenant scope")
        raise Conflict(
            "identity verification is required before rights work or proof can be recorded",
            reason_code="identity_verification_required",
        )


def _scoped_tenant(filters: Mapping[str, Any]) -> str:
    tenant_id = filters.get("tenant_id")
    if not tenant_id or not str(tenant_id).strip():
        raise TenantIsolationError(
            "rights request query built without a tenant scope",
            tenant_id="",
            reason_code="unscoped_query",
        )
    return str(tenant_id)


def _check_tenant(tenant_id: str, row: Mapping[str, Any]) -> None:
    if str(row["tenant_id"]) != tenant_id:
        raise TenantIsolationError(
            "rights repository returned a request outside the tenant scope",
            tenant_id=tenant_id,
            reason_code="cross_tenant_result",
        )


def _matches_request(
    row: Mapping[str, Any],
    *,
    tenant_id: str,
    state: RightsRequestState,
    scope: str,
    document_id: str | None,
    subject_ref: str | None,
) -> bool:
    _check_tenant(tenant_id, row)
    return (
        str(row["request_type"]) == state.kind.value
        and row["request_scope"] == scope
        and row["target_document_id"] == document_id
        and row["subject_reference"] == subject_ref
    )


def _states_from_rows(
    tenant_id: str, rows: Sequence[Mapping[str, Any]]
) -> list[RightsRequestState]:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        _check_tenant(tenant_id, row)
        grouped[str(row["request_id"])].append(row)

    result: list[RightsRequestState] = []
    for request_id, entries in grouped.items():
        first = entries[0]
        if first["request_state"] != "received" or any(
            entry["store_state"] not in (None, StoreState.PENDING.value) for entry in entries
        ):
            raise RightsRepositoryUnavailable(
                "rights request contains work state unsupported before identity verification"
            )
        stores = tuple(
            StoreErasureState(
                store=str(entry["store"]),
                action=_action_from_db(str(entry["action"])),
                state=StoreState(str(entry["store_state"])),
                verified_at=entry["verified_at"],
                proof_count=entry["verification_result_count"],
            )
            for entry in entries
            if entry["store"] is not None
        )
        result.append(
            RightsRequestState(
                request_id=request_id,
                kind=RightsKind(str(first["request_type"])),
                # The public state is derived from the steps. The persisted workflow state is
                # deliberately kept at `received` until an identity-verification path exists.
                state=RequestState.OPEN,
                access_blocked=False,
                stores=stores,
                opened_at=first["received_at"],
                deadline_at=first["due_at"],
            )
        )
    return result


def _action_from_db(value: str) -> StoreAction:
    return StoreAction(value.replace("_", "-"))


__all__ = ["PostgresRightsRepository"]
