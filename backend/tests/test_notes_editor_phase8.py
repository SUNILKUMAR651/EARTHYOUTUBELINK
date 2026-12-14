import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient
from pypdf import PdfReader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings, get_settings
from app.main import app
from app.schemas.frame_schema import (
    CandidateEventTypeEnum,
    ExtractedFrameMetadata,
    ExtractionJobStatusEnum,
    ExtractionModeEnum,
    ExtractionSummarySchema,
)
from app.schemas.notes_schema import (
    BoardStateChangeTypeEnum,
    ContentProvenanceEnum,
    FrameCoverageEntrySchema,
    NoteBlockTypeEnum,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
    ReconstructionSummarySchema,
    ReviewVerificationStatusEnum,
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
from app.schemas.video_schema import OutputModeEnum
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
    )


def _seed_editor_fixture(
    settings: Settings,
    video_id: str = "88888888-8888-4888-8888-888888888888",
    project_id: str = "proj-phase8-test",
) -> str:
    ext_run = "ext_p8_001"
    ocr_run = "ocr_p8_001"
    frame_storage = FrameStorageService(settings)
    ocr_storage = OCRStorageService(settings)
    notes_storage = NotesStorageService(settings)

    settings.upload_path.mkdir(parents=True, exist_ok=True)
    settings.output_path.mkdir(parents=True, exist_ok=True)
    meta_file = settings.upload_path / f"{video_id}.meta.json"
    meta_file.write_text(
        json.dumps(
            {
                "video_id": video_id,
                "original_filename": "phase8_math_fixture.mp4",
                "output_mode": "hybrid",
                "project_id": project_id,
            }
        ),
        encoding="utf-8",
    )

    store_file = settings.output_path / "projects_store.json"
    store_file.write_text(
        json.dumps(
            {
                "projects": [
                    {
                        "id": project_id,
                        "title": "Initial Fixture Lecture",
                        "subject": "Mathematics",
                        "backendVideoId": video_id,
                        "sourceType": "file",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    frame_meta: list[ExtractedFrameMetadata] = []
    ocr_results: list[FrameOCRResult] = []
    texts = [
        ("Q1. यदि किसी संख्या का 374 भाग 60 है?", 62.0),
        ("(a) 75\n(b) 80\n(d) 90", 45.0),
        ("Excluded intermediate duplicate board frame with handwriting 2^5 = 32", 88.0),
    ]

    for idx, (txt, conf) in enumerate(texts, start=1):
        fid = f"f_{idx:05d}"
        canvas = np.full((360, 640, 3), 245, dtype=np.uint8)
        cv2.putText(canvas, f"Board Frame {idx}", (30, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 30, 120), 2)
        w, h, size_bytes, ext_fmt = frame_storage.save_frame_and_thumbnail(video_id, ext_run, fid, canvas, "jpg")

        clean_path = notes_storage.clean_board_path(video_id, fid, create=True)
        cv2.imwrite(str(clean_path), canvas)

        img_url = f"/api/v1/video/{video_id}/frames/{fid}/image?run_id={ext_run}"
        frame_meta.append(
            ExtractedFrameMetadata(
                frame_id=fid,
                video_id=video_id,
                project_id=project_id,
                extraction_run_id=ext_run,
                sequence_number=idx,
                source_frame_number=idx * 10,
                timestamp_seconds=float(idx * 5),
                formatted_timestamp=f"00:{idx * 5:02d}",
                width=w,
                height=h,
                image_format=ext_fmt,
                image_size_bytes=size_bytes,
                image_url=img_url,
                thumbnail_url=f"/api/v1/video/{video_id}/frames/{fid}/thumbnail?run_id={ext_run}",
                sharpness_score=95.0,
                brightness_score=190.0,
                contrast_score=50.0,
                visual_change_score=0.45,
                selection_reason="Phase 8 fixture board state",
                candidate_event_type=CandidateEventTypeEnum.VISUAL_CHANGE,
                extraction_timestamp=datetime.now(timezone.utc),
            )
        )
        ocr_results.append(
            FrameOCRResult(
                project_id=project_id,
                video_id=video_id,
                frame_id=fid,
                extraction_run_id=ext_run,
                ocr_run_id=ocr_run,
                sequence_number=idx,
                timestamp_seconds=float(idx * 5),
                formatted_timestamp=f"00:{idx * 5:02d}",
                original_image_url=img_url,
                thumbnail_url=f"/api/v1/video/{video_id}/frames/{fid}/thumbnail?run_id={ext_run}",
                board_detection=BoardDetectionMetadata(
                    surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                    board_region=BoardRegionSchema(
                        x=0, y=0, width=640, height=360,
                        norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0,
                    ),
                    detection_confidence=0.92,
                    detection_note="Full board fixture region",
                ),
                raw_text=txt,
                validated_text=txt,
                ocr_confidence=conf,
                board_surface_type=BoardSurfaceTypeEnum.WHITEBOARD,
                processing_status=FrameOCRStatusEnum.SUCCESS if conf >= 50.0 else FrameOCRStatusEnum.LOW_CONFIDENCE,
                review_category=(
                    OCRReviewCategoryEnum.LOW_CONFIDENCE_TEXT
                    if conf < 50.0
                    else OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT
                ),
                updated_at=datetime.now(timezone.utc),
            )
        )

    ext_summary = ExtractionSummarySchema(
        video_id=video_id,
        project_id=project_id,
        extraction_run_id=ext_run,
        original_duration_seconds=20.0,
        original_resolution="640x360",
        original_frame_rate=30.0,
        extraction_mode=ExtractionModeEnum.BALANCED,
        configured_sample_fps=1.0,
        output_format="jpg",
        analyzed_frame_count=len(frame_meta),
        selected_frame_count=len(frame_meta),
        redundant_frame_count=0,
        low_quality_candidate_count=0,
        potential_transition_count=1,
        possible_erasure_count=0,
        total_extraction_duration_seconds=0.2,
        generated_storage_bytes=4096,
        processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
        started_at=datetime.now(timezone.utc),
    )
    frame_storage.save_manifest(video_id, ext_run, ext_summary, frame_meta)

    ocr_summary = OCRSummarySchema(
        video_id=video_id,
        project_id=project_id,
        extraction_run_id=ext_run,
        ocr_run_id=ocr_run,
        ocr_engine="tesseract",
        ocr_engine_version="5.3",
        languages_used="eng+hin",
        confidence_threshold=60.0,
        total_target_frames=len(ocr_results),
        processed_frames=len(ocr_results),
        successful_frames=len(ocr_results) - 1,
        low_confidence_frames=1,
        empty_text_frames=0,
        failed_frames=0,
        review_required_frames=1,
        started_at=datetime.now(timezone.utc),
    )
    ocr_storage.save_results(video_id, ocr_run, ocr_summary, ocr_results)

    live_ver = notes_storage.compute_source_content_version(video_id, ext_run, ocr_run)
    blocks = [
        ReconstructedBoardBlockSchema(
            block_id="blk_0001_q1",
            project_id=project_id,
            video_id=video_id,
            source_type="file",
            sequence_number=1,
            block_type=NoteBlockTypeEnum.QUESTION,
            state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            related_frame_ids=["f_00001"],
            timestamp_seconds=5.0,
            formatted_timestamp="00:05",
            text_content=texts[0][0],
            raw_text_snapshot=texts[0][0],
            image_ref_type="processed_board",
            image_url=f"/api/v1/notes/{video_id}/frames/f_00001/clean-image",
            fallback_image_url=f"/api/v1/video/{video_id}/frames/f_00001.jpg",
            ocr_confidence=62.0,
            manual_correction_status="unmodified",
            review_status="approved",
            math_detected=True,
        ),
        ReconstructedBoardBlockSchema(
            block_id="blk_0002_mcq",
            project_id=project_id,
            video_id=video_id,
            source_type="file",
            sequence_number=2,
            block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00002",
            related_frame_ids=["f_00002"],
            timestamp_seconds=10.0,
            formatted_timestamp="00:10",
            text_content=texts[1][0],
            raw_text_snapshot=texts[1][0],
            image_ref_type="processed_board",
            image_url=f"/api/v1/notes/{video_id}/frames/f_00002/clean-image",
            fallback_image_url=f"/api/v1/video/{video_id}/frames/f_00002.jpg",
            ocr_confidence=45.0,
            manual_correction_status="unmodified",
            review_status="review_required",
            math_detected=False,
        ),
    ]
    cov = [
        FrameCoverageEntrySchema(frame_id="f_00001", sequence_number=1, timestamp_seconds=5.0, included=True, role="question", reason="Selected question block"),
        FrameCoverageEntrySchema(frame_id="f_00002", sequence_number=2, timestamp_seconds=10.0, included=True, role="mcq_options", reason="Selected MCQ block"),
        FrameCoverageEntrySchema(frame_id="f_00003", sequence_number=3, timestamp_seconds=15.0, included=False, role="collapsed", reason="Duplicate threshold collapsed"),
    ]
    rec_doc = ReconstructedNotesResponse(
        video_id=video_id,
        project_id=project_id,
        project_title="Initial Fixture Lecture",
        subject="Mathematics",
        source_type="file",
        source_attribution="phase8_math_fixture.mp4",
        summary=ReconstructionSummarySchema(
            project_id=project_id,
            video_id=video_id,
            source_type="file",
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            source_content_version=live_ver,
            reconstruction_version="6.0",
            total_input_frames=3,
            deduplicated_frames=1,
            total_blocks=2,
            manual_correction_blocks=0,
            math_equation_blocks=1,
            diagram_snapshot_blocks=0,
            erasure_preserved_blocks=0,
            occlusion_recovered_blocks=0,
            review_required_blocks=1,
            unresolved_blocks=0,
            average_confidence=53.5,
            duration_seconds=0.1,
            generated_at=datetime.now(timezone.utc),
        ),
        blocks=blocks,
        total_blocks=2,
        review_required_blocks=1,
        is_outdated=False,
        included_frames_count=2,
        excluded_frames_count=1,
        frame_coverage_report=cov,
    )
    notes_storage.save_reconstruction(rec_doc)

    # Seed one baseline Hybrid PDF so staleness & history preservation are verified
    pdf_service = PDFGenerationService(settings)
    pdf_service.generate_pdf(rec_doc, output_mode=OutputModeEnum.HYBRID, pdf_job_id="pdf_base_hybrid")
    return video_id


def test_phase8_editor_crud_mcq_restore_coverage_and_pdf_modes(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    vid = _seed_editor_fixture(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        client = TestClient(app)

        # 1. Load editor workspace & check initial incomplete MCQ warning + progress
        ws_res = client.get(f"/api/v1/notes/{vid}/editor")
        assert ws_res.status_code == 200
        ws = ws_res.json()
        assert ws["review_progress"]["total_blocks"] == 2
        assert ws["review_progress"]["pending_review_count"] == 1
        assert ws["review_progress"]["low_confidence_count"] == 1
        mcq_blk = ws["notes"]["blocks"][1]
        assert mcq_blk["mcq_metadata"]["incomplete_sequence"] is True
        assert mcq_blk["mcq_metadata"]["missing_labels"] == ["c"]

        # 2. Update lecture title -> persists to project_store and marks PDF outdated
        t_res = client.put(
            f"/api/v1/notes/{vid}/editor/title",
            json={"project_title": "Percentage Hindi & Fractions", "subject": "Arithmetic"},
        )
        assert t_res.status_code == 200
        assert t_res.json()["notes"]["project_title"] == "Percentage Hindi & Fractions"
        assert t_res.json()["pdf_outdated"] is True

        # 3. Edit block 1 (fix 374 -> 3/4 in Hindi) & check optimistic 409 guard
        q_blk = ws["notes"]["blocks"][0]
        stale_res = client.put(
            f"/api/v1/notes/{vid}/editor/blocks/{q_blk['block_id']}",
            json={"text_content": "Bad overwrite", "expected_version": 999},
        )
        assert stale_res.status_code == 409

        upd_q = client.put(
            f"/api/v1/notes/{vid}/editor/blocks/{q_blk['block_id']}",
            json={
                "text_content": "Q1. यदि किसी संख्या का 3/4 भाग 60 है?",
                "expected_version": q_blk["version"],
                "correction_note": "Fixed fraction 3/4 against board frame",
            },
        )
        assert upd_q.status_code == 200
        assert upd_q.json()["block"]["verification_status"] == "manually_corrected"
        assert upd_q.json()["block"]["raw_text_snapshot"] == "Q1. यदि किसी संख्या का 374 भाग 60 है?"

        # 4. Complete MCQ block dynamically (supporting 4 options and explicit marked answer)
        upd_mcq = client.put(
            f"/api/v1/notes/{vid}/editor/blocks/{mcq_blk['block_id']}",
            json={
                "mcq_options": [
                    {"label": "a", "text": "75"},
                    {"label": "b", "text": "80"},
                    {"label": "c", "text": "85"},
                    {"label": "d", "text": "90"},
                ],
                "visible_marked_answer": "b",
                "verification_status": "verified",
            },
        )
        assert upd_mcq.status_code == 200
        assert upd_mcq.json()["block"]["mcq_metadata"]["incomplete_sequence"] is False
        assert upd_mcq.json()["block"]["mcq_metadata"]["visible_marked_answer"] == "b"

        # 5. Add new Solution block with exponent 2^5, reorder, confirm delete & restore
        add_res = client.post(
            f"/api/v1/notes/{vid}/editor/blocks",
            json={
                "block_type": "solution",
                "text_content": "Solution: 2^5 + 3/4 = 32.75",
                "insert_after_block_id": mcq_blk["block_id"],
            },
        )
        assert add_res.status_code == 201
        added_blk = add_res.json()["block"]
        assert added_blk["is_manually_added"] is True

        # Reorder & invalid reorder rejection
        bad_reorder = client.put(
            f"/api/v1/notes/{vid}/editor/blocks/reorder",
            json={"block_ids": [q_blk["block_id"]]},
        )
        assert bad_reorder.status_code == 400

        new_order = [q_blk["block_id"], added_blk["block_id"], mcq_blk["block_id"]]
        ok_reorder = client.put(
            f"/api/v1/notes/{vid}/editor/blocks/reorder",
            json={"block_ids": new_order},
        )
        assert ok_reorder.status_code == 200
        assert [b["block_id"] for b in ok_reorder.json()["notes"]["blocks"]] == new_order

        # Delete manually added block
        del_res = client.delete(f"/api/v1/notes/{vid}/editor/blocks/{added_blk['block_id']}")
        assert del_res.status_code == 200
        assert len(del_res.json()["notes"]["blocks"]) == 2

        # Create another solution block kept for PDF check
        add2 = client.post(
            f"/api/v1/notes/{vid}/editor/blocks",
            json={
                "block_type": "solution",
                "text_content": "Verified Step: x * (3/4) = 60 => x = 80 and 2^5 = 32",
                "insert_after_block_id": mcq_blk["block_id"],
            },
        )
        assert add2.status_code == 201

        # 6. Inspect frame evidence + neighbor candidates (no local path exposure)
        ev_res = client.get(f"/api/v1/notes/{vid}/frames/f_00002/evidence")
        assert ev_res.status_code == 200
        ev = ev_res.json()
        assert ev["prev_frame_id"] == "f_00001"
        assert ev["next_frame_id"] == "f_00003"
        assert len(ev["neighbor_candidates"]) == 2
        assert "C:\\" not in json.dumps(ev)

        # 7. Promote excluded frame f_00003 from coverage report
        cov_res = client.post(
            f"/api/v1/notes/{vid}/editor/coverage/associate",
            json={"frame_id": "f_00003", "create_new_block": True, "block_type": "formula"},
        )
        assert cov_res.status_code == 200
        assert cov_res.json()["notes"]["excluded_frames_count"] == 0
        assert cov_res.json()["notes"]["included_frames_count"] == 3

        # 8. Bulk verify skips low confidence unless allowed
        # First add a low-confidence block via restore on q_blk then re-edit, wait test restore on q_blk:
        # Verify Board Exact, Hybrid, and Original Snapshot PDFs reflect Phase 8 rules
        rec_latest = ReconstructedNotesResponse.model_validate(cov_res.json()["notes"])
        pdf_svc = PDFGenerationService(settings)

        be_item = pdf_svc.generate_pdf(rec_latest, output_mode=OutputModeEnum.BOARD_EXACT, pdf_job_id="pdf_be_p8")
        hy_item = pdf_svc.generate_pdf(rec_latest, output_mode=OutputModeEnum.HYBRID, pdf_job_id="pdf_hy_p8")
        os_item = pdf_svc.generate_pdf(rec_latest, output_mode=OutputModeEnum.ORIGINAL_SNAPSHOT, pdf_job_id="pdf_os_p8")

        storage = NotesStorageService(settings)
        hy_text = "\n".join(p.extract_text() or "" for p in PdfReader(storage.pdf_file_path(vid, hy_item.pdf_job_id, "hybrid", False)).pages)
        be_text = "\n".join(p.extract_text() or "" for p in PdfReader(storage.pdf_file_path(vid, be_item.pdf_job_id, "board-exact", False)).pages)
        os_text = "\n".join(p.extract_text() or "" for p in PdfReader(storage.pdf_file_path(vid, os_item.pdf_job_id, "original-snapshot", False)).pages)

        assert "3/4" in hy_text and "3/4" in be_text
        assert "(c) 85" in hy_text
        # Original Snapshot must NOT replace visual evidence with manual text-only block
        assert "Verified Step:" not in os_text

        # Historical baseline PDF remains intact in history
        hist_res = client.get(f"/api/v1/notes/{vid}/pdf/history")
        assert hist_res.status_code == 200
        job_ids = {i["pdf_job_id"] for i in hist_res.json()["items"]}
        assert {"pdf_base_hybrid", "pdf_be_p8", "pdf_hy_p8", "pdf_os_p8"}.issubset(job_ids)

        # 9. Restore original text on q_blk
        rest_res = client.post(f"/api/v1/notes/{vid}/editor/blocks/{q_blk['block_id']}/restore")
        assert rest_res.status_code == 200
        assert rest_res.json()["block"]["text_content"] == "Q1. यदि किसी संख्या का 374 भाग 60 है?"
        assert rest_res.json()["block"]["manual_correction_status"] == "unmodified"

        # 10. Confirm voice endpoints stay permanently 404
        assert client.get(f"/api/v1/notes/{vid}/transcript").status_code == 404
        assert client.post(f"/api/v1/notes/{vid}/audio/extract").status_code == 404
    finally:
        app.dependency_overrides.pop(get_settings, None)


def test_phase8_bulk_verify_3_and_5_options_and_rebuild_retention(tmp_path: Path) -> None:
    from app.services.notes_editor_service import analyze_mcq_block
    from app.services.notes_job_service import NotesJobService

    settings = _make_settings(tmp_path)
    vid = _seed_editor_fixture(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        client = TestClient(app)

        # Bulk verify skips low_confidence blk_0002_mcq but verifies pending blk_0001_q1
        bv = client.post(
            f"/api/v1/notes/{vid}/editor/blocks/bulk-verify",
            json={"include_pending_only": False, "allow_low_confidence": False},
        )
        assert bv.status_code == 200
        prog = bv.json()["review_progress"]
        assert prog["verified_count"] == 1
        assert prog["low_confidence_count"] == 1

        # Invalid block_id is cleanly rejected with 400
        bad_id = client.put(
            f"/api/v1/notes/{vid}/editor/blocks/..%2Fbad",
            json={"text_content": "invalid"},
        )
        assert bad_id.status_code in {400, 404}

        # Dynamic MCQ sequence analyzer supports 3-option and 5-option MCQs cleanly
        three_opt = ReconstructedBoardBlockSchema(
            block_id="blk_3",
            video_id=vid,
            source_type="file",
            sequence_number=1,
            block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=1.0,
            formatted_timestamp="00:01",
            text_content="(a) 10\n(b) 20\n(c) 30",
        )
        meta3 = analyze_mcq_block(three_opt)
        assert meta3.incomplete_sequence is False
        assert len(meta3.options) == 3

        five_opt_missing_c = ReconstructedBoardBlockSchema(
            block_id="blk_5",
            video_id=vid,
            source_type="file",
            sequence_number=1,
            block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
            state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
            content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
            source_frame_id="f_00001",
            timestamp_seconds=1.0,
            formatted_timestamp="00:01",
            text_content="(a) 1\n(b) 2\n(d) 4\n(e) 5",
        )
        meta5 = analyze_mcq_block(five_opt_missing_c)
        assert meta5.incomplete_sequence is True
        assert meta5.missing_labels == ["c"]

        # Edit block, reload storage and apply_saved_editor_state to confirm rebuild retention
        client.put(
            f"/api/v1/notes/{vid}/editor/blocks/blk_0001_q1",
            json={"text_content": "Preserved after rebuild: 3/4"},
        )
        storage = NotesStorageService(settings)
        fresh_rec = storage.load_reconstruction(vid)
        assert fresh_rec is not None
        fresh_rec.blocks[0].text_content = "Raw OCR overwritten before reapply"
        job_svc = NotesJobService(settings)
        reapplied = job_svc.apply_saved_editor_state(vid, fresh_rec)
        assert reapplied.blocks[0].text_content == "Preserved after rebuild: 3/4"
    finally:
        app.dependency_overrides.pop(get_settings, None)
