from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np

from app.schemas.ocr_schema import PreprocessingMetadata


@dataclass(frozen=True)
class PreprocessedVariant:
    name: str
    image: np.ndarray


@dataclass(frozen=True)
class PreprocessingResult:
    primary_image: np.ndarray
    variants: list[PreprocessedVariant]
    board_polarity: Literal["light_board", "dark_board", "mixed"]
    deskew_angle_degrees: float
    upscaled: bool
    metadata: PreprocessingMetadata


class ImagePreprocessingService:
    """
    Phase 5.1 adaptive educational board preprocessing pipeline preserving
    original frames unchanged and generating OCR-optimized variants for dark
    boards (with multi-color blue/cyan/yellow/white ink), light whiteboards,
    projected slides, fractions, exponents, and Hindi Devanagari matras.
    """

    @staticmethod
    def _estimate_deskew_angle(gray: np.ndarray) -> float:
        edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 50, 150)
        lines = cv2.HoughLinesP(
            edges, 1, np.pi / 180.0, threshold=70, minLineLength=max(40, gray.shape[1] // 8), maxLineGap=12
        )
        if lines is None or len(lines) == 0:
            return 0.0
        angles: list[float] = []
        for line in np.asarray(lines).reshape(-1, 4)[:40]:
            x1, y1, x2, y2 = int(line[0]), int(line[1]), int(line[2]), int(line[3])
            dx = x2 - x1
            dy = y2 - y1
            if abs(dx) < 10:
                continue
            deg = float(np.degrees(np.arctan2(dy, dx)))
            if abs(deg) <= 7.5:
                angles.append(deg)
        if len(angles) < 3:
            return 0.0
        median_angle = float(np.median(angles))
        return round(median_angle, 2) if abs(median_angle) >= 0.8 else 0.0

    @staticmethod
    def _rotate_safe(img: np.ndarray, angle_deg: float, border_val: int | tuple[int, int, int]) -> np.ndarray:
        if abs(angle_deg) < 0.8:
            return img
        h, w = img.shape[:2]
        center = (w / 2.0, h / 2.0)
        mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
        return cv2.warpAffine(
            img,
            mat,
            (w, h),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=border_val,
        )

    @staticmethod
    def _safe_sharpen(gray: np.ndarray) -> np.ndarray:
        blur = cv2.GaussianBlur(gray, (0, 0), sigmaX=1.05)
        return cv2.addWeighted(gray, 1.28, blur, -0.28, 0)

    def _prepare_context(
        self, board_bgr: np.ndarray
    ) -> tuple[
        np.ndarray,
        np.ndarray,
        Literal["light_board", "dark_board", "mixed"],
        float,
        bool,
        np.ndarray,
        cv2.CLAHE,
    ]:
        if board_bgr is None or board_bgr.size == 0:
            raise ValueError("Empty board image supplied to preprocessing.")

        h, w = board_bgr.shape[:2]
        upscaled = False
        working_bgr = board_bgr
        # Upscale smaller crops/frames (~1250px wide target) so Hindi matras, decimals & exponents stay sharp
        if h < 720 or w < 1200:
            scale = min(2.2, max(1.4, 1280.0 / float(max(1, w))))
            working_bgr = cv2.resize(
                board_bgr,
                (int(round(w * scale)), int(round(h * scale))),
                interpolation=cv2.INTER_CUBIC,
            )
            upscaled = True

        gray_raw = cv2.cvtColor(working_bgr, cv2.COLOR_BGR2GRAY)
        mean_luma = float(np.mean(gray_raw))
        dark_ratio = float(np.count_nonzero(gray_raw < 110)) / float(gray_raw.size)

        if mean_luma < 120.0 or dark_ratio > 0.62:
            polarity: Literal["light_board", "dark_board", "mixed"] = "dark_board"
        elif mean_luma > 165.0:
            polarity = "light_board"
        else:
            polarity = "mixed"

        deskew_angle = self._estimate_deskew_angle(gray_raw)
        if abs(deskew_angle) >= 0.8:
            fill_bgr = (28, 28, 28) if polarity == "dark_board" else (245, 245, 245)
            working_bgr = self._rotate_safe(working_bgr, deskew_angle, fill_bgr)
            gray_raw = cv2.cvtColor(working_bgr, cv2.COLOR_BGR2GRAY)

        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        return working_bgr, gray_raw, polarity, deskew_angle, upscaled, clahe

    def prepare_primary_and_lazy_fallbacks(
        self, board_bgr: np.ndarray
    ) -> tuple[PreprocessingResult, Callable[[], list[PreprocessedVariant]]]:
        """
        Compute only the primary OCR-ready variant upfront; secondary variants are built
        lazily only if primary OCR confidence is below threshold.
        """
        working_bgr, gray_raw, polarity, deskew_angle, upscaled, clahe = self._prepare_context(board_bgr)

        if polarity == "dark_board":
            max_chan = np.max(working_bgr, axis=2)
            max_smooth = cv2.bilateralFilter(max_chan, d=5, sigmaColor=24, sigmaSpace=24)
            inv_max = cv2.bitwise_not(self._safe_sharpen(clahe.apply(max_smooth)))
            inv_max_clean = np.clip((inv_max.astype(np.int16) - 10) * 1.08, 0, 255).astype(np.uint8)
            primary_var = PreprocessedVariant("dark_board_maxchannel_inverted", inv_max_clean)
            candidate_names = [
                "dark_board_maxchannel_inverted",
                "dark_board_inverted",
                "dark_board_otsu",
            ]

            def _build_fallbacks() -> list[PreprocessedVariant]:
                denoised = cv2.bilateralFilter(gray_raw, d=5, sigmaColor=28, sigmaSpace=28)
                clahe_gray = self._safe_sharpen(clahe.apply(denoised))
                inv = cv2.bitwise_not(clahe_gray)
                blurred_max = cv2.GaussianBlur(inv_max_clean, (3, 3), 0)
                _, otsu_img = cv2.threshold(blurred_max, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                return [
                    PreprocessedVariant("dark_board_inverted", self._safe_sharpen(inv)),
                    PreprocessedVariant("dark_board_otsu", otsu_img),
                ]
        else:
            denoised = cv2.bilateralFilter(gray_raw, d=5, sigmaColor=28, sigmaSpace=28)
            clahe_gray = self._safe_sharpen(clahe.apply(denoised))
            primary_var = PreprocessedVariant("clean_gray_clahe", clahe_gray)
            candidate_names = [
                "clean_gray_clahe",
                "color_ink_enhanced",
                "light_board_otsu",
            ]

            def _build_fallbacks() -> list[PreprocessedVariant]:
                hsv = cv2.cvtColor(working_bgr, cv2.COLOR_BGR2HSV)
                sat = hsv[:, :, 1]
                val = hsv[:, :, 2]
                colored_ink = np.clip(val.astype(np.int16) - (sat.astype(np.int16) // 2), 0, 255).astype(np.uint8)
                color_enhanced = self._safe_sharpen(clahe.apply(cv2.bilateralFilter(colored_ink, 5, 26, 26)))
                blurred = cv2.GaussianBlur(denoised, (3, 3), 0)
                _, otsu_img = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                return [
                    PreprocessedVariant("color_ink_enhanced", color_enhanced),
                    PreprocessedVariant("light_board_otsu", otsu_img),
                ]

        primary = primary_var.image
        ph, pw = primary.shape[:2]
        meta = PreprocessingMetadata(
            selected_variant=primary_var.name,
            board_polarity=polarity,
            deskew_angle_degrees=deskew_angle,
            upscaled=upscaled,
            processed_width=pw,
            processed_height=ph,
            candidates_evaluated=candidate_names,
        )
        return (
            PreprocessingResult(
                primary_image=primary,
                variants=[primary_var],
                board_polarity=polarity,
                deskew_angle_degrees=deskew_angle,
                upscaled=upscaled,
                metadata=meta,
            ),
            _build_fallbacks,
        )

    def prepare_variants(self, board_bgr: np.ndarray) -> PreprocessingResult:
        res, build_fallbacks = self.prepare_primary_and_lazy_fallbacks(board_bgr)
        all_variants = list(res.variants) + build_fallbacks()
        return PreprocessingResult(
            primary_image=res.primary_image,
            variants=all_variants,
            board_polarity=res.board_polarity,
            deskew_angle_degrees=res.deskew_angle_degrees,
            upscaled=res.upscaled,
            metadata=res.metadata,
        )
