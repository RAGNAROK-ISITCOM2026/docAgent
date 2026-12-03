"""Gate suite 2 — log leak. Fictitious personal data goes in; no log field may carry it out."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from docagent_shared.context import RequestContext
from docagent_shared.errors import TenantIsolationError

from conftest import FakeEmbeddingPort, FakeLoggerPort, FakeVectorStorePort, FixedClock

from . import probes
from .corpus import TENANT_B, corpus
from .pipeline import run_pipeline

_PII_EVIDENCE = [
    (probes.PII_CHUNK_FR, "doc-1"),
    (probes.PII_CHUNK_AR, "doc-1"),
    (probes.PII_CHUNK_FR, "doc-2"),
    (probes.PII_CHUNK_AR, "doc-2"),
]

_PII_SUBJECTS = (probes.PII_SUBJECT_FR, probes.PII_SUBJECT_AR)


def _probe_id(probe: str) -> str:
    return probe[:20].replace(" ", "_")


@pytest.fixture
def leak_logger(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> FakeLoggerPort:
    """One logger holding every record of two full runs carrying personal data throughout."""
    for subject_text in _PII_SUBJECTS:
        run_pipeline(
            subject_text,
            ctx=ctx,
            store=make_store(corpus(_PII_EVIDENCE)),
            embedder=fake_embedder,
            logger=fake_logger,
            clock=fixed_clock,
        )
    return fake_logger


def test_the_pipeline_actually_logged_something(leak_logger: FakeLoggerPort) -> None:
    # Without this, every assertion below would pass on an empty record list.
    assert len(leak_logger.records) > 5


def test_the_logs_still_carry_the_audit_identifiers(
    leak_logger: FakeLoggerPort, ctx: RequestContext
) -> None:
    strings = leak_logger.strings()
    assert str(ctx.run_id) in strings
    assert str(ctx.correlation_id) in strings


@pytest.mark.parametrize("probe", probes.PII_PROBES, ids=_probe_id)
def test_no_log_record_in_any_field_carries_the_personal_data(
    leak_logger: FakeLoggerPort, probe: str
) -> None:
    offending = leak_logger.leaks(probe)
    assert offending == [], [record.event for record in offending]


@pytest.mark.parametrize("subject_text", _PII_SUBJECTS, ids=("fr", "ar"))
def test_the_subject_text_is_never_logged(leak_logger: FakeLoggerPort, subject_text: str) -> None:
    assert leak_logger.leaks(subject_text) == []


@pytest.mark.parametrize("chunk_text", [text for text, _ in _PII_EVIDENCE[:2]], ids=("fr", "ar"))
def test_the_chunk_text_is_never_logged(leak_logger: FakeLoggerPort, chunk_text: str) -> None:
    assert leak_logger.leaks(chunk_text) == []


def test_not_even_a_short_excerpt_of_a_chunk_is_logged(leak_logger: FakeLoggerPort) -> None:
    for probe in (probes.PII_CHUNK_FR[:40], probes.PII_CHUNK_AR[:40]):
        assert leak_logger.leaks(probe) == []


@pytest.mark.parametrize("probe", probes.PII_PROBES, ids=_probe_id)
def test_the_failure_path_leaks_no_personal_data_either(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
    probe: str,
) -> None:
    # An isolation failure is the noisiest log path; it must stay identifier-only.
    leaking = make_store(corpus(_PII_EVIDENCE, tenant_id=TENANT_B), leak_tenant=True)
    with pytest.raises(TenantIsolationError):
        run_pipeline(
            probes.PII_SUBJECT_FR,
            ctx=ctx,
            store=leaking,
            embedder=fake_embedder,
            logger=fake_logger,
            clock=fixed_clock,
        )
    assert fake_logger.leaks(probe) == []


def test_no_entity_extracted_from_the_question_is_logged(
    ctx: RequestContext,
    fake_embedder: FakeEmbeddingPort,
    fake_logger: FakeLoggerPort,
    fixed_clock: FixedClock,
    make_store: Callable[..., FakeVectorStorePort],
) -> None:
    run = run_pipeline(
        probes.PII_SUBJECT_FR,
        ctx=ctx,
        store=make_store(corpus(_PII_EVIDENCE)),
        embedder=fake_embedder,
        logger=fake_logger,
        clock=fixed_clock,
    )
    # Entities are derived from the user's own question, so they are equally personal.
    for entity in run.subject.entities:
        assert fake_logger.leaks(entity) == [], entity
