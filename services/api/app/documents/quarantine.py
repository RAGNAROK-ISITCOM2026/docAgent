"""The quarantine gate: the state machine every document passes before anything may read it.

Fail closed, with no override flag anywhere in this module:
  * no antivirus verdict (unavailable, timeout, error, still pending) -> stays quarantined;
  * infected -> rejected;
  * no legal basis and purpose for the document type -> stays quarantined (corpus blocked);
  * unknown or absent sensitivity -> Sensitive, decided before any text can reach a provider.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from docagent_shared import Sensitivity

from .schemas import DocumentState


class AntivirusVerdict(StrEnum):
    CLEAN = "clean"
    INFECTED = "infected"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


# Only one verdict releases a document. Everything else — including a verdict value added later
# that nobody classified — keeps it in quarantine.
_RELEASING: frozenset[AntivirusVerdict] = frozenset({AntivirusVerdict.CLEAN})


class QuarantineReason(StrEnum):
    CLEAN = "clean"
    INFECTED = "infected"
    SCANNER_UNAVAILABLE = "antivirus_unavailable"
    SCAN_PENDING = "scan_pending"
    NO_LEGAL_BASIS = "no_legal_basis"


@dataclass(frozen=True, slots=True)
class GateResult:
    state: DocumentState
    reason: QuarantineReason
    sensitivity: Sensitivity
    released: bool
    # True when an operator must be paged: the platform, not the document, is the problem.
    operational_alert: bool = False

    @property
    def may_publish_ocr_job(self) -> bool:
        """The OCR job is published only after the document has left quarantine."""
        return self.released and self.state is DocumentState.ACCEPTED


def evaluate_gate(
    *,
    verdict: AntivirusVerdict | str | None,
    legal_basis_present: bool,
    declared_sensitivity: object = None,
) -> GateResult:
    """The whole gate in one pure function, so the fail-closed rule is directly testable."""
    sensitivity = Sensitivity.resolve(declared_sensitivity)
    resolved = _resolve_verdict(verdict)

    if resolved is AntivirusVerdict.INFECTED:
        return GateResult(DocumentState.REJECTED, QuarantineReason.INFECTED, sensitivity, False)

    if resolved not in _RELEASING:
        reason = (
            QuarantineReason.SCAN_PENDING
            if resolved is AntivirusVerdict.PENDING
            else QuarantineReason.SCANNER_UNAVAILABLE
        )
        return GateResult(
            DocumentState.QUARANTINED,
            reason,
            sensitivity,
            False,
            operational_alert=reason is QuarantineReason.SCANNER_UNAVAILABLE,
        )

    if not legal_basis_present:
        # Clean bytes are not a legal basis: the corpus stays blocked.
        return GateResult(
            DocumentState.QUARANTINED, QuarantineReason.NO_LEGAL_BASIS, sensitivity, False
        )

    return GateResult(DocumentState.ACCEPTED, QuarantineReason.CLEAN, sensitivity, True)


def _resolve_verdict(verdict: AntivirusVerdict | str | None) -> AntivirusVerdict:
    if isinstance(verdict, AntivirusVerdict):
        return verdict
    if isinstance(verdict, str):
        try:
            return AntivirusVerdict(verdict.strip().lower())
        except ValueError:
            return AntivirusVerdict.UNAVAILABLE
    return AntivirusVerdict.UNAVAILABLE


# Explicit transitions; anything absent here is not a transition, it is a bug.
_TRANSITIONS: dict[DocumentState, frozenset[DocumentState]] = {
    DocumentState.QUARANTINED: frozenset(
        {
            DocumentState.SCANNING,
            DocumentState.ACCEPTED,
            DocumentState.REJECTED,
            DocumentState.ERASED,
        }
    ),
    DocumentState.SCANNING: frozenset(
        {
            DocumentState.QUARANTINED,
            DocumentState.ACCEPTED,
            DocumentState.REJECTED,
            DocumentState.ERASED,
        }
    ),
    DocumentState.ACCEPTED: frozenset(
        {DocumentState.EXTRACTING, DocumentState.REJECTED, DocumentState.ERASED}
    ),
    DocumentState.EXTRACTING: frozenset(
        {
            DocumentState.READY,
            DocumentState.NEEDS_REVIEW,
            DocumentState.REJECTED,
            DocumentState.ERASED,
        }
    ),
    DocumentState.NEEDS_REVIEW: frozenset({DocumentState.READY, DocumentState.ERASED}),
    DocumentState.READY: frozenset({DocumentState.EXTRACTING, DocumentState.ERASED}),
    DocumentState.REJECTED: frozenset({DocumentState.ERASED}),
    DocumentState.ERASED: frozenset(),
}


def may_transition(current: DocumentState, target: DocumentState) -> bool:
    return target in _TRANSITIONS.get(current, frozenset())


__all__ = [
    "AntivirusVerdict",
    "GateResult",
    "QuarantineReason",
    "evaluate_gate",
    "may_transition",
]
