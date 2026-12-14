import cv2
import numpy as np

from app.config import Settings
from app.services.frame_quality_service import FrameQualityService


def test_sharp_frame_vs_blurry_frame() -> None:
    svc = FrameQualityService(Settings())

    sharp = np.full((720, 1280, 3), 240, dtype=np.uint8)
    cv2.putText(sharp, "E = mc^2", (200, 320), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (15, 15, 15), 4, cv2.LINE_AA)

    blurry = cv2.GaussianBlur(sharp, (31, 31), 9.0)

    q_sharp = svc.evaluate_frame(sharp)
    q_blurry = svc.evaluate_frame(blurry)

    assert q_sharp.sharpness_score > q_blurry.sharpness_score
    assert not q_sharp.is_low_quality
    assert q_blurry.is_low_quality
    assert q_blurry.quality_warning is not None
    assert "blur" in q_blurry.quality_warning.lower() or "sharpness" in q_blurry.quality_warning.lower()


def test_exposure_warnings() -> None:
    svc = FrameQualityService(Settings())
    dark = np.full((720, 1280, 3), 12, dtype=np.uint8)
    bright = np.full((720, 1280, 3), 250, dtype=np.uint8)

    q_dark = svc.evaluate_frame(dark)
    q_bright = svc.evaluate_frame(bright)

    assert q_dark.exposure_status == "underexposed"
    assert q_dark.is_low_quality
    assert q_bright.exposure_status == "overexposed"
    assert q_bright.is_low_quality
