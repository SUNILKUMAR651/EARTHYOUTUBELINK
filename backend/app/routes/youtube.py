from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, UploadFile, status

from app.config import Settings, get_settings
from app.dependencies.auth import assert_project_access, require_authenticated_user
from app.schemas.auth_schema import UserProfileSchema
from app.schemas.video_schema import OutputModeEnum, ProcessingQualityEnum
from app.schemas.youtube_schema import (
    YouTubeDirectMediaRequest,
    YouTubeDownloadRequest,
    YouTubeIngestionCapabilitiesResponse,
    YouTubeIngestionResponse,
    YouTubeMetadataRequest,
    YouTubeMetadataResponse,
    YouTubeProcessRequest,
    YouTubeProjectStatusResponse,
)
from app.services.youtube_ingestion_service import YouTubeIngestionService
from app.services.youtube_service import YouTubeService

router = APIRouter(prefix="/youtube", tags=["YouTube"])


def get_youtube_service(
    settings: Settings = Depends(get_settings),
) -> YouTubeService:
    return YouTubeService(settings)


def get_youtube_ingestion_service(
    settings: Settings = Depends(get_settings),
) -> YouTubeIngestionService:
    return YouTubeIngestionService(settings)


@router.get(
    "/ingestion/capabilities",
    response_model=YouTubeIngestionCapabilitiesResponse,
    summary="Report compliant YouTube ingestion methods and limitations",
)
def get_youtube_ingestion_capabilities(
    _user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeIngestionCapabilitiesResponse:
    return service.get_capabilities()


@router.post(
    "/metadata",
    response_model=YouTubeMetadataResponse,
    summary="Validate a YouTube URL and retrieve official cached or fresh metadata",
)
def fetch_youtube_metadata(
    payload: YouTubeMetadataRequest,
    _user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: YouTubeService = Depends(get_youtube_service),
) -> YouTubeMetadataResponse:
    return service.fetch_metadata(
        payload.youtube_url,
        force_refresh=payload.force_refresh,
    )


@router.post(
    "/projects/{project_id}/ingest",
    response_model=YouTubeIngestionResponse,
    summary="Start compliant video ingestion for an existing YouTube project (if authorized source exists)",
)
def start_youtube_project_ingestion(
    project_id: str,
    background_tasks: BackgroundTasks,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeIngestionResponse:
    assert_project_access(settings, user, project_id)
    return service.start_authorized_ingestion(
        project_id=project_id,
        background_tasks=background_tasks,
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.post(
    "/projects/{project_id}/ingest-youtube",
    response_model=YouTubeProjectStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Download a public YouTube lecture via yt-dlp and run the full Video -> Frames -> OCR -> PDF pipeline",
)
def ingest_youtube_via_ytdlp(
    project_id: str,
    payload: YouTubeDownloadRequest | None = None,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeProjectStatusResponse:
    assert_project_access(settings, user, project_id)
    return service.start_youtube_download_ingestion(
        project_id=project_id,
        request=payload or YouTubeDownloadRequest(),
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.post(
    "/projects/{project_id}/ingest-media-url",
    response_model=YouTubeIngestionResponse,
    summary="Ingest an authorized direct non-YouTube media URL into an existing YouTube project",
)
def ingest_authorized_direct_media_url(
    project_id: str,
    payload: YouTubeDirectMediaRequest,
    background_tasks: BackgroundTasks,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeIngestionResponse:
    assert_project_access(settings, user, project_id)
    return service.ingest_authorized_direct_url(
        project_id=project_id,
        media_url=payload.media_url,
        auto_extract_frames=payload.auto_extract_frames,
        auto_run_ocr=payload.auto_run_ocr,
        auto_generate_pdf=payload.auto_generate_pdf,
        background_tasks=background_tasks,
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.post(
    "/projects/{project_id}/associate-video",
    response_model=YouTubeIngestionResponse,
    summary="Associate an authorized local video file with an existing YouTube project and trigger pipeline",
)
async def associate_local_video_to_youtube_project(
    project_id: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    output_mode: OutputModeEnum | None = Form(default=None),
    quality: ProcessingQualityEnum | None = Form(default=None),
    preserve_intermediate_steps: bool | None = Form(default=None),
    auto_extract_frames: bool = Form(default=True),
    auto_run_ocr: bool = Form(default=False),
    auto_generate_pdf: bool = Form(default=False),
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeIngestionResponse:
    assert_project_access(settings, user, project_id)
    return await service.associate_local_video(
        project_id=project_id,
        file=file,
        output_mode=output_mode,
        quality=quality,
        preserve_intermediate_steps=preserve_intermediate_steps,
        auto_extract_frames=auto_extract_frames,
        auto_run_ocr=auto_run_ocr,
        auto_generate_pdf=auto_generate_pdf,
        background_tasks=background_tasks,
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.post(
    "/projects/{project_id}/process",
    response_model=YouTubeProjectStatusResponse,
    summary="Trigger or resume unified Phase 3 -> 4 -> 5 pipeline on a YouTube project",
)
def process_youtube_project(
    project_id: str,
    payload: YouTubeProcessRequest,
    background_tasks: BackgroundTasks,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeProjectStatusResponse:
    assert_project_access(settings, user, project_id)
    return service.process_project(
        project_id=project_id,
        request=payload,
        background_tasks=background_tasks,
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.get(
    "/projects/{project_id}/status",
    response_model=YouTubeProjectStatusResponse,
    summary="Retrieve unified YouTube metadata, ingestion, Phase 3, Phase 4, and Phase 5 OCR status",
)
def get_youtube_project_status(
    project_id: str,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    settings: Settings = Depends(get_settings),
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeProjectStatusResponse:
    assert_project_access(settings, user, project_id)
    return service.get_project_status(
        project_id,
        owner_user_id=user.id if user else None,
        enforce_owner=user is not None,
    )


@router.delete(
    "/projects/{project_id}/video",
    response_model=YouTubeProjectStatusResponse,
    summary="Safely detach an associated video from a YouTube project while preserving YouTube metadata",
)
def detach_youtube_project_video(
    project_id: str,
    service: YouTubeIngestionService = Depends(get_youtube_ingestion_service),
) -> YouTubeProjectStatusResponse:
    return service.detach_project_video(project_id)
