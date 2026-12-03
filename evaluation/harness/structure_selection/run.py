"""Measure structure-selection quality on the synthetic subject fixture set.

Standard library only. The modules under test are imported lazily, so an absent module is
reported as "could not run" instead of being mistaken for a bad score.

    python evaluation/harness/structure_selection/run.py [--json OUT] [--fail-under 0.9]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING or __package__ not in (None, ""):
    from .fixtures import CASES, FIXTURE_SET_ID, NEUTRAL_PROFILE_SPEC, Case
else:  # direct CLI invocation
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from fixtures import CASES, FIXTURE_SET_ID, NEUTRAL_PROFILE_SPEC, Case

SUITE_ID = "structure-selection"
_REPO_ROOT = Path(__file__).resolve().parents[3]
_SOURCE_ROOTS = (
    _REPO_ROOT / "services" / "worker-agent",
    _REPO_ROOT / "services" / "shared",
)


class Outcome(NamedTuple):
    case_id: str
    language: str
    detected_language: str
    expected_intent: str
    actual_intent: str
    expected_domain: str
    actual_domain: str
    expected_template_id: str
    actual_template_id: str
    confidence: float
    expect_baseline: bool
    baseline_fallback: bool


class _NullLogger:
    """This suite measures selection; the log-leak gate owns log contents."""

    def info(self, event: str, **fields: object) -> None: ...
    def warn(self, event: str, **fields: object) -> None: ...
    def error(self, event: str, **fields: object) -> None: ...


def _load_entry_points() -> dict[str, Any]:
    for root in _SOURCE_ROOTS:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
    from agents.structurer.selector import LOW_CONFIDENCE_THRESHOLD, select_structure  # type: ignore[import-not-found]
    from agents.structurer.subject import analyse_subject  # type: ignore[import-not-found]
    from agents.structurer.templates.registry import resolve_template  # type: ignore[import-not-found]
    from docagent_shared.evidence import EvidenceProfile
    from docagent_shared.subject import SubjectDomain, SubjectIntent

    return {
        "analyse_subject": analyse_subject,
        "select_structure": select_structure,
        "resolve_template": resolve_template,
        "EvidenceProfile": EvidenceProfile,
        "SubjectIntent": SubjectIntent,
        "SubjectDomain": SubjectDomain,
        "threshold": LOW_CONFIDENCE_THRESHOLD,
    }


def _neutral_profile(api: dict[str, Any]) -> Any:
    spec = dict(NEUTRAL_PROFILE_SPEC)
    # The fixture keeps languages as a tuple; EvidenceProfile wants a frozenset.
    languages = spec["languages"]
    assert isinstance(languages, tuple)
    spec["languages"] = frozenset(languages)
    return api["EvidenceProfile"](**spec)


def evaluate(case: Case, api: dict[str, Any], profile: Any) -> Outcome:
    subject = api["analyse_subject"](case.text, language=case.language)
    structure = api["select_structure"](
        subject, available=profile, logger=_NullLogger()
    )
    expected = api["resolve_template"](
        api["SubjectIntent"](case.expected_intent),
        api["SubjectDomain"](case.expected_domain),
    ).template.template_id
    return Outcome(
        case_id=case.case_id,
        language=case.language,
        detected_language=subject.language,
        expected_intent=case.expected_intent,
        actual_intent=str(subject.intent),
        expected_domain=case.expected_domain,
        actual_domain=str(subject.domain),
        expected_template_id=expected,
        actual_template_id=structure.template_id,
        confidence=round(float(subject.confidence), 4),
        expect_baseline=case.expect_baseline,
        baseline_fallback="low_confidence_baseline" in structure.adapted,
    )


def _rate(correct: int, total: int) -> float | None:
    return round(correct / total, 4) if total else None


def _block(outcomes: list[Outcome]) -> dict[str, Any]:
    total = len(outcomes)
    return {
        "n": total,
        "language_accuracy": _rate(
            sum(o.detected_language == o.language for o in outcomes), total
        ),
        "intent_accuracy": _rate(
            sum(o.actual_intent == o.expected_intent for o in outcomes), total
        ),
        "domain_accuracy": _rate(
            sum(o.actual_domain == o.expected_domain for o in outcomes), total
        ),
        "template_accuracy": _rate(
            sum(o.actual_template_id == o.expected_template_id for o in outcomes), total
        ),
        "baseline_fallback_rate": _rate(
            sum(o.baseline_fallback for o in outcomes), total
        ),
    }


def summarise(outcomes: list[Outcome], api: dict[str, Any]) -> dict[str, Any]:
    by_language: dict[str, list[Outcome]] = {}
    by_intent: dict[str, list[Outcome]] = {}
    for outcome in outcomes:
        by_language.setdefault(outcome.language, []).append(outcome)
        by_intent.setdefault(outcome.expected_intent, []).append(outcome)

    confusion = Counter(
        f"{o.expected_intent}>{o.actual_intent}"
        for o in outcomes
        if o.actual_intent != o.expected_intent
    )
    ambiguous = [o for o in outcomes if o.expect_baseline]
    clear = [o for o in outcomes if not o.expect_baseline]

    return {
        "suite": SUITE_ID,
        "fixture_set": FIXTURE_SET_ID,
        "config": {
            "evidence_profile": NEUTRAL_PROFILE_SPEC,
            "low_confidence_threshold": api["threshold"],
            "config_hash": config_hash(api),
        },
        "overall": _block(outcomes),
        "per_language": {
            lang: _block(group) for lang, group in sorted(by_language.items())
        },
        "per_expected_intent": {
            intent: _block(group) for intent, group in sorted(by_intent.items())
        },
        "intent_confusion": dict(
            sorted(confusion.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "baseline_fallback": {
            # An ambiguous subject should fall back; a clear one should not. Two different rates.
            "ambiguous_cases": len(ambiguous),
            "ambiguous_cases_that_fell_back": sum(
                o.baseline_fallback for o in ambiguous
            ),
            "clear_cases": len(clear),
            "clear_cases_that_fell_back": sum(o.baseline_fallback for o in clear),
            "unwanted_fallback_rate": _rate(
                sum(o.baseline_fallback for o in clear), len(clear)
            ),
        },
        "failures": [
            {
                "case_id": o.case_id,
                "language": o.language,
                "detected_language": o.detected_language,
                "expected_intent": o.expected_intent,
                "actual_intent": o.actual_intent,
                "expected_domain": o.expected_domain,
                "actual_domain": o.actual_domain,
                "expected_template_id": o.expected_template_id,
                "actual_template_id": o.actual_template_id,
                "confidence": o.confidence,
            }
            for o in outcomes
            if o.actual_intent != o.expected_intent
            or o.actual_domain != o.expected_domain
            or o.actual_template_id != o.expected_template_id
            or o.detected_language != o.language
        ],
    }


def config_hash(api: dict[str, Any]) -> str:
    """Reproducibility pin: fixture ids, the evidence profile and the confidence threshold."""
    payload = json.dumps(
        {
            "fixture_set": FIXTURE_SET_ID,
            "case_ids": [case.case_id for case in CASES],
            "profile": NEUTRAL_PROFILE_SPEC,
            "threshold": api["threshold"],
        },
        sort_keys=True,
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _format_block(name: str, block: dict[str, Any]) -> str:
    def pct(key: str) -> str:
        value = block[key]
        return "    n/a" if value is None else f"{value * 100:6.2f}%"

    return (
        f"  {name:<12} n={block['n']:<3} "
        f"lang={pct('language_accuracy')} intent={pct('intent_accuracy')} "
        f"domain={pct('domain_accuracy')} template={pct('template_accuracy')} "
        f"baseline={pct('baseline_fallback_rate')}"
    )


def render(report: dict[str, Any]) -> str:
    lines = [
        f"suite              {report['suite']}",
        f"fixture set        {report['fixture_set']}",
        f"config hash        {report['config']['config_hash']}",
        f"confidence gate    {report['config']['low_confidence_threshold']}",
        "",
        "overall",
        _format_block("all", report["overall"]),
        "",
        "per language",
    ]
    lines += [
        _format_block(lang, block) for lang, block in report["per_language"].items()
    ]
    lines += ["", "per expected intent"]
    lines += [
        _format_block(intent, block)
        for intent, block in report["per_expected_intent"].items()
    ]

    lines += ["", "intent confusion pairs (expected > actual)"]
    if report["intent_confusion"]:
        lines += [
            f"  {pair:<28} {count}"
            for pair, count in report["intent_confusion"].items()
        ]
    else:
        lines.append("  none")

    fallback = report["baseline_fallback"]
    lines += [
        "",
        "baseline fallback",
        (
            f"  ambiguous subjects  {fallback['ambiguous_cases_that_fell_back']}"
            f"/{fallback['ambiguous_cases']} fell back (should be all)"
        ),
        (
            f"  clear subjects      {fallback['clear_cases_that_fell_back']}"
            f"/{fallback['clear_cases']} fell back (should be none)"
        ),
    ]

    lines += ["", f"failing cases ({len(report['failures'])})"]
    if report["failures"]:
        # Case ids and labels only: the subject text is a user question and is never printed.
        lines += [
            f"  {f['case_id']:<12} {f['language']}->{f['detected_language']}  "
            f"intent {f['expected_intent']}>{f['actual_intent']:<10} "
            f"domain {f['expected_domain']}>{f['actual_domain']:<14} "
            f"conf {f['confidence']:.3f}"
            for f in report["failures"]
        ]
    else:
        lines.append("  none")
    return "\n".join(lines)


def run() -> dict[str, Any]:
    """Execute the suite and return the result record. The same entry point as the other three.

    Factored out of `main` so this suite satisfies the interface
    `tests/test_constraints.py::SUITE_MODULES` asserts for every suite -- `run` and a JSON CLI.
    It was the ONLY one of the four without a `run()`, which is why it was excluded from the
    offline and determinism checks; the exclusion was an interface gap, not a property of the
    suite, and it meant 333 lines plus 268 of fixtures were never checked for a forbidden import
    or for determinism.

    Takes no arguments, unlike the other three: the fixtures are the dataset here, compiled into
    `fixtures.py` rather than read from `datasets/`, so there is no path to pass. `ImportError`
    propagates -- a suite that cannot run emits no numbers, and `main` turns that into exit 2.
    """
    api = _load_entry_points()
    profile = _neutral_profile(api)
    outcomes = [evaluate(case, api, profile) for case in CASES]
    return summarise(outcomes, api)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Structure-selection quality suite.")
    parser.add_argument(
        "--json", type=Path, help="write the result record to this file"
    )
    parser.add_argument(
        "--fail-under",
        type=float,
        default=None,
        help="exit 1 when overall intent accuracy is below this fraction",
    )
    args = parser.parse_args(argv)

    try:
        report = run()
    except ImportError as error:
        # No numbers are emitted for a suite that could not run.
        print(f"{SUITE_ID}: COULD NOT RUN - {error}", file=sys.stderr)
        return 2

    print(render(report))

    if args.json:
        args.json.write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    if args.fail_under is not None:
        accuracy = report["overall"]["intent_accuracy"] or 0.0
        if accuracy < args.fail_under:
            print(
                f"\n{SUITE_ID}: FAIL intent accuracy {accuracy:.4f} < {args.fail_under}",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
