from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class OutputModeEnum(str, Enum):
    BOARD_EXACT = "board-exact"
    ORIGINAL_SNAPSHOT = "original-snapshot"
    HYBRID = "hybrid"


class ProcessingQualityEnum(str, Enum):
    FAST_PREVIEW = "fast-preview"
    BALANCED = "balanced"
    HIGH_PRECISION = "high-precision"


class VideoProcessingStatusEnum(str, Enum):
    UPLOADED = "uploaded"
    VALIDATING = "validating"
    METADATA_EXTRACTED = "metadata_extracted"
    PREPARATION_COMPLETED = "preparation_completed"
    FAILED = "failed"


class VideoMetadataResponse(BaseModel):
    video_id: str
    original_filename: str
    stored_filename: str
    file_size_bytes: int = Field(..., ge=1)
    duration_seconds: float = Field(..., gt=0)
    width: int = Field(..., gt=0)
    height: int = Field(..., gt=0)
    resolution: str
    frame_rate: float = Field(..., gt=0)
    frame_rate_raw: str
    video_codec: str
    audio_codec: str | None = None
    pixel_format: str | None = None
    file_format: str
    output_mode: OutputModeEnum
    quality: ProcessingQualityEnum
    uploaded_at: datetime
    processing_status: VideoProcessingStatusEnum
    prepared_available: bool = False
    preparation_note: str | None = None


class VideoUploadResponse(BaseModel):
    video_id: str = Field(..., description="Unique generated identifier for the uploaded video.")
    original_filename: str = Field(..., description="Sanitized original filename.")
    stored_filename: str = Field(..., description="Generated UUID-based filename on disk.")
    content_type: str = Field(..., description="Validated MIME type.")
    file_size_bytes: int = Field(..., ge=1, description="Uploaded file size in bytes.")
    output_mode: OutputModeEnum
    quality: ProcessingQualityEnum
    status: VideoProcessingStatusEnum = Field(
        default=VideoProcessingStatusEnum.METADATA_EXTRACTED
    )
    progress_percent: int = Field(default=75, ge=0, le=100)
    uploaded_at: datetime
    metadata: VideoMetadataResponse | None = None
    message: str
    frame_extraction_status: str | None = None
    frame_extraction_run_id: str | None = None


class VideoStatusResponse(BaseModel):
    video_id: str
    status: VideoProcessingStatusEnum
    phase: str
    progress_percent: int = Field(..., ge=0, le=100)
    original_filename: str | None = None
    file_size_bytes: int | None = None
    output_mode: OutputModeEnum | None = None
    quality: ProcessingQualityEnum | None = None
    uploaded_at: datetime | None = None
    prepared_available: bool = False
    error_detail: str | None = None
    metadata: VideoMetadataResponse | None = None
    message: str
    frame_extraction_status: str | None = None
    frame_extraction_run_id: str | None = None


class ErrorResponse(BaseModel):
    error: str
    detail: str | list[dict] | None = None
    status_code: int
    path: str
