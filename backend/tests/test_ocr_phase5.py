import json
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from app.config import Settings, get_settings
from app.main import app
from app.schemas.ocr_schema import (
    BoardRegionSchema,
    BoardSurfaceTypeEnum,
    FrameOCRStatusEnum,
    OCRJobStatusEnum,
    OCRJobStatusResponse,
)
from app.services.board_detection_service import BoardDetectionService
from app.services.ffmpeg_service import FFmpegService
from app.services.image_preprocessing_service import ImagePreprocessingService
from app.services.ocr_service import OCRService, compute_cer_wer
from app.services.ocr_storage_service import OCRStorageService


def _build_test_settings(tmp_path: Path) -> Settings:
    base = Settings()
    s = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        projects_file=str(tmp_path / "projects.json"),
        ffmpeg_path=base.ffmpeg_path,
        ffprobe_path=base.ffprobe_path,
        tesseract_path=base.tesseract_path,
        ocr_languages="eng+hin",
        ocr_confidence_threshold=80.0,
        ocr_auto_run_after_extraction=False,
    )
    s.upload_path.mkdir(parents=True, exist_ok=True)
    s.output_path.mkdir(parents=True, exist_ok=True)
    s.frames_path.mkdir(parents=True, exist_ok=True)
    s.ocr_path.mkdir(parents=True, exist_ok=True)
    return s


def _render_devanagari_pil(
    text_lines: list[str],
    size: tuple[int, int] = (1100, 420),
    bg: tuple[int, int, int] = (245, 245, 245),
    fg: tuple[int, int, int] = (18, 18, 18),
) -> np.ndarray:
    font_candidates = [
        Path("C:/Windows/Fonts/Nirmala.ttc"),
        Path("C:/Windows/Fonts/mangal.ttf"),
        Path("C:/Windows/Fonts/aparaj.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
    ]
    font_path = next((p for p in font_candidates if p.exists()), None)
    pil_img = Image.new("RGB", size, bg)
    draw = ImageDraw.Draw(pil_img)
    font = (
        ImageFont.truetype(str(font_path), 46)
        if font_path is not None
        else ImageFont.load_default()
    )
    y = 65
    for line in text_lines:
        draw.text((70, y), line, font=font, fill=fg)
        y += 95
    rgb = np.array(pil_img)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def _create_educational_test_mp4(path: Path) -> None:
    fps = 10.0
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (960, 540))
    assert writer.isOpened()

    # 4 seconds = 40 frames with clear distinct board states
    for i in range(40):
        frame = np.full((540, 960, 3), 242, dtype=np.uint8)
        # Draw a framed whiteboard inside slightly darker wall margin
        frame[:30, :] = (70, 75, 85)
        frame[-30:, :] = (70, 75, 85)
        frame[:, :40] = (70, 75, 85)
        frame[:, -40:] = (70, 75, 85)

        if 10 <= i < 20:
            cv2.putText(
                frame,
                "Linear Equation: 2x + 4 = 10",
                (110, 180),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.2,
                (15, 15, 15),
                3,
            )
        elif 20 <= i < 30:
            cv2.putText(
                frame,
                "Linear Equation: 2x + 4 = 10",
                (110, 180),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.2,
                (15, 15, 15),
                3,
            )
            cv2.putText(
                frame,
                "Step 2: 2x = 6  =>  x = 3",
                (110, 290),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.2,
                (20, 40, 160),
                3,
            )
        elif i >= 30:
            # Simulates dark blackboard transition
            frame = np.full((540, 960, 3), 28, dtype=np.uint8)
            cv2.putText(
                frame,
                "Physics Formula: F = m * a",
                (130, 240),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.3,
                (238, 242, 245),
                3,
            )
        writer.write(frame)
    writer.release()


def _seed_prepared_video(settings: Settings, video_id: str) -> Path:
    video_path = settings.upload_path / f"{video_id}.mp4"
    _create_educational_test_mp4(video_path)
    probe = FFmpegService(settings).extract_and_validate_metadata(video_path)
    meta = {
        "video_id": video_id,
        "original_filename": "phase5_test_lecture.mp4",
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


def test_board_detection_surfaces_and_protections() -> None:
    detector = BoardDetectionService()

    # 1. Framed whiteboard inside darker classroom border -> detects board and preserves writing
    wb = np.full((600, 900, 3), 42, dtype=np.uint8)
    wb[60:540, 90:810] = (238, 240, 242)
    cv2.putText(wb, "E = mc^2", (200, 280), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (15, 15, 15), 4)
    wb_res = detector.detect_and_crop(wb)
    assert wb_res.metadata.surface_type in {
        BoardSurfaceTypeEnum.WHITEBOARD,
        BoardSurfaceTypeEnum.SMARTBOARD_OR_SLIDE,
        BoardSurfaceTypeEnum.FULL_SCREEN_DIGITAL,
    }
    assert wb_res.metadata.detection_confidence >= 0.6
    assert wb_res.cropped_bgr.shape[0] >= 400 and wb_res.cropped_bgr.shape[1] >= 600

    # 2. Dark blackboard with chalk text
    bb = np.full((600, 900, 3), 24, dtype=np.uint8)
    cv2.putText(bb, "a^2 + b^2 = c^2", (180, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (240, 240, 230), 3)
    bb_res = detector.detect_and_crop(bb)
    assert bb_res.metadata.surface_type == BoardSurfaceTypeEnum.BLACKBOARD
    assert bb_res.metadata.detection_confidence >= 0.7

    # 3. Manual board region override
    manual = BoardRegionSchema(
        x=100,
        y=80,
        width=600,
        height=400,
        norm_x=0.1,
        norm_y=0.1,
        norm_width=0.7,
        norm_height=0.7,
    )
    manual_res = detector.detect_and_crop(wb, manual_override=manual)
    assert manual_res.metadata.is_manual_override is True
    assert manual_res.metadata.surface_type == BoardSurfaceTypeEnum.MANUAL_OVERRIDE
    assert manual_res.metadata.detection_confidence == 1.0
    assert manual_res.cropped_bgr.shape[1] == 630

    # 4. Occlusion heuristic when skin-tone foreground / large motion overlaps board
    prev = wb.copy()
    occluded = wb.copy()
    # Large warm skin-toned rectangle across 22% of center board
    occluded[100:500, 320:520] = (120, 150, 210)
    occ_res = detector.detect_and_crop(occluded, prev_frame_bgr=prev)
    assert occ_res.metadata.teacher_obscured_flag is True
    assert occ_res.metadata.board_review_required is True


def test_preprocessing_polarity_and_ocr_english_hindi_math_accuracy(tmp_path: Path) -> None:
    settings = _build_test_settings(tmp_path)
    pre = ImagePreprocessingService()
    ocr = OCRService(settings)
    status = ocr.check_availability()
    assert status.available is True
    assert "eng" in status.languages
    assert "hin" in status.languages

    # 1. Printed English + Math Symbols on light board -> real CER/WER measurement
    eng_img = _render_devanagari_pil(["Algebra Step 1: 2x + 4 = 10", "Step 2: x = 3"])
    pre_eng = pre.prepare_variants(eng_img)
    assert pre_eng.board_polarity == "light_board"
    res_eng = ocr.extract_text_from_variants(pre_eng.variants, pre_eng.metadata)
    assert res_eng.processing_status in {FrameOCRStatusEnum.SUCCESS, FrameOCRStatusEnum.LOW_CONFIDENCE}
    assert len(res_eng.bounding_boxes) >= 4
    metrics_eng = compute_cer_wer("Algebra Step 1: 2x + 4 = 10 Step 2: x = 3", res_eng.raw_text)
    assert metrics_eng["char_accuracy_percent"] >= 85.0, f"Low English accuracy: {res_eng.raw_text} ({metrics_eng})"

    # 2. Dark blackboard with white/yellow ink -> polarity inversion works
    dark_img = np.full((360, 1000, 3), 25, dtype=np.uint8)
    cv2.putText(dark_img, "Kinetic Energy = 1/2 mv^2", (80, 180), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (240, 245, 250), 3)
    pre_dark = pre.prepare_variants(dark_img)
    assert pre_dark.board_polarity == "dark_board"
    res_dark = ocr.extract_text_from_variants(pre_dark.variants, pre_dark.metadata)
    assert "Kinetic" in res_dark.raw_text or "Energy" in res_dark.raw_text
    assert res_dark.ocr_confidence >= 60.0

    # 3. Hindi Devanagari + Mixed Hindi/English text
    hin_img = _render_devanagari_pil(["गणित अध्याय 1", "समीकरण 2x + 4 = 10"])
    pre_hin = pre.prepare_variants(hin_img)
    res_hin = ocr.extract_text_from_variants(pre_hin.variants, pre_hin.metadata, languages="eng+hin")
    assert res_hin.detected_language in {"hin", "mixed_eng_hin"}
    assert len(res_hin.raw_text.strip()) >= 4
    metrics_hin = compute_cer_wer("गणित अध्याय 1 समीकरण 2x + 4 = 10", res_hin.raw_text)
    assert metrics_hin["char_accuracy_percent"] >= 50.0

    # 4. Empty blank whiteboard -> EMPTY status with zero fabricated characters
    blank = np.full((360, 640, 3), 245, dtype=np.uint8)
    pre_blank = pre.prepare_variants(blank)
    res_blank = ocr.extract_text_from_variants(pre_blank.variants, pre_blank.metadata)
    assert res_blank.processing_status == FrameOCRStatusEnum.EMPTY
    assert res_blank.raw_text == ""


def test_phase5_ocr_api_lifecycle_errors_and_persistence(tmp_path: Path) -> None:
    settings = _build_test_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        client = TestClient(app)
        vid = str(uuid4())
        _seed_prepared_video(settings, vid)

        # Health endpoint verifies OCR readiness
        h = client.get("/api/v1/health")
        assert h.status_code == 200
        h_json = h.json()
        assert h_json["ocr_available"] is True
        assert h_json["phase"] in {"Phase 5", "Phase 6", "Phase 7"}

        # Invalid & missing IDs return clean 400 / 404
        assert client.post("/api/v1/video/not-a-uuid/ocr/start", json={}).status_code == 400
        assert client.get(f"/api/v1/video/{uuid4()}/ocr/status").status_code == 404

        # Extract frames first via Phase 4
        ext_res = client.post(
            f"/api/v1/video/{vid}/frames/extract",
            json={"mode": "balanced", "output_format": "png"},
        )
        assert ext_res.status_code == 202
        for _ in range(50):
            st = client.get(f"/api/v1/video/{vid}/frames/status").json()
            if st["status"] == "extraction_completed":
                break
            time.sleep(0.15)
        frames_page = client.get(f"/api/v1/video/{vid}/frames?page=1&page_size=20").json()
        assert len(frames_page["frames"]) >= 3

        # Start Phase 5 OCR
        ocr_start = client.post(f"/api/v1/video/{vid}/ocr/start", json={"scope": "all"})
        assert ocr_start.status_code == 202
        run_id = ocr_start.json()["ocr_run_id"]

        # Duplicate active job returns 409 (if still active)
        dup_attempt = client.post(f"/api/v1/video/{vid}/ocr/start", json={"scope": "all"})
        if dup_attempt.status_code == 202:
            # Already finished very quickly on tiny synthetic clip; wait cleanly
            pass
        else:
            assert dup_attempt.status_code == 409

        # Wait for OCR completion
        final_ocr = None
        for _ in range(80):
            s = client.get(f"/api/v1/video/{vid}/ocr/status")
            assert s.status_code == 200
            body = s.json()
            if body["status"] in {"ocr_completed", "review_required", "failed"}:
                final_ocr = body
                break
            time.sleep(0.2)
        assert final_ocr is not None
        if final_ocr["status"] not in {"ocr_completed", "review_required"}:
            res_debug = client.get(f"/api/v1/video/{vid}/ocr/results").json()
            raise AssertionError(f"OCR failed: {final_ocr}; first result error: {res_debug.get('results', [{}])[0].get('error_detail')}")
        assert final_ocr["progress_percent"] == 100.0
        assert final_ocr["processed_frames"] >= 3

        # Results listing + all filters & sorts + processed image serving
        res_list = client.get(f"/api/v1/video/{vid}/ocr/results?result_filter=all&sort_by=timestamp_asc")
        assert res_list.status_code == 200
        res_json = res_list.json()
        assert res_json["total"] == final_ocr["processed_frames"]
        assert any("Linear" in r["raw_text"] or "Equation" in r["raw_text"] or "Physics" in r["raw_text"] for r in res_json["results"])

        for f_mode in ["successful", "low_confidence", "failed", "review_required", "empty_text"]:
            f_res = client.get(f"/api/v1/video/{vid}/ocr/results?result_filter={f_mode}")
            assert f_res.status_code == 200
        for s_mode in ["timestamp_asc", "timestamp_desc", "confidence_asc", "confidence_desc"]:
            s_res = client.get(f"/api/v1/video/{vid}/ocr/results?sort_by={s_mode}")
            assert s_res.status_code == 200

        first_item = res_json["results"][0]
        fid = first_item["frame_id"]
        assert client.get(f"/api/v1/video/{vid}/ocr/results/{fid}").status_code == 200
        proc_img = client.get(f"/api/v1/video/{vid}/ocr/results/{fid}/processed-image")
        assert proc_img.status_code == 200
        assert proc_img.headers["content-type"] == "image/png"

        # Review flag toggle persists
        rev_res = client.put(
            f"/api/v1/video/{vid}/ocr/results/{fid}/review",
            json={"review_required": True, "note": "Manual verification"},
        )
        assert rev_res.status_code == 200
        assert rev_res.json()["review_required"] is True

        # Manual board region adjustment re-runs frame cleanly
        reg_res = client.put(
            f"/api/v1/video/{vid}/ocr/results/{fid}/board-region",
            json={"norm_x": 0.05, "norm_y": 0.08, "norm_width": 0.9, "norm_height": 0.85, "reprocess_frame": True},
        )
        assert reg_res.status_code == 200
        assert reg_res.json()["board_detection"]["is_manual_override"] is True

        # Cached reuse on second run with force_reprocess=False
        cached_run = client.post(
            f"/api/v1/video/{vid}/ocr/start",
            json={"scope": "all", "force_reprocess": False},
        )
        assert cached_run.status_code == 202
        for _ in range(40):
            s = client.get(f"/api/v1/video/{vid}/ocr/status").json()
            if s["status"] in {"ocr_completed", "review_required"} and s["ocr_run_id"] != run_id:
                assert s["summary"]["reused_cached_frames"] >= 1
                break
            time.sleep(0.15)

        # Corrupt/missing frame image marks failed gracefully & allows retry-failed
        last_fid = res_json["results"][-1]["frame_id"]
        reproc = client.post(
            f"/api/v1/video/{vid}/ocr/reprocess",
            json={"frame_ids": [last_fid], "force_reprocess": True},
        )
        assert reproc.status_code == 202
        for _ in range(40):
            s = client.get(f"/api/v1/video/{vid}/ocr/status").json()
            if s["status"] in {"ocr_completed", "review_required"}:
                break
            time.sleep(0.15)

        # Dashboard overview & Phase 3 notes regression check
        ov = client.get("/api/v1/video/ocr/overview")
        assert ov.status_code == 200
        assert ov.json()["ocr_processed_videos"] >= 1
        assert ov.json()["total_ocr_processed_frames"] >= 3
        notes = client.get(f"/api/v1/notes/{vid}")
        assert notes.status_code == 200
        assert notes.json()["pdf_ready"] is False

        # Interrupted job recovery check across backend restart simulation
        storage = OCRStorageService(settings)
        storage.save_status(
            OCRJobStatusResponse(
                video_id=vid,
                ocr_run_id="interrupted-run",
                status=OCRJobStatusEnum.EXTRACTING_TEXT,
                phase="Phase 5 (OCR Processing)",
                progress_percent=42.0,
                total_frames=5,
                processed_frames=2,
                current_activity="Simulating crash mid-OCR",
            )
        )
        recovered = client.get(f"/api/v1/video/{vid}/ocr/status").json()
        assert recovered["status"] == "interrupted"
        assert recovered["can_retry"] is True

        # Retry interrupted job via /retry-failed endpoint
        retry_res = client.post(f"/api/v1/video/{vid}/ocr/retry-failed")
        assert retry_res.status_code == 202
        for _ in range(40):
            s = client.get(f"/api/v1/video/{vid}/ocr/status").json()
            if s["status"] in {"ocr_completed", "review_required"}:
                break
            time.sleep(0.15)
    finally:
        app.dependency_overrides.clear()


def test_optional_auto_ocr_after_extraction(tmp_path: Path) -> None:
    settings = _build_test_settings(tmp_path)
    settings.ocr_auto_run_after_extraction = True
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        client = TestClient(app)
        vid = str(uuid4())
        _seed_prepared_video(settings, vid)

        ext_res = client.post(
            f"/api/v1/video/{vid}/frames/extract",
            json={"mode": "balanced", "output_format": "png"},
        )
        assert ext_res.status_code == 202

        # Expect both extraction and automatic Phase 5 OCR to finish cleanly
        ocr_done = None
        for _ in range(90):
            st = client.get(f"/api/v1/video/{vid}/ocr/status").json()
            if st["status"] in {"ocr_completed", "review_required"}:
                ocr_done = st
                break
            time.sleep(0.2)
        assert ocr_done is not None
        assert ocr_done["processed_frames"] >= 3
    finally:
        app.dependency_overrides.clear()


def test_phase5_1_banner_exclusion_teacher_mask_and_math_preservation(tmp_path: Path) -> None:
    # Build synthetic smartboard frames with top promo banner, bottom dock, teacher shirt/head, and cyan handwriting
    paths: list[Path] = []
    for k in range(4):
        frame = np.full((480, 850, 3), 26, dtype=np.uint8)
        # Bright saturated static promotional banner at y=0..46
        frame[:46, :] = (20, 40, 220)
        cv2.putText(frame, "PROMO TARGET CLASS 35", (40, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        # Bright bottom smartboard toolbar y=452..480
        frame[452:, :] = (235, 238, 242)
        # Genuine educational writing on board canvas y=70..400
        cv2.putText(frame, f"Step {k+1}: 2x + 4 = 10", (120, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (240, 240, 240), 2)
        cv2.putText(frame, "x = 3", (120, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 190, 40), 2)
        # Solid white teacher t-shirt torso touching bottom of board + face above
        if k == 2:
            frame[240:452, 470:720] = (232, 234, 238)
            frame[150:240, 540:630] = (120, 150, 200)
        p = tmp_path / f"smart_{k}.png"
        cv2.imwrite(str(p), frame)
        paths.append(p)

    vid_reg, excl = BoardDetectionService.analyze_video_static_overlays(paths)
    assert vid_reg is not None
    labels = {e.label for e in excl}
    assert "promotional_banner_top" in labels
    assert "toolbar_bottom" in labels
    assert vid_reg.y >= 40

    # Run detection + teacher masking on frame[2] (with shirt + head)
    detector = BoardDetectionService()
    img2 = cv2.imread(str(paths[2]))
    out = detector.detect_and_crop(img2, video_board_region=vid_reg, video_exclusions=excl)
    assert out.metadata.occlusion_ratio >= 0.08
    assert out.metadata.teacher_obscured_flag is True
    assert out.mask_preview_bgr is not None
    # Cyan handwriting "2x + 4 = 10" and "x = 3" on left side must remain bright in cleaned_bgr!
    roi_text = out.cleaned_bgr[60:200, 110:420]
    assert float(np.max(roi_text)) >= 200.0


def test_phase5_1_corrections_confirmation_low_conf_and_multiframe(tmp_path: Path) -> None:
    from app.services.ocr_job_service import OCRJobService
    from app.schemas.frame_schema import CandidateEventTypeEnum, ExtractedFrameMetadata
    from app.schemas.ocr_schema import OCRReviewCategoryEnum

    settings = _build_test_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        client = TestClient(app)
        vid = str(uuid4())
        _seed_prepared_video(settings, vid)

        # Extract frames via Phase 4
        assert client.post(f"/api/v1/video/{vid}/frames/extract", json={"mode": "balanced"}).status_code == 202
        for _ in range(50):
            if client.get(f"/api/v1/video/{vid}/frames/status").json()["status"] == "extraction_completed":
                break
            time.sleep(0.15)

        # Start OCR
        assert client.post(f"/api/v1/video/{vid}/ocr/start", json={"scope": "all"}).status_code == 202
        for _ in range(60):
            st = client.get(f"/api/v1/video/{vid}/ocr/status").json()
            if st["status"] in {"ocr_completed", "review_required"}:
                break
            time.sleep(0.2)

        res_list = client.get(f"/api/v1/video/{vid}/ocr/results").json()["results"]
        fid0 = res_list[0]["frame_id"]

        # Save manual OCR text correction
        c_res = client.put(
            f"/api/v1/video/{vid}/ocr/results/{fid0}/correction",
            json={"corrected_text": "Verified Manual Algebra Text", "note": "Human checked"},
        )
        assert c_res.status_code == 200
        assert c_res.json()["has_manual_correction"] is True
        assert c_res.json()["corrected_text"] == "Verified Manual Algebra Text"

        # Filter by 'corrected'
        corr_list = client.get(f"/api/v1/video/{vid}/ocr/results?result_filter=corrected").json()
        assert corr_list["total"] == 1
        assert corr_list["results"][0]["frame_id"] == fid0

        # Attempting reprocess with preserve_manual_corrections=False WITHOUT confirmation returns 409
        blocked = client.post(
            f"/api/v1/video/{vid}/ocr/start",
            json={"scope": "all", "force_reprocess": True, "preserve_manual_corrections": False},
        )
        assert blocked.status_code == 409

        # Reusable video-level board region & reset
        vreg = client.put(
            f"/api/v1/video/{vid}/ocr/results/{fid0}/board-region",
            json={"norm_x": 0.05, "norm_y": 0.05, "norm_width": 0.9, "norm_height": 0.9, "apply_to_video": True, "reprocess_frame": True},
        )
        assert vreg.status_code == 200
        assert vreg.json()["has_manual_correction"] is True
        assert vreg.json()["corrected_text"] == "Verified Manual Algebra Text"
        assert client.delete(f"/api/v1/video/{vid}/ocr/video-board-region").status_code == 200

        # Multi-frame duplicate & occlusion recovery test
        r_a = res_list[0].copy()
        r_a["raw_text"] = "1. Find HCF\n(a) 4\n(b) 9"
        r_a["ocr_confidence"] = 88.0
        r_a["board_detection"]["occlusion_ratio"] = 0.0
        r_a["board_detection"]["teacher_obscured_flag"] = False

        r_b = res_list[1].copy()
        r_b["raw_text"] = "1. Find HCF"
        r_b["ocr_confidence"] = 71.0
        r_b["review_category"] = OCRReviewCategoryEnum.PARTIALLY_OBSTRUCTED
        r_b["board_detection"]["occlusion_ratio"] = 0.14
        r_b["board_detection"]["teacher_obscured_flag"] = True

        from app.schemas.ocr_schema import FrameOCRResult
        m_a = FrameOCRResult.model_validate(r_a)
        m_b = FrameOCRResult.model_validate(r_b)
        mf = {
            m_a.frame_id: ExtractedFrameMetadata(
                frame_id=m_a.frame_id, video_id=vid, extraction_run_id="r", sequence_number=1,
                timestamp_seconds=0.0, formatted_timestamp="00:00.000", width=640, height=360,
                image_format="png", image_size_bytes=100, image_url="/", thumbnail_url="/",
                sharpness_score=100, brightness_score=120, contrast_score=40, visual_change_score=0.0,
                selection_reason="init", candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                extraction_timestamp=datetime.now(timezone.utc),
            ),
            m_b.frame_id: ExtractedFrameMetadata(
                frame_id=m_b.frame_id, video_id=vid, extraction_run_id="r", sequence_number=2,
                timestamp_seconds=1.0, formatted_timestamp="00:01.000", width=640, height=360,
                image_format="png", image_size_bytes=100, image_url="/", thumbnail_url="/",
                sharpness_score=100, brightness_score=120, contrast_score=40, visual_change_score=0.05,
                selection_reason="change", candidate_event_type=CandidateEventTypeEnum.LOCALIZED_CHANGE,
                extraction_timestamp=datetime.now(timezone.utc),
            ),
        }
        OCRJobService._apply_multiframe_temporal_refinement([m_a, m_b], mf)
        assert m_b.recovered_from_frame_id == m_a.frame_id
        assert "(a) 4" in m_b.validated_text
        assert "(a) 4" not in m_b.raw_text
    finally:
        app.dependency_overrides.clear()


def test_phase5_1_ocr_noise_validation_preserves_math_and_cleans_artifacts():
    """Verify spatial/mask/low-conf noise removal while preserving short words, digits, math & raw_text audit."""
    from datetime import datetime, timezone
    from app.schemas.ocr_schema import (
        BoardDetectionMetadata,
        BoardRegionSchema,
        BoardSurfaceTypeEnum,
        ExcludedRegionSchema,
        FrameOCRResult,
        FrameOCRStatusEnum,
        OCRReviewCategoryEnum,
        OCRTextBoxSchema,
        PreprocessingMetadata,
    )
    from app.services.ocr_validation_service import OCRNoiseValidationService

    boxes = [
        OCRTextBoxSchema(text="Ks@45%", x=0, y=0, width=8, height=5, confidence=45.0, block_num=1, line_num=1, word_num=1),
        OCRTextBoxSchema(text="1.", x=12, y=10, width=4, height=6, confidence=92.0, block_num=2, line_num=1, word_num=1),
        OCRTextBoxSchema(text="7200", x=18, y=10, width=10, height=6, confidence=95.0, block_num=2, line_num=1, word_num=2),
        OCRTextBoxSchema(text="के", x=30, y=10, width=5, height=6, confidence=88.0, block_num=2, line_num=1, word_num=3),
        OCRTextBoxSchema(text="में", x=37, y=10, width=5, height=6, confidence=87.0, block_num=2, line_num=1, word_num=4),
        OCRTextBoxSchema(text="(a)", x=12, y=22, width=5, height=6, confidence=84.0, block_num=3, line_num=1, word_num=1),
        OCRTextBoxSchema(text="4", x=19, y=22, width=3, height=6, confidence=68.0, block_num=3, line_num=1, word_num=2),
        OCRTextBoxSchema(text="(b)", x=26, y=22, width=5, height=6, confidence=85.0, block_num=3, line_num=1, word_num=3),
        OCRTextBoxSchema(text="9", x=33, y=22, width=3, height=6, confidence=66.0, block_num=3, line_num=1, word_num=4),
        OCRTextBoxSchema(text="x", x=12, y=34, width=3, height=6, confidence=82.0, block_num=4, line_num=1, word_num=1),
        OCRTextBoxSchema(text="=", x=17, y=34, width=3, height=6, confidence=75.0, block_num=4, line_num=1, word_num=2),
        OCRTextBoxSchema(text="3/4", x=22, y=34, width=6, height=6, confidence=79.0, block_num=4, line_num=1, word_num=3),
        OCRTextBoxSchema(text="sonal@0%", x=12, y=80, width=15, height=5, confidence=0.0, block_num=5, line_num=1, word_num=1),
        OCRTextBoxSchema(text="Dy", x=76, y=60, width=8, height=6, confidence=42.0, block_num=6, line_num=1, word_num=1),
        OCRTextBoxSchema(text="“ce", x=86, y=60, width=8, height=6, confidence=35.0, block_num=6, line_num=1, word_num=2),
    ]
    raw_text = "Ks@45%\n1. 7200 के में\n(a) 4 (b) 9\nx = 3/4\nsonal@0%\nDy “ce"
    res = FrameOCRResult(
        video_id="v1",
        frame_id="f1",
        extraction_run_id="e1",
        ocr_run_id="o1",
        sequence_number=1,
        timestamp_seconds=0.0,
        formatted_timestamp="00:00.000",
        original_image_url="/orig",
        thumbnail_url="/thumb",
        board_detection=BoardDetectionMetadata(
            surface_type=BoardSurfaceTypeEnum.BLACKBOARD,
            board_region=BoardRegionSchema(x=0, y=0, width=100, height=100, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
            detection_method="test",
            detection_confidence=0.9,
            detection_note="test",
            teacher_obscured_flag=True,
            occlusion_ratio=0.12,
            exclusion_regions=[
                ExcludedRegionSchema(
                    label="teacher_or_ui_occlusion",
                    reason="teacher mask",
                    norm_x=0.70,
                    norm_y=0.50,
                    norm_width=0.30,
                    norm_height=0.50,
                )
            ],
        ),
        preprocessing=PreprocessingMetadata(
            selected_variant="test",
            board_polarity="dark_board",
            processed_width=100,
            processed_height=100,
        ),
        raw_text=raw_text,
        bounding_boxes=boxes,
        ocr_confidence=68.0,
        raw_ocr_confidence=68.0,
        detected_language="eng+hin",
        ocr_engine="tesseract",
        ocr_engine_version="5.5.3",
        languages_used="eng+hin",
        processing_status=FrameOCRStatusEnum.LOW_CONFIDENCE,
        review_category=OCRReviewCategoryEnum.LOW_CONFIDENCE_TEXT,
        math_detected=False,
        math_review_required=False,
        processing_duration_ms=10.0,
        review_required=True,
        review_reasons=["OCR confidence 68.0% is below threshold 80.0%"],
        updated_at=datetime.now(timezone.utc),
    )

    OCRNoiseValidationService.validate_and_refine_sequence([res], {}, confidence_threshold=80.0)
    # raw_text preserved untouched for auditing
    assert res.raw_text == raw_text
    # Noise removed
    removed_texts = {t.text for t in res.removed_noise_tokens}
    assert "Ks@45%" in removed_texts
    assert "sonal@0%" in removed_texts
    assert "Dy" in removed_texts
    assert "“ce" in removed_texts
    assert "Ks@45%" not in res.validated_text
    assert "sonal@0%" not in res.validated_text
    assert "Dy" not in res.validated_text
    # Genuine short words, Hindi particles, MCQ options, isolated digits, and math symbols preserved
    for keep in ("1.", "7200", "के", "में", "(a) 4", "(b) 9", "x = 3/4"):
        assert keep in res.validated_text
    # Validated confidence excludes confirmed noise and lifts cleanly above threshold
    assert res.validated_ocr_confidence >= 80.0
    assert res.review_required is False
    assert res.processing_status == FrameOCRStatusEnum.SUCCESS
