"""Auditor Agent: check claims against a named ruleset and against each other.

The ruleset is identified, never supplied. Accepting inline rules would let whoever controls the
payload decide what counts as compliant, so an unknown `ruleset_id` or a version mismatch is a
refusal rather than a best effort.

The hard rule of this agent: **absence of evidence is not proof of falsehood**. A `missing`
claim can produce a `missing_mandatory_field` finding — "we looked here and found nothing" — and
nothing else. Every finding that asserts falsity is checked against its claims before the output
leaves, and an output that breaks the rule is refused, not downgraded.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Final

from docagent_shared.evidence import EvidencePack, Provenance
from docagent_shared.ports import ClockPort
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .base.contract import (
    AgentContract,
    AgentInvocation,
    AgentOutcome,
    AgentRole,
    Claim,
    ClaimSupport,
    ContractLimits,
    DetectedBy,
    DocumentRef,
    Finding,
    FindingStatus,
    FindingType,
    Severity,
    Verification,
    assert_absence_is_not_falsehood,
    dedupe_citations,
    register_agent,
)
from .base.errors import AgentOutputError
from .base.runtime import AgentRunContext, refusal, success
from .base.tools import ToolCall, ToolSpec

_SEMVER_RE: Final[re.Pattern[str]] = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_RULESET_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9._-]+$")
_FIELD_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.]+$")
_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")

# Severity at or above this raises the review flag. The flag can only be raised: policy decides
# when review is mandatory and no auditor output removes it.
REVIEW_SEVERITY_FLOOR: Final[Severity] = Severity.HIGH

REASON_UNKNOWN_RULESET: Final[str] = "auditor.unknown_ruleset"
REASON_VERSION_MISMATCH: Final[str] = "auditor.ruleset_version_mismatch"
REASON_FINDINGS_RAISED: Final[str] = "auditor.findings_require_review"


class RulesetRef(BaseModel):
    """Reference to a registered ruleset. No rule bodies here, by design."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ruleset_id: str = Field(max_length=64)
    version: str

    # Absent means the whole ruleset; a subset is named, never described.
    rule_keys: tuple[str, ...] = ()

    @field_validator("ruleset_id")
    @classmethod
    def _id_shape(cls, value: str) -> str:
        if not _RULESET_ID_RE.match(value):
            raise ValueError("ruleset_id must match ^[a-z0-9._-]+$")
        return value

    @field_validator("version")
    @classmethod
    def _version_shape(cls, value: str) -> str:
        if not _SEMVER_RE.match(value):
            raise ValueError("ruleset version must be MAJOR.MINOR.PATCH")
        return value

    @field_validator("rule_keys")
    @classmethod
    def _keys_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("rule_keys must be unique")
        return value


class AuditorInput(BaseModel):
    """Claims arrive with their provenance attached, so every finding can point at a block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    invocation: AgentInvocation
    claims: tuple[Claim, ...]
    ruleset: RulesetRef
    documents: tuple[DocumentRef, ...] = ()
    evidence_pack: EvidencePack | None = None
    mandatory_field_keys: tuple[str, ...] = ()
    severity_floor: Severity = Severity.INFO

    @field_validator("claims")
    @classmethod
    def _claims_present(cls, value: tuple[Claim, ...]) -> tuple[Claim, ...]:
        if not value:
            raise ValueError("an audit needs at least one claim to check")
        if len(value) > 500:
            raise ValueError("an audit is capped at 500 claims per invocation")
        return value

    @field_validator("mandatory_field_keys")
    @classmethod
    def _mandatory_valid(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("mandatory_field_keys must be unique")
        for key in value:
            if not _FIELD_KEY_RE.match(key):
                raise ValueError("every mandatory field key must match ^[a-z0-9_.]+$")
        return value


class AuditSummary(BaseModel):
    """Both counters are required: no findings with no checks is an audit that did not happen."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    checks_run: int = Field(ge=0)
    checks_skipped: int = Field(ge=0)  # a skipped check is disclosed, never counted as passed
    critical: int = Field(default=0, ge=0)
    high: int = Field(default=0, ge=0)
    medium: int = Field(default=0, ge=0)
    low: int = Field(default=0, ge=0)
    info: int = Field(default=0, ge=0)
    claims_without_support: int = Field(default=0, ge=0)
    skipped_rule_keys: tuple[str, ...] = ()

    def log_fields(self) -> dict[str, object]:
        return dict(self.model_dump())


class AuditorOutput(BaseModel):
    """Typed findings, each with evidence. The review flag is a floor, never a ceiling."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    findings: tuple[Finding, ...]
    summary: AuditSummary
    requires_human_review: bool
    outcome: AgentOutcome

    @model_validator(mode="after")
    def _review_flag_is_not_lowered(self) -> AuditorOutput:
        if any(finding.requires_human_review for finding in self.findings):
            if not self.requires_human_review:
                raise ValueError("a finding demanding review cannot leave the flag down")
        if self.requires_human_review and not self.outcome.needs_review:
            # The outcome is what the orchestrator reads; the two must not disagree.
            raise ValueError("requires_human_review must be reflected in the outcome")
        return self

    def by_severity(self, severity: Severity) -> tuple[Finding, ...]:
        return tuple(finding for finding in self.findings if finding.severity is severity)

    def log_fields(self) -> dict[str, object]:
        return {
            "finding_count": len(self.findings),
            "requires_human_review": self.requires_human_review,
            **self.summary.log_fields(),
            **self.outcome.log_fields(),
        }


class RulesetDefinition(BaseModel):
    """What the server knows about a ruleset: its version and the rules it actually contains."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ruleset_id: str
    version: str
    rule_keys: frozenset[str]


# Each rule reads claims and returns findings. Deterministic, no model call, no network: these
# are the checks that must hold whether or not an LLM is available.
RuleFn = Callable[["RuleInput"], Sequence[Finding]]


class RuleInput(BaseModel):
    """What one rule sees. Enough to point at a block, and nothing it could act on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: tuple[Claim, ...]
    mandatory_field_keys: tuple[str, ...]
    step_id: str
    detected_at: object  # datetime from the injected ClockPort

    def claims_for(self, field_key: str) -> tuple[Claim, ...]:
        return tuple(claim for claim in self.claims if claim.field_key == field_key)


def _finding(
    rule: RuleInput,
    *,
    index: int,
    finding_type: FindingType,
    severity: Severity,
    summary_key: str,
    evidence: Sequence[Provenance],
    claim_ids: Sequence[str],
    confidence: float,
    resolution_key: str | None = None,
) -> Finding:
    return Finding(
        finding_id=f"{rule.step_id}-f{index:03d}",
        type=finding_type,
        severity=severity,
        # Always open: an agent raises a finding and never closes its own.
        status=FindingStatus.OPEN,
        summary_key=summary_key,
        evidence=dedupe_citations(evidence)[:32],
        claim_ids=tuple(dict.fromkeys(claim_ids)),
        resolution_key=resolution_key,
        requires_human_review=severity.rank >= REVIEW_SEVERITY_FLOOR.rank,
        confidence=confidence,
        detected_by=DetectedBy.AUDITOR,
        detected_at=rule.detected_at,  # type: ignore[arg-type]
    )


def _rule_mandatory_fields(rule: RuleInput) -> Sequence[Finding]:
    """A mandatory key that came back missing. The one finding a `missing` claim may produce."""
    findings: list[Finding] = []
    for index, key in enumerate(rule.mandatory_field_keys, start=1):
        candidates = rule.claims_for(key)
        absent = [c for c in candidates if c.support is ClaimSupport.MISSING]
        if not candidates or len(absent) == len(candidates):
            evidence = tuple(c.citations[0] for c in absent) or tuple(
                claim.citations[0] for claim in rule.claims[:1]
            )
            findings.append(
                _finding(
                    rule,
                    index=index,
                    # Deliberately NOT a contradiction: the field was looked for and not found,
                    # which says nothing about whether its value is false.
                    finding_type=FindingType.MISSING_MANDATORY_FIELD,
                    severity=Severity.HIGH,
                    summary_key="finding.mandatory_field_absent",
                    evidence=evidence,
                    claim_ids=[c.claim_id for c in absent],
                    confidence=1.0,
                    resolution_key="resolution.supply_mandatory_field",
                )
            )
    return findings


def _rule_unsupported_statements(rule: RuleInput) -> Sequence[Finding]:
    """A claim a verifier already demoted. Rests on a judged claim, never on an absent one."""
    findings: list[Finding] = []
    demoted = [
        claim
        for claim in rule.claims
        if claim.verification in (Verification.UNSUPPORTED, Verification.CONTRADICTED)
        and claim.support is not ClaimSupport.MISSING
    ]
    for index, claim in enumerate(demoted, start=100):
        findings.append(
            _finding(
                rule,
                index=index,
                finding_type=FindingType.UNSUPPORTED_STATEMENT,
                severity=Severity.HIGH
                if claim.verification is Verification.CONTRADICTED
                else Severity.MEDIUM,
                summary_key="finding.statement_not_supported",
                evidence=claim.citations,
                claim_ids=[claim.claim_id],
                confidence=claim.confidence,
                resolution_key="resolution.recheck_against_source",
            )
        )
    return findings


def _numeric(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _rule_numeric_consistency(rule: RuleInput) -> Sequence[Finding]:
    """Two extracted claims on the same key with different numbers. Both are present evidence."""
    findings: list[Finding] = []
    by_key: dict[str, list[Claim]] = {}
    for claim in rule.claims:
        if claim.support is ClaimSupport.MISSING or _numeric(claim.value) is None:
            continue
        by_key.setdefault(claim.field_key, []).append(claim)
    for index, (key, group) in enumerate(sorted(by_key.items()), start=200):
        values = {_numeric(claim.value) for claim in group}
        if len(values) > 1:
            findings.append(
                _finding(
                    rule,
                    index=index,
                    finding_type=FindingType.INCONSISTENT_AMOUNT,
                    severity=Severity.HIGH,
                    summary_key="finding.amounts_disagree",
                    evidence=[citation for claim in group for citation in claim.citations],
                    claim_ids=[claim.claim_id for claim in group],
                    confidence=1.0,
                    resolution_key="resolution.reconcile_amounts",
                )
            )
            del key
    return findings


def _iso_date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = _ISO_DATE_RE.match(value.strip())
    return match.group(0) if match else None


def _rule_date_consistency(rule: RuleInput) -> Sequence[Finding]:
    """Same key, two different dates, both extracted. A present-evidence contradiction."""
    findings: list[Finding] = []
    by_key: dict[str, list[Claim]] = {}
    for claim in rule.claims:
        if claim.support is ClaimSupport.MISSING or _iso_date(claim.value) is None:
            continue
        by_key.setdefault(claim.field_key, []).append(claim)
    for index, (_, group) in enumerate(sorted(by_key.items()), start=300):
        dates = {_iso_date(claim.value) for claim in group}
        if len(dates) > 1:
            findings.append(
                _finding(
                    rule,
                    index=index,
                    finding_type=FindingType.INCONSISTENT_DATE,
                    severity=Severity.MEDIUM,
                    summary_key="finding.dates_disagree",
                    evidence=[citation for claim in group for citation in claim.citations],
                    claim_ids=[claim.claim_id for claim in group],
                    confidence=1.0,
                    resolution_key="resolution.reconcile_dates",
                )
            )
    return findings


def _rule_inference_disclosure(rule: RuleInput) -> Sequence[Finding]:
    """Informational: an inference is shown as an inference, so the UI can mark it."""
    inferred = [claim for claim in rule.claims if claim.support is ClaimSupport.INFERRED]
    if not inferred:
        return ()
    return (
        _finding(
            rule,
            index=400,
            finding_type=FindingType.OTHER,
            severity=Severity.INFO,
            summary_key="finding.inference_used",
            evidence=[citation for claim in inferred for citation in claim.citations],
            claim_ids=[claim.claim_id for claim in inferred],
            confidence=1.0,
            resolution_key="resolution.label_inference_in_ui",
        ),
    )


# Server-side rule catalogue. A payload names keys from here; it can never add one.
RULES: Final[Mapping[str, RuleFn]] = {
    "mandatory_fields": _rule_mandatory_fields,
    "unsupported_statements": _rule_unsupported_statements,
    "numeric_consistency": _rule_numeric_consistency,
    "date_consistency": _rule_date_consistency,
    "inference_disclosure": _rule_inference_disclosure,
}

BASELINE_RULESET: Final[RulesetDefinition] = RulesetDefinition(
    ruleset_id="baseline",
    version="1.0.0",
    rule_keys=frozenset(RULES),
)

RULESETS: Final[Mapping[str, RulesetDefinition]] = {
    BASELINE_RULESET.ruleset_id: BASELINE_RULESET
}

RULES_LOOKUP: Final[str] = "rules.lookup"

# Strict and narrow: two identifier-shaped strings and nothing else. The broker refuses any
# object schema that does not forbid additional properties, so this is the whole surface.
RULES_LOOKUP_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["ruleset_id", "version"],
    "properties": {
        "ruleset_id": {"type": "string", "pattern": r"^[a-z0-9._-]+$", "maxLength": 64},
        "version": {"type": "string", "pattern": r"^[0-9]+\.[0-9]+\.[0-9]+$"},
    },
}


def rules_lookup_spec(
    rulesets: Mapping[str, RulesetDefinition] = RULESETS,
) -> ToolSpec:
    """The Auditor's only tool: resolve a ruleset id to the rule keys the server knows."""

    def handler(call: ToolCall) -> object:
        definition = rulesets.get(str(call.arguments["ruleset_id"]))
        return None if definition is None else definition.model_dump()

    return ToolSpec(
        name=RULES_LOOKUP,
        roles=frozenset({AgentRole.AUDITOR}),
        arg_schema=RULES_LOOKUP_SCHEMA,
        handler=handler,
        timeout_seconds=5,
    )


def _resolve_ruleset(
    run: AgentRunContext[AuditorInput],
    requested: RulesetRef,
    rulesets: Mapping[str, RulesetDefinition],
) -> RulesetDefinition | None:
    """Through the broker when one is bound, so the allowlist and the audit record are real."""
    if run.tools is None or RULES_LOOKUP not in run.tools.tools:
        return rulesets.get(requested.ruleset_id)
    resolved = run.tools.invoke(
        RULES_LOOKUP,
        {"ruleset_id": requested.ruleset_id, "version": requested.version},
        ctx=run.invocation.identity,
        step_id=run.invocation.step_id,
        budget=run.budget,
    )
    if resolved is None:
        return None
    if not isinstance(resolved, Mapping):
        # A tool result is data; one of the wrong shape is refused, not coerced.
        raise AgentOutputError("rules.lookup returned an unexpected shape")
    return RulesetDefinition.model_validate(dict(resolved))


AUDITOR_CONTRACT: Final[AgentContract] = register_agent(
    AgentContract(
        role=AgentRole.AUDITOR,
        mission_key="agent.auditor.mission",
        input_model=AuditorInput,
        output_model=AuditorOutput,
        # One tool, read-only: resolving a ruleset id to its rule keys. Everything else the
        # Auditor needs is already in its input.
        tools=frozenset({"rules.lookup"}),
        limits=ContractLimits(
            max_output_tokens=4096,
            max_input_tokens=8192,
            timeout_seconds=60,
            max_attempts=2,
            max_tool_calls=2,
            stop_condition_key="agent.auditor.stop.every_selected_rule_run_or_disclosed",
        ),
    )
)


def audit(
    run: AgentRunContext[AuditorInput],
    *,
    clock: ClockPort,
    rulesets: Mapping[str, RulesetDefinition] = RULESETS,
) -> AuditorOutput:
    """Run the selected rules, type every finding, and never turn absence into falsehood."""
    payload = run.payload
    requested = payload.ruleset

    definition = _resolve_ruleset(run, requested, rulesets)
    if definition is None:
        # Fail closed: no ruleset, no corpus of rules to be compliant with.
        run.logger.warn(
            "agent.auditor_unknown_ruleset", **run.log_fields(), ruleset_id=requested.ruleset_id
        )
        return _refused(REASON_UNKNOWN_RULESET)
    if definition.version != requested.version:
        run.logger.warn(
            "agent.auditor_version_mismatch",
            **run.log_fields(),
            ruleset_id=requested.ruleset_id,
            requested_version=requested.version,
            known_version=definition.version,
        )
        return _refused(REASON_VERSION_MISMATCH)

    selected = tuple(requested.rule_keys) or tuple(sorted(definition.rule_keys))
    runnable = [key for key in selected if key in definition.rule_keys and key in RULES]
    skipped = [key for key in selected if key not in runnable]

    rule_input = RuleInput(
        claims=payload.claims,
        mandatory_field_keys=payload.mandatory_field_keys,
        step_id=payload.invocation.step_id,
        detected_at=clock.now(),
    )

    findings: list[Finding] = []
    for key in runnable:
        findings.extend(RULES[key](rule_input))

    # The floor drives escalation only. Nothing below it is dropped: suppressing a low-severity
    # finding would make the audit look cleaner than it is.
    escalated = [f for f in findings if f.severity.rank >= payload.severity_floor.rank]
    ordered = tuple(
        sorted(findings, key=lambda f: (-f.severity.rank, f.type.value, f.finding_id))
    )

    # The invariant this agent exists to protect, re-checked on the way out.
    assert_absence_is_not_falsehood(ordered, payload.claims)

    summary = AuditSummary(
        checks_run=len(runnable),
        checks_skipped=len(skipped),
        critical=sum(1 for f in ordered if f.severity is Severity.CRITICAL),
        high=sum(1 for f in ordered if f.severity is Severity.HIGH),
        medium=sum(1 for f in ordered if f.severity is Severity.MEDIUM),
        low=sum(1 for f in ordered if f.severity is Severity.LOW),
        info=sum(1 for f in ordered if f.severity is Severity.INFO),
        claims_without_support=sum(
            1 for claim in payload.claims if claim.support is ClaimSupport.MISSING
        ),
        skipped_rule_keys=tuple(skipped),
    )
    # Raised here only. The runtime re-applies the policy floor, which can add review but
    # never remove it.
    raised = any(f.requires_human_review for f in ordered)
    outcome = success(needs_review=raised)

    output = AuditorOutput(
        findings=ordered,
        summary=summary,
        requires_human_review=raised,
        outcome=outcome,
    )
    run.logger.info(
        "agent.auditor_done",
        **run.log_fields(),
        **output.log_fields(),
        escalated_count=len(escalated),
    )
    return output


def _refused(reason_key: str) -> AuditorOutput:
    """A refusal still reports both counters: zero checks run, and why."""
    return AuditorOutput(
        findings=(),
        summary=AuditSummary(checks_run=0, checks_skipped=0),
        requires_human_review=False,
        outcome=refusal(reason_key=reason_key),
    )


__all__ = [
    "AUDITOR_CONTRACT",
    "BASELINE_RULESET",
    "REASON_FINDINGS_RAISED",
    "REASON_UNKNOWN_RULESET",
    "REASON_VERSION_MISMATCH",
    "REVIEW_SEVERITY_FLOOR",
    "RULES",
    "RULESETS",
    "AuditSummary",
    "AuditorInput",
    "AuditorOutput",
    "RuleInput",
    "RulesetDefinition",
    "RulesetRef",
    "audit",
]
