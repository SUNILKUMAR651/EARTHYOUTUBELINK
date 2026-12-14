import math
from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse

from app.config import Settings, get_settings
from app.dependencies.auth import (
    assert_video_access,
    get_user_video_ids,
    require_authenticated_user,
)
from app.schemas.auth_schema import UserProfileSchema
from app.schemas.ocr_schema import (
    FrameOCRResult,
    FrameOCRStatusEnum,
    ManualBoardRegionRequest,
    OCRJobStatusResponse,
    OCRLowConfidenceReprocessRequest,
    OCROverviewStatsResponse,
    OCRReprocessRequest,
    OCRResultListResponse,
    OCRReviewCategoryEnum,
    OCRReviewUpdateRequest,
    OCRScopeEnum,
    OCRStartRequest,
    OCRStartResponse,
    OCRTextCorrectionRequest,
)
from app.services.ocr_job_service import OCRJobService
from app.services.ocr_storage_service import OCRStorageService
from app.services.video_service import VideoService
from app.utils.file_utils import validate_video_id

router = APIRouter(prefix="/video", tags=["OCR & Board Detection (Phase 5)"])


def get_ocr_job_service(settings: Settings = Depends(get_settings)) -> OCRJobService:
    return OCRJobService(settings)


def get_ocr_storage_service(
    settings: Settings = Depends(get_settings),
) -> OCRStorageService:
    return OCRStorageService(settings)


@router.get(
    "/ocr/overview",
    response_model=OCROverviewStatsResponse,
    summary="Aggregate real Phase 5 OCR processing and review statistics across owned videos",
)
def get_ocr_overview(
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: OCRStorageService = Depends(get_ocr_storage_service),
) -> OCROverviewStatsResponse:
    allowed_ids = get_user_video_ids(settings, user)
    return storage.compute_overview_stats(
        OCRJobService.get_active_video_ids(),
        allowed_video_ids=allowed_ids,
    )


@router.post(
    "/{video_id}/ocr/start",
    response_model=OCRStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start Phase 5 board region detection, image preprocessing, and local OCR",
)
def start_ocr_processing(
    video_id: str,
    payload: OCRStartRequest = Body(default=OCRStartRequest()),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> OCRStartResponse:
    assert_video_access(settings, user, video_id)
    return service.start_ocr(video_id=video_id, request=payload)


@router.get(
    "/{video_id}/ocr/status",
    response_model=OCRJobStatusResponse,
    summary="Get real-time Phase 5 OCR processing progress and job counts",
)
def get_ocr_status(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> OCRJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.get_status(video_id)


@router.post(
    "/{video_id}/ocr/cancel",
    response_model=OCRJobStatusResponse,
    summary="Cancel an active Phase 5 OCR job cleanly",
)
def cancel_ocr_processing(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> OCRJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.cancel_ocr(video_id)


@router.post(
    "/{video_id}/ocr/retry-failed",
    response_model=OCRStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry failed frames (or interrupted OCR job) safely without erasing intact frames",
)
def retry_failed_ocr_frames(
    video_id: str,
    project_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> OCRStartResponse:
    assert_video_access(settings, user, video_id)
    return service.retry_failed(video_id=video_id, project_id=project_id)


@router.post(
    "/{video_id}/ocr/reprocess",
    response_model=OCRStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Reprocess selected frame IDs cleanly while preserving untouched OCR results",
)
def reprocess_selected_ocr_frames(
    video_id: str,
    payload: OCRReprocessRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> OCRStartResponse:
    assert_video_access(settings, user, video_id)
    req = OCRStartRequest(
        scope=OCRScopeEnum.CUSTOM,
        frame_ids=payload.frame_ids,
        languages=payload.languages,
        force_reprocess=payload.force_reprocess,
        preserve_manual_corrections=payload.preserve_manual_corrections,
        confirm_overwrite_corrections=payload.confirm_overwrite_corrections,
        project_id=payload.project_id,
    )
    return service.start_ocr(
        video_id=video_id,
        request=req,
        preserve_untouched_existing=True,
    )


@router.post(
    "/{video_id}/ocr/reprocess-low-confidence",
    response_model=OCRStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Selectively reprocess only low-confidence, failed, or review-required frames",
)
def reprocess_low_confidence_ocr_frames(
    video_id: str,
    payload: OCRLowConfidenceReprocessRequest = Body(default=OCRLowConfidenceReprocessRequest()),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> OCRStartResponse:
    assert_video_access(settings, user, video_id)
    return service.reprocess_low_confidence(video_id=video_id, payload=payload)


@router.get(
    "/{video_id}/ocr/results",
    response_model=OCRResultListResponse,
    summary="List paginated, filtered, and sorted Phase 5.1 OCR results",
)
def list_ocr_results(
    video_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=200),
    result_filter: Literal[
        "all",
        "successful",
        "low_confidence",
        "failed",
        "review_required",
        "empty_text",
        "partially_obstructed",
        "unreadable_math",
        "suspected_non_educational",
        "corrected",
        "duplicate_text",
    ] = Query(default="all"),
    sort_by: Literal[
        "timestamp_asc", "timestamp_desc", "confidence_asc", "confidence_desc"
    ] = Query(default="timestamp_asc"),
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: OCRStorageService = Depends(get_ocr_storage_service),
) -> OCRResultListResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)

    summary, all_results = storage.load_results(safe_vid, ocr_run_id=run_id)
    if summary is None:
        return OCRResultListResponse(
            video_id=safe_vid,
            ocr_run_id=None,
            total=0,
            page=1,
            page_size=page_size,
            total_pages=1,
            results=[],
            summary=None,
        )

    filtered = list(all_results)
    if result_filter == "successful":
        filtered = [r for r in filtered if r.processing_status == FrameOCRStatusEnum.SUCCESS]
    elif result_filter == "low_confidence":
        filtered = [r for r in filtered if r.processing_status == FrameOCRStatusEnum.LOW_CONFIDENCE]
    elif result_filter == "failed":
        filtered = [r for r in filtered if r.processing_status == FrameOCRStatusEnum.FAILED]
    elif result_filter == "review_required":
        filtered = [r for r in filtered if r.review_required]
    elif result_filter == "empty_text":
        filtered = [r for r in filtered if r.processing_status == FrameOCRStatusEnum.EMPTY]
    elif result_filter == "partially_obstructed":
        filtered = [
            r for r in filtered if r.review_category == OCRReviewCategoryEnum.PARTIALLY_OBSTRUCTED
        ]
    elif result_filter == "unreadable_math":
        filtered = [
            r for r in filtered
            if r.review_category == OCRReviewCategoryEnum.UNREADABLE_MATH or r.math_review_required
        ]
    elif result_filter == "suspected_non_educational":
        filtered = [
            r for r in filtered if r.review_category == OCRReviewCategoryEnum.SUSPECTED_NON_EDUCATIONAL
        ]
    elif result_filter == "corrected":
        filtered = [r for r in filtered if r.has_manual_correction]
    elif result_filter == "duplicate_text":
        filtered = [r for r in filtered if r.is_duplicate_text_state]

    if sort_by == "timestamp_desc":
        filtered.sort(key=lambda r: (r.timestamp_seconds, r.sequence_number), reverse=True)
    elif sort_by == "confidence_asc":
        filtered.sort(key=lambda r: (r.ocr_confidence, r.sequence_number))
    elif sort_by == "confidence_desc":
        filtered.sort(key=lambda r: (r.ocr_confidence, r.sequence_number), reverse=True)
    else:
        filtered.sort(key=lambda r: (r.sequence_number, r.timestamp_seconds))

    total = len(filtered)
    total_pages = max(1, math.ceil(total / page_size))
    safe_page = min(page, total_pages)
    start = (safe_page - 1) * page_size
    end = start + page_size

    return OCRResultListResponse(
        video_id=safe_vid,
        project_id=summary.project_id,
        ocr_run_id=summary.ocr_run_id,
        total=total,
        page=safe_page,
        page_size=page_size,
        total_pages=total_pages,
        results=filtered[start:end],
        summary=summary,
    )


@router.get(
    "/{video_id}/ocr/results/{frame_id}",
    response_model=FrameOCRResult,
    summary="Get Phase 5 OCR result for an individual frame",
)
def get_single_ocr_result(
    video_id: str,
    frame_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: OCRStorageService = Depends(get_ocr_storage_service),
) -> FrameOCRResult:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    safe_fid = storage.validate_id(frame_id, "frame_id")
    VideoService(settings).get_metadata(safe_vid)

    _, all_results = storage.load_results(safe_vid, ocr_run_id=run_id)
    match = next((r for r in all_results if r.frame_id == safe_fid), None)
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"OCR result for frame '{safe_fid}' not found.",
        )
    return match


@router.get(
    "/{video_id}/ocr/results/{frame_id}/processed-image",
    summary="Serve preprocessed board image used for OCR",
)
def get_ocr_processed_image(
    video_id: str,
    frame_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: OCRStorageService = Depends(get_ocr_storage_service),
) -> FileResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    img_path = storage.resolve_processed_image_path(
        video_id=safe_vid, frame_id=frame_id, ocr_run_id=run_id
    )
    return FileResponse(
        path=str(img_path),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get(
    "/{video_id}/ocr/results/{frame_id}/mask-image",
    summary="Serve optional teacher/UI occlusion mask overlay PNG for a frame",
)
def get_ocr_mask_image(
    video_id: str,
    frame_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: OCRStorageService = Depends(get_ocr_storage_service),
) -> FileResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    img_path = storage.resolve_aux_image_path(
        video_id=safe_vid, frame_id=frame_id, subdir="masks", ocr_run_id=run_id
    )
    return FileResponse(
        path=str(img_path),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get(
    "/{video_id}/ocr/results/{frame_id}/equation-crop",
    summary="Serve original cropped equation/math fallback image when low-confidence math is detected",
)
def get_ocr_equation_crop(
    video_id: str,
    frame_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: OCRStorageService = Depends(get_ocr_storage_service),
) -> FileResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    img_path = storage.resolve_aux_image_path(
        video_id=safe_vid, frame_id=frame_id, subdir="equations", ocr_run_id=run_id
    )
    return FileResponse(
        path=str(img_path),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.put(
    "/{video_id}/ocr/results/{frame_id}/board-region",
    response_model=FrameOCRResult,
    summary="Save manual board region override (per-frame or video-wide) and optionally re-run OCR",
)
def update_manual_board_region(
    video_id: str,
    frame_id: str,
    payload: ManualBoardRegionRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> FrameOCRResult:
    assert_video_access(settings, user, video_id)
    return service.update_manual_board_region(video_id=video_id, frame_id=frame_id, payload=payload)


@router.delete(
    "/{video_id}/ocr/video-board-region",
    summary="Reset saved reusable video-level manual board region override",
)
def reset_video_board_region(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: OCRStorageService = Depends(get_ocr_storage_service),
) -> dict:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    removed = storage.delete_video_board_region(safe_vid)
    return {"video_id": safe_vid, "reset": removed}


@router.put(
    "/{video_id}/ocr/results/{frame_id}/correction",
    response_model=FrameOCRResult,
    summary="Save user-edited OCR text correction persistently across future reprocessing",
)
def save_ocr_text_correction(
    video_id: str,
    frame_id: str,
    payload: OCRTextCorrectionRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> FrameOCRResult:
    assert_video_access(settings, user, video_id)
    return service.save_manual_correction(
        video_id=video_id,
        frame_id=frame_id,
        corrected_text=payload.corrected_text,
        note=payload.note,
    )


@router.put(
    "/{video_id}/ocr/results/{frame_id}/review",
    response_model=FrameOCRResult,
    summary="Update manual review flag for a frame OCR result",
)
def update_ocr_review_flag(
    video_id: str,
    frame_id: str,
    payload: OCRReviewUpdateRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: OCRJobService = Depends(get_ocr_job_service),
) -> FrameOCRResult:
    assert_video_access(settings, user, video_id)
    return service.update_review_flag(
        video_id=video_id,
        frame_id=frame_id,
        review_required=payload.review_required,
        note=payload.note,
    )
