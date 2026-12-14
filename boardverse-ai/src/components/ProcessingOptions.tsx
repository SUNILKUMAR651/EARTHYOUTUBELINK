"use client";

import { Check, Cpu, Layers, ShieldAlert } from "lucide-react";
import {
  OUTPUT_MODE_OPTIONS,
  PROCESSING_QUALITY_OPTIONS,
} from "@/lib/constants";
import type { OutputMode, ProcessingQuality } from "@/types/project";

interface ProcessingOptionsProps {
  outputMode: OutputMode;
  onChangeOutputMode: (mode: OutputMode) => void;
  quality: ProcessingQuality;
  onChangeQuality: (quality: ProcessingQuality) => void;
  preserveIntermediateSteps: boolean;
  onTogglePreserveSteps: (value: boolean) => void;
  flagLowConfidence: boolean;
  onToggleFlagLowConfidence: (value: boolean) => void;
}

export function ProcessingOptions({
  outputMode,
  onChangeOutputMode,
  quality,
  onChangeQuality,
  preserveIntermediateSteps,
  onTogglePreserveSteps,
  flagLowConfidence,
  onToggleFlagLowConfidence,
}: ProcessingOptionsProps) {
  return (
    <div className="space-y-6">
      {/* Output Mode Selection */}
      <fieldset>
        <legend className="flex items-center gap-2 text-sm font-semibold text-white">
          <Layers className="h-4 w-4 text-violet-400" />
          <span>Output Mode</span>
        </legend>
        <p className="mt-1 text-xs text-slate-400">
          Choose how BoardVerse AI should structure your eventual PDF lecture notes.
        </p>

        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
          {OUTPUT_MODE_OPTIONS.map((option) => {
            const isSelected = outputMode === option.id;
            return (
              <button
                key={option.id}
                type="button"
                role="radio"
                aria-checked={isSelected}
                onClick={() => onChangeOutputMode(option.id)}
                className={`group flex flex-col justify-between rounded-2xl border p-4 text-left transition-all ${
                  isSelected
                    ? "border-violet-500/70 bg-gradient-to-br from-violet-600/20 to-blue-600/10 shadow-md shadow-violet-950/30"
                    : "border-slate-800 bg-[#080d1b] hover:border-slate-700 hover:bg-slate-900/60"
                }`}
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-white">
                      {option.title}
                    </span>
                    <span
                      className={`inline-flex h-5 w-5 items-center justify-center rounded-full border ${
                        isSelected
                          ? "border-violet-400 bg-violet-500 text-white"
                          : "border-slate-700 bg-slate-900 text-transparent"
                      }`}
                    >
                      <Check className="h-3 w-3" />
                    </span>
                  </div>

                  <span
                    className={`mt-1.5 inline-block rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${
                      isSelected
                        ? "bg-violet-500/25 text-violet-200"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {option.badge}
                  </span>

                  <p className="mt-2.5 text-xs leading-relaxed text-slate-300">
                    {option.summary}
                  </p>
                </div>

                <p className="mt-3 border-t border-slate-800/80 pt-2.5 text-[11px] text-slate-400">
                  Best for: {option.bestFor}
                </p>
              </button>
            );
          })}
        </div>
      </fieldset>

      {/* Processing Quality Selection */}
      <fieldset>
        <legend className="flex items-center gap-2 text-sm font-semibold text-white">
          <Cpu className="h-4 w-4 text-blue-400" />
          <span>Processing Quality</span>
        </legend>
        <p className="mt-1 text-xs text-slate-400">
          Controls frame-sampling density for detecting rapid board edits and equations.
        </p>

        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-3">
          {PROCESSING_QUALITY_OPTIONS.map((option) => {
            const isSelected = quality === option.id;
            return (
              <button
                key={option.id}
                type="button"
                role="radio"
                aria-checked={isSelected}
                onClick={() => onChangeQuality(option.id)}
                className={`rounded-xl border p-3.5 text-left transition-all ${
                  isSelected
                    ? "border-blue-500/70 bg-blue-500/15"
                    : "border-slate-800 bg-[#080d1b] hover:border-slate-700 hover:bg-slate-900/60"
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium text-white">
                    {option.title}
                  </span>
                  <span
                    className={`h-2.5 w-2.5 rounded-full ${
                      isSelected ? "bg-blue-400" : "bg-slate-700"
                    }`}
                  />
                </div>
                <p className="mt-1.5 text-xs text-slate-300">{option.detail}</p>
                <p className="mt-2 text-[11px] text-slate-400">
                  {option.samplingHint}
                </p>
              </button>
            );
          })}
        </div>
      </fieldset>

      {/* Accuracy & Review Toggles */}
      <div className="rounded-2xl border border-slate-800/90 bg-[#080d1b] p-4 space-y-3">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-300">
          <ShieldAlert className="h-4 w-4 text-violet-400" />
          <span>Chronological History & Confidence Safeguards</span>
        </div>

        <label className="flex items-start justify-between gap-4 cursor-pointer rounded-xl border border-slate-800/80 bg-slate-900/50 p-3 hover:border-slate-700 transition-colors">
          <div>
            <span className="block text-sm font-medium text-slate-100">
              Preserve intermediate mathematical steps & erasures
            </span>
            <span className="mt-0.5 block text-xs text-slate-400">
              Keeps earlier derivations even if the teacher erases part of the board later.
            </span>
          </div>
          <input
            type="checkbox"
            checked={preserveIntermediateSteps}
            onChange={(e) => onTogglePreserveSteps(e.target.checked)}
            className="mt-1 h-4 w-4 rounded border-slate-600 bg-slate-900 accent-violet-500"
          />
        </label>

        <label className="flex items-start justify-between gap-4 cursor-pointer rounded-xl border border-slate-800/80 bg-slate-900/50 p-3 hover:border-slate-700 transition-colors">
          <div>
            <span className="block text-sm font-medium text-slate-100">
              Flag low-confidence handwriting for user review
            </span>
            <span className="mt-0.5 block text-xs text-slate-400">
              Highlights uncertain equations or symbols with confidence scores instead of guessing.
            </span>
          </div>
          <input
            type="checkbox"
            checked={flagLowConfidence}
            onChange={(e) => onToggleFlagLowConfidence(e.target.checked)}
            className="mt-1 h-4 w-4 rounded border-slate-600 bg-slate-900 accent-violet-500"
          />
        </label>
      </div>
    </div>
  );
}
