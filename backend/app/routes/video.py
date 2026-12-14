from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile, status

from app.config import Settings, get_settings
from app.dependencies.auth import assert_video_access, require_authenticated_user
from app.schemas.auth_schema import UserProfileSchema
from app.schemas.video_schema import (
    OutputModeEnum,
    ProcessingQualityEnum,
    VideoMetadataResponse,
    VideoStatusResponse,
    VideoUploadResponse,
)
from app.services.video_service import VideoService

router = APIRouter(prefix="/video", tags=["Video"])


def get_video_service(settings: Settings = Depends(get_settings)) -> VideoService:
    return VideoService(settings)


@router.post(
    "/upload",
    response_model=VideoUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload, validate, and inspect a lecture video with FFprobe",
)
async def upload_video(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(..., description="Lecture video file (.mp4, .mov, .webm, .mkv, .avi)"),
    output_mode: OutputModeEnum = Form(default=OutputModeEnum.HYBRID),
    quality: ProcessingQualityEnum = Form(default=ProcessingQualityEnum.BALANCED),
    preserve_intermediate_steps: bool = Form(default=True),
    auto_extract_frames: bool = Form(default=True),
    auto_run_ocr: bool = Form(default=False),
    auto_generate_pdf: bool = Form(default=False),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: VideoService = Depends(get_video_service),
) -> VideoUploadResponse:
    return await service.handle_upload(
        file=file,
        output_mode=output_mode,
        quality=quality,
        background_tasks=background_tasks,
        preserve_intermediate_steps=preserve_intermediate_steps,
        auto_extract_frames=auto_extract_frames,
        auto_run_ocr=auto_run_ocr,
        auto_generate_pdf=auto_generate_pdf,
        owner_user_id=user.id if user else None,
    )


@router.get(
    "/list",
    response_model=list[VideoMetadataResponse],
    summary="List uploaded videos owned by the authenticated user",
)
def list_uploaded_videos(
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: VideoService = Depends(get_video_service),
) -> list[VideoMetadataResponse]:
    return service.list_videos(
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.get(
    "/status/{video_id}",
    response_model=VideoStatusResponse,
    summary="Get processing status for an uploaded video",
)
def get_video_status(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: VideoService = Depends(get_video_service),
) -> VideoStatusResponse:
    assert_video_access(settings, user, video_id)
    return service.get_status(video_id)


@router.get(
    "/metadata/{video_id}",
    response_model=VideoMetadataResponse,
    summary="Get FFprobe metadata for an uploaded video",
)
def get_video_metadata(
    video_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: VideoService = Depends(get_video_service),
) -> VideoMetadataResponse:
    assert_video_access(settings, user, video_id)
    return service.get_metadata(video_id)
