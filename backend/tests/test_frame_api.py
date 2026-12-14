import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app
from app.schemas.frame_schema import ExtractionJobStatusEnum, ExtractionJobStatusResponse
from app.services.ffmpeg_service import FFmpegService
from app.services.frame_storage_service import FrameStorageService


def _create_test_mp4(path: Path, seconds: float = 3.0) -> None:
    fps = 10.0
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (640, 360))
    assert writer.isOpened()
    total = int(fps * seconds)
    for i in range(total):
        frame = np.full((360, 640, 3), 240, dtype=np.uint8)
        if i >= 10:
            cv2.putText(frame, "f(x) = x^2", (80, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (10, 10, 10), 3)
        if i >= 20:
            cv2.putText(frame, "f'(x) = 2x", (80, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (10, 10, 10), 3)
        writer.write(frame)
    writer.release()


def _seed_prepared_video(settings: Settings, video_id: str, seconds: float = 3.0) -> Path:
    video_path = settings.upload_path / f"{video_id}.mp4"
    _create_test_mp4(video_path, seconds=seconds)
    probe = FFmpegService(settings).extract_and_validate_metadata(video_path)
    meta = {
        "video_id": video_id,
        "original_filename": "api_test_lecture.mp4",
        "stored_filename": f"{video_id}.mp4",
        "content_type": "video/mp4",
        "file_size_bytes": video_path.stat().st_size,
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
    (settings.upload_path / f"{video_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return video_path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_frame_api_full_lifecycle_and_regression(tmp_path: Path) -> None:
    base_settings = Settings()
    test_settings = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ffmpeg_path=base_settings.ffmpeg_path,
        ffprobe_path=base_settings.ffprobe_path,
    )
    test_settings.upload_path.mkdir(parents=True, exist_ok=True)
    test_settings.output_path.mkdir(parents=True, exist_ok=True)
    test_settings.frames_path.mkdir(parents=True, exist_ok=True)

    app.dependency_overrides[get_settings] = lambda: test_settings
    try:
        client = TestClient(app)
        video_id = str(uuid4())
        video_path = _seed_prepared_video(test_settings, video_id, seconds=3.5)
        original_hash_before = _sha256(video_path)

        # Phase 3 regression checks
        h = client.get("/api/v1/health")
        assert h.status_code == 200
        assert h.json()["opencv_available"] is True
        assert client.get(f"/api/v1/notes/{video_id}").json()["pdf_ready"] is False

        # Invalid video ID
        assert client.get("/api/v1/video/not-a-uuid/frames/status").status_code == 400
        # Missing video ID
        assert client.get(f"/api/v1/video/{uuid4()}/frames/status").status_code == 404

        # Start extraction
        start_res = client.post(
            f"/api/v1/video/{video_id}/frames/extract",
            json={"mode": "balanced", "output_format": "png"},
        )
        assert start_res.status_code == 202
        run_id = start_res.json()["extraction_run_id"]

        # Wait for completion
        final_status = None
        for _ in range(40):
            st = client.get(f"/api/v1/video/{video_id}/frames/status")
            assert st.status_code == 200
            body = st.json()
            if body["status"] == "extraction_completed":
                final_status = body
                break
            time.sleep(0.15)
        assert final_status is not None
        assert final_status["progress_percent"] == 100
        assert final_status["selected_frame_count"] >= 3

        # Summary & Pagination
        summary_res = client.get(f"/api/v1/video/{video_id}/frames/summary")
        assert summary_res.status_code == 200
        assert summary_res.json()["extraction_run_id"] == run_id

        page1 = client.get(f"/api/v1/video/{video_id}/frames?page=1&page_size=2")
        assert page1.status_code == 200
        p1_json = page1.json()
        assert len(p1_json["frames"]) == 2
        assert p1_json["total_pages"] >= 2

        first_frame = p1_json["frames"][0]
        fid = first_frame["frame_id"]

        # Serve image, thumbnail, and detail
        assert client.get(f"/api/v1/video/{video_id}/frames/{fid}").status_code == 200
        img_res = client.get(f"/api/v1/video/{video_id}/frames/{fid}/image")
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"
        thumb_res = client.get(f"/api/v1/video/{video_id}/frames/{fid}/thumbnail")
        assert thumb_res.status_code == 200
        assert thumb_res.headers["content-type"] == "image/jpeg"

        # Review persistence
        put_rev = client.put(
            f"/api/v1/video/{video_id}/frames/review",
            json={
                "selected_frame_ids": [fid],
                "important_frame_ids": [fid],
                "needs_review_frame_ids": [],
            },
        )
        assert put_rev.status_code == 200
        assert put_rev.json()["important_frame_ids"] == [fid]

        # Original video file unchanged
        assert _sha256(video_path) == original_hash_before

        # Simulated backend restart interruption detection
        storage = FrameStorageService(test_settings)
        storage.save_status(
            ExtractionJobStatusResponse(
                video_id=video_id,
                extraction_run_id=str(uuid4()),
                status=ExtractionJobStatusEnum.EXTRACTING_FRAMES,
                phase="Phase 4 (Extracting)",
                progress_percent=42,
                current_activity="Simulated crash",
                can_cancel=True,
                can_retry=False,
            )
        )
        interrupted_res = client.get(f"/api/v1/video/{video_id}/frames/status")
        assert interrupted_res.status_code == 200
        assert interrupted_res.json()["status"] == "interrupted"
        assert interrupted_res.json()["can_retry"] is True

        # Retry after interruption
        retry_res = client.post(f"/api/v1/video/{video_id}/frames/retry")
        assert retry_res.status_code == 202
        for _ in range(40):
            st = client.get(f"/api/v1/video/{video_id}/frames/status").json()
            if st["status"] == "extraction_completed":
                break
            time.sleep(0.15)
        assert st["status"] == "extraction_completed"

        # Overview endpoint
        ov = client.get("/api/v1/video/frames/overview")
        assert ov.status_code == 200
        assert ov.json()["videos_with_extracted_frames"] >= 1

        # Duplicate job prevention (409) and cooperative cancellation
        import threading
        from app.services.frame_extraction_service import FrameExtractionService

        gate_started = threading.Event()
        original_run = FrameExtractionService.run_extraction

        def slow_run(self, *args, **kwargs):
            gate_started.set()
            cancel_ev = kwargs.get("cancel_event")
            for _ in range(100):
                if cancel_ev is not None and cancel_ev.is_set():
                    break
                time.sleep(0.05)
            return original_run(self, *args, **kwargs)

        FrameExtractionService.run_extraction = slow_run
        try:
            cancel_vid = str(uuid4())
            _seed_prepared_video(test_settings, cancel_vid, seconds=2.0)
            s_res = client.post(f"/api/v1/video/{cancel_vid}/frames/extract", json={"mode": "balanced"})
            assert s_res.status_code == 202
            assert gate_started.wait(timeout=5.0)

            dup_res = client.post(f"/api/v1/video/{cancel_vid}/frames/extract", json={"mode": "balanced"})
            assert dup_res.status_code == 409

            c_res = client.post(f"/api/v1/video/{cancel_vid}/frames/cancel")
            assert c_res.status_code == 200
            for _ in range(40):
                st_c = client.get(f"/api/v1/video/{cancel_vid}/frames/status").json()
                if st_c["status"] == "cancelled":
                    break
                time.sleep(0.05)
            assert st_c["status"] == "cancelled"
            assert st_c["can_retry"] is True
        finally:
            FrameExtractionService.run_extraction = original_run
    finally:
        app.dependency_overrides.clear()


def test_upload_triggers_automatic_frame_extraction_and_rejects_invalid_video(tmp_path: Path):
    base_settings = Settings()
    upload_dir = tmp_path / "uploads"
    output_dir = tmp_path / "outputs"
    prepared_dir = output_dir / "prepared"
    frames_dir = tmp_path / "frames"
    upload_dir.mkdir(parents=True)
    output_dir.mkdir(parents=True)
    prepared_dir.mkdir(parents=True)
    frames_dir.mkdir(parents=True)

    test_settings = Settings(
        upload_dir=str(upload_dir),
        output_dir=str(output_dir),
        prepared_dir=str(prepared_dir),
        frame_storage_path=str(frames_dir),
        ffmpeg_path=base_settings.ffmpeg_path,
        ffprobe_path=base_settings.ffprobe_path,
        frame_auto_extract_on_upload=True,
    )

    sample_mp4 = tmp_path / "auto_extract_lecture.mp4"
    _create_test_mp4(sample_mp4, seconds=2.5)

    app.dependency_overrides[get_settings] = lambda: test_settings
    client = TestClient(app)
    try:
        # Invalid upload must fail fast with 400 and create no frames
        bad_res = client.post(
            "/api/v1/video/upload",
            files={"file": ("not_a_video.txt", b"invalid video bytes", "text/plain")},
            data={"output_mode": "hybrid", "quality": "balanced", "auto_extract_frames": "true"},
        )
        assert bad_res.status_code == 400
        assert list(frames_dir.iterdir()) == []

        # Valid MP4 upload should complete Phase 3 and automatically complete Phase 4
        with sample_mp4.open("rb") as f:
            up_res = client.post(
                "/api/v1/video/upload",
                files={"file": ("auto_extract_lecture.mp4", f, "video/mp4")},
                data={
                    "output_mode": "hybrid",
                    "quality": "balanced",
                    "preserve_intermediate_steps": "true",
                    "auto_extract_frames": "true",
                },
            )
        assert up_res.status_code == 201, up_res.text
        up_data = up_res.json()
        video_id = up_data["video_id"]

        phase3 = None
        for _ in range(60):
            st_res = client.get(f"/api/v1/video/status/{video_id}")
            assert st_res.status_code == 200
            phase3 = st_res.json()
            if phase3["status"] == "preparation_completed":
                break
            assert phase3["status"] != "failed"
            time.sleep(0.15)
        assert phase3 is not None and phase3["status"] == "preparation_completed"

        phase4 = None
        for _ in range(80):
            f_res = client.get(f"/api/v1/video/{video_id}/frames/status")
            assert f_res.status_code == 200
            phase4 = f_res.json()
            if phase4["status"] == "extraction_completed":
                break
            assert phase4["status"] != "failed", phase4
            time.sleep(0.2)
        assert phase4 is not None and phase4["status"] == "extraction_completed"
        assert phase4["selected_frame_count"] > 0
        run_id = phase4["extraction_run_id"]
        assert run_id

        manifest_path = frames_dir / video_id / run_id / "manifest.json"
        assert manifest_path.exists()

        frames_res = client.get(f"/api/v1/video/{video_id}/frames?page=1&page_size=20")
        assert frames_res.status_code == 200
        frames_payload = frames_res.json()
        assert len(frames_payload["frames"]) > 0
        first_frame_id = frames_payload["frames"][0]["frame_id"]

        img_res = client.get(f"/api/v1/video/{video_id}/frames/{first_frame_id}/image")
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"
    finally:
        app.dependency_overrides.clear()


def test_gallery_filters_sorting_review_unmarking_and_reextract(tmp_path: Path):
    base = Settings()
    test_settings = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ffmpeg_path=base.ffmpeg_path,
        ffprobe_path=base.ffprobe_path,
        frame_periodic_checkpoint_seconds=1.5,
    )
    test_settings.upload_path.mkdir(parents=True, exist_ok=True)
    test_settings.output_path.mkdir(parents=True, exist_ok=True)
    test_settings.prepared_path.mkdir(parents=True, exist_ok=True)
    test_settings.frames_path.mkdir(parents=True, exist_ok=True)

    # Create controlled 6s lecture MP4 with: static eq1 (0-2s), blurry unique step (2-3s), erasure+eq2 (3-6s)
    video_id = str(uuid4())
    vid_path = test_settings.upload_path / f"{video_id}.mp4"
    fps = 10.0
    writer = cv2.VideoWriter(str(vid_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (1280, 720))
    assert writer.isOpened()
    for i in range(60):
        img = np.full((720, 1280, 3), 245, dtype=np.uint8)
        if i < 20:
            cv2.putText(img, "2x + 4 = 10", (120, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (15, 15, 15), 4)
        elif i < 30:
            cv2.putText(img, "2x = 6", (120, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (15, 15, 15), 4)
            img = cv2.GaussianBlur(img, (31, 31), 9.0)
        elif i < 42:
            pass  # Blank erased board
        else:
            cv2.putText(img, "x = 3", (120, 240), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (15, 15, 15), 4)
        writer.write(img)
    writer.release()

    probe = FFmpegService(test_settings).extract_and_validate_metadata(vid_path)
    meta = {
        "video_id": video_id,
        "original_filename": "controlled_filter_lecture.mp4",
        "stored_filename": f"{video_id}.mp4",
        "content_type": "video/mp4",
        "file_size_bytes": vid_path.stat().st_size,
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
    (test_settings.upload_path / f"{video_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")

    app.dependency_overrides[get_settings] = lambda: test_settings
    client = TestClient(app)
    try:
        r = client.post(f"/api/v1/video/{video_id}/frames/extract", json={"mode": "balanced", "output_format": "png"})
        assert r.status_code == 202
        first_run = r.json()["extraction_run_id"]
        st = None
        for _ in range(60):
            st = client.get(f"/api/v1/video/{video_id}/frames/status").json()
            if st["status"] == "extraction_completed":
                break
            time.sleep(0.1)
        assert st is not None and st["status"] == "extraction_completed"

        all_frames = client.get(f"/api/v1/video/{video_id}/frames?page=1&page_size=100").json()["frames"]
        assert len(all_frames) >= 4
        # Chronological ordering & timestamp accuracy against 6s video
        timestamps = [f["timestamp_seconds"] for f in all_frames]
        assert timestamps == sorted(timestamps)
        assert all(0.0 <= t <= 6.2 for t in timestamps)

        # All 7 filters return 200
        for flt in [
            "all",
            "visual_changes",
            "possible_erasures",
            "scene_transitions",
            "periodic_checkpoints",
            "low_quality",
            "selected",
        ]:
            f_res = client.get(f"/api/v1/video/{video_id}/frames?event_filter={flt}")
            assert f_res.status_code == 200

        # Low quality review flag auto-seeded and can be unmarked -> decrements overview
        low_frames = client.get(f"/api/v1/video/{video_id}/frames?event_filter=low_quality").json()["frames"]
        assert len(low_frames) >= 1
        ov1 = client.get("/api/v1/video/frames/overview").json()
        assert ov1["frames_requiring_review"] == len(low_frames)

        # Mark important + selected, AND unmark all needs_review
        target_ids = [all_frames[0]["frame_id"], all_frames[1]["frame_id"]]
        put_res = client.put(
            f"/api/v1/video/{video_id}/frames/review",
            json={
                "selected_frame_ids": target_ids,
                "important_frame_ids": [target_ids[0]],
                "needs_review_frame_ids": [],
            },
        )
        assert put_res.status_code == 200
        assert put_res.json()["selected_frame_ids"] == target_ids
        assert put_res.json()["needs_review_frame_ids"] == []
        ov2 = client.get("/api/v1/video/frames/overview").json()
        assert ov2["frames_requiring_review"] == 0

        # Unmark important & deselect
        put_clear = client.put(
            f"/api/v1/video/{video_id}/frames/review",
            json={"selected_frame_ids": [], "important_frame_ids": [], "needs_review_frame_ids": []},
        )
        assert put_clear.status_code == 200 and put_clear.json()["important_frame_ids"] == []

        # Sorting modes
        desc = client.get(f"/api/v1/video/{video_id}/frames?sort_by=timestamp_desc").json()["frames"]
        assert [f["timestamp_seconds"] for f in desc] == sorted([f["timestamp_seconds"] for f in desc], reverse=True)
        qual = client.get(f"/api/v1/video/{video_id}/frames?sort_by=quality_desc").json()["frames"]
        assert [f["sharpness_score"] for f in qual] == sorted([f["sharpness_score"] for f in qual], reverse=True)
        chg = client.get(f"/api/v1/video/{video_id}/frames?sort_by=change_desc").json()["frames"]
        assert [f["visual_change_score"] for f in chg] == sorted([f["visual_change_score"] for f in chg], reverse=True)

        # Re-Extract Frames in high_quality JPEG creates a new run_id cleanly
        re_res = client.post(
            f"/api/v1/video/{video_id}/frames/extract",
            json={"mode": "high_quality", "output_format": "jpg"},
        )
        assert re_res.status_code == 202
        second_run = re_res.json()["extraction_run_id"]
        assert second_run != first_run
        for _ in range(60):
            st2 = client.get(f"/api/v1/video/{video_id}/frames/status").json()
            if st2["status"] == "extraction_completed":
                break
            time.sleep(0.1)
        assert st2["status"] == "extraction_completed"
        assert st2["summary"]["output_format"] == "jpg"
    finally:
        app.dependency_overrides.clear()
