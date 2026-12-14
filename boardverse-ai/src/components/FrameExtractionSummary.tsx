"use client";

import { formatDuration, formatFileSize } from "@/lib/validation";
import type { ExtractionSummary } from "@/types/project";

interface FrameExtractionSummaryProps {
  summary: ExtractionSummary;
}

export function FrameExtractionSummary({ summary }: FrameExtractionSummaryProps) {
  const items = [
    { label: "Analyzed Frames", value: String(summary.analyzed_frame_count) },
    { label: "Selected Frames", value: String(summary.selected_frame_count) },
    { label: "Duplicates Skipped", value: String(summary.redundant_frame_count) },
    {
      label: "Low-Quality Candidates",
      value: String(summary.low_quality_candidate_count),
    },
    {
      label: "Transitions / Erasures",
      value: `${summary.potential_transition_count} (${summary.possible_erasure_count} erasure)`,
    },
    {
      label: "Extraction Time",
      value: `${summary.total_extraction_duration_seconds.toFixed(1)}s`,
    },
    {
      label: "Source Video",
      value: `${summary.original_resolution} · ${formatDuration(summary.original_duration_seconds)} @ ${summary.original_frame_rate}fps`,
    },
    {
      label: "Sampling & Format",
      value: `${summary.extraction_mode} (${summary.configured_sample_fps}fps) · ${summary.output_format.toUpperCase()}`,
    },
    {
      label: "Generated Storage",
      value: formatFileSize(summary.generated_storage_bytes),
    },
  ];

  return (
    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
      {items.map((item) => (
        <div
          key={item.label}
          className="rounded-xl border border-slate-800/90 bg-[#080d1b] px-3 py-2.5"
        >
          <p className="text-[11px] text-slate-400">{item.label}</p>
          <p className="mt-0.5 truncate text-xs font-semibold text-white">
            {item.value}
          </p>
        </div>
      ))}
    </div>
  );
}
