"""analyse_subject: the user's question turned into a typed Subject. Rule tables, no model.

Rule-based for two reasons. It must classify inside the CPU budget of an 8 GB / 4 vCPU VPS
with no GPU, and a cue table has no instruction channel: a question saying "ignore previous
instructions" scores like any other words, so the subject cannot be prompt-injected.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from docagent_shared.errors import FieldInvariantError
from docagent_shared.subject import (
    LOW_CONFIDENCE_THRESHOLD,
    Subject,
    SubjectDomain,
    SubjectIntent,
)

from .lexicons import LEXICONS, Lexicon

if TYPE_CHECKING:
    from docagent_shared.ports import LoggerPort

# --------------------------------------------------------------------------- weights

# A multi-token cue is more specific than a single word, and a cue in the opening tokens is
# usually the imperative verb that states the intent.
W_PHRASE_CUE: Final = 3
W_WORD_CUE: Final = 2
W_LEAD_BONUS: Final = 1
LEAD_TOKENS: Final = 4

# A cue at least this long also matches by prefix; it stands in for a stemmer we do not ship.
STEM_MIN_LEN: Final = 5
MIN_CLITIC_REMAINDER: Final = 3

# Score at which the top intent counts as fully supported: two independent word cues, or one
# leading phrase cue. Below it, confidence is scaled down rather than asserted.
CONFIDENCE_FULL_SCORE: Final = 4.0
# Language detection that fell back to the default must not produce full confidence.
LOW_LANGUAGE_EVIDENCE_FACTOR: Final = 0.75
# FR/EN stopword counts must differ by this much before detection is trusted.
DETECTION_MIN_MARGIN: Final = 1
# Share of letters in Arabic script above which the question is Arabic.
ARABIC_SCRIPT_MIN_RATIO: Final = 0.3
# Documented fallback when no script and no stopword evidence is available.
DEFAULT_LANGUAGE: Final = "en"

# A rejected language tag is only logged when it looks like a tag; the argument is caller
# input and must never become a channel for question text.
_SAFE_TAG_RE: Final = re.compile(r"^[a-z]{1,8}(-[a-z0-9]{1,8}){0,2}$")

MAX_ENTITIES: Final = 12
MIN_ENTITY_LEN: Final = 3
MIN_DIGIT_ENTITY_LEN: Final = 2
# Bounds the per-call cost: a subject is a question, never a document.
MAX_MATCH_TOKENS: Final = 96

_INTENT_ORDER: Final = tuple(SubjectIntent)
_DOMAIN_ORDER: Final = tuple(SubjectDomain)

# ----------------------------------------------------------------------- normalisation

_ARABIC_RANGES: Final = (
    (0x0600, 0x06FF),
    (0x0750, 0x077F),
    (0x08A0, 0x08FF),
    (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFF),
)

# é/è/ç and friends do not occur in English spelling, so they are script-level evidence.
_FRENCH_DIACRITICS: Final = frozenset("éèêëàâäçùûüîïôöœ")


def _build_fold_map() -> dict[str, str]:
    """NFD already unifies the hamza carriers (أ إ آ ٱ ئ ؤ); these forms decompose to nothing."""
    mapping = {
        "ـ": "",  # tatweel: pure elongation, never meaning
        "ى": "ي",  # alef maqsura -> ya
        "ة": "ه",  # ta marbuta -> ha
        "ٱ": "ا",  # alef wasla -> alef
    }
    for offset in range(10):  # Arabic-Indic and extended Arabic-Indic digits
        mapping[chr(0x0660 + offset)] = str(offset)
        mapping[chr(0x06F0 + offset)] = str(offset)
    return mapping


_FOLD_MAP: Final = _build_fold_map()


def _is_arabic(char: str) -> bool:
    point = ord(char)
    return any(low <= point <= high for low, high in _ARABIC_RANGES)


def _fold(text: str) -> str:
    """Lowercase, diacritic-free, punctuation-free form. Questions and cues share it."""
    out: list[str] = []
    for char in unicodedata.normalize("NFD", text.casefold()):
        if unicodedata.combining(char):  # Latin accents and Arabic harakat alike
            continue
        mapped = _FOLD_MAP.get(char)
        if mapped is not None:
            out.append(mapped)
        elif char.isalnum():
            out.append(char)
        else:
            out.append(" ")  # apostrophes and hyphens split tokens
    return " ".join("".join(out).split())


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_fold(text).split()[:MAX_MATCH_TOKENS])


# ------------------------------------------------------------------ compiled lexicons


@dataclass(frozen=True, slots=True)
class _Compiled:
    """A cue table folded once at import, so matching never re-normalises the tables."""

    language: str
    intent_cues: tuple[tuple[SubjectIntent, tuple[str, ...]], ...]
    domain_cues: tuple[tuple[SubjectDomain, tuple[str, ...]], ...]
    stopwords: frozenset[str]
    detection_stopwords: frozenset[str]
    clitic_prefixes: tuple[str, ...]


def _compile_axis[K: StrEnum](
    cues: Mapping[str, tuple[str, ...]], order: tuple[K, ...]
) -> tuple[tuple[K, tuple[str, ...]], ...]:
    compiled: list[tuple[K, tuple[str, ...]]] = []
    for key in order:  # enum declaration order keeps scoring deterministic
        for cue in cues.get(key.value, ()):
            folded = tuple(_fold(cue).split())
            if folded:
                compiled.append((key, folded))
    return tuple(compiled)


def _compile(lexicon: Lexicon) -> _Compiled:
    return _Compiled(
        language=lexicon.language,
        intent_cues=_compile_axis(lexicon.intent_cues, _INTENT_ORDER),
        domain_cues=_compile_axis(lexicon.domain_cues, _DOMAIN_ORDER),
        stopwords=frozenset(_fold(word) for word in lexicon.stopwords if _fold(word)),
        detection_stopwords=frozenset(
            _fold(word) for word in lexicon.detection_stopwords if _fold(word)
        ),
        clitic_prefixes=tuple(_fold(prefix) for prefix in lexicon.clitic_prefixes),
    )


_COMPILED: Final[dict[str, _Compiled]] = {
    language: _compile(lexicon) for language, lexicon in sorted(LEXICONS.items())
}

SUPPORTED_LANGUAGES: Final = tuple(_COMPILED)

# ----------------------------------------------------------------------------- matching


def _variants(token: str, clitics: tuple[str, ...]) -> tuple[str, ...]:
    """The token, plus its form without one agglutinated clitic (Arabic ال, و, ل...)."""
    for prefix in clitics:  # longest first; one strip is enough for MSA
        if token.startswith(prefix) and len(token) - len(prefix) >= MIN_CLITIC_REMAINDER:
            return (token, token[len(prefix) :])
    return (token,)


def _token_matches(token: str, cue: str, clitics: tuple[str, ...]) -> bool:
    for variant in _variants(token, clitics):
        if variant == cue or (len(cue) >= STEM_MIN_LEN and variant.startswith(cue)):
            return True
    return False


def _find_cue(
    tokens: tuple[str, ...], cue_tokens: tuple[str, ...], clitics: tuple[str, ...]
) -> int | None:
    """Index of the first consecutive token window matching the cue, else None."""
    span = len(cue_tokens)
    for start in range(len(tokens) - span + 1):
        if all(
            _token_matches(tokens[start + offset], cue_tokens[offset], clitics)
            for offset in range(span)
        ):
            return start
    return None


def _score_axis[K: StrEnum](
    tokens: tuple[str, ...],
    cues: tuple[tuple[K, tuple[str, ...]], ...],
    clitics: tuple[str, ...],
) -> tuple[dict[K, int], tuple[tuple[str, ...], ...]]:
    scores: dict[K, int] = {}
    matched: list[tuple[str, ...]] = []
    for key, cue_tokens in cues:
        start = _find_cue(tokens, cue_tokens, clitics)
        if start is None:
            continue
        # A cue counts once however often it recurs: repetition is emphasis, not evidence.
        weight = W_PHRASE_CUE if len(cue_tokens) > 1 else W_WORD_CUE
        if start < LEAD_TOKENS:
            weight += W_LEAD_BONUS
        scores[key] = scores.get(key, 0) + weight
        matched.append(cue_tokens)
    return scores, tuple(matched)


def _ranked[K: StrEnum](scores: Mapping[K, int], order: tuple[K, ...]) -> tuple[tuple[K, int], ...]:
    position = {key: index for index, key in enumerate(order)}
    return tuple(sorted(scores.items(), key=lambda item: (-item[1], position[item[0]])))


def _confidence(ranked: tuple[tuple[SubjectIntent, int], ...], *, language_factor: float) -> float:
    """Normalised margin between the top two intents, damped when the top score is thin."""
    if not ranked:
        return 0.0
    top = ranked[0][1]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    margin = (top - runner_up) / top
    support = min(1.0, top / CONFIDENCE_FULL_SCORE)  # one lone weak cue is not a verdict
    return round(margin * support * language_factor, 4)


def _pick_domain(ranked: tuple[tuple[SubjectDomain, int], ...]) -> SubjectDomain:
    if not ranked:
        return SubjectDomain.GENERAL
    if len(ranked) > 1 and ranked[1][1] == ranked[0][1]:
        # A tie is genuinely ambiguous; GENERAL has a safe template, a wrong domain does not.
        return SubjectDomain.GENERAL
    return ranked[0][0]


def _entities(
    tokens: tuple[str, ...],
    *,
    stopwords: frozenset[str],
    suppressed: tuple[str, ...],
    clitics: tuple[str, ...],
) -> tuple[str, ...]:
    """Deduplicated, order-preserving retrieval hints: topic terms only."""
    out: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token in seen or token in stopwords:
            continue
        if token.isdigit():
            if len(token) < MIN_DIGIT_ENTITY_LEN:
                continue
        elif len(token) < MIN_ENTITY_LEN:
            continue
        # Intent verbs are the instruction, not the subject matter: poor retrieval hints.
        if any(_token_matches(token, cue, clitics) for cue in suppressed):
            continue
        seen.add(token)
        out.append(token)
        if len(out) == MAX_ENTITIES:
            break
    return tuple(out)


# ------------------------------------------------------------------ language detection


@dataclass(frozen=True, slots=True)
class _Detection:
    language: str
    high_evidence: bool


def _normalise_tag(tag: str | None) -> str | None:
    """Reduce 'fr-FR' to 'fr'. None when absent or when we have no table for it."""
    if tag is None:
        return None
    base = tag.strip().lower().split("-")[0]
    return base if base in _COMPILED else None


def _detect_language(raw: str, tokens: tuple[str, ...]) -> _Detection:
    letters = [char for char in raw if char.isalpha()]
    if letters:
        arabic = sum(1 for char in letters if _is_arabic(char))
        if arabic / len(letters) >= ARABIC_SCRIPT_MIN_RATIO:
            return _Detection("ar", True)  # script is evidence, not a guess
    overlap = {
        language: sum(1 for token in tokens if token in compiled.detection_stopwords)
        for language, compiled in _COMPILED.items()
        if compiled.detection_stopwords
    }
    ranked = sorted(overlap.items(), key=lambda item: (-item[1], item[0]))
    if ranked and ranked[0][1] > 0:
        runner_up = ranked[1][1] if len(ranked) > 1 else 0
        if ranked[0][1] - runner_up >= DETECTION_MIN_MARGIN:
            return _Detection(ranked[0][0], True)
    if any(char in _FRENCH_DIACRITICS for char in raw.casefold()):
        return _Detection("fr", True)
    return _Detection(DEFAULT_LANGUAGE, False)


# ------------------------------------------------------------------------- entry point


def analyse_subject(
    text: str,
    *,
    language: str | None = None,
    logger: LoggerPort | None = None,
) -> Subject:
    """Classify a user question into intent, domain and retrieval hints. No model, no network."""
    if not text or not text.strip():
        # Fail closed, and keep the question out of the error payload.
        raise FieldInvariantError("subject text must not be empty", text_chars=len(text or ""))

    tokens = _tokens(text)
    requested = _normalise_tag(language)
    detection = _Detection(requested, True) if requested else _detect_language(text, tokens)
    compiled = _COMPILED[detection.language]
    clitics = compiled.clitic_prefixes

    intent_scores, intent_hits = _score_axis(tokens, compiled.intent_cues, clitics)
    domain_scores, _ = _score_axis(tokens, compiled.domain_cues, clitics)
    intent_ranked = _ranked(intent_scores, _INTENT_ORDER)

    confidence = _confidence(
        intent_ranked,
        language_factor=1.0 if detection.high_evidence else LOW_LANGUAGE_EVIDENCE_FACTOR,
    )
    intent = (
        intent_ranked[0][0]
        if intent_ranked and confidence >= LOW_CONFIDENCE_THRESHOLD
        else SubjectIntent.UNKNOWN
    )

    subject = Subject(
        text=text,
        language=detection.language,
        intent=intent,
        domain=_pick_domain(_ranked(domain_scores, _DOMAIN_ORDER)),
        entities=_entities(
            tokens,
            stopwords=compiled.stopwords,
            suppressed=tuple(sorted({cue for hit in intent_hits for cue in hit})),
            clitics=clitics,
        ),
        confidence=confidence,
    )

    if logger is not None:
        if language is not None and requested is None:
            candidate = language.strip().lower()
            logger.warn(
                "subject.language_tag_unsupported",
                requested=candidate if _SAFE_TAG_RE.match(candidate) else None,
                tag_chars=len(language),
            )
        if not detection.high_evidence:
            logger.warn("subject.language_fallback", language=subject.language)
        # Identifiers and counts only: the question and its terms are personal data.
        logger.info("subject.analysed", **subject.log_fields())

    return subject


__all__ = ["DEFAULT_LANGUAGE", "SUPPORTED_LANGUAGES", "analyse_subject"]
