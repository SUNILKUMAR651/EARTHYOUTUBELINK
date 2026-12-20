import logging
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pytesseract
from pytesseract import Output

from app.config import Settings
from app.schemas.ocr_schema import (
    FrameOCRStatusEnum,
    OCRReviewCategoryEnum,
    OCRTextBoxSchema,
    PreprocessingMetadata,
)
from app.services.image_preprocessing_service import PreprocessedVariant

logger = logging.getLogger(__name__)

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
LATIN_RE = re.compile(r"[A-Za-z]")
DIGIT_SYMBOL_RE = re.compile(r"[0-9+\-*/=<>^%().,]")
MATH_EXPRESSION_RE = re.compile(
    r"(\d+\s*/\s*\d+|[A-Za-z0-9]\s*[+\-*=^×÷<>]\s*[A-Za-z0-9]|\^|\b(?:HCF|LCM|sin|cos|tan|log|sqrt)\b|=|\d+%)",
    re.IGNORECASE,
)
MATH_SYMBOLS = ["=", "+", "-", "*", "/", "^", "%", "×", "÷", "√", "<", ">"]


@dataclass(frozen=True)
class OCREngineStatus:
    engine: str
    available: bool
    version: str
    languages: list[str]
    binary_path: str | None


@dataclass(frozen=True)
class OCRExtractionOutcome:
    raw_text: str
    bounding_boxes: list[OCRTextBoxSchema]
    ocr_confidence: float
    raw_ocr_confidence: float
    detected_language: str
    processing_status: FrameOCRStatusEnum
    review_category: OCRReviewCategoryEnum
    selected_variant_name: str
    selected_image: np.ndarray
    preprocessing_meta: PreprocessingMetadata
    processing_duration_ms: float
    review_required: bool
    review_reasons: list[str]
    engine_version: str
    math_detected: bool = False
    math_symbols_found: list[str] | None = None
    math_review_required: bool = False
    equation_crop_bgr: np.ndarray | None = None


def compute_cer_wer(reference_text: str, hypothesis_text: str) -> dict[str, float]:
    """
    Compute actual Character Error Rate (CER) and Word Error Rate (WER)
    using Levenshtein edit distance against a ground-truth transcription.
    """
    ref_norm = " ".join(reference_text.split())
    hyp_norm = " ".join(hypothesis_text.split())

    def _levenshtein(seq_a: list[str] | str, seq_b: list[str] | str) -> int:
        n, m = len(seq_a), len(seq_b)
        if n == 0:
            return m
        if m == 0:
            return n
        prev = list(range(m + 1))
        for i in range(1, n + 1):
            curr = [i] + [0] * m
            a_i = seq_a[i - 1]
            for j in range(1, m + 1):
                cost = 0 if a_i == seq_b[j - 1] else 1
                curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            prev = curr
        return prev[m]

    char_edits = _levenshtein(ref_norm, hyp_norm)
    cer = char_edits / float(max(1, len(ref_norm))) if len(ref_norm) > 0 else (0.0 if not hyp_norm else 1.0)

    ref_words = ref_norm.split()
    hyp_words = hyp_norm.split()
    word_edits = _levenshtein(ref_words, hyp_words)
    wer = word_edits / float(max(1, len(ref_words))) if len(ref_words) > 0 else (0.0 if not hyp_words else 1.0)

    return {
        "cer": round(cer, 4),
        "wer": round(wer, 4),
        "char_accuracy_percent": round(max(0.0, (1.0 - min(1.0, cer)) * 100.0), 2),
        "word_accuracy_percent": round(max(0.0, (1.0 - min(1.0, wer)) * 100.0), 2),
        "reference_chars": float(len(ref_norm)),
        "reference_words": float(len(ref_words)),
    }


class OCRService:
    """
    Modular local CPU OCR service backed by Tesseract 5.x (pytesseract) supporting
    English, Hindi Devanagari, mixed-language lectures, numbers, and symbols.
    Never invents hidden/missing text or post-processes via generative LLMs.
    """

    _cached_status: dict[str, tuple[float, OCREngineStatus]] = {}

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.binary_path = self._resolve_tesseract_binary(settings.tesseract_path)
        if self.binary_path:
            pytesseract.pytesseract.tesseract_cmd = self.binary_path
        self.tessdata_dir = settings.resolved_tessdata_dir
        if self.tessdata_dir is not None:
            os.environ["TESSDATA_PREFIX"] = str(self.tessdata_dir)
        # Prevent OpenMP thread contention across CPU cores & keep FastAPI responsive during batches
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")
        try:
            cv2.setNumThreads(2)
        except Exception:
            pass

    @staticmethod
    def _resolve_tesseract_binary(configured_path: str) -> str | None:
        candidates = [
            configured_path.strip(),
            shutil.which(configured_path.strip()) or "",
            shutil.which("tesseract") or "",
            str(Path.home() / "AppData" / "Local" / "Tesseract-OCR" / "tesseract.exe"),
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ]
        for cand in candidates:
            if not cand:
                continue
            p = Path(cand)
            if p.is_file():
                return str(p)
        return None

    def check_availability(self) -> OCREngineStatus:
        if not self.binary_path:
            return OCREngineStatus(
                engine="tesseract",
                available=False,
                version="not installed",
                languages=[],
                binary_path=None,
            )
        tess_key = f"{self.binary_path}|{self.tessdata_dir or ''}"
        now_m = time.monotonic()
        cached = self._cached_status.get(tess_key)
        if cached is not None and (now_m - cached[0]) < 20.0:
            return cached[1]
        try:
            env = os.environ.copy()
            if self.tessdata_dir is not None:
                env["TESSDATA_PREFIX"] = str(self.tessdata_dir)
            ver_proc = subprocess.run(
                [self.binary_path, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env=env,
            )
            ver_line = (ver_proc.stdout or ver_proc.stderr or "").splitlines()[0].strip()
            langs_cmd = [self.binary_path]
            if self.tessdata_dir is not None:
                langs_cmd.extend(["--tessdata-dir", str(self.tessdata_dir)])
            langs_cmd.append("--list-langs")
            langs_proc = subprocess.run(
                langs_cmd,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env=env,
            )
            langs = [
                ln.strip()
                for ln in (langs_proc.stdout or "").splitlines()[1:]
                if ln.strip()
            ]
            res_status = OCREngineStatus(
                engine="tesseract",
                available=ver_proc.returncode == 0,
                version=ver_line or "tesseract",
                languages=langs,
                binary_path=self.binary_path,
            )
            self._cached_status[tess_key] = (now_m, res_status)
            return res_status
        except Exception as exc:
            logger.warning("Tesseract health probe failed: %s", exc)
            return OCREngineStatus(
                engine="tesseract",
                available=False,
                version=f"error: {exc}",
                languages=[],
                binary_path=self.binary_path,
            )

    @staticmethod
    def detect_script_language(text: str) -> str:
        if not text.strip():
            return "empty"
        has_dev = bool(DEVANAGARI_RE.search(text))
        has_lat = bool(LATIN_RE.search(text))
        if has_dev and has_lat:
            return "mixed_eng_hin"
        if has_dev:
            return "hindi"
        if has_lat:
            return "english"
        if DIGIT_SYMBOL_RE.search(text):
            return "numeric_or_symbols"
        return "other"

    def _run_tesseract_pass(
        self, image: np.ndarray, languages: str, psm: int = 6
    ) -> tuple[str, list[OCRTextBoxSchema], float]:
        config = f"--oem 1 --psm {psm}"
        data = pytesseract.image_to_data(
            image,
            lang=languages,
            config=config,
            output_type=Output.DICT,
        )

        boxes: list[OCRTextBoxSchema] = []
        lines_map: dict[tuple[int, int, int], list[str]] = {}
        confs: list[float] = []
        weights: list[int] = []

        n = len(data.get("text", []))
        for i in range(n):
            word = str(data["text"][i] or "").strip()
            raw_conf = float(data["conf"][i]) if str(data["conf"][i]).strip() != "-1" else -1.0
            if not word or raw_conf < 0.0:
                continue

            conf = max(0.0, min(100.0, raw_conf))
            has_alnum = bool(re.search(r"[A-Za-z0-9\u0900-\u097F]", word))
            is_math_tok = word in MATH_SYMBOLS
            # Filter noisy non-alphanumeric border/grid speckles without dropping valid math tokens or Devanagari
            if not has_alnum and not is_math_tok and (conf < 45.0 or len(word) <= 2):
                continue
            if len(word) == 1 and not has_alnum and not is_math_tok and conf < 55.0:
                continue

            block_num = int(data["block_num"][i])
            line_num = int(data["line_num"][i])
            word_num = int(data["word_num"][i])

            box = OCRTextBoxSchema(
                text=word,
                x=max(0, int(data["left"][i])),
                y=max(0, int(data["top"][i])),
                width=max(0, int(data["width"][i])),
                height=max(0, int(data["height"][i])),
                confidence=round(conf, 2),
                block_num=block_num,
                line_num=line_num,
                word_num=word_num,
            )
            boxes.append(box)
            key = (block_num, int(data["par_num"][i]), line_num)
            lines_map.setdefault(key, []).append(word)
            confs.append(conf)
            weights.append(max(1, len(word)))

        # Assemble lines strictly in block -> paragraph -> line reading order
        ordered_lines = [" ".join(lines_map[k]) for k in sorted(lines_map.keys())]
        raw_text = "\n".join(ordered_lines).strip()

        if not confs:
            return "", [], 0.0
        weighted_conf = sum(c * w for c, w in zip(confs, weights)) / float(sum(weights))
        return raw_text, boxes, round(weighted_conf, 2)

    def _detect_math_evidence(
        self,
        raw_text: str,
        boxes: list[OCRTextBoxSchema],
        original_cropped_bgr: np.ndarray | None,
        processed_shape: tuple[int, int],
        threshold: float,
    ) -> tuple[bool, list[str], bool, np.ndarray | None]:
        # Ignore bilingual slash inside alphabetical units like "days/दिन" or "litres/लीटर"
        sanitized_text = re.sub(r"[A-Za-z\u0900-\u097F]+/[A-Za-z\u0900-\u097F]+", " ", raw_text)
        found_syms = sorted({sym for sym in MATH_SYMBOLS if sym in sanitized_text})
        has_expr = bool(MATH_EXPRESSION_RE.search(sanitized_text))
        math_detected = has_expr or len(found_syms) >= 1

        # Identify strictly genuine math-token bounding boxes (exclude bilingual word/unit slashes)
        math_boxes = []
        for b in boxes:
            tok = b.text.strip()
            if re.fullmatch(r"[A-Za-z\u0900-\u097F]+/[A-Za-z\u0900-\u097F]+", tok):
                continue
            if re.search(r"(\d+\s*[+\-*/=^%×÷√]\s*\d*|\d+/\d+|[A-Za-z]\^\d+)", tok) or tok in {"+", "-", "*", "/", "=", "^", "%", "×", "÷", "√"} or tok.isdigit():
                math_boxes.append(b)

        # Require low confidence (<68%) on explicit algebraic math/fraction tokens or >=3 weak math tokens
        low_math_boxes = [b for b in math_boxes if b.confidence < min(68.0, threshold)]
        low_op_boxes = [
            b for b in math_boxes
            if (
                any(op in b.text for op in ("^", "=", "×", "÷", "√"))
                or bool(re.search(r"\d+/\d+", b.text))
            )
            and b.confidence < 68.0
        ]
        math_review_required = math_detected and (
            len(low_math_boxes) >= 3
            or len(low_op_boxes) >= 1
        )

        crop_bgr: np.ndarray | None = None
        if math_review_required and original_cropped_bgr is not None and original_cropped_bgr.size > 0 and math_boxes:
            target_boxes = low_math_boxes if low_math_boxes else math_boxes
            ph, pw = processed_shape
            oh, ow = original_cropped_bgr.shape[:2]
            sx = ow / float(max(1, pw))
            sy = oh / float(max(1, ph))
            x0 = max(0, int(min(b.x for b in target_boxes) * sx) - 48)
            y0 = max(0, int(min(b.y for b in target_boxes) * sy) - 36)
            x1 = min(ow, int(max(b.x + b.width for b in target_boxes) * sx) + 48)
            y1 = min(oh, int(max(b.y + b.height for b in target_boxes) * sy) + 36)
            # If the equation crop spans most of the board horizontally or vertically,
            # expand cleanly to avoid clipping adjacent question text or calculation steps.
            if (x1 - x0) >= int(ow * 0.48):
                x0 = 0
                x1 = ow
            if (y1 - y0) >= int(oh * 0.45):
                y0 = 0
                y1 = oh
            if (x1 - x0) >= 24 and (y1 - y0) >= 18:
                crop_bgr = original_cropped_bgr[y0:y1, x0:x1].copy()

        return math_detected, found_syms, math_review_required, crop_bgr

    def _retry_weak_zones(
        self,
        image: np.ndarray,
        boxes: list[OCRTextBoxSchema],
        languages: str,
        threshold: float,
    ) -> tuple[str, list[OCRTextBoxSchema], float] | None:
        """
        Confidence-aware zone retry: zooms into low-confidence text lines with extra
        border padding and tests --psm 6 / --psm 7 on cropped line bands.
        """
        if not boxes:
            return None
        ih, iw = image.shape[:2]
        line_groups: dict[tuple[int, int], list[OCRTextBoxSchema]] = {}
        for b in boxes:
            line_groups.setdefault((b.block_num, b.line_num), []).append(b)

        improved_any = False
        new_lines_text: list[str] = []
        updated_boxes: list[OCRTextBoxSchema] = []
        confs: list[float] = []
        weights: list[int] = []

        for key in sorted(line_groups.keys()):
            line_boxes = line_groups[key]
            line_text = " ".join(b.text for b in line_boxes)
            lw = sum(max(1, len(b.text)) for b in line_boxes)
            line_conf = sum(b.confidence * max(1, len(b.text)) for b in line_boxes) / float(max(1, lw))

            if line_conf < threshold and len(line_boxes) <= 18:
                lx0 = max(0, min(b.x for b in line_boxes) - 14)
                ly0 = max(0, min(b.y for b in line_boxes) - 10)
                lx1 = min(iw, max(b.x + b.width for b in line_boxes) + 14)
                ly1 = min(ih, max(b.y + b.height for b in line_boxes) + 10)
                if (lx1 - lx0) >= 32 and (ly1 - ly0) >= 14:
                    patch = image[ly0:ly1, lx0:lx1]
                    up = cv2.resize(patch, None, fx=1.6, fy=1.6, interpolation=cv2.INTER_CUBIC)
                    bg_val = int(np.median(up))
                    padded = cv2.copyMakeBorder(up, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=bg_val)
                    r_text, r_boxes, r_conf = self._run_tesseract_pass(padded, languages, psm=6)
                    if r_text and r_conf >= line_conf + 6.0 and len(r_boxes) >= 1:
                        # Map box coordinates roughly back into full processed image coordinates
                        mapped = [
                            OCRTextBoxSchema(
                                text=rb.text,
                                x=max(0, lx0 + int((rb.x - 18) / 1.6)),
                                y=max(0, ly0 + int((rb.y - 18) / 1.6)),
                                width=max(1, int(rb.width / 1.6)),
                                height=max(1, int(rb.height / 1.6)),
                                confidence=rb.confidence,
                                block_num=key[0],
                                line_num=key[1],
                                word_num=rb.word_num,
                            )
                            for rb in r_boxes
                        ]
                        new_lines_text.append(r_text.replace("\n", " ").strip())
                        updated_boxes.extend(mapped)
                        for mb in mapped:
                            w_len = max(1, len(mb.text))
                            confs.append(mb.confidence)
                            weights.append(w_len)
                        improved_any = True
                        continue

            new_lines_text.append(line_text)
            updated_boxes.extend(line_boxes)
            for b in line_boxes:
                confs.append(b.confidence)
                weights.append(max(1, len(b.text)))

        if not improved_any or not confs:
            return None
        new_avg = round(sum(c * w for c, w in zip(confs, weights)) / float(sum(weights)), 2)
        return "\n".join(ln for ln in new_lines_text if ln).strip(), updated_boxes, new_avg

    def extract_text_from_variants(
        self,
        variants: list[PreprocessedVariant],
        base_pre_meta: PreprocessingMetadata,
        languages: str | None = None,
        confidence_threshold: float | None = None,
        board_confidence: float = 1.0,
        teacher_obscured: bool = False,
        board_review_required: bool = False,
        is_low_quality_frame: bool = False,
        occlusion_ratio: float = 0.0,
        original_cropped_bgr: np.ndarray | None = None,
        fallback_variants_fn: Callable[[], list[PreprocessedVariant]] | None = None,
    ) -> OCRExtractionOutcome:
        started = time.monotonic()
        status_info = self.check_availability()
        if not status_info.available:
            raise RuntimeError(
                "Local Tesseract OCR binary is unavailable. Install Tesseract and set TESSERACT_PATH in backend/.env."
            )

        requested_langs = (languages or self.settings.ocr_languages or "eng").strip()
        avail_set = set(status_info.languages)
        usable_parts = [part.strip() for part in requested_langs.split("+") if part.strip() in avail_set]
        effective_langs = "+".join(usable_parts) if usable_parts else ("eng" if "eng" in avail_set else status_info.languages[0])
        threshold = float(
            confidence_threshold
            if confidence_threshold is not None
            else self.settings.ocr_confidence_threshold
        )
        retry_threshold = float(getattr(self.settings, "ocr_region_retry_threshold", 84.0))

        best_score = -1.0
        best_result: tuple[str, list[OCRTextBoxSchema], float, PreprocessedVariant] | None = None

        # Evaluate primary cleaned variant first; evaluate secondary candidates only if below retry threshold
        candidate_variants = list(variants)
        idx = 0
        fallbacks_loaded = False
        while idx < len(candidate_variants):
            variant = candidate_variants[idx]
            raw_text, boxes, avg_conf = self._run_tesseract_pass(
                variant.image, effective_langs, psm=6
            )
            if not raw_text or (avg_conf < retry_threshold and len(boxes) <= 6):
                sparse_text, sparse_boxes, sparse_conf = self._run_tesseract_pass(
                    variant.image, effective_langs, psm=11
                )
                if sparse_text and (
                    (len(sparse_text) > len(raw_text) and sparse_conf >= avg_conf - 4.0)
                    or (sparse_conf > avg_conf + 6.0 and len(sparse_boxes) >= max(2, len(boxes) // 2))
                ):
                    raw_text, boxes, avg_conf = sparse_text, sparse_boxes, sparse_conf

            valid_tokens = sum(1 for b in boxes if re.search(r"[A-Za-z0-9\u0900-\u097F]", b.text))
            score = (avg_conf + min(22.0, float(valid_tokens) * 1.1)) if raw_text and valid_tokens > 0 else 0.0
            if best_result is None or score > best_score:
                best_score = score
                best_result = (raw_text, boxes, avg_conf, variant)

            if idx == 0 and raw_text and avg_conf >= max(threshold + 3.0, retry_threshold) and valid_tokens >= 3:
                break
            if idx == 0 and not fallbacks_loaded and fallback_variants_fn is not None:
                candidate_variants.extend(fallback_variants_fn())
                fallbacks_loaded = True
            idx += 1

        assert best_result is not None
        final_text, final_boxes, final_conf, chosen_variant = best_result

        # Confidence-aware line/zone upscale retry for weak lines or equations
        if final_text and final_conf < retry_threshold and final_boxes:
            zone_retried = self._retry_weak_zones(
                chosen_variant.image, final_boxes, effective_langs, threshold
            )
            if zone_retried is not None:
                z_text, z_boxes, z_conf = zone_retried
                if z_conf > final_conf:
                    final_text, final_boxes, final_conf = z_text, z_boxes, z_conf

        raw_ocr_confidence = final_conf
        detected_lang = self.detect_script_language(final_text)

        edge_density = float(
            np.count_nonzero(cv2.Canny(chosen_variant.image, 60, 160))
        ) / float(max(1, chosen_variant.image.size))

        math_detected, math_symbols, math_review, eq_crop = self._detect_math_evidence(
            raw_text=final_text,
            boxes=final_boxes,
            original_cropped_bgr=original_cropped_bgr,
            processed_shape=chosen_variant.image.shape[:2],
            threshold=threshold,
        )

        valid_words = [b for b in final_boxes if len(re.sub(r"[^A-Za-z0-9\u0900-\u097F]", "", b.text)) >= 2]
        suspected_non_edu = (
            occlusion_ratio >= 0.35 and len(valid_words) < 4 and final_conf < 55.0
        ) or (
            teacher_obscured and len(valid_words) < 3 and final_conf < 45.0
        )

        reasons: list[str] = []
        if suspected_non_edu:
            reasons.append("Frame appears to contain non-board foreground / webcam scene without clear writing.")
        if teacher_obscured and (final_conf < threshold or occlusion_ratio >= 0.22):
            reasons.append(f"Teacher/UI foreground overlap detected ({occlusion_ratio * 100:.1f}% masked/flagged).")
        if (board_review_required or board_confidence < 0.62) and final_conf < threshold:
            reasons.append(f"Board region detection uncertainty ({round(board_confidence * 100, 1)}%).")
        if is_low_quality_frame and final_conf < threshold:
            reasons.append("Source frame was flagged as low quality / blurry in Phase 4.")
        if math_review:
            reasons.append("Mathematical notation/equations had low confidence; original equation crop preserved.")

        if not final_text:
            proc_status = FrameOCRStatusEnum.EMPTY
            if suspected_non_edu:
                review_category = OCRReviewCategoryEnum.SUSPECTED_NON_EDUCATIONAL
            else:
                review_category = OCRReviewCategoryEnum.EMPTY_BOARD
                if edge_density > 0.018:
                    reasons.append("Visual strokes/diagrams detected on board, but no text was recognized cleanly.")
        elif final_conf < threshold:
            proc_status = FrameOCRStatusEnum.LOW_CONFIDENCE
            reasons.append(
                f"OCR confidence {final_conf:.1f}% is below configured review threshold ({threshold:.0f}%)."
            )
            if suspected_non_edu:
                review_category = OCRReviewCategoryEnum.SUSPECTED_NON_EDUCATIONAL
            elif teacher_obscured and occlusion_ratio >= 0.04:
                review_category = OCRReviewCategoryEnum.PARTIALLY_OBSTRUCTED
            elif math_review:
                review_category = OCRReviewCategoryEnum.UNREADABLE_MATH
            else:
                review_category = OCRReviewCategoryEnum.LOW_CONFIDENCE_TEXT
        else:
            proc_status = FrameOCRStatusEnum.SUCCESS
            if teacher_obscured and occlusion_ratio >= 0.22:
                review_category = OCRReviewCategoryEnum.PARTIALLY_OBSTRUCTED
            elif math_review:
                review_category = OCRReviewCategoryEnum.UNREADABLE_MATH
            else:
                review_category = OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT

        review_required = (len(reasons) > 0) or (
            review_category != OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT and review_category != OCRReviewCategoryEnum.EMPTY_BOARD
        )
        updated_pre_meta = base_pre_meta.model_copy(
            update={
                "selected_variant": chosen_variant.name,
                "processed_height": int(chosen_variant.image.shape[0]),
                "processed_width": int(chosen_variant.image.shape[1]),
            }
        )
        duration_ms = round((time.monotonic() - started) * 1000.0, 2)

        return OCRExtractionOutcome(
            raw_text=final_text,
            bounding_boxes=final_boxes,
            ocr_confidence=final_conf,
            raw_ocr_confidence=raw_ocr_confidence,
            detected_language=detected_lang,
            processing_status=proc_status,
            review_category=review_category,
            selected_variant_name=chosen_variant.name,
            selected_image=chosen_variant.image,
            preprocessing_meta=updated_pre_meta,
            processing_duration_ms=duration_ms,
            review_required=review_required,
            review_reasons=reasons,
            engine_version=status_info.version,
            math_detected=math_detected,
            math_symbols_found=math_symbols,
            math_review_required=math_review,
            equation_crop_bgr=eq_crop,
        )
