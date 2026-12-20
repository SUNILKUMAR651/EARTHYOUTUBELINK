export type NavSectionId =
  | "dashboard"
  | "new-project"
  | "my-projects"
  | "video-upload"
  | "youtube-url"
  | "how-it-works"
  | "settings";

export type VideoSourceType = "file" | "youtube";

export type OutputMode = "board-exact" | "original-snapshot" | "hybrid";

export type ProcessingQuality = "fast-preview" | "balanced" | "high-precision";

export type ExtractionMode = "balanced" | "high_quality" | "maximum_accuracy";

export type ExtractionJobStatus =
  | "not_started"
  | "queued"
  | "validating_video"
  | "extracting_frames"
  | "analyzing_visual_changes"
  | "filtering_duplicates"
  | "evaluating_quality"
  | "saving_frames"
  | "generating_manifest"
  | "extraction_completed"
  | "failed"
  | "cancelled"
  | "interrupted";

export type CandidateEventType =
  | "initial_frame"
  | "periodic_checkpoint"
  | "visual_change"
  | "localized_change"
  | "scene_transition"
  | "possible_erasure"
  | "pre_transition"
  | "post_transition"
  | "final_frame"
  | "manual_selection";

export type FrameEventFilter =
  | "all"
  | "visual_changes"
  | "possible_erasures"
  | "scene_transitions"
  | "periodic_checkpoints"
  | "low_quality"
  | "selected";

export type FrameSortOption =
  | "timestamp_asc"
  | "timestamp_desc"
  | "quality_desc"
  | "change_desc";

export interface FrameExtractionConfig {
  mode: ExtractionMode;
  custom_sample_fps?: number | null;
  preserve_intermediate_steps: boolean;
  conservative_duplicate_filtering: boolean;
  preserve_pre_erasure_frames: boolean;
  output_format: "png" | "jpg";
  project_id?: string | null;
}

export interface ExtractedFrameMetadata {
  frame_id: string;
  video_id: string;
  project_id?: string | null;
  extraction_run_id: string;
  sequence_number: number;
  source_frame_number?: number | null;
  timestamp_seconds: number;
  formatted_timestamp: string;
  width: number;
  height: number;
  image_format: string;
  image_size_bytes: number;
  image_url: string;
  thumbnail_url: string;
  sharpness_score: number;
  brightness_score: number;
  contrast_score: number;
  exposure_status: string;
  visual_change_score: number;
  localized_change_score: number;
  ssim_with_previous?: number | null;
  duplicate_similarity_score?: number | null;
  selection_reason: string;
  candidate_event_type: CandidateEventType;
  quality_warning?: string | null;
  is_low_quality: boolean;
  extraction_timestamp: string;
}

export interface ExtractionSummary {
  video_id: string;
  project_id?: string | null;
  extraction_run_id: string;
  original_duration_seconds: number;
  original_resolution: string;
  original_frame_rate: number;
  extraction_mode: ExtractionMode;
  configured_sample_fps: number;
  output_format: string;
  analyzed_frame_count: number;
  selected_frame_count: number;
  redundant_frame_count: number;
  low_quality_candidate_count: number;
  potential_transition_count: number;
  possible_erasure_count: number;
  total_extraction_duration_seconds: number;
  generated_storage_bytes: number;
  processing_status: ExtractionJobStatus;
  started_at: string;
  completed_at?: string | null;
}

export interface ExtractionJobStatusResponse {
  video_id: string;
  project_id?: string | null;
  extraction_run_id?: string | null;
  status: ExtractionJobStatus;
  phase: string;
  progress_percent: number;
  analyzed_frame_count: number;
  selected_frame_count: number;
  redundant_frame_count: number;
  elapsed_seconds: number;
  current_activity: string;
  extraction_mode?: ExtractionMode | null;
  configured_sample_fps?: number | null;
  started_at?: string | null;
  updated_at?: string | null;
  completed_at?: string | null;
  error_detail?: string | null;
  can_cancel: boolean;
  can_retry: boolean;
  summary?: ExtractionSummary | null;
}

export interface ExtractionStartResponse {
  video_id: string;
  extraction_run_id: string;
  status: ExtractionJobStatus;
  message: string;
  job: ExtractionJobStatusResponse;
}

export interface FrameListResponse {
  video_id: string;
  extraction_run_id?: string | null;
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  frames: ExtractedFrameMetadata[];
  summary?: ExtractionSummary | null;
}

export interface FrameReviewSelection {
  video_id: string;
  extraction_run_id?: string | null;
  selected_frame_ids: string[];
  important_frame_ids: string[];
  needs_review_frame_ids: string[];
  updated_at?: string | null;
}

export interface FrameOverviewStats {
  videos_prepared: number;
  videos_with_extracted_frames: number;
  extraction_jobs_running: number;
  total_selected_frames: number;
  frames_requiring_review: number;
  failed_extraction_jobs: number;
}

export interface SelectedVideoFile {
  name: string;
  sizeBytes: number;
  mimeType: string;
  extension: string;
  lastModified: number;
  durationSeconds?: number;
  width?: number;
  height?: number;
}

export interface VideoMetadataSummary {
  duration_seconds: number;
  width: number;
  height: number;
  resolution: string;
  frame_rate: number;
  frame_rate_raw: string;
  video_codec: string;
  audio_codec: string | null;
  pixel_format: string | null;
  file_format: string;
  prepared_available: boolean;
  preparation_note?: string | null;
}

export interface YouTubeMetadataSummary {
  video_id: string;
  original_url: string;
  canonical_url: string;
  title: string;
  channel_name: string;
  thumbnail_url: string;
  duration_seconds: number | null;
  duration_iso: string | null;
  published_at: string | null;
  source_type: "youtube";
  availability_status: string;
  metadata_source: string;
  processing_status: string;
  ingestion_supported: boolean;
  cached?: boolean;
  fetched_at?: string | null;
  duration_note?: string | null;
  message: string;
}

export interface YouTubeIngestionCapabilities {
  direct_stream_ingestion_supported: boolean;
  authorized_library_configured: boolean;
  authorized_direct_media_url_supported?: boolean;
  ytdlp_ingestion_supported?: boolean;
  supported_methods: string[];
  unified_pipeline_stages?: string[];
  limitation_reason: string;
  fallback_method: string;
}

export interface YouTubeIngestionResponse {
  project_id: string;
  youtube_video_id?: string | null;
  ingestion_method: string;
  ingestion_supported: boolean;
  status: string;
  message: string;
  upload?: {
    video_id: string;
    original_filename: string;
    stored_filename: string;
    content_type: string;
    file_size_bytes: number;
    output_mode: OutputMode;
    quality: ProcessingQuality;
    status: string;
    progress_percent: number;
    uploaded_at: string;
    metadata?: VideoMetadataSummary | null;
    message: string;
    frame_extraction_status?: string | null;
    frame_extraction_run_id?: string | null;
  } | null;
  frame_extraction_status?: string | null;
  frame_extraction_run_id?: string | null;
}

export interface YouTubeProjectStatusResponse {
  project_id: string;
  youtube_video_id?: string | null;
  youtube_metadata?: YouTubeMetadataSummary | null;
  direct_ingestion_supported: boolean;
  authorized_library_configured: boolean;
  youtube_ingestion_status: string;
  limitation_reason: string;
  backend_video_id?: string | null;
  phase3_status?: string | null;
  phase3_progress_percent?: number | null;
  phase3_message?: string | null;
  video_metadata?: VideoMetadataSummary | null;
  frame_extraction_status?: ExtractionJobStatusResponse | null;
  ocr_status?: OCRJobStatusResponse | null;
  pdf_status?: PDFJobStatusResponse | null;
  youtube_download_status?: string | null;
  youtube_download_progress_percent?: number | null;
  youtube_download_message?: string | null;
  youtube_download_error?: string | null;
  pipeline_stage_label?: string;
  pdf_ready?: boolean;
}

export type OCRJobStatus =
  | "awaiting_ocr"
  | "queued"
  | "detecting_board_region"
  | "preprocessing_images"
  | "extracting_text"
  | "ocr_completed"
  | "review_required"
  | "failed"
  | "cancelled"
  | "interrupted";

export type OCRScope = "all" | "selected" | "important" | "review" | "custom";

export type OCRResultFilter =
  | "all"
  | "successful"
  | "low_confidence"
  | "failed"
  | "review_required"
  | "empty_text"
  | "partially_obstructed"
  | "unreadable_math"
  | "suspected_non_educational"
  | "corrected"
  | "duplicate_text";

export type OCRReviewCategory =
  | "high_confidence_text"
  | "low_confidence_text"
  | "partially_obstructed"
  | "unreadable_math"
  | "empty_board"
  | "suspected_non_educational"
  | "failed_ocr";

export interface ExcludedRegion {
  label: string;
  reason: string;
  norm_x: number;
  norm_y: number;
  norm_width: number;
  norm_height: number;
}

export type OCRSortOption =
  | "timestamp_asc"
  | "timestamp_desc"
  | "confidence_asc"
  | "confidence_desc";

export interface BoardRegion {
  x: number;
  y: number;
  width: number;
  height: number;
  norm_x: number;
  norm_y: number;
  norm_width: number;
  norm_height: number;
  polygon_points: number[][];
}

export interface BoardDetectionMetadata {
  surface_type: string;
  board_region: BoardRegion;
  detection_confidence: number;
  detection_method?: string;
  perspective_corrected: boolean;
  is_manual_override: boolean;
  teacher_obscured_flag: boolean;
  board_review_required: boolean;
  exclusion_regions?: ExcludedRegion[];
  occlusion_ratio?: number;
  banner_excluded_ratio?: number;
  detection_note: string;
}

export interface PreprocessingMetadata {
  selected_variant: string;
  board_polarity: "light_board" | "dark_board" | "mixed";
  deskew_angle_degrees: number;
  upscaled: boolean;
  processed_width: number;
  processed_height: number;
  candidates_evaluated: string[];
}

export interface OCRTextBox {
  text: string;
  x: number;
  y: number;
  width: number;
  height: number;
  confidence: number;
  block_num: number;
  line_num: number;
  word_num: number;
}

export interface RemovedNoiseToken {
  text: string;
  reason: string;
  confidence: number;
  norm_x: number;
  norm_y: number;
}

export interface FrameOCRResult {
  project_id?: string | null;
  video_id: string;
  frame_id: string;
  extraction_run_id: string;
  ocr_run_id: string;
  sequence_number: number;
  timestamp_seconds: number;
  formatted_timestamp: string;
  original_image_url: string;
  thumbnail_url: string;
  processed_image_url?: string | null;
  mask_image_url?: string | null;
  equation_crop_url?: string | null;
  board_detection: BoardDetectionMetadata;
  preprocessing?: PreprocessingMetadata | null;
  raw_text: string;
  validated_text?: string;
  validated_ocr_confidence?: number | null;
  removed_noise_tokens?: RemovedNoiseToken[];
  noise_filter_summary?: string | null;
  baseline_validated_text?: string | null;
  corrected_text?: string | null;
  has_manual_correction?: boolean;
  correction_note?: string | null;
  corrected_at?: string | null;
  bounding_boxes: OCRTextBox[];
  ocr_confidence: number;
  raw_ocr_confidence?: number | null;
  detected_language: string;
  ocr_engine: string;
  ocr_engine_version: string;
  languages_used: string;
  processing_status: "success" | "low_confidence" | "empty" | "failed";
  review_category?: OCRReviewCategory;
  math_detected?: boolean;
  math_symbols_found?: string[];
  math_review_required?: boolean;
  recovered_from_frame_id?: string | null;
  recovery_note?: string | null;
  is_duplicate_text_state?: boolean;
  duplicate_of_frame_id?: string | null;
  temporal_similarity_score?: number | null;
  baseline_raw_text?: string | null;
  baseline_ocr_confidence?: number | null;
  processing_duration_ms: number;
  review_required: boolean;
  review_reasons: string[];
  error_detail?: string | null;
  updated_at: string;
}

export interface OCRSummary {
  video_id: string;
  project_id?: string | null;
  extraction_run_id: string;
  ocr_run_id: string;
  ocr_engine: string;
  ocr_engine_version: string;
  languages_used: string;
  confidence_threshold: number;
  total_target_frames: number;
  processed_frames: number;
  successful_frames: number;
  low_confidence_frames: number;
  empty_text_frames: number;
  failed_frames: number;
  review_required_frames: number;
  reused_cached_frames: number;
  math_frames_count?: number;
  obstructed_frames_count?: number;
  duplicate_text_frames_count?: number;
  recovered_occlusion_frames_count?: number;
  corrected_frames_count?: number;
  noise_filtered_frames_count?: number;
  total_noise_tokens_removed?: number;
  average_confidence: number;
  total_duration_seconds: number;
  generated_storage_bytes: number;
  previous_run_summary?: {
    ocr_run_id?: string;
    processed_frames?: number;
    successful_frames?: number;
    low_confidence_frames?: number;
    review_required_frames?: number;
    average_confidence?: number;
    total_duration_seconds?: number;
    generated_storage_bytes?: number;
  } | null;
  started_at: string;
  completed_at?: string | null;
}

export interface OCRJobStatusResponse {
  video_id: string;
  project_id?: string | null;
  ocr_run_id?: string | null;
  status: OCRJobStatus;
  phase: string;
  progress_percent: number;
  total_frames: number;
  processed_frames: number;
  successful_frames: number;
  failed_frames: number;
  low_confidence_frames: number;
  review_required_frames: number;
  elapsed_seconds: number;
  current_activity: string;
  error_detail?: string | null;
  can_cancel: boolean;
  can_retry: boolean;
  updated_at?: string | null;
  summary?: OCRSummary | null;
}

export interface OCRStartResponse {
  video_id: string;
  ocr_run_id: string;
  status: OCRJobStatus;
  message: string;
  job: OCRJobStatusResponse;
}

export interface OCRResultListResponse {
  video_id: string;
  project_id?: string | null;
  ocr_run_id?: string | null;
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  results: FrameOCRResult[];
  summary?: OCRSummary | null;
}

export interface OCROverviewStats {
  total_prepared_videos: number;
  videos_with_extracted_frames: number;
  ocr_processed_videos: number;
  ocr_jobs_running: number;
  total_ocr_processed_frames: number;
  successful_ocr_results: number;
  low_confidence_results: number;
  failed_ocr_results: number;
  frames_requiring_review: number;
}

export interface NoteBlockItem {
  step_index: number;
  timestamp_seconds: number | null;
  block_type: string;
  content: string;
  confidence_score: number | null;
  needs_review: boolean;
}

export interface ProjectDraft {
  id: string;
  title: string;
  subject: string;
  sourceType: VideoSourceType;
  fileInfo: SelectedVideoFile | null;
  youtubeUrl: string;
  youtubeVideoId: string | null;
  outputMode: OutputMode;
  quality: ProcessingQuality;
  preserveIntermediateSteps: boolean;
  flagLowConfidence: boolean;
  createdAt: string;
  status:
    | "configured-phase-1"
    | "uploaded"
    | "validating"
    | "metadata_extracted"
    | "metadata_retrieved"
    | "preparation_completed"
    | "failed";
  backendVideoId?: string;
  backendStoredFilename?: string;
  backendStatus?: string;
  backendPhase?: string;
  backendProgressPercent?: number;
  backendUploadedAt?: string;
  backendMessage?: string;
  backendMetadata?: VideoMetadataSummary;
  youtubeMetadata?: YouTubeMetadataSummary;
  youtubeIngestionStatus?: string;
  backendNotesStatus?: string;
  backendNotesNotice?: string;
  backendNotesPdfReady?: boolean;
  backendNotesBlocks?: NoteBlockItem[];
  frameExtractionStatus?: ExtractionJobStatus | null;
  frameExtractionRunId?: string | null;
  frameExtractionMode?: string | null;
  frameCount?: number | null;
  frameExtractionUpdatedAt?: string | null;
  ocrStatus?: OCRJobStatus | null;
  ocrRunId?: string | null;
  ocrProcessedCount?: number | null;
  ocrSuccessCount?: number | null;
  ocrFailedCount?: number | null;
  ocrReviewCount?: number | null;
  notesStatus?: string | null;
  reconstructedBlockCount?: number | null;
  latestPdfJobId?: string | null;
  latestPdfMode?: string | null;
  pdfOutdated?: boolean | null;
}

export type NotesJobStage =
  | "waiting"
  | "preparing_content"
  | "reconstructing_board"
  | "processing_equations"
  | "processing_images"
  | "generating_pdf"
  | "validating_pdf"
  | "completed"
  | "review_required"
  | "failed"
  | "cancelled"
  | "interrupted";

export type NoteBlockType =
  | "heading"
  | "paragraph"
  | "definition"
  | "question"
  | "mcq_options"
  | "solution"
  | "formula"
  | "example"
  | "mathematical_equation"
  | "handwritten_calculation"
  | "diagram"
  | "graph"
  | "table"
  | "board_snapshot"
  | "unresolved_content";

export type ReviewVerificationStatus =
  | "pending_review"
  | "low_confidence"
  | "manually_corrected"
  | "verified";

export interface MCQValidationMetadata {
  question_number?: string | null;
  options: Array<{ label: string; text: string }>;
  visible_marked_answer?: string | null;
  incomplete_sequence: boolean;
  missing_labels: string[];
  warning?: string | null;
}

export interface ReviewProgressSummary {
  total_blocks: number;
  verified_count: number;
  pending_review_count: number;
  manually_corrected_count: number;
  low_confidence_count: number;
  manually_added_count: number;
}

export interface FrameCoverageEntry {
  frame_id: string;
  sequence_number: number;
  timestamp_seconds: number;
  included: boolean;
  role: string;
  reason: string;
}

export interface FrameEvidenceResponse {
  video_id: string;
  frame_id: string;
  frame_index: number;
  formatted_timestamp: string;
  timestamp_seconds: number;
  image_url: string;
  clean_board_url?: string | null;
  raw_ocr_text: string;
  cleaned_ocr_text: string;
  corrected_ocr_text?: string | null;
  ocr_confidence: number;
  prev_frame_id?: string | null;
  next_frame_id?: string | null;
  neighbor_candidates: Array<{
    frame_id: string;
    frame_index: number;
    formatted_timestamp: string;
    image_url: string;
    ocr_text: string;
    ocr_confidence: number;
  }>;
}

export interface ReconstructedBoardBlock {
  block_id: string;
  project_id?: string | null;
  video_id: string;
  source_type: string;
  sequence_number: number;
  block_type: NoteBlockType;
  state_change_type: string;
  content_provenance:
    | "manual_correction"
    | "validated_ocr"
    | "board_image_fallback"
    | "unresolved_content";
  source_frame_id: string;
  related_frame_ids: string[];
  timestamp_seconds: number;
  formatted_timestamp: string;
  end_timestamp_seconds?: number | null;
  end_formatted_timestamp?: string | null;
  board_region?: BoardRegion | null;
  surface_type: string;
  text_content: string;
  raw_text_snapshot: string;
  image_ref_type?: "equation_crop" | "processed_board" | "original_frame" | null;
  image_url?: string | null;
  fallback_image_url?: string | null;
  ocr_confidence: number;
  manual_correction_status: "corrected" | "unmodified";
  correction_note?: string | null;
  review_status: "approved" | "review_required" | "unresolved";
  verification_status?: ReviewVerificationStatus | null;
  is_manually_added?: boolean;
  version?: number;
  edited_at?: string | null;
  original_block_type?: NoteBlockType | null;
  mcq_metadata?: MCQValidationMetadata | null;
  review_reasons: string[];
  erasure_preserved: boolean;
  math_detected: boolean;
  reconstruction_version: string;
}

export interface ReconstructionSummary {
  project_id?: string | null;
  video_id: string;
  source_type: string;
  extraction_run_id: string;
  ocr_run_id: string;
  source_content_version: string;
  reconstruction_version: string;
  total_input_frames: number;
  deduplicated_frames: number;
  total_blocks: number;
  manual_correction_blocks: number;
  math_equation_blocks: number;
  diagram_snapshot_blocks: number;
  erasure_preserved_blocks: number;
  occlusion_recovered_blocks: number;
  review_required_blocks: number;
  unresolved_blocks: number;
  average_confidence: number;
  duration_seconds: number;
  generated_at: string;
}

export interface ReconstructedNotesResponse {
  video_id: string;
  project_id?: string | null;
  project_title?: string | null;
  subject?: string | null;
  source_type: string;
  source_attribution?: string | null;
  summary: ReconstructionSummary;
  blocks: ReconstructedBoardBlock[];
  total_blocks: number;
  review_required_blocks: number;
  is_outdated: boolean;
  included_frames_count?: number;
  excluded_frames_count?: number;
  frame_coverage_report?: FrameCoverageEntry[];
}

export interface NotesEditorWorkspaceResponse {
  notes: ReconstructedNotesResponse;
  review_progress: ReviewProgressSummary;
  pdf_outdated: boolean;
}

export interface NotesEditorMutationResponse {
  video_id: string;
  block?: ReconstructedBoardBlock | null;
  notes: ReconstructedNotesResponse;
  review_progress: ReviewProgressSummary;
  pdf_outdated: boolean;
  message: string;
}

export interface ReconstructionJobStatusResponse {
  video_id: string;
  project_id?: string | null;
  reconstruction_job_id?: string | null;
  status: NotesJobStage;
  phase: string;
  progress_percent: number;
  total_frames: number;
  processed_frames: number;
  total_blocks: number;
  review_required_blocks: number;
  elapsed_seconds: number;
  current_activity: string;
  error_detail?: string | null;
  can_cancel: boolean;
  can_retry: boolean;
  is_outdated: boolean;
  source_content_version?: string | null;
  updated_at: string;
  summary?: ReconstructionSummary | null;
}

export interface PDFHistoryItem {
  pdf_job_id: string;
  video_id: string;
  project_id?: string | null;
  output_mode: OutputMode;
  source_content_version: string;
  reconstruction_version: string;
  page_count: number;
  file_size_bytes: number;
  total_blocks: number;
  review_required_blocks: number;
  manual_correction_blocks: number;
  math_equation_blocks: number;
  hindi_text_detected: boolean;
  pdf_engine: string;
  status: NotesJobStage;
  is_outdated: boolean;
  stale_reason?: string | null;
  created_at: string;
  generation_duration_seconds: number;
  preview_url: string;
  download_url: string;
}

export interface PDFJobStatusResponse {
  video_id: string;
  project_id?: string | null;
  pdf_job_id?: string | null;
  output_mode: OutputMode;
  status: NotesJobStage;
  phase: string;
  progress_percent: number;
  current_activity: string;
  elapsed_seconds: number;
  pdf_ready: boolean;
  is_outdated: boolean;
  stale_reason?: string | null;
  reused_reconstruction: boolean;
  source_content_version?: string | null;
  can_cancel: boolean;
  can_retry: boolean;
  error_detail?: string | null;
  latest_pdf?: PDFHistoryItem | null;
  updated_at: string;
}

export interface PDFHistoryResponse {
  video_id: string;
  project_id?: string | null;
  current_content_version?: string | null;
  total_generated: number;
  items: PDFHistoryItem[];
}

export interface NotesOverviewStats {
  total_reconstructed_videos: number;
  total_reconstructed_blocks: number;
  total_pdfs_generated: number;
  pdfs_ready_videos: number;
  pdfs_outdated_count: number;
  pdf_jobs_running: number;
  review_required_blocks: number;
}

export interface WorkspaceSettings {
  workspaceName: string;
  userName: string;
  userRole: string;
  defaultOutputMode: OutputMode;
  defaultQuality: ProcessingQuality;
  confidenceThreshold: number;
  preserveIntermediateSteps: boolean;
  flagLowConfidence: boolean;
}

export interface ValidationResult {
  valid: boolean;
  error?: string;
}
