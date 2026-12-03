"""privacy — GDPR controls: legal-basis gate, retention, erasure proof, subject rights (P0)."""

from .retention import ALL_STORES, RETENTION_TABLE, rule_for
from .rights import apply_store_result, assert_complete, open_request, recompute
from .schemas import (
    RequestState,
    RightsKind,
    RightsRequest,
    RightsRequestState,
    RightsScope,
    StoreAction,
    StoreErasureState,
    StoreState,
)
from .service import (
    allowed_provider_scope,
    assert_basis_present,
    close_if_proven,
    list_rights_requests,
    open_rights_request,
    read_rights_request,
)

__all__ = [
    "ALL_STORES",
    "RETENTION_TABLE",
    "RequestState",
    "RightsKind",
    "RightsRequest",
    "RightsRequestState",
    "RightsScope",
    "StoreAction",
    "StoreErasureState",
    "StoreState",
    "allowed_provider_scope",
    "apply_store_result",
    "assert_basis_present",
    "assert_complete",
    "close_if_proven",
    "list_rights_requests",
    "open_request",
    "open_rights_request",
    "read_rights_request",
    "recompute",
    "rule_for",
]
