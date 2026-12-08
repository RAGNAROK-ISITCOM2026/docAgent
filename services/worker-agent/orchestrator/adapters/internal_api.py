"""`RunInputPort`, `RunLedgerPort` and `RunCallbackPort` over the API's `/internal/v1` plane.

All three go to the same place for the same reason: **PostgreSQL is the source of truth and the
API owns it**. Giving this worker a database connection would mean a second writer to the run
ledger with its own idea of what a claim means, plus a second set of credentials to scope. One
HTTP client against one internal router is the smaller surface.

The endpoints:

    GET   /internal/v1/runs/{run_id}/command          -> RunInput     (RunInputPort.fetch)
    POST  /internal/v1/runs/{run_id}/claim            -> {"claimed"}  (RunLedgerPort.claim)
    PATCH /internal/v1/runs/{run_id}                  -> 2xx  (RunCallbackPort, ledger finish)
    GET   /internal/v1/runs/{run_id}/evidence-blocks  -> EvidenceBlocks (lexical retrieval)
    PUT   /internal/v1/runs/{run_id}/outputs          -> 2xx  (RunOutputPort.publish)
    POST  /internal/v1/runs/{run_id}/progress         -> 2xx  (RunProgressPort.node)

The last two are the only routes on this surface that carry document content: the blocks the
run may read, and the report, claims and findings it produced. Both bodies are kept out of every
log line and exception message here; only status codes and counts are reported.

**Error mapping is the security interest of this file**, because it decides what gets retried. A
verdict (401/403) must never be retried: replaying it reproduces the same refusal and multiplies
the audit noise. A transient fault (timeout, 5xx, connection error) must be, so a restarting API
does not dead-letter a legitimate run. A contract breach (400/422) is terminal: replaying a
malformed request replays the bug.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any, Final, Self
from urllib.parse import urlsplit

from docagent_shared.errors import AuthorizationError
from docagent_shared.evidence import Sensitivity
from docagent_shared.ids import RunId, TenantId
from docagent_shared.ports import LoggerPort
from pydantic import BaseModel, ConfigDict, Field

from ..errors import RunContractError, RunInputUnavailable, RunOutputRejected
from ..ports import RunInput
from ..state import RunStatus
from .availability import AdapterUnavailable, require_client

API_VERSION: Final = "internal/v1"

# Always set, never unbounded. A hung internal call holds an unacknowledged delivery for as long
# as the socket stays open, which is how one slow API wedges a worker.
DEFAULT_TIMEOUT_SECONDS: Final = 10.0
DEFAULT_CONNECT_TIMEOUT_SECONDS: Final = 5.0

# Schemes this client will talk. Anything else — file:, gopher:, a bare host — is refused.
ALLOWED_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})

# The service identity this worker presents in `Remote-Service`. An identity, not a secret: see
# `InternalApiSettings`. The operator must list it in the API's agent-surface allowlist.
DEFAULT_SERVICE_ID: Final = "worker-agent"
_SERVICE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _is_ip_address(value: str) -> bool:
    try:
        ip_address(value.strip())
    except ValueError:
        return False
    return True


def _assert_base_url(raw: str) -> str:
    """Validate the operator-supplied internal base URL. Refuses, never repairs.

    This is an *operator*-configured service address on the private network, not a
    tenant-supplied endpoint, so the SSRF rules for tenant endpoints (HTTPS only, loopback and
    metadata addresses refused) are not the applicable ones here — refusing loopback would break
    every single-host deployment, which is the target topology. What is still refused: a scheme
    that is not http(s), a URL carrying embedded credentials, and a missing host. Credentials in
    a URL are the ones that end up in a log line or a traceback.
    """
    parsed = urlsplit(raw.strip())
    if parsed.scheme not in ALLOWED_SCHEMES:
        raise AdapterUnavailable("runtime_adapter_unavailable", reason="base_url_scheme_refused")
    if not parsed.hostname:
        raise AdapterUnavailable("runtime_adapter_unavailable", reason="base_url_has_no_host")
    if parsed.username or parsed.password:
        raise AdapterUnavailable(
            "runtime_adapter_unavailable", reason="base_url_carries_credentials"
        )
    if parsed.query or parsed.fragment:
        raise AdapterUnavailable("runtime_adapter_unavailable", reason="base_url_is_not_a_base")
    return raw.strip().rstrip("/")


@dataclass(frozen=True, slots=True)
class InternalApiSettings:
    """Where the internal plane is, and how this worker identifies itself to it.

    **There is no shared secret here, deliberately.** The API's internal surface authenticates on
    two gates it owns (`api/app/core/identity.py:internal_principal`): the peer must be inside
    `API_INTERNAL_PEER_CIDRS` — the worker network, which cannot overlap the trusted-proxy CIDRs —
    and `Remote-Service` must name a service in that surface's allowlist, with `Remote-User`
    absent. Network position plus a named service identity is the control. Adding a bearer token
    on top would be a third credential to rotate, store and leak, and it would authenticate
    nothing the CIDR gate does not already decide.

    `service_id` is therefore an identity, not a secret. The base URL is still kept out of the
    repr: it is only useful to an operator who already has it.
    """

    base_url: str
    service_id: str = DEFAULT_SERVICE_ID
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS
    # The address this worker ORIGINATES internal calls from. Unset in production, where the
    # separation is a real one: the worker sits on `docagent-internal` and the edge on
    # `docagent-edge`, so their peer addresses cannot collide and `API_INTERNAL_PEER_CIDRS` can
    # exclude the proxy network by construction.
    #
    # It exists for the single-host developer stack, where the API, the web BFF and this worker
    # all run on loopback and would otherwise present the SAME peer address. `internal_principal`
    # refuses that by design -- the two CIDR sets may not overlap -- so without a way to choose a
    # source address the worker is indistinguishable from the browser plane and every callback is
    # refused `untrusted_peer`. Binding a second loopback address restores the distinction the
    # network provides in production, and it narrows this worker rather than widening the API.
    local_address: str | None = None

    def __repr__(self) -> str:
        return (
            f"InternalApiSettings(service_id={self.service_id!r}, "
            f"timeout_seconds={self.timeout_seconds}, base_url=<redacted>)"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def validated(self) -> InternalApiSettings:
        if not self.service_id.strip() or not _SERVICE_ID_RE.match(self.service_id):
            # An unnamed or oddly-shaped caller would be refused by the API anyway; refusing here
            # turns it into a startup error instead of a 403 on the first delivery.
            raise AdapterUnavailable("runtime_adapter_unavailable", reason="service_id_invalid")
        if self.timeout_seconds <= 0 or self.connect_timeout_seconds <= 0:
            raise AdapterUnavailable("runtime_adapter_unavailable", reason="timeout_not_positive")
        if self.local_address is not None and not _is_ip_address(self.local_address):
            # A hostname here would be resolved at connect time and could pick an address this
            # operator did not intend. An IP literal is the only unambiguous answer.
            raise AdapterUnavailable(
                "runtime_adapter_unavailable", reason="local_address_is_not_an_ip"
            )
        return InternalApiSettings(
            base_url=_assert_base_url(self.base_url),
            service_id=self.service_id,
            timeout_seconds=self.timeout_seconds,
            connect_timeout_seconds=self.connect_timeout_seconds,
            local_address=self.local_address,
        )

    def log_fields(self) -> dict[str, object]:
        return {"timeout_seconds": self.timeout_seconds, "caller_kind": "service"}


class InternalApiClient:
    """One httpx client shared by the three ports. Redirects are not followed.

    `follow_redirects=False` on purpose: a redirect would let whatever answers the configured
    address receive this worker's identity headers, and on a future deployment that does add a
    credential it would receive that too.
    """

    def __init__(self, settings: InternalApiSettings, *, logger: LoggerPort) -> None:
        require_client("httpx")
        # Deliberately lazy; see the package docstring. The runtime extra may be absent.
        import httpx

        self._settings = settings.validated()
        self._logger = logger
        local = self._settings.local_address
        self._client = httpx.Client(
            base_url=f"{self._settings.base_url}/{API_VERSION}",
            timeout=httpx.Timeout(
                self._settings.timeout_seconds, connect=self._settings.connect_timeout_seconds
            ),
            # Unset in production; see `InternalApiSettings.local_address`.
            transport=None if local is None else httpx.HTTPTransport(local_address=local),
            follow_redirects=False,
            headers={
                # The API's `internal_principal` reads this and refuses anything not in the
                # surface allowlist. `Remote-User` is deliberately never sent: a human identity
                # on this surface is refused outright, not downgraded.
                "Remote-Service": self._settings.service_id,
                "Accept": "application/json",
                "User-Agent": self._settings.service_id,
            },
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        run_id: RunId,
        tenant_id: TenantId,
        json: Mapping[str, Any] | None = None,
    ) -> Any:
        """Issue one internal call and classify the answer. Never echoes a body.

        A response body here can contain the user's question and the plan, so nothing from it
        reaches a log line or an exception message — only the status code.
        """
        import httpx

        try:
            response = self._client.request(
                method,
                path,
                json=None if json is None else dict(json),
                headers={"X-Tenant-Id": str(tenant_id)},
            )
        except httpx.HTTPError as exc:
            # Transport faults are transient by nature. Class name only: an httpx message can
            # contain the full URL, and the URL carries the run id at minimum.
            self._logger.warn(
                "internal_api.unreachable",
                run_id=run_id,
                tenant_id=tenant_id,
                error_class=type(exc).__name__,
            )
            raise RunInputUnavailable(
                "internal_api_unreachable", error_class=type(exc).__name__
            ) from None

        status = response.status_code
        if status in (401, 403):
            # A verdict about this worker's rights. Never retried: `AuthorizationError` is in the
            # consumer's TERMINAL_ERRORS, so the delivery dead-letters for an operator to see.
            raise AuthorizationError(
                "internal api refused this worker",
                tenant_id=tenant_id,
                run_id=run_id,
                correlation_id=run_id,
            )
        if status in (400, 422):
            # The request this worker built is wrong. A replay replays the bug.
            raise RunContractError("internal_api_rejected_the_request", location=path)
        if status == 409:
            # A 409 names WHY in the envelope's `details.reason_code`, and some callers decide
            # retry-versus-verdict on it (`export/adapters.py`, the source route). Only that one
            # field is lifted, and only when it is a code shape: never free text from the body.
            raise RunInputUnavailable(
                "internal_api_unavailable", status=status, **_reason_code_of(response)
            )
        if status >= 500 or status in (404, 423, 429):
            # 404 is transient here rather than terminal: publishing the delivery and committing
            # the stored run command are not one atomic act, so a delivery can arrive first.
            raise RunInputUnavailable("internal_api_unavailable", status=status)
        if status >= 300:
            raise RunContractError("internal_api_unexpected_status", location=path)
        return response


_REASON_CODE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.]{1,64}$")


def _reason_code_of(response: Any) -> dict[str, str]:
    """`{"reason_code": ...}` from an error envelope, or `{}`. Code-shaped values only."""
    try:
        payload = response.json()
    except ValueError:
        return {}
    if not isinstance(payload, Mapping):
        return {}
    details = payload.get("details")
    reason = details.get("reason_code") if isinstance(details, Mapping) else None
    if reason is None and payload.get("code") == "review_required":
        reason = "review_required"
    if isinstance(reason, str) and _REASON_CODE_RE.match(reason):
        return {"reason_code": reason}
    return {}


def _json_object(response: Any) -> Mapping[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        raise RunContractError("internal_api_returned_non_json") from None
    if not isinstance(payload, Mapping):
        raise RunContractError("internal_api_returned_a_non_object")
    return payload


class InternalRunInput:
    """`RunInputPort`: reads the stored run command behind `plan_ref`."""

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def fetch(self, plan_ref: str, *, run_id: RunId, tenant_id: TenantId) -> RunInput:
        """GET the command. `plan_ref` is never interpolated into the path.

        It is a producer-supplied string and `AgentRunJob` only guarantees it is not a URL, so
        putting it in a path would be a traversal surface. The `run_id` identifies the command;
        the reference travels as a header the API can cross-check against its own row.
        """
        response = self._client.request(
            "GET",
            f"/runs/{run_id}/command",
            run_id=run_id,
            tenant_id=tenant_id,
        )
        try:
            return RunInput.model_validate(dict(_json_object(response)))
        except RunContractError:
            raise
        except Exception:  # noqa: BLE001 - a pydantic message quotes the rejected input, and
            # this payload holds the user's question and the plan.
            raise RunContractError("stored_run_command_failed_validation") from None


class InternalRunLedger:
    """`RunLedgerPort`: the idempotency boundary for a delivery, owned by PostgreSQL.

    This is the only thing between a redelivery and a second execution, because there is no
    mid-graph checkpoint: a run has either not been claimed, or been settled. A worker that died
    mid-run leaves its claim open, and the ledger's own lease expiry is what releases it — this
    adapter never decides that a foreign claim is stale, and offers no method to.
    """

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def claim(self, run_id: RunId, *, tenant_id: TenantId, attempt: int) -> bool:
        response = self._client.request(
            "POST",
            f"/runs/{run_id}/claim",
            run_id=run_id,
            tenant_id=tenant_id,
            json={"attempt": attempt},
        )
        claimed = _json_object(response).get("claimed")
        if not isinstance(claimed, bool):
            # Fail closed in the direction that cannot duplicate work: an unreadable verdict is
            # treated as transient, so the delivery is requeued rather than run on a guess.
            raise RunInputUnavailable("ledger_verdict_unreadable")
        return claimed

    def finish(
        self,
        run_id: RunId,
        *,
        tenant_id: TenantId,
        status: RunStatus,
        failure_code: str | None,
    ) -> None:
        self._client.request(
            "PATCH",
            f"/runs/{run_id}",
            run_id=run_id,
            tenant_id=tenant_id,
            json={"terminal": True, "status": status.value, "failure_code": failure_code},
        )


class InternalRunCallback:
    """`RunCallbackPort`: reports the outcome. It never writes tenant content.

    The payload is the consumer's `_report` projection — identifiers, a status, an error code and
    counts. The report body, the citations and the question stay where they are; the API reads
    them from its own stores.

    **`terminal` is absent from this body, and the absence is the discriminator.**
    `PATCH /runs/{id}` serves two ports and the API tells them apart by `terminal`:
    `RunLedgerFinish` declares it `Literal[True]`, and `RunCallback` has no such field under
    `extra="forbid"`. Sending `terminal: False` therefore matched *neither* model and 422'd every
    single callback — measured against the live router, and measured *after* the ledger had
    already settled the same run with a 200. That is the worst shape a failure can take: the run
    state was correct, the outcome projection that drives the AG-UI stream never landed, and the
    only trace was a `callback_unavailable` line that reads like a network blip.
    """

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def report(self, payload: Mapping[str, object]) -> None:
        run_id = payload.get("run_id")
        tenant_id = payload.get("tenant_id")
        if not isinstance(run_id, str) or not isinstance(tenant_id, str):
            # Without a scope this cannot be routed or authorized. Loud, not best-effort.
            raise RunContractError("callback_payload_has_no_scope")
        if "terminal" in payload:
            # A ledger settles a run; a callback reports one. A payload claiming both is a caller
            # confusing the two ports, and guessing which it meant would settle a run — or fail
            # to settle one — on a guess.
            raise RunContractError("callback_payload_must_not_claim_terminal")
        self._client.request(
            "PATCH",
            f"/runs/{run_id}",
            run_id=RunId(run_id),
            tenant_id=TenantId(tenant_id),
            json=dict(payload),
        )


class InternalRunProgress:
    """`RunProgressPort`: one AG-UI frame per graph node, through `POST /runs/{id}/progress`.

    Narration, not state: the API journals the frame and touches no row. The payload is the run's
    identity, an event name, the node name and an optional code — never content.
    """

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def node(
        self,
        identity: Mapping[str, object],
        *,
        event: str,
        step_id: str,
        error_code: str | None = None,
    ) -> None:
        run_id = identity.get("run_id")
        tenant_id = identity.get("tenant_id")
        if not isinstance(run_id, str) or not isinstance(tenant_id, str):
            raise RunContractError("progress_payload_has_no_scope")
        body: dict[str, object] = {**identity, "event": event, "step_id": step_id}
        if error_code is not None:
            body["error_code"] = error_code
        self._client.request(
            "POST",
            f"/runs/{run_id}/progress",
            run_id=RunId(run_id),
            tenant_id=TenantId(tenant_id),
            json=body,
        )


class EvidenceBlock(BaseModel):
    """One OCR block the run may read. `text` is document content: repr-hidden, never logged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1, max_length=64)
    version_id: str = Field(min_length=1, max_length=64)
    source_hash: str = Field(min_length=1, max_length=128)
    page_number: int = Field(ge=1)
    block_id: str = Field(min_length=1, max_length=128)
    text: str = Field(repr=False, max_length=20_000)
    sensitivity: Sensitivity


class EvidenceBlocks(BaseModel):
    """The answer of `GET /runs/{run_id}/evidence-blocks`, scoped and capped by the API."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    acl_version: str = Field(min_length=1, max_length=64)
    corpus_id: str = Field(min_length=1, max_length=64)
    rag_enabled: bool
    frozen: bool
    blocks: tuple[EvidenceBlock, ...] = Field(max_length=5000)
    truncated: bool = False
    # The document's ACL grants, for the vector indexer's chunk labels. Empty (an older API, or a
    # document granted to nobody) means nothing is indexed: no grant, no reader.
    acl_principals: tuple[str, ...] = Field(default=(), max_length=1000)
    acl_roles: tuple[str, ...] = Field(default=(), max_length=16)


class InternalEvidenceBlocks:
    """Reads the run's document blocks for `DocumentBlockLexicalRetriever`.

    The API rebuilds the caller's scope server-side and runs the document read gate (ACL,
    quarantine, erasure) before answering, so this worker never chooses which document it reads:
    the run names it, and only through the run.
    """

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def fetch(self, *, run_id: RunId, tenant_id: TenantId) -> EvidenceBlocks:
        response = self._client.request(
            "GET",
            f"/runs/{run_id}/evidence-blocks",
            run_id=run_id,
            tenant_id=tenant_id,
        )
        try:
            return EvidenceBlocks.model_validate(dict(_json_object(response)))
        except RunContractError:
            raise
        except Exception:  # noqa: BLE001 - a pydantic message would quote document text.
            raise RunContractError("evidence_blocks_failed_validation") from None


class InternalRunOutputs:
    """`RunOutputPort`: hands the run's report, claims and findings to the API, which owns them."""

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def publish(self, run_id: RunId, *, tenant_id: TenantId, outputs: Mapping[str, object]) -> None:
        try:
            self._client.request(
                "PUT",
                f"/runs/{run_id}/outputs",
                run_id=run_id,
                tenant_id=tenant_id,
                json=dict(outputs),
            )
        except RunContractError:
            # 400/422 on this route is the API refusing the outputs (shape or provenance), which
            # a replay would reproduce exactly: terminal, with its own code.
            raise RunOutputRejected("internal_api_rejected_run_outputs") from None


__all__ = [
    "ALLOWED_SCHEMES",
    "API_VERSION",
    "DEFAULT_CONNECT_TIMEOUT_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "EvidenceBlock",
    "EvidenceBlocks",
    "InternalApiClient",
    "InternalApiSettings",
    "InternalEvidenceBlocks",
    "InternalRunCallback",
    "InternalRunInput",
    "InternalRunLedger",
    "InternalRunOutputs",
]
