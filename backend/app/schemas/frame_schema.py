from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class ExtractionModeEnum(str, Enum):
    BALANCED = "balanced"
    HIGH_QUALITY = "high_quality"
    MAXIMUM_ACCURACY = "maximum_accuracy"


def normalize_extraction_mode(raw_mode: str | None) -> ExtractionModeEnum:
    """Map Phase 1-3 quality presets and Phase 4 extraction modes consistently."""
    if not raw_mode:
        return ExtractionModeEnum.BALANCED
    normalized = raw_mode.strip().lower()
    mapping = {
        "balanced": ExtractionModeEnum.BALANCED,
        "fast-preview": ExtractionModeEnum.BALANCED,
        "high_quality": ExtractionModeEnum.HIGH_QUALITY,
        "high-quality": ExtractionModeEnum.HIGH_QUALITY,
        "high-precision": ExtractionModeEnum.HIGH_QUALITY,
        "maximum_accuracy": ExtractionModeEnum.MAXIMUM_ACCURACY,
        "maximum-accuracy": ExtractionModeEnum.MAXIMUM_ACCURACY,
    }
    return mapping.get(normalized, ExtractionModeEnum.BALANCED)


class ExtractionJobStatusEnum(str, Enum):
    NOT_STARTED = "not_started"
    QUEUED = "queued"
    VALIDATING_VIDEO = "validating_video"
    EXTRACTING_FRAMES = "extracting_frames"
    ANALYZING_VISUAL_CHANGES = "analyzing_visual_changes"
    FILTERING_DUPLICATES = "filtering_duplicates"
    EVALUATING_QUALITY = "evaluating_quality"
    SAVING_FRAMES = "saving_frames"
    GENERATING_MANIFEST = "generating_manifest"
    EXTRACTION_COMPLETED = "extraction_completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class CandidateEventTypeEnum(str, Enum):
    INITIAL_FRAME = "initial_frame"
    PERIODIC_CHECKPOINT = "periodic_checkpoint"
    VISUAL_CHANGE = "visual_change"
    LOCALIZED_CHANGE = "localized_change"
    SCENE_TRANSITION = "scene_transition"
    POSSIBLE_ERASURE = "possible_erasure"
    PRE_TRANSITION = "pre_transition"
    POST_TRANSITION = "post_transition"
    FINAL_FRAME = "final_frame"
    MANUAL_SELECTION = "manual_selection"


class FrameExtractionRequest(BaseModel):
    mode: str = Field(
        default=ExtractionModeEnum.BALANCED.value,
        description="Extraction quality mode: balanced, high_quality (or high-precision), maximum_accuracy.",
    )
    custom_sample_fps: float | None = Field(
        default=None,
        ge=0.2,
        le=60.0,
        description="Optional advanced override for initial sampling rate in frames per second.",
    )
    preserve_intermediate_steps: bool = Field(
        default=True,
        description="Use localized difference detection to retain intermediate handwriting and equation steps.",
    )
    conservative_duplicate_filtering: bool = Field(
        default=True,
        description="Only filter visually redundant frames when both global and localized changes are negligible.",
    )
    preserve_pre_erasure_frames: bool = Field(
        default=True,
        description="Maintain a rolling pre-transition buffer to preserve board states prior to erasures/transitions.",
    )
    output_format: Literal["png", "jpg"] = Field(
        default="jpg",
        description="Stored original frame format (high-quality jpg recommended for speed, or lossless png).",
    )
    project_id: str | None = Field(
        default=None,
        description="Optional associated BoardVerse project ID.",
    )
    auto_run_ocr: bool | None = Field(
        default=None,
        description="Optionally override setting to automatically queue Phase 5 OCR after extraction.",
    )


class ExtractedFrameMetadata(BaseModel):
    frame_id: str
    video_id: str
    project_id: str | None = None
    extraction_run_id: str
    sequence_number: int = Field(..., ge=1)
    source_frame_number: int | None = Field(default=None, ge=0)
    timestamp_seconds: float = Field(..., ge=0.0)
    formatted_timestamp: str
    width: int = Field(..., gt=0)
    height: int = Field(..., gt=0)
    image_format: str
    image_size_bytes: int = Field(..., ge=1)
    image_url: str
    thumbnail_url: str
    sharpness_score: float = Field(..., ge=0.0)
    brightness_score: float = Field(..., ge=0.0)
    contrast_score: float = Field(..., ge=0.0)
    exposure_status: str = "balanced"
    visual_change_score: float = Field(..., ge=0.0)
    localized_change_score: float = Field(default=0.0, ge=0.0)
    ssim_with_previous: float | None = Field(default=None, ge=0.0, le=1.0)
    duplicate_similarity_score: float | None = Field(default=None, ge=0.0, le=1.0)
    selection_reason: str
    candidate_event_type: CandidateEventTypeEnum
    quality_warning: str | None = None
    is_low_quality: bool = False
    extraction_timestamp: datetime


class ExtractionSummarySchema(BaseModel):
    video_id: str
    project_id: str | None = None
    extraction_run_id: str
    original_duration_seconds: float
    original_resolution: str
    original_frame_rate: float
    extraction_mode: ExtractionModeEnum
    configured_sample_fps: float
    output_format: str
    analyzed_frame_count: int = Field(..., ge=0)
    selected_frame_count: int = Field(..., ge=0)
    redundant_frame_count: int = Field(..., ge=0)
    low_quality_candidate_count: int = Field(..., ge=0)
    potential_transition_count: int = Field(..., ge=0)
    possible_erasure_count: int = Field(..., ge=0)
    total_extraction_duration_seconds: float = Field(..., ge=0.0)
    generated_storage_bytes: int = Field(..., ge=0)
    processing_status: ExtractionJobStatusEnum
    started_at: datetime
    completed_at: datetime | None = None


class ExtractionJobStatusResponse(BaseModel):
    video_id: str
    project_id: str | None = None
    extraction_run_id: str | None = None
    status: ExtractionJobStatusEnum
    phase: str
    progress_percent: int = Field(..., ge=0, le=100)
    analyzed_frame_count: int = Field(default=0, ge=0)
    selected_frame_count: int = Field(default=0, ge=0)
    redundant_frame_count: int = Field(default=0, ge=0)
    elapsed_seconds: float = Field(default=0.0, ge=0.0)
    current_activity: str
    extraction_mode: ExtractionModeEnum | None = None
    configured_sample_fps: float | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None
    error_detail: str | None = None
    can_cancel: bool = False
    can_retry: bool = False
    summary: ExtractionSummarySchema | None = None


class FrameListResponse(BaseModel):
    video_id: str
    extraction_run_id: str | None = None
    total: int = Field(..., ge=0)
    page: int = Field(..., ge=1)
    page_size: int = Field(..., ge=1)
    total_pages: int = Field(..., ge=1)
    frames: list[ExtractedFrameMetadata]
    summary: ExtractionSummarySchema | None = None


class FrameReviewSelectionSchema(BaseModel):
    video_id: str
    extraction_run_id: str | None = None
    selected_frame_ids: list[str] = Field(default_factory=list)
    important_frame_ids: list[str] = Field(default_factory=list)
    needs_review_frame_ids: list[str] = Field(default_factory=list)
    updated_at: datetime | None = None


class FrameReviewUpdateRequest(BaseModel):
    selected_frame_ids: list[str] = Field(default_factory=list)
    important_frame_ids: list[str] = Field(default_factory=list)
    needs_review_frame_ids: list[str] = Field(default_factory=list)


class ExtractionStartResponse(BaseModel):
    video_id: str
    extraction_run_id: str
    status: ExtractionJobStatusEnum
    message: str
    job: ExtractionJobStatusResponse


class FrameOverviewStatsResponse(BaseModel):
    videos_prepared: int = 0
    videos_with_extracted_frames: int = 0
    extraction_jobs_running: int = 0
    total_selected_frames: int = 0
    frames_requiring_review: int = 0
    failed_extraction_jobs: int = 0
