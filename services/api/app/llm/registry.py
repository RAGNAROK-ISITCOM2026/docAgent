"""The model registry: which models exist, what they can do, and what is actually *verified*.

Every governance field carries a verification date and source. An unverified field is reported as
unverified — never as a reassuring default — because the activation screen is the tenant's
documented instruction and must not overstate what we know.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Identifier = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
]


class TaskClass(StrEnum):
    ECONOMY = "economy"
    REASONING = "reasoning"
    FAST = "fast"
    EMBEDDING = "embedding"


class Capability(StrEnum):
    CHAT = "chat"
    JSON_SCHEMA = "json_schema"
    TOOL_CALLING = "tool_calling"
    STREAMING = "streaming"
    VISION = "vision"
    EMBEDDINGS = "embeddings"


class Verification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verified_on: date | None = None
    source: Annotated[str, StringConstraints(max_length=128)] | None = None

    @property
    def is_verified(self) -> bool:
        return self.verified_on is not None and bool(self.source)


class Governance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    region: Identifier | None = None
    retention_days: int | None = Field(default=None, ge=0)
    trains_on_data: bool | None = None
    dpa_reference: Identifier | None = None
    transfer_mechanism: Identifier | None = None
    verification: Verification = Verification()

    @property
    def is_fully_verified(self) -> bool:
        return self.verification.is_verified and None not in (
            self.region,
            self.retention_days,
            self.trains_on_data,
        )


class ModelEntry(BaseModel):
    # `protected_namespaces=()`: `model_id` is the domain word; pydantic reserves the `model_` prefix.
    model_config = ConfigDict(frozen=True, extra="forbid", protected_namespaces=())

    provider_id: Identifier
    model_id: Identifier
    version: Identifier
    task_classes: frozenset[TaskClass]
    capabilities: frozenset[Capability]
    context_length: int = Field(ge=1)
    max_output_tokens: int = Field(ge=1)
    is_local: bool = False
    governance: Governance = Governance()

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities


class ModelRegistry:
    """Read-only lookup. Selection never falls back to "something close enough"."""

    __slots__ = ("_entries",)

    def __init__(self, entries: tuple[ModelEntry, ...]) -> None:
        self._entries = entries

    @property
    def entries(self) -> tuple[ModelEntry, ...]:
        return self._entries

    def for_provider(self, provider_id: str) -> tuple[ModelEntry, ...]:
        return tuple(entry for entry in self._entries if entry.provider_id == provider_id)

    def find(
        self,
        *,
        provider_id: str,
        task_class: TaskClass,
        required: frozenset[Capability] = frozenset(),
    ) -> ModelEntry | None:
        for entry in self._entries:
            if (
                entry.provider_id == provider_id
                and task_class in entry.task_classes
                and required <= entry.capabilities
            ):
                return entry
        return None


__all__ = [
    "Capability",
    "Governance",
    "ModelEntry",
    "ModelRegistry",
    "TaskClass",
    "Verification",
]
