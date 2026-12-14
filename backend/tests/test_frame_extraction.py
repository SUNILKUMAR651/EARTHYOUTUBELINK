import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from app.config import Settings
from app.schemas.frame_schema import CandidateEventTypeEnum, FrameExtractionRequest
from app.services.ffmpeg_service import FFmpegService
from app.services.frame_extraction_service import FrameExtractionService
from app.services.video_service import VideoService


def _draw_board(lines: list[tuple[str, tuple[int, int]]], blur: bool = False, obstruct: bool = False) -> np.ndarray:
    img = np.full((720, 1280, 3), 245, dtype=np.uint8)
    for text, org in lines:
        cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, 1.5, (15, 15, 15), 4, cv2.LINE_AA)
    if blur:
        img = cv2.GaussianBlur(img, (31, 31), 9.0)
    if obstruct:
        cv2.rectangle(img, (450, 180), (820, 680), (45, 55, 85), -1)
    return img


def _build_controlled_lecture_video(video_path: Path) -> None:
    """
    Create a 12-second (10 fps = 120 frames, no audio) synthetic whiteboard lecture video with known visual states:
    - 0.0-1.0s: Empty board
    - 1.0-2.5s: Equation 1: 2x + 4 = 10
    - 2.5-4.0s: Intermediate step: 2x = 10 - 4
    - 4.0-5.0s: Small localized symbol/step: 2x = 6
    - 5.0-6.5s: Final answer + repeated identical frames: x = 3
    - 6.5-7.2s: Blurry frame during transition (with unique note "check: 2(3)+4=10")
    - 7.2-8.2s: Temporary foreground obstruction
    - 8.2-9.5s: Pre-erasure return + Board erasure (empty board)
    - 9.5-12.0s: New equation: E = mc^2
    """
    fps = 10.0
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(video_path), fourcc, fps, (1280, 720))
    assert writer.isOpened()

    def write_segment(frame: np.ndarray, seconds: float) -> None:
        for _ in range(int(round(seconds * fps))):
            writer.write(frame)

    eq1 = [("2x + 4 = 10", (120, 160))]
    eq2 = eq1 + [("2x = 10 - 4", (120, 250))]
    eq3 = eq2 + [("2x = 6", (120, 340))]
    eq4 = eq3 + [("x = 3", (120, 430))]
    eq_blur = eq4 + [("check: 2(3)+4=10", (120, 520))]
    eq_new = [("E = mc^2", (140, 240))]

    write_segment(_draw_board([]), 1.0)
    write_segment(_draw_board(eq1), 1.5)
    write_segment(_draw_board(eq2), 1.5)
    write_segment(_draw_board(eq3), 1.0)
    write_segment(_draw_board(eq4), 1.5)
    write_segment(_draw_board(eq_blur, blur=True), 0.7)
    write_segment(_draw_board(eq4, obstruct=True), 1.0)
    write_segment(_draw_board(eq4), 0.5)
    write_segment(_draw_board([]), 0.8)  # Erasure
    write_segment(_draw_board(eq_new), 2.5)

    writer.release()


def test_controlled_synthetic_educational_video_extraction(tmp_path: Path) -> None:
    env_settings = Settings()
    upload_dir = tmp_path / "uploads"
    output_dir = tmp_path / "outputs"
    frames_dir = tmp_path / "frames"
    upload_dir.mkdir()
    output_dir.mkdir()
    frames_dir.mkdir()

    settings = Settings(
        upload_dir=str(upload_dir),
        output_dir=str(output_dir),
        prepared_dir=str(output_dir / "prepared"),
        frame_storage_path=str(frames_dir),
        ffmpeg_path=env_settings.ffmpeg_path,
        ffprobe_path=env_settings.ffprobe_path,
    )

    video_id = str(uuid4())
    video_file = upload_dir / f"{video_id}.mp4"
    _build_controlled_lecture_video(video_file)

    probe = FFmpegService(settings).extract_and_validate_metadata(video_file)
    meta_record = {
        "video_id": video_id,
        "original_filename": "synthetic_lecture.mp4",
        "stored_filename": f"{video_id}.mp4",
        "content_type": "video/mp4",
        "file_size_bytes": video_file.stat().st_size,
        "output_mode": "hybrid",
        "quality": "balanced",
        "status": "preparation_completed",
        "processing_status": "preparation_completed",
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": probe.duration_seconds,
        "width": probe.width,
        "height": probe.height,
        "resolution": probe.resolution,
        "frame_rate": probe.frame_rate,
        "frame_rate_raw": probe.frame_rate_raw,
        "video_codec": probe.video_codec,
        "audio_codec": probe.audio_codec,
        "pixel_format": probe.pixel_format,
        "file_format": probe.file_format,
        "prepared_available": False,
    }
    (upload_dir / f"{video_id}.meta.json").write_text(json.dumps(meta_record), encoding="utf-8")

    video_meta = VideoService(settings).get_metadata(video_id)
    assert video_meta.audio_codec is None  # Video without audio supported

    extraction_svc = FrameExtractionService(settings)
    run_id = str(uuid4())
    summary, frames = extraction_svc.run_extraction(
        video_id=video_id,
        metadata=video_meta,
        request=FrameExtractionRequest(
            mode="balanced",
            preserve_intermediate_steps=True,
            conservative_duplicate_filtering=True,
            preserve_pre_erasure_frames=True,
            output_format="png",
        ),
        run_id=run_id,
    )

    # Verify chronological ordering, resolution preservation, duplicates skipped, and erasure/blur handling
    assert summary.analyzed_frame_count > len(frames)
    assert summary.redundant_frame_count > 0
    assert len(frames) >= 6  # Empty, eq1, eq2, eq3, eq4, blur/obstruction, erasure, eq_new
    assert all(f.width == 1280 and f.height == 720 for f in frames)
    assert all(
        frames[i].timestamp_seconds <= frames[i + 1].timestamp_seconds
        for i in range(len(frames) - 1)
    )
    assert any(f.is_low_quality for f in frames)  # Blurry unique frame retained & flagged
    assert any(
        f.candidate_event_type
        in {
            CandidateEventTypeEnum.POSSIBLE_ERASURE,
            CandidateEventTypeEnum.PRE_TRANSITION,
            CandidateEventTypeEnum.SCENE_TRANSITION,
        }
        for f in frames
    )
    # Verify manifest and image files actually persisted on disk
    manifest_file = frames_dir / video_id / run_id / "manifest.json"
    assert manifest_file.exists()
    for f in frames:
        assert (frames_dir / video_id / run_id / "originals" / f"{f.frame_id}.png").is_file()
        assert (frames_dir / video_id / run_id / "thumbnails" / f"{f.frame_id}.jpg").is_file()
