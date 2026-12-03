"""Select the report structure from the subject, then adapt it to the evidence that exists."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import TYPE_CHECKING

from docagent_shared.errors import StructureSelectionError
from docagent_shared.evidence import EvidenceProfile
from docagent_shared.report import ReportStructure
from docagent_shared.subject import Subject

from .adapt import adapt_to_evidence
from .templates import ReportTemplate, get_baseline_template, resolve_template

if TYPE_CHECKING:
    from docagent_shared.ports import LoggerPort

# Security property of this module: structure is a function of the subject (the user's own
# question) and of evidence STATISTICS only. That is why the parameter is EvidenceProfile and
# never EvidencePack — passage text has no path into selection, so a retrieved document can
# never choose the report's shape.

LOW_CONFIDENCE_THRESHOLD = 0.45
LOW_CONFIDENCE_ADAPTATION_ID = "low_confidence_baseline"
LOW_CONFIDENCE_LEVEL = "low_confidence"

_FIELD_SEP = "\x1f"
_ITEM_SEP = "\x1e"
_STRUCTURE_ID_PREFIX = "st-"
_STRUCTURE_ID_HEX = 32

_FORBIDDEN_PROFILE_ATTRS = ("chunks", "text", "passages", "subject")


def select_structure(
    subject: Subject,
    *,
    available: EvidenceProfile,
    logger: LoggerPort,
) -> ReportStructure:
    """Choose a template for the subject, adapt it to `available`, return the ordered outline."""
    _reject_untrusted_input(available)

    if subject.confidence < LOW_CONFIDENCE_THRESHOLD:
        # Too ambiguous to guess a specialised outline: baseline, and say so in `adapted`.
        template = _require_template(get_baseline_template())
        fallback_level: str = LOW_CONFIDENCE_LEVEL
        adapted: tuple[str, ...] = (LOW_CONFIDENCE_ADAPTATION_ID,)
    else:
        template, fallback_level, adapted = _resolve_subject_template(subject)

    sections, evidence_adaptations = adapt_to_evidence(template.sections, available)
    adapted = adapted + evidence_adaptations
    structure_id = compute_structure_id(
        template.template_id,
        tuple(section.section_id for section in sections),
        adapted,
    )

    # Identifiers, counts and codes only. The subject text and its entities are the user's
    # question and are never logged. run_id/correlation_id come from the injected request-scoped
    # logger: the contract signature carries no RequestContext.
    logger.info(
        "structurer.structure_selected",
        structure_id=structure_id,
        template_id=template.template_id,
        fallback_level=fallback_level,
        intent=subject.intent.value,
        domain=subject.domain.value,
        confidence=round(subject.confidence, 3),
        adapted=list(adapted),
        section_count=len(sections),
    )

    return ReportStructure(
        structure_id=structure_id,
        template_id=template.template_id,
        sections=sections,
        intent=subject.intent,
        domain=subject.domain,
        rationale_key=template.rationale_key,
        adapted=adapted,
    )


def compute_structure_id(
    template_id: str,
    section_ids: Sequence[str],
    adapted: Sequence[str],
) -> str:
    """Stable across processes: hashlib, not hash(), which is salted per interpreter."""
    payload = _FIELD_SEP.join(
        (template_id, _ITEM_SEP.join(section_ids), _ITEM_SEP.join(adapted)),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return _STRUCTURE_ID_PREFIX + digest[:_STRUCTURE_ID_HEX]


def _resolve_subject_template(subject: Subject) -> tuple[ReportTemplate, str, tuple[str, ...]]:
    """The registry owns the (intent, domain) -> (intent, GENERAL) -> baseline chain and its level."""
    resolution = resolve_template(subject.intent, subject.domain)
    adapted = () if resolution.adaptation_id is None else (resolution.adaptation_id,)
    return _require_template(resolution.template), resolution.level.value, adapted


def _require_template(template: ReportTemplate | None) -> ReportTemplate:
    if template is None or not template.sections:  # fail closed: no honest structure to emit
        raise StructureSelectionError("no usable report template for this subject")
    return template


def _reject_untrusted_input(available: object) -> None:
    """Only evidence statistics may reach selection — never an EvidencePack or passage text."""
    if not isinstance(available, EvidenceProfile):
        raise StructureSelectionError(
            "select_structure accepts EvidenceProfile statistics only, not evidence content",
        )
    if any(hasattr(available, attr) for attr in _FORBIDDEN_PROFILE_ATTRS):
        raise StructureSelectionError("evidence profile must not carry passage content")
