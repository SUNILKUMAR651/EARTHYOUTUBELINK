"use client";

import { AlertCircle, Loader2, RotateCcw, XCircle } from "lucide-react";
import type { ExtractionJobStatusResponse } from "@/types/project";

interface FrameExtractionProgressProps {
  job: ExtractionJobStatusResponse;
  isActionLoading?: boolean;
  onCancel: () => void;
  onRetry: () => void;
}

export function FrameExtractionProgress({
  job,
  isActionLoading = false,
  onCancel,
  onRetry,
}: FrameExtractionProgressProps) {
  const isError =
    job.status === "failed" ||
    job.status === "interrupted" ||
    job.status === "cancelled";

  return (
    <div
      className={`mt-3 rounded-xl border p-3.5 text-xs space-y-2.5 ${
        job.status === "failed"
          ? "border-rose-500/35 bg-rose-500/10"
          : job.status === "interrupted" || job.status === "cancelled"
          ? "border-amber-500/35 bg-amber-500/10"
          : "border-violet-500/30 bg-violet-500/10"
      }`}
    >
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2 font-semibold text-white">
          {isError ? (
            <AlertCircle className="h-4 w-4 shrink-0 text-amber-300" />
          ) : (
            <Loader2 className="h-4 w-4 shrink-0 animate-spin text-violet-300" />
          )}
          <span>{job.phase}</span>
          <span className="font-mono text-[11px] text-slate-300">
            ({job.progress_percent}%)
          </span>
        </div>

        <div className="flex items-center gap-2">
          {job.can_cancel && (
            <button
              type="button"
              onClick={onCancel}
              disabled={isActionLoading}
              className="inline-flex items-center gap-1 rounded-lg border border-rose-500/40 bg-rose-500/15 px-2.5 py-1 text-[11px] font-medium text-rose-100 hover:bg-rose-500/25 disabled:opacity-50 transition-colors"
            >
              <XCircle className="h-3.5 w-3.5" />
              <span>Cancel Extraction</span>
            </button>
          )}
          {job.can_retry && (
            <button
              type="button"
              onClick={onRetry}
              disabled={isActionLoading}
              className="inline-flex items-center gap-1 rounded-lg border border-violet-500/40 bg-violet-600/25 px-2.5 py-1 text-[11px] font-medium text-violet-100 hover:bg-violet-600/35 disabled:opacity-50 transition-colors"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              <span>Retry Extraction</span>
            </button>
          )}
        </div>
      </div>

      {!isError && (
        <div className="h-2 w-full overflow-hidden rounded-full bg-slate-950/90">
          <div
            className="h-full rounded-full bg-gradient-to-r from-violet-500 to-blue-500 transition-all duration-300"
            style={{ width: `${job.progress_percent}%` }}
          />
        </div>
      )}

      <p className="text-slate-200">{job.current_activity}</p>

      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-300">
        <span>Analyzed: {job.analyzed_frame_count}</span>
        <span>Selected: {job.selected_frame_count}</span>
        <span>Duplicates skipped: {job.redundant_frame_count}</span>
        <span>Elapsed: {job.elapsed_seconds.toFixed(1)}s</span>
        {job.configured_sample_fps && (
          <span>Sampling: {job.configured_sample_fps} fps</span>
        )}
      </div>

      {job.error_detail && (
        <p className="rounded-lg border border-rose-500/30 bg-rose-950/50 px-2.5 py-1.5 text-[11px] text-rose-200">
          {job.error_detail}
        </p>
      )}
    </div>
  );
}
