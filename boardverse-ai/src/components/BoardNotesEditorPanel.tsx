"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCheck,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Edit3,
  Image as ImageIcon,
  Loader2,
  Maximize2,
  Plus,
  Redo2,
  RotateCcw,
  Save,
  Search,
  Sparkles,
  Trash2,
  Undo2,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  ApiError,
  bulkVerifyNotesBlocks,
  createNotesBlock,
  deleteNotesBlock,
  getFrameEvidence,
  reorderNotesBlocks,
  resolveProxyAssetUrl,
  restoreNotesBlock,
  updateNotesBlock,
  updateNotesTitle,
} from "@/lib/api";
import type {
  FrameEvidenceResponse,
  NoteBlockType,
  NotesEditorMutationResponse,
  ReconstructedBoardBlock,
  ReconstructedNotesResponse,
  ReviewProgressSummary,
  ReviewVerificationStatus,
} from "@/types/project";

interface BoardNotesEditorPanelProps {
  videoId: string;
  notesData: ReconstructedNotesResponse;
  reviewProgress: ReviewProgressSummary;
  onNotesMutated: (res: NotesEditorMutationResponse) => void;
  onInspectFullscreen: (payload: { title: string; url: string }) => void;
  onDirtyChange?: (dirty: boolean) => void;
}

type EditorFilter =
  | "all"
  | "pending_review"
  | "low_confidence"
  | "manually_corrected"
  | "verified"
  | "questions"
  | "math";

const BLOCK_TYPE_OPTIONS: Array<{ value: NoteBlockType; label: string }> = [
  { value: "heading", label: "Topic Heading" },
  { value: "definition", label: "Definition" },
  { value: "question", label: "Question" },
  { value: "mcq_options", label: "MCQ Options" },
  { value: "solution", label: "Solution" },
  { value: "formula", label: "Formula" },
  { value: "example", label: "Example" },
  { value: "mathematical_equation", label: "Mathematical Equation" },
  { value: "handwritten_calculation", label: "Handwritten Calculation" },
  { value: "diagram", label: "Diagram" },
  { value: "graph", label: "Graph" },
  { value: "table", label: "Table" },
  { value: "board_snapshot", label: "Board Snapshot" },
  { value: "paragraph", label: "Paragraph / Notes" },
  { value: "unresolved_content", label: "Unresolved Content" },
];

const VERIFICATION_OPTIONS: Array<{ value: ReviewVerificationStatus; label: string }> = [
  { value: "pending_review", label: "Pending Review" },
  { value: "low_confidence", label: "Low Confidence" },
  { value: "manually_corrected", label: "Manually Corrected" },
  { value: "verified", label: "Verified" },
];

const MATH_SYMBOLS = ["/", "^", "²", "³", "√", "±", "×", "÷", "≤", "≥", "≠", "°", "%", "π", "θ", "≈", "→"];

function getEffectiveStatus(blk: ReconstructedBoardBlock): ReviewVerificationStatus {
  if (blk.verification_status) return blk.verification_status;
  if (blk.manual_correction_status === "corrected") return "manually_corrected";
  if (blk.review_status === "review_required" || blk.review_status === "unresolved" || blk.ocr_confidence < 50) {
    return "low_confidence";
  }
  return "pending_review";
}

function parseMcqLines(text: string): Array<{ label: string; text: string }> {
  const out: Array<{ label: string; text: string }> = [];
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const m = line.match(/^(?:\(([a-hA-H1-8])\)|([a-hA-H])[.\)])\s*(.*)$/);
    if (m) {
      out.push({
        label: (m[1] || m[2] || "").toLowerCase(),
        text: (m[3] || "").trim(),
      });
    }
  }
  return out;
}

export function BoardNotesEditorPanel({
  videoId,
  notesData,
  reviewProgress,
  onNotesMutated,
  onInspectFullscreen,
  onDirtyChange,
}: BoardNotesEditorPanelProps) {
  const [titleOverride, setTitleOverride] = useState<string | null>(null);
  const [subjectOverride, setSubjectOverride] = useState<string | null>(null);
  const titleDraft = titleOverride ?? notesData.project_title ?? "";
  const subjectDraft = subjectOverride ?? notesData.subject ?? "";
  const [savingTitle, setSavingTitle] = useState(false);

  const [filter, setFilter] = useState<EditorFilter>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [selectedBlockId, setSelectedBlockId] = useState<string>(notesData.blocks[0]?.block_id ?? "");

  // Active Block Draft + Undo/Redo stacks
  const selectedBlock = useMemo(
    () => notesData.blocks.find((b) => b.block_id === selectedBlockId) ?? notesData.blocks[0] ?? null,
    [notesData.blocks, selectedBlockId]
  );

  const [draftText, setDraftText] = useState("");
  const [draftType, setDraftType] = useState<NoteBlockType>("paragraph");
  const [draftNote, setDraftNote] = useState("");
  const [draftStatus, setDraftStatus] = useState<ReviewVerificationStatus>("pending_review");
  const [draftMcqOptions, setDraftMcqOptions] = useState<Array<{ label: string; text: string }>>([]);
  const [draftMarkedAns, setDraftMarkedAns] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const [undoStack, setUndoStack] = useState<string[]>([]);
  const [redoStack, setRedoStack] = useState<string[]>([]);

  // Source Verification state
  const [evidence, setEvidence] = useState<FrameEvidenceResponse | null>(null);
  const [evidenceFrameOverride, setEvidenceFrameOverride] = useState<string | null>(null);
  const [loadedEvidenceKey, setLoadedEvidenceKey] = useState<string>("");
  const [evidenceError, setEvidenceError] = useState<string | null>(null);
  const [preferCleanBoard, setPreferCleanBoard] = useState(true);
  const [imgLoadFailed, setImgLoadFailed] = useState(false);
  const [imgNotice, setImgNotice] = useState<string | null>(null);
  const [zoom, setZoom] = useState(1);
  const [showNeighbors, setShowNeighbors] = useState(false);

  // Add New Block composer
  const [addOpen, setAddOpen] = useState(false);
  const [newBlockType, setNewBlockType] = useState<NoteBlockType>("paragraph");
  const [newBlockText, setNewBlockText] = useState("");
  const [creatingBlock, setCreatingBlock] = useState(false);

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const lastLoadedBlockIdRef = useRef<string | null>(null);

  const activeFrameToLoad = evidenceFrameOverride ?? selectedBlock?.source_frame_id ?? "";
  const evidenceRequestKey = `${videoId}:${activeFrameToLoad}`;
  const evidenceLoading =
    Boolean(videoId && activeFrameToLoad && activeFrameToLoad !== "manual_entry") &&
    loadedEvidenceKey !== evidenceRequestKey;

  const selectBlockForEditing = useCallback((blk: ReconstructedBoardBlock) => {
    lastLoadedBlockIdRef.current = blk.block_id;
    setSelectedBlockId(blk.block_id);
    setEvidenceFrameOverride(null);
    setDraftText(blk.text_content ?? "");
    setDraftType(blk.block_type);
    setDraftNote(blk.correction_note ?? "");
    setDraftStatus(getEffectiveStatus(blk));
    setDraftMcqOptions(
      blk.mcq_metadata?.options?.length
        ? blk.mcq_metadata.options
        : parseMcqLines(blk.text_content ?? "")
    );
    setDraftMarkedAns(blk.mcq_metadata?.visible_marked_answer ?? "");
    setUndoStack([]);
    setRedoStack([]);
    setDirty(false);
    setSaveState("idle");
    setSaveError(null);
    setConfirmDeleteId(null);
    setImgLoadFailed(false);
    setImgNotice(null);
    setZoom(1);
  }, []);

  // Initialize first block on mount and keep editor synchronized after rebuild/external mutations when clean
  const lastSyncedSignatureRef = useRef<string | null>(null);
  useEffect(() => {
    if (!selectedBlock) return;
    const sig = `${selectedBlock.block_id}:${selectedBlock.version ?? 1}:${selectedBlock.text_content}:${selectedBlock.block_type}:${selectedBlock.review_status}`;
    if (lastLoadedBlockIdRef.current === null || (!dirty && lastSyncedSignatureRef.current !== sig)) {
      lastSyncedSignatureRef.current = sig;
      selectBlockForEditing(selectedBlock);
    }
  }, [selectedBlock, dirty, selectBlockForEditing]);

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  // Fetch Source Evidence asynchronously for the active frame
  useEffect(() => {
    if (!videoId || !activeFrameToLoad || activeFrameToLoad === "manual_entry") {
      return;
    }
    let active = true;
    const controller = new AbortController();
    getFrameEvidence(videoId, activeFrameToLoad, controller.signal)
      .then((res) => {
        if (active) {
          setEvidence(res);
          setEvidenceError(null);
          setImgLoadFailed(false);
          setImgNotice(null);
        }
      })
      .catch((err) => {
        if (active && !controller.signal.aborted) {
          setEvidence(null);
          setEvidenceError(err instanceof ApiError ? err.message : "Failed to load frame evidence.");
        }
      })
      .finally(() => {
        if (active) setLoadedEvidenceKey(evidenceRequestKey);
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [videoId, activeFrameToLoad, evidenceRequestKey]);

  const loadFrameEvidence = useCallback((frameId: string) => {
    setImgLoadFailed(false);
    setImgNotice(null);
    setEvidenceError(null);
    setEvidenceFrameOverride(frameId);
  }, []);

  const filteredBlocks = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return notesData.blocks.filter((blk) => {
      const eff = getEffectiveStatus(blk);
      if (filter === "pending_review" && eff !== "pending_review") return false;
      if (filter === "low_confidence" && eff !== "low_confidence") return false;
      if (filter === "manually_corrected" && eff !== "manually_corrected") return false;
      if (filter === "verified" && eff !== "verified") return false;
      if (
        filter === "questions" &&
        !["question", "mcq_options", "heading", "solution", "example"].includes(blk.block_type)
      ) {
        return false;
      }
      if (
        filter === "math" &&
        !(
          blk.math_detected ||
          ["mathematical_equation", "handwritten_calculation", "formula", "solution"].includes(blk.block_type)
        )
      ) {
        return false;
      }
      if (q) {
        const hay = `${blk.text_content} ${blk.raw_text_snapshot} ${blk.block_type} ${blk.source_frame_id}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [notesData.blocks, filter, searchQuery]);

  const pushTextChange = (nextVal: string) => {
    setUndoStack((prev) => [...prev.slice(-24), draftText]);
    setRedoStack([]);
    setDraftText(nextVal);
    if (draftType === "mcq_options") {
      setDraftMcqOptions(parseMcqLines(nextVal));
    }
    setDirty(true);
    setSaveState("idle");
  };

  const handleUndo = () => {
    if (undoStack.length === 0) return;
    const prevVal = undoStack[undoStack.length - 1];
    setRedoStack((r) => [...r, draftText]);
    setUndoStack((u) => u.slice(0, -1));
    setDraftText(prevVal);
    setDirty(true);
  };

  const handleRedo = () => {
    if (redoStack.length === 0) return;
    const nextVal = redoStack[redoStack.length - 1];
    setUndoStack((u) => [...u, draftText]);
    setRedoStack((r) => r.slice(0, -1));
    setDraftText(nextVal);
    setDirty(true);
  };

  const insertMathSymbol = (sym: string) => {
    const el = textareaRef.current;
    if (!el) {
      pushTextChange(draftText + sym);
      return;
    }
    const start = el.selectionStart ?? draftText.length;
    const end = el.selectionEnd ?? draftText.length;
    const updated = draftText.slice(0, start) + sym + draftText.slice(end);
    pushTextChange(updated);
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(start + sym.length, start + sym.length);
    });
  };

  const commitBlockSave = useCallback(
    async (explicitStatus?: ReviewVerificationStatus) => {
      if (!selectedBlock) return;
      setSaveState("saving");
      setSaveError(null);
      try {
        const statusToSave =
          explicitStatus ??
          (dirty && draftText !== selectedBlock.text_content && draftStatus === "pending_review"
            ? "manually_corrected"
            : draftStatus);

        const res = await updateNotesBlock(videoId, selectedBlock.block_id, {
          block_type: draftType,
          text_content: draftText,
          correction_note: draftNote.trim() || null,
          verification_status: statusToSave,
          expected_version: selectedBlock.version ?? null,
          mcq_options: draftType === "mcq_options" ? draftMcqOptions : undefined,
          visible_marked_answer: draftType === "mcq_options" ? draftMarkedAns.trim() || null : undefined,
        });
        setDraftStatus(
          res.block ? getEffectiveStatus(res.block) : statusToSave
        );
        setDirty(false);
        setSaveState("saved");
        setActionMsg(res.message);
        onNotesMutated(res);
      } catch (err) {
        setSaveState("error");
        setSaveError(err instanceof ApiError ? err.message : "Failed to save block changes.");
      }
    },
    [
      selectedBlock,
      dirty,
      draftText,
      draftStatus,
      videoId,
      draftType,
      draftNote,
      draftMcqOptions,
      draftMarkedAns,
      onNotesMutated,
    ]
  );

  // Debounced autosave (950ms after stopping typing when dirty)
  useEffect(() => {
    if (!dirty || !selectedBlock) return;
    const timer = setTimeout(() => {
      void commitBlockSave();
    }, 950);
    return () => clearTimeout(timer);
  }, [dirty, selectedBlock, draftText, draftType, draftNote, draftMcqOptions, draftMarkedAns, commitBlockSave]);

  const handleSaveTitle = async () => {
    const trimmed = titleDraft.trim();
    if (!trimmed) {
      setSaveError("Lecture title cannot be empty.");
      return;
    }
    setSavingTitle(true);
    setSaveError(null);
    try {
      const res = await updateNotesTitle(videoId, {
        project_title: trimmed,
        subject: subjectDraft.trim() || null,
      });
      setActionMsg(res.message);
      setTitleOverride(null);
      setSubjectOverride(null);
      onNotesMutated(res);
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : "Failed to update lecture title.");
    } finally {
      setSavingTitle(false);
    }
  };

  const handleRestoreOriginal = async () => {
    if (!selectedBlock) return;
    setSaveState("saving");
    setSaveError(null);
    try {
      const res = await restoreNotesBlock(videoId, selectedBlock.block_id);
      if (res.block) {
        setDraftText(res.block.text_content);
        setDraftType(res.block.block_type);
        setDraftNote("");
        setDraftStatus(getEffectiveStatus(res.block));
      }
      setDirty(false);
      setSaveState("saved");
      setActionMsg(res.message);
      setTitleOverride(null);
      setSubjectOverride(null);
      onNotesMutated(res);
    } catch (err) {
      setSaveState("error");
      setSaveError(err instanceof ApiError ? err.message : "Failed to restore original OCR text.");
    }
  };

  const handleDeleteBlock = async (blockId: string) => {
    setSaveError(null);
    try {
      const res = await deleteNotesBlock(videoId, blockId);
      setConfirmDeleteId(null);
      setDirty(false);
      setActionMsg(res.message);
      if (res.notes.blocks.length > 0 && selectedBlockId === blockId) {
        selectBlockForEditing(res.notes.blocks[0]);
      }
      onNotesMutated(res);
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : "Failed to delete block.");
    }
  };

  const handleMoveBlock = async (blockId: string, direction: -1 | 1) => {
    const idx = notesData.blocks.findIndex((b) => b.block_id === blockId);
    if (idx < 0) return;
    const targetIdx = idx + direction;
    if (targetIdx < 0 || targetIdx >= notesData.blocks.length) return;
    const nextIds = notesData.blocks.map((b) => b.block_id);
    const [moved] = nextIds.splice(idx, 1);
    nextIds.splice(targetIdx, 0, moved);
    try {
      const res = await reorderNotesBlocks(videoId, nextIds);
      setActionMsg(res.message);
      setTitleOverride(null);
      setSubjectOverride(null);
      onNotesMutated(res);
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : "Failed to reorder blocks.");
    }
  };

  const handleBulkVerify = async () => {
    setSaveError(null);
    try {
      const res = await bulkVerifyNotesBlocks(videoId, {
        include_pending_only: false,
        allow_low_confidence: false,
      });
      if (selectedBlock) {
        const refreshed = res.notes.blocks.find((b) => b.block_id === selectedBlock.block_id);
        if (refreshed) setDraftStatus(getEffectiveStatus(refreshed));
      }
      setActionMsg(res.message);
      setTitleOverride(null);
      setSubjectOverride(null);
      onNotesMutated(res);
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : "Bulk verification failed.");
    }
  };

  const handleCreateBlock = async () => {
    const clean = newBlockText.trim();
    if (!clean) {
      setSaveError("Enter content before creating a new block.");
      return;
    }
    setCreatingBlock(true);
    setSaveError(null);
    try {
      const res = await createNotesBlock(videoId, {
        block_type: newBlockType,
        text_content: clean,
        insert_after_block_id: selectedBlock?.block_id ?? null,
        source_frame_id:
          selectedBlock?.source_frame_id && selectedBlock.source_frame_id !== "manual_entry"
            ? selectedBlock.source_frame_id
            : null,
      });
      setAddOpen(false);
      setNewBlockText("");
      if (res.block) {
        selectBlockForEditing(res.block);
      }
      setActionMsg(res.message);
      setTitleOverride(null);
      setSubjectOverride(null);
      onNotesMutated(res);
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : "Failed to create block.");
    } finally {
      setCreatingBlock(false);
    }
  };

  const jumpReviewBlock = (dir: -1 | 1) => {
    if (notesData.blocks.length === 0) return;
    const reviewList = notesData.blocks.filter((b) => {
      const st = getEffectiveStatus(b);
      return st === "pending_review" || st === "low_confidence";
    });
    const pool = reviewList.length > 0 ? reviewList : notesData.blocks;
    const curIdx = pool.findIndex((b) => b.block_id === selectedBlock?.block_id);
    const nextIdx =
      curIdx === -1 ? 0 : (curIdx + dir + pool.length) % pool.length;
    selectBlockForEditing(pool[nextIdx]);
  };

  const updateMcqOptionRow = (idx: number, key: "label" | "text", val: string) => {
    const next = draftMcqOptions.map((o, i) => (i === idx ? { ...o, [key]: val } : o));
    setDraftMcqOptions(next);
    const formatted = next
      .filter((o) => o.label.trim())
      .map((o) => `(${o.label.trim().toLowerCase()}) ${o.text.trim()}`.trimEnd())
      .join("\n");
    setUndoStack((prev) => [...prev.slice(-24), draftText]);
    setDraftText(formatted);
    setDirty(true);
    setSaveState("idle");
  };

  const addMcqOptionRow = () => {
    const nextChar = String.fromCharCode(97 + draftMcqOptions.length);
    const next = [...draftMcqOptions, { label: nextChar, text: "" }];
    setDraftMcqOptions(next);
    setDirty(true);
  };

  const verifiedPct =
    reviewProgress.total_blocks > 0
      ? Math.round(
          ((reviewProgress.verified_count + reviewProgress.manually_corrected_count) /
            reviewProgress.total_blocks) *
            100
        )
      : 0;

  const activeSourceImg = useMemo(() => {
    if (evidence) {
      return preferCleanBoard && evidence.clean_board_url
        ? evidence.clean_board_url
        : evidence.image_url;
    }
    if (selectedBlock) {
      return preferCleanBoard && selectedBlock.image_url
        ? selectedBlock.image_url
        : selectedBlock.fallback_image_url || selectedBlock.image_url || null;
    }
    return null;
  }, [evidence, preferCleanBoard, selectedBlock]);

  return (
    <div className="space-y-4">
      {/* Editable Lecture Header + Review Progress */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5 space-y-3">
        <div className="flex flex-wrap items-end gap-2.5">
          <div className="flex-1 min-w-[200px]">
            <label className="block text-[11px] font-medium text-slate-400 mb-1">
              Lecture Title (Used in Student PDF Header)
            </label>
            <input
              type="text"
              value={titleDraft}
              onChange={(e) => setTitleOverride(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm font-semibold text-white focus:border-violet-500 focus:outline-none"
            />
          </div>
          <div className="w-44">
            <label className="block text-[11px] font-medium text-slate-400 mb-1">
              Subject (Optional)
            </label>
            <input
              type="text"
              value={subjectDraft}
              onChange={(e) => setSubjectOverride(e.target.value)}
              placeholder="Mathematics"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200 focus:border-violet-500 focus:outline-none"
            />
          </div>
          <button
            type="button"
            disabled={savingTitle}
            onClick={() => void handleSaveTitle()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/45 bg-violet-600/25 px-3 py-1.5 text-xs font-semibold text-violet-100 hover:bg-violet-600/40 disabled:opacity-50"
          >
            {savingTitle ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            <span>Save Title</span>
          </button>
        </div>

        {/* Review Progress Bar & Stats */}
        <div className="space-y-1.5 border-t border-slate-800/90 pt-2.5 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-3 text-[11px]">
              <span className="font-semibold text-slate-200">
                Review Progress: {verifiedPct}% ({reviewProgress.verified_count + reviewProgress.manually_corrected_count}/{reviewProgress.total_blocks})
              </span>
              <span className="text-emerald-300">Verified: {reviewProgress.verified_count}</span>
              <span className="text-violet-300">Corrected: {reviewProgress.manually_corrected_count}</span>
              <span className="text-slate-300">Pending: {reviewProgress.pending_review_count}</span>
              <span className="text-amber-300">Low Conf: {reviewProgress.low_confidence_count}</span>
              {reviewProgress.manually_added_count > 0 && (
                <span className="text-cyan-300">Manual Blocks: {reviewProgress.manually_added_count}</span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={() => jumpReviewBlock(-1)}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 hover:border-slate-500"
              >
                <ChevronLeft className="h-3 w-3" />
                <span>Prev Review</span>
              </button>
              <button
                type="button"
                onClick={() => jumpReviewBlock(1)}
                className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-200 hover:border-slate-500"
              >
                <span>Next Review</span>
                <ChevronRight className="h-3 w-3" />
              </button>
              <button
                type="button"
                onClick={() => void handleBulkVerify()}
                className="inline-flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-200 hover:bg-emerald-500/25"
              >
                <CheckCheck className="h-3 w-3" />
                <span>Verify Eligible Blocks</span>
              </button>
              <button
                type="button"
                onClick={() => setAddOpen((v) => !v)}
                className="inline-flex items-center gap-1 rounded-md border border-blue-500/40 bg-blue-500/15 px-2.5 py-1 text-[11px] font-semibold text-blue-100 hover:bg-blue-500/25"
              >
                <Plus className="h-3 w-3" />
                <span>Add Block</span>
              </button>
            </div>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full rounded-full bg-gradient-to-r from-violet-500 to-emerald-400 transition-all"
              style={{ width: `${verifiedPct}%` }}
            />
          </div>
        </div>
      </div>

      {/* Add Manual Block Composer */}
      {addOpen && (
        <div className="rounded-xl border border-blue-500/40 bg-blue-950/20 p-3.5 space-y-2.5 text-xs">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-blue-100">
              Insert New Manual Block {selectedBlock ? `(after #${selectedBlock.sequence_number})` : ""}
            </span>
            <select
              value={newBlockType}
              onChange={(e) => setNewBlockType(e.target.value as NoteBlockType)}
              className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100"
            >
              {BLOCK_TYPE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <textarea
            rows={3}
            value={newBlockText}
            onChange={(e) => setNewBlockText(e.target.value)}
            placeholder="Enter exact board text, missing MCQ option, formula (e.g. 3/4, 2^5), or Hindi/English content..."
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2 text-xs text-white focus:border-blue-500 focus:outline-none"
          />
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setAddOpen(false)}
              className="rounded-md border border-slate-700 px-3 py-1 text-slate-300 hover:text-white"
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={creatingBlock}
              onClick={() => void handleCreateBlock()}
              className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-3 py-1 font-semibold text-white hover:bg-blue-500 disabled:opacity-50"
            >
              {creatingBlock ? <Loader2 className="h-3 w-3 animate-spin" /> : <Plus className="h-3 w-3" />}
              <span>Insert Block</span>
            </button>
          </div>
        </div>
      )}

      {/* Feedback Banner */}
      {(saveError || actionMsg) && (
        <div
          className={`flex items-center justify-between rounded-lg border px-3 py-2 text-xs ${
            saveError
              ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
              : "border-emerald-500/35 bg-emerald-500/10 text-emerald-200"
          }`}
        >
          <span>{saveError || actionMsg}</span>
          {saveState === "error" && (
            <button
              type="button"
              onClick={() => void commitBlockSave()}
              className="rounded bg-rose-500/30 px-2 py-0.5 font-semibold text-white hover:bg-rose-500/50"
            >
              Retry Save
            </button>
          )}
        </div>
      )}

      {/* Search & Review Filters */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
        <div className="flex flex-wrap items-center gap-1">
          {(
            [
              ["all", "All"],
              ["pending_review", "Pending Review"],
              ["low_confidence", "Low Confidence"],
              ["manually_corrected", "Manually Corrected"],
              ["verified", "Verified"],
              ["questions", "Questions & MCQs"],
              ["math", "Math & Formulas"],
            ] as [EditorFilter, string][]
          ).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setFilter(id)}
              className={`rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors ${
                filter === id
                  ? "border-violet-500/60 bg-violet-600/25 text-white"
                  : "border-slate-800 bg-slate-900 text-slate-400 hover:text-slate-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="relative w-56">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-slate-500" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search Hindi, English, formulas..."
            className="w-full rounded-lg border border-slate-800 bg-slate-950 pl-8 pr-2.5 py-1.5 text-xs text-slate-200 placeholder:text-slate-500 focus:border-violet-500 focus:outline-none"
          />
        </div>
      </div>

      {/* Main Responsive Split: Block Navigator (left) + Side-by-Side Source Verification & Editor (right) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Chronological Block Navigator */}
        <div className="lg:col-span-4 max-h-[60vh] overflow-y-auto space-y-2 pr-1">
          {filteredBlocks.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-center text-xs text-slate-400">
              No notes blocks match this filter or search query.
            </div>
          ) : (
            filteredBlocks.map((blk) => {
              const eff = getEffectiveStatus(blk);
              const isSelected = selectedBlock?.block_id === blk.block_id;
              return (
                <div
                  key={blk.block_id}
                  onClick={() => selectBlockForEditing(blk)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") selectBlockForEditing(blk);
                  }}
                  className={`cursor-pointer rounded-xl border p-2.5 text-xs transition-colors ${
                    isSelected
                      ? "border-violet-500/80 bg-violet-950/35"
                      : "border-slate-800 bg-slate-900/60 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="rounded bg-violet-500/20 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-violet-200">
                        #{blk.sequence_number}
                      </span>
                      <span className="font-medium text-slate-200 capitalize">
                        {blk.block_type.replace(/_/g, " ")}
                      </span>
                      {blk.is_manually_added && (
                        <span className="rounded-full bg-cyan-500/15 px-1.5 py-0.5 text-[10px] text-cyan-200">
                          Manual
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-0.5" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        title="Move block up"
                        disabled={blk.sequence_number <= 1}
                        onClick={() => void handleMoveBlock(blk.block_id, -1)}
                        className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white disabled:opacity-30"
                      >
                        <ArrowUp className="h-3 w-3" />
                      </button>
                      <button
                        type="button"
                        title="Move block down"
                        disabled={blk.sequence_number >= notesData.blocks.length}
                        onClick={() => void handleMoveBlock(blk.block_id, 1)}
                        className="rounded p-0.5 text-slate-400 hover:bg-slate-800 hover:text-white disabled:opacity-30"
                      >
                        <ArrowDown className="h-3 w-3" />
                      </button>
                    </div>
                  </div>

                  <p className="mt-1.5 line-clamp-2 text-[11px] text-slate-300">
                    {blk.text_content || "[Board image evidence]"}
                  </p>

                  <div className="mt-2 flex flex-wrap items-center justify-between gap-1 text-[10px]">
                    <span className="inline-flex items-center gap-1 text-slate-400">
                      <Clock className="h-2.5 w-2.5" />
                      {blk.formatted_timestamp}
                    </span>
                    <div className="flex items-center gap-1">
                      {blk.mcq_metadata?.incomplete_sequence && (
                        <span className="rounded-full bg-rose-500/20 px-1.5 py-0.5 text-rose-200">
                          Incomplete MCQ
                        </span>
                      )}
                      {eff === "verified" ? (
                        <span className="inline-flex items-center gap-0.5 rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">
                          <CheckCircle2 className="h-2.5 w-2.5" />
                          Verified
                        </span>
                      ) : eff === "manually_corrected" ? (
                        <span className="rounded-full bg-violet-500/20 px-1.5 py-0.5 text-violet-200">
                          Corrected
                        </span>
                      ) : eff === "low_confidence" ? (
                        <span className="inline-flex items-center gap-0.5 rounded-full bg-amber-500/20 px-1.5 py-0.5 text-amber-200">
                          <AlertTriangle className="h-2.5 w-2.5" />
                          Low Conf ({blk.ocr_confidence.toFixed(0)}%)
                        </span>
                      ) : (
                        <span className="rounded-full bg-slate-800 px-1.5 py-0.5 text-slate-300">
                          Pending Review
                        </span>
                      )}
                    </div>
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* Side-by-Side Source Evidence + Active Block Editor */}
        <div className="lg:col-span-8">
          {!selectedBlock ? (
            <div className="flex h-64 items-center justify-center rounded-xl border border-slate-800 bg-slate-900/50 text-xs text-slate-400">
              Select a reconstructed block to verify against source evidence and edit.
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3 xl:grid-cols-12 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5">
              {/* LEFT SIDE: Source Board Evidence Viewer */}
              <div className="xl:col-span-5 space-y-2.5 border-b xl:border-b-0 xl:border-r border-slate-800 pb-3 xl:pb-0 xl:pr-3">
                <div className="flex flex-wrap items-center justify-between gap-1 text-xs">
                  <span className="font-semibold text-slate-100 inline-flex items-center gap-1">
                    <ImageIcon className="h-3.5 w-3.5 text-blue-400" />
                    Source Evidence
                  </span>
                  <span className="font-mono text-[11px] text-slate-400">
                    {evidence ? `${evidence.frame_id} · ${evidence.formatted_timestamp}` : `${selectedBlock.source_frame_id} · ${selectedBlock.formatted_timestamp}`}
                  </span>
                </div>

                {/* Zoom & Frame Navigation Controls */}
                <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px]">
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      disabled={!evidence?.prev_frame_id || evidenceLoading}
                      onClick={() => evidence?.prev_frame_id && void loadFrameEvidence(evidence.prev_frame_id)}
                      className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-slate-200 hover:border-slate-500 disabled:opacity-40"
                    >
                      <ChevronLeft className="h-3 w-3" />
                      Prev
                    </button>
                    <button
                      type="button"
                      disabled={!evidence?.next_frame_id || evidenceLoading}
                      onClick={() => evidence?.next_frame_id && void loadFrameEvidence(evidence.next_frame_id)}
                      className="inline-flex items-center gap-0.5 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-slate-200 hover:border-slate-500 disabled:opacity-40"
                    >
                      Next
                      <ChevronRight className="h-3 w-3" />
                    </button>
                  </div>

                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => setZoom((z) => Math.max(0.75, +(z - 0.25).toFixed(2)))}
                      title="Zoom out"
                      className="rounded border border-slate-700 bg-slate-950 p-1 text-slate-300 hover:text-white"
                    >
                      <ZoomOut className="h-3 w-3" />
                    </button>
                    <span className="w-9 text-center font-mono text-[10px] text-slate-300">
                      {Math.round(zoom * 100)}%
                    </span>
                    <button
                      type="button"
                      onClick={() => setZoom((z) => Math.min(2.5, +(z + 0.25).toFixed(2)))}
                      title="Zoom in"
                      className="rounded border border-slate-700 bg-slate-950 p-1 text-slate-300 hover:text-white"
                    >
                      <ZoomIn className="h-3 w-3" />
                    </button>
                    {activeSourceImg && (
                      <button
                        type="button"
                        onClick={() =>
                          onInspectFullscreen({
                            title: `Block #${selectedBlock.sequence_number} · ${evidence?.frame_id ?? selectedBlock.source_frame_id} (${evidence?.formatted_timestamp ?? selectedBlock.formatted_timestamp})`,
                            url: resolveProxyAssetUrl(activeSourceImg),
                          })
                        }
                        title="Fullscreen preview"
                        className="rounded border border-slate-700 bg-slate-950 p-1 text-slate-300 hover:text-white"
                      >
                        <Maximize2 className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                </div>

                {/* Clean Board vs Original Frame Switcher */}
                {(evidence?.clean_board_url || (selectedBlock.image_url && selectedBlock.fallback_image_url)) && (
                  <div className="flex items-center gap-1 text-[10px]">
                    <button
                      type="button"
                      onClick={() => {
                        setPreferCleanBoard(true);
                        setImgLoadFailed(false);
                        setImgNotice(null);
                      }}
                      className={`flex-1 rounded border py-1 ${
                        preferCleanBoard
                          ? "border-violet-500/60 bg-violet-500/20 text-violet-100"
                          : "border-slate-800 bg-slate-950 text-slate-400"
                      }`}
                    >
                      Clean Board View
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setPreferCleanBoard(false);
                        setImgLoadFailed(false);
                        setImgNotice(null);
                      }}
                      className={`flex-1 rounded border py-1 ${
                        !preferCleanBoard
                          ? "border-blue-500/60 bg-blue-500/20 text-blue-100"
                          : "border-slate-800 bg-slate-950 text-slate-400"
                      }`}
                    >
                      Original Raw Frame
                    </button>
                  </div>
                )}

                {evidenceError && (
                  <div className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-200">
                    {evidenceError}
                  </div>
                )}
                {imgNotice && (
                  <div className="rounded border border-blue-500/40 bg-blue-500/10 px-2 py-1 text-[10px] text-blue-200">
                    {imgNotice}
                  </div>
                )}

                {/* Zoomable Evidence Viewport */}
                <div className="max-h-64 overflow-auto rounded-lg border border-slate-800 bg-black p-1.5">
                  {evidenceLoading ? (
                    <div className="flex h-40 items-center justify-center text-xs text-slate-400">
                      <Loader2 className="mr-2 h-4 w-4 animate-spin text-blue-400" />
                      Loading frame evidence...
                    </div>
                  ) : imgLoadFailed ? (
                    <div className="flex h-40 flex-col items-center justify-center gap-2 px-4 text-center text-[11px] text-rose-300">
                      <span>Source image could not be loaded for {activeFrameToLoad}.</span>
                      <button
                        type="button"
                        onClick={() => {
                          setImgLoadFailed(false);
                          setPreferCleanBoard(false);
                        }}
                        className="rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-slate-200 hover:text-white"
                      >
                        Retry Original Frame
                      </button>
                    </div>
                  ) : activeSourceImg ? (
                    /* eslint-disable-next-line @next/next/no-img-element */
                    <img
                      src={resolveProxyAssetUrl(activeSourceImg)}
                      alt={`Source board frame ${selectedBlock.source_frame_id}`}
                      onError={() => {
                        const rawFallback = evidence?.image_url ?? selectedBlock.fallback_image_url ?? null;
                        if (preferCleanBoard && rawFallback && activeSourceImg !== rawFallback) {
                          setPreferCleanBoard(false);
                          setImgNotice("Clean board composite unavailable; displaying original raw frame.");
                        } else {
                          setImgLoadFailed(true);
                        }
                      }}
                      style={{ transform: `scale(${zoom})`, transformOrigin: "top left" }}
                      className="w-full rounded object-contain transition-transform"
                    />
                  ) : (
                    <div className="flex h-40 items-center justify-center text-center text-[11px] text-slate-500 px-4">
                      Manual text-only block without linked source frame.
                    </div>
                  )}
                </div>

                {/* Original OCR Reference Snapshot (Always Recoverable) */}
                {selectedBlock.raw_text_snapshot && (
                  <div className="rounded-lg border border-slate-800 bg-slate-950/90 p-2 text-[11px]">
                    <div className="flex items-center justify-between text-slate-400 mb-1">
                      <span>Original OCR Text Reference</span>
                      <span>{selectedBlock.ocr_confidence.toFixed(0)}% conf</span>
                    </div>
                    <pre className="max-h-24 overflow-y-auto whitespace-pre-wrap font-sans text-slate-300">
                      {selectedBlock.raw_text_snapshot}
                    </pre>
                  </div>
                )}

                {/* Neighboring Frame OCR Comparison */}
                {evidence && evidence.neighbor_candidates.length > 0 && (
                  <div className="text-[11px]">
                    <button
                      type="button"
                      onClick={() => setShowNeighbors((s) => !s)}
                      className="text-blue-300 hover:text-blue-200 underline"
                    >
                      {showNeighbors ? "Hide Neighboring Frame OCR" : `Compare Neighboring Frames (${evidence.neighbor_candidates.length})`}
                    </button>
                    {showNeighbors && (
                      <div className="mt-1.5 max-h-32 overflow-y-auto space-y-1.5">
                        {evidence.neighbor_candidates.map((nb) => (
                          <div key={nb.frame_id} className="rounded border border-slate-800 bg-slate-950 p-1.5">
                            <div className="flex items-center justify-between text-[10px] text-slate-400">
                              <button
                                type="button"
                                onClick={() => void loadFrameEvidence(nb.frame_id)}
                                className="text-blue-300 hover:underline font-mono"
                              >
                                {nb.frame_id} ({nb.formatted_timestamp})
                              </button>
                              <span>{nb.ocr_confidence}%</span>
                            </div>
                            <p className="mt-0.5 line-clamp-2 text-slate-300">{nb.ocr_text || "[Empty OCR]"}</p>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* RIGHT SIDE: Editable Content + Math & MCQ Controls */}
              <div className="xl:col-span-7 space-y-3 text-xs">
                {/* Editor Top Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <Edit3 className="h-3.5 w-3.5 text-violet-300" />
                    <span className="font-semibold text-white">
                      Edit Block #{selectedBlock.sequence_number}
                    </span>
                    <span className="font-mono text-[10px] text-slate-400">v{selectedBlock.version ?? 1}</span>
                  </div>

                  <div className="flex items-center gap-1.5 text-[11px]">
                    {saveState === "saving" && (
                      <span className="inline-flex items-center gap-1 text-blue-300">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        Saving...
                      </span>
                    )}
                    {dirty && saveState !== "saving" && (
                      <span className="text-amber-300">Unsaved changes</span>
                    )}
                    {saveState === "saved" && !dirty && (
                      <span className="inline-flex items-center gap-1 text-emerald-300">
                        <CheckCircle2 className="h-3 w-3" />
                        Saved
                      </span>
                    )}
                    <button
                      type="button"
                      disabled={undoStack.length === 0}
                      onClick={handleUndo}
                      title="Undo"
                      className="rounded border border-slate-700 bg-slate-950 p-1 text-slate-300 hover:text-white disabled:opacity-35"
                    >
                      <Undo2 className="h-3 w-3" />
                    </button>
                    <button
                      type="button"
                      disabled={redoStack.length === 0}
                      onClick={handleRedo}
                      title="Redo"
                      className="rounded border border-slate-700 bg-slate-950 p-1 text-slate-300 hover:text-white disabled:opacity-35"
                    >
                      <Redo2 className="h-3 w-3" />
                    </button>
                  </div>
                </div>

                {/* Type + Review Status Row */}
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">Block Type</label>
                    <select
                      value={draftType}
                      onChange={(e) => {
                        const nt = e.target.value as NoteBlockType;
                        setDraftType(nt);
                        if (nt === "mcq_options" && draftMcqOptions.length === 0) {
                          setDraftMcqOptions(parseMcqLines(draftText));
                        }
                        setDirty(true);
                      }}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                    >
                      {BLOCK_TYPE_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">Verification Status</label>
                    <select
                      value={draftStatus}
                      onChange={(e) => {
                        setDraftStatus(e.target.value as ReviewVerificationStatus);
                        setDirty(true);
                      }}
                      className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                    >
                      {VERIFICATION_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                {/* Math Symbol Toolbar */}
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-1 rounded-lg border border-slate-800 bg-slate-950/90 p-1.5">
                    <span className="mr-1 text-[10px] font-medium text-slate-400">Math:</span>
                    {MATH_SYMBOLS.map((sym) => (
                      <button
                        key={sym}
                        type="button"
                        onClick={() => insertMathSymbol(sym)}
                        className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 font-mono text-[11px] text-slate-200 hover:border-violet-500/60 hover:text-white"
                      >
                        {sym}
                      </button>
                    ))}
                  </div>
                </div>

                {/* Structured MCQ Verification Warning & Helper */}
                {draftType === "mcq_options" && (
                  <div className="rounded-lg border border-slate-800 bg-slate-950/80 p-2.5 space-y-2">
                    {selectedBlock.mcq_metadata?.incomplete_sequence && (
                      <div className="flex items-start gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200">
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5 text-amber-400" />
                        <span>{selectedBlock.mcq_metadata.warning}</span>
                      </div>
                    )}
                    <div className="flex items-center justify-between text-[11px] text-slate-300">
                      <span className="font-medium">Structured MCQ Options</span>
                      <button
                        type="button"
                        onClick={addMcqOptionRow}
                        className="inline-flex items-center gap-1 rounded border border-slate-700 px-2 py-0.5 text-[10px] hover:border-blue-500"
                      >
                        <Plus className="h-2.5 w-2.5" />
                        Add Option
                      </button>
                    </div>
                    <div className="space-y-1.5">
                      {draftMcqOptions.map((opt, i) => (
                        <div key={`${opt.label}:${i}`} className="flex items-center gap-1.5">
                          <input
                            type="text"
                            value={opt.label}
                            onChange={(e) => updateMcqOptionRow(i, "label", e.target.value)}
                            className="w-10 rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-center font-mono text-xs text-violet-200"
                          />
                          <input
                            type="text"
                            value={opt.text}
                            onChange={(e) => updateMcqOptionRow(i, "text", e.target.value)}
                            placeholder="Option text from board..."
                            className="flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-white"
                          />
                        </div>
                      ))}
                    </div>
                    <div className="flex items-center gap-2 pt-1">
                      <label className="text-[11px] text-slate-400">Visible Marked Answer on Board:</label>
                      <input
                        type="text"
                        value={draftMarkedAns}
                        onChange={(e) => {
                          setDraftMarkedAns(e.target.value);
                          setDirty(true);
                        }}
                        placeholder="e.g. b (leave blank if unmarked)"
                        className="w-48 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-200"
                      />
                    </div>
                  </div>
                )}

                {/* Main Bilingual / Math / Notes Textarea */}
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">
                    Editable Content (Supports Hindi Devanagari, English &amp; Math Fractions e.g. 3/4, 2^5)
                  </label>
                  <textarea
                    ref={textareaRef}
                    rows={7}
                    value={draftText}
                    onChange={(e) => pushTextChange(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2.5 font-sans text-sm leading-relaxed text-white focus:border-violet-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">Correction / Verification Note</label>
                  <input
                    type="text"
                    value={draftNote}
                    onChange={(e) => {
                      setDraftNote(e.target.value);
                      setDirty(true);
                    }}
                    placeholder="Optional note (e.g. Recovered hidden option (c) from source board)"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
                  />
                </div>

                {/* Action Footer */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-2.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    {!selectedBlock.is_manually_added && (
                      <button
                        type="button"
                        onClick={() => void handleRestoreOriginal()}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-[11px] text-slate-200 hover:border-amber-500/40"
                      >
                        <RotateCcw className="h-3 w-3" />
                        <span>Restore Original</span>
                      </button>
                    )}

                    {confirmDeleteId === selectedBlock.block_id ? (
                      <div className="inline-flex items-center gap-1 rounded-lg border border-rose-500/50 bg-rose-500/15 px-2 py-1 text-[11px]">
                        <span className="text-rose-200">Delete block?</span>
                        <button
                          type="button"
                          onClick={() => void handleDeleteBlock(selectedBlock.block_id)}
                          className="rounded bg-rose-600 px-2 py-0.5 font-semibold text-white hover:bg-rose-500"
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="rounded border border-slate-700 px-2 py-0.5 text-slate-200"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(selectedBlock.block_id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-rose-500/35 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-200 hover:bg-rose-500/20"
                      >
                        <Trash2 className="h-3 w-3" />
                        <span>Delete Block</span>
                      </button>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => void commitBlockSave()}
                      className="inline-flex items-center gap-1 rounded-lg border border-violet-500/50 bg-violet-600/30 px-3 py-1.5 text-xs font-semibold text-white hover:bg-violet-600/45"
                    >
                      <Save className="h-3.5 w-3.5" />
                      <span>Save Changes</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => void commitBlockSave("verified")}
                      className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500"
                    >
                      <Sparkles className="h-3.5 w-3.5" />
                      <span>Save &amp; Mark Verified</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
