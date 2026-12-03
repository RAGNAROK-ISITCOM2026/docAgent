"""Registry tests: the fallback chain, every structural invariant, and immutability."""

from __future__ import annotations

import builtins
import importlib
import socket
import sys

import pytest
from docagent_shared.errors import StructureSelectionError
from docagent_shared.report import SectionKind, SectionSpec
from docagent_shared.subject import SubjectDomain, SubjectIntent
from pydantic import ValidationError

from agents.structurer.templates import (
    BASELINE_TEMPLATE,
    KINDS_WITHOUT_OWN_EVIDENCE,
    REPORT_TOKEN_CEILING,
    SECTION_TOKEN_CAP,
    SOURCES_SECTION_ID,
    TEMPLATE_REGISTRY,
    FallbackLevel,
    ReportTemplate,
    get_baseline_template,
    get_template,
    i18n_keys,
    list_templates,
    resolve_template,
)

_TEMPLATES_MODULE = "agents.structurer.templates"

ALL_PAIRS = [(intent, domain) for intent in SubjectIntent for domain in SubjectDomain]


def _is_key(value: str) -> bool:
    """A machine key: ascii, lowercase, dotted, no whitespace — so never a FR/AR/EN literal."""
    return (
        value.isascii()
        and value == value.lower()
        and not any(char.isspace() for char in value)
        and "." in value
        and all(part and part.replace("_", "a").isalnum() for part in value.split("."))
    )


def _findings(section_id: str, *, max_tokens: int = 500) -> SectionSpec:
    return SectionSpec(
        section_id=section_id,
        kind=SectionKind.FINDINGS,
        title_key=f"report.section.{section_id}",
        required=True,
        min_evidence=1,
        max_tokens=max_tokens,
    )


def _sources_spec(*, required: bool = True, max_tokens: int = 400) -> SectionSpec:
    return SectionSpec(
        section_id=SOURCES_SECTION_ID,
        kind=SectionKind.SOURCES,
        title_key="report.section.sources",
        required=required,
        min_evidence=0,
        max_tokens=max_tokens,
    )


def _build(sections: tuple[SectionSpec, ...], **overrides: object) -> ReportTemplate:
    payload: dict[str, object] = {
        "template_id": "test.probe.v1",
        "intent": SubjectIntent.SUMMARIZE,
        "domain": SubjectDomain.GENERAL,
        "sections": sections,
        "rationale_key": "structurer.rationale.test_probe",
    }
    payload.update(overrides)
    # Probe builder: `overrides` is a heterogeneous bundle a test shapes per case, so the
    # splat cannot be expressed field by field here.
    return ReportTemplate(**payload)  # type: ignore[arg-type]


# --- the fallback chain -------------------------------------------------------------------


def test_exact_pair_is_returned_without_fallback() -> None:
    resolution = resolve_template(SubjectIntent.AUDIT, SubjectDomain.LEGAL)
    assert resolution.template.template_id == "audit.legal.v1"
    assert resolution.level is FallbackLevel.EXACT
    assert resolution.is_exact
    assert resolution.adaptation_id is None


def test_unregistered_domain_falls_back_to_intent_general() -> None:
    resolution = resolve_template(SubjectIntent.AUDIT, SubjectDomain.TECHNICAL)
    assert resolution.template.template_id == "audit.general.v1"
    assert resolution.level is FallbackLevel.INTENT_GENERAL
    assert resolution.adaptation_id == "template_fallback_intent_general"


def test_unknown_pair_falls_back_to_the_baseline() -> None:
    resolution = resolve_template(SubjectIntent.UNKNOWN, SubjectDomain.MEDICAL)
    assert resolution.template is BASELINE_TEMPLATE
    assert resolution.template.template_id == "summarize.general.v1"
    assert resolution.level is FallbackLevel.BASELINE
    assert resolution.adaptation_id == "template_fallback_baseline"


def test_values_outside_the_enums_reach_the_baseline_instead_of_raising() -> None:
    # Values outside both enums are the subject of the test, so the call cannot be well-typed.
    resolution = resolve_template("not-an-intent", "not-a-domain")  # type: ignore[arg-type]
    assert resolution.template is BASELINE_TEMPLATE
    assert resolution.level is FallbackLevel.BASELINE
    assert resolution.requested_intent is SubjectIntent.UNKNOWN
    assert resolution.requested_domain is SubjectDomain.GENERAL


def test_get_template_never_returns_none_and_never_raises() -> None:
    for intent, domain in ALL_PAIRS:
        template = get_template(intent, domain)
        assert isinstance(template, ReportTemplate)


def test_every_resolution_records_a_fallback_key() -> None:
    for intent, domain in ALL_PAIRS:
        resolution = resolve_template(intent, domain)
        assert resolution.fallback_key == f"structurer.fallback.{resolution.level.value}"
        assert _is_key(resolution.fallback_key)


def test_baseline_is_the_summarize_general_template() -> None:
    assert get_baseline_template() is BASELINE_TEMPLATE
    assert BASELINE_TEMPLATE.intent is SubjectIntent.SUMMARIZE
    assert BASELINE_TEMPLATE.domain is SubjectDomain.GENERAL
    assert resolve_template(SubjectIntent.SUMMARIZE, SubjectDomain.GENERAL).is_exact


def test_every_classified_intent_has_a_general_template_so_fallback_keeps_its_shape() -> None:
    for intent in SubjectIntent:
        if intent is SubjectIntent.UNKNOWN:
            continue
        assert (intent, SubjectDomain.GENERAL) in TEMPLATE_REGISTRY


def test_medical_domain_is_deliberately_absent() -> None:
    # No specialised medical outline until a DPIA covers it; medical falls back, by design.
    assert not any(domain is SubjectDomain.MEDICAL for _, domain in TEMPLATE_REGISTRY)


# --- catalogue invariants -----------------------------------------------------------------


def test_sources_is_last_required_and_unique_in_every_template() -> None:
    for template in list_templates():
        kinds = [section.kind for section in template.sections]
        assert kinds.count(SectionKind.SOURCES) == 1, template.template_id
        last = template.sections[-1]
        assert last.kind is SectionKind.SOURCES, template.template_id
        assert last.required is True, template.template_id
        assert last.section_id == SOURCES_SECTION_ID, template.template_id


def test_section_ids_are_unique_within_a_template() -> None:
    for template in list_templates():
        ids = [section.section_id for section in template.sections]
        assert len(set(ids)) == len(ids), template.template_id


def test_every_identifier_is_a_key_and_not_prose() -> None:
    for template in list_templates():
        assert _is_key(template.template_id)
        assert _is_key(template.rationale_key)
        assert template.rationale_key.startswith("structurer.rationale.")
        for section in template.sections:
            assert _is_key(section.title_key), section.title_key
            assert section.title_key == f"report.section.{section.section_id}"
            if section.evidence_query is not None:
                # A query key too: no literal French/Arabic text, no user question baked in.
                assert _is_key(section.evidence_query), section.section_id
                assert section.evidence_query.startswith("structurer.query.")


def test_required_asserting_sections_demand_at_least_one_evidence() -> None:
    for template in list_templates():
        for section in template.sections:
            if section.required and section.kind not in KINDS_WITHOUT_OWN_EVIDENCE:
                assert section.min_evidence >= 1, (template.template_id, section.section_id)


def test_no_template_can_blow_the_generation_budget() -> None:
    for template in list_templates():
        assert template.planned_tokens <= REPORT_TOKEN_CEILING, template.template_id
        for section in template.sections:
            assert 1 <= section.max_tokens <= SECTION_TOKEN_CAP, section.section_id


def test_registry_keys_match_their_template_fields() -> None:
    for (intent, domain), template in TEMPLATE_REGISTRY.items():
        assert template.intent is intent
        assert template.domain is domain


def test_catalogue_covers_the_required_intents_and_domains() -> None:
    ids = {template.template_id for template in list_templates()}
    expected = {
        "summarize.general.v1",
        "summarize.legal.v1",
        "compare.general.v1",
        "audit.general.v1",
        "audit.legal.v1",
        "audit.finance.v1",
        "audit.hr.v1",
        "risk.general.v1",
        "timeline.general.v1",
        "extract.general.v1",
        "extract.finance.v1",
        "procedure.general.v1",
        "procedure.technical.v1",
        "procedure.administrative.v1",
        "decision.general.v1",
    }
    assert expected <= ids


def test_hr_audit_proposes_no_action_on_a_person() -> None:
    # A person-affecting audit leaves the decision to the human reviewer: no RECOMMENDATIONS.
    template = get_template(SubjectIntent.AUDIT, SubjectDomain.HR)
    assert template.template_id == "audit.hr.v1"
    assert all(section.kind is not SectionKind.RECOMMENDATIONS for section in template.sections)
    assert any(
        section.kind is SectionKind.OPEN_QUESTIONS and section.required
        for section in template.sections
    )


# --- the invariants are enforced, not only respected --------------------------------------


def test_sources_must_be_last() -> None:
    with pytest.raises(StructureSelectionError):
        _build((_sources_spec(), _findings("findings")))


def test_sources_cannot_be_optional() -> None:
    with pytest.raises(StructureSelectionError):
        _build((_findings("findings"), _sources_spec(required=False)))


def test_a_template_without_sources_is_refused() -> None:
    with pytest.raises(StructureSelectionError):
        _build((_findings("findings"),))


def test_duplicate_section_ids_are_refused() -> None:
    with pytest.raises(StructureSelectionError):
        _build((_findings("findings"), _findings("findings"), _sources_spec()))


def test_a_literal_title_is_refused() -> None:
    prose = _findings("findings").model_copy(update={"title_key": "Résumé exécutif"})
    with pytest.raises(StructureSelectionError):
        _build((prose, _sources_spec()))


def test_a_literal_rationale_is_refused() -> None:
    with pytest.raises(StructureSelectionError):
        _build((_findings("findings"), _sources_spec()), rationale_key="Audit juridique")


def test_a_literal_evidence_query_is_refused() -> None:
    literal = _findings("findings").model_copy(update={"evidence_query": "obligations et délais"})
    with pytest.raises(StructureSelectionError):
        _build((literal, _sources_spec()))


def test_a_required_section_without_evidence_is_refused() -> None:
    starved = _findings("findings").model_copy(update={"min_evidence": 0})
    with pytest.raises(StructureSelectionError):
        _build((starved, _sources_spec()))


def test_an_empty_template_is_refused() -> None:
    with pytest.raises(StructureSelectionError):
        _build(())


def test_a_section_over_the_token_cap_is_refused() -> None:
    fat = _findings("findings", max_tokens=SECTION_TOKEN_CAP + 1)
    with pytest.raises(StructureSelectionError):
        _build((fat, _sources_spec()))


def test_a_template_over_the_report_ceiling_is_refused() -> None:
    sections = tuple(
        _findings(f"findings_{index}", max_tokens=SECTION_TOKEN_CAP) for index in range(6)
    ) + (_sources_spec(max_tokens=SECTION_TOKEN_CAP),)
    with pytest.raises(StructureSelectionError):
        _build(sections)


# --- determinism and immutability ---------------------------------------------------------


def test_list_templates_is_ordered_and_stable() -> None:
    first = list_templates()
    second = list_templates()
    assert first == second
    assert first is second
    assert [template.template_id for template in first] == sorted(
        template.template_id for template in first
    )


def test_i18n_keys_are_sorted_unique_and_cover_the_fallback_reasons() -> None:
    keys = i18n_keys()
    assert list(keys) == sorted(set(keys))
    assert all(_is_key(key) for key in keys)
    for level in FallbackLevel:
        assert f"structurer.fallback.{level.value}" in keys


def test_template_registry_cannot_be_mutated() -> None:
    key = (SubjectIntent.SUMMARIZE, SubjectDomain.GENERAL)
    # A Mapping exposes no __setitem__/__delitem__: writing to it is what must fail at runtime.
    with pytest.raises(TypeError):
        TEMPLATE_REGISTRY[key] = BASELINE_TEMPLATE  # type: ignore[index]
    with pytest.raises(TypeError):
        del TEMPLATE_REGISTRY[key]  # type: ignore[attr-defined]
    assert not hasattr(TEMPLATE_REGISTRY, "clear")
    assert not hasattr(TEMPLATE_REGISTRY, "update")
    assert TEMPLATE_REGISTRY[key] is BASELINE_TEMPLATE


def test_a_template_cannot_be_mutated() -> None:
    template = BASELINE_TEMPLATE
    with pytest.raises(ValidationError):
        template.template_id = "other.id.v1"
    with pytest.raises(ValidationError):
        template.sections[0].required = False
    assert isinstance(template.sections, tuple)
    assert template.template_id == "summarize.general.v1"


def test_building_the_registry_does_no_io_and_no_network() -> None:
    saved = {
        name: module for name, module in sys.modules.items() if name.startswith(_TEMPLATES_MODULE)
    }
    expected_count = len(list_templates())
    real_open, real_socket, real_connect = builtins.open, socket.socket, socket.create_connection

    def _refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("importing the registry must touch no file and no socket")

    try:
        for name in saved:
            del sys.modules[name]
        # Swapping stdlib callables and classes for a refusing stub cannot be typed; it is the
        # only way to prove the import itself performs no file or socket I/O.
        builtins.open = _refuse  # type: ignore[assignment]
        socket.socket = _refuse  # type: ignore[assignment,misc]
        socket.create_connection = _refuse  # type: ignore[assignment]
        reloaded = importlib.import_module(_TEMPLATES_MODULE)
        assert len(reloaded.list_templates()) == expected_count
    finally:
        builtins.open, socket.socket, socket.create_connection = (  # type: ignore[misc]
            real_open,
            real_socket,
            real_connect,
        )
        for name in [n for n in sys.modules if n.startswith(_TEMPLATES_MODULE)]:
            del sys.modules[name]
        sys.modules.update(saved)
