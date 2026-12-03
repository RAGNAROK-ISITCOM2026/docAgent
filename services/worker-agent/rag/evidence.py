"""Evidence Pack assembly and the text-free EvidenceProfile handed to structure selection."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Sequence

from docagent_shared.errors import NoEvidenceError
from docagent_shared.evidence import (
    EvidencePack,
    EvidenceProfile,
    ScoredChunk,
    SectionAssignment,
)
from docagent_shared.ids import ChunkId
from docagent_shared.ports import ClockPort
from docagent_shared.subject import Subject

# A chunk counts as numeric-dense when at least this share of its tokens are numbers.
NUMERIC_DENSITY_RATIO = 0.15
MIN_NUMERIC_TOKENS = 2
# A script counts towards the profile's languages once it reaches this share of the letters,
# and only once the chunk has enough letters to be worth labelling at all.
SCRIPT_SHARE = 0.2
MIN_LETTERS_FOR_LANGUAGE = 8

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
# Arabic-Indic (U+0660) and extended Arabic-Indic (U+06F0) digits folded to ASCII.
_DIGIT_FOLD = str.maketrans(
    {chr(0x0660 + i): str(i) for i in range(10)} | {chr(0x06F0 + i): str(i) for i in range(10)}
)
_ARABIC_DIACRITICS = re.compile("[ً-ٰٟـ]")
_ALEF_FORMS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})
_ARABIC_LETTERS = re.compile("[ؠ-يٮ-ۓ]")
_LATIN_LETTERS = re.compile("[A-Za-zÀ-ɏ]")
_NUMERIC_TOKEN = re.compile(r"\A\d+\Z")

# Day/month/year in any order and with any dash, after Arabic-Indic digits are folded to ASCII.
_DATE_SEPARATOR = "[./" + "".join(chr(c) for c in range(0x2010, 0x2016)) + "-]"
_NUMERIC_DATE = re.compile(
    rf"\b\d{{1,4}}{_DATE_SEPARATOR}\d{{1,2}}(?:{_DATE_SEPARATOR}\d{{1,4}})?\b"
)
# Deaccented and alef-unified month names. Arabic "آب" (August) and "صفر" (Safar) are
# omitted: they collide with common words, and a missed date is safer than a false timeline.
_MONTH_NAMES = (
    "janvier",
    "fevrier",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "aout",
    "septembre",
    "octobre",
    "novembre",
    "decembre",
    "january",
    "february",
    "march",
    "april",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "يناير",
    "فبراير",
    "مارس",
    "ابريل",
    "مايو",
    "يونيو",
    "يوليو",
    "اغسطس",
    "سبتمبر",
    "اكتوبر",
    "نوفمبر",
    "ديسمبر",
    "كانون الثاني",
    "شباط",
    "اذار",
    "نيسان",
    "ايار",
    "حزيران",
    "تموز",
    "ايلول",
    "تشرين الاول",
    "تشرين الثاني",
    "كانون الاول",
    "جانفي",
    "فيفري",
    "افريل",
    "جوان",
    "جويلية",
    "اوت",
    "محرم",
    "ربيع الاول",
    "ربيع الثاني",
    "جمادى الاولى",
    "جمادى الاخرة",
    "رجب",
    "شعبان",
    "رمضان",
    "شوال",
    "ذو القعدة",
    "ذو الحجة",
)
_MONTH_ALT = "|".join(sorted(_MONTH_NAMES, key=len, reverse=True))
_MONTH_PATTERN = re.compile(rf"\b(?:{_MONTH_ALT})\b")
# A month with the day and year around it, so a date is not mistaken for a table of figures.
_DATE_EXPRESSION = re.compile(rf"(?:\d{{1,4}}\s+)?\b(?:{_MONTH_ALT})\b(?:\s+\d{{1,4}})?")
_FRENCH_CUES = frozenset(
    (
        "le",
        "la",
        "les",
        "des",
        "une",
        "dans",
        "pour",
        "est",
        "aux",
        "par",
        "sur",
        "que",
        "qui",
        "cette",
        "selon",
        "avec",
        "sont",
        "ete",
        "etre",
        "contrat",
        "societe",
    )
)


def _fold(text: str) -> str:
    """Digit, diacritic and case folding so one matcher serves fr, ar and en."""
    folded = unicodedata.normalize("NFKC", text).casefold().translate(_DIGIT_FOLD)
    folded = _ARABIC_DIACRITICS.sub("", folded)
    return folded.translate(_ALEF_FORMS)


def _latin_deaccent(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(c for c in decomposed if not (unicodedata.combining(c) and ord(c) < 0x0590))


def has_date(text: str) -> bool:
    """True when the chunk carries a recognisable fr/ar/en date form."""
    folded = _latin_deaccent(_fold(text))
    return bool(_NUMERIC_DATE.search(folded) or _MONTH_PATTERN.search(folded))


def is_numeric_dense(text: str) -> bool:
    """True when numbers dominate the chunk, e.g. a table of figures."""
    normalised = _latin_deaccent(_fold(text))
    # Dates are stripped first: a dated sentence is a timeline cue, not a figures table.
    without_dates = _DATE_EXPRESSION.sub(" ", _NUMERIC_DATE.sub(" ", normalised))
    tokens = _WORD.findall(without_dates)
    if not tokens:
        return False
    numeric = sum(1 for token in tokens if _NUMERIC_TOKEN.match(token))
    return numeric >= MIN_NUMERIC_TOKENS and numeric / len(tokens) >= NUMERIC_DENSITY_RATIO


def detect_languages(text: str) -> frozenset[str]:
    """Script- and cue-based detection; the Chunk contract carries no language field."""
    arabic = len(_ARABIC_LETTERS.findall(text))
    latin = len(_LATIN_LETTERS.findall(text))
    total = arabic + latin
    if total < MIN_LETTERS_FOR_LANGUAGE:
        return frozenset()
    found: set[str] = set()
    if arabic / total >= SCRIPT_SHARE:
        found.add("ar")
    if latin / total >= SCRIPT_SHARE:
        tokens = frozenset(_WORD.findall(_latin_deaccent(_fold(text))))
        found.add("fr" if tokens & _FRENCH_CUES else "en")
    return frozenset(found)


def build_evidence_pack(
    subject: Subject,
    chunks: Sequence[ScoredChunk],
    *,
    corpus_id: str,
    clock: ClockPort,
    truncated: bool = False,
    allow_empty: bool = False,
) -> EvidencePack:
    """Assemble the pack. Empty evidence fails closed by default; a caller that renders the
    absence of evidence — an UNSUPPORTED section is a finding — asks for it with allow_empty."""
    if not chunks and not allow_empty:
        raise NoEvidenceError("no evidence to pack", corpus_id=corpus_id)
    return EvidencePack(
        subject=subject,
        chunks=tuple(chunks),
        retrieved_at=clock.now(),
        corpus_id=corpus_id,
        truncated=truncated,
    )


def _section_offset(section_id: str, modulo: int) -> int:
    # blake2b, not hash(): PYTHONHASHSEED must not change a report's evidence order.
    digest = hashlib.blake2b(section_id.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % modulo


def section_chunks(
    pack: EvidencePack, section_id: str, *, limit: int | None = None
) -> tuple[ScoredChunk, ...]:
    """Every section may cite the whole pack, ordered round-robin across documents and rotated
    by a stable hash of section_id, so sections lead with different documents and a limit cuts
    a balanced subset instead of one document's chunks."""
    if not pack.chunks:
        return ()
    grouped: dict[str, list[ScoredChunk]] = {}
    for scored in pack.ranked():
        grouped.setdefault(scored.chunk.provenance.document_id, []).append(scored)

    documents = sorted(grouped, key=lambda doc: (-grouped[doc][0].effective_score, doc))
    rotation = _section_offset(section_id, len(documents))
    rotated = documents[rotation:] + documents[:rotation]

    ordered: list[ScoredChunk] = []
    for rank in range(max(len(group) for group in grouped.values())):
        for document_id in rotated:
            group = grouped[document_id]
            if rank < len(group):
                ordered.append(group[rank])
    return tuple(ordered[:limit] if limit is not None else ordered)


def with_section_assignments(
    pack: EvidencePack, section_ids: Sequence[str], *, per_section: int | None = None
) -> EvidencePack:
    """Freeze the section_chunks rule into the pack so EvidencePack.for_section returns it."""
    assignments = tuple(
        SectionAssignment(
            section_id=section_id,
            chunk_ids=tuple(
                ChunkId(scored.chunk.chunk_id)
                for scored in section_chunks(pack, section_id, limit=per_section)
            ),
        )
        for section_id in dict.fromkeys(section_ids)
    )
    # Rebuilt rather than model_copy'd, so the pack's own assignment invariants re-run.
    return EvidencePack(
        subject=pack.subject,
        chunks=pack.chunks,
        retrieved_at=pack.retrieved_at,
        corpus_id=pack.corpus_id,
        truncated=pack.truncated,
        assignments=assignments,
    )


def profile_evidence(pack: EvidencePack) -> EvidenceProfile:
    """Reduce the pack to statistics. No passage text crosses this boundary, so untrusted
    retrieved content can never influence structure selection."""
    documents = {scored.chunk.provenance.document_id for scored in pack.chunks}
    languages: set[str] = set()
    with_dates = 0
    numeric_dense = 0
    for scored in pack.chunks:
        text = scored.chunk.text
        with_dates += 1 if has_date(text) else 0
        numeric_dense += 1 if is_numeric_dense(text) else 0
        languages |= detect_languages(text)
    return EvidenceProfile(
        chunk_count=len(pack.chunks),
        distinct_documents=len(documents),
        chunks_with_dates=with_dates,
        numeric_dense_chunks=numeric_dense,
        max_score=max((scored.effective_score for scored in pack.chunks), default=0.0),
        languages=frozenset(languages),
    )
