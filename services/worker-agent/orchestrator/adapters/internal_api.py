"""`RunInputPort`, `RunLedgerPort` and `RunCallbackPort` over the API's `/internal/v1` plane.

All three go to the same place for the same reason: **PostgreSQL is the source of truth and the
API owns it**. Giving this worker a database connection would mean a second writer to the run
ledger with its own idea of what a claim means, plus a second set of credentials to scope. One
HTTP client against one internal router is the smaller surface.

The endpoints:

    GET   /internal/v1/runs/{run_id}/command   -> RunInput          (RunInputPort.fetch)   [exists]
    PATCH /internal/v1/runs/{run_id}           -> 2xx    (RunCallbackPort, ledger finish)  [exists]
    POST  /internal/v1/runs/{run_id}/claim     -> {"claimed": bool} (RunLedgerPort.claim)  [MISSING]

**`/claim` does not exist on the API yet.** `services/api/app/internal_v1.py` implements the first
two and not the third, so `RunLedgerPort.claim` currently 404s, which this file maps to
`RunInputUnavailable` — transient. The effect is the safe one: the delivery is requeued and the
attempt budget eventually dead-letters it, so a run is never executed *twice* and never silently
reported as done. But until that route lands the worker cannot complete a run at all. Raised to
teammate A in `scratchpad/handoff.md`; the shape above is what this client sends.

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
from typing import Any, Final, Self
from urllib.parse import urlsplit

from docagent_shared.errors import AuthorizationError
from docagent_shared.ids import RunId, TenantId
from docagent_shared.ports import LoggerPort

from ..errors import RunContractError, RunInputUnavailable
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
        return InternalApiSettings(
            base_url=_assert_base_url(self.base_url),
            service_id=self.service_id,
            timeout_seconds=self.timeout_seconds,
            connect_timeout_seconds=self.connect_timeout_seconds,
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
        self._client = httpx.Client(
            base_url=f"{self._settings.base_url}/{API_VERSION}",
            timeout=httpx.Timeout(
                self._settings.timeout_seconds, connect=self._settings.connect_timeout_seconds
            ),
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
        if status >= 500 or status in (404, 409, 423, 429):
            # 404 is transient here rather than terminal: publishing the delivery and committing
            # the stored run command are not one atomic act, so a delivery can arrive first.
            raise RunInputUnavailable("internal_api_unavailable", status=status)
        if status >= 300:
            raise RunContractError("internal_api_unexpected_status", location=path)
        return response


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


__all__ = [
    "ALLOWED_SCHEMES",
    "API_VERSION",
    "DEFAULT_CONNECT_TIMEOUT_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "InternalApiClient",
    "InternalApiSettings",
    "InternalRunCallback",
    "InternalRunInput",
    "InternalRunLedger",
]
