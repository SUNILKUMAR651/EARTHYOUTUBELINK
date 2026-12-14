"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  Film,
  Loader2,
  RefreshCw,
  X,
} from "lucide-react";
import { FrameCard } from "@/components/FrameCard";
import { FrameExtractionSummary } from "@/components/FrameExtractionSummary";
import { FrameFilters } from "@/components/FrameFilters";
import { FrameViewer } from "@/components/FrameViewer";
import {
  ApiError,
  getFrameReviewSelections,
  listExtractedFrames,
  updateFrameReviewSelections,
} from "@/lib/api";
import type {
  ExtractedFrameMetadata,
  ExtractionSummary,
  FrameEventFilter,
  FrameReviewSelection,
  FrameSortOption,
  ProjectDraft,
} from "@/types/project";

interface FrameGalleryProps {
  open: boolean;
  project: ProjectDraft;
  onClose: () => void;
  onReExtract: () => void;
}

export function FrameGallery({
  open,
  project,
  onClose,
  onReExtract,
}: FrameGalleryProps) {
  const videoId = project.backendVideoId ?? "";

  const [frames, setFrames] = useState<ExtractedFrameMetadata[]>([]);
  const [summary, setSummary] = useState<ExtractionSummary | null>(null);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [eventFilter, setEventFilter] = useState<FrameEventFilter>("all");
  const [sortBy, setSortBy] = useState<FrameSortOption>("timestamp_asc");

  const [review, setReview] = useState<FrameReviewSelection>({
    video_id: videoId,
    selected_frame_ids: [],
    important_frame_ids: [],
    needs_review_frame_ids: [],
  });

  const [loadedKey, setLoadedKey] = useState<string>("");
  const [refreshTick, setRefreshTick] = useState(0);
  const [isSavingReview, setIsSavingReview] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [viewerFrameId, setViewerFrameId] = useState<string | null>(null);

  const requestKey = open && videoId ? `${videoId}:${page}:${sortBy}:${eventFilter}:${refreshTick}` : "";
  const isLoading = Boolean(requestKey) && loadedKey !== requestKey;

  useEffect(() => {
    if (!requestKey || !videoId) return;
    const controller = new AbortController();
    Promise.allSettled([
      listExtractedFrames(videoId, {
        page,
        pageSize: 24,
        sortBy,
        eventFilter,
        signal: controller.signal,
      }),
      getFrameReviewSelections(videoId, controller.signal),
    ])
      .then(([framesOutcome, reviewOutcome]) => {
        if (controller.signal.aborted) return;

        if (framesOutcome.status === "rejected") {
          const error = framesOutcome.reason;
          setErrorMessage(
            error instanceof ApiError
              ? `Failed to load extracted frames (HTTP ${error.statusCode}): ${error.message}`
              : "Unable to load extracted frames from FastAPI backend."
          );
          setLoadedKey(requestKey);
          return;
        }

        const framesRes = framesOutcome.value;
        setFrames(framesRes.frames);
        setSummary(framesRes.summary ?? null);
        setTotal(framesRes.total);
        setTotalPages(framesRes.total_pages);
        if (reviewOutcome.status === "fulfilled") {
          setReview(reviewOutcome.value);
        }
        setErrorMessage(null);
        setLoadedKey(requestKey);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setErrorMessage(
          error instanceof ApiError
            ? `Failed to load extracted frames (HTTP ${error.statusCode}): ${error.message}`
            : "Unable to load extracted frames from FastAPI backend."
        );
        setLoadedKey(requestKey);
      });
    return () => controller.abort();
  }, [requestKey, videoId, page, sortBy, eventFilter]);

  const handleRefresh = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    if (!open || viewerFrameId) return;
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [open, viewerFrameId, onClose]);

  const selectedSet = useMemo(
    () => new Set(review.selected_frame_ids),
    [review.selected_frame_ids]
  );
  const importantSet = useMemo(
    () => new Set(review.important_frame_ids),
    [review.important_frame_ids]
  );
  const needsReviewSet = useMemo(
    () => new Set(review.needs_review_frame_ids),
    [review.needs_review_frame_ids]
  );

  const persistReview = async (next: FrameReviewSelection) => {
    setReview(next);
    setIsSavingReview(true);
    try {
      const saved = await updateFrameReviewSelections(videoId, {
        selected_frame_ids: next.selected_frame_ids,
        important_frame_ids: next.important_frame_ids,
        needs_review_frame_ids: next.needs_review_frame_ids,
      });
      setReview(saved);
    } catch {
      // Keep local state visible; next reload syncs
    } finally {
      setIsSavingReview(false);
    }
  };

  const toggleInList = (list: string[], id: string): string[] =>
    list.includes(id) ? list.filter((item) => item !== id) : [...list, id];

  const handleToggleSelect = (frameId: string) => {
    void persistReview({
      ...review,
      selected_frame_ids: toggleInList(review.selected_frame_ids, frameId),
    });
  };

  const handleToggleImportant = (frameId: string) => {
    void persistReview({
      ...review,
      important_frame_ids: toggleInList(review.important_frame_ids, frameId),
    });
  };

  const handleToggleNeedsReview = (frameId: string) => {
    void persistReview({
      ...review,
      needs_review_frame_ids: toggleInList(review.needs_review_frame_ids, frameId),
    });
  };

  const handleSelectAllVisible = () => {
    const combined = new Set(review.selected_frame_ids);
    frames.forEach((f) => combined.add(f.frame_id));
    void persistReview({
      ...review,
      selected_frame_ids: Array.from(combined),
    });
  };

  const handleDeselectAllVisible = () => {
    const visibleIds = new Set(frames.map((f) => f.frame_id));
    void persistReview({
      ...review,
      selected_frame_ids: review.selected_frame_ids.filter(
        (id) => !visibleIds.has(id)
      ),
    });
  };

  if (!open || !videoId) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex flex-col bg-[#060914]/95 backdrop-blur-md"
      role="dialog"
      aria-modal="true"
      aria-label={`Extracted Frame Gallery for ${project.title}`}
    >
      {/* Header */}
      <header className="border-b border-slate-800 bg-[#090e1d] px-4 py-3.5 sm:px-6">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-violet-300">
              <Film className="h-3.5 w-3.5 text-violet-400" />
              <span>Phase 4 · Extracted Frame Gallery</span>
            </div>
            <h2 className="truncate text-lg font-semibold text-white">
              {project.title}{" "}
              <span className="text-xs font-normal text-slate-400">
                ({total} frames matching filter)
              </span>
            </h2>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleRefresh}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:text-white"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span>Refresh</span>
            </button>
            <button
              type="button"
              onClick={onReExtract}
              className="rounded-xl border border-violet-500/40 bg-violet-600/20 px-3 py-1.5 text-xs font-medium text-violet-100 hover:bg-violet-600/30"
            >
              Re-Extract Frames
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close frame gallery"
              className="rounded-xl border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:text-white"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>
      </header>

      {/* Scrollable Body */}
      <div className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
        <div className="mx-auto max-w-7xl space-y-5">
          {summary && <FrameExtractionSummary summary={summary} />}

          <FrameFilters
            eventFilter={eventFilter}
            onChangeEventFilter={(next) => {
              setPage(1);
              setEventFilter(next);
            }}
            sortBy={sortBy}
            onChangeSortBy={(next) => {
              setPage(1);
              setSortBy(next);
            }}
            selectedCount={review.selected_frame_ids.length}
            importantCount={review.important_frame_ids.length}
            needsReviewCount={review.needs_review_frame_ids.length}
            visibleCount={frames.length}
            onSelectAllVisible={handleSelectAllVisible}
            onDeselectAllVisible={handleDeselectAllVisible}
            isSavingReview={isSavingReview}
          />

          {isLoading ? (
            <div className="flex flex-col items-center justify-center rounded-2xl border border-slate-800 bg-[#0b1122] py-16 text-slate-300">
              <Loader2 className="h-7 w-7 animate-spin text-violet-400" />
              <p className="mt-3 text-sm">Loading extracted frames...</p>
            </div>
          ) : errorMessage ? (
            <div
              role="alert"
              className="rounded-2xl border border-rose-500/40 bg-rose-500/10 p-6 text-center space-y-3"
            >
              <div className="mx-auto flex h-10 w-10 items-center justify-center rounded-full bg-rose-500/20 text-rose-300">
                <AlertCircle className="h-5 w-5" />
              </div>
              <p className="text-sm font-semibold text-rose-100">
                {errorMessage}
              </p>
              <p className="text-xs text-rose-200/80">
                Ensure the FastAPI backend is running on port 8000 and accessible, then retry.
              </p>
              <button
                type="button"
                onClick={handleRefresh}
                className="inline-flex items-center gap-1.5 rounded-xl border border-rose-400/40 bg-rose-500/20 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-500/30"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                <span>Retry Loading Frames</span>
              </button>
            </div>
          ) : frames.length === 0 && summary === null && eventFilter === "all" ? (
            <div className="rounded-2xl border border-dashed border-slate-700 bg-[#0b1122] p-12 text-center space-y-3">
              <p className="text-sm font-semibold text-white">
                No frames have been extracted for this video yet
              </p>
              <p className="text-xs text-slate-400">
                Run intelligent frame extraction to generate chronological board frames and thumbnails.
              </p>
              <button
                type="button"
                onClick={onReExtract}
                className="rounded-xl border border-violet-500/40 bg-violet-600/20 px-4 py-2 text-xs font-semibold text-violet-100 hover:bg-violet-600/30"
              >
                Start Frame Extraction
              </button>
            </div>
          ) : frames.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-700 bg-[#0b1122] p-12 text-center space-y-3">
              <p className="text-sm font-semibold text-white">
                No frames match the current filter
              </p>
              <p className="text-xs text-slate-400">
                Switch back to &ldquo;All frames&rdquo; to view all extracted frames.
              </p>
              {eventFilter !== "all" && (
                <button
                  type="button"
                  onClick={() => {
                    setPage(1);
                    setEventFilter("all");
                  }}
                  className="rounded-xl border border-violet-500/40 bg-violet-600/20 px-4 py-2 text-xs font-semibold text-violet-100 hover:bg-violet-600/30"
                >
                  Show All Frames
                </button>
              )}
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-4">
              {frames.map((frame) => (
                <FrameCard
                  key={frame.frame_id}
                  frame={frame}
                  isSelected={selectedSet.has(frame.frame_id)}
                  isImportant={importantSet.has(frame.frame_id)}
                  isNeedsReview={needsReviewSet.has(frame.frame_id)}
                  onToggleSelect={handleToggleSelect}
                  onToggleImportant={handleToggleImportant}
                  onToggleNeedsReview={handleToggleNeedsReview}
                  onOpenViewer={(f) => setViewerFrameId(f.frame_id)}
                />
              ))}
            </div>
          )}

          {/* Pagination */}
          {totalPages > 1 && (
            <div className="flex items-center justify-between rounded-xl border border-slate-800 bg-[#0b1122] px-4 py-3 text-xs">
              <span className="text-slate-400">
                Page <strong className="text-white">{page}</strong> of{" "}
                <strong className="text-white">{totalPages}</strong> ({total} total)
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.max(1, p - 1))}
                  disabled={page <= 1}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-200 disabled:opacity-40"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                  <span>Previous</span>
                </button>
                <button
                  type="button"
                  onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  disabled={page >= totalPages}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-200 disabled:opacity-40"
                >
                  <span>Next</span>
                  <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Full-Screen Frame Viewer */}
      <FrameViewer
        frames={frames}
        activeFrameId={viewerFrameId}
        selectedSet={selectedSet}
        importantSet={importantSet}
        needsReviewSet={needsReviewSet}
        onClose={() => setViewerFrameId(null)}
        onSelectActiveFrame={(fid) => setViewerFrameId(fid)}
        onToggleSelect={handleToggleSelect}
        onToggleImportant={handleToggleImportant}
        onToggleNeedsReview={handleToggleNeedsReview}
      />
    </div>
  );
}
