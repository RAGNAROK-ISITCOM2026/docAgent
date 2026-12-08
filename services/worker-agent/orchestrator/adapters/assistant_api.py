"""`AssistantApiPort` over `/internal/v1/assistant/messages` (`api/app/assistant/internal.py`).

    GET /assistant/messages/{message_id}/context -> AssistantContext
    PUT /assistant/messages/{message_id}/reply   <- {state: answered, text, citations, action,
                                                     model_id} | {state, error_code}

The same `InternalApiClient` and therefore the same classification as every other internal call:
401/403 is a verdict (`AuthorizationError`), 400/422 a contract breach (`RunContractError`),
404/409/423/429/5xx transient (`RunInputUnavailable`, with `status` and, for a 409, the
envelope's code-shaped `reason_code`). The consumer decides what each means for a chat turn.

Both bodies carry personal data (the user's words, document blocks, the reply): nothing from
either reaches a log line or an exception message.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from docagent_shared.ids import TenantId

from ..assistant import AssistantContext, ModelAnswer, message_run_id
from ..errors import RunContractError
from .internal_api import InternalApiClient, _json_object


class InternalAssistantApi:
    """Reads a turn's context and writes its reply, as the agent service identity."""

    def __init__(self, client: InternalApiClient) -> None:
        self._client = client

    def fetch(self, *, message_id: str, tenant_id: TenantId) -> AssistantContext:
        response = self._client.request(
            "GET",
            f"/assistant/messages/{message_id}/context",
            run_id=message_run_id(message_id),
            tenant_id=tenant_id,
        )
        try:
            return AssistantContext.model_validate(dict(_json_object(response)))
        except RunContractError:
            raise
        except Exception:  # noqa: BLE001 - a pydantic message quotes the message and blocks.
            raise RunContractError("assistant_context_failed_validation") from None

    def answer(
        self, *, message_id: str, tenant_id: TenantId, answer: ModelAnswer, model_id: str
    ) -> None:
        body: dict[str, Any] = {
            "state": "answered",
            "text": answer.text,
            "citations": list(answer.citations),
            "action": answer.action,
            "model_id": model_id,
            "prompt_tokens": answer.prompt_tokens,
            "completion_tokens": answer.completion_tokens,
            "cost_micros": answer.cost_micros,
        }
        self._put(message_id, tenant_id, body)

    def refuse(
        self,
        *,
        message_id: str,
        tenant_id: TenantId,
        state: str,
        error_code: str,
        spend: Mapping[str, int] | None = None,
    ) -> None:
        self._put(
            message_id, tenant_id, {"state": state, "error_code": error_code, **(spend or {})}
        )

    def _put(self, message_id: str, tenant_id: TenantId, body: dict[str, Any]) -> None:
        self._client.request(
            "PUT",
            f"/assistant/messages/{message_id}/reply",
            run_id=message_run_id(message_id),
            tenant_id=tenant_id,
            json=body,
        )


__all__ = ["InternalAssistantApi"]
