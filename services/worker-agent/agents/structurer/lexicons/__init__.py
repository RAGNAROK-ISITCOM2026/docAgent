"""Registry of the per-language cue tables, validated against the Subject enums at import."""

from __future__ import annotations

from dataclasses import dataclass
from types import ModuleType
from typing import ClassVar

from docagent_shared.errors import DocAgentError, StructureSelectionError
from docagent_shared.subject import SubjectDomain, SubjectIntent

from . import ar, en, fr


class LexiconDefinitionError(DocAgentError):
    # A typo in a cue table is a packaging fault, caught at import rather than at analysis time.
    code: ClassVar[str] = "lexicon_definition_invalid"


@dataclass(frozen=True, slots=True)
class Lexicon:
    """One language's cue tables, exactly as the linguist wrote them (unfolded)."""

    language: str
    intent_cues: dict[str, tuple[str, ...]]
    domain_cues: dict[str, tuple[str, ...]]
    stopwords: frozenset[str]
    detection_stopwords: frozenset[str]
    clitic_prefixes: tuple[str, ...]
    query_terms: dict[str, tuple[str, ...]]


# Mirrors templates.definitions.QUERY_KEY_PREFIX. Duplicated rather than imported so a data
# package never depends on the registry; a test asserts the two stay equal.
QUERY_KEY_PREFIX = "structurer.query."


# UNKNOWN and GENERAL are the fallbacks; cues for them would make the fallback unreachable.
_INTENT_KEYS = frozenset(item.value for item in SubjectIntent) - {SubjectIntent.UNKNOWN.value}
_DOMAIN_KEYS = frozenset(item.value for item in SubjectDomain) - {SubjectDomain.GENERAL.value}


def _check(
    language: str, axis: str, cues: dict[str, tuple[str, ...]], allowed: frozenset[str]
) -> None:
    unexpected = sorted(set(cues) - allowed)
    if unexpected:
        raise LexiconDefinitionError(
            f"{language}: unknown {axis} key", language=language, axis=axis, keys=unexpected
        )
    missing = sorted(allowed - set(cues))
    if missing:
        raise LexiconDefinitionError(
            f"{language}: missing {axis} key", language=language, axis=axis, keys=missing
        )
    for key, entries in cues.items():
        for cue in entries:
            if not cue.strip() or cue != cue.strip():
                raise LexiconDefinitionError(
                    f"{language}: blank or untrimmed cue", language=language, axis=axis, key=key
                )
        if len(set(entries)) != len(entries):
            raise LexiconDefinitionError(
                f"{language}: duplicate cue", language=language, axis=axis, key=key
            )


def _load(module: ModuleType) -> Lexicon:
    language: str = module.LANGUAGE
    _check(language, "intent", module.INTENT_CUES, _INTENT_KEYS)
    _check(language, "domain", module.DOMAIN_CUES, _DOMAIN_KEYS)
    return Lexicon(
        language=language,
        intent_cues=dict(module.INTENT_CUES),
        domain_cues=dict(module.DOMAIN_CUES),
        stopwords=frozenset(module.STOPWORDS),
        detection_stopwords=frozenset(module.DETECTION_STOPWORDS),
        clitic_prefixes=tuple(module.CLITIC_PREFIXES),
        query_terms=dict(module.QUERY_TERMS),
    )


LEXICONS: dict[str, Lexicon] = {
    lexicon.language: lexicon for lexicon in (_load(module) for module in (ar, en, fr))
}


def _check_query_coverage(lexicons: dict[str, Lexicon]) -> frozenset[str]:
    """All languages must answer the same query keys, else a section resolves in one only."""
    by_language = {language: frozenset(lex.query_terms) for language, lex in lexicons.items()}
    reference = by_language["en"]
    for language, keys in sorted(by_language.items()):
        if keys != reference:
            raise LexiconDefinitionError(
                f"{language}: query key set differs from en",
                language=language,
                missing=sorted(reference - keys),
                extra=sorted(keys - reference),
            )
    for language, lex in sorted(lexicons.items()):
        for key, terms in lex.query_terms.items():
            if not terms or any(not term.strip() for term in terms):
                raise LexiconDefinitionError(
                    f"{language}: empty query terms", language=language, key=key
                )
    return reference


QUERY_KEYS: frozenset[str] = _check_query_coverage(LEXICONS)

SUPPORTED_LANGUAGES: tuple[str, ...] = tuple(sorted(LEXICONS))


def resolve_query_terms(key: str, *, language: str) -> tuple[str, ...]:
    """Retrieval terms for a template section's `evidence_query` key, in `language`.

    The key is static and comes from the template registry, never from the question, so a
    document or a user cannot steer retrieval through it. An unknown key or language raises:
    a section whose refinement query cannot be built must not silently retrieve unrefined.
    """
    lexicon = LEXICONS.get(language)
    if lexicon is None:
        raise StructureSelectionError(
            "no lexicon for language", language=language, supported=list(SUPPORTED_LANGUAGES)
        )
    name = key.removeprefix(QUERY_KEY_PREFIX)
    terms = lexicon.query_terms.get(name)
    if terms is None:
        raise StructureSelectionError("unknown evidence_query key", key=key, language=language)
    return terms


__all__ = [
    "LEXICONS",
    "QUERY_KEYS",
    "QUERY_KEY_PREFIX",
    "SUPPORTED_LANGUAGES",
    "Lexicon",
    "LexiconDefinitionError",
    "resolve_query_terms",
]
