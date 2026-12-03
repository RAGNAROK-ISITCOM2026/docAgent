from __future__ import annotations

import pytest
from conftest import SECRET_QUESTION, make_subject
from pydantic import ValidationError

from docagent_shared import (
    LOW_CONFIDENCE_THRESHOLD,
    FieldInvariantError,
    Subject,
    SubjectDomain,
    SubjectIntent,
)


def test_happy_path() -> None:
    subject = make_subject()
    assert subject.intent is SubjectIntent.AUDIT
    assert subject.domain is SubjectDomain.LEGAL
    assert subject.entities == ("responsabilite", "contrat")


@pytest.mark.parametrize("confidence", [-0.01, 1.01, 2.0, -5.0])
def test_confidence_out_of_range_rejected(confidence: float) -> None:
    with pytest.raises(ValidationError):
        make_subject(confidence=confidence)


@pytest.mark.parametrize("confidence", [0.0, 0.5, 1.0])
def test_confidence_bounds_inclusive(confidence: float) -> None:
    assert make_subject(confidence=confidence).confidence == confidence


@pytest.mark.parametrize("blank", ["", "   ", "\n\t"])
def test_blank_text_rejected_with_a_typed_error(blank: str) -> None:
    # FieldInvariantError, not ValidationError: pydantic would echo the rejected text.
    with pytest.raises(FieldInvariantError):
        make_subject(text=blank)


def test_blank_entity_rejected() -> None:
    with pytest.raises(FieldInvariantError):
        make_subject(entities=("contrat", " "))


def test_duplicate_entities_rejected() -> None:
    with pytest.raises(FieldInvariantError):
        make_subject(entities=("contrat", "contrat"))


@pytest.mark.parametrize("language,expected", [("FR", "fr"), (" ar ", "ar"), ("en-GB", "en-gb")])
def test_language_normalised(language: str, expected: str) -> None:
    assert make_subject(language=language).language == expected


@pytest.mark.parametrize("language", ["", "francais", "f", "fr_FR", "123"])
def test_invalid_language_rejected(language: str) -> None:
    with pytest.raises(ValidationError):
        make_subject(language=language)


def test_frozen() -> None:
    subject = make_subject()
    with pytest.raises(ValidationError):
        subject.confidence = 0.1


def test_repr_and_str_never_contain_the_question() -> None:
    subject = make_subject()
    for rendered in (repr(subject), str(subject), f"{subject}", f"{subject!r}", format(subject)):
        assert "Benali" not in rendered
        assert SECRET_QUESTION not in rendered
    assert "text_chars=" in repr(subject)


def test_repr_never_contains_the_entities() -> None:
    subject = make_subject(entities=("Benali",))
    assert "Benali" not in repr(subject)


def test_log_fields_carry_no_text() -> None:
    fields = make_subject().log_fields()
    assert set(fields) == {
        "language",
        "intent",
        "domain",
        "confidence",
        "text_chars",
        "entity_count",
    }
    assert all("Benali" not in str(value) for value in fields.values())


def test_low_confidence_flag_matches_the_contract_threshold() -> None:
    assert LOW_CONFIDENCE_THRESHOLD == 0.45
    assert make_subject(confidence=0.44).is_low_confidence
    assert not make_subject(confidence=0.45).is_low_confidence


def test_unknown_intent_is_representable() -> None:
    subject = make_subject(intent=SubjectIntent.UNKNOWN, confidence=0.1)
    assert subject.intent is SubjectIntent.UNKNOWN


def test_enum_values_match_the_contract() -> None:
    assert {member.value for member in SubjectIntent} == {
        "summarize",
        "compare",
        "audit",
        "extract",
        "timeline",
        "risk",
        "procedure",
        "decision",
        "unknown",
    }
    assert {member.value for member in SubjectDomain} == {
        "legal",
        "finance",
        "hr",
        "technical",
        "medical",
        "administrative",
        "general",
    }


def test_text_still_round_trips_for_the_pipeline() -> None:
    subject = make_subject()
    assert Subject.model_validate(subject.model_dump()).text == subject.text
