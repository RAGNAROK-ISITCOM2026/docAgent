"""The report outline catalogue: templates as frozen SectionSpec tuples, validated at import."""

from __future__ import annotations

import re

from docagent_shared.errors import StructureSelectionError
from docagent_shared.report import SectionKind, SectionSpec
from docagent_shared.subject import SubjectDomain, SubjectIntent
from pydantic import BaseModel, ConfigDict, model_validator

# Generation budget. A report is produced on a 4 vCPU / 0 GPU VPS under a per-run token budget,
# so no outline may plan more completion tokens than the pipeline is allowed to spend.
REPORT_TOKEN_CEILING = 5000
SECTION_TOKEN_CAP = 1000

TITLE_KEY_PREFIX = "report.section."  # same prefix adapt.py uses when it re-appends SOURCES
RATIONALE_KEY_PREFIX = "structurer.rationale."
QUERY_KEY_PREFIX = "structurer.query."

SOURCES_SECTION_ID = "sources"

# i18n keys and ids are machine identifiers, never prose: the UI renders FR / AR (RTL) / EN.
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")
ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")

# A section that narrates or cites rather than asserts needs no evidence of its own: the
# executive summary restates cited sections, SOURCES is built from the citations collected.
KINDS_WITHOUT_OWN_EVIDENCE = frozenset({SectionKind.EXECUTIVE_SUMMARY, SectionKind.SOURCES})

# Per-kind default budgets, so a template is a list of sections and not a list of numbers.
_TOKENS: dict[SectionKind, int] = {
    SectionKind.EXECUTIVE_SUMMARY: 400,
    SectionKind.CONTEXT: 450,
    SectionKind.FINDINGS: 900,
    SectionKind.COMPARISON: 900,
    SectionKind.TIMELINE: 700,
    SectionKind.RISKS: 700,
    SectionKind.OBLIGATIONS: 700,
    SectionKind.FIGURES: 600,
    SectionKind.PROCEDURE: 800,
    SectionKind.RECOMMENDATIONS: 500,
    SectionKind.OPEN_QUESTIONS: 350,
    SectionKind.SOURCES: 800,
    SectionKind.APPENDIX: 400,
}


def _spec(
    section_id: str,
    kind: SectionKind,
    *,
    required: bool,
    min_evidence: int,
    query: str | None = None,
    max_tokens: int | None = None,
) -> SectionSpec:
    return SectionSpec(
        section_id=section_id,
        kind=kind,
        title_key=f"{TITLE_KEY_PREFIX}{section_id}",
        required=required,
        min_evidence=min_evidence,
        max_tokens=max_tokens if max_tokens is not None else _TOKENS[kind],
        evidence_query=f"{QUERY_KEY_PREFIX}{query}" if query else None,
    )


def _sources() -> SectionSpec:
    """Provenance is never optional: every template ends here and the section is always required."""
    return _spec(SOURCES_SECTION_ID, SectionKind.SOURCES, required=True, min_evidence=0)


class ReportTemplate(BaseModel):
    """One catalogue entry: an ordered outline chosen from the subject, never from a document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template_id: str
    intent: SubjectIntent
    domain: SubjectDomain
    sections: tuple[SectionSpec, ...]
    rationale_key: str

    @model_validator(mode="after")
    def _invariants(self) -> ReportTemplate:
        tid = self.template_id
        if not KEY_PATTERN.match(tid):
            raise StructureSelectionError(
                "template_id must be a dotted lowercase key", template_id=tid
            )
        if not KEY_PATTERN.match(self.rationale_key):
            raise StructureSelectionError("rationale_key must be an i18n key", template_id=tid)
        if not self.sections:
            raise StructureSelectionError("a template needs at least one section", template_id=tid)

        ids = [section.section_id for section in self.sections]
        if len(set(ids)) != len(ids):
            raise StructureSelectionError(
                "section_id must be unique in a template", template_id=tid
            )

        last = self.sections[-1]
        if last.kind is not SectionKind.SOURCES or not last.required:
            raise StructureSelectionError(
                "SOURCES must be the last section and required", template_id=tid
            )
        if sum(1 for section in self.sections if section.kind is SectionKind.SOURCES) != 1:
            raise StructureSelectionError("exactly one SOURCES section", template_id=tid)

        for section in self.sections:
            sid = section.section_id
            if not ID_PATTERN.match(sid):
                raise StructureSelectionError(
                    "section_id must be lowercase snake_case", template_id=tid, section_id=sid
                )
            if not KEY_PATTERN.match(section.title_key):
                raise StructureSelectionError(
                    "title_key must be an i18n key", template_id=tid, section_id=sid
                )
            if section.evidence_query is not None and not KEY_PATTERN.match(section.evidence_query):
                # Templates carry a query KEY; the per-language text is resolved from the lexicons.
                raise StructureSelectionError(
                    "evidence_query must be a query key", template_id=tid, section_id=sid
                )
            if (
                section.required
                and section.kind not in KINDS_WITHOUT_OWN_EVIDENCE
                and section.min_evidence < 1
            ):
                raise StructureSelectionError(
                    "a required asserting section needs min_evidence >= 1",
                    template_id=tid,
                    section_id=sid,
                )
            if section.max_tokens > SECTION_TOKEN_CAP:
                raise StructureSelectionError(
                    "section max_tokens over cap",
                    template_id=tid,
                    section_id=sid,
                    cap=SECTION_TOKEN_CAP,
                )

        planned = sum(section.max_tokens for section in self.sections)
        if planned > REPORT_TOKEN_CEILING:
            raise StructureSelectionError(
                "template exceeds the report token ceiling",
                template_id=tid,
                planned_tokens=planned,
                ceiling=REPORT_TOKEN_CEILING,
            )
        return self

    @property
    def section_ids(self) -> tuple[str, ...]:
        return tuple(section.section_id for section in self.sections)

    @property
    def planned_tokens(self) -> int:
        return sum(section.max_tokens for section in self.sections)

    def log_fields(self) -> dict[str, object]:
        return {
            "template_id": self.template_id,
            "intent": self.intent.value,
            "domain": self.domain.value,
            "section_count": len(self.sections),
            "planned_tokens": self.planned_tokens,
        }


def _template(
    template_id: str,
    intent: SubjectIntent,
    domain: SubjectDomain,
    rationale: str,
    sections: tuple[SectionSpec, ...],
) -> ReportTemplate:
    return ReportTemplate(
        template_id=template_id,
        intent=intent,
        domain=domain,
        sections=sections,
        rationale_key=f"{RATIONALE_KEY_PREFIX}{rationale}",
    )


# --- The catalogue ------------------------------------------------------------------------
# Every entry below must differ from the baseline for a stated reason (see README.md §3).

# The baseline, and the destination of every failed lookup.
SUMMARIZE_GENERAL = _template(
    "summarize.general.v1",
    SubjectIntent.SUMMARIZE,
    SubjectDomain.GENERAL,
    "summarize_general_baseline",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=True, min_evidence=1),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=2),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=False, min_evidence=1),
        _sources(),
    ),
)

# A legal summary that omits duties and deadlines misleads the reader, so OBLIGATIONS is required.
SUMMARIZE_LEGAL = _template(
    "summarize.legal.v1",
    SubjectIntent.SUMMARIZE,
    SubjectDomain.LEGAL,
    "summarize_legal_obligations_required",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=True, min_evidence=1),
        _spec(
            "obligations",
            SectionKind.OBLIGATIONS,
            required=True,
            min_evidence=1,
            query="legal_obligations",
        ),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=2),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=False, min_evidence=1),
        _sources(),
    ),
)

# COMPARISON carries the answer; it needs >= 2 distinct documents or adapt.py degrades it.
COMPARE_GENERAL = _template(
    "compare.general.v1",
    SubjectIntent.COMPARE,
    SubjectDomain.GENERAL,
    "compare_general_comparison_first",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec(
            "comparison",
            SectionKind.COMPARISON,
            required=True,
            min_evidence=2,
            query="comparison_criteria",
        ),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=1),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=False, min_evidence=1),
        _sources(),
    ),
)

# An audit must state what it could not check: OPEN_QUESTIONS is required so a gap is reported
# rather than silently absent. Absence of evidence is not proof of falsehood.
AUDIT_GENERAL = _template(
    "audit.general.v1",
    SubjectIntent.AUDIT,
    SubjectDomain.GENERAL,
    "audit_general_gaps_reported",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=2),
        _spec("risks", SectionKind.RISKS, required=True, min_evidence=1, query="risk_indicators"),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

# A legal audit is a conformity check against duties, so OBLIGATIONS precedes the findings.
AUDIT_LEGAL = _template(
    "audit.legal.v1",
    SubjectIntent.AUDIT,
    SubjectDomain.LEGAL,
    "audit_legal_conformity_against_obligations",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec(
            "obligations",
            SectionKind.OBLIGATIONS,
            required=True,
            min_evidence=1,
            query="legal_obligations",
        ),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=2),
        _spec("risks", SectionKind.RISKS, required=True, min_evidence=1, query="legal_exposure"),
        _spec("recommendations", SectionKind.RECOMMENDATIONS, required=False, min_evidence=1),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

# A financial audit turns on reconciling amounts, so FIGURES is required and comes first.
AUDIT_FINANCE = _template(
    "audit.finance.v1",
    SubjectIntent.AUDIT,
    SubjectDomain.FINANCE,
    "audit_finance_figures_reconciled",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec(
            "figures",
            SectionKind.FIGURES,
            required=True,
            min_evidence=1,
            query="amounts_and_totals",
        ),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=2),
        _spec(
            "risks", SectionKind.RISKS, required=True, min_evidence=1, query="financial_exposure"
        ),
        _spec("recommendations", SectionKind.RECOMMENDATIONS, required=False, min_evidence=1),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

# An HR audit can affect a person's employment, so the outline carries NO RECOMMENDATIONS
# section: proposing action on a person is the human reviewer's decision, not a generated
# paragraph. OPEN_QUESTIONS is required so what was not verified is stated.
AUDIT_HR = _template(
    "audit.hr.v1",
    SubjectIntent.AUDIT,
    SubjectDomain.HR,
    "audit_hr_no_machine_recommendation",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec(
            "obligations",
            SectionKind.OBLIGATIONS,
            required=True,
            min_evidence=1,
            query="policy_obligations",
        ),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=2),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

# RISKS leads and is required; a risk report with no stated residual question is not a risk report.
RISK_GENERAL = _template(
    "risk.general.v1",
    SubjectIntent.RISK,
    SubjectDomain.GENERAL,
    "risk_general_risks_first",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec("risks", SectionKind.RISKS, required=True, min_evidence=1, query="risk_indicators"),
        _spec("findings", SectionKind.FINDINGS, required=True, min_evidence=1),
        _spec("recommendations", SectionKind.RECOMMENDATIONS, required=False, min_evidence=1),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

# Chronology is the deliverable: TIMELINE is required and needs >= 3 dated chunks, else adapt.py
# degrades it to CONTEXT rather than inventing a sequence.
TIMELINE_GENERAL = _template(
    "timeline.general.v1",
    SubjectIntent.TIMELINE,
    SubjectDomain.GENERAL,
    "timeline_general_chronology_first",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec(
            "timeline",
            SectionKind.TIMELINE,
            required=True,
            min_evidence=3,
            query="dates_and_events",
        ),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec("findings", SectionKind.FINDINGS, required=False, min_evidence=1),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=False, min_evidence=1),
        _sources(),
    ),
)

# Extraction returns fields, not prose: no executive summary, and the fields that are MISSING are
# a required part of the answer.
EXTRACT_GENERAL = _template(
    "extract.general.v1",
    SubjectIntent.EXTRACT,
    SubjectDomain.GENERAL,
    "extract_general_fields_and_gaps",
    (
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec(
            "extracted_fields",
            SectionKind.FINDINGS,
            required=True,
            min_evidence=1,
            query="requested_fields",
        ),
        _spec(
            "figures",
            SectionKind.FIGURES,
            required=False,
            min_evidence=1,
            query="amounts_and_totals",
        ),
        _spec("missing_fields", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

# Financial extraction is mostly numeric, so FIGURES is required and leads the outline.
EXTRACT_FINANCE = _template(
    "extract.finance.v1",
    SubjectIntent.EXTRACT,
    SubjectDomain.FINANCE,
    "extract_finance_figures_required",
    (
        _spec(
            "figures",
            SectionKind.FIGURES,
            required=True,
            min_evidence=1,
            query="amounts_and_totals",
        ),
        _spec(
            "extracted_fields",
            SectionKind.FINDINGS,
            required=True,
            min_evidence=1,
            query="requested_fields",
        ),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec("missing_fields", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

# Ordered steps, not findings: PROCEDURE is required and preceded by its prerequisites.
PROCEDURE_GENERAL = _template(
    "procedure.general.v1",
    SubjectIntent.PROCEDURE,
    SubjectDomain.GENERAL,
    "procedure_general_steps_in_order",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec(
            "prerequisites",
            SectionKind.CONTEXT,
            required=False,
            min_evidence=1,
            query="prerequisites",
        ),
        _spec(
            "procedure",
            SectionKind.PROCEDURE,
            required=True,
            min_evidence=2,
            query="steps_and_order",
        ),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=False, min_evidence=1),
        _sources(),
    ),
)

# A technical runbook needs its prerequisites stated and its failure modes visible, plus an
# appendix for verbatim commands and configuration.
PROCEDURE_TECHNICAL = _template(
    "procedure.technical.v1",
    SubjectIntent.PROCEDURE,
    SubjectDomain.TECHNICAL,
    "procedure_technical_prerequisites_and_failure_modes",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec(
            "prerequisites",
            SectionKind.CONTEXT,
            required=True,
            min_evidence=1,
            query="prerequisites",
        ),
        _spec(
            "procedure",
            SectionKind.PROCEDURE,
            required=True,
            min_evidence=2,
            query="steps_and_order",
        ),
        _spec("risks", SectionKind.RISKS, required=False, min_evidence=1, query="failure_modes"),
        _spec("appendix", SectionKind.APPENDIX, required=False, min_evidence=1),
        _sources(),
    ),
)

# An administrative procedure is defined by its binding form, deadline and competent authority,
# so OBLIGATIONS is required and the appendix lists the referenced forms.
PROCEDURE_ADMINISTRATIVE = _template(
    "procedure.administrative.v1",
    SubjectIntent.PROCEDURE,
    SubjectDomain.ADMINISTRATIVE,
    "procedure_administrative_forms_and_deadlines",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec(
            "prerequisites",
            SectionKind.CONTEXT,
            required=False,
            min_evidence=1,
            query="prerequisites",
        ),
        _spec(
            "procedure",
            SectionKind.PROCEDURE,
            required=True,
            min_evidence=2,
            query="steps_and_order",
        ),
        _spec(
            "obligations",
            SectionKind.OBLIGATIONS,
            required=True,
            min_evidence=1,
            query="deadlines_and_authority",
        ),
        _spec("appendix", SectionKind.APPENDIX, required=False, min_evidence=1),
        _sources(),
    ),
)

# Options compared, then exposure, then a recommendation that remains a proposal: this template
# grants nothing and never removes a human review that policy imposes.
DECISION_GENERAL = _template(
    "decision.general.v1",
    SubjectIntent.DECISION,
    SubjectDomain.GENERAL,
    "decision_general_options_then_exposure",
    (
        _spec("executive_summary", SectionKind.EXECUTIVE_SUMMARY, required=True, min_evidence=0),
        _spec("context", SectionKind.CONTEXT, required=False, min_evidence=1),
        _spec(
            "options",
            SectionKind.COMPARISON,
            required=True,
            min_evidence=2,
            query="comparison_criteria",
        ),
        _spec("risks", SectionKind.RISKS, required=True, min_evidence=1, query="risk_indicators"),
        _spec("recommendations", SectionKind.RECOMMENDATIONS, required=True, min_evidence=1),
        _spec("open_questions", SectionKind.OPEN_QUESTIONS, required=True, min_evidence=1),
        _sources(),
    ),
)

BASELINE_TEMPLATE = SUMMARIZE_GENERAL

ALL_TEMPLATES: tuple[ReportTemplate, ...] = (
    SUMMARIZE_GENERAL,
    SUMMARIZE_LEGAL,
    COMPARE_GENERAL,
    AUDIT_GENERAL,
    AUDIT_LEGAL,
    AUDIT_FINANCE,
    AUDIT_HR,
    RISK_GENERAL,
    TIMELINE_GENERAL,
    EXTRACT_GENERAL,
    EXTRACT_FINANCE,
    PROCEDURE_GENERAL,
    PROCEDURE_TECHNICAL,
    PROCEDURE_ADMINISTRATIVE,
    DECISION_GENERAL,
)

__all__ = [
    "ALL_TEMPLATES",
    "BASELINE_TEMPLATE",
    "ID_PATTERN",
    "KEY_PATTERN",
    "KINDS_WITHOUT_OWN_EVIDENCE",
    "REPORT_TOKEN_CEILING",
    "SECTION_TOKEN_CAP",
    "SOURCES_SECTION_ID",
    "ReportTemplate",
]
