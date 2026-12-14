from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class OCRJobStatusEnum(str, Enum):
    AWAITING_OCR = "awaiting_ocr"
    QUEUED = "queued"
    DETECTING_BOARD_REGION = "detecting_board_region"
    PREPROCESSING_IMAGES = "preprocessing_images"
    EXTRACTING_TEXT = "extracting_text"
    OCR_COMPLETED = "ocr_completed"
    REVIEW_REQUIRED = "review_required"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class OCRScopeEnum(str, Enum):
    ALL = "all"
    SELECTED = "selected"
    IMPORTANT = "important"
    REVIEW = "review"
    CUSTOM = "custom"


class BoardSurfaceTypeEnum(str, Enum):
    WHITEBOARD = "whiteboard"
    BLACKBOARD = "blackboard"
    SMARTBOARD_OR_SLIDE = "smartboard_or_slide"
    FULL_SCREEN_DIGITAL = "full_screen_digital"
    MANUAL_OVERRIDE = "manual_override"


class OCRReviewCategoryEnum(str, Enum):
    HIGH_CONFIDENCE_TEXT = "high_confidence_text"
    LOW_CONFIDENCE_TEXT = "low_confidence_text"
    PARTIALLY_OBSTRUCTED = "partially_obstructed"
    UNREADABLE_MATH = "unreadable_math"
    EMPTY_BOARD = "empty_board"
    SUSPECTED_NON_EDUCATIONAL = "suspected_non_educational"
    FAILED_OCR = "failed_ocr"


class ExcludedRegionSchema(BaseModel):
    label: str
    reason: str
    norm_x: float = Field(..., ge=0.0, le=1.0)
    norm_y: float = Field(..., ge=0.0, le=1.0)
    norm_width: float = Field(..., gt=0.0, le=1.0)
    norm_height: float = Field(..., gt=0.0, le=1.0)


class BoardRegionSchema(BaseModel):
    """Normalized [0..1] and pixel coordinates relative to original frame."""

    x: int = Field(..., ge=0)
    y: int = Field(..., ge=0)
    width: int = Field(..., ge=1)
    height: int = Field(..., ge=1)
    norm_x: float = Field(..., ge=0.0, le=1.0)
    norm_y: float = Field(..., ge=0.0, le=1.0)
    norm_width: float = Field(..., gt=0.0, le=1.0)
    norm_height: float = Field(..., gt=0.0, le=1.0)
    polygon_points: list[list[int]] = Field(default_factory=list)


class BoardDetectionMetadata(BaseModel):
    surface_type: BoardSurfaceTypeEnum
    board_region: BoardRegionSchema
    detection_confidence: float = Field(..., ge=0.0, le=1.0)
    detection_method: str = "single_frame_cv"
    perspective_corrected: bool = False
    is_manual_override: bool = False
    teacher_obscured_flag: bool = False
    board_review_required: bool = False
    exclusion_regions: list[ExcludedRegionSchema] = Field(default_factory=list)
    occlusion_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    banner_excluded_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    detection_note: str


class PreprocessingMetadata(BaseModel):
    selected_variant: str
    board_polarity: Literal["light_board", "dark_board", "mixed"]
    deskew_angle_degrees: float = 0.0
    upscaled: bool = False
    processed_width: int = Field(..., ge=1)
    processed_height: int = Field(..., ge=1)
    candidates_evaluated: list[str] = Field(default_factory=list)


class RemovedNoiseTokenSchema(BaseModel):
    text: str
    reason: str
    confidence: float = Field(default=0.0, ge=0.0, le=100.0)
    norm_x: float = Field(default=0.0, ge=0.0, le=1.0)
    norm_y: float = Field(default=0.0, ge=0.0, le=1.0)


class OCRTextBoxSchema(BaseModel):
    text: str
    x: int = Field(..., ge=0)
    y: int = Field(..., ge=0)
    width: int = Field(..., ge=0)
    height: int = Field(..., ge=0)
    confidence: float = Field(..., ge=0.0, le=100.0)
    block_num: int = 0
    line_num: int = 0
    word_num: int = 0


class FrameOCRStatusEnum(str, Enum):
    SUCCESS = "success"
    LOW_CONFIDENCE = "low_confidence"
    EMPTY = "empty"
    FAILED = "failed"


class FrameOCRResult(BaseModel):
    project_id: str | None = None
    video_id: str
    frame_id: str
    extraction_run_id: str
    ocr_run_id: str
    sequence_number: int = Field(..., ge=1)
    timestamp_seconds: float = Field(..., ge=0.0)
    formatted_timestamp: str
    original_image_url: str
    thumbnail_url: str
    processed_image_url: str | None = None
    mask_image_url: str | None = None
    equation_crop_url: str | None = None
    board_detection: BoardDetectionMetadata
    preprocessing: PreprocessingMetadata | None = None
    raw_text: str = ""
    validated_text: str = ""
    corrected_text: str | None = None
    has_manual_correction: bool = False
    correction_note: str | None = None
    corrected_at: datetime | None = None
    bounding_boxes: list[OCRTextBoxSchema] = Field(default_factory=list)
    removed_noise_tokens: list[RemovedNoiseTokenSchema] = Field(default_factory=list)
    noise_filter_summary: str | None = None
    ocr_confidence: float = Field(default=0.0, ge=0.0, le=100.0)
    raw_ocr_confidence: float | None = Field(default=None, ge=0.0, le=100.0)
    validated_ocr_confidence: float | None = Field(default=None, ge=0.0, le=100.0)
    detected_language: str = "empty"
    ocr_engine: str = "tesseract"
    ocr_engine_version: str = "unknown"
    languages_used: str = "eng+hin"
    processing_status: FrameOCRStatusEnum
    review_category: OCRReviewCategoryEnum = OCRReviewCategoryEnum.LOW_CONFIDENCE_TEXT
    math_detected: bool = False
    math_symbols_found: list[str] = Field(default_factory=list)
    math_review_required: bool = False
    recovered_from_frame_id: str | None = None
    recovery_note: str | None = None
    is_duplicate_text_state: bool = False
    duplicate_of_frame_id: str | None = None
    temporal_similarity_score: float | None = Field(default=None, ge=0.0, le=1.0)
    baseline_raw_text: str | None = None
    baseline_validated_text: str | None = None
    baseline_ocr_confidence: float | None = Field(default=None, ge=0.0, le=100.0)
    processing_duration_ms: float = Field(default=0.0, ge=0.0)
    review_required: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    error_detail: str | None = None
    input_signature: str = ""
    updated_at: datetime


class OCRStartRequest(BaseModel):
    scope: OCRScopeEnum = Field(
        default=OCRScopeEnum.ALL,
        description="Which Phase 4 frames to process: all, selected, important, review, or custom.",
    )
    frame_ids: list[str] | None = Field(
        default=None,
        description="Specific frame IDs when scope='custom' or targeted reprocessing.",
    )
    languages: str | None = Field(
        default=None,
        description="Tesseract language specification (e.g. 'eng+hin', 'eng', 'hin').",
    )
    confidence_threshold: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Optional override for review-required OCR confidence threshold (%).",
    )
    force_reprocess: bool = Field(
        default=False,
        description="Recompute OCR even when unchanged cached results exist for the frame/config.",
    )
    preserve_manual_corrections: bool = Field(
        default=True,
        description="Preserve user-edited corrected_text during reprocessing unless confirm_overwrite_corrections=True.",
    )
    confirm_overwrite_corrections: bool = Field(
        default=False,
        description="Explicit confirmation required before overwriting saved manual OCR corrections.",
    )
    project_id: str | None = None


class OCRReprocessRequest(BaseModel):
    frame_ids: list[str] = Field(..., min_length=1)
    languages: str | None = None
    force_reprocess: bool = True
    preserve_manual_corrections: bool = True
    confirm_overwrite_corrections: bool = False
    project_id: str | None = None


class OCRLowConfidenceReprocessRequest(BaseModel):
    languages: str | None = None
    preserve_manual_corrections: bool = True
    confirm_overwrite_corrections: bool = False
    project_id: str | None = None


class OCRTextCorrectionRequest(BaseModel):
    corrected_text: str
    note: str | None = None


class ManualBoardRegionRequest(BaseModel):
    norm_x: float = Field(..., ge=0.0, lt=1.0)
    norm_y: float = Field(..., ge=0.0, lt=1.0)
    norm_width: float = Field(..., gt=0.02, le=1.0)
    norm_height: float = Field(..., gt=0.02, le=1.0)
    reprocess_frame: bool = Field(
        default=True,
        description="Immediately re-run preprocessing & OCR for this frame after saving the manual region.",
    )
    apply_to_video: bool = Field(
        default=False,
        description="Save this manual board region as a reusable video-level override.",
    )


class OCRReviewUpdateRequest(BaseModel):
    review_required: bool
    note: str | None = None


class OCRSummarySchema(BaseModel):
    video_id: str
    project_id: str | None = None
    extraction_run_id: str
    ocr_run_id: str
    ocr_engine: str
    ocr_engine_version: str
    languages_used: str
    confidence_threshold: float
    total_target_frames: int
    processed_frames: int
    successful_frames: int
    low_confidence_frames: int
    empty_text_frames: int
    failed_frames: int
    review_required_frames: int
    reused_cached_frames: int = 0
    math_frames_count: int = 0
    obstructed_frames_count: int = 0
    duplicate_text_frames_count: int = 0
    recovered_occlusion_frames_count: int = 0
    corrected_frames_count: int = 0
    noise_filtered_frames_count: int = 0
    total_noise_tokens_removed: int = 0
    average_confidence: float = 0.0
    total_duration_seconds: float = 0.0
    generated_storage_bytes: int = 0
    previous_run_summary: dict | None = None
    started_at: datetime
    completed_at: datetime | None = None


class OCRJobStatusResponse(BaseModel):
    video_id: str
    project_id: str | None = None
    ocr_run_id: str | None = None
    status: OCRJobStatusEnum
    phase: str
    progress_percent: int = Field(default=0, ge=0, le=100)
    total_frames: int = 0
    processed_frames: int = 0
    successful_frames: int = 0
    failed_frames: int = 0
    low_confidence_frames: int = 0
    review_required_frames: int = 0
    elapsed_seconds: float = 0.0
    current_activity: str = ""
    error_detail: str | None = None
    can_cancel: bool = False
    can_retry: bool = False
    updated_at: datetime | None = None
    summary: OCRSummarySchema | None = None


class OCRStartResponse(BaseModel):
    video_id: str
    ocr_run_id: str
    status: OCRJobStatusEnum
    message: str
    job: OCRJobStatusResponse


class OCRResultListResponse(BaseModel):
    video_id: str
    project_id: str | None = None
    ocr_run_id: str | None = None
    total: int
    page: int
    page_size: int
    total_pages: int
    results: list[FrameOCRResult]
    summary: OCRSummarySchema | None = None


class OCROverviewStatsResponse(BaseModel):
    total_prepared_videos: int
    videos_with_extracted_frames: int
    ocr_processed_videos: int
    ocr_jobs_running: int
    total_ocr_processed_frames: int
    successful_ocr_results: int
    low_confidence_results: int
    failed_ocr_results: int
    frames_requiring_review: int
