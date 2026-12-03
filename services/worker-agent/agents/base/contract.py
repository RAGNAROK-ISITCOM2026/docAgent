"""The agent contract: mission, input, output, tools, limits — plus the shapes they exchange.

Mirrors `packages/contracts/schemas/agents/_agent-envelope.json`, `claim.json` and
`finding.json`. Those schemas carry `if/then` conditionals that the code generator drops, so the
conditional invariants are enforced here and the generated models are checked against these
types by `agents/tests/test_schema_conformance.py`. Shapes that already exist in
`docagent_shared` (Provenance, RequestContext, Sensitivity) are reused, never re-declared.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Final

from docagent_shared.context import RequestContext
from docagent_shared.errors import FieldInvariantError
from docagent_shared.evidence import Provenance, Sensitivity
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import AgentContractError, AgentOutputError, ProvenanceError

_FIELD_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.]+$")
_STEP_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_-]+$")
_REASON_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9._]+$")
_SEMVER_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_SOURCE_HASH_RE: Final[re.Pattern[str]] = re.compile(r"^sha256:[0-9a-f]{64}$")
_TOOL_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.]+$")


class AgentRole(StrEnum):
    """The contracted actors. A role is the unit of tool authorization, not a label."""

    INGESTION_OCR = "ingestion_ocr"
    ANALYZER = "analyzer"
    RETRIEVER = "retriever"
    AUDITOR = "auditor"
    EDITOR = "editor"
    VERIFIER = "verifier"
    STRUCTURER_EXPORT = "structurer_export"
    EVALUATOR = "evaluator"
    HUMAN_REVIEWER = "human_reviewer"


class OutcomeStatus(StrEnum):
    OK = "ok"
    PARTIAL = "partial"
    REFUSED = "refused"
    FAILED = "failed"


class ClaimSupport(StrEnum):
    EXTRACTED = "extracted"
    INFERRED = "inferred"
    MISSING = "missing"


class MissingReason(StrEnum):
    NOT_PRESENT = "not_present"
    ILLEGIBLE = "illegible"
    PAGE_NEEDS_REVIEW = "page_needs_review"
    OUT_OF_SCOPE = "out_of_scope"
    RETRIEVAL_EMPTY = "retrieval_empty"
    ACCESS_DENIED = "access_denied"


class ProducedBy(StrEnum):
    ANALYZER = "analyzer"
    AUDITOR = "auditor"
    EDITOR = "editor"
    VERIFIER = "verifier"
    STRUCTURER = "structurer"
    HUMAN = "human"


class Verification(StrEnum):
    UNVERIFIED = "unverified"
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    CONTRADICTED = "contradicted"

    @property
    def rank(self) -> int:
        """Higher is stronger. Used to prove a verdict only ever demotes."""
        return _VERIFICATION_RANK[self]


# `unverified` sits above every judged state: a verdict always moves a claim down this ladder,
# so taking the weaker of (prior, new) can never promote a claim already demoted once.
_VERIFICATION_RANK: Final[dict[Verification, int]] = {
    Verification.UNVERIFIED: 4,
    Verification.SUPPORTED: 3,
    Verification.PARTIAL: 2,
    Verification.UNSUPPORTED: 1,
    Verification.CONTRADICTED: 0,
}


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK: Final[dict[Severity, int]] = {
    Severity.INFO: 0,
    Severity.LOW: 1,
    Severity.MEDIUM: 2,
    Severity.HIGH: 3,
    Severity.CRITICAL: 4,
}


class FindingType(StrEnum):
    CONTRADICTION = "contradiction"
    UNSUPPORTED_STATEMENT = "unsupported_statement"
    MISSING_MANDATORY_FIELD = "missing_mandatory_field"
    INCONSISTENT_AMOUNT = "inconsistent_amount"
    INCONSISTENT_DATE = "inconsistent_date"
    EXPIRED_VALIDITY = "expired_validity"
    DUPLICATE_CLAUSE = "duplicate_clause"
    UNSIGNED_DOCUMENT = "unsigned_document"
    ILLEGIBLE_PAGE = "illegible_page"
    OUTDATED_REFERENCE = "outdated_reference"
    INCOMPLETE_PROCEDURE = "incomplete_procedure"
    POLICY_VIOLATION = "policy_violation"
    FORMATTING_DEFECT = "formatting_defect"
    OTHER = "other"


# Finding types that assert something IS false. None of them may rest on `missing` claims alone:
# absence of evidence is not proof of falsehood, and this set is what makes that checkable.
ASSERTS_FALSEHOOD: Final[frozenset[FindingType]] = frozenset(
    {
        FindingType.CONTRADICTION,
        FindingType.UNSUPPORTED_STATEMENT,
        FindingType.INCONSISTENT_AMOUNT,
        FindingType.INCONSISTENT_DATE,
        FindingType.EXPIRED_VALIDITY,
        FindingType.OUTDATED_REFERENCE,
        FindingType.POLICY_VIOLATION,
    }
)


class FindingStatus(StrEnum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"
    FALSE_POSITIVE = "false_positive"


# Reaching these states is a human decision, so it needs a review record as proof.
CLOSED_FINDING_STATUSES: Final[frozenset[FindingStatus]] = frozenset(
    {FindingStatus.RESOLVED, FindingStatus.DISMISSED, FindingStatus.FALSE_POSITIVE}
)


class DetectedBy(StrEnum):
    AUDITOR = "auditor"
    VERIFIER = "verifier"
    ANALYZER = "analyzer"
    HUMAN = "human"
    RULE = "rule"


# --------------------------------------------------------------------------- envelope


class AgentLimits(BaseModel):
    """Imposed by the orchestrator, read-only to the agent. Mirrors `$defs/limits` exactly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_output_tokens: int = Field(ge=1)
    timeout_seconds: int = Field(ge=1)
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_tool_calls: int | None = Field(default=None, ge=0)
    max_cost_micros: int | None = Field(default=None, ge=0)

    def log_fields(self) -> dict[str, object]:
        return {
            "max_output_tokens": self.max_output_tokens,
            "timeout_seconds": self.timeout_seconds,
            "max_input_tokens": self.max_input_tokens,
            "max_tool_calls": self.max_tool_calls,
            "max_cost_micros": self.max_cost_micros,
        }


class AgentUsage(BaseModel):
    """The whole of what an LLM trace may carry. There is no field here for content."""

    model_config = ConfigDict(frozen=True, extra="forbid", protected_namespaces=())

    duration_ms: int = Field(ge=0)
    model_id: str | None = Field(default=None, max_length=128)
    provider: str | None = Field(default=None, max_length=64)
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)
    tool_calls: int | None = Field(default=None, ge=0)
    cost_micros: int | None = Field(default=None, ge=0)
    retries: int | None = Field(default=None, ge=0)

    def log_fields(self) -> dict[str, object]:
        return {key: value for key, value in self.model_dump().items() if value is not None}


class AgentOutcome(BaseModel):
    """How a step ended. `refused` is a first-class result, not a failure to hide."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: OutcomeStatus
    usage: AgentUsage
    error_code: str | None = Field(default=None, max_length=64)
    reason_key: str | None = Field(default=None, max_length=128)
    needs_review: bool = False

    @field_validator("reason_key")
    @classmethod
    def _reason_key_shape(cls, value: str | None) -> str | None:
        if value is not None and not _REASON_KEY_RE.match(value):
            raise ValueError("reason_key must be a lowercase dotted catalogue key")
        return value

    @model_validator(mode="after")
    def _non_ok_explains_itself(self) -> AgentOutcome:
        if self.status is not OutcomeStatus.OK and not self.reason_key:
            raise FieldInvariantError(
                "a partial, refused or failed outcome must carry a reason_key",
                status=self.status.value,
            )
        return self

    @property
    def is_ok(self) -> bool:
        return self.status is OutcomeStatus.OK

    def raising_review(self) -> AgentOutcome:
        """Raise the review flag. There is deliberately no method that lowers it."""
        if self.needs_review:
            return self
        return self.model_copy(update={"needs_review": True})

    def log_fields(self) -> dict[str, object]:
        fields: dict[str, object] = {
            "status": self.status.value,
            "needs_review": self.needs_review,
            "usage": self.usage.log_fields(),
        }
        if self.error_code:
            fields["error_code"] = self.error_code
        if self.reason_key:
            fields["reason_key"] = self.reason_key
        return fields


class DocumentRef(BaseModel):
    """Which exact version is in scope. No filename: the submitted name is personal data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1, max_length=64)
    version_id: str = Field(min_length=1, max_length=64)
    source_hash: str

    @field_validator("source_hash")
    @classmethod
    def _hash_shape(cls, value: str) -> str:
        if not _SOURCE_HASH_RE.match(value):
            raise ValueError("source_hash must be 'sha256:' followed by 64 lowercase hex digits")
        return value


class AgentInvocation(BaseModel):
    """Identity, plan position, attempt and the imposed limits. No content travels here."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identity: RequestContext
    plan_id: str = Field(min_length=1, max_length=64)
    step_id: str = Field(max_length=64)
    attempt: int = Field(ge=1)
    limits: AgentLimits
    workflow_id: str | None = Field(default=None, max_length=64)
    workflow_version: str | None = None
    locale: str | None = None

    @field_validator("step_id")
    @classmethod
    def _step_id_shape(cls, value: str) -> str:
        if not _STEP_ID_RE.match(value):
            raise ValueError("step_id must match ^[a-z0-9_-]+$")
        return value

    @field_validator("workflow_version")
    @classmethod
    def _version_shape(cls, value: str | None) -> str | None:
        if value is not None and not _SEMVER_RE.match(value):
            raise ValueError("workflow_version must be MAJOR.MINOR.PATCH")
        return value

    def log_fields(self) -> dict[str, object]:
        """Identifiers only; `identity.log_fields()` omits user_id, which may be an email."""
        fields = dict(self.identity.log_fields())
        fields |= {
            "plan_id": self.plan_id,
            "step_id": self.step_id,
            "attempt": self.attempt,
            "limits": self.limits.log_fields(),
        }
        if self.workflow_id:
            fields["workflow_id"] = self.workflow_id
        if self.workflow_version:
            fields["workflow_version"] = self.workflow_version
        return fields


# ------------------------------------------------------------------------------ claims


def require_provenance(
    citations: Sequence[Provenance],
    *,
    what: str,
    identifier: str = "",
) -> tuple[Provenance, ...]:
    """Every citation must resolve to (version, hash, page, block). Hard error, never a warning."""
    if not citations:
        raise ProvenanceError(f"{what} carries no citation", identifier=identifier, what=what)
    for citation in citations:
        complete = all(
            bool(str(getattr(citation, attribute, "")).strip())
            for attribute in ("document_id", "version_id", "content_hash", "block_id")
        )
        page = getattr(citation, "page", 0)
        if not complete or not isinstance(page, int) or page < 1:
            raise ProvenanceError(
                f"{what} cites a location that cannot be resolved",
                identifier=identifier,
                what=what,
            )
    return tuple(citations)


def citation_key(provenance: Provenance) -> tuple[str, str, int, str, str]:
    """Total order on a citation: document, version, page, block, then content hash."""
    return (
        str(provenance.document_id),
        str(provenance.version_id),
        int(provenance.page),
        str(provenance.block_id),
        str(provenance.content_hash),
    )


def dedupe_citations(citations: Iterable[Provenance]) -> tuple[Provenance, ...]:
    """Deterministically ordered, deduplicated citations, so two runs cite identically."""
    unique: dict[tuple[str, str, int, str, str], Provenance] = {}
    for citation in citations:
        unique.setdefault(citation_key(citation), citation)
    return tuple(unique[key] for key in sorted(unique))


class Claim(BaseModel):
    """One atomic, checkable statement. Provenance is mandatory in every case, including missing.

    A null `value` is treated as absent: a claim whose normalised value is null carries no
    information, so the schema's "no value when missing" rule and "value is None" coincide.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_id: str = Field(min_length=1, max_length=64)
    field_key: str = Field(max_length=128)
    support: ClaimSupport
    citations: tuple[Provenance, ...]
    confidence: float = Field(ge=0.0, le=1.0)
    produced_by: ProducedBy
    # Document-derived prose and values: personal data. Stored and rendered, never logged.
    statement: str | None = Field(default=None, max_length=2000, repr=False)
    value: str | float | bool | None = Field(default=None, repr=False)
    unit: str | None = Field(default=None, max_length=32)
    language: str | None = None
    inference_basis: str | None = Field(default=None, max_length=64)
    premise_claim_ids: tuple[str, ...] = ()
    missing_reason: MissingReason | None = None
    verification: Verification = Verification.UNVERIFIED
    sensitivity: Sensitivity | None = None
    created_at: datetime | None = None

    @field_validator("field_key")
    @classmethod
    def _field_key_shape(cls, value: str) -> str:
        if not _FIELD_KEY_RE.match(value):
            raise ValueError("field_key must match ^[a-z0-9_.]+$")
        return value

    @field_validator("citations")
    @classmethod
    def _at_least_one_citation(cls, value: tuple[Provenance, ...]) -> tuple[Provenance, ...]:
        if not value:
            raise ProvenanceError("a claim must carry at least one citation")
        if len(value) > 32:
            raise ValueError("a claim may carry at most 32 citations")
        return value

    @field_validator("premise_claim_ids")
    @classmethod
    def _premises_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("premise_claim_ids must be unique")
        return value

    @model_validator(mode="after")
    def _support_invariants(self) -> Claim:
        # FieldInvariantError, not ValueError: a pydantic ValidationError echoes the rejected
        # input, which would put document prose into a traceback.
        statement = (self.statement or "").strip()
        if self.support is ClaimSupport.EXTRACTED:
            if not statement:
                raise FieldInvariantError(
                    "an extracted claim must carry its statement", claim_id=self.claim_id
                )
            self._forbid("extracted", ("inference_basis", "premise_claim_ids", "missing_reason"))
        elif self.support is ClaimSupport.INFERRED:
            if not statement:
                raise FieldInvariantError(
                    "an inferred claim must carry its statement", claim_id=self.claim_id
                )
            if not self.inference_basis:
                raise FieldInvariantError(
                    "an inferred claim must name the rule it rests on", claim_id=self.claim_id
                )
            self._forbid("inferred", ("missing_reason",))
        else:
            if self.missing_reason is None:
                raise FieldInvariantError(
                    "a missing claim must say why it is missing", claim_id=self.claim_id
                )
            self._forbid("missing", ("statement", "value", "inference_basis"))
        return self

    def _forbid(self, support: str, attributes: Sequence[str]) -> None:
        for attribute in attributes:
            if getattr(self, attribute):
                raise FieldInvariantError(
                    f"a {support} claim must not carry {attribute}", claim_id=self.claim_id
                )

    @property
    def is_certain(self) -> bool:
        """Only a verbatim extraction that nothing has demoted may be presented as certain."""
        return self.support is ClaimSupport.EXTRACTED and self.verification in (
            Verification.UNVERIFIED,
            Verification.SUPPORTED,
        )

    def demoted_to(self, verdict: Verification) -> Claim:
        """Apply a verdict. Demotion only: the stronger of the two is never chosen."""
        resolved = verdict if verdict.rank < self.verification.rank else self.verification
        if resolved is self.verification:
            return self
        return self.model_copy(update={"verification": resolved})

    def log_fields(self) -> dict[str, object]:
        """No statement, no value, no unit: all three can carry document content."""
        first = self.citations[0]
        return {
            "claim_id": self.claim_id,
            "field_key": self.field_key,
            "support": self.support.value,
            "missing_reason": None if self.missing_reason is None else self.missing_reason.value,
            "inference_basis": self.inference_basis,
            "verification": self.verification.value,
            "confidence": round(self.confidence, 4),
            "produced_by": self.produced_by.value,
            "citation_count": len(self.citations),
            "document_id": first.document_id,
            "version_id": first.version_id,
            "page": first.page,
        }


class Finding(BaseModel):
    """A typed problem with mandatory evidence. An agent never closes its own finding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    finding_id: str = Field(min_length=1, max_length=64)
    type: FindingType
    severity: Severity
    status: FindingStatus
    summary_key: str = Field(max_length=128)
    evidence: tuple[Provenance, ...]
    confidence: float = Field(ge=0.0, le=1.0)
    detected_by: DetectedBy
    detected_at: datetime
    # Derived from the document, or written by a reviewer: personal data either way.
    summary: str | None = Field(default=None, max_length=1000, repr=False)
    resolution_note: str | None = Field(default=None, max_length=1000, repr=False)
    claim_ids: tuple[str, ...] = ()
    resolution_key: str | None = Field(default=None, max_length=128)
    requires_human_review: bool = False
    review_record_id: str | None = Field(default=None, max_length=64)
    resolved_at: datetime | None = None

    @field_validator("summary_key", "resolution_key")
    @classmethod
    def _catalogue_key(cls, value: str | None) -> str | None:
        if value is not None and not _REASON_KEY_RE.match(value):
            raise ValueError("catalogue keys must match ^[a-z0-9._]+$")
        return value

    @field_validator("evidence")
    @classmethod
    def _evidence_present(cls, value: tuple[Provenance, ...]) -> tuple[Provenance, ...]:
        if not value:
            raise ProvenanceError("a finding must point at a page and a block to be contestable")
        if len(value) > 32:
            raise ValueError("a finding may carry at most 32 evidence locations")
        return value

    @field_validator("claim_ids")
    @classmethod
    def _claim_ids_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("claim_ids must be unique")
        return value

    @model_validator(mode="after")
    def _closing_needs_a_human(self) -> Finding:
        if self.status in CLOSED_FINDING_STATUSES and not self.review_record_id:
            raise FieldInvariantError(
                "a finding can only be closed with a human review record",
                finding_id=self.finding_id,
                status=self.status.value,
            )
        return self

    def log_fields(self) -> dict[str, object]:
        """No summary, no resolution_note: both may carry document content."""
        return {
            "finding_id": self.finding_id,
            "type": self.type.value,
            "severity": self.severity.value,
            "status": self.status.value,
            "summary_key": self.summary_key,
            "resolution_key": self.resolution_key,
            "requires_human_review": self.requires_human_review,
            "confidence": round(self.confidence, 4),
            "detected_by": self.detected_by.value,
            "evidence_count": len(self.evidence),
            "claim_count": len(self.claim_ids),
        }


class IRBlock(BaseModel):
    """One Document IR block as an agent sees it: citable text plus its OCR quality flag."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provenance: Provenance
    text: str = Field(repr=False)  # document content: never logged, never on the bus
    token_count: int = Field(ge=0)
    needs_review: bool = False  # doubtful OCR: a claim drawn from here is never certain

    @field_validator("text")
    @classmethod
    def _text_present(cls, value: str) -> str:
        if not value.strip():
            raise FieldInvariantError("an IR block must carry text")
        return value

    def log_fields(self) -> dict[str, object]:
        return {
            "document_id": self.provenance.document_id,
            "version_id": self.provenance.version_id,
            "page": self.provenance.page,
            "block_id": self.provenance.block_id,
            "token_count": self.token_count,
            "needs_review": self.needs_review,
        }


# --------------------------------------------------------------------------- contracts


class ContractLimits(BaseModel):
    """The ceiling a role may never exceed, plus its stop condition. Declared in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_output_tokens: int = Field(ge=1)
    timeout_seconds: int = Field(ge=1)
    max_attempts: int = Field(ge=1, le=5)
    stop_condition_key: str = Field(max_length=128)
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_tool_calls: int = Field(default=0, ge=0)
    max_cost_micros: int | None = Field(default=None, ge=0)

    @field_validator("stop_condition_key")
    @classmethod
    def _stop_condition_shape(cls, value: str) -> str:
        if not _REASON_KEY_RE.match(value):
            raise ValueError("stop_condition_key must match ^[a-z0-9._]+$")
        return value


class AgentContract(BaseModel):
    """The five mandatory fields. A contract missing any of them cannot be registered."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    role: AgentRole
    mission_key: str = Field(max_length=128)
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    tools: frozenset[str]
    limits: ContractLimits

    @field_validator("mission_key")
    @classmethod
    def _mission_shape(cls, value: str) -> str:
        if not _REASON_KEY_RE.match(value):
            raise AgentContractError("mission_key must be a lowercase dotted catalogue key")
        return value

    @field_validator("tools")
    @classmethod
    def _tool_names(cls, value: frozenset[str]) -> frozenset[str]:
        for name in value:
            if not _TOOL_NAME_RE.match(name):
                raise AgentContractError("tool names must match ^[a-z0-9_.]+$", tool=name)
        return value

    @model_validator(mode="after")
    def _tool_budget_matches_allowlist(self) -> AgentContract:
        # An allowlist with no call budget is a tool the agent can never use; a budget with no
        # allowlist is a budget for nothing. Either way the declaration is a mistake.
        if self.tools and self.limits.max_tool_calls == 0:
            raise AgentContractError(
                "a role with an allowlist needs a non-zero max_tool_calls",
                role=self.role.value,
            )
        if not self.tools and self.limits.max_tool_calls:
            raise AgentContractError(
                "a role with no allowlist must have max_tool_calls = 0",
                role=self.role.value,
            )
        return self

    def allows(self, tool_name: str) -> bool:
        return tool_name in self.tools

    def clamp(self, requested: AgentLimits) -> AgentLimits:
        """Elementwise min with the ceiling. Nothing here can raise a limit, by construction."""
        ceiling = self.limits
        requested_calls = (
            ceiling.max_tool_calls if requested.max_tool_calls is None else requested.max_tool_calls
        )
        return AgentLimits(
            max_output_tokens=min(requested.max_output_tokens, ceiling.max_output_tokens),
            timeout_seconds=min(requested.timeout_seconds, ceiling.timeout_seconds),
            max_input_tokens=_min_optional(requested.max_input_tokens, ceiling.max_input_tokens),
            max_tool_calls=min(requested_calls, ceiling.max_tool_calls),
            max_cost_micros=_min_optional(requested.max_cost_micros, ceiling.max_cost_micros),
        )

    def log_fields(self) -> dict[str, object]:
        return {
            "role": self.role.value,
            "mission_key": self.mission_key,
            "tool_count": len(self.tools),
            "max_attempts": self.limits.max_attempts,
            "timeout_seconds": self.limits.timeout_seconds,
            "stop_condition_key": self.limits.stop_condition_key,
        }


def _min_optional(requested: int | None, ceiling: int | None) -> int | None:
    """None means unset. A ceiling always wins; an unset ceiling leaves the request alone."""
    if ceiling is None:
        return requested
    if requested is None:
        return ceiling
    return min(requested, ceiling)


class AgentRegistry:
    """Role -> contract. Registration refuses an incomplete contract, lookup an absent one."""

    def __init__(self) -> None:
        self._contracts: dict[AgentRole, AgentContract] = {}

    def register(self, contract: AgentContract) -> AgentContract:
        if contract.role in self._contracts:
            raise AgentContractError(
                "a contract is already registered for this role", role=contract.role.value
            )
        self._contracts[contract.role] = contract
        return contract

    def get(self, role: AgentRole) -> AgentContract:
        try:
            return self._contracts[role]
        except KeyError:
            # Fail closed: an unregistered role has no mission, no allowlist and no budget.
            raise AgentContractError("no contract registered for role", role=role.value) from None

    def roles(self) -> tuple[AgentRole, ...]:
        return tuple(sorted(self._contracts))

    def __contains__(self, role: object) -> bool:
        return role in self._contracts


REGISTRY: Final[AgentRegistry] = AgentRegistry()


def register_agent(contract: AgentContract) -> AgentContract:
    """Register on the process-wide registry. Called once per agent module at import time."""
    return REGISTRY.register(contract)


def get_contract(role: AgentRole) -> AgentContract:
    return REGISTRY.get(role)


# -------------------------------------------------------------------------- invariants


def resolve_review(*, policy_requires: bool, agent_raised: bool) -> bool:
    """Review is a floor, never a ceiling: an agent may raise it and can never lower it."""
    return policy_requires or agent_raised


def require_cited_claims(claims: Sequence[Claim]) -> tuple[Claim, ...]:
    """Re-check provenance on a claim set built dynamically, before it leaves the agent."""
    for claim in claims:
        require_provenance(claim.citations, what="claim", identifier=claim.claim_id)
    return tuple(claims)


def assert_absence_is_not_falsehood(
    findings: Sequence[Finding],
    claims: Sequence[Claim],
) -> None:
    """A finding that asserts falsity may not rest only on `missing` claims."""
    support_by_id = {claim.claim_id: claim.support for claim in claims}
    for finding in findings:
        if finding.type not in ASSERTS_FALSEHOOD or not finding.claim_ids:
            continue
        known = [
            support_by_id[claim_id] for claim_id in finding.claim_ids if claim_id in support_by_id
        ]
        if known and all(support is ClaimSupport.MISSING for support in known):
            raise AgentOutputError(
                "absence of evidence cannot become proof of falsehood",
                finding_id=finding.finding_id,
                finding_type=finding.type.value,
                claim_count=len(finding.claim_ids),
            )


def assert_citations_are_supplied(
    citations: Sequence[Provenance],
    allowed: Iterable[Provenance],
    *,
    identifier: str = "",
) -> None:
    """Every citation must name a location that was actually supplied to the agent."""
    permitted = {citation_key(citation) for citation in allowed}
    for citation in citations:
        if citation_key(citation) not in permitted:
            # Fail closed on a fabricated citation: the whole output is untrustworthy, and
            # silently dropping the citation would hide the fabrication from the reviewer.
            raise AgentOutputError(
                "output cites a location that was never supplied", identifier=identifier
            )


def coverage_is_complete(
    *,
    requested: int,
    extracted: int,
    inferred: int,
    missing: int,
) -> None:
    """Every requested field key must be accounted for. A silent omission is a hard error."""
    if extracted + inferred + missing != requested:
        raise AgentOutputError(
            "coverage does not account for every requested field key",
            requested=requested,
            accounted=extracted + inferred + missing,
        )


def contract_log_fields(contract: AgentContract, invocation: AgentInvocation) -> dict[str, object]:
    """The standard identifier-only log preamble for every agent event."""
    fields: Mapping[str, object] = invocation.log_fields()
    return dict(fields) | {"agent": contract.role.value, "mission_key": contract.mission_key}


__all__ = [
    "ASSERTS_FALSEHOOD",
    "CLOSED_FINDING_STATUSES",
    "REGISTRY",
    "AgentContract",
    "AgentInvocation",
    "AgentLimits",
    "AgentOutcome",
    "AgentRegistry",
    "AgentRole",
    "AgentUsage",
    "Claim",
    "ClaimSupport",
    "ContractLimits",
    "DetectedBy",
    "DocumentRef",
    "Finding",
    "FindingStatus",
    "FindingType",
    "IRBlock",
    "MissingReason",
    "OutcomeStatus",
    "ProducedBy",
    "Severity",
    "Verification",
    "assert_absence_is_not_falsehood",
    "assert_citations_are_supplied",
    "citation_key",
    "contract_log_fields",
    "coverage_is_complete",
    "dedupe_citations",
    "get_contract",
    "register_agent",
    "require_cited_claims",
    "require_provenance",
    "resolve_review",
]
