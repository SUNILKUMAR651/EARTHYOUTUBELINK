import sys
from pathlib import Path

from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.schemas.video_schema import OutputModeEnum
from app.services.notes_storage_service import NotesStorageService
from app.services.pdf_generation_service import PDFGenerationService
from app.services.vision_notes_service import VisionNotesService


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
    )


def test_vision_json_cleaning_merging_and_text_only_qa_pdf(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    raw = VisionNotesService._extract_json_object(
        '```json\n{"slide_type":"question","question_number":1,"question_hindi":"सुमन की एक महीने की आय...","options":["(a) 20%"]}\n```'
    )
    assert raw["slide_type"] == "question"

    preview_item = VisionNotesService._clean_item(
        {
            "slide_type": "question",
            "question_number": 1,
            "question_hindi": "सुमन की एक महीने की आय, मीरा की आय का पांच-सातवां (Five-sevenths) हिस्सा है।",
            "question_english": "Suman's earnings in a month are five-sevenths of Meera's.",
            "options": ["(a) 20%", "(b) 37.5%", "(c) 35.5%", "(d) 25%"],
            "marked_answer": "",
            "teacher_solution_steps": [],
            "exam_tag": "RRB JE 20/02/2026 (Shift-02)",
        }
    )
    preview_item.update({"source_frame_id": "f_01", "image_url": "/x/1", "timestamp_seconds": 20.0, "formatted_timestamp": "00:20.000"})

    solved_item = VisionNotesService._clean_item(
        {
            "slide_type": "question",
            "question_number": 1,
            "question_hindi": "सुमन की एक महीने की आय, मीरा की आय का पांच-सातवां (Five-sevenths) हिस्सा है। अगले महीने, मीरा की आय, सुमन की पिछले महीने की आय का पांच-आठवां हिस्सा हो जाती है। मीरा की वर्तमान आय, सुमन की वर्तमान आय से कितने प्रतिशत कम है?",
            "question_english": "Suman's earnings in a month are five-sevenths of Meera's. In the next month, Meera's earnings become five-eighths of Suman's previous month earnings. By what percent are Meera's current earnings less than Suman's current earnings?",
            "options": ["(a) 20%", "(b) 37.5%", "(c) 35.5%", "(d) 25%"],
            "marked_answer": "(b) 37.5%",
            "teacher_solution_steps": [
                {"step": "Meera = 56", "formula": "LCM of 7 & 8 = 56"},
                {"step": "Suman = 56 × 5/7 = 40", "formula": "5/7 of Meera"},
                {"step": "Meera' = 40 × 5/8 = 25", "formula": "5/8 of Suman"},
                {"step": "% less = (15 / 40) × 100% = 37.5%", "formula": "% = Diff / Base × 100%"},
            ],
            "formulas_used": ["% less = (Difference / Base) × 100%"],
            "board_analysis": ["Always assume base as LCM of denominators (7 & 8 → 56) to avoid fractions."],
            "exam_tag": "RRB JE 20/02/2026 (Shift-02)",
        }
    )
    solved_item.update({"source_frame_id": "f_02", "image_url": "/x/2", "timestamp_seconds": 150.0, "formatted_timestamp": "02:30.000"})

    merged = VisionNotesService._merge_question_entries(preview_item, solved_item)
    assert len(merged["teacher_solution_steps"]) == 4
    assert merged["marked_answer"] == "(b) 37.5%"

    title_item = VisionNotesService._clean_item(
        {"slide_type": "title", "concept_heading": "प्रतिशतता · PERCENTAGE"}
    )
    notes_item = VisionNotesService._clean_item(
        {
            "slide_type": "notes",
            "concept_heading": "Important Ratio & Percentage Rules (Board Notes)",
            "concept_lines": [
                "• Successive percentage change reduces base step-by-step.",
                "• Marked Price vs Cost Price links profit% and discount% directly.",
            ],
            "formulas_used": ["MP / CP = (100 + P%) / (100 - D%)"],
            "board_analysis": ["Shortcut saves 40 seconds in exam calculations."],
        }
    )
    q2_item = VisionNotesService._clean_item(
        {
            "slide_type": "question",
            "question_number": 2,
            "question_hindi": "दो उम्मीदवारों के बीच एक चुनाव में, 86% पंजीकृत मतदाताओं ने मतदान किया और 6% मत अवैध पाए गए।",
            "question_english": "In an election between two candidates, 86% of the registered voters cast their votes and 6% of the votes polled were found invalid.",
            "options": ["(a) 1562400", "(b) 1562500", "(c) 1562800", "(d) 1562200"],
            "marked_answer": "(b) 1562500",
            "teacher_solution_steps": [
                {"step": "(x × 86/100 × 94/100) × 16/100 = 202100", "formula": "Valid = Polled × 94%; Diff = 58% - 42%"},
                {"step": "x = 1562500", "formula": "Registered Voters"},
            ],
            "exam_tag": "RRB JE 19/02/2026 (Shift-02)",
        }
    )

    doc = VisionNotesService.entries_to_reconstructed_notes(
        entries=[title_item, notes_item, merged, q2_item],
        video_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        project_id="proj-vision-test",
        project_title="RRB NTPC 2026 Maths Sample",
        subject="Mathematics",
        source_type="file",
        source_attribution="sample_lecture.mp4",
        extraction_run_id="ext_v",
        ocr_run_id="ocr_v",
        source_content_version="ver_v1",
        total_input_frames=10,
    )
    item = PDFGenerationService(settings).generate_pdf(doc, output_mode=OutputModeEnum.BOARD_EXACT)
    pdf_path = NotesStorageService(settings).pdf_file_path(doc.video_id, item.pdf_job_id, OutputModeEnum.BOARD_EXACT.value, create=False)
    assert pdf_path.is_file()
    assert item.hindi_text_detected is True
    assert item.quality_gate_passed is True
    assert item.page_count in (1, 2)

    reader = PdfReader(str(pdf_path))
    # Board Exact Vision Q&A PDF must be pure text (zero embedded board images!)
    for page in reader.pages:
        assert len(page.images) == 0
    full_text = "\n".join(p.extract_text() or "" for p in reader.pages)
    assert "Question 1" in full_text
    assert "Question 2" in full_text
    assert "Suman's earnings in a month" in full_text
    assert "Meera = 56" in full_text
    assert "Final Answer: (b) 37.5%" in full_text
    assert "Solution (Teacher's Board Steps)" in full_text
    assert "(Formula / Rule Used)" in full_text
    assert "(LCM of 7 & 8 = 56)" in full_text
    assert "(% = Diff / Base × 100%)" in full_text
    assert "MP / CP = (100 + P%) / (100 - D%)" in full_text
    assert "1562500" in full_text


def test_fast_upload_prep_and_vision_direct_without_ocr(tmp_path: Path) -> None:
    import json
    import time
    from datetime import datetime, timezone

    import cv2
    import numpy as np

    from app.schemas.frame_schema import (
        CandidateEventTypeEnum,
        ExtractedFrameMetadata,
        ExtractionJobStatusEnum,
        ExtractionJobStatusResponse,
        ExtractionModeEnum,
        ExtractionSummarySchema,
    )
    from app.services.board_reconstruction_service import BoardReconstructionService
    from app.services.ffmpeg_service import FFmpegService
    from app.services.frame_storage_service import FrameStorageService
    from app.services.notes_job_service import NotesJobService

    # 1. Default frame format is fast JPEG (not slow full-res PNG)
    base_cfg = Settings()
    assert base_cfg.frame_output_format == "jpg"
    assert base_cfg.frame_jpeg_quality == 92

    # 2. Readable non-H.264/non-MP4 (.mp4 mp4v or .mkv) skips slow full re-encode
    s_vision = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        notes_storage_path=str(tmp_path / "outputs" / "notes"),
        fonts_cache_path=str(tmp_path / "assets" / "fonts"),
        notes_min_free_disk_mb=1,
        gemini_api_key="test-fake-key-for-routing-only",
        openai_api_key="",
    )
    s_offline = s_vision.model_copy(update={"gemini_api_key": "", "openai_api_key": ""})

    vid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    sample_mp4 = s_vision.upload_path / f"{vid}.mp4"
    writer = cv2.VideoWriter(str(sample_mp4), cv2.VideoWriter_fourcc(*"mp4v"), 5.0, (640, 360))
    assert writer.isOpened()
    frame = np.full((360, 640, 3), 245, dtype=np.uint8)
    cv2.putText(frame, "1. 2x + 4 = 10 => x = 3", (40, 180), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (10, 10, 10), 3)
    for _ in range(10):
        writer.write(frame)
    writer.release()

    ffmpeg_svc = FFmpegService(s_vision)
    meta = ffmpeg_svc.extract_and_validate_metadata(sample_mp4)
    t0 = time.monotonic()
    prepared_available, prep_note = ffmpeg_svc.prepare_video_for_processing(sample_mp4, vid, meta)
    assert time.monotonic() - t0 < 10.0
    assert prepared_available is False
    assert "without slow re-encoding" in prep_note

    # 3. Vision fast-path resolves directly from Phase 4 manifest.json with zero OCR run;
    #    offline mode still returns None (keeps strict HTTP 422 guard intact).
    (s_vision.upload_path / f"{vid}.meta.json").write_text(
        json.dumps(
            {
                "video_id": vid,
                "original_filename": "fast.mp4",
                "stored_filename": f"{vid}.mp4",
                "file_size_bytes": sample_mp4.stat().st_size,
                "duration_seconds": meta.duration_seconds,
                "width": meta.width,
                "height": meta.height,
                "resolution": meta.resolution,
                "frame_rate": meta.frame_rate,
                "frame_rate_raw": meta.frame_rate_raw,
                "video_codec": meta.video_codec,
                "audio_codec": None,
                "pixel_format": meta.pixel_format,
                "file_format": meta.file_format,
                "output_mode": "board-exact",
                "quality": "balanced",
                "uploaded_at": datetime.now(timezone.utc).isoformat(),
                "processing_status": "preparation_completed",
                "prepared_available": False,
            }
        ),
        encoding="utf-8",
    )

    f_store = FrameStorageService(s_vision)
    ext_run = "ext_fast_01"
    f_id = "f_00001_abcd1234"
    f_bytes, fw, fh, f_fmt = f_store.save_frame_and_thumbnail(vid, ext_run, f_id, frame, output_format="jpg")
    assert f_fmt == "jpg"
    now = datetime.now(timezone.utc)
    f_meta = ExtractedFrameMetadata(
        frame_id=f_id,
        video_id=vid,
        extraction_run_id=ext_run,
        sequence_number=1,
        source_frame_number=1,
        timestamp_seconds=0.2,
        formatted_timestamp="00:00.200",
        width=fw,
        height=fh,
        image_format=f_fmt,
        image_size_bytes=f_bytes,
        image_url=f"/api/v1/video/{vid}/frames/{f_id}/image?run_id={ext_run}",
        thumbnail_url=f"/api/v1/video/{vid}/frames/{f_id}/thumbnail?run_id={ext_run}",
        sharpness_score=200.0,
        brightness_score=230.0,
        contrast_score=40.0,
        exposure_status="well_exposed",
        visual_change_score=1.0,
        localized_change_score=1.0,
        is_low_quality=False,
        candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
        selection_reason="initial",
        extraction_timestamp=now,
    )
    f_sum = ExtractionSummarySchema(
        video_id=vid,
        extraction_run_id=ext_run,
        original_duration_seconds=meta.duration_seconds,
        original_resolution=meta.resolution,
        original_frame_rate=meta.frame_rate,
        extraction_mode=ExtractionModeEnum.BALANCED,
        configured_sample_fps=2.0,
        output_format="jpg",
        analyzed_frame_count=5,
        selected_frame_count=1,
        redundant_frame_count=4,
        low_quality_candidate_count=0,
        potential_transition_count=0,
        possible_erasure_count=0,
        generated_storage_bytes=f_bytes,
        total_extraction_duration_seconds=0.2,
        processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
        started_at=now,
        completed_at=now,
    )
    f_store.save_manifest(vid, ext_run, f_sum, [f_meta])
    f_store.save_status(
        ExtractionJobStatusResponse(
            video_id=vid,
            extraction_run_id=ext_run,
            status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            phase="Phase 4 (Frame Extraction Completed)",
            progress_percent=100,
            current_activity="done",
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            analyzed_frame_count=5,
            selected_frame_count=1,
            redundant_frame_count=4,
            summary=f_sum,
            updated_at=now,
            completed_at=now,
        )
    )

    assert NotesJobService(s_offline)._resolve_live_version_info(vid) is None
    info = NotesJobService(s_vision)._resolve_live_version_info(vid)
    assert info is not None
    assert info[0] == ext_run and info[1] == "vision_direct"

    vis_doc = BoardReconstructionService(s_vision).build_fast_visual_notes(vid)
    assert vis_doc.summary.ocr_run_id == "vision_direct"
    assert vis_doc.total_blocks == 1
    assert vis_doc.blocks[0].image_url == f_meta.image_url
