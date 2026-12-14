from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile, status

from app.config import Settings, get_settings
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
    )


@router.get(
    "/list",
    response_model=list[VideoMetadataResponse],
    summary="List all uploaded videos stored on the backend",
)
def list_uploaded_videos(
    service: VideoService = Depends(get_video_service),
) -> list[VideoMetadataResponse]:
    return service.list_videos()


@router.get(
    "/status/{video_id}",
    response_model=VideoStatusResponse,
    summary="Get processing status for an uploaded video",
)
def get_video_status(
    video_id: str,
    service: VideoService = Depends(get_video_service),
) -> VideoStatusResponse:
    return service.get_status(video_id)


@router.get(
    "/metadata/{video_id}",
    response_model=VideoMetadataResponse,
    summary="Get FFprobe metadata for an uploaded video",
)
def get_video_metadata(
    video_id: str,
    service: VideoService = Depends(get_video_service),
) -> VideoMetadataResponse:
    return service.get_metadata(video_id)
