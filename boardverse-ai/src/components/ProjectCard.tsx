"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  ExternalLink,
  Eye,
  FileCheck2,
  FileText,
  FileVideo,
  Film,
  Images,
  Info,
  Link2,
  Loader2,
  RefreshCw,
  RotateCcw,
  ScanText,
  Sparkles,
  Trash2,
  Tv,
  Upload,
} from "lucide-react";
import { FrameExtractionDialog } from "@/components/FrameExtractionDialog";
import { FrameExtractionProgress } from "@/components/FrameExtractionProgress";
import { FrameExtractionStatus } from "@/components/FrameExtractionStatus";
import { FrameGallery } from "@/components/FrameGallery";
import { OcrGallery } from "@/components/OcrGallery";
import { ReconstructedNotesModal } from "@/components/ReconstructedNotesModal";
import {
  ApiError,
  associateLocalVideoToYouTubeProject,
  cancelFrameExtraction,
  cancelOcrProcessing,
  cancelPdfJob,
  detachYouTubeProjectVideo,
  downloadPdfAuthenticated,
  ensurePdfReady,
  fetchYouTubeMetadata,
  generatePdfNotes,
  getFrameExtractionStatus,
  getOcrStatus,
  getPdfStatus,
  getVideoMetadata,
  getVideoNotes,
  getVideoProcessingStatus,
  getYouTubeProjectStatus,
  ingestAuthorizedDirectMediaUrl,
  processYouTubeProject,
  regeneratePdfNotes,
  reprocessLowConfidenceOcr,
  retryFailedOcr,
  retryFrameExtraction,
  retryPdfJob,
  saveBackendProject,
  startFrameExtraction,
  startOcrProcessing,
  startYouTubeDownloadAndProcess,
  startYouTubeIngestion,
  uploadVideoToBackend,
} from "@/lib/api";
import {
  ACCEPTED_VIDEO_EXTENSIONS,
  OUTPUT_MODE_OPTIONS,
  PROCESSING_QUALITY_OPTIONS,
} from "@/lib/constants";
import {
  formatDuration,
  formatFileSize,
  getFileExtension,
  validateVideoFile,
} from "@/lib/validation";
import type {
  ExtractionJobStatus,
  ExtractionJobStatusResponse,
  FrameExtractionConfig,
  NotesJobStage,
  OCRJobStatus,
  OCRJobStatusResponse,
  OCRResultFilter,
  OutputMode,
  PDFJobStatusResponse,
  ProjectDraft,
  YouTubeIngestionCapabilities,
  YouTubeProjectStatusResponse,
} from "@/types/project";

interface ProjectCardProps {
  project: ProjectDraft;
  onUpdateProject: (id: string, patch: Partial<ProjectDraft>) => void;
  onDelete: (id: string) => void;
  onExtractionUpdated?: () => void;
  youtubeCapabilities?: YouTubeIngestionCapabilities | null;
}

const ACTIVE_EXTRACTION_STATUSES = new Set<ExtractionJobStatus>([
  "queued",
  "validating_video",
  "extracting_frames",
  "analyzing_visual_changes",
  "filtering_duplicates",
  "evaluating_quality",
  "saving_frames",
  "generating_manifest",
]);

const ACTIVE_OCR_STATUSES = new Set<OCRJobStatus>([
  "queued",
  "detecting_board_region",
  "preprocessing_images",
  "extracting_text",
]);

const ACTIVE_NOTES_STAGES = new Set<NotesJobStage>([
  "waiting",
  "preparing_content",
  "reconstructing_board",
  "processing_equations",
  "processing_images",
  "generating_pdf",
  "validating_pdf",
]);

function getOcrBadgeDisplay(status: OCRJobStatus): {
  label: string;
  className: string;
} {
  switch (status) {
    case "queued":
      return {
        label: "Phase 5: Queued",
        className: "border-cyan-500/35 bg-cyan-500/10 text-cyan-200",
      };
    case "detecting_board_region":
      return {
        label: "Phase 5: Detecting Board Region",
        className: "border-cyan-500/35 bg-cyan-500/15 text-cyan-100",
      };
    case "preprocessing_images":
      return {
        label: "Phase 5: Preprocessing Images",
        className: "border-cyan-500/35 bg-cyan-500/15 text-cyan-100",
      };
    case "extracting_text":
      return {
        label: "Phase 5: Extracting Text",
        className: "border-cyan-500/35 bg-cyan-500/15 text-cyan-100",
      };
    case "ocr_completed":
      return {
        label: "Phase 5: OCR Completed",
        className: "border-emerald-500/35 bg-emerald-500/15 text-emerald-200",
      };
    case "review_required":
      return {
        label: "Phase 5: Review Required",
        className: "border-amber-500/40 bg-amber-500/15 text-amber-200",
      };
    case "failed":
    case "interrupted":
    case "cancelled":
      return {
        label:
          status === "failed"
            ? "Phase 5: OCR Failed"
            : status === "interrupted"
            ? "Phase 5: OCR Interrupted"
            : "Phase 5: OCR Cancelled",
        className: "border-rose-500/40 bg-rose-500/15 text-rose-200",
      };
    case "awaiting_ocr":
    default:
      return {
        label: "Phase 5: Awaiting OCR",
        className: "border-slate-700 bg-slate-900 text-slate-300",
      };
  }
}

function mapDraftStatus(raw: string): ProjectDraft["status"] {
  if (
    raw === "uploaded" ||
    raw === "validating" ||
    raw === "metadata_extracted" ||
    raw === "metadata_retrieved" ||
    raw === "preparation_completed" ||
    raw === "failed"
  ) {
    return raw;
  }
  return "uploaded";
}

export function ProjectCard({
  project,
  onUpdateProject,
  onDelete,
  onExtractionUpdated,
  youtubeCapabilities = null,
}: ProjectCardProps) {
  const [expanded, setExpanded] = useState(false);
  const [loadingAction, setLoadingAction] = useState<
    | "upload"
    | "status"
    | "metadata"
    | "notes"
    | "youtube"
    | "yt-ingest"
    | "yt-download"
    | "yt-status"
    | "extract"
    | "extract-status"
    | "ocr"
    | "ocr-status"
    | "pdf"
    | "pdf-status"
    | "pdf-download"
    | null
  >(null);
  const [inlineUploadProgress, setInlineUploadProgress] = useState<
    number | null
  >(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [ytStatusDetails, setYtStatusDetails] =
    useState<YouTubeProjectStatusResponse | null>(null);
  const [extractDialogOpen, setExtractDialogOpen] = useState(false);
  const [galleryOpen, setGalleryOpen] = useState(false);
  const [extractionJob, setExtractionJob] =
    useState<ExtractionJobStatusResponse | null>(null);
  const [extractDialogError, setExtractDialogError] = useState<string | null>(null);
  const [ocrJob, setOcrJob] = useState<OCRJobStatusResponse | null>(null);
  const [ocrGalleryOpen, setOcrGalleryOpen] = useState(false);
  const [ocrInitialFilter, setOcrInitialFilter] = useState<OCRResultFilter>("all");
  const [pdfJob, setPdfJob] = useState<PDFJobStatusResponse | null>(null);
  const [selectedPdfMode, setSelectedPdfMode] = useState<OutputMode>(
    project.outputMode ?? "board-exact"
  );
  const [pdfStatusNotice, setPdfStatusNotice] = useState<string | null>(null);
  const pendingDownloadModeRef = useRef<OutputMode | null>(null);
  const extractionPollInFlightRef = useRef(false);
  const ocrPollInFlightRef = useRef(false);
  const pdfPollInFlightRef = useRef(false);
  const [notesModalOpen, setNotesModalOpen] = useState(false);
  const [notesModalTab, setNotesModalTab] = useState<"notes" | "coverage" | "pdf">("notes");
  const [confirmReprocessOcrOpen, setConfirmReprocessOcrOpen] = useState(false);
  const [preserveManualCorrections, setPreserveManualCorrections] = useState(true);
  const [autoRunOcrOnAssociate, setAutoRunOcrOnAssociate] = useState(true);
  const [directMediaOpen, setDirectMediaOpen] = useState(false);
  const [directMediaUrlDraft, setDirectMediaUrlDraft] = useState("");

  const inlineFileInputRef = useRef<HTMLInputElement | null>(null);

  const outputModeLabel =
    OUTPUT_MODE_OPTIONS.find((m) => m.id === project.outputMode)?.title ??
    project.outputMode;
  const qualityLabel =
    PROCESSING_QUALITY_OPTIONS.find((q) => q.id === project.quality)?.title ??
    project.quality;

  const formattedDate = new Date(project.createdAt).toLocaleDateString(
    undefined,
    {
      month: "short",
      day: "numeric",
      year: "numeric",
    }
  );

  const handleCheckStatus = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("status");
    try {
      const res = await getVideoProcessingStatus(project.backendVideoId);
      let metadata = res.metadata ?? project.backendMetadata;
      if (!metadata) {
        try {
          metadata = await getVideoMetadata(project.backendVideoId);
        } catch {
          // Ignore if metadata endpoint not yet populated
        }
      }
      onUpdateProject(project.id, {
        status: mapDraftStatus(res.status),
        backendStatus: res.status,
        backendPhase: res.phase,
        backendProgressPercent: res.progress_percent,
        backendMessage: res.message,
        ...(metadata ? { backendMetadata: metadata } : {}),
      });
      setExpanded(true);
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Status check failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to check video status from backend."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleFetchMetadata = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("metadata");
    try {
      const meta = await getVideoMetadata(project.backendVideoId);
      onUpdateProject(project.id, {
        status: mapDraftStatus(meta.processing_status),
        backendStatus: meta.processing_status,
        backendMetadata: meta,
      });
      setExpanded(true);
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Metadata fetch failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to fetch FFprobe metadata from backend."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleCheckNotes = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("notes");
    try {
      const res = await getVideoNotes(project.backendVideoId);
      onUpdateProject(project.id, {
        backendNotesStatus: res.status,
        backendNotesNotice: res.phase_notice,
        backendNotesPdfReady: res.pdf_ready,
        backendNotesBlocks: res.blocks,
      });
      setExpanded(true);
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Notes check failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to fetch notes from backend."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const pollPhase3ToAutoPhase4 = useCallback(
    async (videoId: string) => {
      for (let i = 0; i < 20; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 600));
        try {
          const statusRes = await getVideoProcessingStatus(videoId);
          onUpdateProject(project.id, {
            status: mapDraftStatus(statusRes.status),
            backendStatus: statusRes.status,
            backendPhase: statusRes.phase,
            backendProgressPercent: statusRes.progress_percent,
            backendMessage: statusRes.message,
            ...(project.sourceType === "youtube"
              ? { youtubeIngestionStatus: statusRes.status }
              : {}),
            ...(statusRes.frame_extraction_status
              ? {
                  frameExtractionStatus:
                    statusRes.frame_extraction_status as ProjectDraft["frameExtractionStatus"],
                  frameExtractionRunId:
                    statusRes.frame_extraction_run_id ?? null,
                }
              : {}),
            ...(statusRes.metadata
              ? { backendMetadata: statusRes.metadata }
              : {}),
          });
          if (statusRes.status === "preparation_completed") {
            try {
              const st = await getFrameExtractionStatus(videoId);
              setExtractionJob(st);
              const nextCount =
                st.summary?.selected_frame_count ??
                (st.status === "extraction_completed"
                  ? st.selected_frame_count
                  : null);
              onUpdateProject(project.id, {
                frameExtractionStatus: st.status,
                frameExtractionRunId: st.extraction_run_id ?? null,
                frameExtractionMode:
                  st.extraction_mode ?? project.frameExtractionMode,
                frameCount: nextCount ?? project.frameCount ?? null,
                frameExtractionUpdatedAt:
                  st.updated_at ?? new Date().toISOString(),
                ...(project.sourceType === "youtube"
                  ? {
                      youtubeIngestionStatus:
                        st.status === "extraction_completed"
                          ? "extraction_completed"
                          : "extracting_frames",
                    }
                  : {}),
              });
              onExtractionUpdated?.();
            } catch {
              // Effect polling will retry
            }
            break;
          }
          if (statusRes.status === "failed") {
            break;
          }
        } catch {
          break;
        }
      }
    },
    [
      onExtractionUpdated,
      onUpdateProject,
      project.frameCount,
      project.frameExtractionMode,
      project.id,
      project.sourceType,
    ]
  );

  const handleInlineFileUpload = async (
    event: React.ChangeEvent<HTMLInputElement>
  ) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;

    const validation = validateVideoFile(file);
    if (!validation.valid) {
      setActionError(validation.error ?? "Invalid video file selected.");
      return;
    }

    setActionError(null);
    setLoadingAction("upload");
    setInlineUploadProgress(0);

    try {
      let res;
      if (project.sourceType === "youtube") {
        // Ensure YouTube project exists on backend before atomic association
        await saveBackendProject(project).catch(() => {});
        const assoc = await associateLocalVideoToYouTubeProject(
          project.id,
          file,
          project.outputMode,
          project.quality,
          (pct) => setInlineUploadProgress(pct),
          {
            preserveIntermediateSteps: project.preserveIntermediateSteps,
            autoExtractFrames: true,
            autoRunOcr: autoRunOcrOnAssociate,
            autoGeneratePdf: autoRunOcrOnAssociate,
          }
        );
        if (!assoc.upload) {
          throw new Error(assoc.message || "Association did not return upload metadata.");
        }
        res = assoc.upload;
      } else {
        res = await uploadVideoToBackend(
          file,
          project.outputMode,
          project.quality,
          (pct) => setInlineUploadProgress(pct),
          {
            preserveIntermediateSteps: project.preserveIntermediateSteps,
            autoExtractFrames: true,
            autoRunOcr: true,
            autoGeneratePdf: true,
          }
        );
      }
      onUpdateProject(project.id, {
        status: mapDraftStatus(res.status),
        fileInfo: {
          name: res.original_filename,
          sizeBytes: res.file_size_bytes,
          mimeType: res.content_type,
          extension: getFileExtension(res.original_filename),
          lastModified: file.lastModified,
          durationSeconds: res.metadata?.duration_seconds,
          width: res.metadata?.width,
          height: res.metadata?.height,
        },
        backendVideoId: res.video_id,
        backendStoredFilename: res.stored_filename,
        backendStatus: res.status,
        backendPhase:
          res.status === "preparation_completed"
            ? "Phase 3 (Preparation Completed)"
            : "Phase 3 (Metadata Extracted · Preparing)",
        backendProgressPercent: res.progress_percent,
        backendUploadedAt: res.uploaded_at,
        backendMessage: res.message,
        ...(project.sourceType === "youtube"
          ? { youtubeIngestionStatus: res.status }
          : {}),
        frameExtractionStatus:
          (res.frame_extraction_status as ProjectDraft["frameExtractionStatus"]) ??
          "not_started",
        frameExtractionRunId: res.frame_extraction_run_id ?? null,
        ...(res.metadata ? { backendMetadata: res.metadata } : {}),
      });
      setExpanded(true);
      await pollPhase3ToAutoPhase4(res.video_id);
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Upload failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to upload video to backend."
      );
    } finally {
      setLoadingAction(null);
      setInlineUploadProgress(null);
    }
  };

  const handleRefreshYoutubeMetadata = async () => {
    if (!project.youtubeUrl) return;
    setActionError(null);
    setLoadingAction("youtube");
    try {
      const meta = await fetchYouTubeMetadata(project.youtubeUrl, true);
      onUpdateProject(project.id, {
        ...(isUploaded ? {} : { status: "metadata_retrieved" as const }),
        youtubeVideoId: meta.video_id,
        subject: project.subject || meta.channel_name,
        ...(isUploaded
          ? {}
          : {
              backendStatus: meta.processing_status,
              backendPhase: "Metadata Available (Authorized Media Required)",
              backendMessage: meta.message,
              youtubeIngestionStatus: "direct_ingestion_unavailable",
            }),
        youtubeMetadata: meta,
      });
      setExpanded(true);
    } catch (error) {
      const baseMsg =
        error instanceof ApiError
          ? `YouTube metadata lookup failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to retrieve YouTube metadata from FastAPI backend.";
      setActionError(
        project.youtubeMetadata
          ? `${baseMsg} Previously saved YouTube metadata has been preserved.`
          : baseMsg
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleIngestDirectMediaUrl = async () => {
    const trimmed = directMediaUrlDraft.trim();
    if (!trimmed) {
      setActionError("Enter an authorized direct media URL (.mp4, .mov, .webm, .mkv, .avi).");
      return;
    }
    setActionError(null);
    setLoadingAction("yt-ingest");
    try {
      await saveBackendProject(project).catch(() => {});
      const ingestRes = await ingestAuthorizedDirectMediaUrl(project.id, {
        media_url: trimmed,
        auto_extract_frames: true,
        auto_run_ocr: autoRunOcrOnAssociate,
        auto_generate_pdf: autoRunOcrOnAssociate,
      });
      if (ingestRes.upload) {
        const up = ingestRes.upload;
        onUpdateProject(project.id, {
          status: mapDraftStatus(up.status),
          fileInfo: {
            name: up.original_filename,
            sizeBytes: up.file_size_bytes,
            mimeType: up.content_type,
            extension: getFileExtension(up.original_filename),
            lastModified: Date.now(),
            durationSeconds: up.metadata?.duration_seconds,
            width: up.metadata?.width,
            height: up.metadata?.height,
          },
          backendVideoId: up.video_id,
          backendStoredFilename: up.stored_filename,
          backendStatus: up.status,
          backendPhase:
            up.status === "preparation_completed"
              ? "Phase 3 (Preparation Completed)"
              : "Phase 3 (Metadata Extracted · Preparing)",
          backendProgressPercent: up.progress_percent,
          backendUploadedAt: up.uploaded_at,
          backendMessage: ingestRes.message,
          youtubeIngestionStatus: up.status,
          frameExtractionStatus:
            (up.frame_extraction_status as ProjectDraft["frameExtractionStatus"]) ??
            "not_started",
          frameExtractionRunId: up.frame_extraction_run_id ?? null,
          ...(up.metadata ? { backendMetadata: up.metadata } : {}),
        });
        setDirectMediaOpen(false);
        setDirectMediaUrlDraft("");
        setExpanded(true);
        await pollPhase3ToAutoPhase4(up.video_id);
      }
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Direct media ingestion failed (HTTP ${error.statusCode}): ${error.message}`
          : "Authorized direct media URL ingestion failed."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleUnifiedProcessYouTube = async () => {
    setActionError(null);
    setLoadingAction("yt-ingest");
    try {
      await saveBackendProject(project).catch(() => {});
      const st = await processYouTubeProject(project.id, {
        mode: project.quality === "high-precision" ? "high_quality" : "balanced",
        run_frame_extraction: true,
        run_ocr: true,
        force_reprocess: false,
      });
      setYtStatusDetails(st);
      if (st.frame_extraction_status) {
        setExtractionJob(st.frame_extraction_status);
      }
      if (st.ocr_status) {
        setOcrJob(st.ocr_status);
      }
      onUpdateProject(project.id, {
        youtubeIngestionStatus: st.youtube_ingestion_status,
        ...(st.phase3_status ? { backendStatus: st.phase3_status } : {}),
        ...(st.frame_extraction_status
          ? {
              frameExtractionStatus: st.frame_extraction_status.status,
              frameExtractionRunId: st.frame_extraction_status.extraction_run_id ?? null,
            }
          : {}),
        ...(st.ocr_status
          ? {
              ocrStatus: st.ocr_status.status,
              ocrRunId: st.ocr_status.ocr_run_id ?? null,
            }
          : {}),
      });
      setExpanded(true);
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Processing could not start (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to trigger unified YouTube processing."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const syncYouTubeStatusPayload = useCallback(
    (ytStatus: YouTubeProjectStatusResponse) => {
      setYtStatusDetails(ytStatus);
      const vidMeta = ytStatus.video_metadata;
      const ytPatch: Partial<ProjectDraft> = {
        youtubeIngestionStatus: ytStatus.youtube_ingestion_status,
        ...(ytStatus.backend_video_id
          ? { backendVideoId: ytStatus.backend_video_id }
          : {}),
        ...(ytStatus.phase3_status
          ? {
              status: mapDraftStatus(ytStatus.phase3_status),
              backendStatus: ytStatus.phase3_status,
              backendProgressPercent:
                ytStatus.phase3_progress_percent ?? project.backendProgressPercent,
              backendMessage:
                ytStatus.youtube_download_message ??
                ytStatus.phase3_message ??
                project.backendMessage,
            }
          : ytStatus.youtube_download_message
          ? {
              backendPhase: ytStatus.pipeline_stage_label,
              backendMessage: ytStatus.youtube_download_message,
              backendProgressPercent: Math.round(
                ytStatus.youtube_download_progress_percent ?? 0
              ),
            }
          : {}),
        ...(vidMeta ? { backendMetadata: vidMeta } : {}),
        ...(ytStatus.frame_extraction_status
          ? {
              frameExtractionStatus: ytStatus.frame_extraction_status.status,
              frameExtractionRunId:
                ytStatus.frame_extraction_status.extraction_run_id ?? null,
              frameCount:
                ytStatus.frame_extraction_status.summary
                  ?.selected_frame_count ??
                (ytStatus.frame_extraction_status.status ===
                "extraction_completed"
                  ? ytStatus.frame_extraction_status.selected_frame_count
                  : project.frameCount ?? null),
            }
          : {}),
        ...(ytStatus.ocr_status
          ? {
              ocrStatus: ytStatus.ocr_status.status,
              ocrRunId: ytStatus.ocr_status.ocr_run_id ?? null,
              ocrProcessedCount: ytStatus.ocr_status.processed_frames,
              ocrSuccessCount: ytStatus.ocr_status.successful_frames,
              ocrFailedCount: ytStatus.ocr_status.failed_frames,
              ocrReviewCount: ytStatus.ocr_status.review_required_frames,
            }
          : {}),
        ...(ytStatus.pdf_status
          ? {
              notesStatus: ytStatus.pdf_status.status,
              backendNotesPdfReady:
                ytStatus.pdf_ready ?? ytStatus.pdf_status.pdf_ready,
              latestPdfJobId:
                ytStatus.pdf_status.latest_pdf?.pdf_job_id ?? null,
              latestPdfMode:
                ytStatus.pdf_status.latest_pdf?.output_mode ??
                ytStatus.pdf_status.output_mode,
              pdfOutdated: ytStatus.pdf_status.is_outdated,
            }
          : {}),
      };
      onUpdateProject(project.id, ytPatch);
      if (ytStatus.frame_extraction_status) {
        setExtractionJob(ytStatus.frame_extraction_status);
      }
      if (ytStatus.ocr_status) {
        setOcrJob(ytStatus.ocr_status);
      }
      if (ytStatus.pdf_status) {
        setPdfJob(ytStatus.pdf_status);
      }
    },
    [
      onUpdateProject,
      project.backendMessage,
      project.backendProgressPercent,
      project.frameCount,
      project.id,
    ]
  );

  const handleCheckYouTubeStatus = async () => {
    setActionError(null);
    setLoadingAction("yt-status");
    try {
      await saveBackendProject(project).catch(() => {});
      const ytStatus = await getYouTubeProjectStatus(project.id);
      syncYouTubeStatusPayload(ytStatus);
      setExpanded(true);
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `YouTube status check failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to check YouTube project status from backend."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleStartYouTubeDownload = async () => {
    setActionError(null);
    setLoadingAction("yt-download");
    try {
      await saveBackendProject(project).catch(() => {});
      const dlStatus = await startYouTubeDownloadAndProcess(project.id, {
        auto_extract_frames: true,
        auto_run_ocr: true,
        auto_generate_pdf: true,
        quality: project.quality,
      });
      syncYouTubeStatusPayload(dlStatus);
      setExpanded(true);
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `YouTube download failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to start YouTube lecture download."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  useEffect(() => {
    if (
      project.sourceType !== "youtube" ||
      project.backendVideoId ||
      project.youtubeIngestionStatus !== "downloading_youtube"
    ) {
      return;
    }
    let cancelled = false;
    const poll = async () => {
      try {
        const ytStatus = await getYouTubeProjectStatus(project.id);
        if (cancelled) return;
        syncYouTubeStatusPayload(ytStatus);
        if (
          ytStatus.youtube_download_status === "failed" ||
          ytStatus.youtube_download_status === "interrupted"
        ) {
          setActionError(
            ytStatus.youtube_download_error ||
              ytStatus.youtube_download_message ||
              "YouTube video download failed."
          );
          return;
        }
        if (ytStatus.backend_video_id) {
          setExpanded(true);
          onExtractionUpdated?.();
        }
      } catch {
        // Retry on next tick
      }
    };
    void poll();
    const timer = setInterval(() => {
      void poll();
    }, 1200);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [
    onExtractionUpdated,
    project.backendVideoId,
    project.id,
    project.sourceType,
    project.youtubeIngestionStatus,
    syncYouTubeStatusPayload,
  ]);

  const handleStartYouTubeIngestion = async () => {
    setActionError(null);
    setLoadingAction("yt-ingest");
    try {
      await saveBackendProject(project).catch(() => {});
      const ingestRes = await startYouTubeIngestion(project.id);
      if (ingestRes.upload) {
        const up = ingestRes.upload;
        onUpdateProject(project.id, {
          status: mapDraftStatus(up.status),
          fileInfo: {
            name: up.original_filename,
            sizeBytes: up.file_size_bytes,
            mimeType: up.content_type,
            extension: getFileExtension(up.original_filename),
            lastModified: Date.now(),
            durationSeconds: up.metadata?.duration_seconds,
            width: up.metadata?.width,
            height: up.metadata?.height,
          },
          backendVideoId: up.video_id,
          backendStoredFilename: up.stored_filename,
          backendStatus: up.status,
          backendPhase:
            up.status === "preparation_completed"
              ? "Phase 3 (Preparation Completed)"
              : "Phase 3 (Metadata Extracted · Preparing)",
          backendProgressPercent: up.progress_percent,
          backendUploadedAt: up.uploaded_at,
          backendMessage: ingestRes.message,
          youtubeIngestionStatus: up.status,
          frameExtractionStatus:
            (up.frame_extraction_status as ProjectDraft["frameExtractionStatus"]) ??
            "not_started",
          frameExtractionRunId: up.frame_extraction_run_id ?? null,
          ...(up.metadata ? { backendMetadata: up.metadata } : {}),
        });
        setExpanded(true);
        await pollPhase3ToAutoPhase4(up.video_id);
      }
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Video ingestion unavailable (HTTP ${error.statusCode}): ${error.message}`
          : "Authorized video ingestion could not start. Please use Associate Local Video."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const isUploaded = Boolean(project.backendVideoId);
  const currentStatus = project.backendStatus ?? project.status;
  const isFailed = currentStatus === "failed";
  const isPrepared = currentStatus === "preparation_completed";
  const meta = isUploaded ? project.backendMetadata : undefined;
  const ytMeta = project.youtubeMetadata;

  const activeExtractionJob = isUploaded ? extractionJob : null;
  const activeOcrJob = isUploaded ? ocrJob : null;

  const effectiveExtractionStatus =
    activeExtractionJob?.status ?? project.frameExtractionStatus ?? "not_started";
  const effectiveFrameCount =
    activeExtractionJob?.summary?.selected_frame_count ??
    (activeExtractionJob?.status === "extraction_completed"
      ? activeExtractionJob.selected_frame_count
      : null) ??
    project.frameCount ??
    null;
  const isExtractionRunning = ACTIVE_EXTRACTION_STATUSES.has(
    effectiveExtractionStatus
  );
  const hasExtractedFrames =
    effectiveExtractionStatus === "extraction_completed" ||
    (typeof effectiveFrameCount === "number" && effectiveFrameCount > 0);

  const effectiveOcrStatus: OCRJobStatus =
    activeOcrJob?.status ?? project.ocrStatus ?? "awaiting_ocr";
  const effectiveOcrProcessedCount =
    activeOcrJob?.processed_frames ?? project.ocrProcessedCount ?? 0;
  const effectiveOcrSuccessCount =
    activeOcrJob?.successful_frames ?? project.ocrSuccessCount ?? 0;
  const effectiveOcrFailedCount =
    activeOcrJob?.failed_frames ?? project.ocrFailedCount ?? 0;
  const effectiveOcrReviewCount =
    activeOcrJob?.review_required_frames ?? project.ocrReviewCount ?? 0;
  const isOcrRunning = ACTIVE_OCR_STATUSES.has(effectiveOcrStatus);
  const hasOcrResults =
    effectiveOcrStatus === "ocr_completed" ||
    effectiveOcrStatus === "review_required" ||
    effectiveOcrProcessedCount > 0;
  const ocrBadge = getOcrBadgeDisplay(effectiveOcrStatus);

  const activePdfJob = isUploaded ? pdfJob : null;
  const isPdfRunning = Boolean(
    activePdfJob && ACTIVE_NOTES_STAGES.has(activePdfJob.status)
  );
  const isPdfReady = Boolean(
    isUploaded && (activePdfJob?.pdf_ready ?? project.backendNotesPdfReady)
  );
  const isPdfOutdated = Boolean(
    isUploaded && (activePdfJob?.is_outdated ?? project.pdfOutdated)
  );

  const syncExtractionStatus = useCallback(
    async (silent = false) => {
      if (!project.backendVideoId) return;
      if (silent && extractionPollInFlightRef.current) return;
      extractionPollInFlightRef.current = true;
      if (!silent) {
        setActionError(null);
        setLoadingAction("extract-status");
      }
      try {
        const st = await getFrameExtractionStatus(project.backendVideoId);
        setExtractionJob(st);

        const nextCount =
          st.summary?.selected_frame_count ??
          (st.status === "extraction_completed" ? st.selected_frame_count : null);

        if (
          st.status !== project.frameExtractionStatus ||
          st.extraction_run_id !== project.frameExtractionRunId ||
          (nextCount !== null && nextCount !== project.frameCount)
        ) {
          onUpdateProject(project.id, {
            frameExtractionStatus: st.status,
            frameExtractionRunId: st.extraction_run_id ?? null,
            frameExtractionMode: st.extraction_mode ?? project.frameExtractionMode,
            frameCount: nextCount ?? project.frameCount ?? null,
            frameExtractionUpdatedAt: st.updated_at ?? new Date().toISOString(),
          });
          if (st.status === "extraction_completed") {
            onExtractionUpdated?.();
          }
        }
      } catch (error) {
        if (!silent) {
          setActionError(
            error instanceof ApiError
              ? `Extraction status check failed (HTTP ${error.statusCode}): ${error.message}`
              : "Unable to check frame extraction status from backend."
          );
        }
      } finally {
        extractionPollInFlightRef.current = false;
        if (!silent) {
          setLoadingAction(null);
        }
      }
    },
    [
      project.backendVideoId,
      project.id,
      project.frameExtractionStatus,
      project.frameExtractionRunId,
      project.frameExtractionMode,
      project.frameCount,
      onUpdateProject,
      onExtractionUpdated,
    ]
  );

  // Sync Phase 4 extraction status on mount when backendVideoId is available
  useEffect(() => {
    const vid = project.backendVideoId;
    if (!vid) return;
    const controller = new AbortController();
    getFrameExtractionStatus(vid, controller.signal)
      .then((st) => {
        if (controller.signal.aborted) return;
        setExtractionJob(st);
        const nextCount =
          st.summary?.selected_frame_count ??
          (st.status === "extraction_completed" ? st.selected_frame_count : null);
        if (
          st.status !== project.frameExtractionStatus ||
          st.extraction_run_id !== project.frameExtractionRunId ||
          (nextCount !== null && nextCount !== project.frameCount)
        ) {
          onUpdateProject(project.id, {
            frameExtractionStatus: st.status,
            frameExtractionRunId: st.extraction_run_id ?? null,
            frameExtractionMode: st.extraction_mode ?? project.frameExtractionMode,
            frameCount: nextCount ?? project.frameCount ?? null,
            frameExtractionUpdatedAt: st.updated_at ?? new Date().toISOString(),
          });
          if (st.status === "extraction_completed") {
            onExtractionUpdated?.();
          }
        }
      })
      .catch(() => {
        // Ignore offline errors during initial sync
      });
    return () => controller.abort();
  }, [
    project.backendVideoId,
    project.backendStatus,
    project.id,
    project.frameExtractionStatus,
    project.frameExtractionRunId,
    project.frameExtractionMode,
    project.frameCount,
    onUpdateProject,
    onExtractionUpdated,
  ]);

  // Poll live extraction progress while active and hand off seamlessly to OCR once done
  useEffect(() => {
    if (!project.backendVideoId || !isExtractionRunning) return;
    const timer = setInterval(() => {
      void syncExtractionStatus(true);
    }, 2500);
    return () => clearInterval(timer);
  }, [project.backendVideoId, isExtractionRunning, syncExtractionStatus]);

  const syncOcrStatus = useCallback(
    async (silent = false) => {
      if (!project.backendVideoId) return;
      if (silent && ocrPollInFlightRef.current) return;
      ocrPollInFlightRef.current = true;
      if (!silent) {
        setActionError(null);
        setLoadingAction("ocr-status");
      }
      try {
        const st = await getOcrStatus(project.backendVideoId);
        setOcrJob(st);
        if (
          st.status !== project.ocrStatus ||
          st.ocr_run_id !== project.ocrRunId ||
          st.processed_frames !== (project.ocrProcessedCount ?? 0) ||
          st.successful_frames !== (project.ocrSuccessCount ?? 0) ||
          st.failed_frames !== (project.ocrFailedCount ?? 0) ||
          st.review_required_frames !== (project.ocrReviewCount ?? 0)
        ) {
          onUpdateProject(project.id, {
            ocrStatus: st.status,
            ocrRunId: st.ocr_run_id ?? null,
            ocrProcessedCount: st.processed_frames,
            ocrSuccessCount: st.successful_frames,
            ocrFailedCount: st.failed_frames,
            ocrReviewCount: st.review_required_frames,
          });
          if (
            st.status === "ocr_completed" ||
            st.status === "review_required"
          ) {
            onExtractionUpdated?.();
          }
        }
      } catch (error) {
        if (!silent) {
          setActionError(
            error instanceof ApiError
              ? `OCR status check failed (HTTP ${error.statusCode}): ${error.message}`
              : "Unable to check OCR status from backend."
          );
        }
      } finally {
        ocrPollInFlightRef.current = false;
        if (!silent) {
          setLoadingAction(null);
        }
      }
    },
    [
      project.backendVideoId,
      project.id,
      project.ocrStatus,
      project.ocrRunId,
      project.ocrProcessedCount,
      project.ocrSuccessCount,
      project.ocrFailedCount,
      project.ocrReviewCount,
      onUpdateProject,
      onExtractionUpdated,
    ]
  );

  // Sync Phase 5 OCR status on mount when backendVideoId is available
  useEffect(() => {
    const vid = project.backendVideoId;
    if (!vid || !hasExtractedFrames) return;
    const controller = new AbortController();
    getOcrStatus(vid, controller.signal)
      .then((st) => {
        if (controller.signal.aborted) return;
        setOcrJob(st);
        if (
          st.status !== project.ocrStatus ||
          st.ocr_run_id !== project.ocrRunId ||
          st.processed_frames !== (project.ocrProcessedCount ?? 0)
        ) {
          onUpdateProject(project.id, {
            ocrStatus: st.status,
            ocrRunId: st.ocr_run_id ?? null,
            ocrProcessedCount: st.processed_frames,
            ocrSuccessCount: st.successful_frames,
            ocrFailedCount: st.failed_frames,
            ocrReviewCount: st.review_required_frames,
          });
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, [
    project.backendVideoId,
    project.id,
    project.ocrStatus,
    project.ocrRunId,
    project.ocrProcessedCount,
    hasExtractedFrames,
    onUpdateProject,
  ]);

  const triggerDirectPdfFileDownload = useCallback(
    (videoId: string, pdfId: string, mode: OutputMode) => {
      if (typeof document === "undefined") return;
      void downloadPdfAuthenticated(videoId, pdfId, mode).catch((err) => {
        setActionError(
          err instanceof ApiError
            ? err.message
            : "Unable to download authenticated PDF."
        );
      });
    },
    []
  );

  // Poll live OCR progress while active and hand off to PDF status once complete
  useEffect(() => {
    if (!project.backendVideoId || !isOcrRunning) return;
    const timer = setInterval(() => {
      void syncOcrStatus(true);
    }, 2500);
    return () => clearInterval(timer);
  }, [project.backendVideoId, isOcrRunning, syncOcrStatus]);

  useEffect(() => {
    if (
      !project.backendVideoId ||
      effectiveExtractionStatus !== "extraction_completed" ||
      effectiveOcrStatus !== "awaiting_ocr"
    ) {
      return;
    }
    const timer = setTimeout(() => {
      void syncOcrStatus(true);
    }, 150);
    return () => clearTimeout(timer);
  }, [
    project.backendVideoId,
    effectiveExtractionStatus,
    effectiveOcrStatus,
    syncOcrStatus,
  ]);

  const syncPdfStatus = useCallback(
    async (silent = false) => {
      if (!project.backendVideoId) return;
      if (silent && pdfPollInFlightRef.current) return;
      pdfPollInFlightRef.current = true;
      if (!silent) {
        setActionError(null);
        setLoadingAction("pdf-status");
      }
      try {
        const st = await getPdfStatus(project.backendVideoId);
        setPdfJob(st);
        if (
          st.status !== project.notesStatus ||
          st.pdf_ready !== Boolean(project.backendNotesPdfReady) ||
          st.is_outdated !== Boolean(project.pdfOutdated) ||
          (st.latest_pdf?.pdf_job_id ?? null) !== (project.latestPdfJobId ?? null)
        ) {
          onUpdateProject(project.id, {
            notesStatus: st.status,
            backendNotesStatus: st.status,
            backendNotesNotice: st.current_activity,
            backendNotesPdfReady: st.pdf_ready,
            latestPdfJobId: st.latest_pdf?.pdf_job_id ?? null,
            latestPdfMode: st.latest_pdf?.output_mode ?? st.output_mode,
            pdfOutdated: st.is_outdated,
          });
          if (st.pdf_ready) {
            onExtractionUpdated?.();
          }
        }
      } catch (error) {
        if (!silent) {
          setActionError(
            error instanceof ApiError
              ? `PDF status check failed (HTTP ${error.statusCode}): ${error.message}`
              : "Unable to check Phase 6 PDF status from backend."
          );
        }
      } finally {
        pdfPollInFlightRef.current = false;
        if (!silent) {
          setLoadingAction(null);
        }
      }
    },
    [
      project.backendVideoId,
      project.id,
      project.notesStatus,
      project.backendNotesPdfReady,
      project.pdfOutdated,
      project.latestPdfJobId,
      onUpdateProject,
      onExtractionUpdated,
    ]
  );

  // Sync Phase 6 PDF status on mount when OCR results exist
  useEffect(() => {
    const vid = project.backendVideoId;
    if (!vid || !hasOcrResults) return;
    const controller = new AbortController();
    getPdfStatus(vid, controller.signal)
      .then((st) => {
        if (controller.signal.aborted) return;
        setPdfJob(st);
        if (
          st.pdf_ready !== Boolean(project.backendNotesPdfReady) ||
          st.is_outdated !== Boolean(project.pdfOutdated) ||
          (st.latest_pdf?.pdf_job_id ?? null) !== (project.latestPdfJobId ?? null)
        ) {
          onUpdateProject(project.id, {
            notesStatus: st.status,
            backendNotesPdfReady: st.pdf_ready,
            latestPdfJobId: st.latest_pdf?.pdf_job_id ?? null,
            latestPdfMode: st.latest_pdf?.output_mode ?? st.output_mode,
            pdfOutdated: st.is_outdated,
          });
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, [
    project.backendVideoId,
    project.id,
    project.backendNotesPdfReady,
    project.pdfOutdated,
    project.latestPdfJobId,
    hasOcrResults,
    onUpdateProject,
  ]);

  // Poll live PDF generation progress while active
  useEffect(() => {
    if (!project.backendVideoId || !isPdfRunning) return;
    const timer = setInterval(() => {
      void syncPdfStatus(true);
    }, 2500);
    return () => clearInterval(timer);
  }, [project.backendVideoId, isPdfRunning, syncPdfStatus]);

  useEffect(() => {
    if (
      !project.backendVideoId ||
      (effectiveOcrStatus !== "ocr_completed" && effectiveOcrStatus !== "review_required") ||
      isPdfReady ||
      isPdfRunning
    ) {
      return;
    }
    const timer = setTimeout(() => {
      void syncPdfStatus(true);
    }, 150);
    return () => clearTimeout(timer);
  }, [
    project.backendVideoId,
    effectiveOcrStatus,
    isPdfReady,
    isPdfRunning,
    syncPdfStatus,
  ]);

  // Complete queued direct download as soon as the requested mode finishes rendering
  useEffect(() => {
    const vid = project.backendVideoId;
    const targetMode = pendingDownloadModeRef.current;
    if (!vid || !targetMode || !activePdfJob) return;
    if (
      activePdfJob.pdf_ready &&
      !activePdfJob.is_outdated &&
      activePdfJob.latest_pdf?.output_mode === targetMode
    ) {
      pendingDownloadModeRef.current = null;
      setPdfStatusNotice(
        `Complete ${targetMode} PDF (${activePdfJob.latest_pdf.page_count} page(s)) ready — download started.`
      );
      triggerDirectPdfFileDownload(vid, activePdfJob.latest_pdf.pdf_job_id, targetMode);
    } else if (
      activePdfJob.status === "failed" ||
      activePdfJob.status === "cancelled" ||
      activePdfJob.status === "interrupted"
    ) {
      pendingDownloadModeRef.current = null;
    }
  }, [project.backendVideoId, activePdfJob, triggerDirectPdfFileDownload]);

  const handleDirectDownloadPdf = async () => {
    if (!project.backendVideoId) {
      setActionError("Upload and process a lecture video first to download its PDF.");
      return;
    }
    if (isExtractionRunning || isOcrRunning) {
      setPdfStatusNotice(
        "Automatic frame extraction / OCR is still running. Download will begin as soon as the complete PDF is ready."
      );
      return;
    }
    setActionError(null);
    setPdfStatusNotice(null);
    setLoadingAction("pdf-download");
    try {
      const st = await ensurePdfReady(project.backendVideoId, {
        output_mode: selectedPdfMode,
        project_id: project.id,
      });
      setPdfJob(st);
      onUpdateProject(project.id, {
        notesStatus: st.status,
        backendNotesPdfReady: st.pdf_ready,
        latestPdfJobId: st.latest_pdf?.pdf_job_id ?? null,
        latestPdfMode: st.latest_pdf?.output_mode ?? selectedPdfMode,
        pdfOutdated: st.is_outdated,
      });
      if (
        st.pdf_ready &&
        !st.is_outdated &&
        st.latest_pdf?.output_mode === selectedPdfMode
      ) {
        pendingDownloadModeRef.current = null;
        setPdfStatusNotice(
          `Downloading verified ${selectedPdfMode} PDF (${st.latest_pdf.page_count} page(s)).`
        );
        triggerDirectPdfFileDownload(
          project.backendVideoId,
          st.latest_pdf.pdf_job_id,
          selectedPdfMode
        );
      } else if (ACTIVE_NOTES_STAGES.has(st.status)) {
        pendingDownloadModeRef.current = selectedPdfMode;
        setPdfStatusNotice(
          `Generating up-to-date ${selectedPdfMode} PDF with complete board reconstruction — download will start automatically at 100%.`
        );
      }
      onExtractionUpdated?.();
    } catch (error) {
      pendingDownloadModeRef.current = null;
      setActionError(
        error instanceof ApiError
          ? `PDF download preparation error (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to prepare PDF for download."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleGeneratePdf = async (regenerate = false) => {
    if (!project.backendVideoId) {
      setActionError("Video content and OCR results are required before PDF generation.");
      return;
    }
    setActionError(null);
    setLoadingAction("pdf");
    try {
      const fn = regenerate ? regeneratePdfNotes : generatePdfNotes;
      const st = await fn(project.backendVideoId, {
        output_mode: selectedPdfMode,
        project_id: project.id,
        force_regenerate: regenerate,
      });
      setPdfJob(st);
      onUpdateProject(project.id, {
        notesStatus: st.status,
        backendNotesPdfReady: st.pdf_ready,
        latestPdfJobId: st.latest_pdf?.pdf_job_id ?? null,
        latestPdfMode: st.latest_pdf?.output_mode ?? selectedPdfMode,
        pdfOutdated: st.is_outdated,
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `PDF generation error (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to generate PDF notes."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleRetryPdf = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("pdf");
    try {
      const st = await retryPdfJob(project.backendVideoId);
      setPdfJob(st);
      onUpdateProject(project.id, { notesStatus: st.status });
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `PDF retry failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to retry PDF generation."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleCancelPdf = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("pdf");
    try {
      const st = await cancelPdfJob(project.backendVideoId);
      setPdfJob(st);
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Cancel failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to cancel PDF generation."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleStartOcr = async (forceReprocess = false, confirmOverwrite = false) => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("ocr");
    try {
      const res = await startOcrProcessing(project.backendVideoId, {
        scope: "all",
        force_reprocess: forceReprocess,
        preserve_manual_corrections: preserveManualCorrections,
        confirm_overwrite_corrections: confirmOverwrite || !preserveManualCorrections,
        project_id: project.id,
      });
      setOcrJob(res.job);
      setConfirmReprocessOcrOpen(false);
      onUpdateProject(project.id, {
        ocrStatus: res.status,
        ocrRunId: res.ocr_run_id,
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Failed to start OCR (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to start board detection and OCR processing."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleReprocessLowConfidenceOcr = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("ocr");
    try {
      const res = await reprocessLowConfidenceOcr(project.backendVideoId, {
        preserve_manual_corrections: true,
        project_id: project.id,
      });
      setOcrJob(res.job);
      onUpdateProject(project.id, {
        ocrStatus: res.status,
        ocrRunId: res.ocr_run_id,
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Low-confidence reprocess error (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to reprocess low-confidence frames."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleCancelOcr = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("ocr");
    try {
      const st = await cancelOcrProcessing(project.backendVideoId);
      setOcrJob(st);
      onUpdateProject(project.id, {
        ocrStatus: st.status,
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `OCR cancel failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to cancel OCR job."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleRetryFailedOcr = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("ocr");
    try {
      const res = await retryFailedOcr(project.backendVideoId, project.id);
      setOcrJob(res.job);
      onUpdateProject(project.id, {
        ocrStatus: res.status,
        ocrRunId: res.ocr_run_id,
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Retry failed frames error (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to retry failed OCR frames."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleDetachYouTubeVideo = async () => {
    setActionError(null);
    setLoadingAction("yt-status");
    try {
      const st = await detachYouTubeProjectVideo(project.id);
      setYtStatusDetails(st);
      setExtractionJob(null);
      setOcrJob(null);
      onUpdateProject(project.id, {
        fileInfo: null,
        status: project.youtubeMetadata ? "metadata_retrieved" : "configured-phase-1",
        backendVideoId: undefined,
        backendStoredFilename: undefined,
        backendStatus: project.youtubeMetadata ? "metadata_retrieved" : "configured-phase-1",
        backendPhase: "YouTube Metadata Retrieved (Ingestion Pending)",
        backendProgressPercent: undefined,
        backendUploadedAt: undefined,
        backendMessage:
          st.youtube_metadata?.message ??
          "Associated video removed cleanly. Associate an authorized local video or direct media URL.",
        backendMetadata: undefined,
        youtubeIngestionStatus: st.youtube_ingestion_status,
        frameExtractionStatus: null,
        frameExtractionRunId: null,
        frameExtractionMode: null,
        frameCount: null,
        frameExtractionUpdatedAt: null,
        ocrStatus: null,
        ocrRunId: null,
        ocrProcessedCount: null,
        ocrSuccessCount: null,
        ocrFailedCount: null,
        ocrReviewCount: null,
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Detach failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to detach associated video cleanly."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleStartExtraction = async (config: FrameExtractionConfig) => {
    if (!project.backendVideoId) return;
    setExtractDialogError(null);
    setLoadingAction("extract");
    try {
      const res = await startFrameExtraction(project.backendVideoId, config);
      setExtractionJob(res.job);
      onUpdateProject(project.id, {
        frameExtractionStatus: res.status,
        frameExtractionRunId: res.extraction_run_id,
        frameExtractionMode: config.mode,
        frameExtractionUpdatedAt: new Date().toISOString(),
      });
      setExtractDialogOpen(false);
      onExtractionUpdated?.();
    } catch (error) {
      setExtractDialogError(
        error instanceof ApiError
          ? `Failed to start extraction (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to start frame extraction on FastAPI backend."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleCancelExtraction = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("extract");
    try {
      const st = await cancelFrameExtraction(project.backendVideoId);
      setExtractionJob(st);
      onUpdateProject(project.id, {
        frameExtractionStatus: st.status,
        frameExtractionUpdatedAt: st.updated_at ?? new Date().toISOString(),
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Cancel failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to cancel extraction job."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  const handleRetryExtraction = async () => {
    if (!project.backendVideoId) return;
    setActionError(null);
    setLoadingAction("extract");
    try {
      const res = await retryFrameExtraction(project.backendVideoId);
      setExtractionJob(res.job);
      onUpdateProject(project.id, {
        frameExtractionStatus: res.status,
        frameExtractionRunId: res.extraction_run_id,
        frameExtractionUpdatedAt: new Date().toISOString(),
      });
      onExtractionUpdated?.();
    } catch (error) {
      setActionError(
        error instanceof ApiError
          ? `Retry failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to retry extraction job."
      );
    } finally {
      setLoadingAction(null);
    }
  };

  return (
    <article className="rounded-2xl border border-slate-800/90 bg-[#0b1122] p-5 shadow-md shadow-black/20 transition-colors hover:border-slate-700">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex items-start gap-3.5 min-w-0">
          {project.sourceType === "youtube" && ytMeta?.thumbnail_url ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={ytMeta.thumbnail_url}
              alt={`Thumbnail for ${ytMeta.title}`}
              className="h-16 w-28 shrink-0 rounded-xl border border-slate-700/80 object-cover bg-slate-900"
            />
          ) : (
            <div
              className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border ${
                project.sourceType === "file"
                  ? "border-violet-500/30 bg-violet-500/15 text-violet-300"
                  : "border-blue-500/30 bg-blue-500/15 text-blue-300"
              }`}
            >
              {project.sourceType === "file" ? (
                <FileVideo className="h-5 w-5" />
              ) : (
                <Link2 className="h-5 w-5" />
              )}
            </div>
          )}

          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="truncate text-base font-semibold text-white">
                {project.title}
              </h3>

              {project.sourceType === "youtube" && (() => {
                let label = "YouTube · Metadata Pending";
                let badgeClass = "border-amber-500/30 bg-amber-500/10 text-amber-200";
                if (ytMeta?.availability_status === "unavailable" && !isUploaded) {
                  label = "Source Unavailable";
                  badgeClass = "border-rose-500/35 bg-rose-500/15 text-rose-200";
                } else if (!isUploaded) {
                  label = ytMeta
                    ? "Metadata Available · Authorized Media Required"
                    : "YouTube · Metadata Pending";
                  badgeClass = "border-blue-500/35 bg-blue-500/15 text-blue-200";
                } else if (
                  isFailed ||
                  effectiveExtractionStatus === "failed" ||
                  effectiveExtractionStatus === "interrupted" ||
                  effectiveOcrStatus === "failed" ||
                  effectiveOcrStatus === "interrupted"
                ) {
                  label = "Processing Failed";
                  badgeClass = "border-rose-500/35 bg-rose-500/15 text-rose-200";
                } else if (effectiveOcrStatus === "ocr_completed") {
                  label = "OCR Completed";
                  badgeClass = "border-emerald-500/35 bg-emerald-500/15 text-emerald-200";
                } else if (effectiveOcrStatus === "review_required") {
                  label = "Review Required";
                  badgeClass = "border-amber-500/40 bg-amber-500/15 text-amber-200";
                } else if (isOcrRunning) {
                  label = "OCR Running";
                  badgeClass = "border-cyan-500/35 bg-cyan-500/15 text-cyan-100";
                } else if (isExtractionRunning) {
                  label = "Frame Extraction Running";
                  badgeClass = "border-violet-500/35 bg-violet-500/15 text-violet-100";
                } else if (!isPrepared) {
                  label = "Video Preparing";
                  badgeClass = "border-cyan-500/35 bg-cyan-500/10 text-cyan-200";
                } else if (hasExtractedFrames) {
                  label = "Metadata Available · Frames Ready for OCR";
                  badgeClass = "border-emerald-500/35 bg-emerald-500/15 text-emerald-200";
                }
                return (
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${badgeClass}`}
                  >
                    <CheckCircle2 className="h-3 w-3" />
                    <span>{label}</span>
                  </span>
                );
              })()}

              {(project.sourceType === "file" || isUploaded) && (
                isUploaded ? (
                  <span
                    className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                      isFailed
                        ? "border-rose-500/35 bg-rose-500/15 text-rose-200"
                        : "border-emerald-500/35 bg-emerald-500/15 text-emerald-200"
                    }`}
                  >
                    {isFailed ? (
                      <AlertCircle className="h-3 w-3" />
                    ) : (
                      <CheckCircle2 className="h-3 w-3" />
                    )}
                    <span>
                      {project.backendPhase ?? currentStatus}
                      {typeof project.backendProgressPercent === "number"
                        ? ` (${project.backendProgressPercent}%)`
                        : ""}
                    </span>
                  </span>
                ) : (
                  <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-0.5 text-[11px] font-medium text-amber-200">
                    Local Draft · Not Uploaded Yet
                  </span>
                )
              )}

              {isUploaded && isPrepared && (
                <FrameExtractionStatus
                  status={effectiveExtractionStatus}
                  frameCount={effectiveFrameCount}
                  progressPercent={extractionJob?.progress_percent}
                />
              )}

              {isUploaded && isPrepared && hasExtractedFrames && (
                <span
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${ocrBadge.className}`}
                >
                  {ocrBadge.label}
                  {hasOcrResults
                    ? ` (${effectiveOcrSuccessCount}/${effectiveOcrProcessedCount} ok${
                        effectiveOcrReviewCount > 0
                          ? ` · ${effectiveOcrReviewCount} review`
                          : ""
                      })`
                    : ""}
                </span>
              )}

              {isUploaded && hasOcrResults && (
                <span
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                    isPdfRunning
                      ? "border-blue-500/40 bg-blue-500/15 text-blue-100"
                      : isPdfOutdated
                      ? "border-amber-500/40 bg-amber-500/15 text-amber-200"
                      : isPdfReady
                      ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                      : activePdfJob?.status === "failed" || activePdfJob?.status === "interrupted"
                      ? "border-rose-500/40 bg-rose-500/15 text-rose-200"
                      : "border-slate-700 bg-slate-900 text-slate-300"
                  }`}
                >
                  {isPdfRunning
                    ? `Phase 6: Generating PDF (${Math.round(activePdfJob?.progress_percent ?? 0)}%)`
                    : isPdfOutdated
                    ? "Phase 6: PDF Outdated · Regenerate"
                    : isPdfReady
                    ? `Phase 6: PDF Ready (${
                        OUTPUT_MODE_OPTIONS.find(
                          (m) => m.id === (activePdfJob?.latest_pdf?.output_mode ?? project.latestPdfMode)
                        )?.title ?? "Hybrid"
                      })`
                    : activePdfJob?.status === "failed"
                    ? "Phase 6: PDF Failed"
                    : activePdfJob?.status === "interrupted"
                    ? "Phase 6: PDF Interrupted"
                    : "Phase 6: Ready for Notes & PDF"}
                </span>
              )}
            </div>

            {project.sourceType === "youtube" && ytMeta ? (
              <div className="mt-1 space-y-1">
                <p className="truncate text-xs font-medium text-slate-200">
                  {ytMeta.title}
                </p>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-400">
                  <span className="inline-flex items-center gap-1">
                    <Tv className="h-3.5 w-3.5 text-violet-400" />
                    <span>{ytMeta.channel_name}</span>
                  </span>
                  <span>
                    Duration:{" "}
                    {ytMeta.duration_seconds !== null
                      ? formatDuration(ytMeta.duration_seconds)
                      : "Unavailable (API key not set)"}
                  </span>
                  <span>
                    YouTube ID:{" "}
                    <code className="rounded bg-slate-900 px-1 py-0.5 font-mono text-[11px] text-blue-300">
                      {ytMeta.video_id}
                    </code>
                  </span>
                </div>
              </div>
            ) : (
              <p className="mt-1 truncate text-xs text-slate-400">
                {project.subject ? `${project.subject} · ` : ""}
                {project.sourceType === "file" && project.fileInfo
                  ? `${project.fileInfo.name} (${formatFileSize(
                      project.fileInfo.sizeBytes
                    )})`
                  : `YouTube ID: ${project.youtubeVideoId ?? "Valid URL"}`}
              </p>
            )}

            {project.backendVideoId && (
              <p className="mt-1.5 text-xs text-slate-300">
                Video ID:{" "}
                <code className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[11px] text-emerald-300">
                  {project.backendVideoId}
                </code>
              </p>
            )}

            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1 text-slate-300">
                Source:{" "}
                <strong className="text-white">
                  {project.sourceType === "file" ? "Video File" : "YouTube"}
                </strong>
              </span>
              <span className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1 text-slate-300">
                Mode: <strong className="text-white">{outputModeLabel}</strong>
              </span>
              <span className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1 text-slate-300">
                Quality: <strong className="text-white">{qualityLabel}</strong>
              </span>
              {meta && (
                <>
                  <span className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1 text-slate-300">
                    {meta.resolution} · {meta.frame_rate} fps
                  </span>
                  <span className="rounded-lg bg-slate-900 border border-slate-800 px-2.5 py-1 text-slate-300">
                    {formatDuration(meta.duration_seconds)} · {meta.video_codec}
                  </span>
                </>
              )}
              <span className="inline-flex items-center gap-1 text-slate-400">
                <Clock className="h-3.5 w-3.5" />
                <span>{formattedDate}</span>
              </span>
            </div>
          </div>
        </div>

        {/* Action Buttons */}
        <div className="flex flex-wrap items-center gap-2 self-end sm:self-start">
          {isUploaded && isPrepared && (
            <>
              {!isExtractionRunning && (
                <button
                  type="button"
                  onClick={() => {
                    setExtractDialogError(null);
                    setExtractDialogOpen(true);
                  }}
                  disabled={loadingAction !== null}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/50 bg-gradient-to-r from-violet-600/30 to-blue-600/30 px-3 py-1.5 text-xs font-semibold text-white hover:from-violet-600/45 hover:to-blue-600/45 disabled:opacity-50 transition-all"
                >
                  <Sparkles className="h-3.5 w-3.5 text-violet-300" />
                  <span>{hasExtractedFrames ? "Re-Extract Frames" : "Extract Frames"}</span>
                </button>
              )}

              {hasExtractedFrames && (
                <button
                  type="button"
                  onClick={() => setGalleryOpen(true)}
                  disabled={loadingAction !== null}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50 transition-colors"
                >
                  <Images className="h-3.5 w-3.5 text-emerald-300" />
                  <span>View Frames ({effectiveFrameCount ?? 0})</span>
                </button>
              )}

              {(effectiveExtractionStatus === "failed" ||
                effectiveExtractionStatus === "cancelled" ||
                effectiveExtractionStatus === "interrupted") && (
                <button
                  type="button"
                  onClick={() => void handleRetryExtraction()}
                  disabled={loadingAction !== null}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-100 hover:bg-amber-500/25 disabled:opacity-50 transition-colors"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  <span>Retry Failed Processing</span>
                </button>
              )}

              <button
                type="button"
                onClick={() => void syncExtractionStatus(false)}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:border-violet-500/40 hover:text-white disabled:opacity-50 transition-colors"
              >
                {loadingAction === "extract-status" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Activity className="h-3.5 w-3.5 text-violet-300" />
                )}
                <span>Extraction Status</span>
              </button>

              {hasExtractedFrames && (
                <>
                  {!isOcrRunning && (
                    <button
                      type="button"
                      onClick={() => {
                        if (hasOcrResults) {
                          setConfirmReprocessOcrOpen((v) => !v);
                        } else {
                          void handleStartOcr(false);
                        }
                      }}
                      disabled={loadingAction !== null}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/45 bg-cyan-500/15 px-3 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-50 transition-colors"
                    >
                      {loadingAction === "ocr" ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <ScanText className="h-3.5 w-3.5 text-cyan-300" />
                      )}
                      <span>
                        {hasOcrResults ? "Reprocess All OCR" : "Start OCR Processing"}
                      </span>
                    </button>
                  )}

                  {!isOcrRunning && hasOcrResults && effectiveOcrReviewCount > 0 && (
                    <button
                      type="button"
                      onClick={() => void handleReprocessLowConfidenceOcr()}
                      disabled={loadingAction !== null}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-100 hover:bg-amber-500/25 disabled:opacity-50 transition-colors"
                    >
                      <RotateCcw className="h-3.5 w-3.5 text-amber-300" />
                      <span>Reprocess Low-Confidence ({effectiveOcrReviewCount})</span>
                    </button>
                  )}

                  {hasOcrResults && (
                    <button
                      type="button"
                      onClick={() => {
                        setOcrInitialFilter("all");
                        setOcrGalleryOpen(true);
                      }}
                      disabled={loadingAction !== null}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-100 hover:bg-sky-500/25 disabled:opacity-50 transition-colors"
                    >
                      <ScanText className="h-3.5 w-3.5 text-sky-300" />
                      <span>
                        View OCR Results ({effectiveOcrProcessedCount})
                      </span>
                    </button>
                  )}

                  {hasOcrResults && !isOcrRunning && (
                    <>
                      <button
                        type="button"
                        onClick={() => {
                          setNotesModalTab("notes");
                          setNotesModalOpen(true);
                        }}
                        disabled={loadingAction !== null}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/45 bg-violet-500/15 px-3 py-1.5 text-xs font-semibold text-violet-100 hover:bg-violet-500/25 disabled:opacity-50 transition-colors"
                      >
                        <FileText className="h-3.5 w-3.5 text-violet-300" />
                        <span>Notes Editor &amp; Review</span>
                      </button>

                      <select
                        aria-label={`Select PDF mode for ${project.title}`}
                        value={selectedPdfMode}
                        onChange={(e) => setSelectedPdfMode(e.target.value as OutputMode)}
                        disabled={isPdfRunning || loadingAction !== null}
                        className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-100"
                      >
                        {OUTPUT_MODE_OPTIONS.map((opt) => (
                          <option key={opt.id} value={opt.id}>
                            {opt.title}
                          </option>
                        ))}
                      </select>

                      {!isPdfRunning ? (
                        <button
                          type="button"
                          onClick={() => void handleGeneratePdf(isPdfOutdated || isPdfReady)}
                          disabled={loadingAction !== null}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-blue-500/50 bg-gradient-to-r from-blue-600/30 to-violet-600/30 px-3 py-1.5 text-xs font-semibold text-white hover:from-blue-600/45 hover:to-violet-600/45 disabled:opacity-50 transition-all"
                        >
                          {loadingAction === "pdf" ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <FileCheck2 className="h-3.5 w-3.5 text-blue-300" />
                          )}
                          <span>
                            {isPdfOutdated
                              ? "Regenerate PDF"
                              : isPdfReady
                              ? "Regenerate PDF"
                              : "Generate PDF"}
                          </span>
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => void handleCancelPdf()}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-xs font-semibold text-rose-100 hover:bg-rose-500/25"
                        >
                          <span>Cancel PDF</span>
                        </button>
                      )}

                      {isPdfReady && project.backendVideoId && (
                        <button
                          type="button"
                          onClick={() => {
                            setNotesModalTab("pdf");
                            setNotesModalOpen(true);
                          }}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1.5 text-xs font-semibold text-indigo-100 hover:bg-indigo-500/25 transition-colors"
                        >
                          <Eye className="h-3.5 w-3.5 text-indigo-300" />
                          <span>Preview PDF</span>
                        </button>
                      )}

                      {project.backendVideoId && (
                        <button
                          type="button"
                          onClick={() => void handleDirectDownloadPdf()}
                          disabled={loadingAction !== null || isPdfRunning}
                          aria-label={`Download PDF for ${project.title}`}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/50 bg-emerald-500/20 px-3 py-1.5 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/30 disabled:opacity-60 transition-colors"
                        >
                          {loadingAction === "pdf-download" || isPdfRunning ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin text-emerald-300" />
                          ) : (
                            <Download className="h-3.5 w-3.5 text-emerald-300" />
                          )}
                          <span>
                            {isPdfRunning
                              ? `Preparing PDF (${Math.round(activePdfJob?.progress_percent ?? 0)}%)`
                              : "Download PDF"}
                          </span>
                        </button>
                      )}

                      {(activePdfJob?.status === "failed" || activePdfJob?.status === "interrupted") && (
                        <button
                          type="button"
                          onClick={() => void handleRetryPdf()}
                          disabled={loadingAction !== null}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-100 hover:bg-amber-500/25"
                        >
                          <RotateCcw className="h-3.5 w-3.5" />
                          <span>Retry Failed Generation</span>
                        </button>
                      )}

                      <button
                        type="button"
                        onClick={() => void syncPdfStatus(false)}
                        disabled={loadingAction !== null}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:border-blue-500/40 hover:text-white disabled:opacity-50 transition-colors"
                      >
                        {loadingAction === "pdf-status" ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Activity className="h-3.5 w-3.5 text-blue-300" />
                        )}
                        <span>PDF Status</span>
                      </button>
                    </>
                  )}

                  {(effectiveOcrFailedCount > 0 ||
                    effectiveOcrStatus === "failed" ||
                    effectiveOcrStatus === "interrupted" ||
                    effectiveOcrStatus === "cancelled") && (
                    <button
                      type="button"
                      onClick={() => void handleRetryFailedOcr()}
                      disabled={loadingAction !== null}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-100 hover:bg-amber-500/25 disabled:opacity-50 transition-colors"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>Retry Failed Frames</span>
                    </button>
                  )}

                  <button
                    type="button"
                    onClick={() => void syncOcrStatus(false)}
                    disabled={loadingAction !== null}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/40 hover:text-white disabled:opacity-50 transition-colors"
                  >
                    {loadingAction === "ocr-status" ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Activity className="h-3.5 w-3.5 text-cyan-300" />
                    )}
                    <span>Check OCR Status</span>
                  </button>
                </>
              )}
            </>
          )}

          {(project.sourceType === "file" || project.sourceType === "youtube") && isUploaded && (
            <>
              <button
                type="button"
                onClick={handleCheckStatus}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-blue-500/35 bg-blue-500/10 px-3 py-1.5 text-xs font-medium text-blue-200 hover:bg-blue-500/20 disabled:opacity-50 transition-colors"
              >
                {loadingAction === "status" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Activity className="h-3.5 w-3.5" />
                )}
                <span>Check Processing Status</span>
              </button>

              <button
                type="button"
                onClick={handleFetchMetadata}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-500/35 bg-indigo-500/10 px-3 py-1.5 text-xs font-medium text-indigo-200 hover:bg-indigo-500/20 disabled:opacity-50 transition-colors"
              >
                {loadingAction === "metadata" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Film className="h-3.5 w-3.5" />
                )}
                <span>Metadata</span>
              </button>

              <button
                type="button"
                onClick={handleCheckNotes}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/35 bg-violet-500/10 px-3 py-1.5 text-xs font-medium text-violet-200 hover:bg-violet-500/20 disabled:opacity-50 transition-colors"
              >
                {loadingAction === "notes" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <FileText className="h-3.5 w-3.5" />
                )}
                <span>Check Notes</span>
              </button>
            </>
          )}

          {project.sourceType === "youtube" &&
            isUploaded &&
            !isExtractionRunning &&
            !isOcrRunning && (
              <button
                type="button"
                onClick={() => void handleDetachYouTubeVideo()}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-50 transition-colors"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Detach Video</span>
              </button>
            )}

          {project.sourceType === "youtube" && !isUploaded && (
            <button
              type="button"
              onClick={() => void handleCheckYouTubeStatus()}
              disabled={loadingAction !== null}
              className="inline-flex items-center gap-1.5 rounded-lg border border-blue-500/35 bg-blue-500/10 px-3 py-1.5 text-xs font-medium text-blue-200 hover:bg-blue-500/20 disabled:opacity-50 transition-colors"
            >
              {loadingAction === "yt-status" ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Activity className="h-3.5 w-3.5" />
              )}
              <span>Check Processing Status</span>
            </button>
          )}

          {project.sourceType === "youtube" &&
            !isUploaded &&
            (youtubeCapabilities?.ytdlp_ingestion_supported ?? true) && (
              <button
                type="button"
                onClick={() => void handleStartYouTubeDownload()}
                disabled={
                  loadingAction !== null ||
                  project.youtubeIngestionStatus === "downloading_youtube"
                }
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/45 bg-gradient-to-r from-emerald-600/25 to-cyan-600/25 px-3 py-1.5 text-xs font-semibold text-emerald-100 hover:from-emerald-600/35 hover:to-cyan-600/35 disabled:opacity-50 transition-colors"
              >
                {loadingAction === "yt-download" ||
                project.youtubeIngestionStatus === "downloading_youtube" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Download className="h-3.5 w-3.5" />
                )}
                <span>
                  {ytStatusDetails?.youtube_download_status === "downloading"
                    ? `Downloading (${Math.round(
                        ytStatusDetails.youtube_download_progress_percent ?? 0
                      )}%)...`
                    : ytStatusDetails?.youtube_download_status === "preparing"
                    ? "Preparing Video..."
                    : "Download Video & Generate PDF"}
                </span>
              </button>
            )}

          {project.sourceType === "youtube" &&
            !isUploaded &&
            (youtubeCapabilities?.direct_stream_ingestion_supported ||
              youtubeCapabilities?.authorized_library_configured) && (
              <button
                type="button"
                onClick={() => void handleStartYouTubeIngestion()}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50 transition-colors"
              >
                {loadingAction === "yt-ingest" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5" />
                )}
                <span>Start Video Ingestion</span>
              </button>
            )}

          {project.sourceType === "youtube" &&
            isUploaded &&
            (!hasOcrResults ||
              isFailed ||
              effectiveExtractionStatus === "failed" ||
              effectiveOcrStatus === "failed" ||
              effectiveOcrStatus === "interrupted") &&
            !isExtractionRunning &&
            !isOcrRunning && (
              <button
                type="button"
                onClick={() => void handleUnifiedProcessYouTube()}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/25 disabled:opacity-50 transition-colors"
              >
                {loadingAction === "yt-ingest" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5" />
                )}
                <span>
                  {isFailed ||
                  effectiveExtractionStatus === "failed" ||
                  effectiveOcrStatus === "failed"
                    ? "Retry Failed Processing"
                    : "Start Processing"}
                </span>
              </button>
            )}

          {project.sourceType === "youtube" &&
            isUploaded &&
            !isExtractionRunning &&
            !isOcrRunning && (
              <button
                type="button"
                onClick={() => void handleDetachYouTubeVideo()}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-500/20 disabled:opacity-50 transition-colors"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Detach Video</span>
              </button>
            )}

          {project.sourceType === "youtube" && !isUploaded && (
            <button
              type="button"
              onClick={() => setDirectMediaOpen((v) => !v)}
              disabled={loadingAction !== null}
              className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/35 bg-cyan-500/10 px-3 py-1.5 text-xs font-medium text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-50 transition-colors"
            >
              <Link2 className="h-3.5 w-3.5" />
              <span>Authorized Media URL</span>
            </button>
          )}

          {(!isUploaded || isFailed) && (
            <>
              <input
                ref={inlineFileInputRef}
                type="file"
                accept={ACCEPTED_VIDEO_EXTENSIONS.join(",")}
                onChange={handleInlineFileUpload}
                className="sr-only"
              />
              <button
                type="button"
                onClick={() => inlineFileInputRef.current?.click()}
                disabled={loadingAction !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/40 bg-violet-600/20 px-3 py-1.5 text-xs font-medium text-violet-100 hover:bg-violet-600/30 disabled:opacity-50 transition-colors"
              >
                {loadingAction === "upload" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Upload className="h-3.5 w-3.5" />
                )}
                <span>
                  {inlineUploadProgress !== null
                    ? `Uploading ${inlineUploadProgress}%`
                    : project.sourceType === "youtube"
                    ? isFailed
                      ? "Retry Failed Processing (Local Video)"
                      : "Associate Authorized Video"
                    : isFailed
                    ? "Retry Video Upload"
                    : "Upload Video to Backend"}
                </span>
              </button>
            </>
          )}

          {project.sourceType === "youtube" && (
            <button
              type="button"
              onClick={handleRefreshYoutubeMetadata}
              disabled={loadingAction !== null}
              className="inline-flex items-center gap-1.5 rounded-lg border border-blue-500/35 bg-blue-500/10 px-3 py-1.5 text-xs font-medium text-blue-200 hover:bg-blue-500/20 disabled:opacity-50 transition-colors"
            >
              {loadingAction === "youtube" ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <RefreshCw className="h-3.5 w-3.5" />
              )}
              <span>{ytMeta ? "Refresh Metadata" : "Fetch Metadata"}</span>
            </button>
          )}

          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            aria-expanded={expanded}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700/80 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-violet-500/40 hover:text-white transition-colors"
          >
            <span>{expanded ? "Hide Details" : "Inspect Details"}</span>
            {expanded ? (
              <ChevronUp className="h-3.5 w-3.5" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" />
            )}
          </button>

          <button
            type="button"
            onClick={() => onDelete(project.id)}
            aria-label={`Delete project ${project.title}`}
            className="inline-flex items-center gap-1 rounded-lg border border-rose-500/25 bg-rose-500/10 px-2.5 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/20 transition-colors"
          >
            <Trash2 className="h-3.5 w-3.5" />
            <span>Delete</span>
          </button>
        </div>
      </div>

      {project.sourceType === "youtube" && !isUploaded && (
        <div className="mt-3 space-y-2 rounded-xl border border-blue-500/25 bg-blue-500/10 px-3.5 py-2.5 text-xs text-blue-100">
          {ytStatusDetails?.youtube_download_status &&
            ["queued", "downloading", "preparing"].includes(
              ytStatusDetails.youtube_download_status
            ) && (
              <div className="space-y-1 pb-1">
                <div className="flex items-center justify-between text-xs text-cyan-200">
                  <span>
                    {ytStatusDetails.youtube_download_message ??
                      "Downloading YouTube lecture..."}
                  </span>
                  <span className="font-mono">
                    {Math.round(
                      ytStatusDetails.youtube_download_progress_percent ?? 0
                    )}
                    %
                  </span>
                </div>
                <div className="h-2 w-full overflow-hidden rounded-full bg-slate-900">
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-cyan-500 to-violet-500 transition-all duration-300"
                    style={{
                      width: `${Math.min(
                        100,
                        Math.max(
                          3,
                          ytStatusDetails.youtube_download_progress_percent ?? 5
                        )
                      )}%`,
                    }}
                  />
                </div>
              </div>
            )}
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-start gap-2">
              <Info className="mt-0.5 h-4 w-4 shrink-0 text-blue-400" />
              <span>
                {youtubeCapabilities?.ytdlp_ingestion_supported
                  ? "Public YouTube lecture auto-download is enabled. Click Download Video & Generate PDF to fetch this lecture and convert all whiteboard frames into OCR notes PDF, or attach a local video / direct URL."
                  : ytStatusDetails?.limitation_reason ??
                    youtubeCapabilities?.limitation_reason ??
                    "Direct YouTube stream download is unavailable under YouTube API and platform policies. Click Associate Authorized Video or provide an authorized direct media URL while keeping this project's YouTube metadata."}
              </span>
            </div>
            <label className="inline-flex shrink-0 items-center gap-1.5 text-[11px] text-cyan-100 cursor-pointer">
              <input
                type="checkbox"
                checked={autoRunOcrOnAssociate}
                onChange={(e) => setAutoRunOcrOnAssociate(e.target.checked)}
                className="rounded border-slate-600 bg-slate-900"
              />
              <span>Auto-run OCR &amp; generate PDF</span>
            </label>
          </div>
          {directMediaOpen && (
            <div className="flex flex-col gap-2 border-t border-blue-500/20 pt-2 sm:flex-row">
              <input
                type="url"
                value={directMediaUrlDraft}
                onChange={(e) => setDirectMediaUrlDraft(e.target.value)}
                placeholder="https://example.org/authorized-lecture.mp4 (direct media file only)"
                className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white placeholder:text-slate-500"
              />
              <button
                type="button"
                disabled={loadingAction !== null}
                onClick={() => void handleIngestDirectMediaUrl()}
                className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-cyan-400/50 bg-cyan-500/20 px-3 py-1.5 text-xs font-semibold text-white hover:bg-cyan-500/30 disabled:opacity-50"
              >
                {loadingAction === "yt-ingest" ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Sparkles className="h-3.5 w-3.5" />
                )}
                <span>Ingest Direct Media &amp; Run Pipeline</span>
              </button>
            </div>
          )}
        </div>
      )}

      {isUploaded &&
        extractionJob &&
        extractionJob.status !== "not_started" &&
        extractionJob.status !== "extraction_completed" && (
          <FrameExtractionProgress
            job={extractionJob}
            isActionLoading={loadingAction === "extract"}
            onCancel={() => void handleCancelExtraction()}
            onRetry={() => void handleRetryExtraction()}
          />
        )}

      {isUploaded && ocrJob && ocrJob.status !== "awaiting_ocr" && (
        <div className="mt-3 rounded-xl border border-cyan-500/30 bg-cyan-500/5 p-3.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {isOcrRunning ? (
                <Loader2 className="h-4 w-4 animate-spin text-cyan-300" />
              ) : (
                <ScanText className="h-4 w-4 text-cyan-300" />
              )}
              <span className="font-semibold text-white">
                {ocrJob.current_activity}
              </span>
            </div>
            <div className="flex items-center gap-2">
              <span className="font-mono text-cyan-200">
                {ocrJob.progress_percent.toFixed(0)}% ({ocrJob.processed_frames}/
                {ocrJob.total_frames})
              </span>
              {ocrJob.can_cancel && (
                <button
                  type="button"
                  onClick={() => void handleCancelOcr()}
                  disabled={loadingAction === "ocr"}
                  className="rounded-lg border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25"
                >
                  Cancel OCR
                </button>
              )}
              {ocrJob.can_retry && (
                <button
                  type="button"
                  onClick={() => void handleRetryFailedOcr()}
                  disabled={loadingAction === "ocr"}
                  className="rounded-lg border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-500/25"
                >
                  Retry OCR
                </button>
              )}
            </div>
          </div>

          <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-gradient-to-r from-cyan-500 to-emerald-400 transition-all"
              style={{
                width: `${Math.max(0, Math.min(100, ocrJob.progress_percent))}%`,
              }}
            />
          </div>

          <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-300">
            <span>
              Successful:{" "}
              <strong className="text-emerald-200">
                {ocrJob.successful_frames}
              </strong>
            </span>
            <span>
              Low-Confidence:{" "}
              <strong className="text-amber-200">
                {ocrJob.low_confidence_frames}
              </strong>
            </span>
            <span>
              Failed:{" "}
              <strong className="text-rose-200">{ocrJob.failed_frames}</strong>
            </span>
            <span>
              Review Required:{" "}
              <strong className="text-amber-200">
                {ocrJob.review_required_frames}
              </strong>
            </span>
            <span>Elapsed: {ocrJob.elapsed_seconds.toFixed(1)}s</span>
          </div>

          {ocrJob.error_detail && (
            <p className="mt-1.5 text-[11px] text-rose-200">
              {ocrJob.error_detail}
            </p>
          )}
        </div>
      )}

      {isUploaded &&
        activePdfJob &&
        (isPdfRunning ||
          activePdfJob.status === "failed" ||
          activePdfJob.status === "interrupted" ||
          pdfStatusNotice !== null) && (
          <div className="mt-3 rounded-xl border border-blue-500/30 bg-blue-500/10 p-3.5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                {isPdfRunning ? (
                  <Loader2 className="h-4 w-4 animate-spin text-blue-300" />
                ) : (
                  <FileCheck2 className="h-4 w-4 text-emerald-300" />
                )}
                <span className="font-semibold text-white">
                  {pdfStatusNotice ?? activePdfJob.current_activity}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <span className="font-mono text-blue-200">
                  {activePdfJob.progress_percent.toFixed(0)}%
                </span>
                {activePdfJob.can_cancel && (
                  <button
                    type="button"
                    onClick={() => void handleCancelPdf()}
                    disabled={loadingAction === "pdf"}
                    className="rounded-lg border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-[11px] font-medium text-rose-200 hover:bg-rose-500/25"
                  >
                    Cancel PDF
                  </button>
                )}
              </div>
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
              <div
                className="h-full rounded-full bg-gradient-to-r from-blue-500 to-emerald-400 transition-all"
                style={{
                  width: `${Math.max(0, Math.min(100, activePdfJob.progress_percent))}%`,
                }}
              />
            </div>
          </div>
        )}

      {confirmReprocessOcrOpen && (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-cyan-500/35 bg-cyan-500/10 px-4 py-3 text-xs">
          <div className="space-y-1">
            <p className="font-semibold text-cyan-100">
              Confirm full OCR reprocessing across all extracted frames?
            </p>
            <label className="inline-flex items-center gap-2 text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={preserveManualCorrections}
                onChange={(e) => setPreserveManualCorrections(e.target.checked)}
                className="rounded border-slate-600 bg-slate-900"
              />
              <span>Preserve saved manual OCR text corrections</span>
            </label>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleStartOcr(true, !preserveManualCorrections)}
              disabled={loadingAction === "ocr"}
              className="rounded-lg border border-cyan-400/50 bg-cyan-500/25 px-3 py-1.5 text-xs font-semibold text-white hover:bg-cyan-500/35 disabled:opacity-50"
            >
              Confirm Reprocess All
            </button>
            <button
              type="button"
              onClick={() => setConfirmReprocessOcrOpen(false)}
              className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-300 hover:text-white"
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {actionError && (
        <div
          role="alert"
          className="mt-3 flex items-start gap-2 rounded-xl border border-rose-500/35 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>{actionError}</span>
        </div>
      )}

      {expanded && (
        <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/70 p-4 text-xs text-slate-300 space-y-3">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <span className="text-slate-500">Source Type:</span>{" "}
              <span className="font-medium text-slate-200">
                {project.sourceType === "file"
                  ? "Local Video File"
                  : "YouTube URL"}
              </span>
            </div>
            <div>
              <span className="text-slate-500">Processing Status:</span>{" "}
              <span
                className={`font-medium ${
                  isFailed
                    ? "text-rose-300"
                    : isUploaded || ytMeta
                    ? "text-emerald-300"
                    : "text-amber-300"
                }`}
              >
                {project.backendStatus ?? "Saved locally"}
              </span>
            </div>
            <div>
              <span className="text-slate-500">Intermediate Steps:</span>{" "}
              <span className="font-medium text-slate-200">
                {project.preserveIntermediateSteps ? "Preserved" : "Final only"}
              </span>
            </div>

            {meta && (
              <>
                <div>
                  <span className="text-slate-500">Duration:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {formatDuration(meta.duration_seconds)} ({meta.duration_seconds}s)
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Resolution:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {meta.resolution}
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Frame Rate:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {meta.frame_rate} fps ({meta.frame_rate_raw})
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Video Codec:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {meta.video_codec}
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Audio Codec:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {meta.audio_codec ?? "None (no audio)"}
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Container Format:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {meta.file_format}
                  </span>
                </div>
              </>
            )}

            {isUploaded &&
              (extractionJob?.summary ||
                effectiveFrameCount !== null ||
                effectiveExtractionStatus !== "not_started") && (
                <>
                  <div>
                    <span className="text-slate-500">Phase 4 Status:</span>{" "}
                    <span className="font-medium text-violet-200">
                      {effectiveExtractionStatus}
                    </span>
                  </div>
                  {extractionJob?.summary ? (
                    <>
                      <div>
                        <span className="text-slate-500">Total Analyzed:</span>{" "}
                        <span className="font-medium text-slate-200">
                          {extractionJob.summary.analyzed_frame_count}
                        </span>
                      </div>
                      <div>
                        <span className="text-slate-500">Selected Frames:</span>{" "}
                        <span className="font-medium text-emerald-300">
                          {extractionJob.summary.selected_frame_count}
                        </span>
                      </div>
                    </>
                  ) : effectiveFrameCount !== null ? (
                    <div>
                      <span className="text-slate-500">Selected Frames:</span>{" "}
                      <span className="font-medium text-emerald-300">
                        {effectiveFrameCount}
                      </span>
                    </div>
                  ) : null}
                </>
              )}

            {ytMeta && (
              <>
                <div>
                  <span className="text-slate-500">Channel:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {ytMeta.channel_name}
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Availability:</span>{" "}
                  <span className="font-medium text-emerald-300">
                    {ytMeta.availability_status}
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Metadata Source:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {ytMeta.metadata_source}
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Duration:</span>{" "}
                  <span className="font-medium text-slate-200">
                    {ytMeta.duration_seconds !== null
                      ? `${formatDuration(ytMeta.duration_seconds)} (${
                          ytMeta.duration_seconds
                        }s)`
                      : "Unavailable without YOUTUBE_API_KEY"}
                  </span>
                </div>
                <div>
                  <span className="text-slate-500">Video Ingestion:</span>{" "}
                  <span
                    className={`font-medium ${
                      isUploaded ? "text-emerald-300" : "text-amber-300"
                    }`}
                  >
                    {isUploaded
                      ? `Authorized local video (${project.youtubeIngestionStatus ?? effectiveExtractionStatus})`
                      : project.youtubeIngestionStatus ??
                        "Unavailable directly — associate an authorized local video"}
                  </span>
                </div>
              </>
            )}
          </div>

          {project.backendMessage && (
            <div className="flex items-start gap-2 rounded-lg border border-slate-800 bg-slate-900/70 px-3 py-2 text-slate-300">
              <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-blue-400" />
              <span>
                <strong className="text-slate-100">Status Info:</strong>{" "}
                {project.backendMessage}
              </span>
            </div>
          )}

          {project.backendNotesStatus && (
            <div className="rounded-lg border border-violet-500/25 bg-violet-500/10 px-3 py-2.5 space-y-1.5">
              <p className="font-semibold text-violet-200">
                Notes Endpoint Status: {project.backendNotesStatus}
              </p>
              {project.backendNotesBlocks &&
              project.backendNotesBlocks.length > 0 ? (
                <ul className="space-y-1.5 text-slate-200">
                  {project.backendNotesBlocks.map((block) => (
                    <li key={block.step_index}>
                      <span className="font-mono text-violet-300">
                        #{block.step_index} ({block.block_type})
                      </span>
                      : {block.content}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-slate-300">
                  {project.backendNotesNotice ??
                    "Frame extraction, OCR, and note generation are pending later phases."}
                </p>
              )}
            </div>
          )}

          {project.sourceType === "youtube" && project.youtubeUrl && (
            <div className="flex items-center justify-between gap-2 pt-1">
              <p className="truncate text-slate-400">
                Original URL:{" "}
                <span className="text-blue-300">{project.youtubeUrl}</span>
              </p>
              <a
                href={ytMeta?.canonical_url ?? project.youtubeUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-blue-500/40 hover:text-white"
              >
                <span>Open Video</span>
                <ExternalLink className="h-3 w-3" />
              </a>
            </div>
          )}
        </div>
      )}
      <FrameExtractionDialog
        open={extractDialogOpen}
        project={project}
        isSubmitting={loadingAction === "extract"}
        errorMessage={extractDialogError}
        onClose={() => setExtractDialogOpen(false)}
        onStart={(cfg) => void handleStartExtraction(cfg)}
      />

      {galleryOpen && (
        <FrameGallery
          open={galleryOpen}
          project={project}
          onClose={() => {
            setGalleryOpen(false);
            onExtractionUpdated?.();
          }}
          onReExtract={() => {
            setGalleryOpen(false);
            setExtractDialogError(null);
            setExtractDialogOpen(true);
          }}
        />
      )}

      {ocrGalleryOpen && (
        <OcrGallery
          key={`${project.id}:${ocrInitialFilter}`}
          open={ocrGalleryOpen}
          project={project}
          initialFilter={ocrInitialFilter}
          onClose={() => {
            setOcrGalleryOpen(false);
            onExtractionUpdated?.();
          }}
          onOcrUpdated={() => {
            void syncOcrStatus(true);
            void syncPdfStatus(true);
            onExtractionUpdated?.();
          }}
        />
      )}

      {notesModalOpen && (
        <ReconstructedNotesModal
          key={`${project.id}:${notesModalTab}`}
          open={notesModalOpen}
          project={project}
          initialTab={notesModalTab}
          onClose={() => {
            setNotesModalOpen(false);
            onExtractionUpdated?.();
          }}
          onReviewUncertain={() => {
            setNotesModalOpen(false);
            setOcrInitialFilter("review_required");
            setOcrGalleryOpen(true);
          }}
          onUpdated={() => {
            void syncPdfStatus(true);
            onExtractionUpdated?.();
          }}
        />
      )}
    </article>
  );
}
