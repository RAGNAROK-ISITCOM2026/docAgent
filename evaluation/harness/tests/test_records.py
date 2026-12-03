"""The arithmetic and input-contract helpers every suite depends on."""

from __future__ import annotations

import pytest
from common.records import (
    UNMEASURED,
    InputError,
    edit_distance,
    histogram,
    load_jsonl,
    mean,
    normalise_text,
    quantiles,
    rate,
)
from conftest import write_jsonl


class TestRate:
    def test_known_value(self) -> None:
        assert rate(3, 4) == 0.75

    def test_empty_population_is_unmeasured_not_zero(self) -> None:
        # The central rule: nothing measured must never look like a perfect or a terrible score.
        assert rate(0, 0) == UNMEASURED

    def test_population_below_threshold_is_suppressed(self) -> None:
        assert rate(2, 4, min_population=10) == UNMEASURED

    def test_population_at_threshold_is_published(self) -> None:
        assert rate(5, 10, min_population=10) == 0.5


class TestMean:
    def test_known_value(self) -> None:
        assert mean([0.0, 0.5, 1.0]) == 0.5

    def test_empty_is_unmeasured(self) -> None:
        assert mean([]) == UNMEASURED

    def test_thin_sample_is_suppressed(self) -> None:
        assert mean([0.5], min_population=3) == UNMEASURED


class TestQuantilesAndHistogram:
    def test_quantiles_nearest_rank(self) -> None:
        values = [0.1, 0.2, 0.3, 0.4, 0.5]
        result = quantiles(values, (0.5, 0.95))
        assert result == {"p50": 0.3, "p95": 0.5}

    def test_quantiles_of_nothing_are_unmeasured(self) -> None:
        assert quantiles([], (0.5,)) == {"p50": UNMEASURED}

    def test_histogram_bins_and_clamps(self) -> None:
        result = histogram([0.0, 0.05, 0.99, 1.0, 1.5, -0.2], bins=10)
        assert result["0.0-0.1"] == 3  # 0.0, 0.05 and the clamped -0.2
        assert result["0.9-1.0"] == 3  # 0.99, 1.0 and the clamped 1.5
        assert sum(result.values()) == 6


class TestEditDistance:
    def test_textbook_value(self) -> None:
        assert edit_distance("kitten", "sitting") == 3

    def test_identical_is_zero(self) -> None:
        assert edit_distance("abcde", "abcde") == 0

    def test_empty_reference(self) -> None:
        assert edit_distance("", "abc") == 3

    def test_token_sequences(self) -> None:
        assert edit_distance(["a", "b", "c"], ["a", "x", "c"]) == 1

    def test_prefix_suffix_trim_does_not_change_the_answer(self) -> None:
        assert edit_distance("prefix_MID_suffix", "prefix_XID_suffix") == 1

    def test_oversize_returns_none_rather_than_stalling(self) -> None:
        assert edit_distance("a" * 11, "a" * 11, cap=10) is None

    def test_arabic_substitution(self) -> None:
        assert edit_distance("المستأجر", "المستاجر") == 1


class TestNormalisation:
    def test_collapses_whitespace(self) -> None:
        assert normalise_text("  a \n b\t c ") == "a b c"

    def test_is_not_case_folding(self) -> None:
        assert normalise_text("Facture") == "Facture"

    def test_does_not_strip_arabic_diacritics(self) -> None:
        # Deliberate: a diacritic-insensitive CER is a different metric, recorded as unmeasured.
        assert normalise_text("مُحَمَّد") == "مُحَمَّد"


class TestLoadJsonl:
    def test_skips_blank_and_comment_lines(self, tmp_path) -> None:
        path = tmp_path / "a.jsonl"
        path.write_text('# note\n\n{"a": 1}\n', encoding="utf-8")
        assert load_jsonl(path) == [{"a": 1}]

    def test_malformed_line_names_the_line(self, tmp_path) -> None:
        path = tmp_path / "b.jsonl"
        path.write_text('{"a": 1}\nnot json\n', encoding="utf-8")
        with pytest.raises(InputError, match=r"b\.jsonl:2"):
            load_jsonl(path)

    def test_non_object_line_is_rejected(self, tmp_path) -> None:
        path = tmp_path / "c.jsonl"
        path.write_text("[1, 2]\n", encoding="utf-8")
        with pytest.raises(InputError, match="expected a JSON object"):
            load_jsonl(path)

    def test_missing_required_key_is_rejected(self, tmp_path) -> None:
        path = write_jsonl(tmp_path / "d.jsonl", [{"a": 1}])
        with pytest.raises(InputError, match=r"missing required key\(s\) \['b'\]"):
            load_jsonl(path, required_keys=("a", "b"))

    def test_forbidden_key_is_rejected_loudly(self, tmp_path) -> None:
        path = write_jsonl(tmp_path / "e.jsonl", [{"run_id": "r1", "user_id": "u-7"}])
        with pytest.raises(InputError, match="forbidden key"):
            load_jsonl(path, forbidden_keys=("user_id",))
