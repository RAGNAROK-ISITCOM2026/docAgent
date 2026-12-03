"""The structure-selection suite: the fourth suite, which had no test file at all.

It is the one suite in `harness/` that has actually produced a **recorded baseline**
(`baselines/structure-selection.md`), and until 2026-12-03 it was also the only one with no tests
and the only one excluded from `test_constraints.py`'s offline and determinism checks — 333 lines
of suite plus 268 of fixtures, unchecked, under a published number. That is the wrong way round:
the suite whose figures someone will quote is the one whose arithmetic most needs pinning.

What this file asserts, in order of importance:
  1. the suite is **deterministic**, because a baseline recorded from a non-deterministic suite is
     not a baseline;
  2. the `config_hash` is a real reproducibility pin — it moves when the fixtures, the threshold
     or the evidence profile move, and not otherwise;
  3. the arithmetic is right, including the distinction between `baseline_fallback_rate` and
     `unwanted_fallback_rate`, which are different claims and are easy to conflate;
  4. the suite **refuses** rather than emitting numbers when it cannot run;
  5. the fixtures carry no personal data and no real document content.
"""

from __future__ import annotations

import json

import pytest
from structure_selection.fixtures import CASES, FIXTURE_SET_ID, NEUTRAL_PROFILE_SPEC
from structure_selection.run import (
    SUITE_ID,
    config_hash,
    main,
    render,
    run,
    summarise,
)

ACCURACY_KEYS = (
    "language_accuracy",
    "intent_accuracy",
    "domain_accuracy",
    "template_accuracy",
    "baseline_fallback_rate",
)


@pytest.fixture(scope="module")
def report() -> dict:
    """One run, shared: the suite is deterministic, which `TestDeterminism` proves separately."""
    return run()


# --- 1. determinism ------------------------------------------------------------------------------


class TestDeterminism:
    def test_two_runs_are_byte_identical(self) -> None:
        """A baseline recorded from a non-deterministic suite is not a baseline."""
        assert json.dumps(run(), sort_keys=True) == json.dumps(run(), sort_keys=True)

    def test_the_rendered_table_is_byte_identical_too(self) -> None:
        """The human-readable form is what gets pasted into a baseline file."""
        assert render(run()) == render(run())

    def test_there_is_no_clock_or_randomness_in_the_record(self, report: dict) -> None:
        """A timestamp would make every run differ and hide a real change.

        Checked against the record's KEYS, not as a substring of the serialised blob: a
        substring scan for "now" matches the legitimate intent label "unknown", which is how a
        privacy-shaped assertion turns into a false positive and then gets deleted.
        """

        def keys(node: object) -> set[str]:
            if isinstance(node, dict):
                return set(node) | {k for value in node.values() for k in keys(value)}
            if isinstance(node, list):
                return {k for item in node for k in keys(item)}
            return set()

        forbidden = {
            "timestamp",
            "generated_at",
            "measured_at",
            "now",
            "random",
            "seed",
        }
        assert not keys(report) & forbidden


# --- 2. the config hash is a pin -----------------------------------------------------------------


class TestConfigHash:
    def test_it_is_stable_for_an_unchanged_configuration(self, report: dict) -> None:
        assert report["config"]["config_hash"] == config_hash({"threshold": 0.45})

    def test_it_moves_when_the_confidence_threshold_moves(self) -> None:
        """The threshold decides every fallback, so it must be inside the pin."""
        assert config_hash({"threshold": 0.45}) != config_hash({"threshold": 0.50})

    def test_it_is_sixteen_hex_characters(self, report: dict) -> None:
        digest = report["config"]["config_hash"]
        assert len(digest) == 16
        assert all(character in "0123456789abcdef" for character in digest)

    def test_it_covers_the_fixture_set_and_the_case_ids(self) -> None:
        """Documented as pinning fixture ids, the profile and the threshold — so prove it does.

        Asserted through the public helper rather than by reading its source, so the test holds
        if the implementation is rewritten.
        """
        from structure_selection import run as module

        baseline = config_hash({"threshold": 0.45})
        original_cases = module.CASES
        try:
            module.CASES = tuple(original_cases)[:-1]  # one fewer case
            assert config_hash({"threshold": 0.45}) != baseline
        finally:
            module.CASES = original_cases
        # And restoring it restores the hash, so the difference was the case set.
        assert config_hash({"threshold": 0.45}) == baseline

    def test_the_recorded_baselines_hash_still_matches(self, report: dict) -> None:
        """`baselines/structure-selection.md` records `4cae6cc38f81f0fc`.

        If the fixtures or the threshold change, this fails and the baseline must be re-measured
        rather than silently inherited by a different configuration.
        """
        assert report["config"]["config_hash"] == "4cae6cc38f81f0fc"


# --- 3. the arithmetic ---------------------------------------------------------------------------


class TestArithmetic:
    def test_the_overall_n_is_the_fixture_count(self, report: dict) -> None:
        assert report["overall"]["n"] == len(CASES) == 45

    def test_every_rate_is_a_fraction_or_none(self, report: dict) -> None:
        """Fractions, never percentages: the unit is declared in the baseline file."""
        blocks = [report["overall"], *report["per_language"].values()]
        blocks += list(report["per_expected_intent"].values())
        for block in blocks:
            for key in ACCURACY_KEYS:
                value = block[key]
                assert value is None or 0.0 <= value <= 1.0, (key, value)

    def test_the_per_language_blocks_partition_the_cases(self, report: dict) -> None:
        """Every case is counted exactly once, so no language is double-counted or dropped."""
        assert sum(block["n"] for block in report["per_language"].values()) == 45
        assert set(report["per_language"]) == {"ar", "en", "fr"}

    def test_the_per_intent_blocks_partition_the_cases_too(self, report: dict) -> None:
        assert sum(block["n"] for block in report["per_expected_intent"].values()) == 45

    def test_the_fixture_set_id_is_reported(self, report: dict) -> None:
        assert (
            report["fixture_set"] == FIXTURE_SET_ID == "structure-selection-subjects-v1"
        )

    def test_the_two_fallback_rates_are_different_claims(self, report: dict) -> None:
        """The distinction that makes this suite readable, and the easiest thing to conflate.

        `baseline_fallback_rate` counts EVERY fallback, including the ambiguous subjects that are
        supposed to fall back. `unwanted_fallback_rate` counts only clear subjects that fell back,
        which is the number that means something went wrong. Reporting the first as if it were
        the second would make a correctly-behaving suite look 20% broken.
        """
        fallback = report["baseline_fallback"]
        assert (
            fallback["ambiguous_cases"]
            == fallback["ambiguous_cases_that_fell_back"]
            == 6
        )
        assert fallback["clear_cases"] == 39
        assert fallback["clear_cases_that_fell_back"] == 3
        assert fallback["unwanted_fallback_rate"] == round(3 / 39, 4)
        assert report["overall"]["baseline_fallback_rate"] == round(9 / 45, 4)
        assert (
            fallback["unwanted_fallback_rate"]
            < report["overall"]["baseline_fallback_rate"]
        )

    def test_an_empty_outcome_list_reports_unmeasured_not_zero(self) -> None:
        """A rate over zero cases is not 0.0 — that would read as a total failure."""
        block = summarise([], {"threshold": 0.45})
        assert block["overall"]["n"] == 0
        for key in ACCURACY_KEYS:
            assert block["overall"][key] is None

    def test_a_confusion_pair_is_only_recorded_for_an_actual_miss(
        self, report: dict
    ) -> None:
        confusion = report["intent_confusion"]
        assert all(">" in pair for pair in confusion)
        assert all(
            expected != actual for expected, actual in (p.split(">") for p in confusion)
        )
        # Every miss collapses to `unknown` rather than to a different specific intent, which is
        # the fail-closed direction. If this ever stops holding it is a finding, not a flake.
        assert all(pair.endswith(">unknown") for pair in confusion)

    def test_the_failure_list_length_matches_the_misses(self, report: dict) -> None:
        """The `failures` list is the audit trail for every rate above it."""
        assert len(report["failures"]) == 15
        for failure in report["failures"]:
            assert failure["case_id"]
            assert 0.0 <= failure["confidence"] <= 1.0


# --- 4. it refuses rather than guessing ----------------------------------------------------------


class TestRefusal:
    def test_main_exits_2_when_the_modules_under_test_are_absent(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No numbers are emitted for a suite that could not run.

        Exit 2 is "could not run", distinct from exit 1 "ran and failed the threshold". A suite
        that cannot import its subject must never be mistaken for one that scored zero.
        """
        from structure_selection import run as module

        def refuse() -> dict:
            raise ImportError("agents.structurer is not importable")

        monkeypatch.setattr(module, "_load_entry_points", refuse)
        assert module.main([]) == 2
        captured = capsys.readouterr()
        assert "COULD NOT RUN" in captured.err
        assert "%" not in captured.out

    def test_run_propagates_the_import_error_rather_than_returning_a_record(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`run()` has no "partial result" return value, deliberately."""
        from structure_selection import run as module

        def refuse() -> dict:
            raise ImportError("nope")

        monkeypatch.setattr(module, "_load_entry_points", refuse)
        with pytest.raises(ImportError):
            module.run()

    def test_fail_under_exits_1_when_accuracy_is_below_the_floor(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Measured intent accuracy is 0.9333, so a floor of 0.99 must bite."""
        assert main(["--fail-under", "0.99"]) == 1
        assert "FAIL intent accuracy" in capsys.readouterr().err

    def test_fail_under_exits_0_when_accuracy_meets_the_floor(self) -> None:
        assert main(["--fail-under", "0.90"]) == 0

    def test_a_bare_run_exits_0_and_declares_no_threshold(self) -> None:
        """No `--fail-under` means no gate: the suite reports, it does not judge."""
        assert main([]) == 0

    def test_the_json_record_round_trips(self, tmp_path) -> None:
        destination = tmp_path / "record.json"
        assert main(["--json", str(destination)]) == 0
        written = json.loads(destination.read_text(encoding="utf-8"))
        assert written["suite"] == SUITE_ID == "structure-selection"
        assert written["overall"]["n"] == 45


# --- 5. the corpus rule --------------------------------------------------------------------------


class TestFixturesCarryNoPersonalData:
    def test_no_case_carries_an_email_or_a_filename(self) -> None:
        """`evaluation/README.md` section 5: no real document, no filename, no email."""
        blob = json.dumps([case._asdict() for case in CASES], ensure_ascii=False)
        assert "@" not in blob
        for extension in (".pdf", ".docx", ".xlsx", ".jpg", ".png"):
            assert extension not in blob.lower()

    def test_every_case_id_is_an_opaque_synthetic_label(self) -> None:
        """`<lang>-<intent>-<nn>` — no tenant, no person, nothing derived from a real document."""
        for case in CASES:
            parts = case.case_id.split("-")
            assert len(parts) == 3, case.case_id
            assert parts[0] in {"ar", "en", "fr"}
            assert parts[2].isdigit()

    def test_the_subjects_are_questions_not_document_content(self) -> None:
        """The subject is the user's own question. Bounded, so it cannot hold a pasted document.

        The field is `Case.text`; 200 characters is well under the contract's 2000-character
        `subject` cap and comfortably above the longest fixture, so this bites on a pasted
        document and not on a legitimately long question.
        """
        for case in CASES:
            assert 0 < len(case.text) <= 200, (case.case_id, len(case.text))

    def test_the_evidence_profile_is_counts_only(self) -> None:
        """The neutral profile must carry no text — it stands in for retrieved evidence."""
        for key, value in NEUTRAL_PROFILE_SPEC.items():
            assert isinstance(value, (int, float, list, tuple)), key
            if isinstance(value, (list, tuple)):
                # Language tags only — a short closed vocabulary, never free text.
                assert all(
                    isinstance(item, str) and len(item) <= 8 for item in value
                ), key

    def test_the_record_contains_no_tenant_identifier(self, report: dict) -> None:
        """This suite is rule-based and tenant-free; a tenant id here would be a leak path."""
        assert "tenant" not in json.dumps(report).lower()
