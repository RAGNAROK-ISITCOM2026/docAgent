"""Arabic normalisation — for matching only — and script detection."""

from __future__ import annotations

import pytest

from conftest import ARABIC_PLAIN, ARABIC_TEXT, BILINGUAL_LABEL, FRENCH_TEXT
from worker_ocr.textnorm import (
    TATWEEL,
    Script,
    dominant_script,
    letter_count,
    match_key,
    minor_script_ratio,
    normalise_arabic_for_matching,
    script_counts,
    script_of_char,
    strip_invisible,
    strip_marks,
)


def test_tatweel_is_folded_for_matching() -> None:
    assert normalise_arabic_for_matching("الـــمالية") == normalise_arabic_for_matching("المالية")
    assert TATWEEL not in normalise_arabic_for_matching("الـــمالية")


def test_diacritics_are_folded_for_matching() -> None:
    assert normalise_arabic_for_matching("مَحْضَر") == normalise_arabic_for_matching("محضر")


@pytest.mark.parametrize("alef", ["آ", "أ", "إ", "ٱ"])
def test_every_alef_form_folds_to_bare_alef(alef: str) -> None:
    assert normalise_arabic_for_matching(alef + "دارة") == normalise_arabic_for_matching("ادارة")


def test_alef_maksura_folds_to_ya() -> None:
    assert normalise_arabic_for_matching("علي") == normalise_arabic_for_matching("على")


def test_ta_marbuta_folds_to_ha() -> None:
    assert normalise_arabic_for_matching("إدارة") == normalise_arabic_for_matching("إداره")


def test_hamza_carriers_fold() -> None:
    assert normalise_arabic_for_matching("مسؤول") == normalise_arabic_for_matching("مسوول")
    assert normalise_arabic_for_matching("شئون") == normalise_arabic_for_matching("شيون")


@pytest.mark.parametrize(
    ("digits", "expected"),
    [("٢٠٢٦", "2026"), ("۲۰۲۶", "2026"), ("2026", "2026")],
)
def test_arabic_indic_digits_fold_to_ascii(digits: str, expected: str) -> None:
    assert normalise_arabic_for_matching(digits) == expected


def test_presentation_forms_fold_through_nfkc() -> None:
    # U+FEFB is the LAM-ALEF ligature; matching must see the two letters.
    assert normalise_arabic_for_matching("ﻻ") == normalise_arabic_for_matching("لا")


def test_the_full_arabic_sample_matches_its_plain_form() -> None:
    assert match_key(ARABIC_TEXT) == match_key(ARABIC_PLAIN)


def test_normalisation_is_idempotent() -> None:
    once = normalise_arabic_for_matching(ARABIC_TEXT)
    assert normalise_arabic_for_matching(once) == once


def test_normalisation_never_mutates_its_input() -> None:
    original = ARABIC_TEXT
    normalise_arabic_for_matching(original)
    match_key(original)
    assert original == ARABIC_TEXT
    assert TATWEEL in original  # the source string is untouched


def test_bidi_and_zero_width_controls_are_stripped_only_in_the_key() -> None:
    marked = "\u202bمجلس الإدارة\u202c"
    assert strip_invisible(marked) == "مجلس الإدارة"
    assert "\u202b" not in match_key(marked)
    assert "\u202b" in marked


def test_french_accents_and_case_fold_in_the_key() -> None:
    assert match_key("Procès-Verbal") == match_key("proces-verbal")
    assert match_key("  Réunion   du   conseil ") == "reunion du conseil"


def test_strip_marks_removes_combining_marks_in_both_scripts() -> None:
    assert strip_marks("é") == "e"
    assert strip_marks("مَحْضَر") == "محضر"


@pytest.mark.parametrize(
    ("char", "expected"),
    [
        ("م", Script.ARABIC),
        ("e", Script.LATIN),
        ("É", Script.LATIN),
        ("7", Script.DIGIT),
        ("٢", Script.DIGIT),
        (" ", None),
        ("-", None),
        ("あ", Script.OTHER),
    ],
)
def test_script_of_char(char: str, expected: Script | None) -> None:
    assert script_of_char(char) is expected


def test_script_counts_ignore_punctuation_and_spaces() -> None:
    counts = script_counts("ab م١")
    assert counts[Script.LATIN] == 2
    assert counts[Script.ARABIC] == 1
    assert counts[Script.DIGIT] == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (FRENCH_TEXT, Script.LATIN),
        (ARABIC_TEXT, Script.ARABIC),
        ("2026", None),
        ("", None),
    ],
)
def test_dominant_script(text: str, expected: Script | None) -> None:
    assert dominant_script(text) is expected


def test_minor_script_ratio_measures_the_mix() -> None:
    assert minor_script_ratio(FRENCH_TEXT) == 0.0
    assert minor_script_ratio(ARABIC_TEXT) == 0.0
    assert 0.0 < minor_script_ratio(BILINGUAL_LABEL) <= 0.5
    assert minor_script_ratio("") == 0.0


def test_letter_count_excludes_digits() -> None:
    assert letter_count("abc123") == 3
    assert letter_count("٢٠٢٦") == 0
