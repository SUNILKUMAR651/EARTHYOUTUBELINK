import sys
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.schemas.notes_schema import (
    BoardStateChangeTypeEnum,
    ContentProvenanceEnum,
    NoteBlockTypeEnum,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
    ReconstructionSummarySchema,
)
from app.schemas.video_schema import OutputModeEnum
from app.services.board_composite_service import BoardCompositeService, fuse_printed_lines_with_ocr
from app.services.board_reconstruction_service import _clean_line_text
from app.services.notes_storage_service import NotesStorageService
from app.services.pdf_generation_service import PDFGenerationService
from app.utils.devanagari_utils import (
    detect_uncertain_hindi_tokens,
    heal_broken_hindi_spaces_from_reference,
    normalize_devanagari_text,
)


def _settings(tmp_path: Path) -> Settings:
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


def test_phase8_1_highlighted_boxed_and_underlined_mcq_recovery(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    svc = BoardCompositeService(s.tesseract_path)

    # Dark board synthetic slide with printed English MCQ options, yellow highlight box around (c),
    # and underline beneath (b), matching classroom board geometry cleanly without hardcoding text.
    board = np.full((360, 820, 3), (48, 36, 38), dtype=np.uint8)
    lines = [
        ("1. Solve the fraction 3/4 + 2^5 = ?", 55, (235, 240, 245)),
        ("(a) 15 units", 120, (120, 235, 130)),
        ("(b) 25 units", 165, (120, 235, 130)),
        ("(c) 35 units", 210, (100, 245, 250)),
        ("(d) 45 units", 255, (120, 235, 130)),
    ]
    for txt, y, col in lines:
        cv2.putText(board, txt, (290, y), cv2.FONT_HERSHEY_SIMPLEX, 0.72, col, 2, cv2.LINE_AA)

    # Underline beneath (b) and rectangle box around (c)
    cv2.line(board, (285, 174), (485, 174), (0, 220, 255), 2)
    cv2.rectangle(board, (278, 184), (495, 222), (0, 235, 245), 2)

    extracted = svc.extract_printed_board_lines(board)
    joined = "\n".join(extracted)
    if svc._tesseract_available():
        assert "(a)" in joined
        assert "(b)" in joined
        assert "(c)" in joined
        assert "35" in joined
        assert "(d)" in joined


def test_phase8_1_box_stroke_suppression_preserves_top_content_and_clean_text() -> None:
    # Synthetic top-hat mask with thin outer horizontal box edge + left/right box walls + middle Devanagari stroke
    fg = np.zeros((44, 300), dtype=np.uint8)
    fg[2:4, 15:260] = 220  # Top outer box wall (>= 45% width in top 14%)
    fg[40:42, 15:260] = 220  # Bottom outer box wall
    fg[2:42, 14:16] = 220  # Left outer vertical wall
    fg[12:14, 150:220] = 230  # Simulated Hindi Shirorekha (~23% width inside safe zone)
    fg[14:30, 170:174] = 230  # Simulated vertical matra inside safe zone

    cleaned = BoardCompositeService._suppress_box_and_underline_strokes(fg)
    assert int(np.count_nonzero(cleaned[2:4, 20:100])) == 0  # Top box border stripped
    assert int(np.count_nonzero(cleaned[40:42, 20:100])) == 0  # Bottom box border stripped
    assert int(np.count_nonzero(cleaned[12:14, 150:220])) > 0  # Hindi Shirorekha preserved
    assert int(np.count_nonzero(cleaned[14:30, 170:174])) > 0  # Vertical matra preserved

    # Clean line punctuation artifact sanitizer avoids damaging fractions or balanced parens
    assert _clean_line_text("(d) 38 litres)/लीटर") == "(d) 38 litres/लीटर"
    assert _clean_line_text("(c) 54 days/दिन") == "(c) 54 days/दिन"
    assert _clean_line_text("3/4 of a tank and (x+1)/2") == "3/4 of a tank and (x+1)/2"


def test_phase8_1_faint_border_teacher_removal_and_unreadable_guard(tmp_path: Path) -> None:
    svc = BoardCompositeService()
    bg_color = (56, 42, 44)  # Dark navy slate board
    clean_frame = np.full((360, 640, 3), bg_color, dtype=np.uint8)
    # Handwritten yellow 3/4 at x=120..180 (must stay untouched!)
    cv2.putText(clean_frame, "3/4", (125, 160), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (60, 240, 245), 3)

    # Frame where teacher left-edge dark hair/shoulder shadow faintly overlaps x=0..75
    shadow_frame = clean_frame.copy()
    shadow_frame[60:360, 0:72] = (32, 24, 30)  # Dark shadow with slight reddish delta
    shadow_frame[80:155, 8:58] = (75, 52, 68)  # Faint ear/temple shadow

    # Frame 3 with blurry unrecognizable smudge right in middle that CANNOT be recovered if all donors occluded
    samples = [
        {"frame_id": "f1", "sequence_number": 1},
        {"frame_id": "f2", "sequence_number": 2},
        {"frame_id": "f3", "sequence_number": 3},
        {"frame_id": "f4", "sequence_number": 4},
    ]
    frames_map = {"f1": clean_frame, "f2": clean_frame, "f3": clean_frame, "f4": shadow_frame}
    res = svc.recover_clean_composite(samples, {"frame_id": "f4", "sequence_number": 4}, lambda d: frames_map[d["frame_id"]])
    assert res is not None
    # Left border silhouette recovered toward clean slate bg_color without harming adjacent 3/4 chalk
    assert abs(int(res.image_bgr[120, 30, 0]) - bg_color[0]) <= 8
    assert int(np.max(res.image_bgr[130:170, 120:195, 2])) >= 200  # Bright yellow chalk untouched

    # Verify manual corrections and clean OCR are NEVER overwritten when fuse receives empty/garbled candidate
    existing = ["1. किसी संख्या का 3/4 भाग"]
    assert fuse_printed_lines_with_ocr(existing, ["4. noise line"], manual_corrected=True) == existing


def test_phase8_1_pdf_keeps_paired_question_and_solution_together(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    storage = NotesStorageService(s)
    pdf_svc = PDFGenerationService(s)
    vid = "99999999-9999-4999-8999-999999999999"

    # Build two 16:9 board solution images (Q1 & Q2) cleanly inside tmp_path
    sol_paths = []
    for idx in (1, 2):
        p = storage.clean_board_path(vid, f"f_{idx:05d}", create=True)
        img = np.full((360, 640, 3), (45, 35, 38), dtype=np.uint8)
        cv2.putText(img, f"Solution {idx}: 3/4 + 2^5", (60, 180), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (235, 240, 245), 2)
        cv2.imwrite(str(p), img)
        sol_paths.append(p)

    now = datetime.now(timezone.utc)
    blocks = [
        ReconstructedBoardBlockSchema(
            block_id="q1",
            video_id=vid,
            source_type="file",
            sequence_number=1,
            block_type=NoteBlockTypeEnum.QUESTION,
            state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=5.0,
            formatted_timestamp="00:05",
            text_content="1. किसी टंकी का 3/4 भाग पानी से भरा है।\n3/4 of a tank is filled with water.",
            raw_text_snapshot="1. किसी टंकी का 3/4 भाग पानी से भरा है।",
        ),
        ReconstructedBoardBlockSchema(
            block_id="m1",
            video_id=vid,
            source_type="file",
            sequence_number=2,
            block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=5.0,
            formatted_timestamp="00:05",
            text_content="(a) 36 litres/लीटर\n(b) 42 litres/लीटर\n(c) 40 litres/लीटर\n(d) 38 litres/लीटर",
        ),
        ReconstructedBoardBlockSchema(
            block_id="s1",
            video_id=vid,
            source_type="file",
            sequence_number=3,
            block_type=NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
            source_frame_id="f_00001",
            timestamp_seconds=10.0,
            formatted_timestamp="00:10",
            text_content="",
            image_ref_type="processed_board",
            image_url=f"/api/v1/notes/{vid}/frames/f_00001/clean-image",
        ),
        ReconstructedBoardBlockSchema(
            block_id="q2",
            video_id=vid,
            source_type="file",
            sequence_number=4,
            block_type=NoteBlockTypeEnum.QUESTION,
            state_change_type=BoardStateChangeTypeEnum.SCENE_TRANSITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00002",
            timestamp_seconds=20.0,
            formatted_timestamp="00:20",
            text_content="2. 3/4 7/8 और 9/20 का HCF हैः\nThe HCF of 3/4 7/8 and 9/20 is:",
            raw_text_snapshot="2. 3/4 7/8 और 9/20 का HCF हैः",
        ),
        ReconstructedBoardBlockSchema(
            block_id="m2",
            video_id=vid,
            source_type="file",
            sequence_number=5,
            block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00002",
            timestamp_seconds=20.0,
            formatted_timestamp="00:20",
            text_content="(a) 1/50\n(b) 1/40\n(c) 1/20\n(d) 1/30",
        ),
        ReconstructedBoardBlockSchema(
            block_id="s2",
            video_id=vid,
            source_type="file",
            sequence_number=6,
            block_type=NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
            source_frame_id="f_00002",
            timestamp_seconds=25.0,
            formatted_timestamp="00:25",
            text_content="",
            image_ref_type="processed_board",
            image_url=f"/api/v1/notes/{vid}/frames/f_00002/clean-image",
        ),
    ]
    doc = ReconstructedNotesResponse(
        video_id=vid,
        project_title="Pagination Check",
        subject="Maths",
        source_type="file",
        source_attribution="fixture.mp4",
        summary=ReconstructionSummarySchema(
            video_id=vid,
            source_type="file",
            extraction_run_id="ext_p81_01",
            ocr_run_id="ocr_p81_01",
            source_content_version="v1",
            reconstruction_version="8.1",
            total_input_frames=2,
            deduplicated_frames=0,
            total_blocks=6,
            manual_correction_blocks=0,
            math_equation_blocks=2,
            diagram_snapshot_blocks=0,
            erasure_preserved_blocks=1,
            occlusion_recovered_blocks=0,
            review_required_blocks=0,
            unresolved_blocks=0,
            average_confidence=85.0,
            duration_seconds=0.1,
            generated_at=now,
        ),
        blocks=blocks,
        total_blocks=6,
        review_required_blocks=0,
    )
    item = pdf_svc.generate_pdf(doc, output_mode=OutputModeEnum.HYBRID, pdf_job_id="pdf_pag_test")
    pdf_file = storage.pdf_file_path(vid, item.pdf_job_id, "hybrid", False)
    reader = PdfReader(pdf_file)
    p1_text = reader.pages[0].extract_text() or ""
    assert "HCF of 3/4 7/8" in p1_text
    # Both Q1 and Q2 (with their 2 Board solution images) must remain paired together cleanly
    if len(reader.pages) == 1:
        assert p1_text.count("Board solution") == 2
    else:
        # If Q2 overflowed, Q2 text must NOT sit on Page 1 separated from Q2's image on Page 2
        assert p1_text.count("Board solution") == 1 or "HCF of 3/4 7/8" not in p1_text


def test_phase8_1_devanagari_unicode_normalization_and_punctuation() -> None:
    # Split combining vowel matras & anusvara/halant/short-i stubs repair cleanly
    assert normalize_devanagari_text("क ी ट ं") == "की टं"
    assert normalize_devanagari_text("िदन में नि काला") == "दिन में निकाला"
    assert normalize_devanagari_text("टं की का दि न") == "टंकी का दिन"
    assert normalize_devanagari_text("क् या यह सही है") == "क्या यह सही है"

    # Preserve legitimate standalone conjunction 'कि' and balanced parens
    assert normalize_devanagari_text("कहा कि वह आएगा") == "कहा कि वह आएगा"
    assert normalize_devanagari_text("(c) 54 days)/दिन and (x)/क") == "(c) 54 days/दिन and (x)/क"
    assert normalize_devanagari_text("(d) 38 litres)/लीटर") == "(d) 38 litres/लीटर"


def test_phase8_1_hindi_neighbor_healing_and_uncertainty_detection() -> None:
    split_text = "कि सी टं की से 30 लीटर पानी नि काला जाए"
    healed = heal_broken_hindi_spaces_from_reference(
        split_text,
        ["4. किसी टंकी से 30 लीटर पानी निकाला जाए"],
    )
    assert healed == "किसी टंकी से 30 लीटर पानी निकाला जाए"

    # Without corroborating intact neighbor word, genuine standalone 'कि' is never altered
    assert heal_broken_hindi_spaces_from_reference("कहा कि सीधी रेखा है", ["अन्य पंक्ति"]) == "कहा कि सीधी रेखा है"

    # Valid bilingual option tokens must NOT trigger false uncertainty; genuine corrupt tokens MUST
    assert detect_uncertain_hindi_tokens("(a) 50 days/दिन (d) 38 litres/लीटर") == []
    suspect = detect_uncertain_hindi_tokens("यह दिxन अशुद्ध है")
    assert suspect == ["दिxन"]


def test_phase8_1_pdf_devanagari_shaping_actualtext_and_tounicode_extraction(tmp_path: Path) -> None:
    import pypdfium2 as pdfium

    s = _settings(tmp_path)
    storage = NotesStorageService(s)
    pdf_svc = PDFGenerationService(s)
    vid = "88888888-8888-4888-8888-888888888888"
    now = datetime.now(timezone.utc)

    blocks = [
        ReconstructedBoardBlockSchema(
            block_id="q_hi",
            video_id=vid,
            source_type="file",
            sequence_number=1,
            block_type=NoteBlockTypeEnum.QUESTION,
            state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=5.0,
            formatted_timestamp="00:05",
            text_content="3. 12 आदमी प्रतिदिन कार्य करके किसी टंकी का 3/4 भाग 30 दिन में भरते हैं। टंकी की धारिता निकाला जाए।",
            raw_text_snapshot="3. किसी टंकी का 3/4 भाग प्रतिदिन धारिता",
        ),
        ReconstructedBoardBlockSchema(
            block_id="mcq_hi",
            video_id=vid,
            source_type="file",
            sequence_number=2,
            block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=5.0,
            formatted_timestamp="00:05",
            text_content="(a) 50 days/दिन\n(b) 52 days/दिन\n(c) 54 days/दिन\n(d) 56 days/दिन\n(d) 38 litres/लीटर",
        ),
    ]
    doc = ReconstructedNotesResponse(
        video_id=vid,
        project_title="Hindi Shaping Check",
        subject="Maths",
        source_type="file",
        source_attribution="fixture_hi.mp4",
        summary=ReconstructionSummarySchema(
            video_id=vid,
            source_type="file",
            extraction_run_id="ext_hi_01",
            ocr_run_id="ocr_hi_01",
            source_content_version="v1",
            reconstruction_version="8.1",
            total_input_frames=1,
            deduplicated_frames=0,
            total_blocks=2,
            manual_correction_blocks=0,
            math_equation_blocks=0,
            diagram_snapshot_blocks=0,
            erasure_preserved_blocks=0,
            occlusion_recovered_blocks=0,
            review_required_blocks=0,
            unresolved_blocks=0,
            average_confidence=92.0,
            duration_seconds=0.1,
            generated_at=now,
        ),
        blocks=blocks,
        total_blocks=2,
        review_required_blocks=0,
    )

    for mode, job_id in [(OutputModeEnum.HYBRID, "pdf_hi_hyb"), (OutputModeEnum.BOARD_EXACT, "pdf_hi_be")]:
        item = pdf_svc.generate_pdf(doc, output_mode=mode, pdf_job_id=job_id)
        pdf_file = storage.pdf_file_path(vid, item.pdf_job_id, mode.value, False)

        reader = PdfReader(pdf_file)
        stream_bytes = reader.pages[0].get_contents().get_data()
        assert b"/ActualText" in stream_bytes

        py_txt = reader.pages[0].extract_text() or ""
        pdoc = pdfium.PdfDocument(str(pdf_file))
        pd_txt = pdoc[0].get_textpage().get_text_range() or ""
        pdoc.close()

        for extractor_txt in (py_txt, pd_txt):
            for expected in ("प्रतिदिन", "किसी", "टंकी", "धारिता", "निकाला", "3/4", "50 days/दिन", "56 days/दिन", "38 litres/लीटर"):
                assert expected in extractor_txt
            for corrupted in ("दनि", "दि न", "कि सी", "टं की", "नि काला", "दिLन", "किPसी", "निdकाला", "प्रतिJ", "धारिiता"):
                assert corrupted not in extractor_txt


def test_phase8_1_non_math_topic_classification_vs_real_equations() -> None:
    from app.services.board_reconstruction_service import (
        _classify_line_block_type,
        _is_genuine_math_expression,
    )

    non_math_samples = [
        "SVM,Decision Tree Git GitHub 4",
        "Precision, Recall, = GenAI",
        "Logistic regression= SQL for Data science",
        "Bias/Variance Tradeoff LLMs",
        "OpenAI APIs Kubernetes",
        "Data Pre-processing e FNN,CNN RNN architecture",
    ]
    for ln in non_math_samples:
        assert not _is_genuine_math_expression(ln), f"False math detection on: {ln}"
        btype = _classify_line_block_type(ln, has_math_flag=True)
        assert btype == NoteBlockTypeEnum.PARAGRAPH, f"Unexpected {btype} for: {ln}"

    assert _classify_line_block_type("What are we going to Learn?", has_math_flag=True) == NoteBlockTypeEnum.HEADING

    real_math_samples = [
        "12 * 9 = 15 * D",
        "x + y = 10",
        "3/4 + 2^5 = 32.75",
        "HCF = 3/4",
    ]
    for eq in real_math_samples:
        assert _is_genuine_math_expression(eq), f"Missed genuine equation: {eq}"
        assert _classify_line_block_type(eq, has_math_flag=True) == NoteBlockTypeEnum.MATHEMATICAL_EQUATION


def test_phase8_1_job_restart_recovery_stale_lock_pruning_and_cancel_retry(tmp_path: Path) -> None:
    import json
    from concurrent.futures import Future
    from fastapi import HTTPException
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.main import app
    from app.schemas.frame_schema import (
        CandidateEventTypeEnum,
        ExtractedFrameMetadata,
        ExtractionJobStatusEnum,
        ExtractionModeEnum,
        ExtractionSummarySchema,
    )
    from app.schemas.notes_schema import NotesJobStageEnum, ReconstructionJobStatusResponse
    from app.schemas.ocr_schema import (
        BoardDetectionMetadata,
        BoardRegionSchema,
        BoardSurfaceTypeEnum,
        FrameOCRResult,
        FrameOCRStatusEnum,
        OCRReviewCategoryEnum,
        OCRSummarySchema,
    )
    from app.services import notes_job_service as njs
    from app.services.frame_storage_service import FrameStorageService
    from app.services.ocr_storage_service import OCRStorageService

    s = _settings(tmp_path)
    vid = "77777777-7777-4777-8777-777777777777"
    ext_run = "run_1"
    ocr_run = "ocr_1"
    s.upload_path.mkdir(parents=True, exist_ok=True)
    (s.upload_path / f"{vid}.meta.json").write_text(
        json.dumps({"video_id": vid, "original_filename": "t.mp4"}),
        encoding="utf-8",
    )

    fs = FrameStorageService(s)
    osvc = OCRStorageService(s)
    now = datetime.now(timezone.utc)
    canvas = np.full((240, 320, 3), (40, 40, 40), dtype=np.uint8)
    w, h, size_bytes, ext_fmt = fs.save_frame_and_thumbnail(vid, ext_run, "f_00001_aaaa1111", canvas, "png")

    img_url = f"/api/v1/video/{vid}/frames/f_00001_aaaa1111/image?run_id={ext_run}"
    f_meta = ExtractedFrameMetadata(
        frame_id="f_00001_aaaa1111",
        video_id=vid,
        extraction_run_id=ext_run,
        sequence_number=1,
        source_frame_number=1,
        timestamp_seconds=0.0,
        formatted_timestamp="00:00.000",
        width=w,
        height=h,
        image_format=ext_fmt,
        image_size_bytes=size_bytes,
        image_url=img_url,
        thumbnail_url=f"/api/v1/video/{vid}/frames/f_00001_aaaa1111/thumbnail?run_id={ext_run}",
        sharpness_score=95.0,
        brightness_score=40.0,
        contrast_score=10.0,
        visual_change_score=0.0,
        selection_reason="Initial board state",
        candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
        extraction_timestamp=now,
    )
    fs.save_manifest(
        vid,
        ext_run,
        ExtractionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            original_duration_seconds=5.0,
            original_resolution="320x240",
            original_frame_rate=30.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            output_format="png",
            analyzed_frame_count=1,
            selected_frame_count=1,
            redundant_frame_count=0,
            low_quality_candidate_count=0,
            potential_transition_count=0,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.1,
            generated_storage_bytes=size_bytes,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=now,
        ),
        [f_meta],
    )
    o_res = FrameOCRResult(
        video_id=vid,
        extraction_run_id=ext_run,
        ocr_run_id=ocr_run,
        frame_id="f_00001_aaaa1111",
        sequence_number=1,
        timestamp_seconds=0.0,
        formatted_timestamp="00:00.000",
        original_image_url=img_url,
        thumbnail_url=f_meta.thumbnail_url,
        board_detection=BoardDetectionMetadata(
            surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
            board_region=BoardRegionSchema(x=0, y=0, width=320, height=240, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
            detection_confidence=0.95,
            detection_note="Full board",
        ),
        raw_text="Python Programming\nData Structures",
        validated_text="Python Programming\nData Structures",
        ocr_confidence=91.0,
        validated_ocr_confidence=91.0,
        board_surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
        processing_status=FrameOCRStatusEnum.SUCCESS,
        review_category=OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
        updated_at=now,
    )
    osvc.save_results(
        vid,
        ocr_run,
        OCRSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            ocr_engine="tesseract",
            ocr_engine_version="5.3",
            languages_used="eng+hin",
            confidence_threshold=80.0,
            total_target_frames=1,
            processed_frames=1,
            successful_frames=1,
            low_confidence_frames=0,
            empty_text_frames=0,
            failed_frames=0,
            review_required_frames=0,
            started_at=now,
        ),
        [o_res],
    )

    job_svc = njs.NotesJobService(s)
    # 1. Simulate interrupted reconstruction job after backend restart (active status on disk, absent from memory)
    job_svc.notes_storage.save_reconstruction_status(
        ReconstructionJobStatusResponse(
            video_id=vid,
            reconstruction_job_id="rec_stale",
            status=NotesJobStageEnum.RECONSTRUCTING_BOARD,
            phase="Phase 6",
            progress_percent=50.0,
            current_activity="Running before restart",
            can_cancel=True,
            can_retry=False,
            updated_at=now,
        )
    )
    recovered = job_svc.get_reconstruction_status(vid)
    assert recovered.status == NotesJobStageEnum.INTERRUPTED
    assert recovered.can_retry is True
    assert recovered.can_cancel is False

    # 2. Simulate done Future left in _ACTIVE_FUTURES; verify stale lock prunes automatically instead of trapping with 409
    done_fut: Future = Future()
    done_fut.set_result(None)
    running_fut: Future = Future()
    with njs._JOB_LOCK:
        njs._ACTIVE_FUTURES[f"recon:{vid}"] = {"future": done_fut, "cancel_event": njs.threading.Event()}
    # Starting now must succeed (prune done_fut) rather than raising 409
    started_st = job_svc.start_reconstruction(vid)
    assert started_st.video_id == vid
    with njs._JOB_LOCK:
        submitted_entry = njs._ACTIVE_FUTURES.get(f"recon:{vid}")
    if submitted_entry and submitted_entry.get("future"):
        submitted_entry["future"].result(timeout=15)

    # Verify active future DOES block with 409
    with njs._JOB_LOCK:
        njs._ACTIVE_FUTURES[f"recon:{vid}"] = {"future": running_fut, "cancel_event": njs.threading.Event()}
    try:
        try:
            job_svc.start_reconstruction(vid)
            assert False, "Expected HTTP 409 while future is running"
        except HTTPException as exc:
            assert exc.status_code == 409
    finally:
        with njs._JOB_LOCK:
            njs._ACTIVE_FUTURES.pop(f"recon:{vid}", None)

    # 3. Verify clean-image endpoint serves clean composite AND falls back cleanly to original frame, plus cancel/retry HTTP routes
    app.dependency_overrides[get_settings] = lambda: s
    from app.routes import notes as notes_route
    app.dependency_overrides[notes_route.get_notes_job_service] = lambda: job_svc
    app.dependency_overrides[notes_route.get_notes_editor_service] = lambda: __import__("app.services.notes_editor_service", fromlist=["NotesEditorService"]).NotesEditorService(s)
    try:
        with TestClient(app) as client:
            # Before clean_boards file exists: clean-image falls back to original PNG cleanly (200)
            resp_fallback = client.get(f"/api/v1/notes/{vid}/frames/f_00001_aaaa1111/clean-image")
            assert resp_fallback.status_code == 200
            assert resp_fallback.headers["content-type"].startswith("image/")

            # After clean_boards file exists: serves clean JPEG cleanly (200) + /evidence advertises clean_board_url
            cb = job_svc.notes_storage.clean_board_path(vid, "f_00001_aaaa1111", create=True)
            cv2.imwrite(str(cb), np.full((240, 320, 3), (60, 60, 60), dtype=np.uint8))
            resp_clean = client.get(f"/api/v1/notes/{vid}/frames/f_00001_aaaa1111/clean-image")
            assert resp_clean.status_code == 200
            assert "image/jpeg" in resp_clean.headers["content-type"]
            ev_resp = client.get(f"/api/v1/notes/{vid}/frames/f_00001_aaaa1111/evidence")
            assert ev_resp.status_code == 200
            assert ev_resp.json()["clean_board_url"] == f"/api/v1/notes/{vid}/frames/f_00001_aaaa1111/clean-image"

            # Historical Outdated PDF preview & download remain 200 + explicit Cache-Control header
            # Wait for reconstruction or run reconstruct once synchronously
            rec_doc = job_svc.reconstruction_service.reconstruct(vid)
            job_svc.notes_storage.save_reconstruction(rec_doc)
            old_pdf = job_svc.pdf_service.generate_pdf(rec_doc, OutputModeEnum.HYBRID, pdf_job_id="pdf_hist_old")
            # Edit OCR/notes version on history entry to simulate outdated snapshot
            hist_items = job_svc.notes_storage.load_pdf_history(vid)
            hist_items[0].source_content_version = "older_ver_001"
            job_svc.notes_storage.atomic_write_json(
                job_svc.notes_storage.pdf_history_path(vid),
                {"video_id": vid, "items": [i.model_dump(mode="json") for i in hist_items]},
            )
            hist_res = client.get(f"/api/v1/notes/{vid}/pdf/history")
            assert hist_res.status_code == 200
            assert hist_res.json()["items"][0]["is_outdated"] is True

            prev_res = client.get(f"/api/v1/notes/{vid}/pdf/preview?pdf_id={old_pdf.pdf_job_id}")
            assert prev_res.status_code == 200
            assert prev_res.headers["content-type"] == "application/pdf"
            assert "must-revalidate" in prev_res.headers.get("cache-control", "")
            dl_res = client.get(f"/api/v1/notes/{vid}/pdf/download?pdf_id={old_pdf.pdf_job_id}")
            assert dl_res.status_code == 200
            assert dl_res.headers["content-type"] == "application/pdf"

            # Reconstruction cancel + PDF cancel return HTTP 200 cleanly
            rc = client.post(f"/api/v1/notes/{vid}/reconstruction/cancel")
            assert rc.status_code == 200
            pc = client.post(f"/api/v1/notes/{vid}/pdf/cancel")
            assert pc.status_code == 200
    finally:
        app.dependency_overrides.clear()


def _make_pip_slide_frame(w: int = 800, h: int = 450, skin_shift: int = 0) -> np.ndarray:
    img = np.full((h, w, 3), (48, 48, 50), dtype=np.uint8)
    # Two-column board header and bullet items
    cv2.putText(img, "Course Roadmap", (45, 52), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (240, 240, 240), 2, cv2.LINE_AA)
    cv2.line(img, (45, 66), (420, 66), (220, 220, 220), 2)
    col1 = ["Python Basics", "Statistics & Prob", "Linear Algebra", "Machine Learning", "Deep Learning"]
    col2 = ["GenAI Overview", "RAG Pipelines", "Vector Stores", "Git & GitHub", "Docker Deploy"]
    for idx, label in enumerate(col1):
        y = 112 + idx * 42
        cv2.circle(img, (52, y - 6), 4, (240, 240, 240), -1)
        cv2.putText(img, label, (70, y), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (238, 238, 238), 1, cv2.LINE_AA)
    for idx, label in enumerate(col2):
        y = 112 + idx * 42
        cv2.circle(img, (410, y - 6), 4, (240, 240, 240), -1)
        cv2.putText(img, label, (428, y), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (238, 238, 238), 1, cv2.LINE_AA)

    # Bottom-right picture-in-picture webcam box with warm room wall + YCrCb skin face + dark jacket
    px0, py0, px1, py1 = 610, 265, 795, 445
    cv2.rectangle(img, (px0, py0), (px1, py1), (75, 118, 175), -1)  # Warm indoor room wall
    cv2.rectangle(img, (630, 385), (785, 445), (20, 20, 24), -1)  # Dark shirt
    cv2.ellipse(img, (705 + skin_shift, 338), (28, 36), 0, 0, 360, (128, 165, 225), -1)  # Skin face (BGR -> YCrCb skin range)
    return img


def test_phase8_1_pip_webcam_neutralization_and_pdf_raw_frame_safeguard(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    comp = BoardCompositeService(s.tesseract_path)

    f1 = _make_pip_slide_frame(skin_shift=0)
    f2 = _make_pip_slide_frame(skin_shift=3)

    pip_mask, _ = comp.detect_pip_overlay_mask(f1, [f1, f2])
    assert int(np.count_nonzero(pip_mask[275:440, 620:790])) > 12000
    assert int(np.count_nonzero(pip_mask[:220, :560])) == 0  # Left/middle columns completely untouched

    sanitized = comp.sanitize_board_image_for_pdf(f1)
    # Bottom-right face skin must be neutralized without erasing left/top syllabus content
    roi_ycrcb = cv2.cvtColor(sanitized[270:440, 620:790], cv2.COLOR_BGR2YCrCb)
    rem_skin = (
        (roi_ycrcb[:, :, 1] >= 133)
        & (roi_ycrcb[:, :, 1] <= 178)
        & (roi_ycrcb[:, :, 2] >= 77)
        & (roi_ycrcb[:, :, 2] <= 130)
    )
    assert int(np.count_nonzero(rem_skin)) == 0
    assert int(np.mean(cv2.absdiff(sanitized[:220, :560], f1[:220, :560]))) == 0

    # Verify PDFGenerationService never exports raw PiP frames even when clean_boards/ is absent
    vid = "11111111-1111-4111-8111-111111111111"
    from app.schemas.frame_schema import (
        CandidateEventTypeEnum,
        ExtractedFrameMetadata,
        ExtractionJobStatusEnum,
        ExtractionModeEnum,
        ExtractionSummarySchema,
    )
    from app.schemas.ocr_schema import BoardRegionSchema, BoardSurfaceTypeEnum
    from app.services.frame_storage_service import FrameStorageService

    fs = FrameStorageService(s)
    ext_run = "ext_pip"
    now = datetime.now(timezone.utc)
    fw, fh, fsize, ffmt = fs.save_frame_and_thumbnail(vid, ext_run, "f_00001_pip00001", f1, "png")
    img_url = f"/api/v1/video/{vid}/frames/f_00001_pip00001/image?run_id={ext_run}"
    fs.save_manifest(
        vid,
        ext_run,
        ExtractionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            original_duration_seconds=10.0,
            original_resolution=f"{fw}x{fh}",
            original_frame_rate=30.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            output_format="png",
            analyzed_frame_count=1,
            selected_frame_count=1,
            redundant_frame_count=0,
            low_quality_candidate_count=0,
            potential_transition_count=0,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.1,
            generated_storage_bytes=fsize,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=now,
        ),
        [
            ExtractedFrameMetadata(
                frame_id="f_00001_pip00001",
                video_id=vid,
                extraction_run_id=ext_run,
                sequence_number=1,
                source_frame_number=1,
                timestamp_seconds=0.0,
                formatted_timestamp="00:00.000",
                width=fw,
                height=fh,
                image_format=ffmt,
                image_size_bytes=fsize,
                image_url=img_url,
                thumbnail_url=img_url,
                sharpness_score=92.0,
                brightness_score=48.0,
                contrast_score=14.0,
                visual_change_score=0.0,
                selection_reason="Initial board",
                candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                extraction_timestamp=now,
            )
        ],
    )
    ns = NotesStorageService(s)
    pdf_svc = PDFGenerationService(s)
    blk = ReconstructedBoardBlockSchema(
        block_id="blk_pip_1",
        project_id="proj_pip",
        video_id=vid,
        source_type="file",
        sequence_number=1,
        block_type=NoteBlockTypeEnum.BOARD_SNAPSHOT,
        state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
        content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
        source_frame_id="f_00001_pip00001",
        related_frame_ids=["f_00001_pip00001"],
        timestamp_seconds=0.0,
        formatted_timestamp="00:00.000",
        board_region=BoardRegionSchema(x=0, y=0, width=800, height=450, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
        surface_type=BoardSurfaceTypeEnum.WHITEBOARD.value,
        text_content="",
        image_ref_type="original_frame",
        image_url="/frames/raw.png",
        fallback_image_url="/frames/raw.png",
        ocr_confidence=90.0,
        reconstruction_version="8.1",
    )
    doc = ReconstructedNotesResponse(
        video_id=vid,
        project_id="proj_pip",
        project_title="PiP Safety Check",
        source_type="file",
        source_attribution="pip.mp4",
        summary=ReconstructionSummarySchema(
            project_id="proj_pip",
            video_id=vid,
            source_type="file",
            extraction_run_id=ext_run,
            ocr_run_id="ocr_pip",
            source_content_version="v1",
            reconstruction_version="8.1",
            total_input_frames=1,
            deduplicated_frames=0,
            total_blocks=1,
            manual_correction_blocks=0,
            math_equation_blocks=0,
            diagram_snapshot_blocks=1,
            erasure_preserved_blocks=0,
            occlusion_recovered_blocks=0,
            review_required_blocks=0,
            unresolved_blocks=0,
            average_confidence=90.0,
            duration_seconds=0.1,
            generated_at=now,
        ),
        blocks=[blk],
        total_blocks=1,
        review_required_blocks=0,
    )
    resolved = pdf_svc._resolve_block_image_bytes(vid, ext_run, "ocr_pip", blk, prefer_board_snapshot=True)
    assert resolved is not None
    raw_bytes, _, _, _ = resolved
    arr = cv2.imdecode(np.frombuffer(raw_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert arr is not None
    out_ycrcb = cv2.cvtColor(arr[270:440, 620:790], cv2.COLOR_BGR2YCrCb)
    out_skin = (
        (out_ycrcb[:, :, 1] >= 133)
        & (out_ycrcb[:, :, 1] <= 178)
        & (out_ycrcb[:, :, 2] >= 77)
        & (out_ycrcb[:, :, 2] <= 130)
    )
    assert int(np.count_nonzero(out_skin)) == 0

    for mode, jid in (
        (OutputModeEnum.HYBRID, "pdf_pip_hyb"),
        (OutputModeEnum.BOARD_EXACT, "pdf_pip_be"),
        (OutputModeEnum.ORIGINAL_SNAPSHOT, "pdf_pip_os"),
    ):
        item = pdf_svc.generate_pdf(doc, output_mode=mode, pdf_job_id=jid)
        assert item.page_count >= 1
        assert ns.pdf_file_path(vid, jid, mode.value, False).is_file()


def test_phase8_1_two_column_bullet_slide_reading_order_preservation(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    comp = BoardCompositeService(s.tesseract_path)
    slide = _make_pip_slide_frame(skin_shift=0)

    scrambled_raw = [
        "Course Roadmap",
        "Python Basics GenAI Overview",
        "Statistics & Prob RAG Pipelines",
        "Linear Algebra Vector Stores",
        "Machine Learning Git & GitHub",
        "Deep Learning Docker Deploy",
    ]
    clean_printed = [
        "Course Roadmap",
        "• Python Basics",
        "• Statistics & Prob",
        "• Linear Algebra",
        "• Machine Learning",
        "• Deep Learning",
        "• GenAI Overview",
        "• RAG Pipelines",
        "• Vector Stores",
        "• Git & GitHub",
        "• Docker Deploy",
    ]
    fused = fuse_printed_lines_with_ocr(scrambled_raw, clean_printed, manual_corrected=False)
    assert fused == clean_printed
    assert fused.index("• Deep Learning") < fused.index("• GenAI Overview")

    if comp._tesseract_available():
        extracted = comp.extract_printed_board_lines(slide)
        joined = "\n".join(extracted)
        assert "Course" in joined
        assert "Python" in joined
        assert "Docker" in joined or "Git" in joined
        if "Linear" in joined and "Vector" in joined:
            assert joined.index("Linear") < joined.index("Vector")


def test_phase8_1_pre_erasure_annotation_bursts_and_duplicate_collapse(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    from app.schemas.frame_schema import (
        CandidateEventTypeEnum,
        ExtractedFrameMetadata,
        ExtractionJobStatusEnum,
        ExtractionModeEnum,
        ExtractionSummarySchema,
    )
    from app.schemas.ocr_schema import (
        BoardDetectionMetadata,
        BoardRegionSchema,
        BoardSurfaceTypeEnum,
        FrameOCRResult,
        FrameOCRStatusEnum,
        OCRReviewCategoryEnum,
        OCRSummarySchema,
    )
    from app.services.board_reconstruction_service import BoardReconstructionService
    from app.services.frame_storage_service import FrameStorageService
    from app.services.ocr_storage_service import OCRStorageService

    vid = "22222222-2222-4222-8222-222222222222"
    ext_run = "ext_burst"
    ocr_run = "ocr_burst"
    now = datetime.now(timezone.utc)

    up_dir = Path(s.upload_dir)
    up_dir.mkdir(parents=True, exist_ok=True)
    (up_dir / f"{vid}.meta.json").write_text('{"project_id": "proj_b", "original_filename": "b.mp4"}', encoding="utf-8")

    fs = FrameStorageService(s)
    meta_list: list[ExtractedFrameMetadata] = []
    ocr_list: list[FrameOCRResult] = []
    total_bytes = 0
    for idx in range(12):
        img = _make_pip_slide_frame(skin_shift=(idx % 3) * 2)
        if idx in (3, 4, 5):
            # Transient burst 1: red underline + written note erased at frame 6
            cv2.line(img, (68, 162), (240, 162), (25, 35, 240), 3)
            cv2.putText(img, "etc.", (252, 162), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (25, 35, 240), 2, cv2.LINE_AA)
        elif idx in (7, 8):
            # Transient burst 2: red bracket + underline in lower Col 2 erased at frame 9
            cv2.line(img, (395, 200), (395, 290), (25, 35, 240), 3)
            cv2.line(img, (425, 292), (565, 292), (25, 35, 240), 3)

        fid = f"f_{idx + 1:05d}_bbbb{idx:04d}"
        fw, fh, fsz, ffmt = fs.save_frame_and_thumbnail(vid, ext_run, fid, img, "png")
        total_bytes += fsz
        ts = float(idx * 2.0)
        mm, ss = divmod(ts, 60.0)
        fmt = f"{int(mm):02d}:{ss:06.3f}"
        img_url = f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}"
        meta_list.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                sequence_number=idx + 1,
                source_frame_number=idx + 1,
                timestamp_seconds=ts,
                formatted_timestamp=fmt,
                width=fw,
                height=fh,
                image_format=ffmt,
                image_size_bytes=fsz,
                image_url=img_url,
                thumbnail_url=img_url,
                sharpness_score=92.0,
                brightness_score=48.0,
                contrast_score=14.0,
                visual_change_score=0.0,
                selection_reason="Slide state",
                candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                extraction_timestamp=now,
            )
        )
        ocr_list.append(
            FrameOCRResult(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=idx + 1,
                timestamp_seconds=ts,
                formatted_timestamp=fmt,
                processing_status=FrameOCRStatusEnum.SUCCESS,
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                    board_region=BoardRegionSchema(x=0, y=0, width=800, height=450, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
                    detection_confidence=0.92,
                    detection_note="Full board",
                    teacher_obscured_flag=False,
                    occlusion_ratio=0.0,
                ),
                raw_text="Course Roadmap\nPython Basics",
                cleaned_text="Course Roadmap\nPython Basics",
                validated_text="Course Roadmap\nPython Basics",
                ocr_confidence=91.0,
                validated_ocr_confidence=91.0,
                board_surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                review_category=OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
                original_image_url=img_url,
                thumbnail_url=img_url,
                updated_at=now,
            )
        )

    fs.save_manifest(
        vid,
        ext_run,
        ExtractionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            original_duration_seconds=22.0,
            original_resolution="800x450",
            original_frame_rate=30.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            output_format="png",
            analyzed_frame_count=12,
            selected_frame_count=12,
            redundant_frame_count=0,
            low_quality_candidate_count=0,
            potential_transition_count=0,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.1,
            generated_storage_bytes=total_bytes,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=now,
        ),
        meta_list,
    )
    osvc = OCRStorageService(s)
    osvc.save_results(
        vid,
        ocr_run,
        OCRSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            ocr_engine="tesseract",
            ocr_engine_version="5.3",
            languages_used="eng+hin",
            confidence_threshold=80.0,
            total_target_frames=12,
            processed_frames=12,
            successful_frames=12,
            low_confidence_frames=0,
            empty_text_frames=0,
            failed_frames=0,
            review_required_frames=0,
            started_at=now,
        ),
        ocr_list,
    )

    recon = BoardReconstructionService(s)
    notes = recon.reconstruct(vid)
    snap_blocks = [b for b in notes.blocks if b.block_type == NoteBlockTypeEnum.BOARD_SNAPSHOT]
    snap_frames = [b.source_frame_id for b in snap_blocks]
    all_snap_rel = {rf for b in snap_blocks for rf in b.related_frame_ids}
    # Consolidates compatible non-overlapping Burst 1 + Burst 2 onto 1 annotated board alongside initial clean board (2 snapshots total)
    assert any(fid in {"f_00004_bbbb0003", "f_00005_bbbb0004", "f_00006_bbbb0005"} for fid in all_snap_rel)
    assert any(fid in {"f_00008_bbbb0007", "f_00009_bbbb0008"} for fid in all_snap_rel)
    assert len(snap_frames) == 2
    for fid in snap_frames:
        cb = Path(s.notes_storage_path) / vid / "clean_boards" / f"{fid}.jpg"
        assert cb.is_file()
        cb_bgr = cv2.imread(str(cb))
        assert cb_bgr is not None
        roi_y = cv2.cvtColor(cb_bgr[270:440, 620:790], cv2.COLOR_BGR2YCrCb)
        rem_skin = (roi_y[:, :, 1] >= 133) & (roi_y[:, :, 1] <= 178) & (roi_y[:, :, 2] >= 77) & (roi_y[:, :, 2] <= 130)
        assert int(np.count_nonzero(rem_skin)) == 0
    # Verify consolidated board physically contains both Burst 1 (Col 1 underline/etc) and Burst 2 (Col 2 bracket) red annotations
    cons_img = cv2.imread(str(Path(s.notes_storage_path) / vid / "clean_boards" / f"{snap_frames[-1]}.jpg"))
    assert cons_img is not None
    red_b1 = (cons_img[145:175, 65:295, 2] > 170) & (cons_img[145:175, 65:295, 0] < 80)
    red_b2 = (cons_img[195:300, 388:570, 2] > 170) & (cons_img[195:300, 388:570, 0] < 80)
    assert int(np.count_nonzero(red_b1)) >= 80
    assert int(np.count_nonzero(red_b2)) >= 80


def test_phase8_2_multi_stage_math_solutions_and_chronological_donor_preservation(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    from app.schemas.frame_schema import (
        CandidateEventTypeEnum,
        ExtractedFrameMetadata,
        ExtractionJobStatusEnum,
        ExtractionModeEnum,
        ExtractionSummarySchema,
    )
    from app.schemas.ocr_schema import (
        BoardDetectionMetadata,
        BoardRegionSchema,
        BoardSurfaceTypeEnum,
        FrameOCRResult,
        FrameOCRStatusEnum,
        OCRReviewCategoryEnum,
        OCRSummarySchema,
    )
    from app.services.board_reconstruction_service import BoardReconstructionService
    from app.services.frame_storage_service import FrameStorageService
    from app.services.ocr_storage_service import OCRStorageService

    vid = "33333333-3333-4333-8333-333333333333"
    ext_run = "ext_mstage"
    ocr_run = "ocr_mstage"
    now = datetime.now(timezone.utc)
    (Path(s.upload_dir)).mkdir(parents=True, exist_ok=True)
    (Path(s.upload_dir) / f"{vid}.meta.json").write_text('{"project_id": "proj_m", "original_filename": "m.mp4"}', encoding="utf-8")

    # 16-frame math section (0s..45s):
    # - idx 0..3: Question only
    # - idx 4..7: Stage 1 (right-side factorization table)
    # - idx 8..11: Stage 2 (left-side equation "7200 = 2^5 x 3^2 x 5^2" + intermediate "5 x 3 x 3" erased later)
    # - idx 12..15: Stage 3 (left-edge teacher torso next to final "7200 = 2^5 x 3^2 x 5^2" + ".3x3", idx 13-14 clean unobscured)
    fs = FrameStorageService(s)
    meta_list: list[ExtractedFrameMetadata] = []
    ocr_list: list[FrameOCRResult] = []
    tot_b = 0
    for idx in range(16):
        im = np.full((360, 640, 3), (30, 30, 32), dtype=np.uint8)
        cv2.putText(im, "1. Find odd factors of 7200.", (150, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (235, 240, 245), 2)
        if idx >= 4:
            # Right factorization table
            cv2.line(im, (465, 90), (465, 310), (235, 195, 100), 3)
            for r_i, val in enumerate(("2 | 7200", "2 | 3600", "2 | 1800", "3 | 225", "5 | 25")):
                cv2.putText(im, val, (445, 118 + r_i * 40), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (235, 195, 100), 2)
        if idx >= 8:
            # Left formula (present in later frames)
            cv2.putText(im, "7200 = 2^5 x 3^2 x 5^2", (55, 155), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (220, 235, 245), 2)
        if 8 <= idx <= 11:
            # Substantial transient intermediate step written BEFORE erasure in idx >= 12
            cv2.putText(im, "Odd powers: (2+1)(2+1) = 5x3x3", (55, 225), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (215, 230, 240), 2)
        if idx >= 12:
            cv2.putText(im, "Result = 3 x 3 = 9", (95, 285), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (215, 230, 240), 2)
        is_occ = idx == 15
        if is_occ:
            # Extreme left teacher torso + skin near (not over) left formula at final frame
            cv2.rectangle(im, (0, 110), (48, 360), (235, 235, 235), -1)
            cv2.circle(im, (24, 92), 18, (125, 165, 210), -1)

        fid = f"f_{idx + 1:05d}_cccc{idx:04d}"
        fw, fh, fsz, ffmt = fs.save_frame_and_thumbnail(vid, ext_run, fid, im, "png")
        tot_b += fsz
        ts = float(idx * 3.0)
        mm, ss = divmod(ts, 60.0)
        fmt = f"{int(mm):02d}:{ss:06.3f}"
        img_url = f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}"
        meta_list.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                sequence_number=idx + 1,
                source_frame_number=idx + 1,
                timestamp_seconds=ts,
                formatted_timestamp=fmt,
                width=fw,
                height=fh,
                image_format=ffmt,
                image_size_bytes=fsz,
                image_url=img_url,
                thumbnail_url=img_url,
                sharpness_score=94.0,
                brightness_score=40.0,
                contrast_score=14.0,
                visual_change_score=0.0,
                selection_reason="Math state",
                candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                extraction_timestamp=now,
            )
        )
        ocr_list.append(
            FrameOCRResult(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=idx + 1,
                timestamp_seconds=ts,
                formatted_timestamp=fmt,
                processing_status=FrameOCRStatusEnum.SUCCESS,
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                    board_region=BoardRegionSchema(x=0, y=0, width=640, height=360, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
                    detection_confidence=0.95,
                    detection_note="Math board",
                    teacher_obscured_flag=is_occ,
                    occlusion_ratio=0.07 if is_occ else 0.0,
                ),
                raw_text="1. Find odd factors of 7200.",
                cleaned_text="1. Find odd factors of 7200.",
                validated_text="1. Find odd factors of 7200.",
                ocr_confidence=90.0,
                validated_ocr_confidence=90.0,
                math_detected=True,
                board_surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                review_category=OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
                original_image_url=img_url,
                thumbnail_url=img_url,
                updated_at=now,
            )
        )

    fs.save_manifest(
        vid,
        ext_run,
        ExtractionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            original_duration_seconds=45.0,
            original_resolution="640x360",
            original_frame_rate=30.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            output_format="png",
            analyzed_frame_count=16,
            selected_frame_count=16,
            redundant_frame_count=0,
            low_quality_candidate_count=0,
            potential_transition_count=0,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.1,
            generated_storage_bytes=tot_b,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=now,
        ),
        meta_list,
    )
    osvc = OCRStorageService(s)
    osvc.save_results(
        vid,
        ocr_run,
        OCRSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            ocr_engine="tesseract",
            ocr_engine_version="5.3",
            languages_used="eng+hin",
            confidence_threshold=80.0,
            total_target_frames=16,
            processed_frames=16,
            successful_frames=16,
            low_confidence_frames=0,
            empty_text_frames=0,
            failed_frames=0,
            review_required_frames=0,
            started_at=now,
        ),
        ocr_list,
    )

    recon = BoardReconstructionService(s)
    notes = recon.reconstruct(vid)
    sol_blocks = [b for b in notes.blocks if b.block_type in (NoteBlockTypeEnum.HANDWRITTEN_CALCULATION, NoteBlockTypeEnum.BOARD_SNAPSHOT)]
    sol_fids = [b.source_frame_id for b in sol_blocks]
    # Must preserve pre-erasure intermediate stage ("5 x 3 x 3 = 45" in idx 8..11) AND final clean board
    assert len(sol_fids) >= 2
    assert any(fid in {f"f_{i + 1:05d}_cccc{i:04d}" for i in range(8, 12)} for fid in sol_fids)

    # Also verify chronological composite donor on final frame preserves left formula "7200 = 2^5 x 3^2" (instead of pasting earlier blank board)
    final_cb = Path(s.notes_storage_path) / vid / "clean_boards" / f"{sol_fids[-1]}.jpg"
    assert final_cb.is_file()
    final_im = cv2.imread(str(final_cb))
    assert final_im is not None
    # Left formula band (x=55..250, y=140..175) must still contain bright chalk strokes (>180), NOT wiped blank by earlier donor
    assert int(np.count_nonzero(np.max(final_im[140:175, 55:250], axis=2) > 180)) >= 120


def test_phase8_2_add_in_pdf_duplicate_prevention_staleness_and_persistence(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    from app.schemas.notes_schema import CoverageAssociateFrameRequest
    from app.schemas.frame_schema import (
        CandidateEventTypeEnum,
        ExtractedFrameMetadata,
        ExtractionJobStatusEnum,
        ExtractionModeEnum,
        ExtractionSummarySchema,
    )
    from app.schemas.ocr_schema import (
        BoardDetectionMetadata,
        BoardRegionSchema,
        BoardSurfaceTypeEnum,
        FrameOCRResult,
        FrameOCRStatusEnum,
        OCRReviewCategoryEnum,
        OCRSummarySchema,
    )
    from app.services.board_reconstruction_service import BoardReconstructionService
    from app.services.frame_storage_service import FrameStorageService
    from app.services.notes_editor_service import NotesEditorService
    from app.services.ocr_storage_service import OCRStorageService

    vid = "44444444-4444-4444-8444-444444444444"
    ext_run = "ext_cov"
    ocr_run = "ocr_cov"
    now = datetime.now(timezone.utc)
    (Path(s.upload_dir)).mkdir(parents=True, exist_ok=True)
    (Path(s.upload_dir) / f"{vid}.meta.json").write_text('{"project_id": "proj_c", "original_filename": "c.mp4"}', encoding="utf-8")

    fs = FrameStorageService(s)
    fmetas: list[ExtractedFrameMetadata] = []
    focrs: list[FrameOCRResult] = []
    tot_b = 0
    for idx in range(3):
        im = _make_pip_slide_frame(skin_shift=idx * 2)
        fid = f"f_{idx + 1:05d}_dddd{idx:04d}"
        fw, fh, fsz, ffmt = fs.save_frame_and_thumbnail(vid, ext_run, fid, im, "png")
        tot_b += fsz
        ts = float(idx * 5.0)
        img_url = f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}"
        fmetas.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                sequence_number=idx + 1,
                source_frame_number=idx + 1,
                timestamp_seconds=ts,
                formatted_timestamp=f"00:{ts:06.3f}",
                width=fw,
                height=fh,
                image_format=ffmt,
                image_size_bytes=fsz,
                image_url=img_url,
                thumbnail_url=img_url,
                sharpness_score=90.0,
                brightness_score=48.0,
                contrast_score=14.0,
                visual_change_score=0.0,
                selection_reason="Slide",
                candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                extraction_timestamp=now,
            )
        )
        focrs.append(
            FrameOCRResult(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=idx + 1,
                timestamp_seconds=ts,
                formatted_timestamp=f"00:{ts:06.3f}",
                processing_status=FrameOCRStatusEnum.SUCCESS,
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                    board_region=BoardRegionSchema(x=0, y=0, width=800, height=450, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
                    detection_confidence=0.92,
                    detection_note="Board",
                ),
                raw_text="Course Roadmap\nPython Basics",
                cleaned_text="Course Roadmap\nPython Basics",
                validated_text="Course Roadmap\nPython Basics",
                ocr_confidence=90.0,
                validated_ocr_confidence=90.0,
                board_surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                review_category=OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
                original_image_url=img_url,
                thumbnail_url=img_url,
                updated_at=now,
            )
        )

    fs.save_manifest(
        vid,
        ext_run,
        ExtractionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            original_duration_seconds=10.0,
            original_resolution="800x450",
            original_frame_rate=30.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            output_format="png",
            analyzed_frame_count=3,
            selected_frame_count=3,
            redundant_frame_count=0,
            low_quality_candidate_count=0,
            potential_transition_count=0,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.1,
            generated_storage_bytes=tot_b,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=now,
        ),
        fmetas,
    )
    OCRStorageService(s).save_results(
        vid,
        ocr_run,
        OCRSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            ocr_engine="tesseract",
            ocr_engine_version="5.3",
            languages_used="eng+hin",
            confidence_threshold=80.0,
            total_target_frames=3,
            processed_frames=3,
            successful_frames=3,
            low_confidence_frames=0,
            empty_text_frames=0,
            failed_frames=0,
            review_required_frames=0,
            started_at=now,
        ),
        focrs,
    )

    doc = BoardReconstructionService(s).reconstruct(vid)
    pdf_svc = PDFGenerationService(s)
    old_item = pdf_svc.generate_pdf(doc, OutputModeEnum.HYBRID, pdf_job_id="pdf_pre_add")
    assert not old_item.is_outdated

    editor = NotesEditorService(s)
    fid_excl = "f_00002_dddd0001"
    res1 = editor.associate_coverage_frame(
        vid,
        CoverageAssociateFrameRequest(frame_id=fid_excl, create_new_block=True, block_type=NoteBlockTypeEnum.BOARD_SNAPSHOT),
    )
    count_after_first = len(res1.notes.blocks)
    assert res1.block is not None and res1.block.image_ref_type == "original_frame"
    assert Path(s.notes_storage_path, vid, "clean_boards", f"{fid_excl}.jpg").is_file()

    # Second click on same excluded frame must NOT insert a duplicate block
    res2 = editor.associate_coverage_frame(
        vid,
        CoverageAssociateFrameRequest(frame_id=fid_excl, create_new_block=True, block_type=NoteBlockTypeEnum.BOARD_SNAPSHOT),
    )
    assert len(res2.notes.blocks) == count_after_first
    assert [b.sequence_number for b in res2.notes.blocks] == list(range(1, len(res2.notes.blocks) + 1))

    # Previous PDF is now marked outdated, and newly generated PDF includes clean promoted frame
    assert res1.pdf_outdated is True
    hist = editor.job_service.get_pdf_history(vid)
    assert hist.items[0].is_outdated is True
    new_item = pdf_svc.generate_pdf(res2.notes, OutputModeEnum.ORIGINAL_SNAPSHOT, pdf_job_id="pdf_post_add")
    assert new_item.page_count >= 1


def test_phase8_3_upload_to_download_automatic_pipeline_progression(tmp_path: Path) -> None:
    """
    Phase 8.3 mandatory E2E test: Upload -> Video Preparation -> Frame Extraction -> OCR ->
    Board Reconstruction -> Coverage -> Duplicate Removal -> Hybrid PDF -> Direct Download,
    with ZERO manual OCR start, manual reconstruction, or Add in PDF clicks.
    """
    import subprocess
    import json
    import time
    from fastapi.testclient import TestClient
    from app.config import Settings, get_settings
    from app.main import app

    img_dir = tmp_path / "clip_frames"
    img_dir.mkdir(parents=True, exist_ok=True)
    # Build two board states: Q1 stem + options, then Q1 solution step
    for i in range(6):
        cv_im = np.full((360, 640, 3), 24, dtype=np.uint8)
        cv2.putText(cv_im, "1. Find 3/4 of 40 litres", (40, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (240, 240, 240), 2)
        cv2.putText(cv_im, "(a) 20  (b) 30  (c) 40  (d) 10", (40, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (120, 240, 120), 2)
        if i >= 3:
            cv2.putText(cv_im, "(3/4) x 40 = 30", (40, 210), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 220, 255), 2)
        cv2.imwrite(str(img_dir / f"f_{i:02d}.png"), cv_im)

    sample_mp4 = tmp_path / "auto_pipeline_lecture.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-framerate",
            "1",
            "-i",
            str(img_dir / "f_%02d.png"),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(sample_mp4),
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    s = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        notes_storage_path=str(tmp_path / "notes"),
        frame_auto_extract_on_upload=True,
        gemini_api_key="",
        openai_api_key="",
    )
    app.dependency_overrides[get_settings] = lambda: s
    try:
        client = TestClient(app)
        with sample_mp4.open("rb") as fh:
            up_res = client.post(
                "/api/v1/video/upload",
                data={
                    "output_mode": "hybrid",
                    "quality": "balanced",
                    "preserve_intermediate_steps": "true",
                    "auto_extract_frames": "true",
                    "auto_run_ocr": "true",
                    "auto_generate_pdf": "true",
                },
                files={"file": ("auto_pipeline_lecture.mp4", fh, "video/mp4")},
            )
        assert up_res.status_code == 201, up_res.text
        vid = up_res.json()["video_id"]

        # Wait ONLY on passive status polls — zero manual OCR/recon/PDF start calls
        pdf_st = None
        for _ in range(180):
            ps = client.get(f"/api/v1/notes/{vid}/pdf/status")
            if ps.status_code == 200:
                body = ps.json()
                if body.get("pdf_ready") and not body.get("is_outdated"):
                    pdf_st = body
                    break
                if body.get("status") in {"failed", "cancelled"}:
                    raise AssertionError(f"Auto PDF failed: {body}")
            time.sleep(0.5)

        assert pdf_st is not None, "Automatic Upload -> Frame -> OCR -> Hybrid PDF did not finish in time."
        assert pdf_st["output_mode"] == "hybrid"
        pdf_id = pdf_st["latest_pdf"]["pdf_job_id"]

        ens = client.post(f"/api/v1/notes/{vid}/pdf/ensure", json={"output_mode": "hybrid"})
        assert ens.status_code == 200
        assert ens.json()["latest_pdf"]["pdf_job_id"] == pdf_id

        dl = client.get(f"/api/v1/notes/{vid}/pdf/download?pdf_id={pdf_id}&mode=hybrid")
        pv = client.get(f"/api/v1/notes/{vid}/pdf/preview?pdf_id={pdf_id}&mode=hybrid")
        assert dl.status_code == 200 and pv.status_code == 200
        assert dl.content.startswith(b"%PDF-") and dl.content == pv.content
    finally:
        app.dependency_overrides.clear()


def test_phase8_3_ensure_pdf_prevents_stale_wrong_mode_and_duplicates(tmp_path: Path) -> None:
    """
    Ensure POST /pdf/ensure never serves an outdated PDF or wrong output_mode on direct
    Download PDF click, reuses valid matching PDFs idempotently, and rebuilds when outdated.
    """
    import json
    import time
    from fastapi.testclient import TestClient
    from app.config import Settings, get_settings
    from app.main import app
    from app.schemas.frame_schema import CandidateEventTypeEnum, ExtractionJobStatusEnum, ExtractionModeEnum, ExtractionSummarySchema, ExtractedFrameMetadata
    from app.schemas.ocr_schema import OCRSummarySchema, FrameOCRResult, FrameOCRStatusEnum, OCRReviewCategoryEnum, BoardDetectionMetadata, BoardRegionSchema, BoardSurfaceTypeEnum
    from app.services.frame_storage_service import FrameStorageService
    from app.services.ocr_storage_service import OCRStorageService
    from app.services.notes_editor_service import NotesEditorService
    from app.schemas.notes_schema import NotesBlockUpdateRequest

    s = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        notes_storage_path=str(tmp_path / "notes"),
    )
    vid = "83838383-8383-4838-8383-838383838383"
    s.upload_path.mkdir(parents=True, exist_ok=True)
    (s.upload_path / f"{vid}.meta.json").write_text(
        json.dumps({"video_id": vid, "project_id": "proj_ens", "original_filename": "ensure_direct_dl.mp4"}),
        encoding="utf-8",
    )

    ext_run = "ext_ens_01"
    ocr_run = "ocr_ens_01"
    now = datetime.now(timezone.utc)
    fstore = FrameStorageService(s)
    im = np.full((360, 640, 3), 24, dtype=np.uint8)
    cv2.putText(im, "2. Solve x + 5 = 12", (40, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
    fid = "f_00001_eeee0001"
    size_bytes, w, h, ext_fmt = fstore.save_frame_and_thumbnail(vid, ext_run, fid, im, "png")
    fstore.save_manifest(
        vid,
        ext_run,
        ExtractionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            original_duration_seconds=5.0,
            original_resolution="640x360",
            original_frame_rate=30.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            output_format="png",
            analyzed_frame_count=1,
            selected_frame_count=1,
            redundant_frame_count=0,
            low_quality_candidate_count=0,
            potential_transition_count=0,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.1,
            generated_storage_bytes=size_bytes,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=now,
        ),
        [
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                sequence_number=1,
                source_frame_number=1,
                timestamp_seconds=1.0,
                formatted_timestamp="00:01.000",
                image_format=ext_fmt,
                image_size_bytes=size_bytes,
                image_url=f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{vid}/frames/{fid}/thumbnail?run_id={ext_run}",
                width=w,
                height=h,
                sharpness_score=95.0,
                brightness_score=40.0,
                contrast_score=10.0,
                visual_change_score=0.0,
                selection_reason="Initial board state",
                candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                extraction_timestamp=now,
            )
        ],
    )
    OCRStorageService(s).save_results(
        vid,
        ocr_run,
        OCRSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            ocr_engine="tesseract",
            ocr_engine_version="5.3",
            languages_used="eng+hin",
            confidence_threshold=80.0,
            total_target_frames=1,
            processed_frames=1,
            successful_frames=1,
            low_confidence_frames=0,
            empty_text_frames=0,
            failed_frames=0,
            review_required_frames=0,
            started_at=now,
        ),
        [
            FrameOCRResult(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=1,
                timestamp_seconds=1.0,
                formatted_timestamp="00:01.000",
                original_image_url=f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{vid}/frames/{fid}/thumbnail?run_id={ext_run}",
                raw_text="2. Solve x + 5 = 12",
                cleaned_text="2. Solve x + 5 = 12",
                validated_text="2. Solve x + 5 = 12",
                ocr_confidence=95.0,
                validated_ocr_confidence=95.0,
                board_surface_type=BoardSurfaceTypeEnum.BLACKBOARD,
                processing_status=FrameOCRStatusEnum.SUCCESS,
                review_category=OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
                math_detected=True,
                updated_at=now,
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.BLACKBOARD,
                    board_region=BoardRegionSchema(x=0, y=0, width=640, height=360, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
                    detection_confidence=0.95,
                    detection_note="Full board",
                ),
            )
        ],
    )

    app.dependency_overrides[get_settings] = lambda: s
    try:
        client = TestClient(app)

        def _wait_ready() -> dict:
            for _ in range(60):
                st = client.get(f"/api/v1/notes/{vid}/pdf/status").json()
                if st.get("pdf_ready") and not st.get("is_outdated"):
                    return st
                time.sleep(0.2)
            raise AssertionError("Timed out waiting for PDF job.")

        # First ensure builds original-snapshot
        e1 = client.post(f"/api/v1/notes/{vid}/pdf/ensure", json={"output_mode": "original-snapshot"})
        assert e1.status_code == 200
        ori_st = _wait_ready()
        assert ori_st["latest_pdf"]["output_mode"] == "original-snapshot"

        # Switching to hybrid must generate hybrid instead of serving original-snapshot
        e2 = client.post(f"/api/v1/notes/{vid}/pdf/ensure", json={"output_mode": "hybrid"})
        assert e2.status_code == 200
        hyb_st = _wait_ready()
        assert hyb_st["latest_pdf"]["output_mode"] == "hybrid"
        hyb_id = hyb_st["latest_pdf"]["pdf_job_id"]

        # Calling ensure again with hybrid reuses exact PDF without regenerating
        e3 = client.post(f"/api/v1/notes/{vid}/pdf/ensure", json={"output_mode": "hybrid"})
        assert e3.status_code == 200
        assert e3.json()["pdf_ready"] is True
        assert e3.json()["latest_pdf"]["pdf_job_id"] == hyb_id

        # Mutate reconstructed notes -> ensures stale PDF is refreshed automatically instead of downloading stale copy
        editor = NotesEditorService(s)
        ws = editor.get_workspace(vid)
        editor.update_block(vid, ws.notes.blocks[0].block_id, NotesBlockUpdateRequest(text_content="2. Solve x + 5 = 12 (verified)"))
        e4 = client.post(f"/api/v1/notes/{vid}/pdf/ensure", json={"output_mode": "hybrid"})
        assert e4.status_code == 200
        hyb_refreshed = _wait_ready()
        assert hyb_refreshed["latest_pdf"]["pdf_job_id"] != hyb_id
    finally:
        app.dependency_overrides.clear()


def test_phase8_3_multi_stage_math_stages_no_cap_and_clean_teacher_guard(tmp_path: Path) -> None:
    """
    Verify _detect_math_solution_stages preserves >2 earlier math stages chronologically without
    an arbitrary cap, drops incomplete tiny fragments superseded by later clean states, and
    recover_clean_composite blocks higher-occlusion donor tiles from tainting cleaner frames.
    """
    import json
    from app.config import Settings
    from app.schemas.frame_schema import CandidateEventTypeEnum, ExtractionJobStatusEnum, ExtractionModeEnum, ExtractionSummarySchema, ExtractedFrameMetadata
    from app.schemas.ocr_schema import OCRSummarySchema, FrameOCRResult, FrameOCRStatusEnum, OCRReviewCategoryEnum, BoardDetectionMetadata, BoardRegionSchema, BoardSurfaceTypeEnum
    from app.services.board_composite_service import BoardCompositeService
    from app.services.board_reconstruction_service import BoardReconstructionService
    from app.services.frame_storage_service import FrameStorageService
    from app.services.ocr_storage_service import OCRStorageService

    s = Settings(
        upload_dir=str(tmp_path / "uploads"),
        output_dir=str(tmp_path / "outputs"),
        prepared_dir=str(tmp_path / "outputs" / "prepared"),
        frame_storage_path=str(tmp_path / "frames"),
        ocr_storage_path=str(tmp_path / "ocr"),
        notes_storage_path=str(tmp_path / "notes"),
    )
    vid = "84848484-8484-4848-8484-848484848484"
    s.upload_path.mkdir(parents=True, exist_ok=True)
    (s.upload_path / f"{vid}.meta.json").write_text(
        json.dumps({"video_id": vid, "project_id": "proj_ms", "original_filename": "multi_stage_math.mp4"}),
        encoding="utf-8",
    )

    ext_run = "ext_ms_01"
    ocr_run = "ocr_ms_01"
    now = datetime.now(timezone.utc)
    fstore = FrameStorageService(s)

    # Synthetic multi-stage math lecture over 40s (4 distinct pedagogical stages > old cap of 2)
    frames_meta: list[ExtractedFrameMetadata] = []
    ocr_results: list[FrameOCRResult] = []
    stage_timestamps = [0.0, 4.0, 8.0, 12.0, 16.0, 20.0, 24.0, 28.0, 32.0, 36.0, 40.0]
    total_sz = 0
    for idx, ts in enumerate(stage_timestamps, start=1):
        im = np.full((360, 640, 3), 24, dtype=np.uint8)
        cv2.putText(im, "1. Solve multi-stage problem", (180, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (240, 240, 240), 2)
        if idx == 2:
            # Stage A: Early setup table (kept cleanly)
            cv2.putText(im, "Table: 100 | 50 | 25", (420, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (80, 210, 255), 2)
        elif idx in (3, 4):
            # Stage B: Table + formula written before erased scratch work
            cv2.putText(im, "Table: 100 | 50 | 25", (420, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (80, 210, 255), 2)
            cv2.putText(im, "Formula: 2^2 x 5^2", (40, 135), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 230, 255), 2)
        elif idx in (5, 6):
            # Stage C: Pre-erasure intermediate steps later erased
            cv2.putText(im, "Table: 100 | 50 | 25", (420, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (80, 210, 255), 2)
            cv2.putText(im, "Formula: 2^2 x 5^2", (40, 135), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 230, 255), 2)
            cv2.putText(im, "Step1: 3 x 3 x 9 = 81", (40, 205), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 0), 2)
        elif idx in (7, 8):
            # Stage D: Alternate pre-erasure calculation before final cancellation
            cv2.putText(im, "Table: 100 | 50 | 25", (420, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (80, 210, 255), 2)
            cv2.putText(im, "Cancel: (12x9)/4 = 27", (40, 260), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 180), 2)
        elif idx >= 9:
            # Final board state (earlier intermediate calculations erased)
            cv2.putText(im, "Table: 100 | 50 | 25", (420, 140), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (80, 210, 255), 2)
            cv2.putText(im, "Ans = 27 (c)", (60, 310), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (80, 255, 80), 2)

        fid = f"f_{idx:05d}_8300{idx:04d}"
        size_bytes, w, h, ext_fmt = fstore.save_frame_and_thumbnail(vid, ext_run, fid, im, "png")
        total_sz += size_bytes
        frames_meta.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                sequence_number=idx,
                source_frame_number=idx,
                timestamp_seconds=ts,
                formatted_timestamp=f"00:{int(ts):02d}.000",
                image_format=ext_fmt,
                image_size_bytes=size_bytes,
                image_url=f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{vid}/frames/{fid}/thumbnail?run_id={ext_run}",
                width=w,
                height=h,
                sharpness_score=95.0,
                brightness_score=40.0,
                contrast_score=10.0,
                visual_change_score=0.15 if idx > 1 else 0.0,
                selection_reason="Stage evolution",
                candidate_event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                extraction_timestamp=now,
            )
        )
        ocr_results.append(
            FrameOCRResult(
                frame_id=fid,
                video_id=vid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=idx,
                timestamp_seconds=ts,
                formatted_timestamp=f"00:{int(ts):02d}.000",
                original_image_url=f"/api/v1/video/{vid}/frames/{fid}/image?run_id={ext_run}",
                thumbnail_url=f"/api/v1/video/{vid}/frames/{fid}/thumbnail?run_id={ext_run}",
                raw_text="1. Solve multi-stage problem\n(a) 18\n(b) 27",
                cleaned_text="1. Solve multi-stage problem\n(a) 18\n(b) 27",
                validated_text="1. Solve multi-stage problem\n(a) 18\n(b) 27",
                ocr_confidence=92.0,
                validated_ocr_confidence=92.0,
                board_surface_type=BoardSurfaceTypeEnum.BLACKBOARD,
                processing_status=FrameOCRStatusEnum.SUCCESS,
                review_category=OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT,
                math_detected=True,
                updated_at=now,
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.BLACKBOARD,
                    board_region=BoardRegionSchema(x=0, y=0, width=640, height=360, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0),
                    detection_confidence=0.95,
                    detection_note="Full board",
                ),
            )
        )

    fstore.save_manifest(
        vid,
        ext_run,
        ExtractionSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            original_duration_seconds=40.0,
            original_resolution="640x360",
            original_frame_rate=30.0,
            extraction_mode=ExtractionModeEnum.BALANCED,
            configured_sample_fps=2.0,
            output_format="png",
            analyzed_frame_count=len(frames_meta),
            selected_frame_count=len(frames_meta),
            redundant_frame_count=0,
            low_quality_candidate_count=0,
            potential_transition_count=0,
            possible_erasure_count=0,
            total_extraction_duration_seconds=0.1,
            generated_storage_bytes=total_sz,
            processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            started_at=now,
        ),
        frames_meta,
    )
    OCRStorageService(s).save_results(
        vid,
        ocr_run,
        OCRSummarySchema(
            video_id=vid,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            ocr_engine="tesseract",
            ocr_engine_version="5.3",
            languages_used="eng+hin",
            confidence_threshold=80.0,
            total_target_frames=len(ocr_results),
            processed_frames=len(ocr_results),
            successful_frames=len(ocr_results),
            low_confidence_frames=0,
            empty_text_frames=0,
            failed_frames=0,
            review_required_frames=0,
            started_at=now,
        ),
        ocr_results,
    )

    recon = BoardReconstructionService(s)
    doc = recon.reconstruct(vid)
    vis_blocks = [b for b in doc.blocks if b.block_type in (NoteBlockTypeEnum.HANDWRITTEN_CALCULATION, NoteBlockTypeEnum.BOARD_SNAPSHOT)]
    # Old max_earlier_stages=2 cap would emit <=3 total blocks; uncapped stage detector preserves all distinct erased stages + final
    assert len(vis_blocks) >= 3
    picked_seqs = [int(b.source_frame_id.split("_")[1]) for b in vis_blocks]
    assert any(seq in (3, 4, 5, 6) for seq in picked_seqs)
    assert any(seq in (7, 8) for seq in picked_seqs)
    assert any(seq >= 9 for seq in picked_seqs)

    # Also verify clean target frame never receives pixels from an occluded teacher frame
    comp_svc = BoardCompositeService(s.tesseract_path)
    clean_bg = np.full((240, 420, 3), 24, dtype=np.uint8)
    clean_tgt = clean_bg.copy()
    cv2.putText(clean_tgt, "3/4 x 40 = 30", (80, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    noisy_donor = clean_tgt.copy()
    cv2.rectangle(noisy_donor, (0, 80), (140, 239), (240, 240, 240), -1)  # white shirt blob
    sec_d = [
        {"frame_id": "d_clean", "sequence_number": 1},
        {"frame_id": "d_noisy", "sequence_number": 2},
        {"frame_id": "d_tgt", "sequence_number": 3},
    ]
    lookup = {"d_clean": clean_bg, "d_noisy": noisy_donor, "d_tgt": clean_tgt}
    res_comp = comp_svc.recover_clean_composite(sec_d, sec_d[2], lambda it: lookup[it["frame_id"]])
    assert res_comp is not None
    # Verify white shirt from d_noisy did not leak into clean_tgt
    assert float(np.mean(res_comp.image_bgr[90:220, 10:70])) < 40.0


def test_phase8_3_empty_board_and_teacher_removal_v2() -> None:
    """
    Verify v2 empty-board canvas estimation + teacher/shirt/head segmentation removes a
    teacher standing on the same side across most section frames without erasing external math.
    """
    comp_svc = BoardCompositeService()
    h, w = 240, 420
    clean_base = np.full((h, w, 3), (44, 38, 36), dtype=np.uint8)
    cv2.putText(clean_base, "1. 7200 = 2^5 x 3^2", (175, 45), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (230, 235, 240), 2)

    # Empty board frames from another section (no teacher on left)
    other_q_a = np.full((h, w, 3), (44, 38, 36), dtype=np.uint8)
    other_q_b = other_q_a.copy()
    cv2.rectangle(other_q_b, (280, 120), (419, 239), (240, 240, 240), -1)  # teacher moved to far right

    sec_frames = []
    for seq in range(1, 7):
        im = clean_base.copy()
        cv2.putText(im, "3 x 3 = 9", (190, 130), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 230, 255), 2)
        # Teacher stands on the left side across ALL 6 frames of this question
        cv2.rectangle(im, (0, 120), (115, 239), (242, 242, 242), -1)  # white shirt
        cv2.ellipse(im, (60, 88), (24, 30), 0, 0, 360, (125, 145, 195), -1)  # face skin in BGR
        sec_frames.append({"frame_id": f"q1_{seq}", "sequence_number": seq, "img": im})

    vbg = comp_svc.estimate_empty_board_canvas([clean_base, other_q_a, other_q_b] + [f["img"] for f in sec_frames])
    assert vbg is not None
    # Left region should recover bare dark chalkboard instead of baking the white shirt into vbg
    assert float(np.mean(vbg[120:230, 10:100])) < 65.0

    res = comp_svc.recover_clean_composite(sec_frames, sec_frames[-1], lambda d: d["img"], video_empty_bg=vbg)
    assert res is not None
    # White shirt and face on left must be cleanly removed while external math remains intact
    assert float(np.mean(res.image_bgr[70:230, 10:105])) < 65.0
    assert float(np.max(res.image_bgr[110:145, 185:320])) > 180.0


def test_phase8_3_pdf_quality_gate_and_duplicate_skip(tmp_path: Path) -> None:
    """Verify PDF quality gate validates completeness, clean images, and duplicate snapshot prevention."""
    s = _settings(tmp_path)
    storage = NotesStorageService(s)
    pdf_svc = PDFGenerationService(s)
    vid = "88888888-8888-4888-8888-888888888888"

    img_clean = np.full((360, 640, 3), (44, 38, 36), dtype=np.uint8)
    cv2.putText(img_clean, "3/4 x 40 = 30", (80, 180), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 230, 255), 2)
    p1 = storage.clean_board_path(vid, "f_00001", create=True)
    p2 = storage.clean_board_path(vid, "f_00002", create=True)
    cv2.imwrite(str(p1), img_clean)
    cv2.imwrite(str(p2), img_clean)  # Unchanged duplicate visual snapshot

    now = datetime.now(timezone.utc)
    blocks = [
        ReconstructedBoardBlockSchema(
            block_id="q1",
            video_id=vid,
            source_type="file",
            sequence_number=1,
            block_type=NoteBlockTypeEnum.QUESTION,
            state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=1.0,
            formatted_timestamp="00:01",
            text_content="1. किसी टंकी का 3/4 भाग पानी से भरा हुआ है।\n3/4 of a tank is filled with water.",
        ),
        ReconstructedBoardBlockSchema(
            block_id="m1",
            video_id=vid,
            source_type="file",
            sequence_number=2,
            block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=1.0,
            formatted_timestamp="00:01",
            text_content="(a) 36 litres/लीटर\n(b) 42 litres/लीटर\n(c) 40 litres/लीटर\n(d) 38 litres/लीटर",
        ),
        ReconstructedBoardBlockSchema(
            block_id="s1",
            video_id=vid,
            source_type="file",
            sequence_number=3,
            block_type=NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
            source_frame_id="f_00001",
            timestamp_seconds=5.0,
            formatted_timestamp="00:05",
            text_content="",
            image_ref_type="original_frame",
            image_url=f"/api/v1/notes/{vid}/frames/f_00001/clean-image",
        ),
        ReconstructedBoardBlockSchema(
            block_id="s2_dup",
            video_id=vid,
            source_type="file",
            sequence_number=4,
            block_type=NoteBlockTypeEnum.BOARD_SNAPSHOT,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
            source_frame_id="f_00002",
            timestamp_seconds=9.0,
            formatted_timestamp="00:09",
            text_content="",
            image_ref_type="original_frame",
            image_url=f"/api/v1/notes/{vid}/frames/f_00002/clean-image",
        ),
    ]
    doc = ReconstructedNotesResponse(
        video_id=vid,
        project_title="Gate Check",
        subject="Maths",
        source_type="file",
        source_attribution="gate.mp4",
        summary=ReconstructionSummarySchema(
            video_id=vid,
            source_type="file",
            extraction_run_id="ext_gate_01",
            ocr_run_id="ocr_gate_01",
            source_content_version="v1",
            reconstruction_version="8.3",
            total_input_frames=2,
            deduplicated_frames=0,
            total_blocks=4,
            manual_correction_blocks=0,
            math_equation_blocks=1,
            diagram_snapshot_blocks=1,
            erasure_preserved_blocks=0,
            occlusion_recovered_blocks=0,
            review_required_blocks=0,
            unresolved_blocks=0,
            average_confidence=92.0,
            duration_seconds=0.1,
            generated_at=now,
        ),
        blocks=blocks,
        total_blocks=4,
        review_required_blocks=0,
    )
    item = pdf_svc.generate_pdf(doc, output_mode=OutputModeEnum.HYBRID, pdf_job_id="pdf_gate_ok")
    assert item.quality_gate_passed is True
    assert item.quality_warnings == []
    assert "Teacher's Board Solution" in (PdfReader(storage.pdf_file_path(vid, item.pdf_job_id, "hybrid", False)).pages[0].extract_text() or "")

    # Original Snapshot must deduplicate identical consecutive board frames (emit only 1 image)
    snap_item = pdf_svc.generate_pdf(doc, output_mode=OutputModeEnum.ORIGINAL_SNAPSHOT, pdf_job_id="pdf_snap_dedup")
    assert snap_item.quality_gate_passed is True
    assert "Board Snapshot 2" not in (PdfReader(storage.pdf_file_path(vid, snap_item.pdf_job_id, "original-snapshot", False)).pages[0].extract_text() or "")

    # Verify quality gate catches residual skin contamination if an uncleaned teacher photo is passed
    contaminated = img_clean.copy()
    cv2.ellipse(contaminated, (80, 120), (45, 55), 0, 0, 360, (125, 145, 195), -1)
    _, raw_bad = cv2.imencode(".jpg", contaminated)
    bad_ok, bad_warns = pdf_svc._validate_pdf_quality(
        storage.pdf_file_path(vid, item.pdf_job_id, "hybrid", False),
        doc,
        OutputModeEnum.HYBRID,
        [raw_bad.tobytes()],
    )
    assert bad_ok is False
    assert any("residual skin/teacher region" in w for w in bad_warns)



