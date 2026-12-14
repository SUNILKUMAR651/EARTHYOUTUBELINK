"use client";

import { useState } from "react";
import { AlertTriangle, Check, ImageOff, Maximize2, Star } from "lucide-react";
import { FrameQualityIndicator } from "@/components/FrameQualityIndicator";
import { resolveBackendAssetUrl, resolveProxyAssetUrl } from "@/lib/api";
import type { ExtractedFrameMetadata } from "@/types/project";

interface FrameCardProps {
  frame: ExtractedFrameMetadata;
  isSelected: boolean;
  isImportant: boolean;
  isNeedsReview: boolean;
  onToggleSelect: (frameId: string) => void;
  onToggleImportant: (frameId: string) => void;
  onToggleNeedsReview: (frameId: string) => void;
  onOpenViewer: (frame: ExtractedFrameMetadata) => void;
}

const EVENT_LABELS: Record<string, { label: string; style: string }> = {
  initial_frame: {
    label: "Initial Frame",
    style: "border-blue-500/35 bg-blue-500/15 text-blue-200",
  },
  visual_change: {
    label: "Visual Change",
    style: "border-violet-500/35 bg-violet-500/15 text-violet-200",
  },
  localized_change: {
    label: "Localized Step",
    style: "border-indigo-500/35 bg-indigo-500/15 text-indigo-200",
  },
  possible_erasure: {
    label: "Possible Erasure",
    style: "border-rose-500/40 bg-rose-500/15 text-rose-200",
  },
  pre_transition: {
    label: "Pre-Transition",
    style: "border-amber-500/40 bg-amber-500/15 text-amber-200",
  },
  post_transition: {
    label: "Post-Transition",
    style: "border-emerald-500/35 bg-emerald-500/15 text-emerald-200",
  },
  scene_transition: {
    label: "Scene Transition",
    style: "border-fuchsia-500/35 bg-fuchsia-500/15 text-fuchsia-200",
  },
  periodic_checkpoint: {
    label: "Checkpoint",
    style: "border-slate-700 bg-slate-800/80 text-slate-300",
  },
  final_frame: {
    label: "Final Frame",
    style: "border-cyan-500/35 bg-cyan-500/15 text-cyan-200",
  },
};

export function FrameCard({
  frame,
  isSelected,
  isImportant,
  isNeedsReview,
  onToggleSelect,
  onToggleImportant,
  onToggleNeedsReview,
  onOpenViewer,
}: FrameCardProps) {
  const primaryThumbSrc = resolveBackendAssetUrl(frame.thumbnail_url);
  const proxyThumbSrc = resolveProxyAssetUrl(frame.thumbnail_url);
  const [imgAttempt, setImgAttempt] = useState<{
    url: string;
    stage: "primary" | "proxy" | "failed";
  }>({ url: frame.thumbnail_url, stage: "primary" });

  const activeStage =
    imgAttempt.url === frame.thumbnail_url ? imgAttempt.stage : "primary";
  const thumbSrc = activeStage === "proxy" ? proxyThumbSrc : primaryThumbSrc;

  const badge = EVENT_LABELS[frame.candidate_event_type] ?? {
    label: frame.candidate_event_type,
    style: "border-slate-700 bg-slate-800 text-slate-300",
  };

  return (
    <article
      className={`group flex flex-col overflow-hidden rounded-xl border transition-all ${
        isSelected
          ? "border-violet-500/50 bg-[#0b1122]"
          : "border-slate-800/90 bg-[#080d1b] opacity-85 hover:opacity-100"
      }`}
    >
      {/* Thumbnail Preview */}
      <div className="relative aspect-video w-full overflow-hidden bg-slate-950">
        <button
          type="button"
          onClick={() => onOpenViewer(frame)}
          aria-label={`Inspect frame #${frame.sequence_number} at ${frame.formatted_timestamp}`}
          className="block h-full w-full focus:outline-none"
        >
          {activeStage === "failed" ? (
            <div className="flex h-full w-full flex-col items-center justify-center gap-1.5 bg-slate-950 text-slate-400 text-[11px]">
              <ImageOff className="h-5 w-5 text-rose-400" />
              <span>Thumbnail unavailable</span>
            </div>
          ) : (
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              src={thumbSrc}
              alt={`Extracted frame #${frame.sequence_number} at ${frame.formatted_timestamp}`}
              loading="lazy"
              onError={() => {
                if (activeStage === "primary" && proxyThumbSrc !== primaryThumbSrc) {
                  setImgAttempt({ url: frame.thumbnail_url, stage: "proxy" });
                } else {
                  setImgAttempt({ url: frame.thumbnail_url, stage: "failed" });
                }
              }}
              className="h-full w-full object-contain transition-transform duration-200 group-hover:scale-[1.02]"
            />
          )}
          <span className="absolute right-2 bottom-2 inline-flex items-center gap-1 rounded-md bg-black/75 px-2 py-0.5 text-[10px] font-medium text-white opacity-0 group-hover:opacity-100 transition-opacity">
            <Maximize2 className="h-3 w-3" />
            <span>Inspect</span>
          </span>
        </button>

        {/* Top-left sequence & timestamp */}
        <div className="pointer-events-none absolute left-2 top-2 flex items-center gap-1.5">
          <span className="rounded-md bg-black/80 px-2 py-0.5 font-mono text-[11px] font-semibold text-white">
            #{frame.sequence_number}
          </span>
          <span className="rounded-md bg-black/80 px-2 py-0.5 font-mono text-[11px] text-violet-200">
            {frame.formatted_timestamp}
          </span>
        </div>

        {/* Top-right selection checkbox */}
        <button
          type="button"
          onClick={() => onToggleSelect(frame.frame_id)}
          aria-label={isSelected ? "Deselect frame" : "Select frame"}
          className={`absolute right-2 top-2 flex h-7 w-7 items-center justify-center rounded-lg border transition-colors ${
            isSelected
              ? "border-violet-400 bg-violet-600 text-white"
              : "border-slate-600 bg-black/70 text-slate-300 hover:border-violet-400"
          }`}
        >
          {isSelected && <Check className="h-4 w-4" />}
        </button>
      </div>

      {/* Metadata & Actions */}
      <div className="flex flex-1 flex-col justify-between p-3 space-y-2.5">
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <span
              className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${badge.style}`}
            >
              {badge.label}
            </span>
            <FrameQualityIndicator
              sharpnessScore={frame.sharpness_score}
              brightnessScore={frame.brightness_score}
              contrastScore={frame.contrast_score}
              exposureStatus={frame.exposure_status}
              isLowQuality={frame.is_low_quality}
              qualityWarning={frame.quality_warning}
              compact
            />
          </div>

          <p
            title={frame.selection_reason}
            className="line-clamp-2 text-[11px] leading-snug text-slate-300"
          >
            {frame.selection_reason}
          </p>

          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[10px] text-slate-400">
            <span>Change: {(frame.visual_change_score * 100).toFixed(1)}%</span>
            <span>Local: {(frame.localized_change_score * 100).toFixed(1)}%</span>
            <span>
              {frame.width}×{frame.height}
            </span>
          </div>

          {frame.quality_warning && (
            <p className="text-[10px] text-amber-300 line-clamp-1">
              ⚠ {frame.quality_warning}
            </p>
          )}
        </div>

        {/* Review Toggles */}
        <div className="flex items-center justify-between gap-1.5 border-t border-slate-800/80 pt-2">
          <button
            type="button"
            onClick={() => onToggleImportant(frame.frame_id)}
            className={`inline-flex flex-1 items-center justify-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors ${
              isImportant
                ? "border-amber-400/50 bg-amber-500/20 text-amber-200"
                : "border-slate-800 bg-slate-900/70 text-slate-400 hover:text-white"
            }`}
          >
            <Star className={`h-3 w-3 ${isImportant ? "fill-amber-300" : ""}`} />
            <span>Important</span>
          </button>

          <button
            type="button"
            onClick={() => onToggleNeedsReview(frame.frame_id)}
            className={`inline-flex flex-1 items-center justify-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors ${
              isNeedsReview
                ? "border-rose-400/50 bg-rose-500/20 text-rose-200"
                : "border-slate-800 bg-slate-900/70 text-slate-400 hover:text-white"
            }`}
          >
            <AlertTriangle className="h-3 w-3" />
            <span>Review</span>
          </button>
        </div>
      </div>
    </article>
  );
}
