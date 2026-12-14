import time
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app


def _make_sample_mp4(path: Path, seconds: float = 3.0) -> None:
    fps = 10.0
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (640, 360))
    assert writer.isOpened()
    for i in range(int(fps * seconds)):
        img = np.full((360, 640, 3), 245, dtype=np.uint8)
        if i >= 8:
            cv2.putText(img, "a^2 + b^2 = c^2", (60, 150), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (15, 15, 15), 3)
        if i >= 18:
            cv2.putText(img, "c = sqrt(a^2 + b^2)", (60, 230), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (15, 15, 15), 3)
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
        frame_auto_extract_on_upload=True,
        **overrides,
    )
    s.upload_path.mkdir(parents=True, exist_ok=True)
    s.output_path.mkdir(parents=True) if not s.output_path.exists() else None
    s.prepared_path.mkdir(parents=True, exist_ok=True)
    s.frames_path.mkdir(parents=True, exist_ok=True)
    return s


def test_youtube_url_variants_and_invalid_urls(tmp_path: Path) -> None:
    s = _test_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: s
    client = TestClient(app)
    try:
        # Invalid URLs
        for bad_url in ["", "not-a-url", "ftp://youtube.com/watch?v=e40N_MdZR4I", "https://example.com/watch?v=e40N_MdZR4I", "https://www.youtube.com/watch?v=short"]:
            res = client.post("/api/v1/youtube/metadata", json={"youtube_url": bad_url})
            assert res.status_code in {400, 422}

        # Mocked HTTP JSON for URL variant checks without network flakiness
        sample_oembed = {
            "title": "Linear Algebra Vectors",
            "author_name": "Edu Channel",
            "thumbnail_url": "https://i.ytimg.com/vi/e40N_MdZR4I/hqdefault.jpg",
        }
        with patch("app.services.youtube_service.YouTubeService._http_get_json", return_value=sample_oembed):
            for valid_url in [
                "https://www.youtube.com/watch?v=e40N_MdZR4I",
                "https://youtu.be/e40N_MdZR4I?si=test",
                "https://www.youtube.com/shorts/e40N_MdZR4I",
                "https://www.youtube.com/live/e40N_MdZR4I?feature=share",
                "https://www.youtube-nocookie.com/embed/e40N_MdZR4I",
            ]:
                r = client.post("/api/v1/youtube/metadata", json={"youtube_url": valid_url})
                assert r.status_code == 200, valid_url
                body = r.json()
                assert body["video_id"] == "e40N_MdZR4I"
                assert body["metadata_source"] == "youtube_oembed"
                assert body["duration_seconds"] is None
                assert body["ingestion_supported"] is False
    finally:
        app.dependency_overrides.clear()


def test_youtube_metadata_with_api_key_and_restricted_handling(tmp_path: Path) -> None:
    s_key = _test_settings(tmp_path, youtube_api_key="demo-api-key")
    app.dependency_overrides[get_settings] = lambda: s_key
    client = TestClient(app)
    try:
        api_payload = {
            "items": [
                {
                    "snippet": {
                        "title": "Calculus Lecture 1",
                        "channelTitle": "Math Dept",
                        "publishedAt": "2026-01-01T00:00:00Z",
                        "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/fNk_zzaMoSs/hqdefault.jpg"}},
                    },
                    "contentDetails": {"duration": "PT5M49S"},
                    "status": {"privacyStatus": "public", "embeddable": True},
                }
            ]
        }
        with patch("app.services.youtube_service.YouTubeService._http_get_json", return_value=api_payload):
            r = client.post("/api/v1/youtube/metadata", json={"youtube_url": "https://www.youtube.com/watch?v=fNk_zzaMoSs"})
            assert r.status_code == 200
            data = r.json()
            assert data["metadata_source"] == "youtube_data_api_v3"
            assert data["duration_seconds"] == 349.0
            assert data["availability_status"] == "available"

        # Private/unavailable video handling
        private_payload = {
            "items": [
                {
                    "snippet": {"title": "Private"},
                    "contentDetails": {},
                    "status": {"privacyStatus": "private", "embeddable": False},
                }
            ]
        }
        with patch("app.services.youtube_service.YouTubeService._http_get_json", return_value=private_payload):
            r_priv = client.post("/api/v1/youtube/metadata", json={"youtube_url": "https://www.youtube.com/watch?v=fNk_zzaMoSs", "force_refresh": True})
            assert r_priv.status_code == 403

        with patch("app.services.youtube_service.YouTubeService._http_get_json", return_value={"items": []}):
            r_none = client.post("/api/v1/youtube/metadata", json={"youtube_url": "https://www.youtube.com/watch?v=fNk_zzaMoSs", "force_refresh": True})
            assert r_none.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_youtube_capabilities_unavailable_ingest_and_authorized_association(tmp_path: Path) -> None:
    s = _test_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: s
    client = TestClient(app)
    try:
        caps = client.get("/api/v1/youtube/ingestion/capabilities")
        assert caps.status_code == 200
        caps_json = caps.json()
        assert caps_json["direct_stream_ingestion_supported"] is False
        assert caps_json["authorized_library_configured"] is False
        assert "associate_local_video" in caps_json["supported_methods"]

        yt_proj_id = "yt-phase41-test-1"
        proj_payload = {
            "id": yt_proj_id,
            "title": "Math YouTube Unit",
            "subject": "Mathematics",
            "sourceType": "youtube",
            "youtubeUrl": "https://www.youtube.com/watch?v=e40N_MdZR4I",
            "youtubeVideoId": "e40N_MdZR4I",
            "outputMode": "board-exact",
            "quality": "balanced",
            "preserveIntermediateSteps": True,
            "flagLowConfidence": True,
            "createdAt": "2026-12-12T06:00:00Z",
            "status": "metadata_retrieved",
            "youtubeMetadata": {
                "video_id": "e40N_MdZR4I",
                "original_url": "https://www.youtube.com/watch?v=e40N_MdZR4I",
                "canonical_url": "https://www.youtube.com/watch?v=e40N_MdZR4I",
                "title": "Original YT Title",
                "channel_name": "Original Channel",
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
            },
        }
        assert client.post("/api/v1/projects", json=proj_payload).status_code == 200

        # Direct ingest cleanly refused (422) without fake success
        ingest_fail = client.post(f"/api/v1/youtube/projects/{yt_proj_id}/ingest")
        assert ingest_fail.status_code == 422

        # Associate authorized local MP4 -> auto Phase 3 -> auto Phase 4 -> preserves YT metadata & no duplicate projects
        sample_mp4 = tmp_path / "authorized_lecture.mp4"
        _make_sample_mp4(sample_mp4, seconds=3.0)
        with sample_mp4.open("rb") as f:
            assoc = client.post(
                f"/api/v1/youtube/projects/{yt_proj_id}/associate-video",
                files={"file": ("authorized_lecture.mp4", f, "video/mp4")},
                data={"output_mode": "board-exact", "quality": "balanced", "auto_extract_frames": "true"},
            )
        assert assoc.status_code == 200, assoc.text
        assoc_json = assoc.json()
        assert assoc_json["ingestion_method"] == "associate_local_video"
        vid = assoc_json["upload"]["video_id"]

        for _ in range(60):
            st = client.get(f"/api/v1/youtube/projects/{yt_proj_id}/status").json()
            if st.get("frame_extraction_status") and st["frame_extraction_status"]["status"] == "extraction_completed":
                break
            time.sleep(0.15)
        st = client.get(f"/api/v1/youtube/projects/{yt_proj_id}/status").json()
        assert st["phase3_status"] == "preparation_completed"
        assert st["frame_extraction_status"]["status"] == "extraction_completed"
        assert st["frame_extraction_status"]["selected_frame_count"] > 0
        assert st["youtube_metadata"]["title"] == "Original YT Title"

        # Verify no duplicate project created
        all_projs = client.get("/api/v1/projects").json()
        assert len(all_projs) == 1
        assert all_projs[0]["id"] == yt_proj_id
        assert all_projs[0]["backendVideoId"] == vid
        assert all_projs[0]["youtubeMetadata"]["channel_name"] == "Original Channel"

        # Verify duplicate direct ingest refused with 409 once video associated
        dup_ingest = client.post(f"/api/v1/youtube/projects/{yt_proj_id}/ingest")
        assert dup_ingest.status_code == 409

        # Authorized library test on a second project when AUTHORIZED_MEDIA_DIR is configured
        auth_dir = tmp_path / "authorized_media"
        auth_dir.mkdir()
        lib_mp4 = auth_dir / "fNk_zzaMoSs.mp4"
        _make_sample_mp4(lib_mp4, seconds=2.0)
        s_lib = _test_settings(tmp_path, authorized_media_dir=str(auth_dir))
        app.dependency_overrides[get_settings] = lambda: s_lib

        yt_proj_2 = "yt-phase41-lib-2"
        proj2 = dict(proj_payload)
        proj2["id"] = yt_proj_2
        proj2["youtubeVideoId"] = "fNk_zzaMoSs"
        proj2["youtubeMetadata"] = dict(proj_payload["youtubeMetadata"], video_id="fNk_zzaMoSs")
        assert client.post("/api/v1/projects", json=proj2).status_code == 200

        lib_res = client.post(f"/api/v1/youtube/projects/{yt_proj_2}/ingest")
        assert lib_res.status_code == 200
        assert lib_res.json()["ingestion_method"] == "authorized_local_library"
    finally:
        app.dependency_overrides.clear()
