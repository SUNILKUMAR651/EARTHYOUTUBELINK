"use client";

import { useCallback, useEffect, useState, type MouseEvent } from "react";
import {
  AlertCircle,
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  Crop,
  Eye,
  Flag,
  GitCompare,
  Layers,
  Loader2,
  Pencil,
  RefreshCw,
  RotateCcw,
  Save,
  ScanText,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  ApiError,
  listOcrResults,
  reprocessLowConfidenceOcr,
  reprocessOcrFrames,
  resolveBackendAssetUrl,
  resolveProxyAssetUrl,
  saveOcrTextCorrection,
  updateManualBoardRegion,
  updateOcrReviewFlag,
} from "@/lib/api";
import type {
  FrameOCRResult,
  OCRResultFilter,
  OCRSortOption,
  OCRSummary,
  ProjectDraft,
} from "@/types/project";

interface OcrGalleryProps {
  open: boolean;
  project: ProjectDraft;
  initialFilter?: OCRResultFilter;
  onClose: () => void;
  onOcrUpdated?: () => void;
}

const FILTER_OPTIONS: { value: OCRResultFilter; label: string }[] = [
  { value: "all", label: "All OCR Results" },
  { value: "successful", label: "Successful Results" },
  { value: "low_confidence", label: "Low-Confidence" },
  { value: "review_required", label: "Review Required" },
  { value: "partially_obstructed", label: "Obstructed" },
  { value: "unreadable_math", label: "Math Review" },
  { value: "suspected_non_educational", label: "Non-Educational" },
  { value: "corrected", label: "Corrected" },
  { value: "duplicate_text", label: "Repeated States" },
  { value: "empty_text", label: "Empty-Text" },
  { value: "failed", label: "Failed" },
];

const SORT_OPTIONS: { value: OCRSortOption; label: string }[] = [
  { value: "timestamp_asc", label: "Timestamp (Earliest First)" },
  { value: "timestamp_desc", label: "Timestamp (Latest First)" },
  { value: "confidence_desc", label: "OCR Confidence (High to Low)" },
  { value: "confidence_asc", label: "OCR Confidence (Low to High)" },
];

function statusBadgeStyle(status: FrameOCRResult["processing_status"]): string {
  switch (status) {
    case "success":
      return "border-emerald-500/40 bg-emerald-500/15 text-emerald-200";
    case "low_confidence":
      return "border-amber-500/40 bg-amber-500/15 text-amber-200";
    case "empty":
      return "border-slate-500/40 bg-slate-500/20 text-slate-200";
    case "failed":
    default:
      return "border-rose-500/40 bg-rose-500/15 text-rose-200";
  }
}

function statusLabel(status: FrameOCRResult["processing_status"]): string {
  switch (status) {
    case "success":
      return "Success";
    case "low_confidence":
      return "Low Confidence";
    case "empty":
      return "Empty Text";
    case "failed":
      return "Failed";
  }
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function OcrThumbnailImage({
  relativeUrl,
  alt,
  className,
}: {
  relativeUrl: string;
  alt: string;
  className?: string;
}) {
  const [useProxyFallback, setUseProxyFallback] = useState(false);
  const [failed, setFailed] = useState(false);

  const src = useProxyFallback
    ? resolveProxyAssetUrl(relativeUrl)
    : resolveBackendAssetUrl(relativeUrl);

  if (failed) {
    return (
      <div
        className={`flex items-center justify-center bg-slate-900 text-xs text-slate-400 ${className ?? ""}`}
      >
        Image unavailable
      </div>
    );
  }

  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={src}
      alt={alt}
      loading="lazy"
      onError={() => {
        if (!useProxyFallback) {
          setUseProxyFallback(true);
        } else {
          setFailed(true);
        }
      }}
      className={className}
    />
  );
}

export function OcrGallery({
  open,
  project,
  initialFilter = "all",
  onClose,
  onOcrUpdated,
}: OcrGalleryProps) {
  const videoId = project.backendVideoId ?? "";
  const pageSize = 18;

  const [results, setResults] = useState<FrameOCRResult[]>([]);
  const [summary, setSummary] = useState<OCRSummary | null>(null);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [resultFilter, setResultFilter] = useState<OCRResultFilter>(initialFilter);
  const [sortBy, setSortBy] = useState<OCRSortOption>("timestamp_asc");

  const [loadedKey, setLoadedKey] = useState<string>("");
  const [refreshTick, setRefreshTick] = useState(0);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const requestKey = `${videoId}:${page}:${resultFilter}:${sortBy}:${refreshTick}`;
  const isLoading = open && Boolean(videoId) && loadedKey !== requestKey;

  const [selectedIndex, setSelectedIndex] = useState<number | null>(null);
  const [zoomPercent, setZoomPercent] = useState<number>(100);
  const [showOverlays, setShowOverlays] = useState<boolean>(true);
  const [copiedFrameId, setCopiedFrameId] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState<boolean>(false);
  const [inspectorFeedback, setInspectorFeedback] = useState<string | null>(null);

  // Manual board region & correction editing state
  const [editingRegion, setEditingRegion] = useState<boolean>(false);
  const [applyRegionToVideo, setApplyRegionToVideo] = useState<boolean>(false);
  const [rightPaneMode, setRightPaneMode] = useState<"processed" | "mask" | "equation">("processed");
  const [showBaselineCompare, setShowBaselineCompare] = useState<boolean>(false);
  const [showRawAudit, setShowRawAudit] = useState<boolean>(false);
  const [editingText, setEditingText] = useState<boolean>(false);
  const [correctionDraft, setCorrectionDraft] = useState<string>("");
  const [correctionNote, setCorrectionNote] = useState<string>("");
  const [regionDraft, setRegionDraft] = useState({
    norm_x: 0,
    norm_y: 0,
    norm_width: 1,
    norm_height: 1,
  });
  const [dragStart, setDragStart] = useState<{ x: number; y: number } | null>(
    null
  );

  const selectResultIndex = useCallback(
    (idx: number | null) => {
      setSelectedIndex(idx);
      setEditingRegion(false);
      setEditingText(false);
      setRightPaneMode("processed");
      setShowRawAudit(false);
      setInspectorFeedback(null);
      if (idx !== null && results[idx]) {
        const item = results[idx];
        const r = item.board_detection.board_region;
        setRegionDraft({
          norm_x: Number(r.norm_x.toFixed(3)),
          norm_y: Number(r.norm_y.toFixed(3)),
          norm_width: Number(r.norm_width.toFixed(3)),
          norm_height: Number(r.norm_height.toFixed(3)),
        });
        setCorrectionDraft(
          item.has_manual_correction && item.corrected_text !== null && item.corrected_text !== undefined
            ? item.corrected_text
            : item.validated_text ?? item.raw_text
        );
        setCorrectionNote(item.correction_note ?? "");
      }
    },
    [results]
  );

  useEffect(() => {
    if (!open || !videoId) return;
    const controller = new AbortController();

    listOcrResults(videoId, {
      page,
      pageSize,
      resultFilter,
      sortBy,
      signal: controller.signal,
    })
      .then((res) => {
        if (controller.signal.aborted) return;
        setErrorMessage(null);
        setResults(res.results);
        setSummary(res.summary ?? null);
        setTotal(res.total);
        setTotalPages(Math.max(1, res.total_pages));
        setSelectedIndex((prev) => {
          if (prev === null) return null;
          if (res.results.length === 0) return null;
          return Math.min(prev, res.results.length - 1);
        });
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setErrorMessage(
          err instanceof ApiError
            ? `Failed to load OCR results (HTTP ${err.statusCode}): ${err.message}`
            : "Unable to load OCR results from backend."
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoadedKey(requestKey);
        }
      });

    return () => controller.abort();
  }, [open, videoId, page, resultFilter, sortBy, refreshTick, requestKey]);

  const activeResult =
    selectedIndex !== null && results[selectedIndex]
      ? results[selectedIndex]
      : null;

  // Keyboard navigation in inspector mode
  useEffect(() => {
    if (!open || selectedIndex === null) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        selectResultIndex(null);
      } else if (e.key === "ArrowLeft" && selectedIndex > 0) {
        selectResultIndex(selectedIndex - 1);
      } else if (e.key === "ArrowRight" && selectedIndex < results.length - 1) {
        selectResultIndex(selectedIndex + 1);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, selectedIndex, results.length, selectResultIndex]);

  const replaceResultInList = useCallback((updated: FrameOCRResult) => {
    setResults((prev) =>
      prev.map((item) => (item.frame_id === updated.frame_id ? updated : item))
    );
  }, []);

  const handleCopyText = async (item: FrameOCRResult) => {
    try {
      const effective =
        item.has_manual_correction && item.corrected_text != null
          ? item.corrected_text
          : item.validated_text ?? item.raw_text ?? "";
      await navigator.clipboard.writeText(effective);
      setCopiedFrameId(item.frame_id);
      setTimeout(() => {
        setCopiedFrameId((cur) => (cur === item.frame_id ? null : cur));
      }, 1800);
    } catch {
      setInspectorFeedback("Clipboard copy failed in this browser context.");
    }
  };

  const handleSaveCorrection = async (item: FrameOCRResult) => {
    if (!videoId) return;
    setActionBusy(true);
    setInspectorFeedback(null);
    try {
      const updated = await saveOcrTextCorrection(videoId, item.frame_id, {
        corrected_text: correctionDraft,
        note: correctionNote.trim() || "Manual OCR correction in Gallery",
      });
      replaceResultInList(updated);
      setEditingText(false);
      setInspectorFeedback("Manual OCR text correction saved persistently.");
      onOcrUpdated?.();
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setInspectorFeedback(
        err instanceof ApiError
          ? `Save correction failed (HTTP ${err.statusCode}): ${err.message}`
          : "Failed to save OCR correction."
      );
    } finally {
      setActionBusy(false);
    }
  };

  const handleReprocessLowConfidence = async () => {
    if (!videoId) return;
    setActionBusy(true);
    setInspectorFeedback(null);
    try {
      const res = await reprocessLowConfidenceOcr(videoId, {
        preserve_manual_corrections: true,
        project_id: project.id,
      });
      setInspectorFeedback(res.message);
      onOcrUpdated?.();
      setTimeout(() => {
        setRefreshTick((t) => t + 1);
      }, 1000);
    } catch (err) {
      setInspectorFeedback(
        err instanceof ApiError
          ? `Low-confidence reprocess failed (HTTP ${err.statusCode}): ${err.message}`
          : "Unable to queue low-confidence OCR reprocessing."
      );
    } finally {
      setActionBusy(false);
    }
  };

  const handleToggleReview = async (item: FrameOCRResult) => {
    if (!videoId) return;
    setActionBusy(true);
    setInspectorFeedback(null);
    try {
      const updated = await updateOcrReviewFlag(videoId, item.frame_id, {
        review_required: !item.review_required,
        note: !item.review_required
          ? "Flagged for review by user in OCR Gallery"
          : "Approved by user in OCR Gallery",
      });
      replaceResultInList(updated);
      setInspectorFeedback(
        updated.review_required
          ? "Marked frame as requiring review."
          : "Cleared review flag."
      );
      onOcrUpdated?.();
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setInspectorFeedback(
        err instanceof ApiError
          ? `Review update failed (HTTP ${err.statusCode}): ${err.message}`
          : "Failed to update review flag."
      );
    } finally {
      setActionBusy(false);
    }
  };

  const handleApplyManualRegion = async (item: FrameOCRResult) => {
    if (!videoId) return;
    setActionBusy(true);
    setInspectorFeedback(null);
    try {
      const clampedX = Math.max(0, Math.min(0.95, regionDraft.norm_x));
      const clampedY = Math.max(0, Math.min(0.95, regionDraft.norm_y));
      const clampedW = Math.max(
        0.05,
        Math.min(1 - clampedX, regionDraft.norm_width)
      );
      const clampedH = Math.max(
        0.05,
        Math.min(1 - clampedY, regionDraft.norm_height)
      );
      const updated = await updateManualBoardRegion(videoId, item.frame_id, {
        norm_x: Number(clampedX.toFixed(4)),
        norm_y: Number(clampedY.toFixed(4)),
        norm_width: Number(clampedW.toFixed(4)),
        norm_height: Number(clampedH.toFixed(4)),
        reprocess_frame: true,
        apply_to_video: applyRegionToVideo,
      });
      replaceResultInList(updated);
      setEditingRegion(false);
      setInspectorFeedback(
        `Applied manual board region and re-extracted text (${updated.ocr_confidence.toFixed(1)}% confidence).`
      );
      onOcrUpdated?.();
      setRefreshTick((t) => t + 1);
    } catch (err) {
      setInspectorFeedback(
        err instanceof ApiError
          ? `Board region update failed (HTTP ${err.statusCode}): ${err.message}`
          : "Failed to apply manual board region."
      );
    } finally {
      setActionBusy(false);
    }
  };

  const handleRetrySingleFrame = async (item: FrameOCRResult) => {
    if (!videoId) return;
    setActionBusy(true);
    setInspectorFeedback(null);
    try {
      const res = await reprocessOcrFrames(videoId, {
        frame_ids: [item.frame_id],
        force_reprocess: true,
        project_id: project.id,
      });
      setInspectorFeedback(res.message);
      onOcrUpdated?.();
      setTimeout(() => {
        setRefreshTick((t) => t + 1);
      }, 900);
    } catch (err) {
      setInspectorFeedback(
        err instanceof ApiError
          ? `Reprocess failed (HTTP ${err.statusCode}): ${err.message}`
          : "Failed to queue single-frame OCR retry."
      );
    } finally {
      setActionBusy(false);
    }
  };

  const handleImagePointerDown = (e: MouseEvent<HTMLDivElement>) => {
    if (!editingRegion) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const x = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const y = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
    setDragStart({ x, y });
  };

  const handleImagePointerMove = (e: MouseEvent<HTMLDivElement>) => {
    if (!editingRegion || !dragStart) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const curX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const curY = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
    const minX = Math.min(dragStart.x, curX);
    const minY = Math.min(dragStart.y, curY);
    const w = Math.max(0.05, Math.abs(curX - dragStart.x));
    const h = Math.max(0.05, Math.abs(curY - dragStart.y));
    setRegionDraft({
      norm_x: Number(minX.toFixed(3)),
      norm_y: Number(minY.toFixed(3)),
      norm_width: Number(Math.min(1 - minX, w).toFixed(3)),
      norm_height: Number(Math.min(1 - minY, h).toFixed(3)),
    });
  };

  const handleImagePointerUp = () => {
    if (dragStart) {
      setDragStart(null);
    }
  };

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/90 p-3 backdrop-blur-sm sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label="Board Detection & OCR Results Gallery"
    >
      <div className="flex max-h-[94vh] w-full max-w-7xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 shadow-2xl">
        {/* Modal Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-900/80 px-5 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <ScanText className="h-5 w-5 text-cyan-400" />
              <h2 className="truncate text-base font-semibold text-white">
                Board Detection &amp; OCR Review — {project.title}
              </h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-400">
              Video ID: <span className="font-mono text-slate-300">{videoId}</span>
              {summary ? (
                <>
                  {" "}
                  · Engine:{" "}
                  <span className="text-cyan-200">{summary.ocr_engine_version}</span>{" "}
                  ({summary.languages_used}) · Run{" "}
                  <span className="font-mono">{summary.ocr_run_id}</span>
                </>
              ) : null}
            </p>
          </div>

          <div className="flex items-center gap-2">
            {summary && summary.review_required_frames > 0 && (
              <button
                type="button"
                disabled={actionBusy}
                onClick={() => void handleReprocessLowConfidence()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-xs font-medium text-amber-100 hover:bg-amber-500/25 disabled:opacity-50"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Retry Low-Conf ({summary.review_required_frames})</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => setRefreshTick((t) => t + 1)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-cyan-500/40 hover:text-white"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${isLoading ? "animate-spin" : ""}`}
              />
              <span>Refresh</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-300 hover:text-white"
              aria-label="Close OCR gallery"
            >
              <X className="h-4 w-4" />
              <span>Close</span>
            </button>
          </div>
        </div>

        {/* Summary Bar */}
        {summary && (
          <div className="grid grid-cols-2 gap-2 border-b border-slate-800/80 bg-slate-900/40 px-5 py-3 text-xs sm:grid-cols-4 lg:grid-cols-7">
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1.5">
              <p className="text-[10px] uppercase text-slate-400">Processed</p>
              <p className="font-semibold text-white">
                {summary.processed_frames} / {summary.total_target_frames}
              </p>
            </div>
            <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-2.5 py-1.5">
              <p className="text-[10px] uppercase text-emerald-300">Successful</p>
              <p className="font-semibold text-emerald-100">
                {summary.successful_frames}
              </p>
            </div>
            <div className="rounded-lg border border-amber-500/25 bg-amber-500/10 px-2.5 py-1.5">
              <p className="text-[10px] uppercase text-amber-300">Low Conf.</p>
              <p className="font-semibold text-amber-100">
                {summary.low_confidence_frames}
              </p>
            </div>
            <div className="rounded-lg border border-rose-500/25 bg-rose-500/10 px-2.5 py-1.5">
              <p className="text-[10px] uppercase text-rose-300">Review Req.</p>
              <p className="font-semibold text-rose-100">
                {summary.review_required_frames}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1.5">
              <p className="text-[10px] uppercase text-slate-400">Avg Conf.</p>
              <p className="font-semibold text-cyan-200">
                {summary.average_confidence.toFixed(1)}%
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1.5">
              <p className="text-[10px] uppercase text-slate-400">Duration</p>
              <p className="font-semibold text-white">
                {summary.total_duration_seconds.toFixed(1)}s
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1.5">
              <p className="text-[10px] uppercase text-slate-400">OCR Storage</p>
              <p className="font-semibold text-white">
                {formatBytes(summary.generated_storage_bytes)}
              </p>
            </div>
          </div>
        )}

        {/* Filter & Sort Controls (hidden or subtle when inspecting single frame) */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-950/80 px-5 py-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {FILTER_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                onClick={() => {
                  setResultFilter(opt.value);
                  setPage(1);
                  selectResultIndex(null);
                }}
                className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${
                  resultFilter === opt.value
                    ? "border-cyan-400/50 bg-cyan-500/20 text-cyan-100"
                    : "border-slate-800 bg-slate-900/80 text-slate-300 hover:border-slate-700 hover:text-white"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-2 text-xs">
            <label htmlFor="ocr-sort" className="text-slate-400">
              Sort:
            </label>
            <select
              id="ocr-sort"
              value={sortBy}
              onChange={(e) => {
                setSortBy(e.target.value as OCRSortOption);
                setPage(1);
              }}
              className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
            >
              {SORT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
            <span className="text-slate-400">({total} matching)</span>
          </div>
        </div>

        {/* Main Body */}
        <div className="flex-1 overflow-y-auto p-5">
          {errorMessage ? (
            <div className="flex flex-col items-center justify-center rounded-xl border border-rose-500/35 bg-rose-500/10 p-8 text-center">
              <AlertCircle className="h-8 w-8 text-rose-400" />
              <p className="mt-2 text-sm font-medium text-rose-100">
                {errorMessage}
              </p>
              <button
                type="button"
                onClick={() => setRefreshTick((t) => t + 1)}
                className="mt-4 rounded-lg border border-rose-400/40 bg-rose-500/20 px-4 py-1.5 text-xs font-medium text-white hover:bg-rose-500/30"
              >
                Retry Loading Results
              </button>
            </div>
          ) : isLoading && results.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-16 text-slate-300">
              <Loader2 className="h-8 w-8 animate-spin text-cyan-400" />
              <p className="mt-3 text-sm">Loading OCR results...</p>
            </div>
          ) : results.length === 0 ? (
            <div className="flex flex-col items-center justify-center rounded-xl border border-slate-800 bg-slate-900/50 p-10 text-center">
              <ScanText className="h-8 w-8 text-slate-500" />
              <p className="mt-2 text-sm font-medium text-slate-200">
                {resultFilter === "all"
                  ? "No OCR results found yet for this video."
                  : "No OCR results match the selected filter."}
              </p>
              {resultFilter !== "all" && (
                <button
                  type="button"
                  onClick={() => {
                    setResultFilter("all");
                    setPage(1);
                  }}
                  className="mt-3 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-1.5 text-xs text-cyan-100 hover:bg-cyan-500/25"
                >
                  Show All OCR Results
                </button>
              )}
            </div>
          ) : activeResult ? (
            /* Side-by-Side Detail Inspector */
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/70 px-4 py-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={() => selectResultIndex(null)}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-medium text-slate-200 hover:border-cyan-500/40"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                    <span>Back to Grid</span>
                  </button>
                  <span className="text-xs font-semibold text-white">
                    Frame #{activeResult.sequence_number} ·{" "}
                    {activeResult.formatted_timestamp}
                  </span>
                  <span
                    className={`rounded-full border px-2 py-0.5 text-[11px] font-medium ${statusBadgeStyle(
                      activeResult.processing_status
                    )}`}
                  >
                    {statusLabel(activeResult.processing_status)} (
                    {activeResult.ocr_confidence.toFixed(1)}%)
                  </span>
                  {activeResult.review_required && (
                    <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[11px] font-medium text-rose-200">
                      <Flag className="h-3 w-3" />
                      <span>Review Required</span>
                    </span>
                  )}
                  {activeResult.board_detection.teacher_obscured_flag && (
                    <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-200">
                      <AlertTriangle className="h-3 w-3" />
                      <span>Possible Occlusion</span>
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setShowOverlays((v) => !v)}
                    className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs ${
                      showOverlays
                        ? "border-cyan-500/40 bg-cyan-500/15 text-cyan-100"
                        : "border-slate-700 bg-slate-950 text-slate-300"
                    }`}
                  >
                    <Layers className="h-3.5 w-3.5" />
                    <span>{showOverlays ? "Hide Overlays" : "Show Overlays"}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      setZoomPercent((z) => Math.max(50, z - 25))
                    }
                    className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-300 hover:text-white"
                    title="Zoom Out"
                  >
                    <ZoomOut className="h-3.5 w-3.5" />
                  </button>
                  <span className="min-w-[44px] text-center text-xs text-slate-300">
                    {zoomPercent}%
                  </span>
                  <button
                    type="button"
                    onClick={() =>
                      setZoomPercent((z) => Math.min(250, z + 25))
                    }
                    className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-300 hover:text-white"
                    title="Zoom In"
                  >
                    <ZoomIn className="h-3.5 w-3.5" />
                  </button>
                  <button
                    type="button"
                    disabled={selectedIndex === null || selectedIndex <= 0}
                    onClick={() => {
                      if (selectedIndex !== null && selectedIndex > 0) {
                        selectResultIndex(selectedIndex - 1);
                      }
                    }}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 disabled:opacity-40"
                  >
                    <ChevronLeft className="h-3.5 w-3.5" />
                    <span>Prev</span>
                  </button>
                  <button
                    type="button"
                    disabled={
                      selectedIndex === null ||
                      selectedIndex >= results.length - 1
                    }
                    onClick={() => {
                      if (
                        selectedIndex !== null &&
                        selectedIndex < results.length - 1
                      ) {
                        selectResultIndex(selectedIndex + 1);
                      }
                    }}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200 disabled:opacity-40"
                  >
                    <span>Next</span>
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>

              {inspectorFeedback && (
                <div className="rounded-xl border border-cyan-500/35 bg-cyan-500/10 px-4 py-2 text-xs text-cyan-100">
                  {inspectorFeedback}
                </div>
              )}

              {/* Side-by-Side Images */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                {/* Original Frame + Board Region Overlay */}
                <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-3">
                  <div className="mb-2 flex items-center justify-between text-xs">
                    <span className="font-semibold text-slate-200">
                      Original Frame ({activeResult.board_detection.surface_type}
                      {activeResult.board_detection.is_manual_override
                        ? " · Manual Region"
                        : ""}
                      )
                    </span>
                    <span className="text-slate-400">
                      Board Conf:{" "}
                      {(
                        activeResult.board_detection.detection_confidence * 100
                      ).toFixed(0)}
                      %
                    </span>
                  </div>

                  <div className="max-h-[420px] overflow-auto rounded-lg border border-slate-800 bg-black p-1">
                    <div
                      className={`relative mx-auto inline-block select-none ${
                        editingRegion ? "cursor-crosshair" : ""
                      }`}
                      style={{ width: `${zoomPercent}%`, minWidth: "100%" }}
                      onMouseDown={handleImagePointerDown}
                      onMouseMove={handleImagePointerMove}
                      onMouseUp={handleImagePointerUp}
                    >
                      <OcrThumbnailImage
                        relativeUrl={activeResult.original_image_url}
                        alt={`Original frame ${activeResult.sequence_number}`}
                        className="block h-auto w-full rounded"
                      />
                      {(showOverlays || editingRegion) &&
                        !editingRegion &&
                        (activeResult.board_detection.exclusion_regions ?? []).map(
                          (ex, exIdx) => (
                            <div
                              key={`${activeResult.frame_id}-excl-${exIdx}`}
                              title={`${ex.label}: ${ex.reason}`}
                              className="pointer-events-none absolute border border-dashed border-rose-400/80 bg-rose-500/15"
                              style={{
                                left: `${ex.norm_x * 100}%`,
                                top: `${ex.norm_y * 100}%`,
                                width: `${ex.norm_width * 100}%`,
                                height: `${ex.norm_height * 100}%`,
                              }}
                            />
                          )
                        )}
                      {(showOverlays || editingRegion) && (
                        <div
                          className={`pointer-events-none absolute border-2 ${
                            editingRegion
                              ? "border-amber-400 bg-amber-400/15"
                              : "border-cyan-400 bg-cyan-400/10"
                          }`}
                          style={{
                            left: `${
                              (editingRegion
                                ? regionDraft.norm_x
                                : activeResult.board_detection.board_region.norm_x) *
                              100
                            }%`,
                            top: `${
                              (editingRegion
                                ? regionDraft.norm_y
                                : activeResult.board_detection.board_region.norm_y) *
                              100
                            }%`,
                            width: `${
                              (editingRegion
                                ? regionDraft.norm_width
                                : activeResult.board_detection.board_region
                                    .norm_width) * 100
                            }%`,
                            height: `${
                              (editingRegion
                                ? regionDraft.norm_height
                                : activeResult.board_detection.board_region
                                    .norm_height) * 100
                            }%`,
                          }}
                        />
                      )}
                    </div>
                  </div>
                  <p className="mt-2 text-[11px] text-slate-400">
                    {activeResult.board_detection.detection_note}
                  </p>
                </div>

                {/* Processed Board Image / Teacher Mask / Equation Crop Switcher */}
                <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-3">
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-1">
                      <button
                        type="button"
                        onClick={() => setRightPaneMode("processed")}
                        className={`rounded-md border px-2 py-0.5 text-[11px] font-medium ${
                          rightPaneMode === "processed"
                            ? "border-cyan-400/50 bg-cyan-500/20 text-cyan-100"
                            : "border-slate-700 bg-slate-950 text-slate-300"
                        }`}
                      >
                        Cleaned Board
                      </button>
                      {activeResult.mask_image_url && (
                        <button
                          type="button"
                          onClick={() => setRightPaneMode("mask")}
                          className={`rounded-md border px-2 py-0.5 text-[11px] font-medium ${
                            rightPaneMode === "mask"
                              ? "border-amber-400/50 bg-amber-500/20 text-amber-100"
                              : "border-slate-700 bg-slate-950 text-slate-300"
                          }`}
                        >
                          Teacher Mask
                        </button>
                      )}
                      {activeResult.equation_crop_url && (
                        <button
                          type="button"
                          onClick={() => setRightPaneMode("equation")}
                          className={`rounded-md border px-2 py-0.5 text-[11px] font-medium ${
                            rightPaneMode === "equation"
                              ? "border-violet-400/50 bg-violet-500/20 text-violet-100"
                              : "border-slate-700 bg-slate-950 text-slate-300"
                          }`}
                        >
                          Equation Fallback
                        </button>
                      )}
                    </div>
                    <span className="text-slate-400">
                      {rightPaneMode === "processed" && activeResult.preprocessing
                        ? `${activeResult.preprocessing.selected_variant} · ${activeResult.preprocessing.processed_width}x${activeResult.preprocessing.processed_height}`
                        : rightPaneMode === "mask"
                        ? `Occlusion: ${((activeResult.board_detection.occlusion_ratio ?? 0) * 100).toFixed(1)}%`
                        : "Original Cropped Equation"}
                    </span>
                  </div>

                  <div className="max-h-[420px] overflow-auto rounded-lg border border-slate-800 bg-black p-1">
                    {rightPaneMode === "mask" && activeResult.mask_image_url ? (
                      <div
                        className="relative mx-auto inline-block"
                        style={{ width: `${zoomPercent}%`, minWidth: "100%" }}
                      >
                        <OcrThumbnailImage
                          relativeUrl={activeResult.mask_image_url}
                          alt={`Occlusion mask ${activeResult.sequence_number}`}
                          className="block h-auto w-full rounded"
                        />
                      </div>
                    ) : rightPaneMode === "equation" && activeResult.equation_crop_url ? (
                      <div
                        className="relative mx-auto inline-block"
                        style={{ width: `${zoomPercent}%`, minWidth: "100%" }}
                      >
                        <OcrThumbnailImage
                          relativeUrl={activeResult.equation_crop_url}
                          alt={`Equation crop ${activeResult.sequence_number}`}
                          className="block h-auto w-full rounded"
                        />
                      </div>
                    ) : activeResult.processed_image_url ? (
                      <div
                        className="relative mx-auto inline-block"
                        style={{ width: `${zoomPercent}%`, minWidth: "100%" }}
                      >
                        <OcrThumbnailImage
                          relativeUrl={activeResult.processed_image_url}
                          alt={`Processed board ${activeResult.sequence_number}`}
                          className="block h-auto w-full rounded"
                        />
                        {showOverlays &&
                          activeResult.preprocessing &&
                          activeResult.bounding_boxes.length > 0 && (
                            <svg
                              viewBox={`0 0 ${activeResult.preprocessing.processed_width} ${activeResult.preprocessing.processed_height}`}
                              className="pointer-events-none absolute inset-0 h-full w-full"
                            >
                              {activeResult.bounding_boxes.map((box, idx) => (
                                <rect
                                  key={`${activeResult.frame_id}-box-${idx}`}
                                  x={box.x}
                                  y={box.y}
                                  width={box.width}
                                  height={box.height}
                                  fill="rgba(34, 211, 238, 0.08)"
                                  stroke={
                                    box.confidence >= 80
                                      ? "#34d399"
                                      : "#fbbf24"
                                  }
                                  strokeWidth={2}
                                >
                                  <title>{`${box.text} (${box.confidence.toFixed(
                                    0
                                  )}%)`}</title>
                                </rect>
                              ))}
                            </svg>
                          )}
                      </div>
                    ) : (
                      <div className="flex h-48 items-center justify-center text-xs text-slate-400">
                        No processed board image saved for this frame.
                      </div>
                    )}
                  </div>
                  <p className="mt-2 text-[11px] text-slate-400">
                    Detected {activeResult.bounding_boxes.length} word boxes ·
                    Language: {activeResult.detected_language} · Duration:{" "}
                    {activeResult.processing_duration_ms} ms
                  </p>
                </div>
              </div>

              {/* Manual Board Region Adjustment Panel */}
              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-xs font-semibold text-white">
                    <Crop className="h-4 w-4 text-amber-400" />
                    <span>Manual Board Region &amp; Review Actions</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={actionBusy}
                      onClick={() => setEditingRegion((v) => !v)}
                      className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium ${
                        editingRegion
                          ? "border-amber-400/50 bg-amber-500/20 text-amber-100"
                          : "border-slate-700 bg-slate-950 text-slate-200 hover:border-amber-400/40"
                      }`}
                    >
                      <Crop className="h-3.5 w-3.5" />
                      <span>
                        {editingRegion
                          ? "Cancel Region Edit"
                          : "Adjust Board Region"}
                      </span>
                    </button>
                    <button
                      type="button"
                      disabled={actionBusy}
                      onClick={() => void handleToggleReview(activeResult)}
                      className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium ${
                        activeResult.review_required
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-100 hover:bg-emerald-500/25"
                          : "border-rose-500/40 bg-rose-500/15 text-rose-100 hover:bg-rose-500/25"
                      }`}
                    >
                      <Flag className="h-3.5 w-3.5" />
                      <span>
                        {activeResult.review_required
                          ? "Clear Review Flag"
                          : "Mark Review Required"}
                      </span>
                    </button>
                    <button
                      type="button"
                      disabled={actionBusy}
                      onClick={() => void handleRetrySingleFrame(activeResult)}
                      className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-xs font-medium text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-50"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>Retry Frame OCR</span>
                    </button>
                  </div>
                </div>

                {editingRegion && (
                  <div className="mt-3 space-y-3 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3">
                    <p className="text-xs text-amber-100">
                      Drag directly across the Original Frame image above, or
                      adjust normalized coordinates (0.00 to 1.00):
                    </p>
                    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                      {(
                        [
                          ["norm_x", "Left (X)"],
                          ["norm_y", "Top (Y)"],
                          ["norm_width", "Width"],
                          ["norm_height", "Height"],
                        ] as const
                      ).map(([field, label]) => (
                        <label key={field} className="block text-xs">
                          <span className="text-slate-300">{label}</span>
                          <input
                            type="number"
                            min={0}
                            max={1}
                            step={0.01}
                            value={regionDraft[field]}
                            onChange={(e) =>
                              setRegionDraft((prev) => ({
                                ...prev,
                                [field]: Number(e.target.value),
                              }))
                            }
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-white"
                          />
                        </label>
                      ))}
                    </div>
                    <label className="inline-flex items-center gap-2 text-xs text-slate-200 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={applyRegionToVideo}
                        onChange={(e) => setApplyRegionToVideo(e.target.checked)}
                        className="rounded border-slate-600 bg-slate-900"
                      />
                      <span>Save as reusable video-level board region</span>
                    </label>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={actionBusy}
                        onClick={() =>
                          void handleApplyManualRegion(activeResult)
                        }
                        className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/50 bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500/35 disabled:opacity-50"
                      >
                        {actionBusy ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <CheckCircle2 className="h-3.5 w-3.5" />
                        )}
                        <span>Apply Region &amp; Re-OCR Frame</span>
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          setRegionDraft({
                            norm_x: 0,
                            norm_y: 0,
                            norm_width: 1,
                            norm_height: 1,
                          })
                        }
                        className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:text-white"
                      >
                        Use Full Frame
                      </button>
                    </div>
                  </div>
                )}

                {/* Extracted Text, Editable Correction & Before/After Comparison */}
                <div className="mt-4">
                  <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-semibold text-slate-200">
                        {activeResult.has_manual_correction
                          ? "Corrected Board Text (Manual Edit Saved)"
                          : "Validated Board Text (Noise-Filtered · Verbatim)"}
                      </span>
                      {(activeResult.removed_noise_tokens?.length ?? 0) > 0 && (
                        <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-200">
                          -{activeResult.removed_noise_tokens?.length} noise token
                          {(activeResult.removed_noise_tokens?.length ?? 0) === 1 ? "" : "s"}
                        </span>
                      )}
                      {activeResult.review_category && (
                        <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] font-medium text-cyan-200">
                          {activeResult.review_category.replaceAll("_", " ")}
                        </span>
                      )}
                      {activeResult.is_duplicate_text_state && (
                        <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                          Repeated state ({((activeResult.temporal_similarity_score ?? 0) * 100).toFixed(0)}% sim)
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {activeResult.baseline_raw_text !== null &&
                        activeResult.baseline_raw_text !== undefined && (
                          <button
                            type="button"
                            onClick={() => setShowBaselineCompare((v) => !v)}
                            className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs ${
                              showBaselineCompare
                                ? "border-violet-400/50 bg-violet-500/20 text-violet-100"
                                : "border-slate-700 bg-slate-950 text-slate-300 hover:text-white"
                            }`}
                          >
                            <GitCompare className="h-3.5 w-3.5" />
                            <span>
                              Compare Baseline (
                              {(activeResult.baseline_ocr_confidence ?? 0).toFixed(1)}% {"->"}{" "}
                              {activeResult.ocr_confidence.toFixed(1)}%)
                            </span>
                          </button>
                        )}
                      <button
                        type="button"
                        onClick={() => setShowRawAudit((v) => !v)}
                        className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs ${
                          showRawAudit
                            ? "border-amber-400/50 bg-amber-500/20 text-amber-100"
                            : "border-slate-700 bg-slate-950 text-slate-300 hover:text-white"
                        }`}
                      >
                        <Eye className="h-3.5 w-3.5" />
                        <span>{showRawAudit ? "Hide Raw Audit" : "Raw Audit"}</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingText((v) => !v)}
                        className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs ${
                          editingText
                            ? "border-emerald-400/50 bg-emerald-500/20 text-emerald-100"
                            : "border-slate-700 bg-slate-950 text-slate-200 hover:border-emerald-500/40"
                        }`}
                      >
                        <Pencil className="h-3.5 w-3.5" />
                        <span>{editingText ? "Cancel Edit" : "Edit Text"}</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleCopyText(activeResult)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-200 hover:border-cyan-500/40"
                      >
                        {copiedFrameId === activeResult.frame_id ? (
                          <>
                            <Check className="h-3.5 w-3.5 text-emerald-400" />
                            <span className="text-emerald-200">Copied</span>
                          </>
                        ) : (
                          <>
                            <Copy className="h-3.5 w-3.5" />
                            <span>Copy Text</span>
                          </>
                        )}
                      </button>
                    </div>
                  </div>

                  {editingText ? (
                    <div className="space-y-2 rounded-lg border border-emerald-500/35 bg-emerald-500/5 p-3">
                      <textarea
                        rows={6}
                        value={correctionDraft}
                        onChange={(e) => setCorrectionDraft(e.target.value)}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 font-mono text-xs leading-relaxed text-white focus:border-emerald-500 focus:outline-none"
                      />
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="text"
                          value={correctionNote}
                          onChange={(e) => setCorrectionNote(e.target.value)}
                          placeholder="Optional correction note..."
                          className="min-w-[200px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
                        />
                        <button
                          type="button"
                          disabled={actionBusy}
                          onClick={() => void handleSaveCorrection(activeResult)}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/50 bg-emerald-500/25 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500/35 disabled:opacity-50"
                        >
                          <Save className="h-3.5 w-3.5" />
                          <span>Save Correction</span>
                        </button>
                      </div>
                    </div>
                  ) : (
                    <pre className="max-h-56 overflow-auto whitespace-pre-wrap rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-xs leading-relaxed text-slate-100">
                      {activeResult.has_manual_correction && activeResult.corrected_text != null
                        ? activeResult.corrected_text
                        : activeResult.validated_text !== undefined
                        ? activeResult.validated_text ||
                          "[No validated board text after noise filtering]"
                        : activeResult.raw_text
                        ? activeResult.raw_text
                        : "[No text recognized by OCR engine on this frame]"}
                    </pre>
                  )}

                  {showRawAudit && (
                    <div className="mt-2 space-y-2 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[11px] font-semibold text-amber-200">
                          Original Raw OCR Output (Audit Trail ·{" "}
                          {(
                            activeResult.raw_ocr_confidence ??
                            activeResult.ocr_confidence
                          ).toFixed(1)}
                          %)
                        </span>
                        {activeResult.noise_filter_summary && (
                          <span className="text-[10px] text-amber-100/80">
                            {activeResult.noise_filter_summary}
                          </span>
                        )}
                      </div>
                      <pre className="max-h-36 overflow-auto whitespace-pre-wrap rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[11px] text-slate-300">
                        {activeResult.raw_text || "[Empty raw OCR output]"}
                      </pre>
                      {(activeResult.removed_noise_tokens?.length ?? 0) > 0 && (
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {activeResult.removed_noise_tokens!.map((tok, tIdx) => (
                            <span
                              key={`${tok.text}-${tIdx}`}
                              title={`Reason: ${tok.reason} | Conf: ${tok.confidence.toFixed(1)}% | Pos: (${tok.norm_x.toFixed(2)}, ${tok.norm_y.toFixed(2)})`}
                              className="rounded border border-rose-500/30 bg-rose-500/10 px-1.5 py-0.5 font-mono text-[10px] text-rose-200"
                            >
                              {tok.text} ({tok.reason}, {tok.confidence.toFixed(0)}%)
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {showBaselineCompare &&
                    activeResult.baseline_raw_text !== null &&
                    activeResult.baseline_raw_text !== undefined && (
                      <div className="mt-2 grid grid-cols-1 gap-2 rounded-lg border border-violet-500/30 bg-violet-500/5 p-3 md:grid-cols-2">
                        <div>
                          <p className="mb-1 text-[11px] font-semibold text-violet-200">
                            Before (Phase 5 Baseline · {(activeResult.baseline_ocr_confidence ?? 0).toFixed(1)}%)
                          </p>
                          <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[11px] text-slate-300">
                            {activeResult.baseline_raw_text || "[Empty]"}
                          </pre>
                        </div>
                        <div>
                          <p className="mb-1 text-[11px] font-semibold text-cyan-200">
                            After (Phase 5.1 Optimized · {activeResult.ocr_confidence.toFixed(1)}%)
                          </p>
                          <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded border border-slate-800 bg-slate-950 p-2 font-mono text-[11px] text-slate-100">
                            {activeResult.validated_text ?? activeResult.raw_text ?? "[Empty]"}
                          </pre>
                        </div>
                      </div>
                    )}

                  {activeResult.review_reasons.length > 0 && (
                    <div className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-100">
                      <span className="font-semibold">Review notes: </span>
                      {activeResult.review_reasons.join(" · ")}
                    </div>
                  )}
                  {activeResult.error_detail && (
                    <div className="mt-2 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-100">
                      <span className="font-semibold">Error: </span>
                      {activeResult.error_detail}
                    </div>
                  )}
                </div>
              </div>
            </div>
          ) : (
            /* Results Grid View */
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {results.map((item, idx) => (
                <div
                  key={item.frame_id}
                  className="flex flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-900/70 transition-colors hover:border-cyan-500/40"
                >
                  <div
                    onClick={() => selectResultIndex(idx)}
                    className="grid cursor-pointer grid-cols-2 gap-0.5 bg-slate-950"
                    title="Click to compare side-by-side"
                  >
                    <div className="relative aspect-video overflow-hidden bg-black">
                      <OcrThumbnailImage
                        relativeUrl={item.thumbnail_url}
                        alt={`Frame ${item.sequence_number} original`}
                        className="h-full w-full object-cover"
                      />
                      <span className="absolute bottom-1 left-1 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] text-white">
                        Original
                      </span>
                    </div>
                    <div className="relative aspect-video overflow-hidden bg-black">
                      {item.processed_image_url ? (
                        <OcrThumbnailImage
                          relativeUrl={item.processed_image_url}
                          alt={`Frame ${item.sequence_number} processed`}
                          className="h-full w-full object-contain"
                        />
                      ) : (
                        <div className="flex h-full items-center justify-center text-[11px] text-slate-500">
                          N/A
                        </div>
                      )}
                      <span className="absolute bottom-1 left-1 rounded bg-black/75 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200">
                        Processed
                      </span>
                    </div>
                  </div>

                  <div className="flex flex-1 flex-col justify-between p-3">
                    <div>
                      <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs">
                        <span className="font-mono font-semibold text-white">
                          #{item.sequence_number} · {item.formatted_timestamp}
                        </span>
                        <span
                          className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${statusBadgeStyle(
                            item.processing_status
                          )}`}
                        >
                          {statusLabel(item.processing_status)} (
                          {item.ocr_confidence.toFixed(0)}%)
                        </span>
                      </div>

                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[10px] text-slate-400">
                        <span>{item.board_detection.surface_type}</span>
                        <span>·</span>
                        <span>{item.detected_language}</span>
                        {item.review_required && (
                          <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-rose-200">
                            Review
                          </span>
                        )}
                        {item.has_manual_correction && (
                          <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-emerald-200">
                            Edited
                          </span>
                        )}
                        {item.math_review_required && (
                          <span className="rounded bg-violet-500/20 px-1.5 py-0.5 text-violet-200">
                            Math
                          </span>
                        )}
                        {item.mask_image_url && (
                          <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-amber-200">
                            Masked
                          </span>
                        )}
                        {(item.removed_noise_tokens?.length ?? 0) > 0 && (
                          <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-emerald-200">
                            -{item.removed_noise_tokens?.length} noise
                          </span>
                        )}
                      </div>

                      <p className="mt-2 line-clamp-3 min-h-[48px] rounded border border-slate-800 bg-slate-950/90 p-2 font-mono text-[11px] text-slate-200">
                        {item.has_manual_correction && item.corrected_text != null
                          ? item.corrected_text
                          : item.validated_text !== undefined
                          ? item.validated_text || "[No validated text]"
                          : item.raw_text
                          ? item.raw_text
                          : "[No text recognized]"}
                      </p>
                    </div>

                    <div className="mt-3 flex items-center justify-between gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => selectResultIndex(idx)}
                        className="inline-flex items-center gap-1 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-medium text-cyan-100 hover:bg-cyan-500/25"
                      >
                        <Eye className="h-3 w-3" />
                        <span>Inspect &amp; Edit Region</span>
                      </button>

                      <button
                        type="button"
                        onClick={() => void handleCopyText(item)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-300 hover:text-white"
                      >
                        {copiedFrameId === item.frame_id ? (
                          <Check className="h-3 w-3 text-emerald-400" />
                        ) : (
                          <Copy className="h-3 w-3" />
                        )}
                        <span>
                          {copiedFrameId === item.frame_id ? "Copied" : "Copy"}
                        </span>
                      </button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Pagination Footer */}
        {!activeResult && totalPages > 1 && (
          <div className="flex items-center justify-between border-t border-slate-800 bg-slate-900/70 px-5 py-3 text-xs text-slate-300">
            <span>
              Page {page} of {totalPages} ({total} total results)
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1 text-xs disabled:opacity-40"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
                <span>Previous</span>
              </button>
              <button
                type="button"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1 text-xs disabled:opacity-40"
              >
                <span>Next</span>
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
