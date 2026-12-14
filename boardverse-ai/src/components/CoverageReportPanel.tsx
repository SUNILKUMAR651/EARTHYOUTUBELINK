"use client";

import { useMemo, useState } from "react";
import {
  CheckCircle2,
  Eye,
  Filter,
  Layers,
  Loader2,
  PlusCircle,
  XCircle,
} from "lucide-react";
import {
  ApiError,
  associateCoverageFrame,
  getFrameEvidence,
  resolveProxyAssetUrl,
} from "@/lib/api";
import type {
  FrameCoverageEntry,
  FrameEvidenceResponse,
  NoteBlockType,
  NotesEditorMutationResponse,
  ReconstructedNotesResponse,
} from "@/types/project";

interface CoverageReportPanelProps {
  videoId: string;
  notesData: ReconstructedNotesResponse;
  onNotesMutated: (res: NotesEditorMutationResponse) => void;
}

type CoverageFilter = "all" | "excluded" | "included";

export function CoverageReportPanel({
  videoId,
  notesData,
  onNotesMutated,
}: CoverageReportPanelProps) {
  const [covFilter, setCovFilter] = useState<CoverageFilter>("excluded");
  const [inspectedFrame, setInspectedFrame] = useState<FrameEvidenceResponse | null>(null);
  const [loadingFrameId, setLoadingFrameId] = useState<string | null>(null);
  const [promotingFrameId, setPromotingFrameId] = useState<string | null>(null);
  const [promoteType, setPromoteType] = useState<NoteBlockType>("board_snapshot");
  const [promoteText, setPromoteText] = useState("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const entries = useMemo(() => {
    const raw = notesData.frame_coverage_report ?? [];
    return raw.filter((e: FrameCoverageEntry) => {
      if (covFilter === "included") return e.included;
      if (covFilter === "excluded") return !e.included;
      return true;
    });
  }, [notesData.frame_coverage_report, covFilter]);

  const totalFrames = notesData.frame_coverage_report?.length ?? notesData.summary.total_input_frames;
  const includedCount =
    notesData.included_frames_count ??
    (notesData.frame_coverage_report?.filter((e) => e.included).length ?? 0);
  const excludedCount =
    notesData.excluded_frames_count ??
    (notesData.frame_coverage_report?.filter((e) => !e.included).length ?? 0);

  const handleInspect = async (frameId: string) => {
    setLoadingFrameId(frameId);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const ev = await getFrameEvidence(videoId, frameId);
      setInspectedFrame(ev);
      setPromoteText(ev.corrected_ocr_text || ev.cleaned_ocr_text || "");
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to inspect source frame.");
    } finally {
      setLoadingFrameId(null);
    }
  };

  const handlePromote = async (frameId: string) => {
    setPromotingFrameId(frameId);
    setErrorMsg(null);
    setStatusMsg(null);
    const isInspectedTarget = inspectedFrame?.frame_id === frameId;
    try {
      const res = await associateCoverageFrame(videoId, {
        frame_id: frameId,
        create_new_block: true,
        block_type: isInspectedTarget ? promoteType : "board_snapshot",
        text_content: isInspectedTarget ? (promoteText.trim() || null) : null,
      });
      setStatusMsg(res.message);
      onNotesMutated(res);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to restore frame to notes.");
    } finally {
      setPromotingFrameId(null);
    }
  };

  return (
    <div className="space-y-4">
      {/* Coverage KPIs */}
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 text-xs">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3">
          <p className="text-slate-400">Total Extracted Frames</p>
          <p className="mt-1 text-lg font-semibold text-white">{totalFrames}</p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3">
          <p className="text-slate-400">Included in Notes</p>
          <p className="mt-1 text-lg font-semibold text-emerald-300">{includedCount}</p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3">
          <p className="text-slate-400">Excluded / Collapsed</p>
          <p className="mt-1 text-lg font-semibold text-amber-300">{excludedCount}</p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3">
          <p className="text-slate-400">Review Required Blocks</p>
          <p className="mt-1 text-lg font-semibold text-rose-300">{notesData.review_required_blocks}</p>
        </div>
      </div>

      {errorMsg && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {errorMsg}
        </div>
      )}
      {statusMsg && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
          {statusMsg}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs">
          <Filter className="h-3.5 w-3.5 text-slate-400" />
          {(
            [
              ["excluded", `Excluded (${excludedCount})`],
              ["included", `Included (${includedCount})`],
              ["all", `All Frames (${totalFrames})`],
            ] as [CoverageFilter, string][]
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setCovFilter(key)}
              className={`rounded-lg border px-2.5 py-1 font-medium transition-colors ${
                covFilter === key
                  ? "border-violet-500/60 bg-violet-600/25 text-white"
                  : "border-slate-800 bg-slate-900 text-slate-400 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <p className="text-[11px] text-slate-400">
          Inspect excluded frames and promote any missed board content in chronological order.
        </p>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Coverage Frame List */}
        <div className="lg:col-span-6 max-h-[54vh] overflow-y-auto space-y-2 pr-1">
          {entries.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 text-center text-xs text-slate-400">
              No frames match this coverage filter.
            </div>
          ) : (
            entries.map((entry) => (
              <div
                key={entry.frame_id}
                className={`rounded-xl border p-3 text-xs transition-colors ${
                  inspectedFrame?.frame_id === entry.frame_id
                    ? "border-violet-500/70 bg-violet-950/25"
                    : "border-slate-800 bg-slate-900/60 hover:border-slate-700"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-mono font-semibold text-slate-200">
                      #{entry.sequence_number} · {entry.frame_id}
                    </span>
                    <span className="text-slate-400">{entry.timestamp_seconds.toFixed(1)}s</span>
                    {entry.included ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-300">
                        <CheckCircle2 className="h-3 w-3" />
                        Included ({entry.role})
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                        <XCircle className="h-3 w-3" />
                        {entry.role || "Excluded"}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    {!entry.included && (
                      <button
                        type="button"
                        disabled={promotingFrameId === entry.frame_id}
                        onClick={() => void handlePromote(entry.frame_id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-violet-500/40 bg-violet-600/20 px-2 py-1 text-[11px] font-medium text-violet-100 hover:bg-violet-600/35 disabled:opacity-50"
                      >
                        {promotingFrameId === entry.frame_id ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <PlusCircle className="h-3 w-3 text-violet-300" />
                        )}
                        <span>Add in PDF</span>
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={loadingFrameId === entry.frame_id}
                      onClick={() => void handleInspect(entry.frame_id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 hover:border-blue-500/40"
                    >
                      {loadingFrameId === entry.frame_id ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Eye className="h-3 w-3 text-blue-400" />
                      )}
                      <span>Inspect</span>
                    </button>
                  </div>
                </div>
                <p className="mt-1.5 text-[11px] text-slate-400">{entry.reason}</p>
              </div>
            ))
          )}
        </div>

        {/* Frame Preview & Restore Panel */}
        <div className="lg:col-span-6 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          {!inspectedFrame ? (
            <div className="flex h-64 flex-col items-center justify-center gap-2 text-center text-xs text-slate-400">
              <Layers className="h-8 w-8 text-slate-600" />
              <p>Select any frame on the left to inspect its source image and restore missing content.</p>
            </div>
          ) : (
            <div className="space-y-3 text-xs">
              <div className="flex items-center justify-between">
                <div>
                  <p className="font-semibold text-white">
                    Frame {inspectedFrame.frame_id} ({inspectedFrame.formatted_timestamp})
                  </p>
                  <p className="text-[11px] text-slate-400">
                    OCR Confidence: {inspectedFrame.ocr_confidence.toFixed(1)}%
                  </p>
                </div>
              </div>

              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={resolveProxyAssetUrl(inspectedFrame.clean_board_url || inspectedFrame.image_url)}
                alt={`Coverage frame ${inspectedFrame.frame_id}`}
                className="max-h-56 w-full rounded-lg border border-slate-800 bg-black object-contain"
              />

              <div className="space-y-2 border-t border-slate-800 pt-3">
                <label className="block text-[11px] font-medium text-slate-300">
                  Block Type When Restoring to Notes
                </label>
                <select
                  value={promoteType}
                  onChange={(e) => setPromoteType(e.target.value as NoteBlockType)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                >
                  <option value="board_snapshot">Board Snapshot</option>
                  <option value="question">Question</option>
                  <option value="mcq_options">MCQ Options</option>
                  <option value="solution">Solution</option>
                  <option value="formula">Formula</option>
                  <option value="diagram">Diagram</option>
                  <option value="paragraph">Notes / Paragraph</option>
                </select>

                <label className="block text-[11px] font-medium text-slate-300">
                  Text Content (optional — preserves board image even if blank)
                </label>
                <textarea
                  rows={4}
                  value={promoteText}
                  onChange={(e) => setPromoteText(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2 font-sans text-xs text-slate-100"
                />

                <button
                  type="button"
                  disabled={promotingFrameId === inspectedFrame.frame_id}
                  onClick={() => void handlePromote(inspectedFrame.frame_id)}
                  className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-violet-600 px-3 py-2 text-xs font-semibold text-white hover:bg-violet-500 disabled:opacity-50"
                >
                  {promotingFrameId === inspectedFrame.frame_id ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <PlusCircle className="h-3.5 w-3.5" />
                  )}
                  <span>Add in PDF (Restore &amp; Promote Chronologically)</span>
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
