import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium
from fastapi.testclient import TestClient
from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings, get_settings
from app.main import app
from app.schemas.frame_schema import (
    CandidateEventTypeEnum,
    ExtractedFrameMetadata,
    ExtractionJobStatusEnum,
    ExtractionJobStatusResponse,
    ExtractionModeEnum,
    ExtractionSummarySchema,
)
from app.schemas.notes_schema import (
    BoardStateChangeTypeEnum,
    ContentProvenanceEnum,
    NoteBlockTypeEnum,
    NotesJobStageEnum,
    PDFJobStatusResponse,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
    ReconstructionSummarySchema,
)
from app.services.board_composite_service import (
    BoardCompositeService,
    fuse_printed_lines_with_ocr,
)
from app.schemas.ocr_schema import (
    BoardDetectionMetadata,
    BoardRegionSchema,
    BoardSurfaceTypeEnum,
    FrameOCRResult,
    FrameOCRStatusEnum,
    OCRJobStatusEnum,
    OCRJobStatusResponse,
    OCRReviewCategoryEnum,
    OCRSummarySchema,
)
from app.schemas.video_schema import OutputModeEnum
from app.services.board_reconstruction_service import (
    BoardReconstructionService,
    lines_semantically_equal,
)
from app.services.frame_storage_service import FrameStorageService
from app.services.notes_storage_service import NotesStorageService
from app.services.ocr_storage_service import OCRStorageService
from app.services.pdf_generation_service import PDFGenerationService


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        notes_storage_path=str(tmp_path / "outputs" / "notes"),
        fonts_cache_path=str(tmp_path / "assets" / "fonts"),
        notes_min_free_disk_mb=1,
        gemini_api_key="",
        openai_api_key="",
    )


def _seed_representative_lecture(settings: Settings, video_id: str = "11111111-1111-4111-8111-111111111111") -> list[FrameOCRResult]:
    """
    Create a deterministic 12-frame chronological lecture dataset with Hindi + English text,
    MCQ options, intermediate algebra steps, near-similar equations (2x+3=7 vs 2x+3=9),
    teacher occlusion recovery, manual correction, board erasure, and equation fallback crop.
    """
    (settings.upload_path / f"{video_id}.mp4").write_bytes(b"\x00" * 128)
    up_meta = settings.upload_path / f"{video_id}.meta.json"
    up_meta.write_text(
        json.dumps(
            {
                "video_id": video_id,
                "original_filename": "algebra_hindi_lecture.mp4",
                "stored_filename": f"{video_id}.mp4",
                "file_size_bytes": 123456,
                "duration_seconds": 30.0,
                "width": 840,
                "height": 480,
                "resolution": "840x480",
                "frame_rate": 30.0,
                "frame_rate_raw": "30/1",
                "video_codec": "h264",
                "audio_codec": None,
                "pixel_format": "yuv420p",
                "file_format": "mp4",
                "output_mode": "hybrid",
                "quality": "balanced",
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "processing_status": "preparation_completed",
                "prepared_available": False,
            }
        ),
        encoding="utf-8",
    )
    store = settings.output_path / "projects_store.json"
    store.write_text(
        json.dumps(
            {
                "projects": [
                    {
                        "id": "proj-phase6-rep",
                        "title": "Algebra & Hindi Board Lecture",
                        "subject": "Mathematics",
                        "sourceType": "file",
                        "fileInfo": {"name": "algebra_hindi_lecture.mp4", "sizeBytes": 123456},
                        "backendVideoId": video_id,
                        "outputMode": "hybrid",
                        "quality": "balanced",
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    },
                    {
                        "id": "yt-unlinked-unit1",
                        "title": "unit 1",
                        "subject": "Deep Learning",
                        "sourceType": "youtube",
                        "youtubeUrl": "https://youtu.be/e40N_MdZR4I",
                        "youtubeVideoId": "e40N_MdZR4I",
                        "outputMode": "hybrid",
                        "quality": "balanced",
                        "createdAt": datetime.now(timezone.utc).isoformat(),
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    ext_run = "ext_run_rep12"
    ocr_run = "ocr_run_rep12"
    frame_storage = FrameStorageService(settings)
    ocr_storage = OCRStorageService(settings)

    frames_spec = [
        # (frame_id, ts, event, text, raw_text, conf, status, obscured, math, recovered_from, manual_corr)
        (
            "f_00001_a1",
            0.0,
            CandidateEventTypeEnum.INITIAL_FRAME,
            "1. 7200 के विषम गुणनखंडों की संख्या ज्ञात करें।\nFind the number of odd factors of 7200.\n(a) 4\n(b) 9\n(c) 54\n(d) 45",
            "1. 7200 % विषम गुणनखंडों...\n(d) 45",
            86.5,
            FrameOCRStatusEnum.SUCCESS,
            False,
            False,
            None,
            None,
        ),
        (
            "f_00002_a2",
            2.0,
            CandidateEventTypeEnum.LOCALIZED_CHANGE,
            "1. 7200 के विषम गुणनखंडों की संख्या ज्ञात करें।\nFind the number of odd factors of 7200.\n(a) 4\n(b) 9\n(c) 54\n(d) 45",
            "1. 7200 % ...\n(d) 45",
            84.0,
            FrameOCRStatusEnum.SUCCESS,
            False,
            False,
            None,
            "1. 7200 के विषम गुणनखंडों की संख्या ज्ञात करें।\nFind the number of odd factors of 7200.\n(a) 4\n(b) 9\n(c) 54\n(d) 45\nStep 1: 7200 = 2^5 × 3^2 × 5^2",
        ),
        (
            "f_00003_a3",
            4.5,
            CandidateEventTypeEnum.LOCALIZED_CHANGE,
            "1. 7200 के विषम गुणनखंडों की संख्या ज्ञात करें।\n2x + 4 = 10",
            "1. 7200 ...\n2x + 4 = 10",
            85.2,
            FrameOCRStatusEnum.SUCCESS,
            False,
            True,
            None,
            None,
        ),
        (
            "f_00004_a4",
            6.5,
            CandidateEventTypeEnum.LOCALIZED_CHANGE,
            "2x + 4 = 10\n2x = 10 - 4",
            "2x + 4 = 10\n2x = 10 - 4",
            84.1,
            FrameOCRStatusEnum.SUCCESS,
            False,
            True,
            None,
            None,
        ),
        (
            "f_00005_a5",
            8.5,
            CandidateEventTypeEnum.VISUAL_CHANGE,
            "2x = 6\nx = 3",
            "2x = 6\nx = 3",
            88.4,
            FrameOCRStatusEnum.SUCCESS,
            True,
            True,
            "f_00006_a6",
            None,
        ),
        (
            "f_00006_a6",
            10.5,
            CandidateEventTypeEnum.PRE_TRANSITION,
            "2x = 6\nx = 3\n2x + 3 = 7",
            "2x = 6\nx = 3\n2x + 3 = 7",
            74.0,
            FrameOCRStatusEnum.LOW_CONFIDENCE,
            False,
            True,
            None,
            None,
        ),
        # Distinct equation with one changed digit (2x + 3 = 9 vs 2x + 3 = 7) BEFORE erasure
        (
            "f_00007_a7",
            14.0,
            CandidateEventTypeEnum.LOCALIZED_CHANGE,
            "2x + 3 = 9",
            "2x + 3 = 9",
            83.0,
            FrameOCRStatusEnum.SUCCESS,
            False,
            True,
            None,
            None,
        ),
        # Board erased -> Question 2 appears cleanly
        (
            "f_00008_b1",
            18.0,
            CandidateEventTypeEnum.POSSIBLE_ERASURE,
            "2. यदि किसी संख्या का 40%, 30 है तो वह संख्या ज्ञात करें।\nIf 40% of a number is 30, find the number.\n(a) 60\n(b) 75",
            "2. यदि किसी संख्या...\n(a) 60\n(b) 75",
            87.5,
            FrameOCRStatusEnum.SUCCESS,
            False,
            False,
            None,
            None,
        ),
        # Repeated unchanged board frame (should deduplicate cleanly)
        (
            "f_00009_b2",
            20.0,
            CandidateEventTypeEnum.PERIODIC_CHECKPOINT,
            "2. यदि किसी संख्या का 40%, 30 है तो वह संख्या ज्ञात करें।\nIf 40% of a number is 30, find the number.\n(a) 60\n(b) 75",
            "2. यदि किसी संख्या...\n(a) 60\n(b) 75",
            86.0,
            FrameOCRStatusEnum.SUCCESS,
            False,
            False,
            None,
            None,
        ),
        # Unreadable handwritten fraction requiring visual fallback crop
        (
            "f_00010_b3",
            26.0,
            CandidateEventTypeEnum.VISUAL_CHANGE,
            "",
            "",
            45.0,
            FrameOCRStatusEnum.LOW_CONFIDENCE,
            False,
            True,
            None,
            None,
        ),
    ]

    ext_frames: list[ExtractedFrameMetadata] = []
    ocr_results: list[FrameOCRResult] = []
    region = BoardRegionSchema(
        x=40, y=50, width=760, height=400, norm_x=0.05, norm_y=0.1, norm_width=0.9, norm_height=0.84
    )

    for seq, (fid, ts, ev, vtxt, rtxt, conf, st, obsc, math_flag, rec_from, corr_txt) in enumerate(frames_spec, start=1):
        # Create crisp synthetic board PNG image
        canvas = np.full((480, 840, 3), (24, 30, 38), dtype=np.uint8)
        cv2.rectangle(canvas, (30, 40), (810, 455), (0, 200, 90), 2)
        cv2.putText(canvas, f"Board Step {seq} @ {ts:.1f}s", (60, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        if math_flag:
            cv2.putText(canvas, f"2x + 3 = {7 if seq <= 6 else 9}", (60, 220), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (80, 220, 255), 2)
        frame_storage.save_frame_and_thumbnail(video_id, ext_run, fid, canvas, "png")

        # Save cleaned board & equation crop PNG
        proc_canvas = np.full((400, 760), 250, dtype=np.uint8)
        cv2.putText(proc_canvas, f"Step {seq}: Board Content", (40, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 20, 2)
        ocr_storage.save_processed_image(video_id, ocr_run, fid, proc_canvas)
        eq_url = None
        if math_flag:
            eq_crop = canvas[150:320, 40:640]
            ocr_storage.save_aux_image(video_id, ocr_run, fid, "equations", eq_crop)
            eq_url = f"/api/v1/video/{video_id}/ocr/results/{fid}/equation-crop?run_id={ocr_run}"

        if corr_txt is not None:
            ocr_storage.save_manual_correction(video_id, fid, corr_txt, "Verified step 1 manual edit")

        mm = int(ts // 60)
        ss = ts % 60
        fts = f"{mm:02d}:{ss:06.3f}"
        ext_frames.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=video_id,
                project_id="proj-phase6-rep",
                extraction_run_id=ext_run,
                sequence_number=seq,
                source_frame_number=seq * 30,
                timestamp_seconds=ts,
                formatted_timestamp=fts,
                width=840,
                height=480,
                image_format="png",
                image_size_bytes=20000,
                image_url=f"/api/v1/video/{video_id}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{video_id}/frames/{fid}/thumbnail?run_id={ext_run}",
                sharpness_score=400.0,
                brightness_score=90.0,
                contrast_score=60.0,
                exposure_status="balanced",
                visual_change_score=0.12 if seq in (1, 7, 8, 10) else 0.04,
                localized_change_score=0.08 if math_flag else 0.01,
                selection_reason="Representative test frame",
                candidate_event_type=ev,
                extraction_timestamp=datetime.now(timezone.utc),
            )
        )
        ocr_results.append(
            FrameOCRResult(
                project_id="proj-phase6-rep",
                video_id=video_id,
                frame_id=fid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=seq,
                timestamp_seconds=ts,
                formatted_timestamp=fts,
                original_image_url=f"/api/v1/video/{video_id}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{video_id}/frames/{fid}/thumbnail?run_id={ext_run}",
                processed_image_url=f"/api/v1/video/{video_id}/ocr/results/{fid}/processed-image?run_id={ocr_run}",
                equation_crop_url=eq_url,
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.BLACKBOARD,
                    board_region=region,
                    detection_confidence=0.92,
                    teacher_obscured_flag=obsc,
                    detection_note="Test board detection",
                ),
                raw_text=rtxt,
                validated_text=vtxt,
                ocr_confidence=conf,
                raw_ocr_confidence=conf,
                detected_language="mixed_eng_hin",
                processing_status=st,
                review_category=(
                    OCRReviewCategoryEnum.PARTIALLY_OBSTRUCTED
                    if obsc
                    else OCRReviewCategoryEnum.UNREADABLE_MATH
                    if st == FrameOCRStatusEnum.LOW_CONFIDENCE
                    else OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT
                ),
                math_detected=math_flag,
                math_review_required=(conf < 80.0 and math_flag),
                recovered_from_frame_id=rec_from,
                review_required=(conf < 80.0 or obsc),
                updated_at=datetime.now(timezone.utc),
            )
        )

    frame_summary = ExtractionSummarySchema(
        video_id=video_id,
        project_id="proj-phase6-rep",
        extraction_run_id=ext_run,
        original_duration_seconds=30.0,
        original_resolution="840x480",
        original_frame_rate=30.0,
        extraction_mode=ExtractionModeEnum.BALANCED,
        configured_sample_fps=2.0,
        output_format="png",
        analyzed_frame_count=len(ext_frames),
        selected_frame_count=len(ext_frames),
        redundant_frame_count=20,
        low_quality_candidate_count=0,
        potential_transition_count=2,
        possible_erasure_count=1,
        total_extraction_duration_seconds=1.5,
        generated_storage_bytes=100000,
        processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
    )
    frame_storage.save_manifest(video_id, ext_run, frame_summary, ext_frames)
    frame_storage.save_status(
        ExtractionJobStatusResponse(
            video_id=video_id,
            project_id="proj-phase6-rep",
            extraction_run_id=ext_run,
            extraction_mode=ExtractionModeEnum.BALANCED,
            status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            phase="Phase 4 (Completed)",
            progress_percent=100.0,
            total_duration_seconds=30.0,
            analyzed_frames=len(ext_frames),
            selected_frame_count=len(ext_frames),
            elapsed_seconds=1.5,
            current_activity="Completed",
            updated_at=datetime.now(timezone.utc),
            summary=frame_summary,
        )
    )

    ocr_summary = OCRSummarySchema(
        video_id=video_id,
        project_id="proj-phase6-rep",
        extraction_run_id=ext_run,
        ocr_run_id=ocr_run,
        ocr_engine="tesseract",
        ocr_engine_version="tesseract v5.5.3",
        languages_used="eng+hin",
        confidence_threshold=80.0,
        total_target_frames=len(ocr_results),
        processed_frames=len(ocr_results),
        successful_frames=8,
        low_confidence_frames=2,
        empty_text_frames=0,
        failed_frames=0,
        review_required_frames=3,
        average_confidence=80.0,
        total_duration_seconds=2.0,
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
    )
    ocr_storage.save_results(video_id, ocr_run, ocr_summary, ocr_results)
    ocr_storage.save_status(
        OCRJobStatusResponse(
            video_id=video_id,
            project_id="proj-phase6-rep",
            ocr_run_id=ocr_run,
            status=OCRJobStatusEnum.REVIEW_REQUIRED,
            phase="Phase 5 (OCR Completed · Review Required)",
            progress_percent=100.0,
            total_frames=len(ocr_results),
            processed_frames=len(ocr_results),
            successful_frames=8,
            failed_frames=0,
            low_confidence_frames=2,
            review_required_frames=3,
            elapsed_seconds=2.0,
            current_activity="Completed",
            updated_at=datetime.now(timezone.utc),
            summary=ocr_summary,
        )
    )
    return ocr_results


def test_math_signature_guard_never_collapses_distinct_equations() -> None:
    assert lines_semantically_equal("2x + 3 = 7", "2x + 3 = 7") is True
    assert lines_semantically_equal("2x + 3 = 7", "2x + 3 = 9") is False
    assert lines_semantically_equal("2x + 4 = 10", "2x = 10 - 4") is False
    assert lines_semantically_equal("x = 3", "x = 5") is False


def test_phase6_reconstruction_and_all_three_pdf_modes(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    _seed_representative_lecture(settings, "11111111-1111-4111-8111-111111111111")

    rec_svc = BoardReconstructionService(settings)
    doc = rec_svc.reconstruct("11111111-1111-4111-8111-111111111111")

    all_text = "\n".join(b.text_content for b in doc.blocks if b.text_content)
    # Chronology, manual correction priority, distinct equations, and erasure preservation checks
    assert "7200 = 2^5 × 3^2 × 5^2" in all_text
    assert "2x + 4 = 10" in all_text
    assert "2x = 10 - 4" in all_text
    assert "2x + 3 = 7" in all_text
    assert "2x + 3 = 9" in all_text
    assert "यदि किसी संख्या का 40%" in all_text
    assert doc.summary.manual_correction_blocks >= 1
    assert doc.summary.erasure_preserved_blocks >= 1
    assert doc.summary.deduplicated_frames >= 1
    assert any(
        b.image_ref_type == "equation_crop" and b.content_provenance == ContentProvenanceEnum.BOARD_IMAGE_FALLBACK
        for b in doc.blocks
    )
    assert any(b.block_type == NoteBlockTypeEnum.QUESTION for b in doc.blocks)

    # Render all 3 PDF modes + inspect pages, text searchability, and rasterized PNGs
    pdf_svc = PDFGenerationService(settings)
    storage = NotesStorageService(settings)
    for mode in (OutputModeEnum.BOARD_EXACT, OutputModeEnum.ORIGINAL_SNAPSHOT, OutputModeEnum.HYBRID):
        item = pdf_svc.generate_pdf(doc, output_mode=mode)
        pdf_path = storage.pdf_file_path(doc.video_id, item.pdf_job_id, mode.value, create=False)
        assert pdf_path.is_file()
        assert item.page_count >= 1
        assert item.file_size_bytes > 1000
        assert item.hindi_text_detected is True

        reader = PdfReader(str(pdf_path))
        assert len(reader.pages) == item.page_count
        extracted = "\n".join(p.extract_text() or "" for p in reader.pages)
        assert "BoardVerse AI" in extracted
        if mode != OutputModeEnum.ORIGINAL_SNAPSHOT:
            assert "7200" in extracted
            assert "2x + 3 = 9" in extracted

        # Verify visual rasterization succeeds cleanly on page 1
        pdoc = pdfium.PdfDocument(str(pdf_path))
        pil_page = pdoc[0].render(scale=1.5).to_pil()
        assert pil_page.width > 500 and pil_page.height > 700
        pdoc.close()


def test_phase6_api_staleness_youtube_guard_and_restart_recovery(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    _seed_representative_lecture(settings, "22222222-2222-4222-8222-222222222222")

    app.dependency_overrides[get_settings] = lambda: settings
    try:
        client = TestClient(app)

        # 1. Health reports Phase 6 + PDF engine availability
        h = client.get("/api/v1/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["phase"] in {"Phase 6", "Phase 7"}
        assert hdata["pdf_available"] is True
        assert hdata["devanagari_shaping"] is True

        # 2. YouTube unuploaded project ("unit 1") MUST reject PDF generation with exact message
        yt_fail = client.post("/api/v1/notes/project/yt-unlinked-unit1/pdf/generate", json={"output_mode": "hybrid"})
        assert yt_fail.status_code == 422
        assert yt_fail.json()["detail"] == "Video content and OCR results are required before PDF generation."

        # 3. Generate Hybrid PDF via API and wait briefly for background job completion
        gen = client.post(
            "/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/generate",
            json={"output_mode": "hybrid", "project_id": "proj-phase6-rep"},
        )
        assert gen.status_code == 202

        deadline = time.monotonic() + 20.0
        st_payload = None
        while time.monotonic() < deadline:
            r = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/status")
            assert r.status_code == 200
            st_payload = r.json()
            if st_payload["pdf_ready"]:
                break
            time.sleep(0.2)
        assert st_payload is not None and st_payload["pdf_ready"] is True
        assert st_payload["is_outdated"] is False

        # 4. Preview & Download PDF endpoints return actual application/pdf bytes
        prev = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/preview")
        assert prev.status_code == 200
        assert prev.headers["content-type"].startswith("application/pdf")
        assert prev.content[:5] == b"%PDF-"

        dl = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/download")
        assert dl.status_code == 200
        assert "attachment" in dl.headers.get("content-disposition", "")
        assert dl.content[:5] == b"%PDF-"

        # 5. Reconstructed notes & legacy /notes/{video_id} endpoint consistency
        rec_res = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/reconstructed")
        assert rec_res.status_code == 200
        assert rec_res.json()["total_blocks"] >= 4

        legacy_notes = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222")
        assert legacy_notes.status_code == 200
        assert legacy_notes.json()["pdf_ready"] is True

        # 6. Manual OCR correction after PDF marks existing PDF outdated cleanly without destroying PDF
        corr = client.put(
            "/api/v1/video/22222222-2222-4222-8222-222222222222/ocr/results/f_00001_a1/correction",
            json={
                "corrected_text": "1. 7200 के विषम गुणनखंडों की संख्या ज्ञात करें। (Verified)",
                "note": "Post-PDF edit",
            },
        )
        assert corr.status_code == 200

        stale_st = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/status")
        assert stale_st.status_code == 200
        assert stale_st.json()["is_outdated"] is True
        assert stale_st.json()["pdf_ready"] is True

        # Regenerate applies the latest manual correction
        regen = client.post(
            "/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/regenerate",
            json={"output_mode": "hybrid"},
        )
        assert regen.status_code == 202
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            r = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/status")
            if r.json()["pdf_ready"] and not r.json()["is_outdated"]:
                break
            time.sleep(0.2)
        assert client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/status").json()["is_outdated"] is False

        hist = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/history")
        assert hist.status_code == 200
        assert hist.json()["total_generated"] == 2

        ov = client.get("/api/v1/notes/overview")
        assert ov.status_code == 200
        assert ov.json()["total_pdfs_generated"] >= 2

        # 7. Path traversal rejection
        trav = client.get("/api/v1/notes/22222222-2222-4222-8222-222222222222/pdf/preview?pdf_id=../../secret")
        assert trav.status_code == 400

        # 8. Simulated restart mid-job recovers safely to interrupted
        storage = NotesStorageService(settings)
        storage.save_pdf_status(
            PDFJobStatusResponse(
                video_id="22222222-2222-4222-8222-222222222222",
                pdf_job_id="crashed_job",
                output_mode=OutputModeEnum.HYBRID,
                status=NotesJobStageEnum.GENERATING_PDF,
                phase="Generating PDF",
                progress_percent=65.0,
                current_activity="Generating...",
                updated_at=datetime.now(timezone.utc),
            )
        )
        # Clear history temporarily or verify status transition directly via storage + job service
        from app.services.notes_job_service import NotesJobService

        recov = NotesJobService(settings)._recover_if_interrupted_pdf("22222222-2222-4222-8222-222222222222")
        assert recov is not None and recov.status == NotesJobStageEnum.INTERRUPTED
    finally:
        app.dependency_overrides.clear()


def test_phase6_1_garble_filtering_unobscured_preference_and_clean_student_pdf(tmp_path: Path) -> None:
    """
    Phase 6.1 regression guard:
    - Corrupted mixed-script / garbled OCR lines never appear in student PDFs.
    - Unobscured neighboring frames are preferred over teacher-occluded frames.
    - Clipped equation crops upgrade cleanly to full board_region view.
    - Student PDFs omit technical frame IDs, OCR confidence percentages, and debug counts.
    """
    settings = _make_settings(tmp_path)
    vid = "33333333-3333-4333-8333-333333333333"
    _seed_representative_lecture(settings, vid)

    # Add an occluded garbled frame + an unobscured clean neighbor in a new section (Q3)
    ext_run = "ext_run_rep12"
    ocr_run = "ocr_run_rep12"
    frame_storage = FrameStorageService(settings)
    ocr_storage = OCRStorageService(settings)
    _, ext_frames = frame_storage.load_manifest(vid)
    ocr_summary, ocr_results = ocr_storage.load_results(vid)
    assert ocr_summary is not None

    region = BoardRegionSchema(
        x=40, y=50, width=760, height=400, norm_x=0.05, norm_y=0.1, norm_width=0.9, norm_height=0.84
    )
    extra_specs = [
        (
            "f_00011_c1",
            32.0,
            "3. 12 आदमी 9 घंटे प्रतिदिन कार्य करके किसी कार्य का 40%, 30 दिन में पूरा करते हैं।\n"
            "12 men working 9 hours a day complete 40% of a work in 30 days.\n"
            "12४0/3० ७५७४७ किHलने दिन में कार्य को पूरा करेंगे?\n"
            "(a) 50 days/fer\n"
            "53 =9 -mplete the work\n"
            "4. feet cat का ३/4 भाग पानी से भरा हुआ है।",
            True,
            0.22,
        ),
        (
            "f_00012_c2",
            36.0,
            "3. 12 आदमी 9 घंटे प्रतिदिन कार्य करके किसी कार्य का 40%, 30 दिन में पूरा करते हैं।\n"
            "12 men working 9 hours a day complete 40% of a work in 30 days.",
            False,
            0.0,
        ),
    ]
    for idx, (fid, ts, txt, obsc, occ_ratio) in enumerate(extra_specs, start=11):
        canvas = np.full((480, 840, 3), (24, 30, 38), dtype=np.uint8)
        cv2.putText(canvas, f"Q3 Clear={not obsc}", (60, 150), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
        frame_storage.save_frame_and_thumbnail(vid, ext_run, fid, canvas, "png")
        proc = np.full((400, 760), 250, dtype=np.uint8)
        ocr_storage.save_processed_image(vid, ocr_run, fid, proc)
        # Small/clipped equation crop that should NOT replace full board in PDF
        tiny_crop = canvas[100:210, 60:260]
        ocr_storage.save_aux_image(vid, ocr_run, fid, "equations", tiny_crop)
        ext_frames.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=vid,
                project_id="proj-phase6-rep",
                extraction_run_id=ext_run,
                sequence_number=idx,
                source_frame_number=idx * 30,
                timestamp_seconds=ts,
                formatted_timestamp=f"00:{ts:06.3f}",
                width=840,
                height=480,
                image_format="png",
                image_size_bytes=20000,
                image_url=f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{vid}/frames/{fid}/thumbnail?run_id={ext_run}",
                sharpness_score=400.0,
                brightness_score=90.0,
                contrast_score=60.0,
                exposure_status="balanced",
                visual_change_score=0.15 if idx == 11 else 0.05,
                localized_change_score=0.05,
                selection_reason="Phase 6.1 test frame",
                candidate_event_type=CandidateEventTypeEnum.POSSIBLE_ERASURE if idx == 11 else CandidateEventTypeEnum.VISUAL_CHANGE,
                extraction_timestamp=datetime.now(timezone.utc),
            )
        )
        ocr_results.append(
            FrameOCRResult(
                project_id="proj-phase6-rep",
                video_id=vid,
                frame_id=fid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=idx,
                timestamp_seconds=ts,
                formatted_timestamp=f"00:{ts:06.3f}",
                original_image_url=f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{vid}/frames/{fid}/thumbnail?run_id={ext_run}",
                processed_image_url=f"/api/v1/video/{vid}/ocr/results/{fid}/processed-image?run_id={ocr_run}",
                equation_crop_url=f"/api/v1/video/{vid}/ocr/results/{fid}/equation-crop?run_id={ocr_run}",
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.BLACKBOARD,
                    board_region=region,
                    detection_confidence=0.92,
                    teacher_obscured_flag=obsc,
                    occlusion_ratio=occ_ratio,
                    detection_note="Phase 6.1 test",
                ),
                raw_text=txt,
                validated_text=txt,
                ocr_confidence=82.0,
                raw_ocr_confidence=82.0,
                detected_language="mixed_eng_hin",
                processing_status=FrameOCRStatusEnum.SUCCESS,
                review_category=OCRReviewCategoryEnum.PARTIALLY_OBSTRUCTED if obsc else OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
                math_detected=True,
                math_review_required=True,
                review_required=obsc,
                updated_at=datetime.now(timezone.utc),
            )
        )

    fsum, _ = frame_storage.load_manifest(vid)
    assert fsum is not None
    frame_storage.save_manifest(vid, ext_run, fsum, ext_frames)
    ocr_storage.save_results(vid, ocr_run, ocr_summary, ocr_results)

    doc = BoardReconstructionService(settings).reconstruct(vid)
    q3_blocks = [b for b in doc.blocks if "12 आदमी 9 घंटे" in b.text_content or b.source_frame_id == "f_00012_c2"]
    assert q3_blocks
    assert all(b.source_frame_id != "f_00011_c1" for b in q3_blocks)
    joined_text = "\n".join(b.text_content for b in doc.blocks)
    assert "किHलने" not in joined_text
    assert "days/fer" not in joined_text
    assert "53 =9 -mplete" not in joined_text
    assert "feet cat" not in joined_text

    pdf_svc = PDFGenerationService(settings)
    storage = NotesStorageService(settings)
    for mode in (OutputModeEnum.BOARD_EXACT, OutputModeEnum.ORIGINAL_SNAPSHOT, OutputModeEnum.HYBRID):
        item = pdf_svc.generate_pdf(doc, output_mode=mode)
        p = storage.pdf_file_path(vid, item.pdf_job_id, mode.value, create=False)
        extracted = "\n".join(page.extract_text() or "" for page in PdfReader(str(p)).pages)
        assert "BoardVerse AI" in extracted
        assert "Frame f_" not in extracted
        assert "Review Required (" not in extracted
        assert "Manual Corrections:" not in extracted
        assert "किHलने" not in extracted
        assert "feet cat" not in extracted


def test_phase6_2_teacher_composite_recovery_and_unrecoverable_flag() -> None:
    svc = BoardCompositeService()

    def _make_board(occlude_left: bool = False, occlude_all: bool = False) -> np.ndarray:
        img = np.full((240, 420, 3), (32, 30, 28), dtype=np.uint8)
        cv2.putText(img, "7200 = 2^5 x 3^2", (170, 95), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 230, 240), 2)
        if occlude_left:
            # Border-anchored white shirt + skin patch on left side
            cv2.rectangle(img, (0, 120), (88, 240), (235, 235, 235), -1)
            cv2.circle(img, (44, 92), 28, (125, 165, 210), -1)  # YCrCb skin tone
        if occlude_all:
            cv2.rectangle(img, (280, 100), (420, 240), (230, 230, 230), -1)
            cv2.circle(img, (345, 75), 28, (125, 165, 210), -1)
        return img

    sec_items = [
        {"frame_id": "f_1", "sequence_number": 1},
        {"frame_id": "f_2", "sequence_number": 2},
        {"frame_id": "f_3", "sequence_number": 3},
        {"frame_id": "f_4", "sequence_number": 4},
    ]
    frames = {
        "f_1": _make_board(occlude_left=False),
        "f_2": _make_board(occlude_left=False),
        "f_3": _make_board(occlude_left=False),
        "f_4": _make_board(occlude_left=True),
    }

    res = svc.recover_clean_composite(sec_items, sec_items[-1], lambda d: frames[d["frame_id"]])
    assert res is not None
    assert res.foreground_ratio >= 0.04
    assert res.unrecovered_ratio < 0.01
    assert not res.needs_review
    # Left area where white shirt stood must now be restored dark slate (~30,30,30)
    assert float(np.mean(res.image_bgr[140:210, 15:65])) < 60.0
    # Right-side yellow chalk text must remain preserved
    assert float(np.max(res.image_bgr[70:115, 165:395])) > 180.0

    perm_frames = {fid: _make_board(occlude_left=False, occlude_all=True) for fid in ("f_1", "f_2", "f_3", "f_4")}
    res_perm = svc.recover_clean_composite(sec_items, sec_items[-1], lambda d: perm_frames[d["frame_id"]])
    assert res_perm is not None
    assert res_perm.needs_review
    assert res_perm.unrecovered_ratio >= 0.015


def test_phase6_2_printed_fusion_and_fraction_evidence(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    storage = NotesStorageService(settings)
    cp = storage.clean_board_path("22222222-2222-4222-8222-222222222222", "f_00010_abc", create=True)
    assert storage.base_dir.resolve() in cp.resolve().parents

    ocr_lines = [
        "4. किसी टंकी का 374 भाग पानी से भरा हुआ है।",
        "The capacity of the tank is",
    ]
    printed_lines = [
        "4. किसी टंकी का 3/4 भाग पानी से भरा हुआ है।",
        "The capacity of the tank is",
        "(a) 36 litres/लीटर",
        "(b) 42 litres/लीटर",
        "(c) 40 litres/लीटर",
        "(d) 38 litres/लीटर",
    ]
    fused = fuse_printed_lines_with_ocr(ocr_lines, printed_lines, manual_corrected=False)
    assert fused[0] == "4. किसी टंकी का 3/4 भाग पानी से भरा हुआ है।"
    assert "(a) 36 litres/लीटर" in fused
    assert "(d) 38 litres/लीटर" in fused

    manual_lines = ["Manual user text 374 kept verbatim"]
    assert fuse_printed_lines_with_ocr(manual_lines, printed_lines, manual_corrected=True) == manual_lines


def test_phase6_2_pdf_uses_clean_composite_and_skips_redundant_initial_snapshot(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    vid = "33333333-3333-4333-8333-333333333333"
    ext_run = "ext-62"
    ocr_run = "ocr-62"
    frame_storage = FrameStorageService(settings)
    storage = NotesStorageService(settings)

    orig_dir = frame_storage.run_dir(vid, ext_run, create=True) / "originals"
    orig_dir.mkdir(parents=True, exist_ok=True)
    # Noisy original frames with bright overlay
    for fid in ("f_init", "f_final"):
        im = np.full((360, 640, 3), (220, 40, 40), dtype=np.uint8)
        cv2.imwrite(str(orig_dir / f"{fid}.png"), im)

    # Clean recovered composite saved for f_final
    clean_img = np.full((360, 640, 3), (28, 28, 32), dtype=np.uint8)
    cv2.putText(clean_img, "Clean Board Composite", (90, 180), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
    clean_p = storage.clean_board_path(vid, "f_final", create=True)
    cv2.imwrite(str(clean_p), clean_img)

    b1 = ReconstructedBoardBlockSchema(
        block_id="blk_1",
        project_id="proj-62",
        video_id=vid,
        source_type="file",
        sequence_number=1,
        block_type=NoteBlockTypeEnum.QUESTION,
        state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
        content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
        source_frame_id="f_init",
        timestamp_seconds=1.0,
        formatted_timestamp="00:00:01",
        text_content="3. Clean bilingual problem statement",
        reconstruction_version="6.2",
    )
    b2 = ReconstructedBoardBlockSchema(
        block_id="blk_2",
        project_id="proj-62",
        video_id=vid,
        source_type="file",
        sequence_number=2,
        block_type=NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
        state_change_type=BoardStateChangeTypeEnum.PRE_ERASURE_PRESERVED,
        content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
        source_frame_id="f_final",
        timestamp_seconds=15.0,
        formatted_timestamp="00:00:15",
        image_ref_type="original_frame",
        image_url=f"/api/v1/video/{vid}/frames/f_final/image?run_id={ext_run}",
        fallback_image_url=f"/api/v1/video/{vid}/frames/f_final/image?run_id={ext_run}",
        erasure_preserved=True,
        reconstruction_version="6.2",
    )
    doc = ReconstructedNotesResponse(
        project_id="proj-62",
        video_id=vid,
        project_title="Phase 6.2 Snapshot Test",
        source_type="file",
        source_attribution="test.mp4",
        summary=ReconstructionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            total_frames_processed=2,
            total_blocks=2,
            source_content_version="ver-62",
            generated_at=datetime.now(timezone.utc),
        ),
        blocks=[b1, b2],
        reconstruction_version="6.2",
        source_content_version="ver-62",
    )

    pdf_svc = PDFGenerationService(settings)
    snap_item = pdf_svc.generate_pdf(doc, output_mode=OutputModeEnum.ORIGINAL_SNAPSHOT)
    snap_path = storage.pdf_file_path(vid, snap_item.pdf_job_id, OutputModeEnum.ORIGINAL_SNAPSHOT.value, create=False)
    reader = PdfReader(str(snap_path))
    assert len(reader.pages) == 1
    assert snap_item.page_count == 1
    # Verify rendered PDF page contains the dark slate clean composite (not bright blue original)
    pdf_doc = pdfium.PdfDocument(str(snap_path))
    page_arr = np.array(pdf_doc[0].render(scale=1.0).to_pil().convert("RGB"))
    # Board image sits roughly in mid-page; check no pure-blue (40,40,220 RGB -> 220 red / 40 blue) noise dominates
    assert int(np.count_nonzero((page_arr[:, :, 0] < 60) & (page_arr[:, :, 1] < 60) & (page_arr[:, :, 2] > 180))) == 0


def test_phase7_board_only_incomplete_option_recovery_and_coverage_report(tmp_path: Path) -> None:
    """Verify non-voice Phase 7 improvements remain active: incomplete MCQ recovery, coverage report, and strictly 3 PDF modes."""
    assert {m.value for m in OutputModeEnum} == {"board-exact", "original-snapshot", "hybrid"}

    settings = _make_settings(tmp_path)
    video_id = "70000006-0000-4000-8000-000000000006"
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    settings.output_path.mkdir(parents=True, exist_ok=True)
    dummy_mp4 = settings.upload_path / f"{video_id}.mp4"
    dummy_mp4.write_bytes(b"\x00" * 64)
    meta = {
        "video_id": video_id,
        "original_filename": dummy_mp4.name,
        "stored_filename": dummy_mp4.name,
        "file_size_bytes": 64,
        "duration_seconds": 15.0,
        "width": 640,
        "height": 320,
        "resolution": "640x320",
        "frame_rate": 25.0,
        "frame_rate_raw": "25/1",
        "video_codec": "h264",
        "audio_codec": None,
        "pixel_format": "yuv420p",
        "file_format": "mp4",
        "output_mode": "hybrid",
        "quality": "balanced",
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "processing_status": "preparation_completed",
        "prepared_available": False,
    }
    (settings.upload_path / f"{video_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (settings.output_path / "projects_store.json").write_text(
        json.dumps({"projects": [{"id": "proj-v7", "title": "MCQ Recovery Test", "subject": "Mathematics", "sourceType": "file", "backendVideoId": video_id}]}),
        encoding="utf-8",
    )

    frame_storage = FrameStorageService(settings)
    ocr_storage = OCRStorageService(settings)
    ext_run = "ext-p62"
    ocr_run = "ocr-p62"
    region = BoardRegionSchema(x=0, y=0, width=640, height=320, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0)

    frames = []
    ocr_list = []
    texts = [
        "Q.3 A and B complete work.\n(a) 48 days\n(b) 50 days\n374 part done",
        "Q.3 A and B complete work.\n(a) 48 days\n(b) 50 days\n(c) 54 days\n(d) 60 days\n3/4 part done",
    ]
    for idx, txt in enumerate(texts, start=1):
        fid = f"frame_{idx:04d}"
        img = np.full((320, 640, 3), 248, dtype=np.uint8)
        cv2.putText(img, f"Slide {idx}", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (20, 20, 20), 2)
        frame_storage.save_frame_and_thumbnail(video_id, ext_run, fid, img, "png")
        ocr_storage.save_processed_image(video_id, ocr_run, fid, cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        frames.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=video_id,
                project_id="proj-v7",
                extraction_run_id=ext_run,
                sequence_number=idx,
                source_frame_number=idx * 25,
                timestamp_seconds=float(idx * 5),
                formatted_timestamp=f"00:{idx * 5:02d}.000",
                width=640,
                height=320,
                image_format="png",
                image_size_bytes=5000,
                image_url=f"/api/v1/video/{video_id}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{video_id}/frames/{fid}/thumbnail?run_id={ext_run}",
                sharpness_score=90.0,
                brightness_score=90.0,
                contrast_score=80.0,
                exposure_status="balanced",
                visual_change_score=0.4,
                localized_change_score=0.2,
                selection_reason="Slide state",
                candidate_event_type=CandidateEventTypeEnum.VISUAL_CHANGE,
                extraction_timestamp=datetime.now(timezone.utc),
            )
        )
        ocr_list.append(
            FrameOCRResult(
                project_id="proj-v7",
                video_id=video_id,
                frame_id=fid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=idx,
                timestamp_seconds=float(idx * 5),
                formatted_timestamp=f"00:{idx * 5:02d}.000",
                original_image_url=f"/api/v1/video/{video_id}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{video_id}/frames/{fid}/thumbnail?run_id={ext_run}",
                processed_image_url=f"/api/v1/video/{video_id}/ocr/results/{fid}/processed-image?run_id={ocr_run}",
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                    board_region=region,
                    detection_confidence=0.95,
                    teacher_obscured_flag=False,
                    detection_note="Clean",
                ),
                raw_text=txt,
                validated_text=txt,
                ocr_confidence=88.0 + idx * 2,
                raw_ocr_confidence=88.0 + idx * 2,
                detected_language="en",
                processing_status=FrameOCRStatusEnum.SUCCESS,
                review_category=OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
                math_detected=True,
                math_review_required=False,
                review_required=False,
                updated_at=datetime.now(timezone.utc),
            )
        )

    frame_storage.save_manifest(
        video_id,
        ext_run,
        ExtractionSummarySchema(
            video_id=video_id,
            project_id="proj-v7",
            extraction_run_id=ext_run,
            original_duration_seconds=15.0,
            original_resolution="640x320",
            original_frame_rate=25.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=1.0,
            output_format="png",
            analyzed_frame_count=10,
            selected_frame_count=2,
            redundant_frame_count=8,
            low_quality_candidate_count=0,
            potential_transition_count=1,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.3,
            generated_storage_bytes=4096,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
        ),
        frames,
    )
    ocr_storage.save_results(
        video_id,
        ocr_run,
        OCRSummarySchema(
            video_id=video_id,
            project_id="proj-v7",
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            ocr_engine="tesseract",
            ocr_engine_version="tesseract v5.5.3",
            languages_used="eng+hin",
            confidence_threshold=80.0,
            total_target_frames=2,
            processed_frames=2,
            successful_frames=2,
            low_confidence_frames=0,
            empty_text_frames=0,
            failed_frames=0,
            review_required_frames=0,
            average_confidence=91.0,
            total_duration_seconds=0.3,
            started_at=datetime.now(timezone.utc),
            completed_at=datetime.now(timezone.utc),
        ),
        ocr_list,
    )

    rec = BoardReconstructionService(settings).reconstruct(video_id)
    all_text = "\n".join(b.text_content for b in rec.blocks)
    assert "(c) 54 days" in all_text
    assert "(d) 60 days" in all_text
    assert len(rec.frame_coverage_report) == 2
    assert NotesStorageService(settings).coverage_report_path(video_id).is_file()

    # Confirm voice API endpoints are permanently absent
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        client = TestClient(app)
        assert client.get("/api/v1/voice/overview").status_code == 404
        assert client.post(f"/api/v1/voice/{video_id}/transcribe", json={}).status_code == 404
    finally:
        app.dependency_overrides.clear()


