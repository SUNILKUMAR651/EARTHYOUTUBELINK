import cv2
import numpy as np

from app.config import Settings
from app.services.frame_deduplication_service import FrameDeduplicationService
from app.services.visual_change_service import VisualChangeService


def _make_board(text: str) -> np.ndarray:
    img = np.full((720, 1280, 3), 245, dtype=np.uint8)
    cv2.putText(img, text, (160, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (20, 20, 20), 4, cv2.LINE_AA)
    return img


def test_exact_duplicate_filtered_in_recent_window() -> None:
    settings = Settings()
    vis = VisualChangeService(settings)
    dedup = FrameDeduplicationService(settings, vis)

    f1 = _make_board("2x + 4 = 10")
    s1 = vis.build_signature(f1)
    anchors = [(1.0, dedup.frame_digest(s1), s1)]

    res = dedup.check_duplicate(s1, anchors, None, conservative_mode=True, candidate_timestamp=3.0)
    assert res.is_duplicate
    assert res.similarity_score == 1.0


def test_similar_frame_in_distant_lecture_context_not_globally_removed() -> None:
    settings = Settings()
    vis = VisualChangeService(settings)
    dedup = FrameDeduplicationService(settings, vis)

    f1 = _make_board("Step A")
    s1 = vis.build_signature(f1)
    anchors = [(1.0, dedup.frame_digest(s1), s1)]

    # 90 seconds later (> temporal_window_seconds=45s): should NOT be dropped as a global duplicate
    res = dedup.check_duplicate(s1, anchors, None, conservative_mode=True, candidate_timestamp=90.0)
    assert not res.is_duplicate


def test_small_localized_step_not_dropped_as_duplicate() -> None:
    settings = Settings()
    vis = VisualChangeService(settings)
    dedup = FrameDeduplicationService(settings, vis)

    f1 = _make_board("2x = 6")
    f2 = _make_board("2x = 6")
    cv2.putText(f2, "x = 3", (160, 420), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (20, 20, 20), 4, cv2.LINE_AA)

    s1 = vis.build_signature(f1)
    s2 = vis.build_signature(f2)
    metrics = vis.compare(s1, s2, preserve_intermediate_steps=True)
    anchors = [(1.0, dedup.frame_digest(s1), s1)]

    res = dedup.check_duplicate(s2, anchors, metrics, conservative_mode=True, candidate_timestamp=2.0)
    assert not res.is_duplicate
