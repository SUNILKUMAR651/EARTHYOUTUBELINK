"use client";

import { AlertTriangle, CheckCircle2, Eye } from "lucide-react";

interface FrameQualityIndicatorProps {
  sharpnessScore: number;
  brightnessScore: number;
  contrastScore: number;
  exposureStatus: string;
  isLowQuality: boolean;
  qualityWarning?: string | null;
  compact?: boolean;
}

export function FrameQualityIndicator({
  sharpnessScore,
  brightnessScore,
  contrastScore,
  exposureStatus,
  isLowQuality,
  qualityWarning,
  compact = false,
}: FrameQualityIndicatorProps) {
  if (compact) {
    return isLowQuality ? (
      <span
        title={qualityWarning ?? "Low quality candidate — flagged for review"}
        className="inline-flex items-center gap-1 rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-200"
      >
        <AlertTriangle className="h-3 w-3 shrink-0 text-amber-400" />
        <span>Review ({sharpnessScore.toFixed(0)})</span>
      </span>
    ) : (
      <span
        title={`Sharpness ${sharpnessScore.toFixed(1)} · Contrast ${contrastScore.toFixed(1)}`}
        className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-medium text-emerald-200"
      >
        <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-400" />
        <span>Clear ({sharpnessScore.toFixed(0)})</span>
      </span>
    );
  }

  return (
    <div
      className={`rounded-xl border p-3 text-xs space-y-1.5 ${
        isLowQuality
          ? "border-amber-500/35 bg-amber-500/10 text-amber-100"
          : "border-emerald-500/25 bg-emerald-500/5 text-emerald-100"
      }`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 font-semibold">
          {isLowQuality ? (
            <AlertTriangle className="h-3.5 w-3.5 text-amber-400" />
          ) : (
            <Eye className="h-3.5 w-3.5 text-emerald-400" />
          )}
          <span>{isLowQuality ? "Quality Warning" : "Good Visual Quality"}</span>
        </span>
        <span className="font-mono text-[11px] text-slate-300">
          Sharpness {sharpnessScore.toFixed(1)}
        </span>
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-slate-300">
        <span>Brightness: {brightnessScore.toFixed(1)}</span>
        <span>Contrast: {contrastScore.toFixed(1)}</span>
        <span>Exposure: {exposureStatus}</span>
      </div>
      {qualityWarning && (
        <p className="text-[11px] text-amber-200">{qualityWarning}</p>
      )}
    </div>
  );
}
