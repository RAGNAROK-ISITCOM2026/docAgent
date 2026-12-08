"""The local `EmbeddingPort`: multilingual-e5-small on CPU through fastembed (ONNX).

Local on purpose: document text never leaves this worker to be embedded, so no provider, region
or legal-basis question arises (`rag/README.md` section 5, "local embeddings are recommended").
The model reads French and Arabic and takes 512 tokens, so a whole `semantic-block-v1` chunk is
embedded rather than its first 128 tokens.

e5 models are trained with a role prefix, so one loaded model serves two ports: `query: ` for the
retrieval path and `passage: ` for the indexer. Mixing them up silently lowers recall rather than
failing, which is why the prefix is fixed at construction and never chosen per call.

The model is downloaded at IMAGE BUILD time (`python -m orchestrator.adapters.embedder`) and read
offline at runtime: the worker has no egress to Hugging Face, and `HF_HUB_OFFLINE=1` in the image
makes a missing cache an error instead of a download attempt.

`fastembed` is in the `embeddings` extra and imported inside functions only, like every client in
this package, so the library and its tests run without it.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Final

from docagent_shared.context import RequestContext
from docagent_shared.ports import EmbeddingDescriptor

from .availability import AdapterUnavailable, require_client

MODEL_ID: Final = "intfloat/multilingual-e5-small"
MODEL_FILE: Final = "onnx/model.onnx"
DIMENSION: Final = 384
PROVIDER: Final = "local-fastembed"
# Part of every stored vector's identity. Changing the model, its file or the library that pools
# it means a new collection, never a mixed index ("one dimension per collection").
VERSION: Final = "e5-small-onnx-fp32/fastembed-0.9.1"

QUERY_PREFIX: Final = "query: "
PASSAGE_PREFIX: Final = "passage: "

ENV_CACHE_PATH: Final = "FASTEMBED_CACHE_PATH"
DEFAULT_CACHE_PATH: Final = "/opt/models/fastembed"
# One ONNX thread: the API has CPU priority on the 4-vCPU host and this unit is capped below one
# CPU, so more threads would only contend with each other.
ONNX_THREADS: Final = 1
# fastembed batches internally; this bounds peak memory per call, not throughput.
ONNX_BATCH_SIZE: Final = 16


class EmbeddingModelUnavailable(AdapterUnavailable):
    """The baked model is absent or unreadable. A startup refusal, never a runtime download."""

    code: ClassVar[str] = "embedding_model_unavailable"


def _register_model() -> None:
    """Register e5-small with fastembed once per process; it is not on the built-in list."""
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    known = {entry["model"].lower() for entry in TextEmbedding.list_supported_models()}
    if MODEL_ID.lower() in known:
        return
    TextEmbedding.add_custom_model(
        model=MODEL_ID,
        pooling=PoolingType.MEAN,
        normalization=True,
        sources=ModelSource(hf=MODEL_ID),
        dim=DIMENSION,
        model_file=MODEL_FILE,
    )


class LocalE5Model:
    """The loaded model, shared by the query and passage ports. Built once per process."""

    __slots__ = ("_model",)

    def __init__(self, cache_dir: str) -> None:
        require_client("fastembed")
        from fastembed import TextEmbedding

        _register_model()
        try:
            self._model: Any = TextEmbedding(
                model_name=MODEL_ID,
                cache_dir=cache_dir,
                threads=ONNX_THREADS,
                local_files_only=True,
            )
        except (OSError, ValueError) as exc:
            # Fails closed at startup: without the baked model there is no vector backend, and a
            # worker that downloaded it at runtime would need egress it must not have.
            raise EmbeddingModelUnavailable(model_id=MODEL_ID) from exc

    def vectors(self, texts: Sequence[str]) -> list[list[float]]:
        return [
            [float(value) for value in vector]
            for vector in self._model.embed(list(texts), batch_size=ONNX_BATCH_SIZE)
        ]


class E5Embedder:
    """`EmbeddingPort` bound to one e5 role prefix."""

    __slots__ = ("_model", "_prefix")

    def __init__(self, model: LocalE5Model, *, prefix: str) -> None:
        if prefix not in (QUERY_PREFIX, PASSAGE_PREFIX):
            raise ValueError("prefix must be the e5 query or passage prefix")
        self._model = model
        self._prefix = prefix

    def describe(self) -> EmbeddingDescriptor:
        return EmbeddingDescriptor(
            model_id=MODEL_ID, dimension=DIMENSION, provider=PROVIDER, version=VERSION
        )

    def embed(self, texts: Sequence[str], *, ctx: RequestContext) -> list[list[float]]:
        del ctx  # local model: nothing tenant-scoped leaves the process, nothing is billed
        return self._model.vectors([self._prefix + text for text in texts])


def cache_path(env: Mapping[str, str]) -> str:
    return (env.get(ENV_CACHE_PATH) or "").strip() or DEFAULT_CACHE_PATH


def build_e5_embedders(env: Mapping[str, str]) -> tuple[E5Embedder, E5Embedder]:
    """(query embedder, passage embedder) over one loaded model."""
    model = LocalE5Model(cache_path(env))
    return E5Embedder(model, prefix=QUERY_PREFIX), E5Embedder(model, prefix=PASSAGE_PREFIX)


def download_model(cache_dir: str) -> None:
    """Fetch the model into `cache_dir`. Build time only: the runtime never downloads."""
    from fastembed import TextEmbedding

    _register_model()
    TextEmbedding(model_name=MODEL_ID, cache_dir=cache_dir, threads=ONNX_THREADS)


def main() -> int:
    """`python -m orchestrator.adapters.embedder`: the image build's model download step."""
    download_model(cache_path(os.environ))
    sys.stdout.write(f"embedding model ready: {MODEL_ID}\n")
    return 0


__all__ = [
    "DIMENSION",
    "MODEL_ID",
    "PASSAGE_PREFIX",
    "QUERY_PREFIX",
    "VERSION",
    "E5Embedder",
    "EmbeddingModelUnavailable",
    "LocalE5Model",
    "build_e5_embedders",
    "download_model",
]


if __name__ == "__main__":
    raise SystemExit(main())
