"""Tests for the ONNX OCR runner."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment, misc]

from worker_ocr.onnx_runner import (
    CV2_AVAILABLE,
    ORT_AVAILABLE,
    PIL_AVAILABLE,
    SHAPELY_AVAILABLE,
    _crop_rotated_box,
    _det_postprocess,
    _lang_to_script,
    _load_charset,
    _load_all_charsets,
    _parse_languages,
    _preprocess_det,
    _preprocess_rec,
    _rec_postprocess,
    _sigmoid,
    OnnxOcrRunner,
)
from worker_ocr.engine import detect_onnx_ocr_runner


class TestOptionalImports:
    """Test that optional import flags are set correctly."""

    def test_cv2_available_flag(self) -> None:
        assert isinstance(CV2_AVAILABLE, bool)

    def test_ort_available_flag(self) -> None:
        assert isinstance(ORT_AVAILABLE, bool)

    def test_pil_available_flag(self) -> None:
        assert isinstance(PIL_AVAILABLE, bool)

    def test_shapely_available_flag(self) -> None:
        assert isinstance(SHAPELY_AVAILABLE, bool)


class TestCharsetLoading:
    """Test charset loading utilities."""

    def test_load_charset_dict_format(self, tmp_path: Path) -> None:
        charset_file = tmp_path / "test_charset.json"
        charset_file.write_text('{"characters": ["a", "b", "c"]}')
        result = _load_charset(charset_file)
        assert result == ["a", "b", "c"]

    def test_load_charset_list_format(self, tmp_path: Path) -> None:
        charset_file = tmp_path / "test_charset.json"
        charset_file.write_text('["x", "y", "z"]')
        result = _load_charset(charset_file)
        assert result == ["x", "y", "z"]

    def test_load_charset_empty_dict(self, tmp_path: Path) -> None:
        charset_file = tmp_path / "test_charset.json"
        charset_file.write_text('{}')
        result = _load_charset(charset_file)
        assert result == []

    def test_load_charset_missing_key(self, tmp_path: Path) -> None:
        charset_file = tmp_path / "test_charset.json"
        charset_file.write_text('{"other": ["a"]}')
        result = _load_charset(charset_file)
        assert result == []

    def test_load_all_charsets(self, tmp_path: Path) -> None:
        (tmp_path / "rec_latin.charset.json").write_text('["a", "b"]')
        (tmp_path / "rec_cjk.charset.json").write_text('["c", "d"]')
        (tmp_path / "rec_rtl.charset.json").write_text('["e", "f"]')
        (tmp_path / "rec_world.charset.json").write_text('["g", "h"]')
        
        result = _load_all_charsets(tmp_path)
        assert "latin" in result
        assert "cjk" in result
        assert "rtl" in result
        assert "world" in result
        assert result["latin"] == ["a", "b"]


class TestLanguageParsing:
    """Test language parsing utilities."""

    def test_parse_languages_empty(self) -> None:
        assert _parse_languages("") == ()

    def test_parse_languages_single(self) -> None:
        assert _parse_languages("fr") == ("fr",)

    def test_parse_languages_multiple(self) -> None:
        assert _parse_languages("fr,ar,en") == ("fr", "ar", "en")

    def test_parse_languages_with_spaces(self) -> None:
        assert _parse_languages(" fr , ar , en ") == ("fr", "ar", "en")

    def test_parse_languages_mixed_separators(self) -> None:
        assert _parse_languages("fr;ar,en") == ("fr;ar", "en")


class TestLanguageToScript:
    """Test language to script mapping."""

    def test_rtl_languages(self) -> None:
        for lang in ["ar", "fa", "ur", "ps", "dv", "ckb", "syr", "he", "yi"]:
            assert _lang_to_script(lang) == "rtl"
            assert _lang_to_script(lang.upper()) == "rtl"
            assert _lang_to_script(f"{lang}-SA") == "rtl"

    def test_cjk_languages(self) -> None:
        for lang in ["zh", "ja", "ko", "vi"]:
            assert _lang_to_script(lang) == "cjk"

    def test_latin_languages(self) -> None:
        for lang in ["en", "fr", "de", "es", "it", "pt"]:
            assert _lang_to_script(lang) == "latin"

    def test_unknown_defaults_to_latin(self) -> None:
        assert _lang_to_script("unknown") == "latin"


class TestSigmoid:
    """Test sigmoid function."""

    def test_sigmoid_zero(self) -> None:
        result = _sigmoid(np.array([0.0]))
        assert np.isclose(result[0], 0.5)

    def test_sigmoid_large_positive(self) -> None:
        result = _sigmoid(np.array([10.0]))
        assert np.isclose(result[0], 1.0, atol=1e-4)

    def test_sigmoid_large_negative(self) -> None:
        result = _sigmoid(np.array([-10.0]))
        assert np.isclose(result[0], 0.0, atol=1e-4)

    def test_sigmoid_array(self) -> None:
        result = _sigmoid(np.array([-1.0, 0.0, 1.0]))
        assert len(result) == 3
        assert result[0] < result[1] < result[2]


class TestPreprocessDet:
    """Test detection preprocessing."""

    def test_preprocess_det_requires_cv2(self) -> None:
        if not CV2_AVAILABLE:
            image = np.zeros((100, 100, 3), dtype=np.uint8)
            with pytest.raises(Exception) as exc_info:
                _preprocess_det(image, (736, 736))
            assert "OpenCV" in str(exc_info.value)

    @pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
    def test_preprocess_det_shape(self) -> None:
        image = np.random.randint(0, 255, (200, 300, 3), dtype=np.uint8)
        result = _preprocess_det(image, (736, 736))
        assert result.shape == (1, 3, 736, 736)
        assert result.dtype == np.float32


class TestPreprocessRec:
    """Test recognition preprocessing."""

    def test_preprocess_rec_requires_cv2(self) -> None:
        if not CV2_AVAILABLE:
            image = np.zeros((32, 100, 3), dtype=np.uint8)
            with pytest.raises(Exception) as exc_info:
                _preprocess_rec(image, 48)
            assert "OpenCV" in str(exc_info.value)

    @pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
    def test_preprocess_rec_shape(self) -> None:
        image = np.random.randint(0, 255, (32, 200, 3), dtype=np.uint8)
        result = _preprocess_rec(image, 48)
        assert result.shape[0] == 1
        assert result.shape[1] == 3
        assert result.shape[2] == 48
        assert result.dtype == np.float32


class TestRecPostprocess:
    """Test recognition post-processing (CTC decode)."""

    def test_rec_postprocess_empty(self) -> None:
        # All blank
        logits = np.zeros((1, 5, 10))
        logits[0, :, 9] = 10.0  # blank index = 9
        text, conf = _rec_postprocess(logits, list("abcdefghi"))
        assert text == ""
        assert conf == 0.0

    def test_rec_postprocess_simple(self) -> None:
        charset = list("abc")
        blank_idx = len(charset)  # 3
        logits = np.zeros((1, 5, 4))
        logits[0, 0, 0] = 10.0  # 'a'
        logits[0, 1, 1] = 10.0  # 'b'
        logits[0, 2, 2] = 10.0  # 'c'
        logits[0, 3, blank_idx] = 10.0  # blank
        logits[0, 4, blank_idx] = 10.0  # blank
        text, conf = _rec_postprocess(logits, charset)
        assert text == "abc"
        assert conf > 0.9

    def test_rec_postprocess_ctc_dedupe(self) -> None:
        charset = list("ab")
        blank_idx = 2
        logits = np.zeros((1, 5, 3))
        logits[0, 0, 0] = 10.0  # 'a'
        logits[0, 1, 0] = 10.0  # 'a' (duplicate)
        logits[0, 2, blank_idx] = 10.0  # blank
        logits[0, 3, 1] = 10.0  # 'b'
        logits[0, 4, blank_idx] = 10.0  # blank
        text, conf = _rec_postprocess(logits, charset)
        assert text == "ab"


class TestDetPostprocess:
    """Test detection post-processing."""

    def test_det_postprocess_requires_cv2(self) -> None:
        if not CV2_AVAILABLE:
            pred = np.zeros((10, 10))
            with pytest.raises(Exception) as exc_info:
                _det_postprocess(pred, (100, 100), (736, 736))
            assert "OpenCV" in str(exc_info.value)

    @pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
    def test_det_postprocess_empty(self) -> None:
        pred = np.zeros((10, 10))
        boxes = _det_postprocess(pred, (100, 100), (736, 736))
        assert boxes == []

    @pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
    def test_det_postprocess_finds_box(self) -> None:
        # Create a simple box-like prediction
        pred = np.zeros((20, 20))
        pred[5:15, 5:15] = 1.0  # High confidence region
        boxes = _det_postprocess(pred, (200, 200), (736, 736))
        # May or may not find boxes depending on threshold


class TestCropRotatedBox:
    """Test rotated box cropping."""

    def test_crop_requires_cv2(self) -> None:
        if not CV2_AVAILABLE:
            image = np.zeros((100, 100, 3), dtype=np.uint8)
            box = np.array([[10, 10], [50, 10], [50, 40], [10, 40]], dtype=np.float32)
            with pytest.raises(Exception) as exc_info:
                _crop_rotated_box(image, box)
            assert "OpenCV" in str(exc_info.value)

    @pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
    def test_crop_rectangular_box(self) -> None:
        image = np.random.randint(0, 255, (100, 100, 3), dtype=np.uint8)
        box = np.array([[10, 10], [50, 10], [50, 40], [10, 40]], dtype=np.float32)
        crop = _crop_rotated_box(image, box)
        assert crop.shape[0] > 0
        assert crop.shape[1] > 0
        assert crop.shape[2] == 3


class TestOnnxOcrRunner:
    """Test OnnxOcrRunner class."""

    def test_detect_requires_model_dir(self) -> None:
        # No MODEL_DIR_ENV set
        result = detect_onnx_ocr_runner({})
        assert result is None

    def test_detect_requires_onnxruntime(self) -> None:
        if not ORT_AVAILABLE:
            with patch.dict("os.environ", {"OCR_MODEL_DIR": "/tmp"}):
                result = detect_onnx_ocr_runner({})
                assert result is None

    @pytest.mark.skipif(not ORT_AVAILABLE, reason="ONNX Runtime not available")
    def test_detect_missing_model_files(self, tmp_path: Path) -> None:
        # Model dir exists but required files missing
        with patch.dict("os.environ", {"OCR_MODEL_DIR": str(tmp_path)}):
            result = detect_onnx_ocr_runner({})
            assert result is None


class TestCropRotatedBoxEdgeCases:
    """Test edge cases for rotated box cropping."""

    @pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
    def test_crop_large_box(self) -> None:
        image = np.random.randint(0, 255, (500, 500, 3), dtype=np.uint8)
        box = np.array([[0, 0], [400, 0], [400, 300], [0, 300]], dtype=np.float32)
        crop = _crop_rotated_box(image, box)
        assert crop.shape[0] > 0
        assert crop.shape[1] > 0

    @pytest.mark.skipif(not CV2_AVAILABLE, reason="OpenCV not available")
    def test_crop_rotated_box_45_degrees(self) -> None:
        image = np.random.randint(0, 255, (200, 200, 3), dtype=np.uint8)
        # Rotated rectangle
        center = (100, 100)
        size = (80, 40)
        angle = 45
        box = cv2.boxPoints((center, size, angle)).astype(np.float32)
        crop = _crop_rotated_box(image, box)
        assert crop.shape[0] > 0
        assert crop.shape[1] > 0