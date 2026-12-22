"use client";

import { useEffect, useId, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Download,
  FileVideo,
  Images,
  Link2,
  Loader2,
  RotateCcw,
  ScanText,
  Sparkles,
  Tv,
} from "lucide-react";
import { FrameExtractionDialog } from "@/components/FrameExtractionDialog";
import { FrameExtractionProgress } from "@/components/FrameExtractionProgress";
import { FrameExtractionStatus } from "@/components/FrameExtractionStatus";
import { FrameGallery } from "@/components/FrameGallery";
import { OcrGallery } from "@/components/OcrGallery";
import { ProcessingOptions } from "@/components/ProcessingOptions";
import { VideoUpload } from "@/components/VideoUpload";
import { YouTubeUrlInput } from "@/components/YouTubeUrlInput";
import {
  ApiError,
  cancelFrameExtraction,
  downloadPdfAuthenticated,
  fetchYouTubeMetadata,
  getFrameExtractionStatus,
  getOcrStatus,
  getPdfStatus,
  getVideoMetadata,
  getVideoProcessingStatus,
  getYouTubeProjectStatus,
  retryFrameExtraction,
  saveBackendProject,
  startFrameExtraction,
  startOcrProcessing,
  startYouTubeDownloadAndProcess,
  uploadVideoToBackend,
  type BackendUploadResponse,
  type BackendVideoMetadata,
} from "@/lib/api";
import {
  formatDuration,
  formatFileSize,
  validateProjectTitle,
  validateYouTubeUrl,
} from "@/lib/validation";
import type {
  ExtractionJobStatusResponse,
  FrameExtractionConfig,
  OCRJobStatusResponse,
  OutputMode,
  PDFJobStatusResponse,
  ProcessingQuality,
  ProjectDraft,
  SelectedVideoFile,
  VideoSourceType,
  YouTubeMetadataSummary,
  YouTubeProjectStatusResponse,
} from "@/types/project";

interface NewProjectFormProps {
  sourceType: VideoSourceType;
  onChangeSourceType: (type: VideoSourceType) => void;
  selectedFile: SelectedVideoFile | null;
  rawFile: File | null;
  onSelectFile: (fileInfo: SelectedVideoFile, rawFile: File) => void;
  onClearFile: () => void;
  youtubeUrl: string;
  youtubeVideoId: string | null;
  youtubeMetadata: YouTubeMetadataSummary | null;
  onChangeYoutubeUrl: (url: string, videoId: string | null) => void;
  onChangeYoutubeMetadata: (metadata: YouTubeMetadataSummary | null) => void;
  outputMode: OutputMode;
  onChangeOutputMode: (mode: OutputMode) => void;
  quality: ProcessingQuality;
  onChangeQuality: (quality: ProcessingQuality) => void;
  preserveIntermediateSteps: boolean;
  onTogglePreserveSteps: (value: boolean) => void;
  flagLowConfidence: boolean;
  onToggleFlagLowConfidence: (value: boolean) => void;
  onCreateProject: (draft: ProjectDraft) => void;
  onUpdateProject: (id: string, patch: Partial<ProjectDraft>) => void;
  onViewProjects: () => void;
  onExtractionUpdated?: () => void;
  compactHeader?: boolean;
}

function mapStatusToDraftState(
  rawStatus: string
): ProjectDraft["status"] {
  if (
    rawStatus === "uploaded" ||
    rawStatus === "validating" ||
    rawStatus === "metadata_extracted" ||
    rawStatus === "metadata_retrieved" ||
    rawStatus === "preparation_completed" ||
    rawStatus === "failed"
  ) {
    return rawStatus;
  }
  return "uploaded";
}

function normalizeAutoTitle(raw: string, fallback: string): string {
  const cleaned = raw.replace(/\s+/g, " ").trim().slice(0, 80).trim();
  return cleaned.length >= 3 ? cleaned : fallback;
}

function deriveTitleFromFilename(fileName: string): string {
  const baseName = fileName.replace(/\.[^/.]+$/, "");
  return normalizeAutoTitle(
    baseName,
    normalizeAutoTitle(fileName, "Lecture Video")
  );
}

export function NewProjectForm({
  sourceType,
  onChangeSourceType,
  selectedFile,
  rawFile,
  onSelectFile,
  onClearFile,
  youtubeUrl,
  youtubeVideoId,
  youtubeMetadata,
  onChangeYoutubeUrl,
  onChangeYoutubeMetadata,
  outputMode,
  onChangeOutputMode,
  quality,
  onChangeQuality,
  preserveIntermediateSteps,
  onTogglePreserveSteps,
  flagLowConfidence,
  onToggleFlagLowConfidence,
  onCreateProject,
  onUpdateProject,
  onViewProjects,
  onExtractionUpdated,
  compactHeader = false,
}: NewProjectFormProps) {
  const titleId = useId();
  const subjectId = useId();
  const pollAbortRef = useRef<AbortController | null>(null);

  const [customTitle, setCustomTitle] = useState<string | null>(null);
  const [subject, setSubject] = useState("");
  const [formErrors, setFormErrors] = useState<string[]>([]);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [uploadResult, setUploadResult] =
    useState<BackendUploadResponse | null>(null);
  const [liveStatus, setLiveStatus] = useState<{
    status: string;
    phase: string;
    progressPercent: number;
    message: string;
    metadata: BackendVideoMetadata | null;
  } | null>(null);
  const [savedUploadedDraft, setSavedUploadedDraft] =
    useState<ProjectDraft | null>(null);
  const [liveExtractionJob, setLiveExtractionJob] =
    useState<ExtractionJobStatusResponse | null>(null);
  const [isExtractionActionLoading, setIsExtractionActionLoading] =
    useState(false);
  const [galleryOpen, setGalleryOpen] = useState(false);
  const [ocrGalleryOpen, setOcrGalleryOpen] = useState(false);
  const [liveOcrJob, setLiveOcrJob] = useState<OCRJobStatusResponse | null>(null);
  const [livePdfJob, setLivePdfJob] = useState<PDFJobStatusResponse | null>(null);
  const [isOcrActionLoading, setIsOcrActionLoading] = useState(false);
  const [extractDialogOpen, setExtractDialogOpen] = useState(false);
  const [extractDialogError, setExtractDialogError] = useState<string | null>(
    null
  );
  const [savedYoutubeProject, setSavedYoutubeProject] =
    useState<ProjectDraft | null>(null);
  const [liveYtStatus, setLiveYtStatus] =
    useState<YouTubeProjectStatusResponse | null>(null);
  const [youtubeActionError, setYoutubeActionError] = useState<string | null>(null);
  const [isYouTubeRetrying, setIsYouTubeRetrying] = useState(false);

  useEffect(() => {
    return () => {
      pollAbortRef.current?.abort();
    };
  }, []);

  const suggestedTitle =
    sourceType === "youtube"
      ? youtubeMetadata?.title
        ? normalizeAutoTitle(
            youtubeMetadata.title,
            `YouTube Lecture (${youtubeMetadata.video_id})`
          )
        : ""
      : selectedFile
      ? deriveTitleFromFilename(selectedFile.name)
      : "";
  const displayedTitle = customTitle !== null ? customTitle : suggestedTitle;

  const handleReset = () => {
    pollAbortRef.current?.abort();
    setCustomTitle(null);
    setSubject("");
    setFormErrors([]);
    setUploadProgress(null);
    setUploadResult(null);
    setLiveStatus(null);
    setSavedUploadedDraft(null);
    setLiveExtractionJob(null);
    setLiveOcrJob(null);
    setLivePdfJob(null);
    setSavedYoutubeProject(null);
    setLiveYtStatus(null);
    setYoutubeActionError(null);
    setIsYouTubeRetrying(false);
    onClearFile();
    onChangeYoutubeUrl("", null);
    onChangeYoutubeMetadata(null);
  };

  const pollAutoOcrAndPdf = async (
    draftId: string,
    videoId: string,
    signal: AbortSignal
  ) => {
    let readyForPdfPoll = false;
    for (let attempt = 0; attempt < 600; attempt += 1) {
      if (signal.aborted) return;
      try {
        const [ocrSt, pdfSt] = await Promise.all([
          getOcrStatus(videoId, signal),
          getPdfStatus(videoId, signal).catch(() => null),
        ]);
        if (signal.aborted) return;
        setLiveOcrJob(ocrSt);
        const ocrPatch: Partial<ProjectDraft> = {
          ocrStatus: ocrSt.status,
          ocrRunId: ocrSt.ocr_run_id ?? null,
          ocrProcessedCount: ocrSt.processed_frames,
          ocrSuccessCount: ocrSt.successful_frames,
          ocrFailedCount: ocrSt.failed_frames,
          ocrReviewCount: ocrSt.review_required_frames,
        };
        onUpdateProject(draftId, ocrPatch);
        setSavedUploadedDraft((prev) =>
          prev && prev.id === draftId ? { ...prev, ...ocrPatch } : prev
        );

        if (pdfSt) {
          setLivePdfJob(pdfSt);
          const pdfPatch: Partial<ProjectDraft> = {
            notesStatus: pdfSt.status,
            backendNotesStatus: pdfSt.status,
            backendNotesNotice: pdfSt.current_activity,
            backendNotesPdfReady: pdfSt.pdf_ready,
            latestPdfJobId: pdfSt.latest_pdf?.pdf_job_id ?? null,
            latestPdfMode: pdfSt.latest_pdf?.output_mode ?? pdfSt.output_mode,
            pdfOutdated: pdfSt.is_outdated,
          };
          onUpdateProject(draftId, pdfPatch);
          setSavedUploadedDraft((prev) =>
            prev && prev.id === draftId ? { ...prev, ...pdfPatch } : prev
          );
          if (pdfSt.pdf_ready && !pdfSt.is_outdated) {
            onExtractionUpdated?.();
            return;
          }
          // Vision AI fast-path started PDF generation directly without OCR
          if (
            ocrSt.status === "awaiting_ocr" &&
            pdfSt.status !== "waiting"
          ) {
            readyForPdfPoll = true;
            break;
          }
        }

        if (ocrSt.status === "ocr_completed" || ocrSt.status === "review_required") {
          readyForPdfPoll = true;
          onExtractionUpdated?.();
          break;
        }
        if (ocrSt.status === "failed" || ocrSt.status === "cancelled" || ocrSt.status === "interrupted") {
          break;
        }
      } catch {
        if (signal.aborted) return;
      }
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }

    if (!readyForPdfPoll || signal.aborted) return;

    for (let attempt = 0; attempt < 600; attempt += 1) {
      if (signal.aborted) return;
      try {
        const pdfSt = await getPdfStatus(videoId, signal);
        if (signal.aborted) return;
        setLivePdfJob(pdfSt);
        const pdfPatch: Partial<ProjectDraft> = {
          notesStatus: pdfSt.status,
          backendNotesStatus: pdfSt.status,
          backendNotesNotice: pdfSt.current_activity,
          backendNotesPdfReady: pdfSt.pdf_ready,
          latestPdfJobId: pdfSt.latest_pdf?.pdf_job_id ?? null,
          latestPdfMode: pdfSt.latest_pdf?.output_mode ?? pdfSt.output_mode,
          pdfOutdated: pdfSt.is_outdated,
        };
        onUpdateProject(draftId, pdfPatch);
        setSavedUploadedDraft((prev) =>
          prev && prev.id === draftId ? { ...prev, ...pdfPatch } : prev
        );
        if (pdfSt.pdf_ready && !pdfSt.is_outdated) {
          onExtractionUpdated?.();
          break;
        }
        if (pdfSt.status === "failed" || pdfSt.status === "cancelled" || pdfSt.status === "interrupted") {
          break;
        }
      } catch {
        if (signal.aborted) return;
      }
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
  };

  const pollPhase4Extraction = async (
    draftId: string,
    videoId: string,
    signal: AbortSignal
  ) => {
    let extractedOk = false;
    for (let attempt = 0; attempt < 600; attempt += 1) {
      if (signal.aborted) return;
      try {
        const job = await getFrameExtractionStatus(videoId, signal);
        if (signal.aborted) return;
        setLiveExtractionJob(job);

        const nextCount =
          job.summary?.selected_frame_count ??
          (job.status === "extraction_completed"
            ? job.selected_frame_count
            : null);

        const patch: Partial<ProjectDraft> = {
          frameExtractionStatus: job.status,
          frameExtractionRunId: job.extraction_run_id ?? null,
          frameExtractionMode: job.extraction_mode ?? null,
          ...(nextCount !== null ? { frameCount: nextCount } : {}),
          frameExtractionUpdatedAt: job.updated_at ?? new Date().toISOString(),
        };
        onUpdateProject(draftId, patch);
        setSavedUploadedDraft((prev) =>
          prev && prev.id === draftId ? { ...prev, ...patch } : prev
        );

        if (job.status === "extraction_completed") {
          extractedOk = true;
          onExtractionUpdated?.();
          break;
        }
        if (
          job.status === "failed" ||
          job.status === "cancelled" ||
          job.status === "interrupted"
        ) {
          onExtractionUpdated?.();
          break;
        }
      } catch {
        if (signal.aborted) return;
      }
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
    if (extractedOk && !signal.aborted) {
      await pollAutoOcrAndPdf(draftId, videoId, signal);
    }
  };

  const pollPreparationStatus = async (draftId: string, videoId: string) => {
    pollAbortRef.current?.abort();
    const controller = new AbortController();
    pollAbortRef.current = controller;

    let phase3Completed = false;
    for (let attempt = 0; attempt < 30; attempt += 1) {
      if (controller.signal.aborted) return;
      await new Promise((resolve) => setTimeout(resolve, 550));
      if (controller.signal.aborted) return;
      try {
        const statusRes = await getVideoProcessingStatus(videoId);
        if (controller.signal.aborted) return;
        let latestMeta = statusRes.metadata ?? null;
        if (!latestMeta) {
          try {
            latestMeta = await getVideoMetadata(videoId);
          } catch {
            // Keep null if unavailable
          }
        }

        setLiveStatus({
          status: statusRes.status,
          phase: statusRes.phase,
          progressPercent: statusRes.progress_percent,
          message: statusRes.message,
          metadata: latestMeta,
        });

        const patch: Partial<ProjectDraft> = {
          status: mapStatusToDraftState(statusRes.status),
          backendStatus: statusRes.status,
          backendPhase: statusRes.phase,
          backendProgressPercent: statusRes.progress_percent,
          backendMessage: statusRes.message,
          ...(latestMeta ? { backendMetadata: latestMeta } : {}),
        };
        onUpdateProject(draftId, patch);
        setSavedUploadedDraft((prev) =>
          prev && prev.id === draftId ? { ...prev, ...patch } : prev
        );

        if (statusRes.status === "preparation_completed") {
          phase3Completed = true;
          break;
        }
        if (statusRes.status === "failed") {
          break;
        }
      } catch {
        break;
      }
    }

    if (phase3Completed && !controller.signal.aborted) {
      await pollPhase4Extraction(draftId, videoId, controller.signal);
    }
  };

  const applyYouTubeStatusUpdate = (
    projectId: string,
    ytSt: YouTubeProjectStatusResponse
  ) => {
    setLiveYtStatus(ytSt);
    if (ytSt.frame_extraction_status) {
      setLiveExtractionJob(ytSt.frame_extraction_status);
    }
    if (ytSt.ocr_status) {
      setLiveOcrJob(ytSt.ocr_status);
    }
    if (ytSt.pdf_status) {
      setLivePdfJob(ytSt.pdf_status);
    }

    const activeDl =
      ytSt.youtube_download_status &&
      ["queued", "downloading", "preparing"].includes(
        ytSt.youtube_download_status
      );
    const patch: Partial<ProjectDraft> = {
      youtubeIngestionStatus: ytSt.youtube_ingestion_status,
      ...(ytSt.youtube_metadata ? { youtubeMetadata: ytSt.youtube_metadata } : {}),
      ...(ytSt.backend_video_id ? { backendVideoId: ytSt.backend_video_id } : {}),
      ...(ytSt.phase3_status
        ? {
            status: mapStatusToDraftState(ytSt.phase3_status),
            backendStatus: ytSt.phase3_status,
          }
        : {}),
      backendPhase: ytSt.pipeline_stage_label ?? "Downloading YouTube Video",
      backendProgressPercent: activeDl
        ? Math.round(ytSt.youtube_download_progress_percent ?? 0)
        : (ytSt.phase3_progress_percent ?? undefined),
      backendMessage:
        ytSt.youtube_download_message ?? ytSt.phase3_message ?? undefined,
      ...(ytSt.video_metadata ? { backendMetadata: ytSt.video_metadata } : {}),
      ...(ytSt.frame_extraction_status
        ? {
            frameExtractionStatus: ytSt.frame_extraction_status.status,
            frameExtractionRunId:
              ytSt.frame_extraction_status.extraction_run_id ?? null,
            frameCount:
              ytSt.frame_extraction_status.summary?.selected_frame_count ??
              (ytSt.frame_extraction_status.status === "extraction_completed"
                ? ytSt.frame_extraction_status.selected_frame_count
                : undefined),
          }
        : {}),
      ...(ytSt.ocr_status
        ? {
            ocrStatus: ytSt.ocr_status.status,
            ocrRunId: ytSt.ocr_status.ocr_run_id ?? null,
            ocrProcessedCount: ytSt.ocr_status.processed_frames,
            ocrSuccessCount: ytSt.ocr_status.successful_frames,
            ocrFailedCount: ytSt.ocr_status.failed_frames,
            ocrReviewCount: ytSt.ocr_status.review_required_frames,
          }
        : {}),
      ...(ytSt.pdf_status
        ? {
            notesStatus: ytSt.pdf_status.status,
            backendNotesStatus: ytSt.pdf_status.status,
            backendNotesNotice: ytSt.pdf_status.current_activity,
            backendNotesPdfReady: ytSt.pdf_ready ?? ytSt.pdf_status.pdf_ready,
            latestPdfJobId: ytSt.pdf_status.latest_pdf?.pdf_job_id ?? null,
            latestPdfMode:
              ytSt.pdf_status.latest_pdf?.output_mode ??
              ytSt.pdf_status.output_mode,
            pdfOutdated: ytSt.pdf_status.is_outdated,
          }
        : {}),
    };
    onUpdateProject(projectId, patch);
    setSavedYoutubeProject((prev) =>
      prev && prev.id === projectId ? { ...prev, ...patch } : prev
    );
  };

  const pollYouTubePipeline = async (
    projectId: string,
    signal: AbortSignal
  ) => {
    for (let attempt = 0; attempt < 900; attempt += 1) {
      if (signal.aborted) return;
      try {
        const ytSt = await getYouTubeProjectStatus(projectId);
        if (signal.aborted) return;
        applyYouTubeStatusUpdate(projectId, ytSt);

        if (
          ytSt.youtube_download_status === "failed" ||
          ytSt.youtube_download_status === "interrupted"
        ) {
          setYoutubeActionError(
            ytSt.youtube_download_error ||
              ytSt.youtube_download_message ||
              "YouTube download failed."
          );
          break;
        }
        if (ytSt.phase3_status === "failed") {
          setYoutubeActionError(
            ytSt.phase3_message || "Video preparation failed."
          );
          break;
        }

        const extStatus = ytSt.frame_extraction_status?.status;
        if (
          extStatus === "failed" ||
          extStatus === "cancelled" ||
          extStatus === "interrupted"
        ) {
          setYoutubeActionError(
            ytSt.frame_extraction_status?.error_detail ||
              "Frame extraction stopped before completion."
          );
          break;
        }

        const ocrStatus = ytSt.ocr_status?.status;
        if (
          ocrStatus === "failed" ||
          ocrStatus === "cancelled" ||
          ocrStatus === "interrupted"
        ) {
          setYoutubeActionError(
            ytSt.ocr_status?.error_detail || "OCR stopped before completion."
          );
          break;
        }

        const pdfStatus = ytSt.pdf_status?.status;
        if (
          ytSt.pdf_ready &&
          ytSt.pdf_status?.latest_pdf &&
          !ytSt.pdf_status.is_outdated
        ) {
          onExtractionUpdated?.();
          break;
        }
        if (
          pdfStatus === "failed" ||
          pdfStatus === "cancelled" ||
          pdfStatus === "interrupted"
        ) {
          setYoutubeActionError(
            ytSt.pdf_status?.error_detail || "PDF generation failed."
          );
          break;
        }
      } catch {
        if (signal.aborted) return;
      }
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
  };

  const triggerYouTubeDownloadPipeline = async (targetDraft: ProjectDraft) => {
    setYoutubeActionError(null);
    const dlRes = await startYouTubeDownloadAndProcess(targetDraft.id, {
      auto_extract_frames: true,
      auto_run_ocr: true,
      auto_generate_pdf: true,
      quality,
    });
    applyYouTubeStatusUpdate(targetDraft.id, dlRes);
    pollAbortRef.current?.abort();
    const controller = new AbortController();
    pollAbortRef.current = controller;
    void pollYouTubePipeline(targetDraft.id, controller.signal);
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setUploadResult(null);
    setLiveStatus(null);
    setSavedYoutubeProject(null);

    const errors: string[] = [];
    const manualTitle = customTitle?.trim() ?? "";

    if (manualTitle) {
      const titleCheck = validateProjectTitle(manualTitle);
      if (!titleCheck.valid && titleCheck.error) {
        errors.push(titleCheck.error);
      }
    }

    if (sourceType === "file") {
      if (!selectedFile || !rawFile) {
        errors.push("Please select or drag-and-drop a valid lecture video file.");
      }
    } else {
      const ytCheck = validateYouTubeUrl(youtubeUrl);
      if (!ytCheck.valid && ytCheck.error) {
        errors.push(ytCheck.error);
      }
    }

    if (errors.length > 0) {
      setFormErrors(errors);
      return;
    }

    setFormErrors([]);
    setIsSubmitting(true);
    setUploadProgress(sourceType === "file" ? 0 : null);

    try {
      if (sourceType === "file" && selectedFile && rawFile) {
        const resolvedTitle =
          manualTitle || deriveTitleFromFilename(selectedFile.name);
        const response = await uploadVideoToBackend(
          rawFile,
          outputMode,
          quality,
          (pct) => setUploadProgress(pct),
          {
            preserveIntermediateSteps,
            autoExtractFrames: true,
            autoRunOcr: true,
            autoGeneratePdf: true,
          }
        );

        const draftId =
          typeof crypto !== "undefined" &&
          typeof crypto.randomUUID === "function"
            ? crypto.randomUUID()
            : `draft-${Date.now()}`;

        const mappedStatus = mapStatusToDraftState(response.status);

        const newDraft: ProjectDraft = {
          id: draftId,
          title: resolvedTitle,
          subject: subject.trim(),
          sourceType: "file",
          fileInfo: selectedFile,
          youtubeUrl: "",
          youtubeVideoId: null,
          outputMode,
          quality,
          preserveIntermediateSteps,
          flagLowConfidence,
          createdAt: new Date().toISOString(),
          status: mappedStatus,
          backendVideoId: response.video_id,
          backendStoredFilename: response.stored_filename,
          backendStatus: response.status,
          backendPhase:
            mappedStatus === "preparation_completed"
              ? "Phase 3 (Preparation Completed)"
              : "Phase 3 (Metadata Extracted · Preparing)",
          backendProgressPercent: response.progress_percent,
          backendUploadedAt: response.uploaded_at,
          backendMessage: response.message,
          backendMetadata: response.metadata ?? undefined,
          frameExtractionStatus:
            (response.frame_extraction_status as ProjectDraft["frameExtractionStatus"]) ??
            "not_started",
          frameExtractionRunId: response.frame_extraction_run_id ?? null,
        };

        onCreateProject(newDraft);
        setSavedUploadedDraft(newDraft);
        setLiveExtractionJob(null);
        setLiveOcrJob(null);
        setLivePdfJob(null);
        setUploadResult(response);
        setLiveStatus({
          status: response.status,
          phase: newDraft.backendPhase ?? "Phase 3",
          progressPercent: response.progress_percent,
          message: response.message,
          metadata: response.metadata,
        });
        setCustomTitle(null);
        setSubject("");
        onClearFile();

        if (response.status === "preparation_completed") {
          pollAbortRef.current?.abort();
          const controller = new AbortController();
          pollAbortRef.current = controller;
          void pollPhase4Extraction(
            draftId,
            response.video_id,
            controller.signal
          );
        } else if (response.status !== "failed") {
          void pollPreparationStatus(draftId, response.video_id);
        }
      } else {
        const meta =
          youtubeMetadata && youtubeMetadata.video_id === youtubeVideoId
            ? youtubeMetadata
            : await fetchYouTubeMetadata(youtubeUrl.trim());

        onChangeYoutubeMetadata(meta);
        const resolvedTitle =
          manualTitle ||
          normalizeAutoTitle(
            meta.title,
            `YouTube Lecture (${meta.video_id})`
          );

        const newDraft: ProjectDraft = {
          id:
            typeof crypto !== "undefined" &&
            typeof crypto.randomUUID === "function"
              ? crypto.randomUUID()
              : `yt-${Date.now()}`,
          title: resolvedTitle,
          subject: subject.trim() || meta.channel_name,
          sourceType: "youtube",
          fileInfo: null,
          youtubeUrl: meta.original_url,
          youtubeVideoId: meta.video_id,
          outputMode,
          quality,
          preserveIntermediateSteps,
          flagLowConfidence,
          createdAt: new Date().toISOString(),
          status: "metadata_retrieved",
          backendStatus: meta.processing_status,
          backendPhase: "YouTube Metadata Retrieved (Ingestion Pending)",
          backendMessage: meta.message,
          youtubeMetadata: meta,
        };

        setLiveYtStatus(null);
        setYoutubeActionError(null);
        const persistedDraft = await saveBackendProject(newDraft);
        onCreateProject(persistedDraft);
        setSavedYoutubeProject(persistedDraft);
        setCustomTitle(null);
        setSubject("");

        try {
          await triggerYouTubeDownloadPipeline(persistedDraft);
        } catch (dlErr) {
          setYoutubeActionError(
            dlErr instanceof ApiError
              ? dlErr.message
              : dlErr instanceof Error
              ? dlErr.message
              : "Could not start automatic YouTube video download."
          );
        }
      }
    } catch (error) {
      if (error instanceof ApiError) {
        const statusPrefix =
          error.statusCode > 0 ? `HTTP ${error.statusCode}: ` : "Network Error: ";
        setFormErrors([`${statusPrefix}${error.message}`]);
      } else {
        setFormErrors([
          error instanceof Error
            ? error.message
            : "Failed to complete request on backend.",
        ]);
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const activeMetadata = liveStatus?.metadata ?? uploadResult?.metadata ?? null;
  const activeStatus = liveStatus?.status ?? uploadResult?.status ?? null;
  const activeProgress =
    liveStatus?.progressPercent ?? uploadResult?.progress_percent ?? 0;

  const activeExtractionStatus =
    liveExtractionJob?.status ??
    savedUploadedDraft?.frameExtractionStatus ??
    "not_started";
  const activeSelectedFrameCount =
    liveExtractionJob?.summary?.selected_frame_count ??
    (liveExtractionJob?.status === "extraction_completed"
      ? liveExtractionJob.selected_frame_count
      : null) ??
    savedUploadedDraft?.frameCount ??
    null;

  const handleCancelAutoExtraction = async () => {
    if (!uploadResult) return;
    setIsExtractionActionLoading(true);
    try {
      const st = await cancelFrameExtraction(uploadResult.video_id);
      setLiveExtractionJob(st);
      if (savedUploadedDraft) {
        onUpdateProject(savedUploadedDraft.id, {
          frameExtractionStatus: st.status,
          frameExtractionUpdatedAt: st.updated_at ?? new Date().toISOString(),
        });
      }
      onExtractionUpdated?.();
    } finally {
      setIsExtractionActionLoading(false);
    }
  };

  const handleRetryAutoExtraction = async () => {
    if (!uploadResult || !savedUploadedDraft) return;
    setIsExtractionActionLoading(true);
    try {
      const res = await retryFrameExtraction(uploadResult.video_id);
      setLiveExtractionJob(res.job);
      onUpdateProject(savedUploadedDraft.id, {
        frameExtractionStatus: res.status,
        frameExtractionRunId: res.extraction_run_id,
        frameExtractionUpdatedAt: new Date().toISOString(),
      });
      pollAbortRef.current?.abort();
      const controller = new AbortController();
      pollAbortRef.current = controller;
      void pollPhase4Extraction(
        savedUploadedDraft.id,
        uploadResult.video_id,
        controller.signal
      );
    } finally {
      setIsExtractionActionLoading(false);
    }
  };

  const handleManualReExtract = async (config: FrameExtractionConfig) => {
    if (!uploadResult || !savedUploadedDraft) return;
    setExtractDialogError(null);
    setIsExtractionActionLoading(true);
    try {
      const res = await startFrameExtraction(uploadResult.video_id, config);
      setLiveExtractionJob(res.job);
      onUpdateProject(savedUploadedDraft.id, {
        frameExtractionStatus: res.status,
        frameExtractionRunId: res.extraction_run_id,
        frameExtractionMode: config.mode,
        frameExtractionUpdatedAt: new Date().toISOString(),
      });
      setExtractDialogOpen(false);
      pollAbortRef.current?.abort();
      const controller = new AbortController();
      pollAbortRef.current = controller;
      void pollPhase4Extraction(
        savedUploadedDraft.id,
        uploadResult.video_id,
        controller.signal
      );
    } catch (error) {
      setExtractDialogError(
        error instanceof ApiError
          ? `Failed to start extraction (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to start frame extraction."
      );
    } finally {
      setIsExtractionActionLoading(false);
    }
  };

  return (
    <form
      onSubmit={handleSubmit}
      noValidate
      className="rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-5 sm:p-6 shadow-xl shadow-black/25 space-y-6"
    >
      {!compactHeader && (
        <div className="border-b border-slate-800/80 pb-4">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-violet-300">
            <Sparkles className="h-3.5 w-3.5 text-violet-400" />
            <span>Phase 3 Video Upload & YouTube Metadata Studio</span>
          </div>
          <h2 className="mt-1.5 text-lg sm:text-xl font-semibold text-white">
            Configure & Save a Lecture Project
          </h2>
          <p className="mt-1 text-xs sm:text-sm text-slate-400">
            Upload a lecture video file to inspect metadata with FFprobe and
            prepare it safely with FFmpeg, or retrieve official YouTube video
            metadata and persist the project.
          </p>
        </div>
      )}

      {/* Project Title & Subject */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <div className="flex items-center justify-between gap-2">
            <label
              htmlFor={titleId}
              className="block text-sm font-medium text-slate-200"
            >
              Project Title{" "}
              <span className="text-slate-500 font-normal">
                (Auto-filled if left blank)
              </span>
            </label>
            {sourceType === "youtube" &&
              youtubeMetadata &&
              customTitle !== null &&
              customTitle.trim() !==
                normalizeAutoTitle(
                  youtubeMetadata.title,
                  `YouTube Lecture (${youtubeMetadata.video_id})`
                ) && (
                <button
                  type="button"
                  onClick={() => {
                    setCustomTitle(null);
                    if (formErrors.length > 0) setFormErrors([]);
                  }}
                  className="text-[11px] font-medium text-violet-300 hover:text-violet-200"
                >
                  Use YouTube Title
                </button>
              )}
          </div>
          <input
            id={titleId}
            type="text"
            value={displayedTitle}
            onChange={(e) => {
              setCustomTitle(e.target.value);
              if (formErrors.length > 0) setFormErrors([]);
            }}
            placeholder="Auto-filled from YouTube/video title, or type custom title"
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-[#080d1b] px-3.5 py-2.5 text-sm text-white placeholder:text-slate-500 focus:border-violet-500 focus:outline-none transition-colors"
          />
        </div>

        <div>
          <label
            htmlFor={subjectId}
            className="block text-sm font-medium text-slate-200"
          >
            Course or Subject <span className="text-slate-500">(Optional)</span>
          </label>
          <input
            id={subjectId}
            type="text"
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
            placeholder="e.g., Mathematics, Deep Learning, Physics"
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-[#080d1b] px-3.5 py-2.5 text-sm text-white placeholder:text-slate-500 focus:border-violet-500 focus:outline-none transition-colors"
          />
        </div>
      </div>

      {/* Video Source Tabs */}
      <div>
        <span className="block text-sm font-medium text-slate-200">
          Lecture Source <span className="text-rose-400">*</span>
        </span>
        <div
          role="tablist"
          aria-label="Lecture video source"
          className="mt-2 grid grid-cols-2 gap-2 rounded-xl border border-slate-800 bg-[#080d1b] p-1.5 sm:max-w-md"
        >
          <button
            type="button"
            role="tab"
            aria-selected={sourceType === "file"}
            onClick={() => {
              onChangeSourceType("file");
              setFormErrors([]);
              setSavedYoutubeProject(null);
            }}
            className={`flex items-center justify-center gap-2 rounded-lg px-3 py-2 text-xs sm:text-sm font-medium transition-all ${
              sourceType === "file"
                ? "bg-gradient-to-r from-violet-600 to-blue-600 text-white shadow-sm"
                : "text-slate-400 hover:text-white"
            }`}
          >
            <FileVideo className="h-4 w-4" />
            <span>Video File</span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={sourceType === "youtube"}
            onClick={() => {
              onChangeSourceType("youtube");
              setFormErrors([]);
              setUploadResult(null);
              setLiveStatus(null);
            }}
            className={`flex items-center justify-center gap-2 rounded-lg px-3 py-2 text-xs sm:text-sm font-medium transition-all ${
              sourceType === "youtube"
                ? "bg-gradient-to-r from-violet-600 to-blue-600 text-white shadow-sm"
                : "text-slate-400 hover:text-white"
            }`}
          >
            <Link2 className="h-4 w-4" />
            <span>YouTube URL</span>
          </button>
        </div>

        <div className="mt-4">
          {sourceType === "file" ? (
            <VideoUpload
              selectedFile={selectedFile}
              onSelectFile={onSelectFile}
              onClearFile={onClearFile}
              compact={compactHeader}
            />
          ) : (
            <YouTubeUrlInput
              url={youtubeUrl}
              videoId={youtubeVideoId}
              metadata={youtubeMetadata}
              onChangeUrl={onChangeYoutubeUrl}
              onMetadataChange={onChangeYoutubeMetadata}
            />
          )}
        </div>
      </div>

      {/* Output Mode & Quality */}
      <ProcessingOptions
        outputMode={outputMode}
        onChangeOutputMode={onChangeOutputMode}
        quality={quality}
        onChangeQuality={onChangeQuality}
        preserveIntermediateSteps={preserveIntermediateSteps}
        onTogglePreserveSteps={onTogglePreserveSteps}
        flagLowConfidence={flagLowConfidence}
        onToggleFlagLowConfidence={onToggleFlagLowConfidence}
      />

      {/* Live Upload Progress Bar */}
      {isSubmitting && sourceType === "file" && uploadProgress !== null && (
        <div className="rounded-xl border border-violet-500/30 bg-violet-500/10 p-4 space-y-2">
          <div className="flex items-center justify-between text-xs font-medium text-violet-100">
            <span>
              {uploadProgress < 100
                ? "Uploading video bytes to FastAPI backend..."
                : "Upload sent — inspecting video with FFprobe..."}
            </span>
            <span className="font-mono">{uploadProgress}%</span>
          </div>
          <div className="h-2 w-full overflow-hidden rounded-full bg-slate-900">
            <div
              className="h-full rounded-full bg-gradient-to-r from-violet-500 to-blue-500 transition-all duration-200"
              style={{ width: `${uploadProgress}%` }}
            />
          </div>
        </div>
      )}

      {/* Validation & Backend Errors */}
      {formErrors.length > 0 && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs sm:text-sm text-rose-200 space-y-1.5"
        >
          <div className="flex items-center gap-2 font-semibold text-rose-100">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>Could not complete request:</span>
          </div>
          <ul className="list-disc pl-6 space-y-1">
            {formErrors.map((err) => (
              <li key={err}>{err}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Backend Upload + FFprobe Metadata Confirmation */}
      {uploadResult && (
        <div
          role="status"
          className={`rounded-xl border p-4 text-xs sm:text-sm space-y-3 ${
            activeStatus === "failed"
              ? "border-rose-500/40 bg-rose-500/10 text-rose-100"
              : "border-emerald-500/35 bg-emerald-500/10 text-emerald-100"
          }`}
        >
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-start gap-2.5">
              {activeStatus === "failed" ? (
                <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              ) : (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
              )}
              <div>
                <p className="font-semibold text-white">
                  Processing Status: {activeStatus} ({activeProgress}%)
                </p>
                <p className="mt-0.5 text-xs text-slate-200">
                  {liveStatus?.message ?? uploadResult.message}
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2 self-start sm:self-center">
              {activeExtractionStatus === "extraction_completed" &&
                savedUploadedDraft && (
                  <>
                    <button
                      type="button"
                      onClick={() => setGalleryOpen(true)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/50 bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500/35 transition-colors"
                    >
                      <Images className="h-3.5 w-3.5" />
                      <span>View Frames ({activeSelectedFrameCount ?? 0})</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setExtractDialogError(null);
                        setExtractDialogOpen(true);
                      }}
                      className="rounded-lg border border-violet-400/40 bg-violet-500/20 px-3 py-1.5 text-xs font-semibold text-violet-100 hover:bg-violet-500/30 transition-colors"
                    >
                      Re-Extract Frames
                    </button>
                    {liveOcrJob && liveOcrJob.processed_frames > 0 ? (
                      <button
                        type="button"
                        onClick={() => setOcrGalleryOpen(true)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-400/45 bg-cyan-500/20 px-3 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/30 transition-colors"
                      >
                        <ScanText className="h-3.5 w-3.5" />
                        <span>View OCR Results ({liveOcrJob.processed_frames})</span>
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled={isOcrActionLoading}
                        onClick={() => {
                          setIsOcrActionLoading(true);
                          void startOcrProcessing(uploadResult.video_id, {
                            scope: "all",
                            project_id: savedUploadedDraft.id,
                          })
                            .then((res) => {
                              setLiveOcrJob(res.job);
                              onUpdateProject(savedUploadedDraft.id, {
                                ocrStatus: res.status,
                                ocrRunId: res.ocr_run_id,
                              });
                              onExtractionUpdated?.();
                            })
                            .catch((err) => {
                              setFormErrors([
                                err instanceof ApiError
                                  ? err.message
                                  : "Unable to start OCR processing.",
                              ]);
                            })
                            .finally(() => setIsOcrActionLoading(false));
                        }}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-400/45 bg-cyan-500/20 px-3 py-1.5 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/30 disabled:opacity-50 transition-colors"
                      >
                        <ScanText className="h-3.5 w-3.5" />
                        <span>Start OCR Processing</span>
                      </button>
                    )}
                    {livePdfJob?.pdf_ready && livePdfJob.latest_pdf && (
                      <button
                        type="button"
                        onClick={() => {
                          const latest = livePdfJob.latest_pdf;
                          if (!latest) return;
                          void downloadPdfAuthenticated(
                            uploadResult.video_id,
                            latest.pdf_job_id,
                            latest.output_mode
                          ).catch(() => {});
                        }}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/50 bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500/35 transition-colors"
                      >
                        <Download className="h-3.5 w-3.5" />
                        <span>Download Complete PDF ({livePdfJob.latest_pdf.output_mode})</span>
                      </button>
                    )}
                  </>
                )}
              <button
                type="button"
                onClick={onViewProjects}
                className="shrink-0 rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-3 py-1.5 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/30 transition-colors"
              >
                View in My Projects
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-medium text-emerald-200">
              Phase 3: {liveStatus?.phase ?? activeStatus} ({activeProgress}%)
            </span>
            {activeStatus === "preparation_completed" && (
              <FrameExtractionStatus
                status={activeExtractionStatus}
                frameCount={activeSelectedFrameCount}
                progressPercent={liveExtractionJob?.progress_percent}
              />
            )}
            {liveOcrJob && liveOcrJob.status !== "awaiting_ocr" && (
              <span className="rounded-full border border-cyan-500/35 bg-cyan-500/15 px-2.5 py-0.5 text-[11px] font-medium text-cyan-200">
                OCR: {liveOcrJob.progress_percent.toFixed(0)}% ({liveOcrJob.processed_frames}/{liveOcrJob.total_frames})
              </span>
            )}
            {livePdfJob && (
              <span className="rounded-full border border-blue-500/35 bg-blue-500/15 px-2.5 py-0.5 text-[11px] font-medium text-blue-200">
                PDF: {livePdfJob.pdf_ready && !livePdfJob.is_outdated ? "Ready" : `${livePdfJob.progress_percent.toFixed(0)}% (${livePdfJob.current_activity})`}
              </span>
            )}
          </div>

          {liveExtractionJob &&
            liveExtractionJob.status !== "not_started" &&
            liveExtractionJob.status !== "extraction_completed" && (
              <FrameExtractionProgress
                job={liveExtractionJob}
                isActionLoading={isExtractionActionLoading}
                onCancel={() => void handleCancelAutoExtraction()}
                onRetry={() => void handleRetryAutoExtraction()}
              />
            )}

          {liveExtractionJob?.summary && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border border-violet-500/30 bg-violet-500/10 px-3 py-2 text-xs text-violet-100">
              <span>
                Total Analyzed:{" "}
                <strong>{liveExtractionJob.summary.analyzed_frame_count}</strong>
              </span>
              <span>
                Selected Frames:{" "}
                <strong>{liveExtractionJob.summary.selected_frame_count}</strong>
              </span>
              <span>
                Duplicates Skipped:{" "}
                <strong>{liveExtractionJob.summary.redundant_frame_count}</strong>
              </span>
              <span>
                Extraction Time:{" "}
                <strong>
                  {liveExtractionJob.summary.total_extraction_duration_seconds.toFixed(1)}s
                </strong>
              </span>
            </div>
          )}

          <div className="grid grid-cols-1 gap-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <span className="text-slate-400">Video ID:</span>{" "}
              <code className="font-mono text-emerald-300">
                {uploadResult.video_id}
              </code>
            </div>
            <div>
              <span className="text-slate-400">Original Filename:</span>{" "}
              <span className="text-slate-100">
                {uploadResult.original_filename}
              </span>
            </div>
            <div>
              <span className="text-slate-400">File Size:</span>{" "}
              <span className="text-slate-100">
                {formatFileSize(uploadResult.file_size_bytes)}
              </span>
            </div>
            {activeMetadata && (
              <>
                <div>
                  <span className="text-slate-400">Duration:</span>{" "}
                  <span className="text-slate-100">
                    {formatDuration(activeMetadata.duration_seconds)} (
                    {activeMetadata.duration_seconds}s)
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Resolution:</span>{" "}
                  <span className="text-slate-100">
                    {activeMetadata.resolution}
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Frame Rate:</span>{" "}
                  <span className="text-slate-100">
                    {activeMetadata.frame_rate} fps
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Video Codec:</span>{" "}
                  <span className="text-slate-100">
                    {activeMetadata.video_codec}
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Audio Codec:</span>{" "}
                  <span className="text-slate-100">
                    {activeMetadata.audio_codec ?? "None (no audio stream)"}
                  </span>
                </div>
                <div>
                  <span className="text-slate-400">Format:</span>{" "}
                  <span className="text-slate-100">
                    {activeMetadata.file_format}
                  </span>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* Saved YouTube Project + Official Metadata Confirmation */}
      {/* Saved YouTube Project + Live Auto-Download & PDF Pipeline */}
      {savedYoutubeProject && savedYoutubeProject.youtubeMetadata && (
        <div
          role="status"
          className="rounded-xl border border-blue-500/35 bg-blue-500/10 p-4 text-xs sm:text-sm text-blue-100 space-y-3"
        >
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div className="flex items-start gap-3">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={savedYoutubeProject.youtubeMetadata.thumbnail_url}
                alt={`Thumbnail for ${savedYoutubeProject.youtubeMetadata.title}`}
                className="h-20 w-32 shrink-0 rounded-lg border border-slate-700 object-cover bg-slate-900"
              />
              <div className="space-y-1">
                <p className="font-semibold text-white">
                  YouTube Lecture Pipeline ({liveYtStatus?.pipeline_stage_label ?? savedYoutubeProject.backendPhase})
                </p>
                <p className="text-xs font-medium text-slate-200">
                  {savedYoutubeProject.youtubeMetadata.title}
                </p>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-300">
                  <span className="inline-flex items-center gap-1">
                    <Tv className="h-3.5 w-3.5 text-violet-400" />
                    <span>
                      {savedYoutubeProject.youtubeMetadata.channel_name}
                    </span>
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <Clock className="h-3.5 w-3.5 text-blue-400" />
                    <span>
                      {savedYoutubeProject.youtubeMetadata.duration_seconds !==
                      null
                        ? `${formatDuration(
                            savedYoutubeProject.youtubeMetadata.duration_seconds
                          )}`
                        : "Duration pending"}
                    </span>
                  </span>
                  <span>
                    ID:{" "}
                    <code className="font-mono text-emerald-300">
                      {savedYoutubeProject.youtubeVideoId}
                    </code>
                  </span>
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 self-start shrink-0">
              {liveYtStatus?.pdf_ready &&
                liveYtStatus.pdf_status?.latest_pdf &&
                liveYtStatus.backend_video_id && (
                  <button
                    type="button"
                    onClick={() => {
                      const vid = liveYtStatus.backend_video_id;
                      const latest = liveYtStatus.pdf_status?.latest_pdf;
                      if (!vid || !latest) return;
                      void downloadPdfAuthenticated(
                        vid,
                        latest.pdf_job_id,
                        latest.output_mode
                      ).catch(() => {});
                    }}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/50 bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500/35 transition-colors"
                  >
                    <Download className="h-3.5 w-3.5" />
                    <span>
                      Download Complete PDF ({liveYtStatus.pdf_status.latest_pdf.output_mode})
                    </span>
                  </button>
                )}

              {(youtubeActionError ||
                liveYtStatus?.youtube_download_status === "failed" ||
                liveYtStatus?.youtube_download_status === "interrupted") && (
                <button
                  type="button"
                  disabled={isYouTubeRetrying}
                  onClick={() => {
                    if (!savedYoutubeProject) return;
                    setIsYouTubeRetrying(true);
                    void triggerYouTubeDownloadPipeline(savedYoutubeProject)
                      .catch((err) => {
                        setYoutubeActionError(
                          err instanceof ApiError
                            ? err.message
                            : err instanceof Error
                            ? err.message
                            : "Retry failed."
                        );
                      })
                      .finally(() => setIsYouTubeRetrying(false));
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-amber-400/50 bg-amber-500/20 px-3 py-1.5 text-xs font-semibold text-amber-100 hover:bg-amber-500/30 disabled:opacity-50 transition-colors"
                >
                  {isYouTubeRetrying ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RotateCcw className="h-3.5 w-3.5" />
                  )}
                  <span>Retry Download &amp; PDF</span>
                </button>
              )}

              <button
                type="button"
                onClick={onViewProjects}
                className="rounded-lg border border-blue-400/40 bg-blue-500/20 px-3 py-1.5 text-xs font-semibold text-blue-100 hover:bg-blue-500/30 transition-colors"
              >
                View in My Projects
              </button>
            </div>
          </div>

          {liveYtStatus && (
            <div className="space-y-2">
              {liveYtStatus.youtube_download_status &&
                ["queued", "downloading", "preparing"].includes(
                  liveYtStatus.youtube_download_status
                ) && (
                  <div className="space-y-1">
                    <div className="flex items-center justify-between text-xs text-cyan-200">
                      <span>
                        {liveYtStatus.youtube_download_message ??
                          "Downloading YouTube lecture..."}
                      </span>
                      <span className="font-mono">
                        {Math.round(
                          liveYtStatus.youtube_download_progress_percent ?? 0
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
                              liveYtStatus.youtube_download_progress_percent ?? 5
                            )
                          )}%`,
                        }}
                      />
                    </div>
                  </div>
                )}

              <div className="flex flex-wrap items-center gap-2">
                {liveYtStatus.phase3_status && (
                  <span className="rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-medium text-emerald-200">
                    Phase 3: {liveYtStatus.phase3_status} ({liveYtStatus.phase3_progress_percent ?? 0}%)
                  </span>
                )}
                {liveYtStatus.frame_extraction_status && (
                  <FrameExtractionStatus
                    status={liveYtStatus.frame_extraction_status.status}
                    frameCount={
                      liveYtStatus.frame_extraction_status.summary
                        ?.selected_frame_count ??
                      (liveYtStatus.frame_extraction_status.status ===
                      "extraction_completed"
                        ? liveYtStatus.frame_extraction_status
                            .selected_frame_count
                        : null)
                    }
                    progressPercent={
                      liveYtStatus.frame_extraction_status.progress_percent
                    }
                  />
                )}
                {liveYtStatus.ocr_status &&
                  liveYtStatus.ocr_status.status !== "awaiting_ocr" && (
                    <span className="rounded-full border border-cyan-500/35 bg-cyan-500/15 px-2.5 py-0.5 text-[11px] font-medium text-cyan-200">
                      OCR: {liveYtStatus.ocr_status.progress_percent.toFixed(0)}% (
                      {liveYtStatus.ocr_status.processed_frames}/
                      {liveYtStatus.ocr_status.total_frames})
                    </span>
                  )}
                {liveYtStatus.pdf_status && (
                  <span className="rounded-full border border-blue-500/35 bg-blue-500/15 px-2.5 py-0.5 text-[11px] font-medium text-blue-200">
                    PDF:{" "}
                    {liveYtStatus.pdf_ready &&
                    !liveYtStatus.pdf_status.is_outdated
                      ? "Ready"
                      : `${liveYtStatus.pdf_status.progress_percent.toFixed(0)}% (${liveYtStatus.pdf_status.current_activity})`}
                  </span>
                )}
              </div>
            </div>
          )}

          {youtubeActionError ? (
            <p className="text-xs text-rose-200">
              Download / Pipeline notice: {youtubeActionError}. You can retry above
              or open this project in My Projects to upload the lecture file directly.
            </p>
          ) : (
            <p className="text-xs text-blue-200">
              {liveYtStatus?.pdf_ready && !liveYtStatus.pdf_status?.is_outdated
                ? "Complete lecture PDF notes have been generated and are ready to download."
                : liveYtStatus?.youtube_download_message ??
                  liveYtStatus?.phase3_message ??
                  savedYoutubeProject.youtubeMetadata.message}
            </p>
          )}
        </div>
      )}

      {/* Form Actions */}
      <div className="flex flex-col-reverse gap-3 border-t border-slate-800/80 pt-5 sm:flex-row sm:items-center sm:justify-between">
        <button
          type="button"
          onClick={handleReset}
          disabled={isSubmitting}
          className="inline-flex items-center justify-center gap-2 rounded-xl border border-slate-700/80 bg-slate-900/80 px-4 py-2.5 text-xs sm:text-sm font-medium text-slate-300 hover:border-slate-600 hover:text-white disabled:opacity-50 transition-colors"
        >
          <RotateCcw className="h-4 w-4" />
          <span>Reset Form</span>
        </button>

        <button
          type="submit"
          disabled={isSubmitting}
          className="inline-flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 via-indigo-600 to-blue-600 px-5 py-2.5 text-xs sm:text-sm font-semibold text-white shadow-lg shadow-violet-950/50 hover:from-violet-500 hover:to-blue-500 disabled:opacity-60 transition-all"
        >
          {isSubmitting ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              <span>
                {sourceType === "file"
                  ? "Uploading & Inspecting Video..."
                  : "Starting YouTube Lecture PDF Pipeline..."}
              </span>
            </>
          ) : (
            <>
              <Sparkles className="h-4 w-4" />
              <span>
                {sourceType === "file"
                  ? "Upload Video & Save Project"
                  : "Fetch YouTube & Generate PDF"}
              </span>
            </>
          )}
        </button>
      </div>

      {savedUploadedDraft && (
        <>
          <FrameExtractionDialog
            open={extractDialogOpen}
            project={savedUploadedDraft}
            isSubmitting={isExtractionActionLoading}
            errorMessage={extractDialogError}
            onClose={() => setExtractDialogOpen(false)}
            onStart={(cfg) => void handleManualReExtract(cfg)}
          />
          {galleryOpen && (
            <FrameGallery
              open={galleryOpen}
              project={savedUploadedDraft}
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
              open={ocrGalleryOpen}
              project={savedUploadedDraft}
              onClose={() => {
                setOcrGalleryOpen(false);
                if (uploadResult?.video_id) {
                  void getOcrStatus(uploadResult.video_id)
                    .then((st) => setLiveOcrJob(st))
                    .catch(() => {});
                }
                onExtractionUpdated?.();
              }}
              onOcrUpdated={() => {
                if (uploadResult?.video_id) {
                  void getOcrStatus(uploadResult.video_id)
                    .then((st) => setLiveOcrJob(st))
                    .catch(() => {});
                }
                onExtractionUpdated?.();
              }}
            />
          )}
        </>
      )}
    </form>
  );
}
