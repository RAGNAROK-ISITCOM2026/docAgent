"""Script detection and Arabic normalisation.

Normalisation here is **for matching only** — dictionary lookups, deduplication, search keys.
The Document IR always stores text exactly as the extractor produced it: no normalisation, no
reordering, no bidi rewriting. Arabic and Hebrew text that is reversed or re-shaped once can
never be recovered, so the stored form stays verbatim and only derived keys are normalised.
"""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum

TATWEEL = "ـ"

# Bidi and zero-width controls: meaningful in the source, noise in a matching key.
_INVISIBLE = "\u200b\u200c\u200d\u200e\u200f\u2060\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u061c\ufeff"
_INVISIBLE_RE = re.compile(f"[{_INVISIBLE}]")
_WHITESPACE_RE = re.compile(r"\s+")

# Letter folding applied for matching: alef forms, ya/alef-maksura, ta-marbuta, hamza carriers,
# and the Persian letters that leak into Modern Standard Arabic documents.
_ARABIC_LETTER_FOLD = {
    "آ": "ا",  # alef with madda
    "أ": "ا",  # alef with hamza above
    "إ": "ا",  # alef with hamza below
    "ٱ": "ا",  # alef wasla
    "ى": "ي",  # alef maksura -> ya
    "ة": "ه",  # ta marbuta -> ha
    "ؤ": "و",  # waw with hamza
    "ئ": "ي",  # ya with hamza
    "ک": "ك",  # keheh -> kaf
    "ی": "ي",  # farsi yeh -> ya
    "ھ": "ه",  # heh doachashmee -> ha
}
# Arabic-Indic and extended Arabic-Indic digits fold to ASCII digits.
_DIGIT_FOLD = {chr(0x0660 + i): str(i) for i in range(10)} | {
    chr(0x06F0 + i): str(i) for i in range(10)
}
_FOLD_TABLE = str.maketrans(_ARABIC_LETTER_FOLD | _DIGIT_FOLD | {TATWEEL: ""})

_ARABIC_BLOCKS = (
    (0x0600, 0x06FF),
    (0x0750, 0x077F),
    (0x0870, 0x089F),
    (0x08A0, 0x08FF),
    (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFF),
)
_LATIN_BLOCKS = (
    (0x0041, 0x005A),
    (0x0061, 0x007A),
    (0x00C0, 0x024F),
    (0x1E00, 0x1EFF),
)


class Script(StrEnum):
    ARABIC = "arabic"
    LATIN = "latin"
    DIGIT = "digit"
    OTHER = "other"


def _in_blocks(code: int, blocks: tuple[tuple[int, int], ...]) -> bool:
    return any(low <= code <= high for low, high in blocks)


def script_of_char(char: str) -> Script | None:
    """The script of one character, or None when it carries no script signal (space, punctuation,
    combining mark)."""
    category = unicodedata.category(char)
    code = ord(char)
    if category == "Nd":
        return Script.DIGIT
    if not category.startswith("L"):
        return None
    if _in_blocks(code, _ARABIC_BLOCKS):
        return Script.ARABIC
    if _in_blocks(code, _LATIN_BLOCKS):
        return Script.LATIN
    return Script.OTHER


def script_counts(text: str) -> dict[Script, int]:
    counts: dict[Script, int] = {script: 0 for script in Script}
    for char in text:
        script = script_of_char(char)
        if script is not None:
            counts[script] += 1
    return counts


def letter_count(text: str) -> int:
    counts = script_counts(text)
    return counts[Script.ARABIC] + counts[Script.LATIN] + counts[Script.OTHER]


def dominant_script(text: str) -> Script | None:
    """The script with the most letters, or None when the text holds no letters at all."""
    counts = script_counts(text)
    letters = {
        script: count
        for script, count in counts.items()
        if script is not Script.DIGIT and count > 0
    }
    if not letters:
        return None
    return max(sorted(letters), key=lambda script: letters[script])


def minor_script_ratio(text: str) -> float:
    """Share of letters belonging to the non-dominant script. 0.0 for single-script text."""
    counts = script_counts(text)
    letters = [counts[script] for script in (Script.ARABIC, Script.LATIN, Script.OTHER)]
    total = sum(letters)
    if total == 0:
        return 0.0
    return (total - max(letters)) / total


def strip_invisible(text: str) -> str:
    """Drop bidi and zero-width controls. Matching keys only — the IR keeps them."""
    return _INVISIBLE_RE.sub("", text)


def strip_marks(text: str) -> str:
    """Remove every combining mark: Arabic harakat and French accents alike."""
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn")


def normalise_arabic_for_matching(text: str) -> str:
    """Fold tatweel, diacritics, alef/ya/ta-marbuta variants and Arabic-Indic digits.

    Matching only: never call this on text that is about to be stored in the Document IR.
    """
    folded = unicodedata.normalize("NFKC", text)
    folded = strip_invisible(folded)
    folded = folded.translate(_FOLD_TABLE)
    folded = strip_marks(folded)
    # NFD decomposition can re-expose a tatweel-adjacent form; fold once more, cheaply.
    return folded.replace(TATWEEL, "")


def match_key(text: str) -> str:
    """Language-agnostic comparison key: Arabic folded, Latin case- and accent-folded,
    whitespace collapsed. Matching only; never stored, never logged."""
    key = normalise_arabic_for_matching(text)
    key = _WHITESPACE_RE.sub(" ", key).strip()
    return key.casefold()


__all__ = [
    "TATWEEL",
    "Script",
    "dominant_script",
    "letter_count",
    "match_key",
    "minor_script_ratio",
    "normalise_arabic_for_matching",
    "script_counts",
    "script_of_char",
    "strip_invisible",
    "strip_marks",
]
