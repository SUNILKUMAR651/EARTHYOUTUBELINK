import functools
import http.server
import socketserver
import threading
import time
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app


def _make_board_lecture_mp4(path: Path, seconds: float = 2.5) -> None:
    """Create a synthetic educational lecture video with two distinct crisp whiteboard states."""
    fps = 10.0
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (960, 540))
    assert writer.isOpened()
    total = int(fps * seconds)
    for i in range(total):
        img = np.full((540, 960, 3), 248, dtype=np.uint8)
        cv2.putText(img, "Lecture Unit 1: Algebra", (60, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (20, 20, 20), 3)
        cv2.putText(img, "Step 1: 2x + 4 = 10", (60, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 3)
        if i >= total // 2:
            cv2.putText(img, "Step 2: x = 3", (60, 320), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 3)
        writer.write(img)
    writer.release()


def _test_settings(tmp_path: Path, **overrides) -> Settings:
    base = Settings()
    s = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        ffmpeg_path=base.ffmpeg_path,
        ffprobe_path=base.ffprobe_path,
        tesseract_path=base.tesseract_path,
        frame_auto_extract_on_upload=True,
        **overrides,
    )
    for p in (s.upload_path, s.output_path, s.prepared_path, s.frames_path, s.ocr_path):
        p.mkdir(parents=True, exist_ok=True)
    return s


def test_youtube_metadata_cache_retry_and_stale_fallback(tmp_path: Path) -> None:
    s = _test_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: s
    client = TestClient(app)
    try:
        oembed_payload = {
            "title": "Deep Learning Unit 1",
            "author_name": "Brevi Learning",
            "thumbnail_url": "https://i.ytimg.com/vi/e40N_MdZR4I/hqdefault.jpg",
        }
        with patch("app.services.youtube_service.YouTubeService._http_get_json", return_value=oembed_payload) as mock_get:
            r1 = client.post("/api/v1/youtube/metadata", json={"youtube_url": "https://youtu.be/e40N_MdZR4I"})
            assert r1.status_code == 200
            assert r1.json()["cached"] is False
            assert mock_get.call_count == 1

            # Second call should serve local TTL cache without upstream HTTP call
            r2 = client.post("/api/v1/youtube/metadata", json={"youtube_url": "https://www.youtube.com/watch?v=e40N_MdZR4I"})
            assert r2.status_code == 200
            assert r2.json()["cached"] is True
            assert mock_get.call_count == 1

        # Transient upstream failure on force_refresh must fall back safely to preserved cached metadata
        with patch("app.services.youtube_service.YouTubeService._http_get_json", side_effect=TimeoutError("timed out")):
            r3 = client.post("/api/v1/youtube/metadata", json={"youtube_url": "https://youtu.be/e40N_MdZR4I", "force_refresh": True})
            assert r3.status_code == 200
            assert r3.json()["title"] == "Deep Learning Unit 1"
            assert r3.json()["cached"] is True

        # Health probe remains lightweight & reports availability cleanly
        health = client.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json()["ffmpeg_available"] is True
        assert health.json()["ocr_available"] is True
    finally:
        app.dependency_overrides.clear()


def test_phase4_2_unified_youtube_pipeline_direct_media_association_and_dedup(tmp_path: Path) -> None:
    s = _test_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: s
    client = TestClient(app)
    try:
        yt_proj_id = "yt-phase42-unified-1"
        base_meta = {
            "video_id": "e40N_MdZR4I",
            "original_url": "https://youtu.be/e40N_MdZR4I",
            "canonical_url": "https://www.youtube.com/watch?v=e40N_MdZR4I",
            "title": "#1 Deep Learning (UNIT-1) OneShot",
            "channel_name": "Brevi Learning",
            "thumbnail_url": "https://i.ytimg.com/vi/e40N_MdZR4I/hqdefault.jpg",
            "duration_seconds": None,
            "duration_iso": None,
            "published_at": None,
            "source_type": "youtube",
            "availability_status": "available",
            "metadata_source": "youtube_oembed",
            "processing_status": "metadata_retrieved",
            "ingestion_supported": False,
            "message": "Metadata retrieved",
        }
        proj = {
            "id": yt_proj_id,
            "title": "unit 1",
            "subject": "deep learning",
            "sourceType": "youtube",
            "youtubeUrl": "https://youtu.be/e40N_MdZR4I",
            "youtubeVideoId": "e40N_MdZR4I",
            "outputMode": "board-exact",
            "quality": "balanced",
            "preserveIntermediateSteps": True,
            "flagLowConfidence": True,
            "createdAt": "2026-12-12T10:00:00Z",
            "status": "metadata_retrieved",
            "youtubeMetadata": base_meta,
        }
        assert client.post("/api/v1/projects", json=proj).status_code == 200

        # Duplicate unassociated YouTube card with same (youtubeVideoId, title) is deduplicated cleanly
        dup_proj = dict(proj, id="yt-phase42-dup-click")
        assert client.post("/api/v1/projects", json=dup_proj).status_code == 200
        listed = client.get("/api/v1/projects").json()
        assert len(listed) == 1

        # Pre-association /process returns 422 Authorized Media Required cleanly (no fake OCR)
        pre_proc = client.post(f"/api/v1/youtube/projects/{yt_proj_id}/process", json={})
        assert pre_proc.status_code == 422

        # Blocking YouTube watch URL in ingest-media-url (never scrapes or bypasses YouTube DRM)
        blocked_res = client.post(
            f"/api/v1/youtube/projects/{yt_proj_id}/ingest-media-url",
            json={"media_url": "https://www.youtube.com/watch?v=e40N_MdZR4I"},
        )
        assert blocked_res.status_code == 422

        # Serve an authorized local MP4 via local HTTP server and ingest via ingest-media-url with auto_run_ocr=True
        media_dir = tmp_path / "media_host"
        media_dir.mkdir()
        mp4_path = media_dir / "authorized_unit1.mp4"
        _make_board_lecture_mp4(mp4_path, seconds=2.5)

        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(media_dir))
        with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                ingest = client.post(
                    f"/api/v1/youtube/projects/{yt_proj_id}/ingest-media-url",
                    json={
                        "media_url": f"http://127.0.0.1:{port}/authorized_unit1.mp4",
                        "auto_extract_frames": True,
                        "auto_run_ocr": True,
                    },
                )
            finally:
                httpd.shutdown()

        assert ingest.status_code == 200, ingest.text
        ingest_json = ingest.json()
        assert ingest_json["ingestion_method"] == "authorized_direct_media_url"
        vid = ingest_json["upload"]["video_id"]

        # Wait for Phase 3 -> Phase 4 -> Phase 5/5.1 OCR completion on the unified pipeline
        final_st = None
        for _ in range(120):
            r_st = client.get(f"/api/v1/youtube/projects/{yt_proj_id}/status")
            assert r_st.status_code == 200
            final_st = r_st.json()
            ocr_st = final_st.get("ocr_status") or {}
            if ocr_st.get("status") in {"ocr_completed", "review_required", "failed"}:
                break
            time.sleep(0.25)

        assert final_st is not None
        assert final_st["phase3_status"] == "preparation_completed"
        assert final_st["frame_extraction_status"]["status"] == "extraction_completed"
        assert final_st["ocr_status"]["status"] in {"ocr_completed", "review_required"}
        assert final_st["ocr_status"]["processed_frames"] >= 1
        assert final_st["pipeline_stage_label"] in {"OCR Completed", "Review Required"}
        assert final_st["pdf_ready"] is False
        assert final_st["youtube_metadata"]["title"] == "#1 Deep Learning (UNIT-1) OneShot"

        # Verify actual OCR results extracted board text & manual corrections persist cleanly
        ocr_list = client.get(f"/api/v1/video/{vid}/ocr/results").json()
        assert ocr_list["total"] >= 1
        combined_text = "\n".join(item.get("validated_text") or item.get("raw_text") or "" for item in ocr_list["results"])
        assert "2x + 4 = 10" in combined_text or "Algebra" in combined_text

        first_fid = ocr_list["results"][0]["frame_id"]
        corr = client.put(
            f"/api/v1/video/{vid}/ocr/results/{first_fid}/correction",
            json={"corrected_text": "Verified YT Correction", "note": "Phase 4.2 check"},
        )
        assert corr.status_code == 200

        # Idempotent /process after completion does not lose manual correction or crash
        proc_again = client.post(
            f"/api/v1/youtube/projects/{yt_proj_id}/process",
            json={"run_frame_extraction": True, "run_ocr": True, "force_reprocess": False},
        )
        assert proc_again.status_code == 200
        frame_after = client.get(f"/api/v1/video/{vid}/ocr/results/{first_fid}").json()
        assert frame_after["has_manual_correction"] is True
        assert frame_after["corrected_text"] == "Verified YT Correction"

        # Notes endpoint remains awaiting Phase 6+ (pdf_ready: False)
        notes = client.get(f"/api/v1/notes/{vid}").json()
        assert notes["pdf_ready"] is False

        # Detach video cleanly -> clears stale file/frame/ocr refs & restores Authorized Media Required
        detached = client.delete(f"/api/v1/youtube/projects/{yt_proj_id}/video")
        assert detached.status_code == 200
        d_json = detached.json()
        assert d_json["backend_video_id"] is None
        assert d_json["pipeline_stage_label"] == "Authorized Media Required"
        assert d_json["youtube_metadata"]["title"] == "#1 Deep Learning (UNIT-1) OneShot"

        # Simulate stale browser localStorage trying to re-post the deleted video_id -> sanitized automatically
        stale_repost = dict(proj, backendVideoId=vid, frameCount=99, fileInfo={"name": "mov_bbb.mp4", "sizeBytes": 100, "mimeType": "video/mp4", "extension": ".mp4", "lastModified": 1})
        res_repost = client.post("/api/v1/projects", json=stale_repost)
        assert res_repost.status_code == 200
        assert res_repost.json()["backendVideoId"] is None
        assert res_repost.json()["frameCount"] is None
        assert res_repost.json()["fileInfo"] is None
    finally:
        app.dependency_overrides.clear()
