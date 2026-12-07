"""ONNX Runtime runner for OCRia-nano-1 / LiteParse on CPU.

Implements the duck-typed `Runner` interface expected by `LiteParseOcriaEngine`:
    recognise(local_path: str, languages: Sequence[str]) -> Iterator[BlockLike]

Each yielded block must carry `.confidence` (0..1) and geometry/language/text.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Optional

import cv2
import numpy as np
import onnxruntime as ort  # type: ignore[import-untyped]
from PIL import Image

from .errors import OcrEngineUnavailableError, OcrLanguageUnavailableError
from .ir import BBox, BlockDraft, BlockKind

# These are always available (required dependencies)
CV2_AVAILABLE = True
ORT_AVAILABLE = True
PIL_AVAILABLE = True

# shapely is truly optional - only used for polygon unclip
try:
    from shapely.geometry import Polygon  # type: ignore[import-untyped]
    SHAPELY_AVAILABLE = True
except ImportError:
    SHAPELY_AVAILABLE = False
    Polygon = None

# -----------------------------------------------------------------------------
# Configuration constants
# -----------------------------------------------------------------------------

MODEL_DIR_ENV: Final = "OCR_MODEL_DIR"
ENGINE_ID_ENV: Final = "OCR_ENGINE_ID"
LANGUAGES_ENV: Final = "OCR_LANGUAGES"
RENDER_BINARY_ENV: Final = "OCR_RENDERER_BIN"

DEFAULT_ENGINE_ID: Final = "ocria-nano-1"
DEFAULT_PARSER_ID: Final = "liteparse"
DEFAULT_LANGUAGES: Final = ("fr", "ar", "en")

# OCRia-nano-1 model file names (from vendor/models/ocria-nano-1/)
DET_ONNX: Final = "det.onnx"
REC_LATIN_ONNX: Final = "rec_latin.onnx"
REC_CJK_ONNX: Final = "rec_cjk.onnx"
REC_RTL_ONNX: Final = "rec_rtl.onnx"
REC_WORLD_ONNX: Final = "rec_world.onnx"
TABLENET_ONNX: Final = "tablenet.onnx"
ROUTER_ONNX: Final = "router.onnx"

# Charset files
REC_LATIN_CHARSET: Final = "rec_latin.charset.json"
REC_CJK_CHARSET: Final = "rec_cjk.charset.json"
REC_RTL_CHARSET: Final = "rec_rtl.charset.json"
REC_WORLD_CHARSET: Final = "rec_world.charset.json"

# Default inference settings
DEFAULT_DET_INPUT_SIZE: Final = (736, 736)
DEFAULT_REC_BATCH_SIZE: Final = 16
DEFAULT_REC_MAX_LEN: Final = 25

RUNNER_ID: Final = "ocria-nano-1-onnx"


# -----------------------------------------------------------------------------
# Charset loading
# -----------------------------------------------------------------------------

def _load_charset(path: Path) -> list[str]:
    """Load character set from JSON file."""
    import json
    with path.open("r", encoding="utf-8") as f:
        data: Any = json.load(f)
    # Expected format: {"characters": ["a", "b", ...]} or list of chars
    if isinstance(data, dict):
        chars = data.get("characters", [])
        if isinstance(chars, list):
            return [str(c) for c in chars]
        return []
    if isinstance(data, list):
        return [str(c) for c in data]
    return []


def _load_all_charsets(model_dir: Path) -> dict[str, list[str]]:
    """Load all recognition charsets."""
    return {
        "latin": _load_charset(model_dir / REC_LATIN_CHARSET),
        "cjk": _load_charset(model_dir / REC_CJK_CHARSET),
        "rtl": _load_charset(model_dir / REC_RTL_CHARSET),
        "world": _load_charset(model_dir / REC_WORLD_CHARSET),
    }


# -----------------------------------------------------------------------------
# Pre/Post-processing utilities
# -----------------------------------------------------------------------------

def _preprocess_det(image: np.ndarray, input_size: tuple[int, int]) -> np.ndarray:
    """Resize and normalize image for detection model."""
    h, w = image.shape[:2]
    target_h, target_w = input_size
    scale = min(target_h / h, target_w / w)
    new_h, new_w = int(h * scale), int(w * scale)
    
    # Resize
    resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    
    # Pad to input_size
    padded = np.zeros((target_h, target_w, 3), dtype=np.float32)
    padded[:new_h, :new_w] = resized.astype(np.float32) / 255.0
    
    # Normalize (ImageNet mean/std)
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    padded = (padded - mean) / std
    
    # HWC -> CHW -> NCHW
    return padded.transpose(2, 0, 1)[np.newaxis, ...].astype(np.float32)


def _preprocess_rec(image: np.ndarray, target_h: int = 48) -> np.ndarray:
    """Resize and normalize crop for recognition model."""
    h, w = image.shape[:2]
    scale = target_h / h
    new_w = int(w * scale)
    
    resized = cv2.resize(image, (new_w, target_h), interpolation=cv2.INTER_LINEAR)
    
    # Normalize to [-1, 1]
    normalized = resized.astype(np.float32) / 127.5 - 1.0
    
    # Pad width to multiple of 4 (model requirement)
    pad_w = ((new_w + 3) // 4) * 4
    if pad_w != new_w:
        padded = np.zeros((target_h, pad_w, 3), dtype=np.float32)
        padded[:, :new_w] = normalized
        normalized = padded
    
    # HWC -> CHW -> NCHW
    return normalized.transpose(2, 0, 1)[np.newaxis, ...].astype(np.float32)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-x))


def _det_postprocess(
    pred: np.ndarray,
    orig_shape: tuple[int, int],
    input_size: tuple[int, int],
    box_thresh: float = 0.3,
    unclip_ratio: float = 1.5,
) -> list[np.ndarray]:
    """Decode detection heatmap to polygons (simplified DBNet post-process)."""
    h, w = orig_shape
    pred_h, pred_w = pred.shape[:2]
    
    # Threshold
    mask = (pred > box_thresh).astype(np.uint8) * 255
    
    # Resize mask to original image size
    mask = cv2.resize(mask, (w, h), interpolation=cv2.INTER_NEAREST).astype(np.uint8)
    
    # Find contours
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    
    boxes = []
    for cnt in contours:
        if cv2.contourArea(cnt) < 10:
            continue
        # Get rotated rectangle
        rect = cv2.minAreaRect(cnt)
        box = cv2.boxPoints(rect)
        box = box.astype(np.intp)
        
        # Unclip (expand) slightly - optional, requires shapely
        if unclip_ratio > 1.0 and SHAPELY_AVAILABLE and Polygon is not None:
            try:
                poly = Polygon(box)
                expanded = poly.buffer(poly.area * (unclip_ratio - 1) / poly.length)
                if not expanded.is_empty:
                    box = np.array(expanded.exterior.coords).astype(np.int32)
            except Exception:
                pass
        
        boxes.append(box)
    
    return boxes


def _rec_postprocess(
    logits: np.ndarray,
    charset: list[str],
) -> tuple[str, float]:
    """CTC greedy decode recognition output."""
    # logits: (1, T, C) -> (T, C)
    logits = logits[0]
    pred_ids = logits.argmax(axis=-1)
    
    # CTC decode: remove blanks and consecutive duplicates
    blank = len(charset)  # Assuming last index is blank
    decoded = []
    prev = -1
    for pid in pred_ids:
        if pid != blank and pid != prev:
            if pid < len(charset):
                decoded.append(charset[pid])
        prev = pid
    
    text = "".join(decoded)
    
    # Confidence: mean of max probs for decoded positions
    max_probs = logits.max(axis=-1)
    # Only count non-blank positions that were kept
    confidences = []
    prev = -1
    for i, pid in enumerate(pred_ids):
        if pid != blank and pid != prev:
            confidences.append(max_probs[i])
        prev = pid
    
    confidence = float(np.mean(confidences)) if confidences else 0.0
    return text, confidence


# -----------------------------------------------------------------------------
# ONNX Runner
# -----------------------------------------------------------------------------

class OnnxOcrRunner:
    """ONNX Runtime runner for OCRia-nano-1 models."""

    def __init__(
        self,
        *,
        model_dir: Path,
        languages: Sequence[str],
        available: frozenset[str],
        providers: Sequence[str] | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        import onnxruntime as ort
        
        self.model_dir = model_dir
        self.languages = tuple(languages)
        self.available = available
        self.timeout_seconds = timeout_seconds
        self.runner_id = RUNNER_ID
        
        # Session options for CPU
        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = min(4, os.cpu_count() or 4)
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        
        # Providers: CPU only on this VPS
        if providers is None:
            providers = ["CPUExecutionProvider"]
        
        # Load detection model
        det_path = model_dir / DET_ONNX
        if not det_path.is_file():
            raise OcrEngineUnavailableError(
                f"Detection model not found: {det_path}",
                env_var=MODEL_DIR_ENV,
            )
        self.det_session = ort.InferenceSession(str(det_path), sess_opts, providers=providers)
        self.det_input_name = self.det_session.get_inputs()[0].name
        
        # Load recognition models per script
        self.rec_sessions: dict[str, "ort.InferenceSession"] = {}
        self.charsets: dict[str, list[str]] = _load_all_charsets(model_dir)
        
        script_to_model = {
            "latin": REC_LATIN_ONNX,
            "cjk": REC_CJK_ONNX,
            "rtl": REC_RTL_ONNX,
            "world": REC_WORLD_ONNX,
        }
        
        for script, model_file in script_to_model.items():
            model_path = model_dir / model_file
            if model_path.is_file():
                self.rec_sessions[script] = ort.InferenceSession(
                    str(model_path), sess_opts, providers=providers
                )
        
        # Table detection (optional)
        table_path = model_dir / TABLENET_ONNX
        if table_path.is_file():
            self.table_session = ort.InferenceSession(str(table_path), sess_opts, providers=providers)
            self.table_input_name = self.table_session.get_inputs()[0].name
        else:
            self.table_session = None
        
        # Layout router (optional)
        router_path = model_dir / ROUTER_ONNX
        if router_path.is_file():
            self.router_session = ort.InferenceSession(str(router_path), sess_opts, providers=providers)
            self.router_input_name = self.router_session.get_inputs()[0].name
        else:
            self.router_session = None

    @classmethod
    def detect(cls, env: Mapping[str, str] | None = None) -> "OnnxOcrRunner | None":
        """Build a runner, or return None when models/runtime are absent."""
        environ = os.environ if env is None else env
        
        # Check for ONNX Runtime
        try:
            import onnxruntime as ort
        except ImportError:
            return None
        
        # Model directory must be configured
        model_dir_str = environ.get(MODEL_DIR_ENV, "").strip()
        if not model_dir_str:
            return None
        model_dir = Path(model_dir_str)
        if not model_dir.is_dir():
            return None
        
        # Required model files
        required = [DET_ONNX, REC_LATIN_ONNX, REC_WORLD_ONNX]
        for f in required:
            if not (model_dir / f).is_file():
                return None
        
        # Parse languages
        languages = _parse_languages(environ.get(LANGUAGES_ENV, ""))
        if not languages:
            languages = DEFAULT_LANGUAGES
        
        # Check language availability (all scripts supported by OCRia-nano-1)
        available = frozenset(["latin", "cjk", "rtl", "world"])
        missing = sorted(set(_lang_to_script(l) for l in languages) - available)
        if missing:
            # Still return runner - it will raise at recognise() time per page
            pass
        
        try:
            return cls(
                model_dir=model_dir,
                languages=languages,
                available=available,
            )
        except Exception:
            return None

    def _select_rec_model(self, language: str | None) -> tuple["ort.InferenceSession", list[str]]:
        """Select recognition model and charset based on language."""
        if language is None:
            return self.rec_sessions["world"], self.charsets["world"]
        
        script = _lang_to_script(language)
        if script in self.rec_sessions:
            return self.rec_sessions[script], self.charsets.get(script, self.charsets["world"])
        return self.rec_sessions["world"], self.charsets["world"]

    def recognise(
        self,
        local_path: str,
        languages: Sequence[str] = (),
    ) -> Iterator[BlockDraft]:
        """Run full OCR pipeline on a page image, yielding BlockDraft objects."""
        # Load image
        image = cv2.imread(local_path)
        if image is None:
            # Try PIL for formats OpenCV doesn't read
            try:
                pil_img = Image.open(local_path).convert("RGB")
                image = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
            except Exception:
                raise OcrEngineUnavailableError(
                    f"Cannot read image: {local_path}",
                    env_var=RENDER_BINARY_ENV,
                )
        
        orig_h, orig_w = image.shape[:2]
        
        # --- Detection ---
        det_input = _preprocess_det(image, DEFAULT_DET_INPUT_SIZE)
        det_output = self.det_session.run(None, {self.det_input_name: det_input})
        det_map = det_output[0][0, 0]  # (H, W) heatmap
        
        # Decode boxes
        boxes = _det_postprocess(det_map, (orig_h, orig_w), DEFAULT_DET_INPUT_SIZE)
        
        if not boxes:
            return  # No text detected
        
        # Sort boxes top-to-bottom, left-to-right
        boxes = sorted(boxes, key=lambda b: (b[:, 1].mean(), b[:, 0].mean()))
        
        # --- Recognition per box ---
        for i, box in enumerate(boxes):
            # Crop rotated box
            crop = _crop_rotated_box(image, box)
            if crop.size == 0:
                continue
            
            # Select model based on language (or first configured language)
            lang = languages[0] if languages else (self.languages[0] if self.languages else None)
            rec_session, charset = self._select_rec_model(lang)
            
            # Preprocess for recognition
            rec_input = _preprocess_rec(crop)
            rec_output = rec_session.run(None, {rec_session.get_inputs()[0].name: rec_input})
            logits = rec_output[0]
            
            # Decode
            text, confidence = _rec_postprocess(logits, charset)
            if not text:
                continue
            
            # Compute bbox from box points
            x_coords = box[:, 0]
            y_coords = box[:, 1]
            bbox = BBox(
                x0=float(x_coords.min()) / orig_w,
                y0=float(y_coords.min()) / orig_h,
                x1=float(x_coords.max()) / orig_w,
                y1=float(y_coords.max()) / orig_h,
            )
            
            yield BlockDraft(
                kind=BlockKind.PARAGRAPH,
                text=text,
                bbox=bbox,
                confidence=confidence,
                language=lang or "und",
            )


def _lang_to_script(lang: str) -> str:
    """Map language code to script family."""
    lang = lang.lower().split("-")[0]
    # RTL scripts
    if lang in {"ar", "fa", "ur", "ps", "dv", "ckb", "syr", "he", "yi"}:
        return "rtl"
    # CJK scripts
    if lang in {"zh", "ja", "ko", "vi"}:
        return "cjk"
    # Latin and others -> latin
    return "latin"


def _parse_languages(value: str) -> tuple[str, ...]:
    """Parse comma-separated language list."""
    if not value:
        return ()
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


def _crop_rotated_box(image: np.ndarray, box: np.ndarray) -> np.ndarray:
    """Crop and deskew a rotated bounding box."""
    # Get rect from box
    rect = cv2.minAreaRect(box.astype(np.float32))
    center, size, angle = rect
    
    # Get rotation matrix
    if angle < -45:
        angle += 90
        size = (size[1], size[0])
    
    M = cv2.getRotationMatrix2D(center, angle, 1.0)
    rotated = cv2.warpAffine(image, M, (image.shape[1], image.shape[0]))
    
    # Crop
    w, h = int(size[0]), int(size[1])
    x, y = int(center[0] - w / 2), int(center[1] - h / 2)
    x, y = max(0, x), max(0, y)
    w = min(w, image.shape[1] - x)
    h = min(h, image.shape[0] - y)
    
    return rotated[y:y+h, x:x+w]


# Export for backwards compatibility
OcrRunner = OnnxOcrRunner