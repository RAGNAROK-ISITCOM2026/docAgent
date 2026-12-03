"""The template registry's contract as the pipeline sees it: i18n query keys, deliberate gaps."""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest
from docagent_shared.context import RequestContext
from docagent_shared.report import SectionKind
from docagent_shared.subject import SubjectDomain, SubjectIntent

from agents.structurer.templates.registry import (
    TEMPLATE_REGISTRY,
    get_baseline_template,
    list_templates,
    resolve_template,
)
from conftest import FakeEmbeddingPort, FakeLoggerPort, FakeVectorStorePort, FixedClock

from . import probes
from .corpus import corpus
from .pipeline import run_pipeline

# `evidence_query` is a static i18n key. Resolved before retrieval it is a query; sent raw to the
# index it matches nothing and the section silently renders unsupported.
I18N_QUERY_KEY = re.compile(r"^structurer\.query\.")

_ALL_QUERIES = sorted(
    {
        section.evidence_query
        for template in list_templates()
        for section in template.sections
        if section.evidence_query
    },
)


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list | tuple | set | frozenset):
        return [piece for item in value for piece in _strings(item)]
    return [str(value)]


@pytest.fixture
def run(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> tuple[FakeVectorStorePort, FakeEmbeddingPort]:
    store = make_store(
        corpus(
            [
                (probes.BODY_EN, "doc-1"),
                (probes.DATED_BODY_EN, "doc-1"),
                (probes.BODY_EN, "doc-2"),
                (probes.DATED_BODY_EN, "doc-2"),
                (probes.DATED_BODY_EN, "doc-3"),
                (probes.NUMERIC_BODY_EN, "doc-3"),
            ],
        ),
    )
    run_pipeline(
        probes.SUBJECT_AUDIT_FR,
        ctx=ctx,
        store=store,
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    return store, fake_embedder


# -------------------------------------------- an i18n key must never reach the index


def test_the_registry_really_does_store_i18n_query_keys() -> None:
    # Positive control: without this, the assertions below could pass on an empty set.
    assert _ALL_QUERIES
    assert all(I18N_QUERY_KEY.match(query) for query in _ALL_QUERIES)


def test_no_filter_value_sent_to_the_store_is_an_i18n_query_key(
    run: tuple[FakeVectorStorePort, FakeEmbeddingPort],
) -> None:
    store, _ = run
    assert store.calls
    offenders = [
        (index, key, piece)
        for index, call in enumerate(store.calls)
        for key, value in call["filters"].items()
        for piece in _strings(value)
        if I18N_QUERY_KEY.match(piece)
    ]
    assert offenders == []


def test_no_text_sent_to_the_embedder_is_an_i18n_query_key(
    run: tuple[FakeVectorStorePort, FakeEmbeddingPort],
) -> None:
    _, embedder = run
    assert embedder.embedded_texts()
    assert [text for text in embedder.embedded_texts() if I18N_QUERY_KEY.match(text)] == []


@pytest.mark.parametrize("query", _ALL_QUERIES)
def test_no_raw_query_key_reaches_the_store_or_the_embedder(
    run: tuple[FakeVectorStorePort, FakeEmbeddingPort], query: str
) -> None:
    store, embedder = run
    reached = [
        piece
        for call in store.calls
        for value in call["filters"].values()
        for piece in _strings(value)
        if query in piece
    ]
    assert reached == []
    assert [text for text in embedder.embedded_texts() if query in text] == []


# ------------------------------------------------- deliberate gaps, asserted as intent


def test_audit_hr_never_recommends_action_on_a_person() -> None:
    # Acting on a person is the human reviewer's decision, so there is no RECOMMENDATIONS
    # section for the agent to fill.
    template = TEMPLATE_REGISTRY[(SubjectIntent.AUDIT, SubjectDomain.HR)]
    assert SectionKind.RECOMMENDATIONS not in [section.kind for section in template.sections]


def test_the_medical_domain_has_no_template_at_all() -> None:
    # Sensitive data with no DPIA: the registry declines rather than improvising an outline.
    assert [key for key in TEMPLATE_REGISTRY if key[1] is SubjectDomain.MEDICAL] == []


@pytest.mark.parametrize("intent", list(SubjectIntent), ids=lambda i: i.value)
def test_a_medical_subject_never_resolves_to_a_medical_template(intent: SubjectIntent) -> None:
    resolution = resolve_template(intent, SubjectDomain.MEDICAL)
    assert resolution.level.value != "exact"
    assert ".medical." not in resolution.template.template_id


def test_a_medical_summarize_subject_lands_on_the_baseline() -> None:
    resolution = resolve_template(SubjectIntent.SUMMARIZE, SubjectDomain.MEDICAL)
    assert resolution.template.template_id == get_baseline_template().template_id


def test_every_template_ends_with_a_required_sources_section() -> None:
    for template in list_templates():
        last = template.sections[-1]
        assert last.kind is SectionKind.SOURCES, template.template_id
        assert last.required is True, template.template_id
