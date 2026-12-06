"""The run's outputs, projected into the body of `PUT /internal/v1/runs/{run_id}/outputs`.

The API owns the stored shapes (`services/api/app/jobs/schemas.py`: `Report`, `Analysis`,
`Finding`) and validates this body against them; the shapes are restated in the
`internal_v1.py` docblock. This module is the worker's half: a pure function from the final
supervisor state to that body. Nothing is logged here, and nothing here decides what is true:
it copies what the graph produced and drops nothing silently. An identifier the API would refuse
(a language tag outside `^[a-z]{2}(-[A-Z]{2})?$`) is set to null rather than invented.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from docagent_shared.evidence import Provenance
from docagent_shared.report import Report, SectionStatus

from agents.base.contract import Claim, ClaimSupport, Finding

from .state import SupervisorState

OUTPUTS_VERSION: Final = 1
UNSUPPORTED_BODY_KEY: Final = "report.section.unsupported"
_LANGUAGE: Final[re.Pattern[str]] = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")


def _citation(provenance: Provenance) -> dict[str, object]:
    return provenance.model_dump(mode="json", by_alias=True)


def _language(value: str | None) -> str | None:
    return value if value is not None and _LANGUAGE.match(value) else None


def project_report(report: Report) -> dict[str, object]:
    structure = report.structure
    return {
        "run_id": report.run_id,
        "structure_id": structure.structure_id,
        "template_id": structure.template_id,
        "adapted": list(structure.adapted),
        "generated_at": report.generated_at.isoformat(),
        "sections": [
            {
                "section_id": section.spec.section_id,
                "kind": section.spec.kind.value,
                "title_key": section.spec.title_key,
                "status": section.status.value,
                # Carried so a required section survives the round trip to the export worker,
                # which rebuilds the structure from these sections (export/adapters.py).
                "required": section.spec.required,
                # An unsupported section carries a key, never prose: the gap is the finding.
                "body": None if section.status is SectionStatus.UNSUPPORTED else section.body,
                "body_key": (
                    UNSUPPORTED_BODY_KEY if section.status is SectionStatus.UNSUPPORTED else None
                ),
                "citations": [_citation(citation) for citation in section.citations],
            }
            for section in report.sections
        ],
    }


def project_claim(claim: Claim) -> dict[str, object]:
    body = claim.model_dump(mode="json", by_alias=True)
    body["language"] = _language(claim.language)
    body["citations"] = [_citation(citation) for citation in claim.citations]
    return body


def project_finding(finding: Finding) -> dict[str, object]:
    body = finding.model_dump(mode="json", by_alias=True)
    body["evidence"] = [_citation(citation) for citation in finding.evidence]
    return body


def _coverage(claims: tuple[Claim, ...]) -> dict[str, int]:
    return {
        "requested": len(claims),
        "extracted": sum(1 for c in claims if c.support is ClaimSupport.EXTRACTED),
        "inferred": sum(1 for c in claims if c.support is ClaimSupport.INFERRED),
        "missing": sum(1 for c in claims if c.support is ClaimSupport.MISSING),
    }


def project_outputs(state: SupervisorState) -> Mapping[str, object]:
    """The whole body. `analysis` is present only when the Analyzer ran and produced claims.

    The analysis is dated by the report it fed; with no report there is nothing to date it by
    and nothing a reviewer could approve, so it is left out rather than given a guessed time.
    """
    report = state.report
    analysis: dict[str, object] | None = None
    if state.claims and report is not None:
        analysis = {
            "run_id": str(state.ctx.run_id),
            "claims": [project_claim(claim) for claim in state.claims],
            "coverage": _coverage(state.claims),
            "language": _language(state.subject.language if state.subject else None),
            "generated_at": report.generated_at.isoformat(),
        }
    return {
        "outputs_version": OUTPUTS_VERSION,
        "workflow": state.plan.workflow.value,
        "report": project_report(report) if report is not None else None,
        "analysis": analysis,
        "findings": [project_finding(finding) for finding in state.findings],
    }


__all__ = [
    "OUTPUTS_VERSION",
    "UNSUPPORTED_BODY_KEY",
    "project_claim",
    "project_finding",
    "project_outputs",
    "project_report",
]
