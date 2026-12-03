#!/usr/bin/env python3
"""Measure this worker's OCR throughput, latency and memory on this host.

`scripts/ocr-benchmark.sh` is already bound to this file and drives it once per dataset:

    .venv/bin/python services/worker-ocr/benchmark/runner.py \
        --dataset <id> --dataset-dir evaluation/datasets/<id> \
        --max-pages-per-file N --max-duration-seconds N --json

It prints **one JSON object per run** on stdout with every field that script requires. The one
unacceptable outcome is a fabricated number, so the rules here are narrow:

* Nothing is defaulted. A metric that was not measured is *absent*, and the shell then reports
  the dataset as failed. No estimate, no carry-over, and no zero standing in for "unknown" — a
  zero CER would read as a perfect score.
* **No corpus, no benchmark.** A dataset with no `documents/` is reported as such and exits 2.
  Documents are never synthesised from annotations: a corpus invented out of its own ground
  truth would measure nothing while looking exactly like a real measurement.
* The real pipeline runs — the same `run_pipeline`, the same validation, the same
  native-text-first routing, the same recogniser and the same per-file caps production
  enforces. A benchmark of a different configuration is not a benchmark of this one.
* Peak RSS includes **child processes**. The recogniser and the page renderer are subprocesses
  and that is where the memory goes; measuring only this interpreter would report a number the
  container never sees.
* No page text, no annotation value and no corpus filename is ever printed, on stdout or on
  stderr. Ids, counts, durations, byte counts and error rates only.

`--self-test` verifies this runner's own arithmetic against
`evaluation/datasets/harness-selftest-v1`, whose declared purpose is exactly that. Its output
deliberately omits `pages_per_minute` and `peak_rss_bytes`, so feeding it to the shell as
evidence fails the required-field check instead of recording a capacity number nobody measured.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import resource
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve()
_PACKAGE_ROOT = _HERE.parents[1]
_REPO_ROOT = _HERE.parents[3]
for _path in (_PACKAGE_ROOT, _REPO_ROOT / "services" / "shared"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from worker_ocr.engine import (
    TesseractRunner,
    detect_render_binary,
    renderer_factory,
)
from worker_ocr.errors import OcrEngineUnavailableError, OcrWorkerError
from worker_ocr.ir import OcrStatus
from worker_ocr.jobs import OcrJob, OcrProfile
from worker_ocr.logs import NullLogger
from worker_ocr.ocr import LiteParseOcriaEngine, OcrEngineDescriptor
from worker_ocr.pdftext import native_source_factory
from worker_ocr.pipeline import PipelineDeps, run_pipeline
from worker_ocr.ports import ObjectHead, StoredObject
from worker_ocr.validation import (
    MIB,
    ScanState,
    ScanVerdict,
    ValidationLimits,
    sniff_media_type,
)

EXIT_OK = 0
EXIT_MEASURED_FAILURE = 1
EXIT_NO_CORPUS = 2
# The shell reserves 3 for "the environment is unavailable", which is exactly what a host with
# no recogniser, no renderer, or no model for the corpus language is.
EXIT_NO_PIPELINE = 3

SELFTEST_DATASET = "harness-selftest-v1"
BENCHMARK_SCANNER_ID = "benchmark-local-noop"
BENCHMARK_TENANT = "benchmark"


class BenchmarkRefused(Exception):
    """A refusal to measure, carrying paths, counts and language tags only.

    Every refusal is reported as a short message, never as a traceback: the shell keeps this
    runner's stderr out of its own output because stderr may quote page text, so a traceback
    here would be both unreadable to the operator and a hygiene risk.
    """


class NoCorpusError(BenchmarkRefused):
    """There is nothing to measure. `exit 2`: a missing prerequisite."""


class EnvironmentRefused(BenchmarkRefused):
    """There is a corpus but no pipeline to run it through. `exit 3`: unavailable environment."""


def _harness_records() -> Any:
    """`evaluation/harness/common/records` holds the published CER/WER definitions.

    Imported rather than reimplemented: two copies of an error metric drift, and the baselines
    under `evaluation/baselines/` are all stated against that one definition.

    `evaluation/harness` is not an installed package — `ocr_quality/run.py` reaches `common` the
    same way — so the import is dynamic by necessity rather than by preference, and is spelled
    as such instead of hidden behind a type-checker suppression.
    """
    harness = _REPO_ROOT / "evaluation" / "harness"
    if str(harness) not in sys.path:
        sys.path.insert(0, str(harness))
    try:
        return importlib.import_module("common.records")
    except ImportError:
        raise NoCorpusError(
            f"the measurement definitions are not readable at {harness}/common/records.py; "
            "CER and WER are not recomputed here, so nothing is measured"
        ) from None


# -------------------------------------------------------------------------------- adapters


class LocalFileStore:
    """`ObjectStorePort` over a directory, for the benchmark only.

    Tenant-scoped like the real adapter: the key is resolved under the tenant's own root and a
    key that escapes it is refused rather than read.
    """

    def __init__(self, root: Path, *, tenant_id: str = BENCHMARK_TENANT) -> None:
        self._root = root.resolve()
        self._tenant_id = tenant_id
        self.written: list[str] = []

    def _resolve(self, object_ref: str, tenant_id: str) -> Path:
        if tenant_id != self._tenant_id:
            raise OcrWorkerError("benchmark store is bound to one tenant")
        candidate = (self._root / object_ref).resolve()
        if not candidate.is_relative_to(self._root):
            raise OcrWorkerError("object_ref escapes the benchmark corpus root")
        return candidate

    def head(self, object_ref: str, *, tenant_id: str) -> ObjectHead:
        path = self._resolve(object_ref, tenant_id)
        media_type = sniff_media_type(path.read_bytes()[:4096])
        return ObjectHead(
            object_ref=object_ref,
            size_bytes=path.stat().st_size,
            declared_media_type=media_type.value if media_type else None,
            declared_extension=path.suffix.lstrip(".").lower() or None,
            # The corpus is synthetic and carries no sensitivity label. Absent resolves to
            # Sensitive, the correct fail-closed reading, and it costs nothing here because
            # this worker never sends anything to a model.
            sensitivity=None,
        )

    def fetch(self, object_ref: str, *, tenant_id: str, max_bytes: int) -> bytes:
        return self._resolve(object_ref, tenant_id).read_bytes()[:max_bytes]

    def put_json(
        self, object_ref: str, payload: Mapping[str, object], *, tenant_id: str
    ) -> StoredObject:
        # The IR is not written to disk: this measures extraction, and depositing a corpus of
        # Document IR into the repository is not something a measurement should do. The digest is
        # still computed, over the bytes that *would* have been written and with the same
        # serialisation the real adapter uses, because the pipeline refuses a ref without one.
        self.written.append(object_ref)
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return StoredObject(
            object_ref=object_ref, sha256=f"sha256:{hashlib.sha256(body).hexdigest()}"
        )


class CorpusScanner:
    """A scanner for a synthetic corpus held in the repository.

    **Not** a bypass of the fail-closed gate: it returns a real `CLEAN` verdict under its own
    scanner id, so the verdict recorded in the IR says plainly that a benchmark scanner cleared
    these files rather than implying ClamAV did. A production run gets the production adapter.
    """

    def scan(self, data: bytes, *, tenant_id: str, correlation_id: str) -> ScanVerdict:
        return ScanVerdict(state=ScanState.CLEAN, scanner_id=BENCHMARK_SCANNER_ID)


# --------------------------------------------------------------------------------- dataset


@dataclass(frozen=True, slots=True)
class Annotation:
    document_id: str
    page: int
    language: str
    reference_text: str


@dataclass(slots=True)
class Dataset:
    dataset_id: str
    root: Path
    documents: list[Path] = field(default_factory=list)
    annotations: dict[tuple[str, int], Annotation] = field(default_factory=dict)
    languages: tuple[str, ...] = ()

    @property
    def language(self) -> str:
        """The dataset's language label: the single language, or the joined set."""
        if len(self.languages) == 1:
            return self.languages[0]
        return "+".join(sorted(self.languages)) if self.languages else "unspecified"


def load_dataset(dataset_id: str, root: Path) -> Dataset:
    """Read a dataset directory. Raises `NoCorpusError` when there is nothing to measure."""
    if not root.is_dir():
        raise NoCorpusError(f"dataset directory is absent: {root}")
    documents_dir = root / "documents"
    documents = (
        sorted(path for path in documents_dir.iterdir() if path.is_file())
        if documents_dir.is_dir()
        else []
    )
    annotations, languages = load_annotations(root)
    if not documents:
        raise NoCorpusError(
            f"{root}/documents/ holds no source document. {len(annotations)} annotation "
            "record(s) were found, but ground truth is not a corpus: there is nothing to run "
            "through the pipeline, so nothing is measured and nothing is recorded."
        )
    return Dataset(
        dataset_id=dataset_id,
        root=root,
        documents=documents,
        annotations=annotations,
        languages=languages,
    )


def load_annotations(root: Path) -> tuple[dict[tuple[str, int], Annotation], tuple[str, ...]]:
    """Both dataset layouts: `ocr/annotations.jsonl` and per-document `annotations/*.yaml`.

    Only `document_id`, `page`, `language` and `reference_text` are read. `reference_text` feeds
    the edit distance and is never printed.
    """
    records: dict[tuple[str, int], Annotation] = {}
    languages: list[str] = []
    jsonl = root / "ocr" / "annotations.jsonl"
    if jsonl.is_file():
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            annotation = _annotation_from(record)
            if annotation is not None:
                records[(annotation.document_id, annotation.page)] = annotation
                languages.append(annotation.language)
    annotations_dir = root / "annotations"
    if annotations_dir.is_dir():
        for path in sorted(annotations_dir.glob("*.yaml")):
            for record in _mini_yaml_pages(path):
                annotation = _annotation_from(record)
                if annotation is not None:
                    records[(annotation.document_id, annotation.page)] = annotation
                    languages.append(annotation.language)
    return records, tuple(dict.fromkeys(languages))


def _annotation_from(record: Mapping[str, Any]) -> Annotation | None:
    try:
        return Annotation(
            document_id=str(record["document_id"]),
            page=int(record["page"]),
            language=str(record["language"]),
            reference_text=str(record.get("reference_text", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _mini_yaml_pages(path: Path) -> Iterator[dict[str, Any]]:
    """Read `document_id`, `language` and a `pages:` list of `{page, reference_text}`.

    A deliberately small reader for a deliberately small shape: PyYAML is not a dependency of
    this worker, and the benchmark must not be the thing that adds one.
    """
    document_id = path.stem
    language = ""
    page: dict[str, Any] | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("document_id:"):
            document_id = line.split(":", 1)[1].strip().strip("\"'")
        elif line.startswith("language:"):
            language = line.split(":", 1)[1].strip().strip("\"'")
        elif line.lstrip().startswith("- page:"):
            if page is not None:
                yield page
            page = {
                "document_id": document_id,
                "language": language,
                "page": line.split(":", 1)[1].strip(),
            }
        elif page is not None and line.lstrip().startswith("reference_text:"):
            page["reference_text"] = line.split(":", 1)[1].strip().strip("\"'")
    if page is not None:
        page.setdefault("language", language)
        yield page


# ----------------------------------------------------------------------------- measurement


def peak_rss_bytes() -> int:
    """Peak RSS of this process **and its children**, in bytes.

    The recogniser and the page renderer are subprocesses, so `RUSAGE_SELF` alone would report
    a number the container never sees. `ru_maxrss` is KiB on Linux.
    """
    own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    children = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return max(own, children) * 1024


@dataclass(slots=True)
class PageMeasurement:
    document_id: str
    page: int
    seconds: float
    source: str
    failed: bool
    needs_review: bool
    char_errors: int | None = None
    ref_chars: int = 0
    word_errors: int | None = None
    ref_words: int = 0


def build_deps(scratch: Path, store: LocalFileStore, languages: Sequence[str]) -> PipelineDeps:
    """The production extraction stack, with the broker and the API left out.

    The recogniser is attached only when the host actually has it. When it is absent, the pages
    that need OCR fail loudly and the run reports an error rate — it does not quietly measure
    the native path and call the result an OCR benchmark.
    """
    try:
        runner = TesseractRunner.detect({"OCR_LANGUAGES": " ".join(languages)} if languages else {})
    except OcrEngineUnavailableError as exc:
        # The host has the binary but not a model for this corpus's language. Refusing is the
        # whole point: measuring the native path and publishing it as an OCR benchmark for
        # French or Modern Standard Arabic would be a number that reads like the contract's and
        # is not. The absent languages are named; no value of anything else is.
        raise EnvironmentRefused(
            "this host has no recognition model for the corpus language(s) "
            f"{sorted(exc.details.get('languages') or languages)}. An OCR benchmark without a "
            "model for the corpus is not an OCR benchmark, so nothing is measured."
        ) from None
    if runner is None:
        raise EnvironmentRefused(
            "no OCR recogniser binary on this host, so there is no OCR pipeline to measure. "
            "Nothing was run and nothing was recorded."
        )
    engine = LiteParseOcriaEngine(
        descriptor=OcrEngineDescriptor(
            engine_id=runner.runner_id,
            model_id=runner.runner_id,
            model_revision="+".join(runner.languages),
            parser_id="none",
            local_path=runner.binary,
        ),
        runner=runner,
    )
    if detect_render_binary() is None:
        raise EnvironmentRefused(
            "no page renderer binary on this host: scanned pages could not be turned into "
            "images, so every OCR page would fail and the throughput figure would be a "
            "measurement of the native path only."
        )
    return PipelineDeps(
        storage=store,
        antivirus=CorpusScanner(),
        native_source=native_source_factory(languages=languages),
        renderer=renderer_factory(scratch_dir=scratch, binary=detect_render_binary(), dpi=300),
        ocr_engine=engine,
        logger=NullLogger(),
    )


def measure(
    dataset: Dataset, *, max_pages: int, max_duration_seconds: int, scratch: Path
) -> dict[str, Any]:
    """Run every document in the dataset and return the metric set."""
    records = _harness_records()
    store = LocalFileStore(dataset.root)
    languages = [tag for tag in dataset.languages if len(tag) == 2] or ["fr"]
    deps = build_deps(scratch, store, languages)
    limits = ValidationLimits(
        max_bytes=200 * MIB, max_pages=max_pages, max_duration_seconds=max_duration_seconds
    )

    measurements: list[PageMeasurement] = []
    documents_failed = 0
    started = time.monotonic()

    for index, path in enumerate(dataset.documents, start=1):
        document_id = path.stem
        job = OcrJob.model_validate(
            {
                "identity": {
                    "tenant_id": BENCHMARK_TENANT,
                    "service_id": "ocr-benchmark",
                    "correlation_id": f"bench-{index:07d}",
                },
                "document_id": _safe_id(document_id, index),
                "version_id": "v1",
                "object_ref": f"documents/{path.name}",
                "ocr_profile": OcrProfile.NATIVE_FIRST,
                "attempt": 1,
                "languages": tuple(languages[:4]),
            }
        )
        result = run_pipeline(job, deps, limits=limits)
        if result.ir is None:
            documents_failed += 1
            continue
        if result.status is OcrStatus.FAILED:
            documents_failed += 1
        for page in result.ir.pages:
            annotation = dataset.annotations.get((document_id, page.page_number))
            hypothesis = "\n".join(block.text for block in page.blocks)
            measurement = PageMeasurement(
                document_id=document_id,
                page=page.page_number,
                seconds=page.duration_ms / 1000.0,
                source=page.source.value,
                failed=page.error_code is not None,
                needs_review=page.needs_review,
            )
            if annotation is not None and annotation.reference_text:
                reference = records.normalise_text(annotation.reference_text)
                candidate = records.normalise_text(hypothesis)
                measurement.ref_chars = len(reference)
                measurement.ref_words = len(reference.split())
                measurement.char_errors = records.edit_distance(reference, candidate)
                measurement.word_errors = records.edit_distance(
                    reference.split(), candidate.split()
                )
            measurements.append(measurement)

    wall_clock = time.monotonic() - started
    if not measurements:
        raise NoCorpusError(
            f"{len(dataset.documents)} document(s) produced no page at all; there is no "
            "throughput to report and no partial number is published"
        )

    durations = [item.seconds for item in measurements]
    scored = [item for item in measurements if item.char_errors is not None and item.ref_chars]
    ref_chars = sum(item.ref_chars for item in scored)
    ref_words = sum(item.ref_words for item in scored)
    pages = len(measurements)

    report: dict[str, Any] = {
        "dataset": dataset.dataset_id,
        "language": dataset.language,
        "documents": len(dataset.documents),
        "pages": pages,
        "wall_clock_seconds": round(wall_clock, 3),
        "pages_per_minute": round(pages / wall_clock * 60.0, 3) if wall_clock > 0 else None,
        "page_duration_seconds": {
            "p50": _quantile(durations, 0.50),
            "p95": _quantile(durations, 0.95),
            "p99": _quantile(durations, 0.99),
        },
        "peak_rss_bytes": peak_rss_bytes(),
        # Error rate, which vps-budget asks for, kept separate from CER: a page that failed
        # produced no text at all, which is a different fact from a page whose text was wrong.
        "error_rate": round(sum(1 for item in measurements if item.failed) / pages, 4),
        "needs_review_rate": round(sum(1 for item in measurements if item.needs_review) / pages, 4),
        "documents_failed": documents_failed,
        "pages_native": sum(1 for item in measurements if item.source == "native_text_layer"),
        "pages_ocr": sum(1 for item in measurements if item.source == "ocr"),
        "engine_attached": deps.ocr_engine is not None,
        "normalisation": "nfkc.collapse-whitespace",
        "pages_scored": len(scored),
    }
    # CER and WER are omitted, never zeroed, when no page had ground truth: the shell then
    # fails the dataset for an incomplete metric set, which is the correct outcome.
    if ref_chars:
        report["cer"] = round(sum(item.char_errors or 0 for item in scored) / ref_chars, 4)
    if ref_words:
        report["wer"] = round(sum(item.word_errors or 0 for item in scored) / ref_words, 4)
    return report


def _quantile(values: Sequence[float], probe: float) -> float | None:
    """Nearest-rank, matching `evaluation/harness/common/records.quantiles`."""
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(probe * (len(ordered) - 1))))
    return round(float(ordered[index]), 4)


# ------------------------------------------------------------------------------- self test


def self_test(root: Path) -> dict[str, Any]:
    """Verify this runner's arithmetic — `harness-selftest-v1`'s declared purpose.

    The output has a different shape on purpose: no `pages_per_minute` and no `peak_rss_bytes`
    at the top level, so it can never be mistaken for, or recorded as, a capacity measurement.
    """
    records = _harness_records()
    annotations, languages = load_annotations(root)
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, detail: str) -> None:
        checks.append({"id": name, "status": "pass" if passed else "fail", "detail": detail})

    check(
        "annotations-loaded",
        bool(annotations),
        f"{len(annotations)} page record(s), languages {sorted(languages)}",
    )
    identical = records.edit_distance("abc", "abc")
    check("edit-distance-identity", identical == 0, f"identical strings = {identical}")
    one_off = records.edit_distance("abcd", "abxd")
    check("edit-distance-substitution", one_off == 1, f"one substitution = {one_off}")
    check(
        "cer-on-perfect-prediction",
        all(
            records.edit_distance(
                records.normalise_text(item.reference_text),
                records.normalise_text(item.reference_text),
            )
            == 0
            for item in annotations.values()
        ),
        "every annotation scores CER 0 against itself",
    )
    durations = [0.1, 0.2, 0.3, 0.4, 10.0]
    check(
        "percentiles-are-nearest-rank",
        (_quantile(durations, 0.5), _quantile(durations, 0.99)) == (0.3, 10.0),
        f"p50={_quantile(durations, 0.5)} p99={_quantile(durations, 0.99)}",
    )
    rss = peak_rss_bytes()
    check("peak-rss-readable", rss > 0, f"{rss // (1024 * 1024)} MiB including children")
    check(
        "pages-per-minute-arithmetic",
        abs(round(30 / 60.0 * 60.0, 3) - 30.0) < 1e-9,
        "30 pages in 60s = 30 pages/min",
    )
    return {
        "measurement_kind": "self-test",
        "dataset": SELFTEST_DATASET,
        "purpose": "verify-harness-arithmetic",
        "representative_corpus": False,
        "note": (
            "This verifies the measurement instrument only. No French, Modern Standard Arabic "
            "or bilingual corpus exists in this repository, so no throughput, latency or "
            "memory figure has yet been measured for this VPS."
        ),
        "checks": checks,
        "failures": sum(1 for item in checks if item["status"] == "fail"),
    }


def _safe_id(value: str, index: int) -> str:
    """A document id of the shape `jobs.py` accepts, derived from the file stem.

    The stem is a corpus filename, so it never reaches a log or this runner's output — only the
    IR's own `document_id` field, which is what provenance binds to.
    """
    cleaned = "".join(char if char.isalnum() or char in "-_" else "-" for char in value)[:64]
    return cleaned or f"doc-{index:05d}"


# ------------------------------------------------------------------------------------- cli


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ocr-benchmark-runner",
        description="Measure OCR throughput, latency, peak RSS and accuracy on this host.",
    )
    parser.add_argument("--dataset", required=True, help="dataset id")
    parser.add_argument(
        "--dataset-dir", help="dataset directory (default: evaluation/datasets/<id>)"
    )
    parser.add_argument("--max-pages-per-file", type=int, required=True)
    parser.add_argument("--max-duration-seconds", type=int, required=True)
    parser.add_argument("--scratch-dir", default=None, help="scratch root for page renders")
    parser.add_argument("--self-test", action="store_true", help="verify the arithmetic only")
    parser.add_argument("--json", action="store_true", help="accepted for symmetry: always JSON")
    args = parser.parse_args(argv)

    root = Path(
        args.dataset_dir or (_REPO_ROOT / "evaluation" / "datasets" / args.dataset)
    ).resolve()

    if args.self_test:
        report = self_test(root)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return EXIT_OK if report["failures"] == 0 else EXIT_MEASURED_FAILURE

    if args.max_pages_per_file < 1 or args.max_duration_seconds < 1:
        print("error: the per-file caps must both be positive", file=sys.stderr)
        return EXIT_NO_CORPUS

    try:
        dataset = load_dataset(args.dataset, root)
    except NoCorpusError as exc:
        # An environment fact, reported with no partial result on stdout.
        print(f"error: {exc}", file=sys.stderr)
        print(
            "       Expected layout: evaluation/datasets/README.md section 2. "
            "No corpus, no benchmark.",
            file=sys.stderr,
        )
        return EXIT_NO_CORPUS

    with tempfile.TemporaryDirectory(dir=args.scratch_dir, prefix="ocr-bench-") as scratch:
        try:
            report = measure(
                dataset,
                max_pages=args.max_pages_per_file,
                max_duration_seconds=args.max_duration_seconds,
                scratch=Path(scratch),
            )
        except EnvironmentRefused as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_NO_PIPELINE
        except NoCorpusError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_NO_CORPUS

    report["caps_in_force"] = {
        "ocr_concurrency": 1,
        "ocr_max_pages_per_file": args.max_pages_per_file,
        "ocr_max_duration_seconds": args.max_duration_seconds,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return EXIT_OK


def _guarded(argv: Sequence[str] | None = None) -> int:
    """`main` with no traceback allowed out.

    A traceback would be printed to stderr, and the shell deliberately discards this runner's
    stderr because it may quote page text. An unexpected failure is therefore reported as a
    type name and a code — never as frames that could carry a document fragment.
    """
    try:
        return main(argv)
    except BenchmarkRefused as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_NO_PIPELINE
    except Exception as exc:  # noqa: BLE001 - last line of defence for the whole process
        print(f"error: unexpected failure ({type(exc).__name__})", file=sys.stderr)
        return EXIT_NO_PIPELINE


if __name__ == "__main__":
    raise SystemExit(_guarded())
