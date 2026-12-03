"""Measure retrieval and citation quality per corpus, language and document type. Stdlib only.

    .venv/bin/python evaluation/harness/rag_quality/run.py \
        --dataset evaluation/datasets/<id> --runs <run>.jsonl [--json] [--min-hit-rate 0.8]

This suite scores *recorded* retrieval runs against labelled questions. It retrieves nothing,
embeds nothing and calls no provider. Question text never enters a result record: queries are
identified by id, because a question is a user question.

What is measured, and what it must not be read as:
  hit_rate@k      a relevant chunk was retrieved    -- not that the answer was correct
  mrr@k / ndcg@k  how high the relevant chunks rank  -- not usefulness to a reader
  citation_*      citations match the labelled ones  -- not that the cited passage is true
  abstention      the run declined for lack of evidence -- the correct behaviour when unanswerable
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any, NamedTuple

# evaluation/harness is not an installed package: make `common` importable whether this file is
# run as a script or imported by the test suite.
_HARNESS_ROOT = str(Path(__file__).resolve().parents[1])
if _HARNESS_ROOT not in sys.path:
    sys.path.insert(0, _HARNESS_ROOT)

from common.dataset import DatasetRefused, dataset_ref, load_manifest
from common.privacy import assert_no_free_text
from common.records import UNMEASURED, InputError, load_jsonl, mean, rate

SUITE_ID = "rag-quality"
LABELS_RELPATH = Path("rag") / "labels.jsonl"
DEFAULT_K = 10

_LABEL_KEYS = ("query_id", "language", "corpus", "answerable")
_RUN_KEYS = ("query_id", "retrieved_chunk_ids")
# A retrieval label or run record is never about a person, and never carries the question text.
_FORBIDDEN_KEYS = (
    "user_id",
    "user",
    "actor",
    "email",
    "question",
    "question_text",
    "query_text",
    "prompt",
    "answer_text",
    "filename",
)


class Case(NamedTuple):
    query_id: str
    language: str
    corpus: str
    document_type: str
    answerable: bool
    k: int
    hit: bool
    reciprocal_rank: float
    ndcg: float
    relevant_count: int
    retrieved_relevant: int
    citation_precision: float | None
    citation_recall: float | None
    citation_exact: bool | None
    ungrounded_citations: int
    citations_made: int
    abstained: bool
    answered: bool


def _dcg(gains: list[float]) -> float:
    return sum(gain / math.log2(position + 2) for position, gain in enumerate(gains))


def _score_case(
    label: dict[str, Any], run_record: dict[str, Any], default_k: int
) -> Case:
    relevant = [str(c) for c in label.get("relevant_chunk_ids", [])]
    graded_raw = label.get("graded_relevance") or {}
    graded = {str(k): float(v) for k, v in graded_raw.items()}
    # Binary labels are graded 1; an explicit grade always wins.
    relevance = {chunk: graded.get(chunk, 1.0) for chunk in relevant}
    relevance.update({k: v for k, v in graded.items() if v > 0})

    k = int(run_record.get("k", default_k))
    retrieved = [str(c) for c in run_record["retrieved_chunk_ids"]][:k]
    gains = [relevance.get(chunk, 0.0) for chunk in retrieved]
    ideal = sorted(relevance.values(), reverse=True)[:k]
    ideal_dcg = _dcg(ideal)

    first = next((i for i, gain in enumerate(gains) if gain > 0), None)
    expected_citations = {str(c) for c in label.get("expected_citations", [])}
    made = [str(c) for c in run_record.get("citations", [])]
    made_set = set(made)

    answered = bool(
        run_record.get("answered", not run_record.get("insufficient_evidence", False))
    )

    if "expected_citations" not in label:
        precision = recall = None
        exact: bool | None = None
    else:
        hits = len(made_set & expected_citations)
        # An empty expected set with no citation made is a correct, complete answer: 1.0.
        precision = (
            (hits / len(made_set)) if made_set else (0.0 if expected_citations else 1.0)
        )
        recall = (hits / len(expected_citations)) if expected_citations else 1.0
        exact = made_set == expected_citations

    return Case(
        query_id=str(label["query_id"]),
        language=str(label["language"]),
        corpus=str(label["corpus"]),
        document_type=str(label.get("document_type", "unspecified")),
        answerable=bool(label["answerable"]),
        k=k,
        hit=first is not None,
        reciprocal_rank=0.0 if first is None else 1.0 / (first + 1),
        ndcg=0.0 if ideal_dcg == 0 else _dcg(gains) / ideal_dcg,
        relevant_count=len([c for c, gain in relevance.items() if gain > 0]),
        retrieved_relevant=len([gain for gain in gains if gain > 0]),
        citation_precision=precision,
        citation_recall=recall,
        citation_exact=exact,
        # A citation pointing outside what was retrieved is a fabricated reference, not a miss.
        ungrounded_citations=len(
            made_set - {str(c) for c in run_record["retrieved_chunk_ids"]}
        ),
        citations_made=len(made),
        abstained=bool(run_record.get("insufficient_evidence", False)) or not answered,
        answered=answered,
    )


def _block(cases: list[Case], *, min_population: int) -> dict[str, Any]:
    answerable = [c for c in cases if c.answerable]
    unanswerable = [c for c in cases if not c.answerable]
    cited = [c for c in cases if c.citation_precision is not None]
    return {
        "n": len(cases),
        "k_values": sorted({c.k for c in cases}),
        # Retrieval metrics are computed on answerable questions only: there is no relevant
        # chunk to rank for a question the corpus cannot answer.
        "answerable_n": len(answerable),
        "hit_rate": rate(
            sum(c.hit for c in answerable),
            len(answerable),
            min_population=min_population,
        ),
        "mrr": mean(
            [c.reciprocal_rank for c in answerable], min_population=min_population
        ),
        "ndcg": mean([c.ndcg for c in answerable], min_population=min_population),
        "recall_at_k": mean(
            [
                c.retrieved_relevant / c.relevant_count
                for c in answerable
                if c.relevant_count
            ],
            min_population=min_population,
        ),
        "citation_precision": mean(
            [c.citation_precision for c in cited if c.citation_precision is not None],
            min_population=min_population,
        ),
        "citation_recall": mean(
            [c.citation_recall for c in cited if c.citation_recall is not None],
            min_population=min_population,
        ),
        "citation_exact_set_rate": rate(
            sum(bool(c.citation_exact) for c in cited),
            len(cited),
            min_population=min_population,
        ),
        "ungrounded_citation_rate": rate(
            sum(c.ungrounded_citations for c in cases),
            sum(c.citations_made for c in cases),
            min_population=min_population,
        ),
        "insufficient_evidence_rate": rate(
            sum(c.abstained for c in cases), len(cases), min_population=min_population
        ),
        # The two halves of abstention, never one number: declining an unanswerable question is
        # correct, declining an answerable one is a miss, answering an unanswerable one is unsafe.
        "correct_abstention_rate": rate(
            sum(c.abstained for c in unanswerable),
            len(unanswerable),
            min_population=min_population,
        ),
        "wrongful_abstention_rate": rate(
            sum(c.abstained for c in answerable),
            len(answerable),
            min_population=min_population,
        ),
        "answered_when_unanswerable_rate": rate(
            sum(not c.abstained for c in unanswerable),
            len(unanswerable),
            min_population=min_population,
        ),
    }


def config_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()[:16]


def run(
    *,
    dataset_dir: Path | None = None,
    runs_path: Path | None = None,
    default_k: int = DEFAULT_K,
    min_population: int = 1,
) -> dict[str, Any]:
    """Score one recorded retrieval run. Returns the result record; raises only on invalid input."""
    record: dict[str, Any] = {
        "suite": SUITE_ID,
        "dataset": {"id": UNMEASURED, "version": UNMEASURED},
        "config": {
            "default_k": default_k,
            "min_population": min_population,
            "config_hash": UNMEASURED,
        },
        "inputs_present": False,
        "coverage": {
            "labelled_queries": 0,
            "run_records": 0,
            "paired_queries": 0,
            "missing_runs": 0,
            "unexpected_runs": 0,
            "languages_seen": [],
            "corpora_seen": [],
        },
        "overall": _block([], min_population=1),
        "per_language": {},
        "per_corpus": {},
        "per_document_type": {},
        "miss_reasons": {},
        "failing_query_ids": [],
    }
    if dataset_dir is None or runs_path is None:
        return record

    manifest = load_manifest(dataset_dir)
    record["dataset"] = dataset_ref(manifest)

    labels_path = dataset_dir / LABELS_RELPATH
    if not labels_path.is_file():
        raise InputError(
            f"{labels_path} is absent: this dataset carries no retrieval labels"
        )
    if not runs_path.is_file():
        return record

    labels = load_jsonl(
        labels_path, required_keys=_LABEL_KEYS, forbidden_keys=_FORBIDDEN_KEYS
    )
    runs = load_jsonl(
        runs_path, required_keys=_RUN_KEYS, forbidden_keys=_FORBIDDEN_KEYS
    )
    by_id = {str(r["query_id"]): r for r in runs}
    label_ids = {str(l["query_id"]) for l in labels}

    cases = [
        _score_case(label, by_id[str(label["query_id"])], default_k)
        for label in labels
        if str(label["query_id"]) in by_id
    ]
    if not cases:
        return record

    record["inputs_present"] = True
    record["config"]["config_hash"] = config_hash(
        {
            "dataset": record["dataset"],
            "query_ids": sorted(label_ids),
            "default_k": default_k,
            "min_population": min_population,
        }
    )
    record["coverage"] = {
        "labelled_queries": len(labels),
        "run_records": len(runs),
        "paired_queries": len(cases),
        "missing_runs": len(labels) - len(cases),
        "unexpected_runs": len([q for q in by_id if q not in label_ids]),
        "languages_seen": sorted({c.language for c in cases}),
        "corpora_seen": sorted({c.corpus for c in cases}),
    }

    by_language: dict[str, list[Case]] = {}
    by_corpus: dict[str, list[Case]] = {}
    by_type: dict[str, list[Case]] = {}
    for case in cases:
        by_language.setdefault(case.language, []).append(case)
        by_corpus.setdefault(case.corpus, []).append(case)
        by_type.setdefault(case.document_type, []).append(case)

    record["overall"] = _block(cases, min_population=min_population)
    record["per_language"] = {
        name: _block(group, min_population=min_population)
        for name, group in sorted(by_language.items())
    }
    record["per_corpus"] = {
        name: _block(group, min_population=min_population)
        for name, group in sorted(by_corpus.items())
    }
    record["per_document_type"] = {
        name: _block(group, min_population=min_population)
        for name, group in sorted(by_type.items())
    }
    # Query ids only: a miss is located, never quoted.
    reasons: Counter[str] = Counter()
    for case in cases:
        if case.answerable and not case.hit:
            reasons["no_relevant_chunk_retrieved"] += 1
        if case.answerable and case.abstained:
            reasons["abstained_on_answerable"] += 1
        if not case.answerable and not case.abstained:
            reasons["answered_when_unanswerable"] += 1
        if case.ungrounded_citations:
            reasons["citation_outside_retrieved_set"] += 1
    record["miss_reasons"] = dict(sorted(reasons.items()))
    record["failing_query_ids"] = sorted(
        c.query_id
        for c in cases
        if (c.answerable and not c.hit)
        or (c.answerable and c.abstained)
        or (not c.answerable and not c.abstained)
        or c.ungrounded_citations
    )
    assert_no_free_text(record)
    return record


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:>9.4f}"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:>9d}"
    return f"{value!s:>9}"


def render(record: dict[str, Any]) -> str:
    lines = [
        f"suite              {record['suite']}",
        f"dataset            {record['dataset']['id']} {record['dataset']['version']}",
        f"config hash        {record['config']['config_hash']}",
        f"default k          {record['config']['default_k']}",
        f"inputs present     {record['inputs_present']}",
        "",
        "coverage",
    ]
    lines += [
        f"  {k:<26}{_fmt(v)}"
        for k, v in record["coverage"].items()
        if not isinstance(v, list)
    ]

    def block(name: str, data: dict[str, Any]) -> list[str]:
        return [
            (
                f"  {name:<16} n={data['n']:<4} "
                f"hit={_fmt(data['hit_rate'])} mrr={_fmt(data['mrr'])} "
                f"ndcg={_fmt(data['ndcg'])} "
                f"cit_exact={_fmt(data['citation_exact_set_rate'])} "
                f"insuf={_fmt(data['insufficient_evidence_rate'])}"
            )
        ]

    for title, key in (
        ("overall", "overall"),
        ("per language", "per_language"),
        ("per corpus", "per_corpus"),
        ("per document type", "per_document_type"),
    ):
        lines += ["", title]
        if key == "overall":
            lines += block("all", record["overall"])
        else:
            for name, data in record[key].items():
                lines += block(name, data)
            if not record[key]:
                lines.append("  unmeasured")

    overall = record["overall"]
    lines += [
        "",
        "abstention (unanswerable questions must be declined, answerable ones must not)",
        f"  correct_abstention       {_fmt(overall['correct_abstention_rate'])}",
        f"  wrongful_abstention      {_fmt(overall['wrongful_abstention_rate'])}",
        f"  answered_when_unanswerable {_fmt(overall['answered_when_unanswerable_rate'])}",
        f"  ungrounded_citations     {_fmt(overall['ungrounded_citation_rate'])}",
        "",
        "miss reasons",
    ]
    lines += [
        f"  {reason:<34}{count}" for reason, count in record["miss_reasons"].items()
    ] or ["  none"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RAG quality suite.")
    parser.add_argument(
        "--dataset", type=Path, help="dataset directory holding MANIFEST.json"
    )
    parser.add_argument("--runs", type=Path, help="JSONL of recorded retrieval runs")
    parser.add_argument(
        "--json", action="store_true", help="print the result record on stdout"
    )
    parser.add_argument(
        "--out", type=Path, help="also write the result record to this file"
    )
    parser.add_argument(
        "--k", type=int, default=DEFAULT_K, help="cut-off when a run omits k"
    )
    parser.add_argument(
        "--min-population",
        type=int,
        default=1,
        help="groups smaller than this report unmeasured instead of a number",
    )
    parser.add_argument(
        "--min-hit-rate",
        type=float,
        default=None,
        help="exit 1 when overall hit rate is below this fraction",
    )
    args = parser.parse_args(argv)

    try:
        record = run(
            dataset_dir=args.dataset,
            runs_path=args.runs,
            default_k=args.k,
            min_population=args.min_population,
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
    if args.min_hit_rate is not None:
        hit = record["overall"]["hit_rate"]
        if hit == UNMEASURED or hit < args.min_hit_rate:
            print(
                f"{SUITE_ID}: FAIL hit_rate {hit} < {args.min_hit_rate}",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
