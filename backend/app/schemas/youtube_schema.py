from pydantic import BaseModel, Field

from app.schemas.frame_schema import ExtractionJobStatusResponse
from app.schemas.notes_schema import PDFJobStatusResponse
from app.schemas.ocr_schema import OCRJobStatusResponse
from app.schemas.video_schema import VideoMetadataResponse, VideoUploadResponse


class YouTubeMetadataRequest(BaseModel):
    youtube_url: str = Field(..., min_length=1, description="YouTube video URL")
    force_refresh: bool = Field(
        default=False,
        description="Bypass local metadata cache and query YouTube directly.",
    )


class YouTubeMetadataResponse(BaseModel):
    video_id: str
    original_url: str
    canonical_url: str
    title: str
    channel_name: str
    thumbnail_url: str
    duration_seconds: float | None = None
    duration_iso: str | None = None
    published_at: str | None = None
    source_type: str = "youtube"
    availability_status: str = Field(
        ..., description="available | restricted | unavailable"
    )
    metadata_source: str = Field(
        ..., description="youtube_data_api_v3 | youtube_oembed"
    )
    processing_status: str = Field(default="metadata_retrieved")
    ingestion_supported: bool = False
    cached: bool = False
    fetched_at: str | None = None
    duration_note: str | None = None
    message: str


class YouTubeIngestionCapabilitiesResponse(BaseModel):
    direct_stream_ingestion_supported: bool = False
    authorized_library_configured: bool = False
    authorized_direct_media_url_supported: bool = True
    ytdlp_ingestion_supported: bool = False
    ytdlp_cookies_configured: bool = False
    supported_methods: list[str]
    unified_pipeline_stages: list[str] = Field(
        default_factory=lambda: [
            "video_source",
            "phase3_preparation",
            "phase4_frame_extraction",
            "phase5_board_ocr",
            "phase5_1_validation_review",
        ]
    )
    limitation_reason: str
    fallback_method: str = "associate_local_video"


class YouTubeDirectMediaRequest(BaseModel):
    media_url: str = Field(
        ...,
        min_length=1,
        description="Authorized direct non-YouTube HTTP/HTTPS media file URL (e.g., .mp4, .mov, .webm).",
    )
    auto_extract_frames: bool = Field(default=True)
    auto_run_ocr: bool = Field(default=False)
    auto_generate_pdf: bool = Field(default=False)


class YouTubeProcessRequest(BaseModel):
    mode: str | None = Field(
        default=None,
        description="Optional Phase 4 extraction quality mode override (balanced, high_quality, maximum_accuracy).",
    )
    run_frame_extraction: bool = Field(default=True)
    run_ocr: bool = Field(default=True)
    generate_pdf: bool = Field(default=True)
    force_reprocess: bool = Field(default=False)


class YouTubeDownloadRequest(BaseModel):
    auto_extract_frames: bool = Field(default=True)
    auto_run_ocr: bool = Field(default=True)
    auto_generate_pdf: bool = Field(default=True)
    mode: str | None = Field(default=None)
    quality: str | None = Field(default=None)


class YouTubeIngestionResponse(BaseModel):
    project_id: str
    youtube_video_id: str | None = None
    ingestion_method: str = Field(
        ...,
        description="authorized_local_library | associate_local_video | unavailable",
    )
    ingestion_supported: bool
    status: str
    message: str
    upload: VideoUploadResponse | None = None
    frame_extraction_status: str | None = None
    frame_extraction_run_id: str | None = None


class YouTubeProjectStatusResponse(BaseModel):
    project_id: str
    youtube_video_id: str | None = None
    youtube_metadata: YouTubeMetadataResponse | None = None
    direct_ingestion_supported: bool = False
    authorized_library_configured: bool = False
    youtube_ingestion_status: str
    limitation_reason: str
    backend_video_id: str | None = None
    phase3_status: str | None = None
    phase3_progress_percent: int | None = None
    phase3_message: str | None = None
    video_metadata: VideoMetadataResponse | None = None
    frame_extraction_status: ExtractionJobStatusResponse | None = None
    ocr_status: OCRJobStatusResponse | None = None
    pdf_status: PDFJobStatusResponse | None = None
    youtube_download_status: str | None = None
    youtube_download_progress_percent: float | None = None
    youtube_download_message: str | None = None
    youtube_download_error: str | None = None
    pipeline_stage_label: str = "Metadata Available"
    pdf_ready: bool = False
