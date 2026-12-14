"use client";

import { useEffect, useState } from "react";
import { Film, Loader2, Sliders, Sparkles, X } from "lucide-react";
import { formatDuration, formatFileSize } from "@/lib/validation";
import type {
  ExtractionMode,
  FrameExtractionConfig,
  ProcessingQuality,
  ProjectDraft,
} from "@/types/project";

interface FrameExtractionDialogProps {
  open: boolean;
  project: ProjectDraft;
  isSubmitting: boolean;
  errorMessage: string | null;
  onClose: () => void;
  onStart: (config: FrameExtractionConfig) => void;
}

function mapProjectQualityToMode(quality: ProcessingQuality): ExtractionMode {
  if (quality === "high-precision") return "high_quality";
  return "balanced";
}

const MODE_OPTIONS: Array<{
  id: ExtractionMode;
  title: string;
  fpsHint: string;
  description: string;
}> = [
  {
    id: "balanced",
    title: "Balanced Mode",
    fpsHint: "~2 fps initial · Adaptive bursts",
    description:
      "Recommended for standard lectures. Captures meaningful visual transitions while keeping storage compact.",
  },
  {
    id: "high_quality",
    title: "High Quality Mode",
    fpsHint: "~5 fps initial · Higher sensitivity",
    description:
      "More sensitive localized detection for smaller handwriting updates and rapid step-by-step math.",
  },
  {
    id: "maximum_accuracy",
    title: "Maximum Accuracy Mode",
    fpsHint: "~10 fps / source FPS · Conservative dedup",
    description:
      "Prioritizes preserving intermediate mathematical steps and short-lived states over storage savings.",
  },
];

export function FrameExtractionDialog({
  open,
  project,
  isSubmitting,
  errorMessage,
  onClose,
  onStart,
}: FrameExtractionDialogProps) {
  const [mode, setMode] = useState<ExtractionMode>(
    mapProjectQualityToMode(project.quality)
  );
  const [useCustomFps, setUseCustomFps] = useState(false);
  const [customFps, setCustomFps] = useState<number>(3);
  const [preserveIntermediateSteps, setPreserveIntermediateSteps] = useState(
    project.preserveIntermediateSteps
  );
  const [conservativeDuplicateFiltering, setConservativeDuplicateFiltering] =
    useState(true);
  const [preservePreErasureFrames, setPreservePreErasureFrames] =
    useState(true);
  const [outputFormat, setOutputFormat] = useState<"png" | "jpg">("png");

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isSubmitting) onClose();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [open, isSubmitting, onClose]);

  if (!open || !project.backendVideoId) return null;

  const meta = project.backendMetadata;
  const durationSec = meta?.duration_seconds ?? project.fileInfo?.durationSeconds ?? 60;
  const width = meta?.width ?? project.fileInfo?.width ?? 1280;
  const height = meta?.height ?? project.fileInfo?.height ?? 720;
  const resolution = meta?.resolution ?? `${width}x${height}`;
  const filename = project.fileInfo?.name ?? project.backendStoredFilename ?? project.title;

  // Estimate frame storage conservatively based on resolution, duration, mode, and format
  const perFrameKb =
    outputFormat === "png"
      ? Math.round((width * height * 0.65) / 1024)
      : Math.round((width * height * 0.16) / 1024);
  const estimatedCandidateCount = Math.max(
    4,
    Math.round(
      durationSec *
        (mode === "maximum_accuracy" ? 0.8 : mode === "high_quality" ? 0.5 : 0.3)
    )
  );
  const estMinBytes = Math.round(estimatedCandidateCount * 0.5 * perFrameKb * 1024);
  const estMaxBytes = Math.round(estimatedCandidateCount * 1.6 * perFrameKb * 1024);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    onStart({
      mode,
      custom_sample_fps: useCustomFps ? customFps : null,
      preserve_intermediate_steps: preserveIntermediateSteps,
      conservative_duplicate_filtering: conservativeDuplicateFiltering,
      preserve_pre_erasure_frames: preservePreErasureFrames,
      output_format: outputFormat,
      project_id: project.id,
    });
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Configure Frame Extraction"
    >
      <form
        onSubmit={handleSubmit}
        className="max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-slate-800 bg-[#0b1122] p-6 shadow-2xl space-y-5"
      >
        <div className="flex items-start justify-between gap-4 border-b border-slate-800 pb-4">
          <div>
            <div className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-violet-300">
              <Sparkles className="h-3.5 w-3.5 text-violet-400" />
              <span>Phase 4 · Frame Extraction Engine</span>
            </div>
            <h2 className="mt-1 text-lg font-semibold text-white">
              Configure Intelligent Frame Extraction
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            aria-label="Close frame extraction dialog"
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Source Video Details */}
        <div className="grid grid-cols-1 gap-2.5 rounded-xl border border-slate-800 bg-[#080d1b] p-4 text-xs sm:grid-cols-2">
          <div className="flex items-center gap-2 min-w-0">
            <Film className="h-4 w-4 shrink-0 text-violet-400" />
            <span className="truncate text-slate-200 font-medium">{filename}</span>
          </div>
          <div>
            <span className="text-slate-400">Duration:</span>{" "}
            <span className="text-slate-100">{formatDuration(durationSec)} ({durationSec.toFixed(1)}s)</span>
          </div>
          <div>
            <span className="text-slate-400">Resolution:</span>{" "}
            <span className="text-slate-100">{resolution}</span>
          </div>
          <div className="truncate">
            <span className="text-slate-400">Video ID:</span>{" "}
            <code className="font-mono text-emerald-300">{project.backendVideoId}</code>
          </div>
        </div>

        {/* Extraction Mode Selection */}
        <div className="space-y-2.5">
          <label className="block text-sm font-medium text-slate-200">
            Extraction Quality Mode
          </label>
          <div className="grid grid-cols-1 gap-2.5">
            {MODE_OPTIONS.map((opt) => {
              const selected = mode === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => setMode(opt.id)}
                  className={`rounded-xl border p-3.5 text-left transition-all ${
                    selected
                      ? "border-violet-500 bg-violet-500/15 shadow-sm"
                      : "border-slate-800 bg-[#080d1b] hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-white">
                      {opt.title}
                    </span>
                    <span className="rounded-full border border-slate-700 bg-slate-900 px-2.5 py-0.5 text-[11px] text-violet-200">
                      {opt.fpsHint}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-slate-400">{opt.description}</p>
                </button>
              );
            })}
          </div>
        </div>

        {/* Advanced Options */}
        <div className="rounded-xl border border-slate-800 bg-[#080d1b] p-4 space-y-3">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
            <Sliders className="h-3.5 w-3.5 text-blue-400" />
            <span>Visual Detection & Storage Options</span>
          </div>

          <label className="flex items-start gap-2.5 text-xs text-slate-200 cursor-pointer">
            <input
              type="checkbox"
              checked={preserveIntermediateSteps}
              onChange={(e) => setPreserveIntermediateSteps(e.target.checked)}
              className="mt-0.5 accent-violet-500"
            />
            <span>
              <strong className="text-white">Preserve intermediate visual steps</strong>{" "}
              <span className="text-slate-400">
                (uses localized grid change detection to retain small mathematical symbols)
              </span>
            </span>
          </label>

          <label className="flex items-start gap-2.5 text-xs text-slate-200 cursor-pointer">
            <input
              type="checkbox"
              checked={conservativeDuplicateFiltering}
              onChange={(e) =>
                setConservativeDuplicateFiltering(e.target.checked)
              }
              className="mt-0.5 accent-violet-500"
            />
            <span>
              <strong className="text-white">Conservative duplicate filtering</strong>{" "}
              <span className="text-slate-400">
                (only skips repeated frames within local temporal context)
              </span>
            </span>
          </label>

          <label className="flex items-start gap-2.5 text-xs text-slate-200 cursor-pointer">
            <input
              type="checkbox"
              checked={preservePreErasureFrames}
              onChange={(e) => setPreservePreErasureFrames(e.target.checked)}
              className="mt-0.5 accent-violet-500"
            />
            <span>
              <strong className="text-white">Preserve possible pre-erasure frames</strong>{" "}
              <span className="text-slate-400">
                (saves clearest frame from rolling buffer right before a transition or erasure)
              </span>
            </span>
          </label>

          <div className="grid grid-cols-1 gap-3 pt-2 border-t border-slate-800/80 sm:grid-cols-2">
            <div>
              <label className="flex items-center gap-2 text-xs font-medium text-slate-200 cursor-pointer">
                <input
                  type="checkbox"
                  checked={useCustomFps}
                  onChange={(e) => setUseCustomFps(e.target.checked)}
                  className="accent-violet-500"
                />
                <span>Custom initial sampling rate (fps)</span>
              </label>
              {useCustomFps && (
                <input
                  type="number"
                  min={0.5}
                  max={30}
                  step={0.5}
                  value={customFps}
                  onChange={(e) =>
                    setCustomFps(Math.max(0.5, Math.min(30, Number(e.target.value) || 2)))
                  }
                  className="mt-2 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white focus:border-violet-500 focus:outline-none"
                />
              )}
            </div>

            <div>
              <label
                htmlFor="frame-output-format"
                className="block text-xs font-medium text-slate-200"
              >
                Original Frame Format
              </label>
              <select
                id="frame-output-format"
                value={outputFormat}
                onChange={(e) =>
                  setOutputFormat(e.target.value === "jpg" ? "jpg" : "png")
                }
                className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white focus:border-violet-500 focus:outline-none"
              >
                <option value="png">Lossless PNG (Recommended for handwriting/math)</option>
                <option value="jpg">High-Quality JPEG (95% · Smaller storage)</option>
              </select>
            </div>
          </div>
        </div>

        {/* Estimated Storage Hint */}
        <div className="rounded-xl border border-blue-500/20 bg-blue-500/10 px-3.5 py-2.5 text-xs text-blue-200">
          Estimated storage range (varies with board writing activity):{" "}
          <strong className="text-white">
            {formatFileSize(estMinBytes)} – {formatFileSize(estMaxBytes)}
          </strong>{" "}
          at original {resolution} resolution.
        </div>

        {errorMessage && (
          <div
            role="alert"
            className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200"
          >
            {errorMessage}
          </div>
        )}

        <div className="flex items-center justify-end gap-3 border-t border-slate-800 pt-4">
          <button
            type="button"
            onClick={onClose}
            disabled={isSubmitting}
            className="rounded-xl border border-slate-700 bg-slate-900 px-4 py-2 text-xs sm:text-sm font-medium text-slate-300 hover:text-white disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={isSubmitting}
            className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-5 py-2 text-xs sm:text-sm font-semibold text-white shadow-md hover:from-violet-500 hover:to-blue-500 disabled:opacity-60"
          >
            {isSubmitting ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                <span>Starting Extraction...</span>
              </>
            ) : (
              <>
                <Sparkles className="h-4 w-4" />
                <span>Start Extraction</span>
              </>
            )}
          </button>
        </div>
      </form>
    </div>
  );
}
