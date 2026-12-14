"use client";

import { CheckSquare, Square } from "lucide-react";
import type { FrameEventFilter, FrameSortOption } from "@/types/project";

interface FrameFiltersProps {
  eventFilter: FrameEventFilter;
  onChangeEventFilter: (filter: FrameEventFilter) => void;
  sortBy: FrameSortOption;
  onChangeSortBy: (sort: FrameSortOption) => void;
  selectedCount: number;
  importantCount: number;
  needsReviewCount: number;
  visibleCount: number;
  onSelectAllVisible: () => void;
  onDeselectAllVisible: () => void;
  isSavingReview?: boolean;
}

const FILTER_OPTIONS: Array<{ id: FrameEventFilter; label: string }> = [
  { id: "all", label: "All frames" },
  { id: "visual_changes", label: "Visual changes" },
  { id: "possible_erasures", label: "Possible board erasures" },
  { id: "scene_transitions", label: "Scene transitions" },
  { id: "periodic_checkpoints", label: "Periodic checkpoints" },
  { id: "low_quality", label: "Low-quality candidates" },
  { id: "selected", label: "Selected frames" },
];

export function FrameFilters({
  eventFilter,
  onChangeEventFilter,
  sortBy,
  onChangeSortBy,
  selectedCount,
  importantCount,
  needsReviewCount,
  visibleCount,
  onSelectAllVisible,
  onDeselectAllVisible,
  isSavingReview = false,
}: FrameFiltersProps) {
  return (
    <div className="rounded-xl border border-slate-800 bg-[#080d1b] p-4 space-y-3">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-1.5">
          {FILTER_OPTIONS.map((opt) => {
            const active = eventFilter === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                onClick={() => onChangeEventFilter(opt.id)}
                className={`rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors ${
                  active
                    ? "bg-violet-600 text-white shadow-sm"
                    : "border border-slate-800 bg-slate-900/80 text-slate-300 hover:border-slate-700 hover:text-white"
                }`}
              >
                {opt.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <label htmlFor="frame-sort-select" className="text-xs text-slate-400">
            Sort:
          </label>
          <select
            id="frame-sort-select"
            value={sortBy}
            onChange={(e) => onChangeSortBy(e.target.value as FrameSortOption)}
            className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-white focus:border-violet-500 focus:outline-none"
          >
            <option value="timestamp_asc">Timestamp ascending</option>
            <option value="timestamp_desc">Timestamp descending</option>
            <option value="quality_desc">Quality score</option>
            <option value="change_desc">Visual change score</option>
          </select>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3 text-xs">
        <div className="flex flex-wrap items-center gap-3 text-slate-300">
          <span>
            Selected for Phase 5: <strong className="text-white">{selectedCount}</strong>
          </span>
          <span>
            Important: <strong className="text-violet-300">{importantCount}</strong>
          </span>
          <span>
            Needs Review: <strong className="text-amber-300">{needsReviewCount}</strong>
          </span>
          {isSavingReview && (
            <span className="text-blue-300">Saving review selections...</span>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onSelectAllVisible}
            disabled={visibleCount === 0}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-violet-500/40 hover:text-white disabled:opacity-40"
          >
            <CheckSquare className="h-3.5 w-3.5 text-violet-400" />
            <span>Select Visible</span>
          </button>
          <button
            type="button"
            onClick={onDeselectAllVisible}
            disabled={visibleCount === 0}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-300 hover:border-slate-600 hover:text-white disabled:opacity-40"
          >
            <Square className="h-3.5 w-3.5 text-slate-400" />
            <span>Deselect Visible</span>
          </button>
        </div>
      </div>
    </div>
  );
}
