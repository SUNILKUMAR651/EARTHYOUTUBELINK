"use client";

import { AlertCircle, CheckCircle2, Film, Loader2, PauseCircle } from "lucide-react";
import type { ExtractionJobStatus } from "@/types/project";

interface FrameExtractionStatusProps {
  status?: ExtractionJobStatus | null;
  frameCount?: number | null;
  progressPercent?: number;
}

const ACTIVE_STATUSES = new Set<ExtractionJobStatus>([
  "queued",
  "validating_video",
  "extracting_frames",
  "analyzing_visual_changes",
  "filtering_duplicates",
  "evaluating_quality",
  "saving_frames",
  "generating_manifest",
]);

export function FrameExtractionStatus({
  status = "not_started",
  frameCount,
  progressPercent,
}: FrameExtractionStatusProps) {
  const effective = status ?? "not_started";

  if (effective === "extraction_completed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-violet-500/40 bg-violet-500/15 px-2.5 py-0.5 text-[11px] font-medium text-violet-200">
        <CheckCircle2 className="h-3 w-3 text-violet-300" />
        <span>
          Phase 4: Frame Extraction Completed
          {typeof frameCount === "number" ? ` (${frameCount} frames)` : ""}
        </span>
      </span>
    );
  }

  if (effective === "queued") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-indigo-500/40 bg-indigo-500/15 px-2.5 py-0.5 text-[11px] font-medium text-indigo-200">
        <Loader2 className="h-3 w-3 animate-spin text-indigo-300" />
        <span>Phase 4: Frame Extraction Queued</span>
      </span>
    );
  }

  if (ACTIVE_STATUSES.has(effective)) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-blue-500/40 bg-blue-500/15 px-2.5 py-0.5 text-[11px] font-medium text-blue-200">
        <Loader2 className="h-3 w-3 animate-spin text-blue-300" />
        <span>
          Phase 4: Extracting Frames
          {typeof progressPercent === "number" ? ` (${progressPercent}%)` : ""}
        </span>
      </span>
    );
  }

  if (effective === "failed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2.5 py-0.5 text-[11px] font-medium text-rose-200">
        <AlertCircle className="h-3 w-3 text-rose-300" />
        <span>Phase 4: Extraction Failed</span>
      </span>
    );
  }

  if (effective === "cancelled" || effective === "interrupted") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/35 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-200">
        <PauseCircle className="h-3 w-3 text-amber-300" />
        <span>
          Phase 4:{" "}
          {effective === "interrupted" ? "Interrupted (Retry)" : "Cancelled"}
        </span>
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-900/90 px-2.5 py-0.5 text-[11px] font-medium text-slate-300">
      <Film className="h-3 w-3 text-slate-400" />
      <span>Phase 4: Frames Not Extracted</span>
    </span>
  );
}
