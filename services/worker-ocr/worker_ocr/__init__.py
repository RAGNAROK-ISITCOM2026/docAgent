"""docagent-worker-ocr: upload validation, native text, OCR and Document IR production.

The fixed order, which is a contract and not an implementation detail:

    validate (real MIME, size, pages, checksum, antivirus) -> quarantine
    -> native PDF text layer if present, else OCR -> Document IR -> quality and provenance

Importing this package requires no OCR model, no PDF library, no broker and no network.
"""

from __future__ import annotations

from .engine import detect_onnx_ocr_runner
from .errors import (
    DurationBudgetExceededError,
    JobContractError,
    ModelRefNotLocalError,
    OcrEngineUnavailableError,
    OcrLanguageUnavailableError,
    OcrWorkerError,
    PageBudgetExceededError,
    ProvenanceMismatchError,
    ProvenanceMissingError,
    QuarantineRequiredError,
    SourceRejectedError,
    WorkerConfigError,
)
from .ir import (
    IR_VERSION,
    BBox,
    BlockDraft,
    BlockKind,
    DocumentIR,
    IrBlock,
    IrPage,
    OcrStatus,
    PageDraft,
    PageStatus,
    ReviewReason,
    SourceRef,
    TextSource,
    build_document_ir,
    make_block_id,
)
from .jobs import OcrJob, OcrProfile
from .logs import ALLOWED_FIELDS, NullLogger, StderrJsonLogger, sanitise
from .native import (
    ExtractionPlan,
    NativePageText,
    NativeTextPort,
    PageRoute,
    is_usable_text_layer,
    plan_extraction,
)
from .ocr import (
    LiteParseOcriaEngine,
    OcrEngineDescriptor,
    OcrEnginePort,
    OcrPageResult,
    PageImageRef,
    PageRendererPort,
    require_local_model_ref,
)
from .onnx_runner import OnnxOcrRunner
from .pipeline import PipelineDeps, PipelineMetrics, PipelineResult, run_pipeline
from .ports import (
    ConsumerPort,
    ObjectHead,
    ObjectStorePort,
    OcrCallbackPort,
    QueueMessage,
    StoredObject,
)
from .review import PageReview, ReviewThresholds, assess_page, make_assessor
from .textnorm import Script, match_key, normalise_arabic_for_matching
from .validation import (
    AntivirusPort,
    Decision,
    MediaType,
    ReasonCode,
    ScanState,
    ScanVerdict,
    ValidationLimits,
    ValidationVerdict,
    validate_source,
)
from .worker import Heartbeat, JobOutcome, OcrWorker, WorkerConfig

__version__ = "0.1.0"

__all__ = [
    "ALLOWED_FIELDS",
    "IR_VERSION",
    "AntivirusPort",
    "BBox",
    "BlockDraft",
    "BlockKind",
    "ConsumerPort",
    "Decision",
    "DocumentIR",
    "DurationBudgetExceededError",
    "ExtractionPlan",
    "Heartbeat",
    "IrBlock",
    "IrPage",
    "JobContractError",
    "JobOutcome",
    "LiteParseOcriaEngine",
    "MediaType",
    "ModelRefNotLocalError",
    "NativePageText",
    "NativeTextPort",
    "NullLogger",
    "ObjectHead",
    "ObjectStorePort",
    "OcrCallbackPort",
    "OcrEngineDescriptor",
    "OcrEnginePort",
    "OcrEngineUnavailableError",
    "OcrJob",
    "OcrLanguageUnavailableError",
    "OcrPageResult",
    "OcrProfile",
    "OcrStatus",
    "OcrWorker",
    "OcrWorkerError",
    "OnnxOcrRunner",
    "PageBudgetExceededError",
    "PageDraft",
    "PageImageRef",
    "PageRendererPort",
    "PageReview",
    "PageRoute",
    "PageStatus",
    "PipelineDeps",
    "PipelineMetrics",
    "PipelineResult",
    "ProvenanceMismatchError",
    "ProvenanceMissingError",
    "QuarantineRequiredError",
    "QueueMessage",
    "ReasonCode",
    "ReviewReason",
    "ReviewThresholds",
    "ScanState",
    "ScanVerdict",
    "Script",
    "SourceRef",
    "SourceRejectedError",
    "StderrJsonLogger",
    "StoredObject",
    "TextSource",
    "ValidationLimits",
    "ValidationVerdict",
    "WorkerConfig",
    "WorkerConfigError",
    "__version__",
    "assess_page",
    "build_document_ir",
    "detect_onnx_ocr_runner",
    "is_usable_text_layer",
    "make_assessor",
    "make_block_id",
    "match_key",
    "normalise_arabic_for_matching",
    "plan_extraction",
    "require_local_model_ref",
    "run_pipeline",
    "sanitise",
    "validate_source",
]
