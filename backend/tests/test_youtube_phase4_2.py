import functools
import http.server
import socketserver
import subprocess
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


def test_youtube_ytdlp_ingest_to_pdf_pipeline(tmp_path: Path) -> None:
    """Verify /ingest-youtube downloads via yt-dlp runner, runs Phase 3->4->5->6, and produces downloadable PDF."""
    fake_ytdlp = tmp_path / "yt-dlp.exe"
    fake_ytdlp.write_text("stub", encoding="utf-8")

    # Disabled yt-dlp returns 503 cleanly
    s_disabled = _test_settings(tmp_path, enable_ytdlp_ingestion=False, ytdlp_path=str(fake_ytdlp))
    app.dependency_overrides[get_settings] = lambda: s_disabled
    client = TestClient(app)
    try:
        yt_proj_id = "yt-phase42-ytdlp-1"
        proj = {
            "id": yt_proj_id,
            "title": "Algebra YouTube Lecture",
            "subject": "Math",
            "sourceType": "youtube",
            "youtubeUrl": "https://www.youtube.com/watch?v=e40N_MdZR4I",
            "youtubeVideoId": "e40N_MdZR4I",
            "outputMode": "board-exact",
            "quality": "fast-preview",
            "preserveIntermediateSteps": True,
            "flagLowConfidence": True,
            "createdAt": "2026-12-16T10:00:00Z",
            "status": "metadata_retrieved",
        }
        assert client.post("/api/v1/projects", json=proj).status_code == 200
        r_disabled = client.post(f"/api/v1/youtube/projects/{yt_proj_id}/ingest-youtube", json={})
        assert r_disabled.status_code == 503
    finally:
        app.dependency_overrides.clear()

    # Enabled yt-dlp downloads lecture, extracts frames, runs OCR, and builds a PDF
    s = _test_settings(tmp_path, enable_ytdlp_ingestion=True, ytdlp_path=str(fake_ytdlp))
    app.dependency_overrides[get_settings] = lambda: s
    client = TestClient(app)
    try:
        caps = client.get("/api/v1/youtube/ingestion/capabilities").json()
        assert caps["ytdlp_ingestion_supported"] is True

        class _FakeProc:
            def __init__(self, out_mp4: Path) -> None:
                _make_board_lecture_mp4(out_mp4, seconds=2.5)
                self.stdout = iter(["[download]  50.0% of 1.20MiB at 8.00MiB/s\n", "[download] 100.0% of 1.20MiB at 10.00MiB/s\n"])

            def wait(self, timeout: int | None = None) -> int:
                return 0

        real_popen = subprocess.Popen

        def _fake_popen(cmd, *args, **kwargs):
            if cmd and str(cmd[0]) == str(fake_ytdlp):
                out_idx = cmd.index("-o") + 1
                out_mp4 = Path(cmd[out_idx].replace(".%(ext)s", ".mp4"))
                return _FakeProc(out_mp4)
            return real_popen(cmd, *args, **kwargs)

        with patch("subprocess.Popen", side_effect=_fake_popen):
            start_res = client.post(
                f"/api/v1/youtube/projects/{yt_proj_id}/ingest-youtube",
                json={"auto_extract_frames": True, "auto_run_ocr": True, "auto_generate_pdf": True},
            )
            assert start_res.status_code == 202, start_res.text

            final_st = None
            for _ in range(160):
                st_res = client.get(f"/api/v1/youtube/projects/{yt_proj_id}/status")
                assert st_res.status_code == 200
                final_st = st_res.json()
                assert final_st.get("youtube_download_status") != "failed", final_st.get("youtube_download_error")
                if final_st.get("pdf_ready") and (final_st.get("pdf_status") or {}).get("latest_pdf"):
                    break
                time.sleep(0.25)

        assert final_st is not None
        assert final_st["pdf_ready"] is True
        vid = final_st["backend_video_id"]
        assert vid
        pdf_job_id = final_st["pdf_status"]["latest_pdf"]["pdf_job_id"]
        dl_pdf = client.get(f"/api/v1/notes/{vid}/pdf/download", params={"pdf_id": pdf_job_id})
        assert dl_pdf.status_code == 200
        assert dl_pdf.headers.get("content-type", "").startswith("application/pdf")
        assert dl_pdf.content[:4] == b"%PDF"
    finally:
        app.dependency_overrides.clear()


def test_youtube_ytdlp_403_retries_with_fallback_client_to_pdf(tmp_path: Path) -> None:
    """Verify HTTP 403 on primary yt-dlp attempt automatically retries with fallback profile and succeeds."""
    fake_ytdlp = tmp_path / "yt-dlp.exe"
    fake_ytdlp.write_text("stub", encoding="utf-8")

    s = _test_settings(tmp_path, enable_ytdlp_ingestion=True, ytdlp_path=str(fake_ytdlp))
    app.dependency_overrides[get_settings] = lambda: s
    client = TestClient(app)
    try:
        yt_proj_id = "yt-phase42-ytdlp-403-retry"
        proj = {
            "id": yt_proj_id,
            "title": "Retry Fallback Lecture",
            "subject": "Math",
            "sourceType": "youtube",
            "youtubeUrl": "https://www.youtube.com/watch?v=e40N_MdZR4I",
            "youtubeVideoId": "e40N_MdZR4I",
            "outputMode": "board-exact",
            "quality": "fast-preview",
            "preserveIntermediateSteps": True,
            "flagLowConfidence": True,
            "createdAt": "2026-12-16T10:00:00Z",
            "status": "metadata_retrieved",
        }
        assert client.post("/api/v1/projects", json=proj).status_code == 200

        seen_cmds: list[list[str]] = []
        real_popen = subprocess.Popen

        class _Fail403Proc:
            def __init__(self) -> None:
                self.stdout = iter(["ERROR: unable to download video data: HTTP Error 403: Forbidden\n"])

            def wait(self, timeout: int | None = None) -> int:
                return 1

        class _OkProc:
            def __init__(self, out_mp4: Path) -> None:
                _make_board_lecture_mp4(out_mp4, seconds=2.5)
                self.stdout = iter(["[download] 100.0% of 1.00MiB at 10.00MiB/s\n"])

            def wait(self, timeout: int | None = None) -> int:
                return 0

        def _fake_popen(cmd, *args, **kwargs):
            if cmd and str(cmd[0]) == str(fake_ytdlp):
                seen_cmds.append(list(cmd))
                if len(seen_cmds) == 1:
                    return _Fail403Proc()
                out_idx = cmd.index("-o") + 1
                out_mp4 = Path(cmd[out_idx].replace(".%(ext)s", ".mp4"))
                return _OkProc(out_mp4)
            return real_popen(cmd, *args, **kwargs)

        with patch("subprocess.Popen", side_effect=_fake_popen):
            start_res = client.post(
                f"/api/v1/youtube/projects/{yt_proj_id}/ingest-youtube",
                json={"auto_extract_frames": True, "auto_run_ocr": True, "auto_generate_pdf": True},
            )
            assert start_res.status_code == 202, start_res.text

            final_st = None
            for _ in range(160):
                st_res = client.get(f"/api/v1/youtube/projects/{yt_proj_id}/status")
                assert st_res.status_code == 200
                final_st = st_res.json()
                assert final_st.get("youtube_download_status") != "failed", final_st.get("youtube_download_error")
                if final_st.get("pdf_ready") and (final_st.get("pdf_status") or {}).get("latest_pdf"):
                    break
                time.sleep(0.25)

        assert len(seen_cmds) == 2
        assert "--force-ipv4" in seen_cmds[0]
        assert "youtube:player_client=tv,web,android_vr" in seen_cmds[1]
        assert final_st is not None and final_st["pdf_ready"] is True
    finally:
        app.dependency_overrides.clear()


def test_concurrent_video_metadata_and_project_store_atomic_writes(tmp_path: Path) -> None:
    """Ensure concurrent status polling / project saves never corrupt .meta.json or projects_store.json."""
    from concurrent.futures import ThreadPoolExecutor
    from app.schemas.project_schema import ProjectDraftSchema
    from app.services.project_service import ProjectService
    from app.services.video_service import VideoService

    s = _test_settings(tmp_path)
    vsvc = VideoService(s)
    psvc = ProjectService(s)

    test_vid = "11111111-1111-4111-8111-111111111111"
    mp4_path = s.upload_path / f"{test_vid}.mp4"
    _make_board_lecture_mp4(mp4_path, seconds=1.2)
    initial_record = {
        "video_id": test_vid,
        "original_filename": "race_lecture.mp4",
        "stored_filename": f"{test_vid}.mp4",
        "content_type": "video/mp4",
        "file_size_bytes": mp4_path.stat().st_size,
        "output_mode": "board-exact",
        "quality": "fast-preview",
        "status": "validating",
        "processing_status": "validating",
        "uploaded_at": "2026-12-20T05:00:00+00:00",
        "prepared_available": False,
        "preparation_note": "FFprobe metadata extracted. Starting FFmpeg preparation check...",
    }
    vsvc._write_metadata_file(test_vid, initial_record)

    base_proj = ProjectDraftSchema(
        id="proj-race-001",
        title="Race Guard Lecture",
        subject="Math",
        sourceType="youtube",
        youtubeUrl="https://www.youtube.com/watch?v=xuVP_YHGgkQ",
        youtubeVideoId="xuVP_YHGgkQ",
        outputMode="board-exact",
        quality="balanced",
        preserveIntermediateSteps=True,
        flagLowConfidence=True,
        createdAt="2026-12-20T05:00:00Z",
        status="metadata_retrieved",
    )

    def writer_meta(i: int) -> None:
        rec = dict(initial_record)
        rec["preparation_note"] = f"Step {i} validating {'x' * ((i % 5) * 12)}"
        vsvc._write_metadata_file(test_vid, rec)

    def reader_list(_i: int) -> None:
        # list_videos must ignore still-'validating' items rather than overwriting them concurrently
        vsvc.list_videos()
        data = vsvc._read_metadata_file(test_vid)
        assert data["video_id"] == test_vid

    def project_rw(i: int) -> None:
        p = base_proj.model_copy(update={"backendMessage": f"poll-{i}-{'y' * ((i % 7) * 10)}"})
        psvc.upsert_project(p)
        psvc.list_projects()

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = []
        for idx in range(40):
            futs.append(pool.submit(writer_meta, idx))
            futs.append(pool.submit(reader_list, idx))
            futs.append(pool.submit(project_rw, idx))
        for f in futs:
            f.result()

    # Final JSON files remain strictly valid after concurrent hammering
    final_meta = vsvc._read_metadata_file(test_vid)
    assert final_meta["status"] == "validating"
    assert len(psvc.list_projects()) == 1


def test_youtube_ytdlp_cookies_proxy_and_ipv6_options(tmp_path: Path) -> None:
    """Ensure configured YouTube cookies file & proxy are forwarded safely via temp copy without mutating source."""
    fake_ytdlp = tmp_path / "yt-dlp.exe"
    fake_ytdlp.write_text("stub", encoding="utf-8")
    cookies_file = tmp_path / "youtube_cookies.txt"
    cookies_file.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2147483647\tPREF\tTZ=UTC\n", encoding="utf-8")

    s = _test_settings(
        tmp_path,
        enable_ytdlp_ingestion=True,
        ytdlp_path=str(fake_ytdlp),
        ytdlp_cookies_file=str(cookies_file),
        ytdlp_proxy="http://proxy.internal:8080",
        ytdlp_force_ipv4=False,
    )
    app.dependency_overrides[get_settings] = lambda: s
    client = TestClient(app)
    try:
        caps = client.get("/api/v1/youtube/ingestion/capabilities").json()
        assert caps["ytdlp_ingestion_supported"] is True
        assert caps["ytdlp_cookies_configured"] is True

        yt_proj_id = "yt-phase42-cookies-proxy"
        proj = {
            "id": yt_proj_id,
            "title": "Cookies & Proxy Lecture",
            "subject": "Physics",
            "sourceType": "youtube",
            "youtubeUrl": "https://www.youtube.com/watch?v=e40N_MdZR4I",
            "youtubeVideoId": "e40N_MdZR4I",
            "outputMode": "board-exact",
            "quality": "fast-preview",
            "preserveIntermediateSteps": True,
            "flagLowConfidence": True,
            "createdAt": "2026-12-21T10:00:00Z",
            "status": "metadata_retrieved",
        }
        assert client.post("/api/v1/projects", json=proj).status_code == 200

        seen_cmds: list[list[str]] = []
        seen_cookie_contents: list[str] = []
        real_popen = subprocess.Popen

        class _OkProc:
            def __init__(self, out_mp4: Path) -> None:
                _make_board_lecture_mp4(out_mp4, seconds=2.0)
                self.stdout = iter(["[download] 100.0% of 1.00MiB at 10.00MiB/s\n"])

            def wait(self, timeout: int | None = None) -> int:
                return 0

        def _fake_popen(cmd, *args, **kwargs):
            if cmd and str(cmd[0]) == str(fake_ytdlp):
                seen_cmds.append(list(cmd))
                c_idx = cmd.index("--cookies") + 1
                seen_cookie_contents.append(Path(cmd[c_idx]).read_text(encoding="utf-8"))
                out_idx = cmd.index("-o") + 1
                out_mp4 = Path(cmd[out_idx].replace(".%(ext)s", ".mp4"))
                return _OkProc(out_mp4)
            return real_popen(cmd, *args, **kwargs)

        with patch("subprocess.Popen", side_effect=_fake_popen):
            start_res = client.post(
                f"/api/v1/youtube/projects/{yt_proj_id}/ingest-youtube",
                json={"auto_extract_frames": False, "auto_run_ocr": False, "auto_generate_pdf": False},
            )
            assert start_res.status_code == 202, start_res.text

            for _ in range(120):
                st = client.get(f"/api/v1/youtube/projects/{yt_proj_id}/status").json()
                if st.get("youtube_download_status") in {"completed", "failed"}:
                    break
                time.sleep(0.2)

        assert len(seen_cmds) == 1
        cmd = seen_cmds[0]
        assert "--force-ipv4" not in cmd
        assert "--cookies" in cmd and "PREF\tTZ=UTC" in seen_cookie_contents[0]
        assert cmd[cmd.index("--proxy") + 1] == "http://proxy.internal:8080"
        # Source cookies file untouched and temp copy cleaned up
        assert cookies_file.is_file()
        assert list(s.upload_path.glob("*_cookies.txt")) == []
    finally:
        app.dependency_overrides.clear()


def test_youtube_placeholder_cookies_ignored_and_retry_preserves_valid_cookies(tmp_path: Path) -> None:
    """Ensure placeholder comment-only cookies are ignored and valid temp cookies survive fallback retries."""
    fake_ytdlp = tmp_path / "yt-dlp.exe"
    fake_ytdlp.write_text("stub", encoding="utf-8")

    # 1. Placeholder comment-only cookies file must NOT be passed to yt-dlp
    placeholder_file = tmp_path / "bad_cookies.txt"
    placeholder_file.write_text("# Netscape HTTP Cookie File yahan paste karo\n", encoding="utf-8")
    s_bad = _test_settings(tmp_path / "bad", enable_ytdlp_ingestion=True, ytdlp_path=str(fake_ytdlp), ytdlp_cookies_file=str(placeholder_file))
    assert s_bad.resolved_ytdlp_cookies_file is None
    assert s_bad.invalid_ytdlp_cookies_file == placeholder_file.resolve()

    # 2. Valid cookies file must still EXIST on disk during attempt #2 after attempt #1 fails with HTTP 403
    good_file = tmp_path / "good_cookies.txt"
    good_file.write_text("# Netscape HTTP Cookie File\n#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t2147483647\tLOGIN_INFO\tabc123\n", encoding="utf-8")
    s_good = _test_settings(tmp_path / "good", enable_ytdlp_ingestion=True, ytdlp_path=str(fake_ytdlp), ytdlp_cookies_file=str(good_file))
    assert s_good.resolved_ytdlp_cookies_file == good_file.resolve()

    app.dependency_overrides[get_settings] = lambda: s_good
    client = TestClient(app)
    try:
        proj_id = "yt-phase42-cookies-retry"
        proj = {
            "id": proj_id,
            "title": "Cookies Retry Lecture",
            "subject": "Math",
            "sourceType": "youtube",
            "youtubeUrl": "https://youtu.be/aOF9EL_5slI?si=OiCP7F-FzzDiE_fH",
            "youtubeVideoId": "aOF9EL_5slI",
            "outputMode": "board-exact",
            "quality": "fast-preview",
            "preserveIntermediateSteps": True,
            "flagLowConfidence": True,
            "createdAt": "2026-12-21T11:00:00Z",
            "status": "metadata_retrieved",
        }
        assert client.post("/api/v1/projects", json=proj).status_code == 200

        seen_cookie_exists: list[bool] = []
        real_popen = subprocess.Popen

        class _Fail403:
            def __init__(self) -> None:
                self.stdout = iter(["ERROR: HTTP Error 403: Forbidden\n"])

            def wait(self, timeout: int | None = None) -> int:
                return 1

        class _OkProc:
            def __init__(self, out_mp4: Path) -> None:
                _make_board_lecture_mp4(out_mp4, seconds=2.0)
                self.stdout = iter(["[download] 100.0% of 1.00MiB at 10.00MiB/s\n"])

            def wait(self, timeout: int | None = None) -> int:
                return 0

        def _fake_popen(cmd, *args, **kwargs):
            if cmd and str(cmd[0]) == str(fake_ytdlp):
                c_path = Path(cmd[cmd.index("--cookies") + 1])
                seen_cookie_exists.append(c_path.is_file())
                if len(seen_cookie_exists) == 1:
                    return _Fail403()
                out_mp4 = Path(cmd[cmd.index("-o") + 1].replace(".%(ext)s", ".mp4"))
                return _OkProc(out_mp4)
            return real_popen(cmd, *args, **kwargs)

        with patch("subprocess.Popen", side_effect=_fake_popen):
            r = client.post(
                f"/api/v1/youtube/projects/{proj_id}/ingest-youtube",
                json={"auto_extract_frames": False, "auto_run_ocr": False, "auto_generate_pdf": False},
            )
            assert r.status_code == 202, r.text
            for _ in range(120):
                st = client.get(f"/api/v1/youtube/projects/{proj_id}/status").json()
                if st.get("youtube_download_status") in {"completed", "failed"}:
                    break
                time.sleep(0.2)

        assert seen_cookie_exists == [True, True]
        assert list(s_good.upload_path.glob("*_cookies.txt")) == []
    finally:
        app.dependency_overrides.clear()


def test_ytdlp_403_diagnostics_and_drm_warning_not_terminal(tmp_path: Path) -> None:
    """Ensure PO Token / SABR / placeholder cookies surface clearly on HTTP 403 and DRM warnings do not abort retries."""
    from app.services.youtube_ingestion_service import YouTubeIngestionService

    bad_cookies = tmp_path / "youtube_cookies.txt"
    bad_cookies.write_text("# empty placeholder\n", encoding="utf-8")

    # 1. HTTP 403 with warning-only DRM + PO Token + invalid placeholder cookies file
    msg_bad = YouTubeIngestionService._format_ytdlp_error(
        [
            "WARNING: [youtube] ZjqinQk-UDY: Some tv client https formats have been skipped as they are DRM protected.",
            "WARNING: [youtube] ZjqinQk-UDY: android_vr client https formats require a GVS PO Token which was not provided.",
            "ERROR: unable to download video data: HTTP Error 403: Forbidden",
        ],
        cookies_configured=False,
        invalid_cookies_path=bad_cookies,
    )
    assert "DRM protection" not in msg_bad
    assert "missing GVS PO Token" in msg_bad
    assert "youtube_cookies.txt" in msg_bad
    assert "Associate Authorized Video" in msg_bad

    # 2. HTTP 403 with SABR + valid cookies configured
    msg_sabr = YouTubeIngestionService._format_ytdlp_error(
        [
            "WARNING: [youtube] ZjqinQk-UDY: YouTube may have enabled the SABR-only streaming experiment for the current session.",
            "ERROR: unable to download video data: HTTP Error 403: Forbidden",
        ],
        cookies_configured=True,
    )
    assert "SABR-only streaming restriction" in msg_sabr
    assert "even with server cookies" in msg_sabr

    # 3. Genuine ERROR-level DRM message still reports DRM clearly
    msg_drm = YouTubeIngestionService._format_ytdlp_error(
        ["ERROR: [youtube] abcdefghijk: This video is DRM protected."],
        cookies_configured=False,
    )
    assert msg_drm == "This video uses DRM protection and cannot be downloaded."

