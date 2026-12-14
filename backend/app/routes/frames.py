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
from app.schemas.frame_schema import (
    CandidateEventTypeEnum,
    ExtractedFrameMetadata,
    ExtractionJobStatusResponse,
    ExtractionStartResponse,
    ExtractionSummarySchema,
    FrameExtractionRequest,
    FrameListResponse,
    FrameOverviewStatsResponse,
    FrameReviewSelectionSchema,
    FrameReviewUpdateRequest,
)
from app.services.frame_job_service import FrameJobService
from app.services.frame_storage_service import FrameStorageService
from app.services.video_service import VideoService
from app.utils.file_utils import validate_video_id

router = APIRouter(prefix="/video", tags=["Frames (Phase 4)"])


def get_frame_job_service(settings: Settings = Depends(get_settings)) -> FrameJobService:
    return FrameJobService(settings)


def get_frame_storage_service(
    settings: Settings = Depends(get_settings),
) -> FrameStorageService:
    return FrameStorageService(settings)


@router.get(
    "/frames/overview",
    response_model=FrameOverviewStatsResponse,
    summary="Aggregate real Phase 4 extraction and review statistics across owned videos",
)
def get_frames_overview(
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> FrameOverviewStatsResponse:
    allowed_ids = get_user_video_ids(settings, user)
    return storage.compute_overview_stats(
        FrameJobService.get_active_video_ids(),
        allowed_video_ids=allowed_ids,
    )


@router.post(
    "/{video_id}/frames/extract",
    response_model=ExtractionStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start intelligent background frame extraction for an existing uploaded video",
)
def start_frame_extraction(
    video_id: str,
    payload: FrameExtractionRequest = Body(default=FrameExtractionRequest()),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    job_service: FrameJobService = Depends(get_frame_job_service),
) -> ExtractionStartResponse:
    assert_video_access(settings, user, video_id)
    return job_service.start_extraction(video_id=video_id, request=payload)


@router.get(
    "/{video_id}/frames/status",
    response_model=ExtractionJobStatusResponse,
    summary="Get real-time Phase 4 frame extraction job progress and status",
)
def get_frame_extraction_status(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    job_service: FrameJobService = Depends(get_frame_job_service),
) -> ExtractionJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return job_service.get_status(video_id)


@router.post(
    "/{video_id}/frames/cancel",
    response_model=ExtractionJobStatusResponse,
    summary="Cancel an active frame extraction job cleanly",
)
def cancel_frame_extraction(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    job_service: FrameJobService = Depends(get_frame_job_service),
) -> ExtractionJobStatusResponse:
    assert_video_access(settings, user, video_id)
    return job_service.cancel_extraction(video_id)


@router.post(
    "/{video_id}/frames/retry",
    response_model=ExtractionStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry frame extraction safely after failure, cancellation, or interruption",
)
def retry_frame_extraction(
    video_id: str,
    payload: FrameExtractionRequest | None = Body(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    job_service: FrameJobService = Depends(get_frame_job_service),
) -> ExtractionStartResponse:
    assert_video_access(settings, user, video_id)
    return job_service.retry_extraction(video_id=video_id, override_request=payload)


@router.get(
    "/{video_id}/frames/summary",
    response_model=ExtractionSummarySchema,
    summary="Get extraction summary metrics for the latest completed run",
)
def get_frame_extraction_summary(
    video_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> ExtractionSummarySchema:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    summary, _ = storage.load_manifest(safe_vid, run_id=run_id)
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No completed frame extraction summary found for video '{safe_vid}'.",
        )
    return summary


@router.get(
    "/{video_id}/frames/review",
    response_model=FrameReviewSelectionSchema,
    summary="Get persisted user frame selections and review flags",
)
def get_frame_review_selections(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> FrameReviewSelectionSchema:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    return storage.load_review_selections(safe_vid)


@router.put(
    "/{video_id}/frames/review",
    response_model=FrameReviewSelectionSchema,
    summary="Persist user frame selections and review flags separately from original frames",
)
def update_frame_review_selections(
    video_id: str,
    payload: FrameReviewUpdateRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> FrameReviewSelectionSchema:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    return storage.save_review_selections(
        video_id=safe_vid,
        selected_frame_ids=payload.selected_frame_ids,
        important_frame_ids=payload.important_frame_ids,
        needs_review_frame_ids=payload.needs_review_frame_ids,
    )


@router.get(
    "/{video_id}/frames",
    response_model=FrameListResponse,
    summary="List extracted frames with pagination, filtering, and sorting",
)
def list_extracted_frames(
    video_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=200),
    sort_by: Literal[
        "timestamp_asc", "timestamp_desc", "quality_desc", "change_desc"
    ] = Query(default="timestamp_asc"),
    event_filter: Literal[
        "all",
        "visual_changes",
        "possible_erasures",
        "scene_transitions",
        "periodic_checkpoints",
        "low_quality",
        "selected",
    ] = Query(default="all"),
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> FrameListResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)

    summary, all_frames = storage.load_manifest(safe_vid, run_id=run_id)
    if summary is None:
        return FrameListResponse(
            video_id=safe_vid,
            extraction_run_id=None,
            total=0,
            page=1,
            page_size=page_size,
            total_pages=1,
            frames=[],
            summary=None,
        )

    filtered = list(all_frames)
    if event_filter == "visual_changes":
        filtered = [
            f
            for f in filtered
            if f.candidate_event_type
            in {
                CandidateEventTypeEnum.VISUAL_CHANGE,
                CandidateEventTypeEnum.LOCALIZED_CHANGE,
                CandidateEventTypeEnum.POST_TRANSITION,
            }
        ]
    elif event_filter == "possible_erasures":
        filtered = [
            f
            for f in filtered
            if f.candidate_event_type
            in {
                CandidateEventTypeEnum.POSSIBLE_ERASURE,
                CandidateEventTypeEnum.PRE_TRANSITION,
            }
        ]
    elif event_filter == "scene_transitions":
        filtered = [
            f
            for f in filtered
            if f.candidate_event_type
            in {
                CandidateEventTypeEnum.SCENE_TRANSITION,
                CandidateEventTypeEnum.PRE_TRANSITION,
                CandidateEventTypeEnum.POST_TRANSITION,
            }
        ]
    elif event_filter == "periodic_checkpoints":
        filtered = [
            f
            for f in filtered
            if f.candidate_event_type == CandidateEventTypeEnum.PERIODIC_CHECKPOINT
        ]
    elif event_filter == "low_quality":
        filtered = [f for f in filtered if f.is_low_quality]
    elif event_filter == "selected":
        review = storage.load_review_selections(safe_vid)
        selected_set = set(review.selected_frame_ids)
        filtered = [f for f in filtered if f.frame_id in selected_set]

    if sort_by == "timestamp_desc":
        filtered.sort(key=lambda f: (f.timestamp_seconds, f.sequence_number), reverse=True)
    elif sort_by == "quality_desc":
        filtered.sort(key=lambda f: f.sharpness_score, reverse=True)
    elif sort_by == "change_desc":
        filtered.sort(key=lambda f: f.visual_change_score, reverse=True)
    else:
        filtered.sort(key=lambda f: (f.sequence_number, f.timestamp_seconds))

    total = len(filtered)
    total_pages = max(1, math.ceil(total / page_size))
    safe_page = min(page, total_pages)
    start = (safe_page - 1) * page_size
    end = start + page_size

    return FrameListResponse(
        video_id=safe_vid,
        extraction_run_id=summary.extraction_run_id,
        total=total,
        page=safe_page,
        page_size=page_size,
        total_pages=total_pages,
        frames=filtered[start:end],
        summary=summary,
    )


@router.get(
    "/{video_id}/frames/{frame_id}",
    response_model=ExtractedFrameMetadata,
    summary="Get metadata for a single extracted frame",
)
def get_single_frame_metadata(
    video_id: str,
    frame_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> ExtractedFrameMetadata:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    safe_fid = storage.validate_frame_id(frame_id)
    VideoService(settings).get_metadata(safe_vid)
    _, frames = storage.load_manifest(safe_vid, run_id=run_id)
    match = next((f for f in frames if f.frame_id == safe_fid), None)
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Frame '{safe_fid}' not found for video '{safe_vid}'.",
        )
    return match


@router.get(
    "/{video_id}/frames/{frame_id}/image",
    summary="Serve original full-resolution extracted frame image",
)
def get_frame_original_image(
    video_id: str,
    frame_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> FileResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    img_path, media_type = storage.resolve_frame_image_path(
        video_id=safe_vid, frame_id=frame_id, kind="original", run_id=run_id
    )
    return FileResponse(
        path=str(img_path),
        media_type=media_type,
        filename=img_path.name,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get(
    "/{video_id}/frames/{frame_id}/thumbnail",
    summary="Serve lightweight thumbnail preview for an extracted frame",
)
def get_frame_thumbnail_image(
    video_id: str,
    frame_id: str,
    run_id: str | None = Query(default=None),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    storage: FrameStorageService = Depends(get_frame_storage_service),
) -> FileResponse:
    safe_vid = validate_video_id(video_id)
    assert_video_access(settings, user, safe_vid)
    VideoService(settings).get_metadata(safe_vid)
    img_path, media_type = storage.resolve_frame_image_path(
        video_id=safe_vid, frame_id=frame_id, kind="thumbnail", run_id=run_id
    )
    return FileResponse(
        path=str(img_path),
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=3600"},
    )
