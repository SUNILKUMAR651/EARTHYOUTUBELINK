from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.ocr_schema import BoardRegionSchema
from app.schemas.video_schema import OutputModeEnum


class NoteBlockSchema(BaseModel):
    step_index: int = Field(..., ge=1)
    timestamp_seconds: float | None = Field(default=None, ge=0)
    block_type: str = Field(..., description="heading | question | mcq_options | mathematical_equation | handwritten_calculation | diagram | graph | table | board_snapshot | paragraph | unresolved_content")
    content: str
    confidence_score: float | None = Field(default=None, ge=0.0, le=1.0)
    needs_review: bool = True
    formatted_timestamp: str | None = None
    source_frame_id: str | None = None
    image_url: str | None = None
    manual_correction_applied: bool = False


class NotesResponse(BaseModel):
    video_id: str
    status: str
    phase_notice: str
    output_mode: OutputModeEnum | None = None
    generated_at: datetime | None = None
    overall_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    blocks: list[NoteBlockSchema] = Field(default_factory=list)
    pdf_ready: bool = False
    project_id: str | None = None
    source_type: str | None = None
    latest_pdf_job_id: str | None = None
    latest_pdf_mode: OutputModeEnum | None = None
    pdf_outdated: bool = False
    total_blocks: int = 0
    review_required_blocks: int = 0
    preview_url: str | None = None
    download_url: str | None = None
    reconstruction_version: str | None = None


class NoteBlockTypeEnum(str, Enum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    DEFINITION = "definition"
    QUESTION = "question"
    MCQ_OPTIONS = "mcq_options"
    SOLUTION = "solution"
    FORMULA = "formula"
    EXAMPLE = "example"
    MATHEMATICAL_EQUATION = "mathematical_equation"
    HANDWRITTEN_CALCULATION = "handwritten_calculation"
    DIAGRAM = "diagram"
    GRAPH = "graph"
    TABLE = "table"
    BOARD_SNAPSHOT = "board_snapshot"
    UNRESOLVED_CONTENT = "unresolved_content"


class ReviewVerificationStatusEnum(str, Enum):
    PENDING_REVIEW = "pending_review"
    LOW_CONFIDENCE = "low_confidence"
    MANUALLY_CORRECTED = "manually_corrected"
    VERIFIED = "verified"


class MCQValidationMetadataSchema(BaseModel):
    question_number: str | None = None
    options: list[dict[str, str]] = Field(default_factory=list)
    visible_marked_answer: str | None = None
    incomplete_sequence: bool = False
    missing_labels: list[str] = Field(default_factory=list)
    warning: str | None = None


class ReviewProgressSummarySchema(BaseModel):
    total_blocks: int = 0
    verified_count: int = 0
    pending_review_count: int = 0
    manually_corrected_count: int = 0
    low_confidence_count: int = 0
    manually_added_count: int = 0


class BoardStateChangeTypeEnum(str, Enum):
    INITIAL_BOARD = "initial_board"
    NEW_ADDITION = "new_addition"
    MODIFIED_WRITING = "modified_writing"
    CORRECTED_WRITING = "corrected_writing"
    PRE_ERASURE_PRESERVED = "pre_erasure_preserved"
    SCENE_TRANSITION = "scene_transition"
    OCCLUSION_RECOVERED = "occlusion_recovered"
    UNRESOLVED = "unresolved"


class ContentProvenanceEnum(str, Enum):
    MANUAL_CORRECTION = "manual_correction"
    VALIDATED_OCR = "validated_ocr"
    BOARD_IMAGE_FALLBACK = "board_image_fallback"
    UNRESOLVED_CONTENT = "unresolved_content"


class NotesJobStageEnum(str, Enum):
    WAITING = "waiting"
    PREPARING_CONTENT = "preparing_content"
    RECONSTRUCTING_BOARD = "reconstructing_board"
    PROCESSING_EQUATIONS = "processing_equations"
    PROCESSING_IMAGES = "processing_images"
    GENERATING_PDF = "generating_pdf"
    VALIDATING_PDF = "validating_pdf"
    COMPLETED = "completed"
    REVIEW_REQUIRED = "review_required"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class ReconstructedBoardBlockSchema(BaseModel):
    block_id: str
    project_id: str | None = None
    video_id: str
    source_type: str = "file"
    sequence_number: int = Field(..., ge=1)
    block_type: NoteBlockTypeEnum
    state_change_type: BoardStateChangeTypeEnum
    content_provenance: ContentProvenanceEnum
    source_frame_id: str
    related_frame_ids: list[str] = Field(default_factory=list)
    timestamp_seconds: float = Field(..., ge=0.0)
    formatted_timestamp: str
    end_timestamp_seconds: float | None = Field(default=None, ge=0.0)
    end_formatted_timestamp: str | None = None
    board_region: BoardRegionSchema | None = None
    surface_type: str = "unknown"
    text_content: str = ""
    raw_text_snapshot: str = ""
    image_ref_type: Literal["equation_crop", "processed_board", "original_frame"] | None = None
    image_url: str | None = None
    fallback_image_url: str | None = None
    ocr_confidence: float = Field(default=0.0, ge=0.0, le=100.0)
    manual_correction_status: Literal["corrected", "unmodified"] = "unmodified"
    correction_note: str | None = None
    review_status: Literal["approved", "review_required", "unresolved"] = "approved"
    verification_status: ReviewVerificationStatusEnum | None = None
    is_manually_added: bool = False
    version: int = 1
    edited_at: datetime | None = None
    original_block_type: NoteBlockTypeEnum | None = None
    mcq_metadata: MCQValidationMetadataSchema | None = None
    review_reasons: list[str] = Field(default_factory=list)
    erasure_preserved: bool = False
    math_detected: bool = False
    reconstruction_version: str = "6.0"


class ReconstructionSummarySchema(BaseModel):
    project_id: str | None = None
    video_id: str
    source_type: str = "file"
    extraction_run_id: str
    ocr_run_id: str
    source_content_version: str
    reconstruction_version: str = "6.0"
    total_input_frames: int = 0
    deduplicated_frames: int = 0
    total_blocks: int = 0
    manual_correction_blocks: int = 0
    math_equation_blocks: int = 0
    diagram_snapshot_blocks: int = 0
    erasure_preserved_blocks: int = 0
    occlusion_recovered_blocks: int = 0
    review_required_blocks: int = 0
    unresolved_blocks: int = 0
    average_confidence: float = 0.0
    duration_seconds: float = 0.0
    generated_at: datetime


class FrameCoverageEntrySchema(BaseModel):
    frame_id: str
    sequence_number: int
    timestamp_seconds: float
    included: bool = False
    role: str
    reason: str


class ReconstructedNotesResponse(BaseModel):
    video_id: str
    project_id: str | None = None
    project_title: str | None = None
    subject: str | None = None
    source_type: str = "file"
    source_attribution: str | None = None
    summary: ReconstructionSummarySchema
    blocks: list[ReconstructedBoardBlockSchema] = Field(default_factory=list)
    total_blocks: int = 0
    review_required_blocks: int = 0
    is_outdated: bool = False
    included_frames_count: int = 0
    excluded_frames_count: int = 0
    frame_coverage_report: list[FrameCoverageEntrySchema] = Field(default_factory=list)


class ReconstructionStartRequest(BaseModel):
    project_id: str | None = None
    force_reconstruct: bool = False


class ReconstructionJobStatusResponse(BaseModel):
    video_id: str
    project_id: str | None = None
    reconstruction_job_id: str | None = None
    status: NotesJobStageEnum
    phase: str
    progress_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    total_frames: int = 0
    processed_frames: int = 0
    total_blocks: int = 0
    review_required_blocks: int = 0
    elapsed_seconds: float = 0.0
    current_activity: str
    error_detail: str | None = None
    can_cancel: bool = False
    can_retry: bool = False
    is_outdated: bool = False
    source_content_version: str | None = None
    updated_at: datetime
    summary: ReconstructionSummarySchema | None = None


class PDFGenerationRequest(BaseModel):
    output_mode: OutputModeEnum = OutputModeEnum.HYBRID
    project_id: str | None = None
    force_regenerate: bool = False
    include_timestamps: bool = True


class PDFHistoryItemSchema(BaseModel):
    pdf_job_id: str
    video_id: str
    project_id: str | None = None
    output_mode: OutputModeEnum
    source_content_version: str
    reconstruction_version: str = "6.0"
    page_count: int = Field(..., ge=1)
    file_size_bytes: int = Field(..., ge=1)
    total_blocks: int = 0
    review_required_blocks: int = 0
    manual_correction_blocks: int = 0
    math_equation_blocks: int = 0
    hindi_text_detected: bool = False
    pdf_engine: str = "fpdf2+uharfbuzz"
    status: NotesJobStageEnum
    is_outdated: bool = False
    stale_reason: str | None = None
    created_at: datetime
    generation_duration_seconds: float = 0.0
    preview_url: str
    download_url: str
    quality_gate_passed: bool = True
    quality_warnings: list[str] = Field(default_factory=list)


class PDFJobStatusResponse(BaseModel):
    video_id: str
    project_id: str | None = None
    pdf_job_id: str | None = None
    output_mode: OutputModeEnum = OutputModeEnum.HYBRID
    status: NotesJobStageEnum
    phase: str
    progress_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    current_activity: str
    elapsed_seconds: float = 0.0
    pdf_ready: bool = False
    is_outdated: bool = False
    stale_reason: str | None = None
    reused_reconstruction: bool = False
    source_content_version: str | None = None
    can_cancel: bool = False
    can_retry: bool = False
    error_detail: str | None = None
    latest_pdf: PDFHistoryItemSchema | None = None
    updated_at: datetime


class PDFHistoryResponse(BaseModel):
    video_id: str
    project_id: str | None = None
    current_content_version: str | None = None
    total_generated: int = 0
    items: list[PDFHistoryItemSchema] = Field(default_factory=list)


class NotesOverviewStatsResponse(BaseModel):
    total_reconstructed_videos: int = 0
    total_reconstructed_blocks: int = 0
    total_pdfs_generated: int = 0
    pdfs_ready_videos: int = 0
    pdfs_outdated_count: int = 0
    pdf_jobs_running: int = 0
    review_required_blocks: int = 0


class NotesTitleUpdateRequest(BaseModel):
    project_title: str = Field(..., min_length=1, max_length=180)
    subject: str | None = Field(default=None, max_length=120)


class NotesBlockUpdateRequest(BaseModel):
    block_type: NoteBlockTypeEnum | None = None
    text_content: str | None = Field(default=None, max_length=12000)
    correction_note: str | None = Field(default=None, max_length=500)
    verification_status: ReviewVerificationStatusEnum | None = None
    expected_version: int | None = None
    mcq_options: list[dict[str, str]] | None = None
    visible_marked_answer: str | None = Field(default=None, max_length=40)


class NotesBlockCreateRequest(BaseModel):
    block_type: NoteBlockTypeEnum = NoteBlockTypeEnum.PARAGRAPH
    text_content: str = Field(..., min_length=1, max_length=12000)
    insert_after_block_id: str | None = None
    source_frame_id: str | None = None
    correction_note: str | None = Field(default=None, max_length=500)
    verification_status: ReviewVerificationStatusEnum = ReviewVerificationStatusEnum.MANUALLY_CORRECTED


class NotesBlockReorderRequest(BaseModel):
    block_ids: list[str] = Field(..., min_length=1)


class NotesBulkVerifyRequest(BaseModel):
    block_ids: list[str] | None = None
    include_pending_only: bool = False
    allow_low_confidence: bool = False


class CoverageAssociateFrameRequest(BaseModel):
    frame_id: str = Field(..., min_length=1, max_length=100)
    target_block_id: str | None = None
    create_new_block: bool = False
    block_type: NoteBlockTypeEnum = NoteBlockTypeEnum.BOARD_SNAPSHOT
    text_content: str | None = Field(default=None, max_length=12000)


class FrameEvidenceResponse(BaseModel):
    video_id: str
    frame_id: str
    frame_index: int = 0
    formatted_timestamp: str = "00:00"
    timestamp_seconds: float = 0.0
    image_url: str
    clean_board_url: str | None = None
    raw_ocr_text: str = ""
    cleaned_ocr_text: str = ""
    corrected_ocr_text: str | None = None
    ocr_confidence: float = 0.0
    prev_frame_id: str | None = None
    next_frame_id: str | None = None
    neighbor_candidates: list[dict] = Field(default_factory=list)


class NotesEditorWorkspaceResponse(BaseModel):
    notes: "ReconstructedNotesResponse"
    review_progress: ReviewProgressSummarySchema
    pdf_outdated: bool = False


class NotesEditorMutationResponse(BaseModel):
    video_id: str
    block: ReconstructedBoardBlockSchema | None = None
    notes: "ReconstructedNotesResponse"
    review_progress: ReviewProgressSummarySchema
    pdf_outdated: bool = False
    message: str
