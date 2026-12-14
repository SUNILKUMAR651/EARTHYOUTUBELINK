import cv2
import numpy as np

from app.config import Settings
from app.schemas.frame_schema import CandidateEventTypeEnum
from app.services.visual_change_service import VisualChangeService


def _make_board(lines: list[tuple[str, tuple[int, int]]]) -> np.ndarray:
    img = np.full((720, 1280, 3), 245, dtype=np.uint8)
    for text, org in lines:
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, 1.3, (20, 20, 20), 3, cv2.LINE_AA)
    return img


def test_identical_frames_no_meaningful_change() -> None:
    svc = VisualChangeService(Settings())
    f1 = _make_board([("2x + 4 = 10", (120, 180))])
    f2 = f1.copy()
    m = svc.compare(svc.build_signature(f1), svc.build_signature(f2))
    assert not m.is_meaningful_change
    assert m.ssim_score >= 0.999
    assert m.phash_distance == 0


def test_small_localized_math_symbol_detected() -> None:
    svc = VisualChangeService(Settings())
    f1 = _make_board([("2x + 4 = 10", (120, 180)), ("2x = 10 - 4", (120, 260))])
    f2 = _make_board([
        ("2x + 4 = 10", (120, 180)),
        ("2x = 10 - 4", (120, 260)),
        ("2x = 6", (120, 340)),
    ])
    m = svc.compare(svc.build_signature(f1), svc.build_signature(f2), preserve_intermediate_steps=True)
    assert m.is_meaningful_change
    assert m.localized_change_score > 0.015
    assert m.candidate_event_type in {
        CandidateEventTypeEnum.LOCALIZED_CHANGE,
        CandidateEventTypeEnum.VISUAL_CHANGE,
    }


def test_erasure_and_scene_transition_detection() -> None:
    svc = VisualChangeService(Settings())
    full_board = _make_board([
        ("Integral: int x^2 dx", (100, 140)),
        ("= x^3 / 3 + C", (100, 220)),
        ("d/dx (x^3/3) = x^2", (100, 320)),
        ("Boundary: [0, 3] => 9", (100, 420)),
    ])
    erased_board = _make_board([])

    m_erase = svc.compare(svc.build_signature(full_board), svc.build_signature(erased_board))
    assert m_erase.is_meaningful_change
    assert m_erase.candidate_event_type in {
        CandidateEventTypeEnum.POSSIBLE_ERASURE,
        CandidateEventTypeEnum.SCENE_TRANSITION,
    }

    dark_slide = np.full((720, 1280, 3), 25, dtype=np.uint8)
    cv2.putText(dark_slide, "New Slide", (300, 360), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (240, 240, 240), 4)
    m_slide = svc.compare(svc.build_signature(full_board), svc.build_signature(dark_slide))
    assert m_slide.is_meaningful_change
    assert m_slide.candidate_event_type == CandidateEventTypeEnum.SCENE_TRANSITION
