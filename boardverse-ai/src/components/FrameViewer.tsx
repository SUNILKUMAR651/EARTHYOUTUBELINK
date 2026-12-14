"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  ChevronLeft,
  ChevronRight,
  Download,
  ImageOff,
  Maximize,
  Star,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { FrameQualityIndicator } from "@/components/FrameQualityIndicator";
import { resolveBackendAssetUrl, resolveProxyAssetUrl } from "@/lib/api";
import { formatFileSize } from "@/lib/validation";
import type { ExtractedFrameMetadata } from "@/types/project";

interface FrameViewerProps {
  frames: ExtractedFrameMetadata[];
  activeFrameId: string | null;
  selectedSet: Set<string>;
  importantSet: Set<string>;
  needsReviewSet: Set<string>;
  onClose: () => void;
  onSelectActiveFrame: (frameId: string) => void;
  onToggleSelect: (frameId: string) => void;
  onToggleImportant: (frameId: string) => void;
  onToggleNeedsReview: (frameId: string) => void;
}

export function FrameViewer({
  frames,
  activeFrameId,
  selectedSet,
  importantSet,
  needsReviewSet,
  onClose,
  onSelectActiveFrame,
  onToggleSelect,
  onToggleImportant,
  onToggleNeedsReview,
}: FrameViewerProps) {
  const [zoomState, setZoomState] = useState<{
    frameId: string | null;
    value: number;
  }>({ frameId: null, value: 1 });
  const [imgAttempt, setImgAttempt] = useState<{
    url: string;
    stage: "primary" | "proxy" | "failed";
  }>({ url: "", stage: "primary" });

  const zoom = zoomState.frameId === activeFrameId ? zoomState.value : 1;
  const updateZoom = (updater: number | ((prev: number) => number)) => {
    setZoomState((prev) => {
      const current = prev.frameId === activeFrameId ? prev.value : 1;
      const next = typeof updater === "function" ? updater(current) : updater;
      return { frameId: activeFrameId, value: next };
    });
  };

  const currentIndex = frames.findIndex((f) => f.frame_id === activeFrameId);
  const frame = currentIndex >= 0 ? frames[currentIndex] : null;
  const hasPrev = currentIndex > 0;
  const hasNext = currentIndex >= 0 && currentIndex < frames.length - 1;

  useEffect(() => {
    if (!frame) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      } else if (e.key === "ArrowLeft" && hasPrev) {
        onSelectActiveFrame(frames[currentIndex - 1].frame_id);
      } else if (e.key === "ArrowRight" && hasNext) {
        onSelectActiveFrame(frames[currentIndex + 1].frame_id);
      } else if (e.key === "+" || e.key === "=") {
        updateZoom((z) => Math.min(4, Number((z + 0.25).toFixed(2))));
      } else if (e.key === "-") {
        updateZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))));
      } else if (e.key === "0") {
        updateZoom(1);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  });

  if (!frame) return null;

  const primaryImageUrl = resolveBackendAssetUrl(frame.image_url);
  const proxyImageUrl = resolveProxyAssetUrl(frame.image_url);
  const activeImgStage =
    imgAttempt.url === frame.image_url ? imgAttempt.stage : "primary";
  const fullImageUrl =
    activeImgStage === "proxy" ? proxyImageUrl : primaryImageUrl;
  const isSelected = selectedSet.has(frame.frame_id);
  const isImportant = importantSet.has(frame.frame_id);
  const isNeedsReview = needsReviewSet.has(frame.frame_id);

  return (
    <div
      className="fixed inset-0 z-[60] flex flex-col bg-black/95 backdrop-blur-md"
      role="dialog"
      aria-modal="true"
      aria-label={`Full-screen viewer for frame #${frame.sequence_number}`}
    >
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-[#080d1b] px-4 py-3 text-xs">
        <div className="flex items-center gap-3">
          <span className="rounded-lg bg-violet-600/25 border border-violet-500/40 px-2.5 py-1 font-mono font-semibold text-violet-200">
            Frame #{frame.sequence_number} ({currentIndex + 1}/{frames.length})
          </span>
          <span className="font-mono text-sm font-semibold text-white">
            {frame.formatted_timestamp}
          </span>
          <span className="hidden sm:inline text-slate-400">
            {frame.width}×{frame.height} · {frame.image_format.toUpperCase()} ·{" "}
            {formatFileSize(frame.image_size_bytes)}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() =>
              updateZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))
            }
            aria-label="Zoom out"
            className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-200 hover:text-white"
          >
            <ZoomOut className="h-4 w-4" />
          </button>
          <span className="w-12 text-center font-mono text-slate-200">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            onClick={() =>
              updateZoom((z) => Math.min(4, Number((z + 0.25).toFixed(2))))
            }
            aria-label="Zoom in"
            className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-200 hover:text-white"
          >
            <ZoomIn className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => updateZoom(1)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-slate-200 hover:text-white"
          >
            <Maximize className="h-3.5 w-3.5" />
            <span>Fit</span>
          </button>

          <a
            href={fullImageUrl}
            download={`frame_${frame.sequence_number}_${frame.formatted_timestamp.replace(/[:.]/g, "-")}.${frame.image_format}`}
            className="inline-flex items-center gap-1.5 rounded-lg border border-blue-500/40 bg-blue-600/20 px-3 py-1.5 font-medium text-blue-100 hover:bg-blue-600/30"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Download Original</span>
          </a>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close full-screen viewer"
            className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* Main Content Area */}
      <div className="flex flex-1 flex-col overflow-hidden lg:flex-row">
        {/* Image Canvas */}
        <div className="relative flex-1 overflow-auto bg-[#050811] flex items-center justify-center p-4">
          {hasPrev && (
            <button
              type="button"
              onClick={() =>
                onSelectActiveFrame(frames[currentIndex - 1].frame_id)
              }
              aria-label="Previous frame"
              className="fixed left-4 top-1/2 z-10 -translate-y-1/2 rounded-full border border-slate-700 bg-black/80 p-2.5 text-white hover:border-violet-400"
            >
              <ChevronLeft className="h-5 w-5" />
            </button>
          )}

          {activeImgStage === "failed" ? (
            <div className="flex flex-col items-center justify-center gap-2 text-slate-300 text-xs">
              <ImageOff className="h-8 w-8 text-rose-400" />
              <p>Full-resolution frame image could not be loaded from backend.</p>
            </div>
          ) : (
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              src={fullImageUrl}
              alt={`Full-resolution frame #${frame.sequence_number}`}
              onError={() => {
                if (activeImgStage === "primary" && proxyImageUrl !== primaryImageUrl) {
                  setImgAttempt({ url: frame.image_url, stage: "proxy" });
                } else {
                  setImgAttempt({ url: frame.image_url, stage: "failed" });
                }
              }}
              style={{
                transform: `scale(${zoom})`,
                transformOrigin: "center center",
              }}
              className="max-h-[82vh] max-w-full object-contain transition-transform duration-150 select-none"
            />
          )}

          {hasNext && (
            <button
              type="button"
              onClick={() =>
                onSelectActiveFrame(frames[currentIndex + 1].frame_id)
              }
              aria-label="Next frame"
              className="fixed right-4 lg:right-84 top-1/2 z-10 -translate-y-1/2 rounded-full border border-slate-700 bg-black/80 p-2.5 text-white hover:border-violet-400"
            >
              <ChevronRight className="h-5 w-5" />
            </button>
          )}
        </div>

        {/* Metadata Sidebar */}
        <aside className="w-full shrink-0 border-t border-slate-800 bg-[#0b1122] p-4 text-xs space-y-4 overflow-y-auto lg:w-80 lg:border-t-0 lg:border-l">
          <div className="space-y-1">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Selection Reason
            </p>
            <p className="text-slate-100 leading-relaxed">
              {frame.selection_reason}
            </p>
          </div>

          <div className="grid grid-cols-2 gap-2 rounded-xl border border-slate-800 bg-[#080d1b] p-3">
            <div>
              <span className="text-slate-400">Event:</span>
              <p className="font-medium text-violet-200">
                {frame.candidate_event_type}
              </p>
            </div>
            <div>
              <span className="text-slate-400">Timestamp:</span>
              <p className="font-mono text-white">
                {frame.timestamp_seconds.toFixed(3)}s
              </p>
            </div>
            <div>
              <span className="text-slate-400">Visual Change:</span>
              <p className="font-medium text-white">
                {(frame.visual_change_score * 100).toFixed(2)}%
              </p>
            </div>
            <div>
              <span className="text-slate-400">Localized Change:</span>
              <p className="font-medium text-white">
                {(frame.localized_change_score * 100).toFixed(2)}%
              </p>
            </div>
            {frame.ssim_with_previous !== null &&
              frame.ssim_with_previous !== undefined && (
                <div className="col-span-2">
                  <span className="text-slate-400">SSIM vs Previous Saved:</span>{" "}
                  <span className="font-mono text-white">
                    {frame.ssim_with_previous.toFixed(4)}
                  </span>
                </div>
              )}
          </div>

          <FrameQualityIndicator
            sharpnessScore={frame.sharpness_score}
            brightnessScore={frame.brightness_score}
            contrastScore={frame.contrast_score}
            exposureStatus={frame.exposure_status}
            isLowQuality={frame.is_low_quality}
            qualityWarning={frame.quality_warning}
          />

          <div className="space-y-2 border-t border-slate-800 pt-3">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Review Decisions (Phase 5 Prep)
            </p>
            <button
              type="button"
              onClick={() => onToggleSelect(frame.frame_id)}
              className={`w-full flex items-center justify-center gap-2 rounded-xl border px-3 py-2 font-medium transition-colors ${
                isSelected
                  ? "border-violet-500 bg-violet-600/25 text-white"
                  : "border-slate-700 bg-slate-900 text-slate-300 hover:text-white"
              }`}
            >
              <Check className="h-4 w-4" />
              <span>{isSelected ? "Selected for Phase 5" : "Select Frame"}</span>
            </button>

            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                onClick={() => onToggleImportant(frame.frame_id)}
                className={`flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 font-medium ${
                  isImportant
                    ? "border-amber-400/50 bg-amber-500/20 text-amber-200"
                    : "border-slate-700 bg-slate-900 text-slate-300"
                }`}
              >
                <Star className="h-3.5 w-3.5" />
                <span>Important</span>
              </button>
              <button
                type="button"
                onClick={() => onToggleNeedsReview(frame.frame_id)}
                className={`flex items-center justify-center gap-1.5 rounded-xl border px-3 py-2 font-medium ${
                  isNeedsReview
                    ? "border-rose-400/50 bg-rose-500/20 text-rose-200"
                    : "border-slate-700 bg-slate-900 text-slate-300"
                }`}
              >
                <AlertTriangle className="h-3.5 w-3.5" />
                <span>Needs Review</span>
              </button>
            </div>
          </div>

          <p className="text-[11px] text-slate-500">
            Shortcuts: ← / → navigate · + / - zoom · 0 fit · Esc close
          </p>
        </aside>
      </div>
    </div>
  );
}
