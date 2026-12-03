"""Shared pytest fakes and builders for every worker-agent module (single implementation)."""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

# Temporary import bridge: worker A owns services/shared/pyproject.toml and worker I owns
# services/worker-agent/pyproject.toml. Until both are installed, tests import by path.
_WORKER_ROOT = Path(__file__).resolve().parent
_SHARED_ROOT = _WORKER_ROOT.parent / "shared"
for _path in (_WORKER_ROOT, _SHARED_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from docagent_shared.context import RequestContext, Role
from docagent_shared.evidence import (
    Chunk,
    EvidencePack,
    Provenance,
    ScoredChunk,
    Sensitivity,
)
from docagent_shared.ids import (
    ChunkId,
    CorrelationId,
    DocumentId,
    RunId,
    TenantId,
    VersionId,
)
from docagent_shared.ports import EmbeddingDescriptor
from docagent_shared.subject import Subject, SubjectDomain, SubjectIntent

FIXED_NOW = datetime(2026, 1, 15, 9, 30, 0, tzinfo=UTC)

TENANT_A = TenantId("tenant-a")
TENANT_B = TenantId("tenant-b")


# --------------------------------------------------------------------------- fake ports


class FixedClock:
    """ClockPort returning a constant instant; advances only when a test says so."""

    def __init__(self, moment: datetime = FIXED_NOW) -> None:
        self._moment = moment
        self.calls = 0

    def now(self) -> datetime:
        self.calls += 1
        return self._moment

    def advance(self, *, seconds: float) -> None:
        self._moment = datetime.fromtimestamp(self._moment.timestamp() + seconds, tz=UTC)


class FakeEmbeddingPort:
    """EmbeddingPort with hash-derived vectors: deterministic across runs, no network."""

    def __init__(self, *, dim: int = 8) -> None:
        self.dim = dim
        self.calls: list[dict[str, Any]] = []

    def describe(self) -> EmbeddingDescriptor:
        # A stored vector must name the model that produced it, so a reindex can spot staleness.
        return EmbeddingDescriptor(
            model_id="fake-embedding",
            dimension=self.dim,
            provider="test",
            version="1",
        )

    def embed(self, texts: Sequence[str], *, ctx: RequestContext) -> list[list[float]]:
        # `texts` is kept so a test can assert what was sent to the index; this is a fake, and
        # nothing here is ever logged.
        self.calls.append(
            {"count": len(texts), "tenant_id": ctx.tenant_id, "texts": list(texts)},
        )
        return [self.vector(text) for text in texts]

    def embedded_texts(self) -> list[str]:
        return [text for call in self.calls for text in call["texts"]]

    def vector(self, text: str) -> list[float]:
        # blake2b, not hash(): stable regardless of PYTHONHASHSEED.
        digest = hashlib.blake2b(text.encode("utf-8"), digest_size=self.dim * 2).digest()
        return [
            (int.from_bytes(digest[i * 2 : i * 2 + 2], "big") / 65535.0) * 2.0 - 1.0
            for i in range(self.dim)
        ]


class FakeVectorStorePort:
    """VectorStorePort over an in-memory corpus.

    `leak_tenant` makes the store return foreign-tenant rows on purpose, so the isolation
    suite can prove the caller re-checks results instead of trusting the store.
    """

    def __init__(
        self,
        chunks: Iterable[Chunk | ScoredChunk] = (),
        *,
        leak_tenant: bool = False,
    ) -> None:
        self._rows: list[ScoredChunk] = []
        for index, item in enumerate(chunks):
            if isinstance(item, ScoredChunk):
                self._rows.append(item)
            else:
                self._rows.append(ScoredChunk(chunk=item, score=round(0.95 - index * 0.05, 4)))
        self.leak_tenant = leak_tenant
        self.calls: list[dict[str, Any]] = []

    @property
    def last_filters(self) -> Mapping[str, object]:
        return self.calls[-1]["filters"] if self.calls else {}

    def search(
        self,
        vector: Sequence[float],
        *,
        ctx: RequestContext,
        top_k: int,
        filters: Mapping[str, object],
    ) -> list[ScoredChunk]:
        self.calls.append({"tenant_id": ctx.tenant_id, "top_k": top_k, "filters": dict(filters)})
        rows = self._rows
        if not self.leak_tenant:
            rows = [row for row in rows if row.chunk.tenant_id == ctx.tenant_id]
        allowed = filters.get("sensitivity_in")
        if isinstance(allowed, Sequence) and not isinstance(allowed, str):
            labels = {str(label) for label in allowed}
            rows = [row for row in rows if str(row.chunk.sensitivity) in labels]
        # Sort fully: score then chunk_id, so equal scores never reorder between runs.
        ordered = sorted(rows, key=lambda row: (-row.score, row.chunk.chunk_id))
        return ordered[:top_k]


class LogRecord:
    """One captured logger call, kept whole so leak tests can scan every field."""

    __slots__ = ("event", "fields", "level")

    def __init__(self, level: str, event: str, fields: Mapping[str, object]) -> None:
        self.level = level
        self.event = event
        self.fields = dict(fields)

    def __repr__(self) -> str:
        return f"LogRecord(level={self.level!r}, event={self.event!r}, fields={self.fields!r})"


class FakeLoggerPort:
    """LoggerPort recording every call verbatim; the log-leak suite asserts on its contents."""

    def __init__(self) -> None:
        self.records: list[LogRecord] = []

    def info(self, event: str, **fields: object) -> None:
        self.records.append(LogRecord("info", event, fields))

    def warn(self, event: str, **fields: object) -> None:
        self.records.append(LogRecord("warn", event, fields))

    def error(self, event: str, **fields: object) -> None:
        self.records.append(LogRecord("error", event, fields))

    def events(self) -> list[str]:
        return [record.event for record in self.records]

    def strings(self) -> list[str]:
        """Every string reachable from every record: level, event, field keys and values."""
        return [piece for record in self.records for piece in record_strings(record)]

    def leaks(self, needle: str) -> list[LogRecord]:
        """Records in which `needle` appears in any field, at any depth."""
        return [
            record
            for record in self.records
            if any(needle in piece for piece in record_strings(record))
        ]


def record_strings(record: LogRecord) -> list[str]:
    """Flatten one record completely: level, event, every field key and every nested value."""
    out: list[str] = [record.level, record.event]
    for key, value in record.fields.items():
        out.append(str(key))
        out.extend(flatten_to_strings(value))
    return out


def flatten_to_strings(value: object, *, _depth: int = 0) -> list[str]:
    """Recursively render any logged value to strings, including nested models."""
    if _depth > 12:
        return [str(value)]
    if value is None or isinstance(value, bool | int | float):
        return [str(value)]
    if isinstance(value, str):
        return [value]
    if isinstance(value, bytes | bytearray):
        return [value.decode("utf-8", "replace")]
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return flatten_to_strings(dump(mode="json"), _depth=_depth + 1)
        except TypeError:
            return flatten_to_strings(dump(), _depth=_depth + 1)
    if isinstance(value, Mapping):
        out: list[str] = []
        for key, item in value.items():
            out.append(str(key))
            out.extend(flatten_to_strings(item, _depth=_depth + 1))
        return out
    if isinstance(value, Sequence | set | frozenset):
        out = []
        for item in value:
            out.extend(flatten_to_strings(item, _depth=_depth + 1))
        return out
    attrs = getattr(value, "__dict__", None)
    if isinstance(attrs, Mapping) and attrs:
        return flatten_to_strings(dict(attrs), _depth=_depth + 1)
    return [str(value)]


# ----------------------------------------------------------------------------- builders


def build_context(**overrides: Any) -> RequestContext:
    defaults: dict[str, Any] = {
        "tenant_id": TENANT_A,
        "user_id": "user-1",
        "roles": frozenset({Role.READER}),
        "acl_version": "acl-v1",
        "corpus_id": "corpus-main",
        "run_id": RunId("run-0001"),
        "correlation_id": CorrelationId("corr-0001"),
    }
    return RequestContext(**(defaults | overrides))


def build_provenance(**overrides: Any) -> Provenance:
    defaults: dict[str, Any] = {
        "document_id": DocumentId("doc-1"),
        "version_id": VersionId("ver-1"),
        "content_hash": "sha256:" + "0" * 64,
        "page": 1,
        "block_id": "b-1",
    }
    return Provenance(**(defaults | overrides))


def build_chunk(**overrides: Any) -> Chunk:
    """Keyword overrides include provenance shorthands: document_id, version_id, page, block_id."""
    prov_keys = {"document_id", "version_id", "content_hash", "page", "block_id"}
    prov_overrides = {key: overrides.pop(key) for key in list(overrides) if key in prov_keys}
    text = overrides.pop("text", "Synthetic chunk text for tests.")
    provenance = overrides.pop("provenance", None) or build_provenance(**prov_overrides)
    defaults: dict[str, Any] = {
        "chunk_id": ChunkId("chunk-1"),
        "tenant_id": TENANT_A,
        "text": text,
        "provenance": provenance,
        "token_count": max(1, len(text.split())),
        "sensitivity": Sensitivity.INTERNAL,
    }
    return Chunk(**(defaults | overrides))


def build_scored_chunk(**overrides: Any) -> ScoredChunk:
    score = overrides.pop("score", 0.80)
    rerank_score = overrides.pop("rerank_score", None)
    chunk = overrides.pop("chunk", None) or build_chunk(**overrides)
    return ScoredChunk(chunk=chunk, score=score, rerank_score=rerank_score)


def build_subject(**overrides: Any) -> Subject:
    defaults: dict[str, Any] = {
        "text": "Synthesise the main points.",
        "language": "en",
        "intent": SubjectIntent.SUMMARIZE,
        "domain": SubjectDomain.GENERAL,
        "entities": (),
        "confidence": 0.9,
    }
    return Subject(**(defaults | overrides))


def build_evidence_pack(**overrides: Any) -> EvidencePack:
    chunks = overrides.pop("chunks", None)
    if chunks is None:
        chunks = (build_scored_chunk(),)
    defaults: dict[str, Any] = {
        "subject": build_subject(),
        "chunks": tuple(chunks),
        "retrieved_at": FIXED_NOW,
        "corpus_id": "corpus-main",
        "truncated": False,
    }
    return EvidencePack(**(defaults | overrides))


def build_evidence_profile(**overrides: Any) -> Any:
    from docagent_shared.evidence import EvidenceProfile

    defaults: dict[str, Any] = {
        "chunk_count": 4,
        "distinct_documents": 2,
        "chunks_with_dates": 0,
        "numeric_dense_chunks": 0,
        "max_score": 0.8,
        "languages": frozenset({"en"}),
    }
    return EvidenceProfile(**(defaults | overrides))


# ----------------------------------------------------------------------------- fixtures


@pytest.fixture
def fixed_clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def fake_logger() -> FakeLoggerPort:
    return FakeLoggerPort()


@pytest.fixture
def fake_embedder() -> FakeEmbeddingPort:
    return FakeEmbeddingPort()


@pytest.fixture
def fake_store() -> FakeVectorStorePort:
    return FakeVectorStorePort()


@pytest.fixture
def make_store() -> Callable[..., FakeVectorStorePort]:
    return FakeVectorStorePort


@pytest.fixture
def ctx() -> RequestContext:
    return build_context()


@pytest.fixture
def make_context() -> Callable[..., RequestContext]:
    return build_context


@pytest.fixture
def make_provenance() -> Callable[..., Provenance]:
    return build_provenance


@pytest.fixture
def make_chunk() -> Callable[..., Chunk]:
    return build_chunk


@pytest.fixture
def make_scored_chunk() -> Callable[..., ScoredChunk]:
    return build_scored_chunk


@pytest.fixture
def make_subject() -> Callable[..., Subject]:
    return build_subject


@pytest.fixture
def make_evidence_pack() -> Callable[..., EvidencePack]:
    return build_evidence_pack


@pytest.fixture
def make_evidence_profile() -> Callable[..., Any]:
    return build_evidence_profile
