import hashlib
import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.db.database import session_scope
from app.db.migrations import initialize_database, mark_interrupted_jobs_on_startup
from app.db.models import (
    PasswordResetOtp,
    PasswordResetSession,
    PasswordResetToken,
    ProcessingJobRecord,
    UserSession,
)
from app.main import app
from app.services.auth_service import AuthService
from app.utils.security_utils import hash_keyed_value


def _phase9_settings(tmp_path: Path, **overrides) -> Settings:
    base = Settings()
    params = {
        "upload_dir": str(tmp_path / "uploads"),
        "output_dir": str(tmp_path / "outputs"),
        "prepared_dir": str(tmp_path / "outputs" / "prepared"),
        "frame_storage_path": str(tmp_path / "frames"),
        "ocr_storage_path": str(tmp_path / "ocr"),
        "notes_storage_path": str(tmp_path / "outputs" / "notes"),
        "ffmpeg_path": base.ffmpeg_path,
        "ffprobe_path": base.ffprobe_path,
        "tesseract_path": base.tesseract_path,
        "auth_required": True,
        "auth_secret_key": "phase9-test-secret-key-must-be-at-least-32-chars",
        "legacy_recovery_code": "BV-TEST-CLAIM-999",
        "allow_private_media_urls": False,
        "smtp_host": "",
        "smtp_from_email": "",
        "gemini_api_key": "",
        "openai_api_key": "",
    }
    params.update(overrides)
    s = Settings(**params)
    s.upload_path.mkdir(parents=True, exist_ok=True)
    s.output_path.mkdir(parents=True, exist_ok=True)
    s.prepared_path.mkdir(parents=True, exist_ok=True)
    s.frames_path.mkdir(parents=True, exist_ok=True)
    s.ocr_path.mkdir(parents=True, exist_ok=True)
    s.notes_path.mkdir(parents=True, exist_ok=True)
    return s


def _make_two_slide_lecture_mp4(dest: Path, ffmpeg_bin: str = "ffmpeg") -> Path:
    """Create a synthetic two-slide educational MP4 lecture with clear black text on light board."""
    tmp_dir = dest.parent / "_synth_frames"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    slide1 = np.full((540, 960, 3), 245, dtype=np.uint8)
    cv2.putText(slide1, "1. Quadratic Formula", (70, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (15, 20, 30), 3)
    cv2.putText(slide1, "x = (-b +/- sqrt(b^2 - 4ac)) / 2a", (70, 220), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (10, 40, 120), 2)
    cv2.putText(slide1, "(a) Real roots  (b) Equal roots", (70, 310), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 20, 20), 2)

    slide2 = np.full((540, 960, 3), 245, dtype=np.uint8)
    cv2.putText(slide2, "2. Newton Second Law", (70, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (15, 20, 30), 3)
    cv2.putText(slide2, "Force = Mass x Acceleration", (70, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (120, 20, 20), 2)
    cv2.putText(slide2, "Unit: Newton (N)", (70, 310), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)

    # 30 frames of slide1 + 30 frames of slide2 at 10 fps = 6s total
    for idx in range(60):
        img = slide1 if idx < 30 else slide2
        cv2.imwrite(str(tmp_dir / f"frame_{idx:04d}.png"), img)

    cmd = [
        ffmpeg_bin,
        "-y",
        "-framerate",
        "10",
        "-i",
        str(tmp_dir / "frame_%04d.png"),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(dest),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    return dest


def test_phase9_auth_lifecycle_rate_limit_and_expiration(tmp_path: Path) -> None:
    AuthService.reset_rate_limiter()
    s = _phase9_settings(tmp_path, auth_login_max_attempts=3, auth_login_window_seconds=60)
    app.dependency_overrides[get_settings] = lambda: s
    try:
        with TestClient(app) as client:
            # Protected routes require authentication
            assert client.get("/api/v1/projects").status_code == 401
            assert client.get("/api/v1/video/list").status_code == 401
            assert client.get("/api/v1/auth/me").status_code == 401

            # Health remains open and carries security headers
            health = client.get("/api/v1/health")
            assert health.status_code == 200
            assert health.headers.get("X-Content-Type-Options") == "nosniff"
            assert health.headers.get("X-Frame-Options") == "SAMEORIGIN"

            # Register user
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "Alice@Example.com", "password": "StrongPassword123!", "full_name": "Alice"},
            )
            assert reg.status_code == 201, reg.text
            token = reg.json()["access_token"]
            assert reg.json()["user"]["email"] == "alice@example.com"

            # Duplicate register rejected
            dup = client.post(
                "/api/v1/auth/register",
                json={"email": "alice@example.com", "password": "StrongPassword123!"},
            )
            assert dup.status_code == 409

            # Wrong credentials rate-limited after max_attempts
            for _ in range(3):
                bad = client.post(
                    "/api/v1/auth/login",
                    json={"email": "alice@example.com", "password": "WrongPassword!"},
                )
                assert bad.status_code == 401
            throttled = client.post(
                "/api/v1/auth/login",
                json={"email": "alice@example.com", "password": "WrongPassword!"},
            )
            assert throttled.status_code == 429
            assert "Retry-After" in throttled.headers

            AuthService.reset_rate_limiter()
            ok_login = client.post(
                "/api/v1/auth/login",
                json={"email": "alice@example.com", "password": "StrongPassword123!"},
            )
            assert ok_login.status_code == 200
            tok2 = ok_login.json()["access_token"]
            headers = {"Authorization": f"Bearer {tok2}"}

            # Profile & settings persistence
            me = client.get("/api/v1/auth/me", headers=headers)
            assert me.status_code == 200
            assert me.json()["email"] == "alice@example.com"

            put_set = client.put("/api/v1/auth/settings", json={"settings": {"defaultQuality": "balanced"}}, headers=headers)
            assert put_set.status_code == 200
            assert client.get("/api/v1/auth/settings", headers=headers).json()["settings"]["defaultQuality"] == "balanced"

            # Expired session rejected cleanly
            with session_scope(s) as db:
                for sess in db.query(UserSession).all():
                    sess.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401

            # Logout revokes active session
            assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
            assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
            assert client.get("/api/v1/projects", headers=headers).status_code == 401

            # Password reset utility updates existing user password cleanly while keeping account intact
            from scripts.reset_user_password import reset_existing_user_password

            uid_reset = reset_existing_user_password("alice@example.com", "NewStrongPassword99!", settings=s)
            assert uid_reset == reg.json()["user"]["id"]
            assert (
                client.post(
                    "/api/v1/auth/login",
                    json={"email": "alice@example.com", "password": "StrongPassword123!"},
                ).status_code
                == 401
            )
            reset_ok = client.post(
                "/api/v1/auth/login",
                json={"email": "alice@example.com", "password": "NewStrongPassword99!"},
            )
            assert reset_ok.status_code == 200
            assert reset_ok.json()["user"]["email"] == "alice@example.com"
    finally:
        app.dependency_overrides.clear()
        AuthService.reset_rate_limiter()


def test_phase9_cross_user_isolation_and_legacy_recovery(tmp_path: Path) -> None:
    AuthService.reset_rate_limiter()
    s = _phase9_settings(tmp_path)

    # Seed an unassigned pre-Phase-9 legacy project before users register
    legacy_proj = {
        "id": "legacy-unowned-proj-1",
        "title": "Legacy Math",
        "subject": "maths",
        "sourceType": "file",
        "backendVideoId": None,
        "outputMode": "hybrid",
        "quality": "balanced",
        "preserveIntermediateSteps": True,
        "flagLowConfidence": True,
        "createdAt": "2026-12-10T10:00:00Z",
        "status": "configured-phase-1",
    }
    (s.output_path / "projects_store.json").write_text(
        json.dumps({"projects": [legacy_proj], "dismissed_video_ids": []}),
        encoding="utf-8",
    )

    app.dependency_overrides[get_settings] = lambda: s
    try:
        with TestClient(app) as client:
            r_a = client.post("/api/v1/auth/register", json={"email": "usera@test.io", "password": "PasswordA123!"})
            r_b = client.post("/api/v1/auth/register", json={"email": "userb@test.io", "password": "PasswordB123!"})
            assert r_a.status_code == 201 and r_b.status_code == 201
            h_a = {"Authorization": f"Bearer {r_a.json()['access_token']}"}
            h_b = {"Authorization": f"Bearer {r_b.json()['access_token']}"}

            # Legacy project must NOT automatically belong to unrelated registered users
            assert client.get("/api/v1/projects", headers=h_a).json() == []
            assert client.get("/api/v1/projects", headers=h_b).json() == []
            assert client.delete("/api/v1/projects/legacy-unowned-proj-1", headers=h_b).status_code == 403

            # Wrong recovery code rejected
            assert (
                client.post(
                    "/api/v1/auth/claim-legacy-projects",
                    json={"recovery_code": "WRONG-CODE"},
                    headers=h_b,
                ).status_code
                == 403
            )

            # User A uploads an isolated lecture video & saves project
            mp4 = _make_two_slide_lecture_mp4(tmp_path / "lecture_a.mp4", s.ffmpeg_path)
            with mp4.open("rb") as f:
                up = client.post(
                    "/api/v1/video/upload",
                    files={"file": ("lecture_a.mp4", f, "video/mp4")},
                    data={"auto_extract_frames": "false", "auto_run_ocr": "false"},
                    headers=h_a,
                )
            assert up.status_code == 201
            vid_a = up.json()["video_id"]

            proj_a = {
                "id": "proj-owned-a",
                "title": "Alice Physics",
                "subject": "physics",
                "sourceType": "file",
                "backendVideoId": vid_a,
                "outputMode": "hybrid",
                "quality": "balanced",
                "createdAt": "2026-12-14T10:00:00Z",
            }
            assert client.post("/api/v1/projects", json=proj_a, headers=h_a).status_code == 200
            assert len(client.get("/api/v1/projects", headers=h_a).json()) == 1

            # User B cannot list or access ANY of User A's resources
            assert client.get("/api/v1/projects", headers=h_b).json() == []
            assert client.get("/api/v1/video/list", headers=h_b).json() == []
            assert client.get(f"/api/v1/video/status/{vid_a}", headers=h_b).status_code == 403
            assert client.get(f"/api/v1/video/metadata/{vid_a}", headers=h_b).status_code == 403
            assert client.get(f"/api/v1/video/{vid_a}/frames", headers=h_b).status_code == 403
            assert client.get(f"/api/v1/video/{vid_a}/ocr/results", headers=h_b).status_code == 403
            assert client.get(f"/api/v1/notes/{vid_a}", headers=h_b).status_code == 403
            assert client.get(f"/api/v1/notes/{vid_a}/editor", headers=h_b).status_code == 403
            assert client.get(f"/api/v1/notes/{vid_a}/pdf/preview", headers=h_b).status_code == 403
            assert client.get(f"/api/v1/notes/{vid_a}/pdf/download", headers=h_b).status_code == 403
            assert client.delete("/api/v1/projects/proj-owned-a", headers=h_b).status_code == 403

            # Safe ownership recovery claims legacy project when valid recovery code is supplied
            claim = client.post(
                "/api/v1/auth/claim-legacy-projects",
                json={"recovery_code": "BV-TEST-CLAIM-999"},
                headers=h_a,
            )
            assert claim.status_code == 200
            assert claim.json()["claimed_projects"] >= 1
            titles_a = {p["title"] for p in client.get("/api/v1/projects", headers=h_a).json()}
            assert "Legacy Math" in titles_a
    finally:
        app.dependency_overrides.clear()
        AuthService.reset_rate_limiter()


def test_phase9_ssrf_security_and_restart_job_recovery(tmp_path: Path) -> None:
    AuthService.reset_rate_limiter()
    s = _phase9_settings(tmp_path, allow_private_media_urls=False)
    app.dependency_overrides[get_settings] = lambda: s
    try:
        with TestClient(app) as client:
            reg = client.post("/api/v1/auth/register", json={"email": "sec@test.io", "password": "StrongPassword123!"})
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            # Removed voice endpoint stays HTTP 404
            assert client.get("/api/v1/voice/status", headers=headers).status_code == 404

            # YouTube URL variants + invalid URL rejection
            assert client.post("/api/v1/youtube/metadata", json={"youtube_url": "https://example.com/watch?v=123"}, headers=headers).status_code == 400
            with patch("app.services.youtube_service.YouTubeService._http_get_json", return_value={"title": "Test", "author_name": "Ch", "thumbnail_url": "https://i.ytimg.com/vi/e40N_MdZR4I/hqdefault.jpg"}):
                for url in [
                    "https://www.youtube.com/watch?v=e40N_MdZR4I&t=42s",
                    "https://youtu.be/e40N_MdZR4I?si=share1",
                    "https://www.youtube.com/embed/e40N_MdZR4I?rel=0",
                ]:
                    res = client.post("/api/v1/youtube/metadata", json={"youtube_url": url}, headers=headers)
                    assert res.status_code == 200
                    assert res.json()["video_id"] == "e40N_MdZR4I"

            # SSRF check on direct media URL
            yt_proj = {
                "id": "yt-ssrf-test",
                "title": "SSRF Lecture",
                "sourceType": "youtube",
                "youtubeUrl": "https://youtu.be/e40N_MdZR4I",
                "youtubeVideoId": "e40N_MdZR4I",
                "createdAt": "2026-12-14T10:00:00Z",
            }
            assert client.post("/api/v1/projects", json=yt_proj, headers=headers).status_code == 200

            for bad_ssrf in [
                "http://127.0.0.1:8000/secret.mp4",
                "http://localhost/internal.mp4",
                "http://169.254.169.254/latest/meta-data/",
                "http://10.0.0.5/lecture.mp4",
                "http://user:pass@public.example.com/lecture.mp4",
            ]:
                r = client.post(
                    "/api/v1/youtube/projects/yt-ssrf-test/ingest-media-url",
                    json={"media_url": bad_ssrf},
                    headers=headers,
                )
                assert r.status_code in {400, 422}

            # Simulate an interrupted background job from a previous worker PID
            summary = initialize_database(s)
            assert summary["version"]
            with session_scope(s) as db:
                db.add(
                    ProcessingJobRecord(
                        job_id="crashed-job-1",
                        job_type="pdf",
                        video_id="00000000-0000-0000-0000-000000000001",
                        status="rendering_pdf",
                        progress_percent=42,
                        stage_label="Rendering",
                        worker_pid=999999,
                    )
                )
            recovered_cnt = mark_interrupted_jobs_on_startup(s)
            assert recovered_cnt >= 1
            with session_scope(s) as db:
                rec = db.get(ProcessingJobRecord, "crashed-job-1")
                assert rec is not None and rec.status == "interrupted"
    finally:
        app.dependency_overrides.clear()
        AuthService.reset_rate_limiter()


def test_phase9_full_auto_video_to_pdf_all_modes_and_missing_history_error(tmp_path: Path) -> None:
    AuthService.reset_rate_limiter()
    s = _phase9_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: s
    try:
        with TestClient(app) as client:
            reg = client.post("/api/v1/auth/register", json={"email": "student@test.io", "password": "StudentPassword1!"})
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            mp4 = _make_two_slide_lecture_mp4(tmp_path / "auto_lecture.mp4", s.ffmpeg_path)

            with mp4.open("rb") as f:
                up = client.post(
                    "/api/v1/video/upload",
                    files={"file": ("auto_lecture.mp4", f, "video/mp4")},
                    data={
                        "output_mode": "hybrid",
                        "quality": "balanced",
                        "auto_extract_frames": "true",
                        "auto_run_ocr": "true",
                        "auto_generate_pdf": "true",
                    },
                    headers=headers,
                )
            assert up.status_code == 201, up.text
            vid = up.json()["video_id"]

            # Wait for automatic Upload -> Prep -> Frames -> OCR -> Reconstruct -> PDF completion
            pdf_st = None
            for _ in range(180):
                r = client.get(f"/api/v1/notes/{vid}/pdf/status", headers=headers)
                assert r.status_code == 200
                pdf_st = r.json()
                if pdf_st.get("pdf_ready") and pdf_st.get("status") == "completed":
                    break
                if pdf_st.get("status") in {"failed", "interrupted"}:
                    raise AssertionError(f"Automatic PDF failed: {pdf_st}")
                time.sleep(0.25)

            assert pdf_st is not None and pdf_st["pdf_ready"] is True
            latest = pdf_st["latest_pdf"]
            assert latest["output_mode"] == "hybrid"
            assert latest["page_count"] >= 1
            assert latest["quality_gate_passed"] is True

            # Verify preview & download return identical valid PDF bytes
            prev = client.get(f"/api/v1/notes/{vid}/pdf/preview?pdf_id={latest['pdf_job_id']}", headers=headers)
            dl = client.get(f"/api/v1/notes/{vid}/pdf/download?pdf_id={latest['pdf_job_id']}", headers=headers)
            assert prev.status_code == 200 and dl.status_code == 200
            assert prev.content.startswith(b"%PDF")
            assert hashlib.sha256(prev.content).hexdigest() == hashlib.sha256(dl.content).hexdigest()

            # Generate other 2 modes cleanly
            for mode in ["board-exact", "original-snapshot"]:
                gen = client.post(
                    f"/api/v1/notes/{vid}/pdf/ensure",
                    json={"output_mode": mode},
                    headers=headers,
                )
                assert gen.status_code == 200
                for _ in range(120):
                    st_m = client.get(f"/api/v1/notes/{vid}/pdf/status", headers=headers).json()
                    if st_m.get("pdf_ready") and st_m.get("latest_pdf", {}).get("output_mode") == mode and st_m.get("status") == "completed":
                        break
                    time.sleep(0.2)
                st_m = client.get(f"/api/v1/notes/{vid}/pdf/status", headers=headers).json()
                assert st_m["latest_pdf"]["output_mode"] == mode

            # Historical PDFs remain preserved, and missing historical file yields clear 404 JSON instead of blank 200
            hist = client.get(f"/api/v1/notes/{vid}/pdf/history", headers=headers).json()["items"]
            assert len(hist) >= 3
            missing_item = hist[-1]
            missing_path = (
                s.notes_path
                / vid
                / "pdfs"
                / missing_item["pdf_job_id"]
                / f"notes_{missing_item['output_mode']}.pdf"
            )
            assert missing_path.is_file()
            missing_path.unlink()
            miss_res = client.get(
                f"/api/v1/notes/{vid}/pdf/preview?pdf_id={missing_item['pdf_job_id']}",
                headers=headers,
            )
            assert miss_res.status_code == 404
            assert "detail" in miss_res.json()

            # Existing PDF cancellation/retry on idle completed state returns clean actionable status
            cancel_res = client.post(f"/api/v1/notes/{vid}/pdf/cancel", headers=headers)
            assert cancel_res.status_code in {200, 409}
    finally:
        app.dependency_overrides.clear()
        AuthService.reset_rate_limiter()


def test_phase9_authorized_youtube_project_to_pdf_pipeline(tmp_path: Path) -> None:
    """
    Verify compliant YouTube integration:
    - Watch-URL-only YouTube projects report direct_ingestion_unavailable & reject reconstruction (HTTP 422).
    - Attaching an authorized local video via /youtube/projects/{id}/associate-video preserves YouTube metadata
      and automatically runs Prep -> Frame Extraction -> OCR -> Reconstruction -> PDF Ready without manual steps.
    """
    AuthService.reset_rate_limiter()
    s = _phase9_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: s
    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "ytstudent@test.io", "password": "YtStudentPassword1!"},
            )
            assert reg.status_code == 201
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            # 1. Fetch YouTube metadata and create YouTube project
            with patch(
                "app.services.youtube_service.YouTubeService._http_get_json",
                return_value={
                    "title": "Linear Algebra Lecture",
                    "author_name": "OpenCourseWare",
                    "thumbnail_url": "https://i.ytimg.com/vi/e40N_MdZR4I/hqdefault.jpg",
                },
            ):
                meta_res = client.post(
                    "/api/v1/youtube/metadata",
                    json={"youtube_url": "https://www.youtube.com/watch?v=e40N_MdZR4I"},
                    headers=headers,
                )
            assert meta_res.status_code == 200
            meta = meta_res.json()
            assert meta["ingestion_supported"] is False

            yt_proj = {
                "id": "yt-auto-pdf-proj-1",
                "title": "YouTube Auth Lecture",
                "subject": "maths",
                "sourceType": "youtube",
                "youtubeUrl": "https://www.youtube.com/watch?v=e40N_MdZR4I",
                "youtubeVideoId": "e40N_MdZR4I",
                "outputMode": "hybrid",
                "quality": "balanced",
                "createdAt": "2026-12-14T18:45:00Z",
                "youtubeMetadata": meta,
            }
            assert client.post("/api/v1/projects", json=yt_proj, headers=headers).status_code == 200

            # Without authorized media, reconstruction is cleanly blocked with HTTP 422
            guard = client.post("/api/v1/notes/project/yt-auto-pdf-proj-1/reconstruct", headers=headers)
            assert guard.status_code == 422

            # 2. Associate authorized local lecture MP4 with auto_generate_pdf=true
            mp4 = _make_two_slide_lecture_mp4(tmp_path / "authorized_yt_lecture.mp4", s.ffmpeg_path)
            with mp4.open("rb") as f:
                assoc = client.post(
                    "/api/v1/youtube/projects/yt-auto-pdf-proj-1/associate-video",
                    files={"file": ("authorized_yt_lecture.mp4", f, "video/mp4")},
                    data={
                        "output_mode": "hybrid",
                        "quality": "balanced",
                        "auto_extract_frames": "true",
                        "auto_run_ocr": "true",
                        "auto_generate_pdf": "true",
                    },
                    headers=headers,
                )
            assert assoc.status_code == 200, assoc.text
            assoc_json = assoc.json()
            vid = assoc_json["upload"]["video_id"]

            # 3. Poll YouTube unified status until pdf_ready=True
            yt_st = None
            for _ in range(180):
                r = client.get("/api/v1/youtube/projects/yt-auto-pdf-proj-1/status", headers=headers)
                assert r.status_code == 200
                yt_st = r.json()
                if yt_st.get("pdf_ready"):
                    break
                time.sleep(0.25)

            assert yt_st is not None
            assert yt_st["youtube_video_id"] == "e40N_MdZR4I"
            assert yt_st["pdf_ready"] is True
            assert yt_st["pipeline_stage_label"] == "PDF Ready"

            dl = client.get(f"/api/v1/notes/{vid}/pdf/download", headers=headers)
            assert dl.status_code == 200 and dl.content.startswith(b"%PDF")
    finally:
        app.dependency_overrides.clear()
        AuthService.reset_rate_limiter()


def test_phase9_forgot_password_otp_verification_and_smtp_guards(tmp_path: Path) -> None:
    AuthService.reset_rate_limiter()

    # 1. Without SMTP configured, /recovery-capabilities reports pending SMTP and /forgot-password returns 503 honestly
    s_no_smtp = _phase9_settings(tmp_path / "no_smtp")
    assert s_no_smtp.smtp_configured is False
    # Gmail SMTP host without App Password must also stay unconfigured
    s_gmail_no_pw = _phase9_settings(
        tmp_path / "gmail_no_pw",
        smtp_host="smtp.gmail.com",
        smtp_username="tutor@gmail.com",
        smtp_password="",
    )
    assert s_gmail_no_pw.smtp_configured is False

    app.dependency_overrides[get_settings] = lambda: s_no_smtp
    try:
        with TestClient(app) as client:
            caps = client.get("/api/v1/auth/recovery-capabilities")
            assert caps.status_code == 200
            caps_json = caps.json()
            assert caps_json["email_delivery_configured"] is False
            assert caps_json["otp_ttl_seconds"] == 300
            assert caps_json["otp_max_attempts"] == 5
            assert caps_json["reset_session_ttl_seconds"] == 300
            assert caps_json["resend_cooldown_seconds"] == 60

            unavail = client.post("/api/v1/auth/forgot-password", json={"email": "megha@example.com"})
            assert unavail.status_code == 503
            assert "pending" in unavail.json()["detail"].lower()
    finally:
        app.dependency_overrides.clear()
        AuthService.reset_rate_limiter()

    # 2. With Gmail SMTP + App Password configured, verify full 6-digit OTP lifecycle
    s_smtp = _phase9_settings(
        tmp_path / "with_gmail_smtp",
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_username="sender@gmail.com",
        smtp_password="abcd efgh ijkl mnop",
        smtp_from_email="sender@gmail.com",
        smtp_use_tls=True,
    )
    assert s_smtp.smtp_configured is True
    sent_otps: list[tuple[str, str]] = []

    def _fake_send_otp(self_svc, recipient_email: str, otp_code: str) -> None:
        sent_otps.append((recipient_email, otp_code))

    app.dependency_overrides[get_settings] = lambda: s_smtp
    try:
        with patch.object(AuthService, "_send_reset_otp_email", _fake_send_otp), TestClient(app) as client:
            caps = client.get("/api/v1/auth/recovery-capabilities")
            assert caps.status_code == 200
            assert caps.json()["email_delivery_configured"] is True

            reg = client.post(
                "/api/v1/auth/register",
                json={"email": "recover@example.com", "password": "OldPassword123!", "full_name": "Recover User"},
            )
            assert reg.status_code == 201
            user_id = reg.json()["user"]["id"]
            old_session_token = reg.json()["access_token"]
            old_headers = {"Authorization": f"Bearer {old_session_token}"}

            proj_payload = {
                "id": "recovery-owned-proj-1",
                "title": "Owned Recovery Lecture",
                "subject": "maths",
                "sourceType": "file",
                "outputMode": "hybrid",
                "quality": "balanced",
                "createdAt": "2026-12-15T00:00:00Z",
            }
            assert client.post("/api/v1/projects", json=proj_payload, headers=old_headers).status_code == 200

            # Anti-enumeration: unknown email returns generic 200 without sending email
            unknown_resp = client.post("/api/v1/auth/forgot-password", json={"email": "nobody@example.com"})
            assert unknown_resp.status_code == 200
            assert len(sent_otps) == 0

            # Registered email gets identical generic 200 and receives a 6-digit numeric OTP
            known_resp = client.post("/api/v1/auth/forgot-password", json={"email": "recover@example.com"})
            assert known_resp.status_code == 200
            assert known_resp.json()["message"] == unknown_resp.json()["message"]
            assert known_resp.json()["cooldown_seconds"] == 60
            assert known_resp.json()["otp_ttl_seconds"] == 300
            assert len(sent_otps) == 1
            recipient, otp_1 = sent_otps[0]
            assert recipient == "recover@example.com"
            assert len(otp_1) == 6 and otp_1.isdigit()

            # Resend hits 60s cooldown with Retry-After
            cd_resp = client.post("/api/v1/auth/forgot-password", json={"email": "recover@example.com"})
            assert cd_resp.status_code == 429
            assert int(cd_resp.headers["Retry-After"]) > 0

            # DB stores keyed HMAC-SHA256 hash (not plaintext OTP) with 5-minute TTL
            with session_scope(s_smtp) as db:
                rows = db.query(PasswordResetOtp).all()
                assert len(rows) == 1
                row = rows[0]
                assert row.otp_hash != otp_1
                assert row.otp_hash == hash_keyed_value(
                    otp_1,
                    s_smtp.resolved_auth_secret,
                    context=f"otp:{user_id}:{row.id}",
                )
                assert row.attempts == 0
                assert row.max_attempts == 5

            # Cannot call /reset-password directly without OTP verification
            direct_fail = client.post(
                "/api/v1/auth/reset-password",
                json={
                    "reset_session_token": "unverified-forged-session-token-1234",
                    "new_password": "NewStrongPassword99!",
                    "confirm_password": "NewStrongPassword99!",
                },
            )
            assert direct_fail.status_code == 400

            # 5 incorrect OTP attempts lock/invalidate the OTP
            wrong_otp = "000000" if otp_1 != "000000" else "999999"
            for idx in range(5):
                bad = client.post(
                    "/api/v1/auth/verify-reset-otp",
                    json={"email": "recover@example.com", "otp": wrong_otp},
                )
                assert bad.status_code == (429 if idx == 4 else 400)

            # Even the previously valid OTP is now invalidated after 5 failed attempts
            after_lock = client.post(
                "/api/v1/auth/verify-reset-otp",
                json={"email": "recover@example.com", "otp": otp_1},
            )
            assert after_lock.status_code == 400

            # Request a fresh OTP after cooldown reset; verify expired OTP fails cleanly
            AuthService.reset_rate_limiter()
            res2 = client.post("/api/v1/auth/forgot-password", json={"email": "recover@example.com"})
            assert res2.status_code == 200
            otp_2 = sent_otps[-1][1]
            with session_scope(s_smtp) as db:
                latest = db.query(PasswordResetOtp).filter(PasswordResetOtp.used_at.is_(None)).one()
                latest.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
            exp_check = client.post(
                "/api/v1/auth/verify-reset-otp",
                json={"email": "recover@example.com", "otp": otp_2},
            )
            assert exp_check.status_code == 400
            assert "expired" in exp_check.json()["detail"].lower()

            # Issue OTP #3 -> verify OTP -> receive short-lived single-use reset session
            AuthService.reset_rate_limiter()
            res3 = client.post("/api/v1/auth/forgot-password", json={"email": "recover@example.com"})
            assert res3.status_code == 200
            otp_3 = sent_otps[-1][1]
            ver_ok = client.post(
                "/api/v1/auth/verify-reset-otp",
                json={"email": "recover@example.com", "otp": otp_3},
            )
            assert ver_ok.status_code == 200
            reset_session_token = ver_ok.json()["reset_session_token"]
            assert len(reset_session_token) >= 32
            assert ver_ok.json()["expires_in_seconds"] == 300

            # Verified OTP cannot be replayed
            otp_replay = client.post(
                "/api/v1/auth/verify-reset-otp",
                json={"email": "recover@example.com", "otp": otp_3},
            )
            assert otp_replay.status_code == 400

            # Reset session is stored hashed (not plaintext)
            with session_scope(s_smtp) as db:
                rs = db.query(PasswordResetSession).filter(PasswordResetSession.used_at.is_(None)).one()
                assert rs.token_hash != reset_session_token

            # Confirm password mismatch rejected
            mismatch = client.post(
                "/api/v1/auth/reset-password",
                json={
                    "reset_session_token": reset_session_token,
                    "new_password": "NewStrongPassword99!",
                    "confirm_password": "MismatchPassword99!",
                },
            )
            assert mismatch.status_code == 400

            # Reset succeeds, revokes old login session, invalidates reset session & OTPs, keeps projects
            ok_reset = client.post(
                "/api/v1/auth/reset-password",
                json={
                    "reset_session_token": reset_session_token,
                    "new_password": "NewStrongPassword99!",
                    "confirm_password": "NewStrongPassword99!",
                },
            )
            assert ok_reset.status_code == 200
            assert ok_reset.json()["status"] == "password_reset"

            # Single-use reset session replay rejected
            replay_sess = client.post(
                "/api/v1/auth/reset-password",
                json={
                    "reset_session_token": reset_session_token,
                    "new_password": "AnotherPassword99!",
                    "confirm_password": "AnotherPassword99!",
                },
            )
            assert replay_sess.status_code == 400

            # Previous active login session invalidated immediately
            assert client.get("/api/v1/auth/me", headers=old_headers).status_code == 401

            # Old password rejected, new password accepted with preserved user_id & owned projects
            assert (
                client.post(
                    "/api/v1/auth/login",
                    json={"email": "recover@example.com", "password": "OldPassword123!"},
                ).status_code
                == 401
            )
            new_login = client.post(
                "/api/v1/auth/login",
                json={"email": "recover@example.com", "password": "NewStrongPassword99!"},
            )
            assert new_login.status_code == 200
            assert new_login.json()["user"]["id"] == user_id
            new_headers = {"Authorization": f"Bearer {new_login.json()['access_token']}"}
            projects = client.get("/api/v1/projects", headers=new_headers).json()
            assert [p["id"] for p in projects] == ["recovery-owned-proj-1"]
    finally:
        app.dependency_overrides.clear()
        AuthService.reset_rate_limiter()
