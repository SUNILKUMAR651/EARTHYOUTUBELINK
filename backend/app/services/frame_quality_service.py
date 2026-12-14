from dataclasses import dataclass

import cv2
import numpy as np

from app.config import Settings


@dataclass(frozen=True)
class FrameQualityMetrics:
    sharpness_score: float
    brightness_score: float
    contrast_score: float
    exposure_status: str
    is_low_quality: bool
    quality_warning: str | None


class FrameQualityService:
    """Evaluates sharpness, brightness, contrast, and exposure without modifying original frames."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def evaluate_frame(self, bgr_frame: np.ndarray) -> FrameQualityMetrics:
        if bgr_frame is None or bgr_frame.size == 0:
            return FrameQualityMetrics(
                sharpness_score=0.0,
                brightness_score=0.0,
                contrast_score=0.0,
                exposure_status="unreadable",
                is_low_quality=True,
                quality_warning="Empty or unreadable decoded frame.",
            )

        gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY)
        height, width = gray.shape[:2]

        # Normalize evaluation scale so sharpness threshold stays consistent across 720p/1080p/4K
        if width > 960:
            scale = 960.0 / float(width)
            eval_gray = cv2.resize(
                gray,
                (960, max(1, int(round(height * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        else:
            eval_gray = gray

        laplacian = cv2.Laplacian(eval_gray, cv2.CV_64F)
        sharpness = round(float(laplacian.var()), 2)
        brightness = round(float(np.mean(eval_gray)), 2)
        contrast = round(float(np.std(eval_gray)), 2)

        warnings: list[str] = []
        exposure_status = "balanced"

        if brightness < 35.0:
            exposure_status = "underexposed"
            warnings.append("Underexposed / very dark frame")
        elif brightness > 248.0:
            exposure_status = "overexposed"
            warnings.append("Overexposed / strong glare detected")

        if contrast < 8.0:
            warnings.append("Low visual contrast")

        # Flat blank boards naturally have lower Laplacian variance; combine with contrast check
        if sharpness < self.settings.frame_blur_laplacian_threshold and contrast >= 8.0:
            warnings.append("Low sharpness / possible motion blur")
        elif sharpness < 15.0 and contrast < 8.0:
            warnings.append("Near-blank or very soft frame")

        if width < 480 or height < 360:
            warnings.append(f"Low source resolution ({width}x{height})")

        is_low_quality = len(warnings) > 0
        warning_text = "; ".join(warnings) if warnings else None

        return FrameQualityMetrics(
            sharpness_score=sharpness,
            brightness_score=brightness,
            contrast_score=contrast,
            exposure_status=exposure_status,
            is_low_quality=is_low_quality,
            quality_warning=warning_text,
        )
