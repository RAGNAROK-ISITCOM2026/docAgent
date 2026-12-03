"""Measure OCR quality per language and per document type. Standard library only.

    .venv/bin/python evaluation/harness/ocr_quality/run.py \
        --dataset evaluation/datasets/<id> --predictions <run>.jsonl [--json] [--max-cer 0.05]

Inputs are files, not a running system: this suite scores a recorded OCR run against a dataset's
annotations. No OCR engine is invoked, nothing is downloaded, and an absent input yields
``unmeasured`` rather than a zero that would read as a perfect score.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, NamedTuple

# evaluation/harness is not an installed package: make `common` importable whether this file is
# run as a script or imported by the test suite.
_HARNESS_ROOT = str(Path(__file__).resolve().parents[1])
if _HARNESS_ROOT not in sys.path:
    sys.path.insert(0, _HARNESS_ROOT)

from common.dataset import DatasetRefused, dataset_ref, load_manifest
from common.privacy import assert_no_free_text
from common.records import (
    MAX_EDIT_CHARS,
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

SUITE_ID = "ocr-quality"
ANNOTATIONS_RELPATH = Path("ocr") / "annotations.jsonl"
NORMALISATION_ID = "nfkc.collapse-whitespace"
CONFIDENCE_PROBES = (0.01, 0.05, 0.5, 0.95, 0.99)

# A page record must identify itself and declare its language; everything else is optional.
_ANNOTATION_KEYS = ("document_id", "page", "language", "reference_text")
_PREDICTION_KEYS = ("document_id", "page", "text")
# Nothing in this suite is per person. A page carries no actor.
_FORBIDDEN_KEYS = (
    "user_id",
    "user",
    "actor",
    "author",
    "email",
    "filename",
    "file_name",
)


class Page(NamedTuple):
    document_id: str
    page: int
    language: str
    document_type: str
    ref_chars: int
    ref_words: int
    char_errors: int | None  # None: excluded, the page exceeded the edit-distance cap
    word_errors: int | None
    exact: bool
    confidence: float | None
    needs_review: bool | None
    needs_review_expected: bool | None


def _key(record: dict[str, Any]) -> tuple[str, int]:
    return (str(record["document_id"]), int(record["page"]))


def _score_page(
    annotation: dict[str, Any], prediction: dict[str, Any], cap: int
) -> Page:
    reference = normalise_text(str(annotation["reference_text"]))
    hypothesis = normalise_text(str(prediction["text"]))
    ref_words = reference.split()
    char_errors = edit_distance(reference, hypothesis, cap=cap)
    word_errors = edit_distance(ref_words, hypothesis.split(), cap=cap)
    confidence = prediction.get("confidence")
    return Page(
        document_id=str(annotation["document_id"]),
        page=int(annotation["page"]),
        language=str(annotation["language"]),
        document_type=str(annotation.get("document_type", "unspecified")),
        ref_chars=len(reference),
        ref_words=len(ref_words),
        char_errors=char_errors,
        word_errors=word_errors,
        exact=reference == hypothesis,
        confidence=None if confidence is None else float(confidence),
        needs_review=prediction.get("needs_review"),
        needs_review_expected=annotation.get("needs_review_expected"),
    )


def _block(pages: list[Page], *, min_population: int) -> dict[str, Any]:
    scored = [
        p for p in pages if p.char_errors is not None and p.word_errors is not None
    ]
    ref_chars = sum(p.ref_chars for p in scored)
    ref_words = sum(p.ref_words for p in scored)
    # Micro is the headline: it weights a page by its length, so a short header page cannot
    # dominate. Macro is reported beside it because a single catastrophic page hides in micro.
    per_page_cer = [
        p.char_errors / p.ref_chars
        for p in scored
        if p.ref_chars and p.char_errors is not None
    ]
    per_page_wer = [
        p.word_errors / p.ref_words
        for p in scored
        if p.ref_words and p.word_errors is not None
    ]

    flagged = [p for p in pages if p.needs_review is not None]
    labelled = [p for p in flagged if p.needs_review_expected is not None]
    should = [p for p in labelled if p.needs_review_expected]
    should_not = [p for p in labelled if not p.needs_review_expected]

    return {
        "n": len(pages),
        "pages_scored": len(scored),
        "pages_excluded_oversized": len(pages) - len(scored),
        "ref_chars": ref_chars,
        "ref_words": ref_words,
        "cer_micro": rate(
            sum(p.char_errors for p in scored if p.char_errors is not None),
            ref_chars,
            min_population=min_population,
        ),
        "cer_macro": mean(per_page_cer, min_population=min_population),
        "wer_micro": rate(
            sum(p.word_errors for p in scored if p.word_errors is not None),
            ref_words,
            min_population=min_population,
        ),
        "wer_macro": mean(per_page_wer, min_population=min_population),
        "exact_match_rate": rate(
            sum(p.exact for p in scored), len(scored), min_population=min_population
        ),
        "needs_review_rate": rate(
            sum(bool(p.needs_review) for p in flagged),
            len(flagged),
            min_population=min_population,
        ),
        # The unsafe direction: a page a correct pipeline would have flagged and did not.
        "needs_review_miss_rate": rate(
            sum(not p.needs_review for p in should),
            len(should),
            min_population=min_population,
        ),
        "needs_review_over_flag_rate": rate(
            sum(bool(p.needs_review) for p in should_not),
            len(should_not),
            min_population=min_population,
        ),
        "confidence_quantiles": quantiles(
            [p.confidence for p in pages if p.confidence is not None], CONFIDENCE_PROBES
        ),
    }


def _empty_block() -> dict[str, Any]:
    block = _block([], min_population=1)
    return block


def config_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()[:16]


def run(
    *,
    dataset_dir: Path | None = None,
    predictions_path: Path | None = None,
    min_population: int = 1,
    max_edit_chars: int = MAX_EDIT_CHARS,
) -> dict[str, Any]:
    """Score one recorded OCR run. Returns the result record; raises only on invalid input."""
    record: dict[str, Any] = {
        "suite": SUITE_ID,
        "dataset": {"id": UNMEASURED, "version": UNMEASURED},
        "config": {
            "normalisation": NORMALISATION_ID,
            "max_edit_chars": max_edit_chars,
            "min_population": min_population,
            "config_hash": UNMEASURED,
        },
        "inputs_present": False,
        "coverage": {
            "annotated_pages": 0,
            "predicted_pages": 0,
            "paired_pages": 0,
            "missing_predictions": 0,
            "unexpected_predictions": 0,
            "languages_seen": [],
        },
        "overall": _empty_block(),
        "per_language": {},
        "per_document_type": {},
        "confidence_histogram": {},
    }
    if dataset_dir is None or predictions_path is None:
        return record

    manifest = load_manifest(dataset_dir)  # refuses a dataset with no provenance
    record["dataset"] = dataset_ref(manifest)

    annotations_path = dataset_dir / ANNOTATIONS_RELPATH
    if not annotations_path.is_file():
        raise InputError(
            f"{annotations_path} is absent: this dataset carries no OCR annotations"
        )
    if not predictions_path.is_file():
        return record  # a run that produced no file is unmeasured, not a zero-error run

    annotations = load_jsonl(
        annotations_path, required_keys=_ANNOTATION_KEYS, forbidden_keys=_FORBIDDEN_KEYS
    )
    predictions = load_jsonl(
        predictions_path, required_keys=_PREDICTION_KEYS, forbidden_keys=_FORBIDDEN_KEYS
    )
    by_key = {_key(p): p for p in predictions}
    annotated_keys = {_key(a) for a in annotations}

    pages = [
        _score_page(a, by_key[_key(a)], max_edit_chars)
        for a in annotations
        if _key(a) in by_key
    ]
    if not pages:
        return record

    record["inputs_present"] = True
    record["config"]["config_hash"] = config_hash(
        {
            "dataset": record["dataset"],
            "pages": sorted(f"{d}:{p}" for d, p in annotated_keys),
            "normalisation": NORMALISATION_ID,
            "max_edit_chars": max_edit_chars,
            "min_population": min_population,
        }
    )
    record["coverage"] = {
        "annotated_pages": len(annotations),
        "predicted_pages": len(predictions),
        "paired_pages": len(pages),
        "missing_predictions": len(annotations) - len(pages),
        "unexpected_predictions": len([k for k in by_key if k not in annotated_keys]),
        "languages_seen": sorted({p.language for p in pages}),
    }

    by_language: dict[str, list[Page]] = {}
    by_type: dict[str, list[Page]] = {}
    for page in pages:
        by_language.setdefault(page.language, []).append(page)
        by_type.setdefault(page.document_type, []).append(page)

    record["overall"] = _block(pages, min_population=min_population)
    record["per_language"] = {
        language: _block(group, min_population=min_population)
        for language, group in sorted(by_language.items())
    }
    record["per_document_type"] = {
        name: _block(group, min_population=min_population)
        for name, group in sorted(by_type.items())
    }
    record["confidence_histogram"] = histogram(
        [p.confidence for p in pages if p.confidence is not None]
    )
    assert_no_free_text(record)  # identifiers, labels and numbers only
    return record


def _fmt(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:>9.4f}" if isinstance(value, float) else f"{value:>9d}"
    return f"{value!s:>9}"


def render(record: dict[str, Any]) -> str:
    lines = [
        f"suite              {record['suite']}",
        f"dataset            {record['dataset']['id']} {record['dataset']['version']}",
        f"config hash        {record['config']['config_hash']}",
        f"normalisation      {record['config']['normalisation']}",
        f"inputs present     {record['inputs_present']}",
        "",
        "coverage",
    ]
    lines += [
        f"  {k:<24}{_fmt(v)}"
        for k, v in record["coverage"].items()
        if not isinstance(v, list)
    ]
    lines.append(
        f"  {'languages_seen':<24}{','.join(record['coverage']['languages_seen']) or '-'}"
    )

    def block(name: str, data: dict[str, Any]) -> list[str]:
        return [
            (
                f"  {name:<14} n={data['n']:<4} "
                f"cer={_fmt(data['cer_micro'])} wer={_fmt(data['wer_micro'])} "
                f"exact={_fmt(data['exact_match_rate'])} "
                f"review={_fmt(data['needs_review_rate'])} "
                f"miss={_fmt(data['needs_review_miss_rate'])}"
            )
        ]

    lines += ["", "overall (cer/wer are micro-averaged)"] + block(
        "all", record["overall"]
    )
    lines += ["", "per language"]
    for name, data in record["per_language"].items():
        lines += block(name, data)
    lines += ["", "per document type"]
    for name, data in record["per_document_type"].items():
        lines += block(name, data)
    lines += ["", "page confidence quantiles"]
    lines += [
        f"  {probe:<14}{_fmt(value)}"
        for probe, value in record["overall"]["confidence_quantiles"].items()
    ]
    lines += ["", "page confidence histogram"]
    lines += [
        f"  {bucket:<14}{count}"
        for bucket, count in record["confidence_histogram"].items()
    ]
    if not record["confidence_histogram"]:
        lines.append("  unmeasured")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OCR quality suite.")
    parser.add_argument(
        "--dataset", type=Path, help="dataset directory holding MANIFEST.json"
    )
    parser.add_argument(
        "--predictions", type=Path, help="JSONL of recorded OCR page outputs"
    )
    parser.add_argument(
        "--json", action="store_true", help="print the result record on stdout"
    )
    parser.add_argument(
        "--out", type=Path, help="also write the result record to this file"
    )
    parser.add_argument(
        "--min-population",
        type=int,
        default=1,
        help="groups smaller than this report unmeasured instead of a number",
    )
    parser.add_argument(
        "--max-edit-chars",
        type=int,
        default=MAX_EDIT_CHARS,
        help="pages longer than this are excluded from CER/WER and counted instead",
    )
    parser.add_argument(
        "--max-cer",
        type=float,
        default=None,
        help="exit 1 when overall micro CER exceeds this fraction",
    )
    args = parser.parse_args(argv)

    try:
        record = run(
            dataset_dir=args.dataset,
            predictions_path=args.predictions,
            min_population=args.min_population,
            max_edit_chars=args.max_edit_chars,
        )
    except DatasetRefused as error:
        print(f"{SUITE_ID}: DATASET REFUSED - {error}", file=sys.stderr)
        return 3
    except InputError as error:
        print(f"{SUITE_ID}: INVALID INPUT - {error}", file=sys.stderr)
        return 3

    print(
        json.dumps(record, indent=2, ensure_ascii=False)
        if args.json
        else render(record)
    )
    if args.out:
        args.out.write_text(
            json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    if not record["inputs_present"]:
        print(f"{SUITE_ID}: NOTHING MEASURED - inputs absent", file=sys.stderr)
        return 2
    if args.max_cer is not None:
        cer = record["overall"]["cer_micro"]
        if cer == UNMEASURED or cer > args.max_cer:
            print(f"{SUITE_ID}: FAIL cer_micro {cer} > {args.max_cer}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
