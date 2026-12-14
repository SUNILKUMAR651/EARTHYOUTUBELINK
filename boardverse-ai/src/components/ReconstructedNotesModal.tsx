"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  Download,
  ExternalLink,
  Eye,
  FileCheck2,
  FileText,
  History,
  Layers,
  Loader2,
  RefreshCw,
  RotateCcw,
  Sparkles,
  X,
} from "lucide-react";
import {
  ApiError,
  cancelBoardReconstruction,
  cancelPdfJob,
  downloadPdfAuthenticated,
  generatePdfNotes,
  getAuthFetchInit,
  getNotesEditorWorkspace,
  getPdfDownloadUrl,
  getPdfHistory,
  getPdfPreviewUrl,
  getPdfStatus,
  getReconstructionStatus,
  openPdfPreviewTabAuthenticated,
  regeneratePdfNotes,
  resolveBackendAssetUrl,
  retryBoardReconstruction,
  retryPdfJob,
  startBoardReconstruction,
} from "@/lib/api";
import { BoardNotesEditorPanel } from "@/components/BoardNotesEditorPanel";
import { CoverageReportPanel } from "@/components/CoverageReportPanel";
import { OUTPUT_MODE_OPTIONS } from "@/lib/constants";
import { formatFileSize } from "@/lib/validation";
import type {
  NotesEditorMutationResponse,
  OutputMode,
  PDFHistoryItem,
  PDFJobStatusResponse,
  ProjectDraft,
  ReconstructedNotesResponse,
  ReconstructionJobStatusResponse,
  ReviewProgressSummary,
} from "@/types/project";

interface ReconstructedNotesModalProps {
  open: boolean;
  project: ProjectDraft;
  initialTab?: "notes" | "coverage" | "pdf";
  onClose: () => void;
  onReviewUncertain?: () => void;
  onUpdated?: () => void;
}

const ACTIVE_PDF_STAGES = new Set([
  "waiting",
  "preparing_content",
  "reconstructing_board",
  "processing_equations",
  "processing_images",
  "generating_pdf",
  "validating_pdf",
]);

function fallbackProgress(rec: ReconstructedNotesResponse): ReviewProgressSummary {
  let verified = 0;
  let pending = 0;
  let corrected = 0;
  let lowConf = 0;
  let manual = 0;
  for (const b of rec.blocks) {
    if (b.is_manually_added) manual += 1;
    if (b.verification_status === "verified") verified += 1;
    else if (b.verification_status === "manually_corrected" || b.manual_correction_status === "corrected") corrected += 1;
    else if (b.verification_status === "low_confidence" || b.review_status !== "approved") lowConf += 1;
    else pending += 1;
  }
  return {
    total_blocks: rec.blocks.length,
    verified_count: verified,
    pending_review_count: pending,
    manually_corrected_count: corrected,
    low_confidence_count: lowConf,
    manually_added_count: manual,
  };
}

export function ReconstructedNotesModal({
  open,
  project,
  initialTab = "notes",
  onClose,
  onReviewUncertain,
  onUpdated,
}: ReconstructedNotesModalProps) {
  const videoId = project.backendVideoId ?? "";
  const [activeTab, setActiveTab] = useState<"notes" | "coverage" | "pdf">(initialTab);
  const [selectedMode, setSelectedMode] = useState<OutputMode>(
    (project.latestPdfMode as OutputMode | undefined) ?? project.outputMode ?? "hybrid"
  );
  const [notesData, setNotesData] = useState<ReconstructedNotesResponse | null>(null);
  const [reviewProgress, setReviewProgress] = useState<ReviewProgressSummary | null>(null);
  const [reconStatus, setReconStatus] = useState<ReconstructionJobStatusResponse | null>(null);
  const [pdfStatus, setPdfStatus] = useState<PDFJobStatusResponse | null>(null);
  const [pdfHistory, setPdfHistory] = useState<PDFHistoryItem[]>([]);
  const [selectedPdfId, setSelectedPdfId] = useState<string | null>(null);
  const [pdfBlobState, setPdfBlobState] = useState<{
    key: string;
    blobUrl: string | null;
    error: string | null;
  }>({ key: "", blobUrl: null, error: null });
  const [pdfPreviewRetryTick, setPdfPreviewRetryTick] = useState(0);
  const [inspectedFrameUrl, setInspectedFrameUrl] = useState<{
    title: string;
    url: string;
  } | null>(null);
  const [loadedKey, setLoadedKey] = useState<string>("");
  const [refreshTick, setRefreshTick] = useState(0);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false);
  const [confirmDiscardOpen, setConfirmDiscardOpen] = useState(false);

  const requestKey = `${videoId}:${refreshTick}`;
  const loading = open && Boolean(videoId) && loadedKey !== requestKey;

  const refreshData = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  useEffect(() => {
    if (!open || !videoId) return;
    let active = true;
    const controller = new AbortController();

    Promise.all([
      getPdfStatus(videoId, controller.signal),
      getPdfHistory(videoId, controller.signal),
      getReconstructionStatus(videoId, controller.signal),
    ])
      .then(async ([stRes, histRes, reconRes]) => {
        if (!active) return;
        setPdfStatus(stRes);
        setPdfHistory(histRes.items);
        setReconStatus(reconRes);
        if (histRes.items.length > 0) {
          setSelectedPdfId((prev) =>
            prev && histRes.items.some((i) => i.pdf_job_id === prev)
              ? prev
              : histRes.items[0].pdf_job_id
          );
        }
        try {
          const ws = await getNotesEditorWorkspace(videoId, controller.signal);
          if (active) {
            setNotesData(ws.notes);
            setReviewProgress(ws.review_progress);
          }
        } catch (recErr) {
          if (recErr instanceof ApiError && recErr.statusCode === 404) {
            if (active) {
              setNotesData(null);
              setReviewProgress(null);
            }
          } else {
            throw recErr;
          }
        }
        if (active) setErrorMsg(null);
      })
      .catch((err) => {
        if (!active || controller.signal.aborted) return;
        setErrorMsg(
          err instanceof ApiError
            ? err.message
            : "Failed to load reconstructed notes or PDF status."
        );
      })
      .finally(() => {
        if (active) setLoadedKey(requestKey);
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [open, videoId, requestKey]);

  const isPdfRunning = Boolean(
    pdfStatus && ACTIVE_PDF_STAGES.has(pdfStatus.status)
  );
  const isReconRunning = Boolean(
    reconStatus && ACTIVE_PDF_STAGES.has(reconStatus.status)
  );

  useEffect(() => {
    if (!open || !videoId || !isReconRunning) return;
    const timer = setInterval(() => {
      void getReconstructionStatus(videoId)
        .then((st) => {
          setReconStatus(st);
          if (!ACTIVE_PDF_STAGES.has(st.status)) {
            refreshData();
            onUpdated?.();
          }
        })
        .catch(() => {});
    }, 900);
    return () => clearInterval(timer);
  }, [open, videoId, isReconRunning, refreshData, onUpdated]);

  useEffect(() => {
    if (!open || !videoId || !isPdfRunning) return;
    const timer = setInterval(() => {
      void getPdfStatus(videoId)
        .then((st) => {
          setPdfStatus(st);
          if (!ACTIVE_PDF_STAGES.has(st.status)) {
            if (st.latest_pdf) setSelectedPdfId(st.latest_pdf.pdf_job_id);
            refreshData();
            onUpdated?.();
          }
        })
        .catch(() => {});
    }, 900);
    return () => clearInterval(timer);
  }, [open, videoId, isPdfRunning, refreshData, onUpdated]);

  const handleNotesMutated = useCallback(
    (res: NotesEditorMutationResponse) => {
      setNotesData(res.notes);
      setReviewProgress(res.review_progress);
      if (videoId) {
        void Promise.all([getPdfStatus(videoId), getPdfHistory(videoId)])
          .then(([stRes, histRes]) => {
            setPdfStatus(stRes);
            setPdfHistory(histRes.items);
          })
          .catch(() => {});
      }
      onUpdated?.();
    },
    [videoId, onUpdated]
  );

  const handleReconstruct = async (force = true) => {
    if (!videoId) return;
    setBusyAction("reconstruct");
    setErrorMsg(null);
    try {
      const st = await startBoardReconstruction(videoId, {
        project_id: project.id,
        force_reconstruct: force,
      });
      setReconStatus(st);
      if (!ACTIVE_PDF_STAGES.has(st.status)) {
        refreshData();
        onUpdated?.();
      }
    } catch (err) {
      if (err instanceof ApiError && err.statusCode === 409) {
        const liveSt = await getReconstructionStatus(videoId).catch(() => null);
        if (liveSt) setReconStatus(liveSt);
      }
      setErrorMsg(err instanceof ApiError ? err.message : "Reconstruction failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleCancelReconstruction = async () => {
    if (!videoId) return;
    setBusyAction("recon-cancel");
    try {
      const st = await cancelBoardReconstruction(videoId);
      setReconStatus(st);
      refreshData();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to cancel reconstruction.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleRetryReconstruction = async () => {
    if (!videoId) return;
    setBusyAction("reconstruct");
    setErrorMsg(null);
    try {
      const st = await retryBoardReconstruction(videoId);
      setReconStatus(st);
      if (!ACTIVE_PDF_STAGES.has(st.status)) {
        refreshData();
        onUpdated?.();
      }
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to retry reconstruction.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleCancelPdf = async () => {
    if (!videoId) return;
    setBusyAction("pdf-cancel");
    try {
      const st = await cancelPdfJob(videoId);
      setPdfStatus(st);
      refreshData();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to cancel PDF generation.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleRetryPdf = async () => {
    if (!videoId) return;
    setBusyAction("pdf");
    setErrorMsg(null);
    try {
      const st = await retryPdfJob(videoId);
      setPdfStatus(st);
      if (st.pdf_ready && st.latest_pdf) {
        setSelectedPdfId(st.latest_pdf.pdf_job_id);
        setActiveTab("pdf");
        refreshData();
        onUpdated?.();
      }
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to retry PDF generation.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleGeneratePdf = async (regenerate = false) => {
    if (!videoId) return;
    setBusyAction("pdf");
    setErrorMsg(null);
    try {
      const fn = regenerate ? regeneratePdfNotes : generatePdfNotes;
      const st = await fn(videoId, {
        output_mode: selectedMode,
        project_id: project.id,
        force_regenerate: regenerate,
      });
      setPdfStatus(st);
      if (st.pdf_ready && st.latest_pdf) {
        setSelectedPdfId(st.latest_pdf.pdf_job_id);
        setActiveTab("pdf");
        refreshData();
        onUpdated?.();
      } else {
        setActiveTab("pdf");
      }
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "PDF generation failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const attemptClose = () => {
    if (hasUnsavedChanges) {
      setConfirmDiscardOpen(true);
      return;
    }
    onClose();
  };

  const activePreviewId = selectedPdfId ?? pdfStatus?.latest_pdf?.pdf_job_id ?? null;
  const previewUrl = videoId && activePreviewId ? getPdfPreviewUrl(videoId, activePreviewId) : null;
  const downloadUrl = videoId && activePreviewId ? getPdfDownloadUrl(videoId, activePreviewId) : null;
  const activeHistoryItem = pdfHistory.find((h) => h.pdf_job_id === activePreviewId) ?? null;
  const pdfRequestKey =
    open && activeTab === "pdf" && previewUrl ? `${previewUrl}:${pdfPreviewRetryTick}` : "";
  const pdfPreviewLoading = Boolean(pdfRequestKey) && pdfBlobState.key !== pdfRequestKey;
  const pdfBlobUrl =
    pdfRequestKey && pdfBlobState.key === pdfRequestKey ? pdfBlobState.blobUrl : null;
  const pdfPreviewError =
    pdfRequestKey && pdfBlobState.key === pdfRequestKey ? pdfBlobState.error : null;

  // Fetch PDF binary cleanly into a same-origin Blob URL so large or outdated historical PDFs
  // render reliably in-browser with explicit loading/error states instead of blank iframe screens.
  useEffect(() => {
    if (!pdfRequestKey || !previewUrl) {
      return;
    }

    let cancelled = false;
    let createdObjectUrl: string | null = null;
    const controller = new AbortController();

    const loadPdfBlob = async () => {
      const fetchOne = async (target: string) => {
        const res = await fetch(
          target,
          getAuthFetchInit({ cache: "no-store", signal: controller.signal })
        );
        if (!res.ok) {
          let detail = `Failed to load PDF preview (HTTP ${res.status}).`;
          try {
            const payload = (await res.json()) as { detail?: string };
            if (payload?.detail) detail = payload.detail;
          } catch {
            // Non-JSON response
          }
          throw new ApiError(detail, res.status);
        }
        const buf = await res.arrayBuffer();
        if (buf.byteLength < 128) {
          throw new ApiError("PDF preview response is empty or damaged.", 422);
        }
        return new Blob([buf], { type: "application/pdf" });
      };

      let blob: Blob;
      try {
        blob = await fetchOne(previewUrl);
      } catch (err) {
        if (err instanceof ApiError || controller.signal.aborted) {
          throw err;
        }
        blob = await fetchOne(resolveBackendAssetUrl(previewUrl));
      }
      if (cancelled) return;
      createdObjectUrl = URL.createObjectURL(blob);
      setPdfBlobState({ key: pdfRequestKey, blobUrl: createdObjectUrl, error: null });
    };

    void loadPdfBlob().catch((err) => {
      if (cancelled || controller.signal.aborted) return;
      setPdfBlobState({
        key: pdfRequestKey,
        blobUrl: null,
        error: err instanceof Error ? err.message : "Unable to load PDF preview.",
      });
    });

    return () => {
      cancelled = true;
      controller.abort();
      if (createdObjectUrl) {
        URL.revokeObjectURL(createdObjectUrl);
      }
    };
  }, [pdfRequestKey, previewUrl]);

  if (!open) return null;

  const displayTitle = notesData?.project_title ?? project.title;
  const includedFrames =
    notesData?.included_frames_count ??
    (notesData?.frame_coverage_report?.filter((e) => e.included).length ?? 0);
  const totalCovFrames =
    notesData?.frame_coverage_report?.length ?? notesData?.summary.total_input_frames ?? 0;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`Board Notes Editor & PDF Studio for ${displayTitle}`}
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/90 p-2 backdrop-blur-sm sm:p-4"
    >
      <div className="flex h-[94vh] w-full max-w-7xl flex-col overflow-hidden rounded-2xl border border-slate-800 bg-[#0b1122] shadow-2xl">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-950/70 px-5 py-3.5">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <FileCheck2 className="h-5 w-5 text-violet-400" />
              <h2 className="truncate text-base font-semibold text-white">
                Notes Editor &amp; PDF Studio — {displayTitle}
              </h2>
            </div>
            <p className="mt-0.5 text-xs text-slate-400">
              Chronological visual board reconstruction · Side-by-side source verification · Manual edits persisted to backend
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="PDF Output Mode"
              value={selectedMode}
              onChange={(e) => {
                const nextMode = e.target.value as OutputMode;
                setSelectedMode(nextMode);
                const matching = pdfHistory.find((h) => h.output_mode === nextMode);
                if (matching) {
                  setSelectedPdfId(matching.pdf_job_id);
                }
              }}
              className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-100"
            >
              {OUTPUT_MODE_OPTIONS.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.title} ({opt.badge})
                </option>
              ))}
            </select>

            <button
              type="button"
              disabled={busyAction !== null || isPdfRunning}
              onClick={() => void handleGeneratePdf(Boolean(pdfStatus?.is_outdated))}
              className="inline-flex items-center gap-1.5 rounded-lg bg-gradient-to-r from-violet-600 to-blue-600 px-3 py-1.5 text-xs font-semibold text-white hover:from-violet-500 hover:to-blue-500 disabled:opacity-50"
            >
              {busyAction === "pdf" || isPdfRunning ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Sparkles className="h-3.5 w-3.5" />
              )}
              <span>
                {pdfStatus?.is_outdated
                  ? "Regenerate PDF"
                  : pdfStatus?.pdf_ready
                  ? "Generate Selected Mode"
                  : "Generate PDF"}
              </span>
            </button>

            {downloadUrl && (
              <a
                href={downloadUrl}
                download
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-100 hover:bg-emerald-500/25"
              >
                <Download className="h-3.5 w-3.5" />
                <span>Download PDF</span>
              </a>
            )}

            <button
              type="button"
              onClick={attemptClose}
              aria-label="Close Notes and PDF Studio"
              className="rounded-lg border border-slate-700 bg-slate-900 p-1.5 text-slate-300 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Navigation Tabs */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/90 bg-slate-950/40 px-5 py-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setActiveTab("notes")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition-colors ${
                activeTab === "notes"
                  ? "bg-violet-600/25 text-violet-100 border border-violet-500/40"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <FileText className="h-3.5 w-3.5" />
              <span>Notes Editor &amp; Verify ({notesData?.total_blocks ?? 0})</span>
            </button>

            <button
              type="button"
              onClick={() => setActiveTab("coverage")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition-colors ${
                activeTab === "coverage"
                  ? "bg-emerald-600/25 text-emerald-100 border border-emerald-500/40"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <Layers className="h-3.5 w-3.5" />
              <span>Board Coverage ({includedFrames}/{totalCovFrames})</span>
            </button>

            <button
              type="button"
              onClick={() => setActiveTab("pdf")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition-colors ${
                activeTab === "pdf"
                  ? "bg-blue-600/25 text-blue-100 border border-blue-500/40"
                  : "text-slate-400 hover:text-white"
              }`}
            >
              <Eye className="h-3.5 w-3.5" />
              <span>PDF Preview &amp; History ({pdfHistory.length})</span>
            </button>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busyAction !== null || isReconRunning}
              onClick={() => void handleReconstruct(true)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-200 hover:border-violet-500/40 disabled:opacity-50"
            >
              {busyAction === "reconstruct" || isReconRunning ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <RefreshCw className="h-3 w-3" />
              )}
              <span>{isReconRunning ? "Rebuilding..." : "Rebuild Notes"}</span>
            </button>

            {onReviewUncertain && (notesData?.review_required_blocks ?? 0) > 0 && (
              <button
                type="button"
                onClick={onReviewUncertain}
                className="inline-flex items-center gap-1 rounded-lg border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-xs font-medium text-amber-200 hover:bg-amber-500/25"
              >
                <AlertTriangle className="h-3 w-3" />
                <span>Frame OCR Review</span>
              </button>
            )}
          </div>
        </div>

        {/* Unsaved Changes Prompt / Outdated / Reconstruction & PDF Status / Error Notices */}
        {(confirmDiscardOpen ||
          errorMsg ||
          pdfStatus?.is_outdated ||
          isPdfRunning ||
          isReconRunning ||
          reconStatus?.status === "interrupted" ||
          reconStatus?.status === "failed" ||
          reconStatus?.status === "cancelled" ||
          pdfStatus?.status === "interrupted" ||
          pdfStatus?.status === "failed") && (
          <div className="space-y-2 border-b border-slate-800/80 px-5 py-2.5 text-xs">
            {isReconRunning && reconStatus && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-violet-500/35 bg-violet-500/10 px-3 py-2 text-violet-100">
                <span className="flex items-center gap-2 font-medium">
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-violet-300" />
                  <span>{reconStatus.current_activity}</span>
                </span>
                <div className="flex items-center gap-2">
                  <span className="font-mono">{reconStatus.progress_percent.toFixed(0)}%</span>
                  {reconStatus.can_cancel && (
                    <button
                      type="button"
                      disabled={busyAction !== null}
                      onClick={() => void handleCancelReconstruction()}
                      className="rounded border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 text-[11px] text-rose-100 hover:bg-rose-500/30"
                    >
                      Cancel
                    </button>
                  )}
                </div>
              </div>
            )}
            {(reconStatus?.status === "interrupted" ||
              reconStatus?.status === "failed" ||
              reconStatus?.status === "cancelled") && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-amber-100">
                <span>{reconStatus.current_activity}</span>
                <button
                  type="button"
                  disabled={busyAction !== null}
                  onClick={() => void handleRetryReconstruction()}
                  className="inline-flex items-center gap-1 rounded bg-amber-500/25 px-2.5 py-1 text-[11px] font-semibold text-amber-50 hover:bg-amber-500/35"
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>Retry Reconstruction</span>
                </button>
              </div>
            )}
            {confirmDiscardOpen && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/50 bg-amber-950/50 px-3 py-2 text-amber-100">
                <span>You have unsaved block edits. Discard pending edits and close?</span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setConfirmDiscardOpen(false)}
                    className="rounded border border-slate-700 px-2.5 py-1 text-slate-200 hover:text-white"
                  >
                    Stay &amp; Save
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setConfirmDiscardOpen(false);
                      onClose();
                    }}
                    className="rounded bg-rose-600 px-2.5 py-1 font-semibold text-white hover:bg-rose-500"
                  >
                    Discard &amp; Close
                  </button>
                </div>
              </div>
            )}
            {errorMsg && (
              <div className="flex items-center gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-rose-200">
                <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
                <span>{errorMsg}</span>
              </div>
            )}
            {pdfStatus?.is_outdated && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-amber-100">
                <span className="flex items-center gap-2">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
                  <span>
                    {pdfStatus.stale_reason ??
                      "Notes edits or OCR corrections were saved after the latest PDF was created."}
                  </span>
                </span>
                <button
                  type="button"
                  disabled={busyAction !== null || isPdfRunning}
                  onClick={() => void handleGeneratePdf(true)}
                  className="inline-flex items-center gap-1 rounded-md bg-amber-500/25 px-2.5 py-1 text-xs font-semibold text-amber-50 hover:bg-amber-500/35"
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>Regenerate PDF Now</span>
                </button>
              </div>
            )}
            {isPdfRunning && pdfStatus && (
              <div className="rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2 text-blue-100">
                <div className="flex items-center justify-between gap-2">
                  <span className="flex items-center gap-2 font-medium">
                    <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-300" />
                    <span>{pdfStatus.current_activity}</span>
                  </span>
                  <div className="flex items-center gap-2">
                    <span className="font-mono">{pdfStatus.progress_percent.toFixed(0)}%</span>
                    {pdfStatus.can_cancel && (
                      <button
                        type="button"
                        disabled={busyAction !== null}
                        onClick={() => void handleCancelPdf()}
                        className="rounded border border-rose-500/40 bg-rose-500/20 px-2 py-0.5 text-[11px] text-rose-100 hover:bg-rose-500/30"
                      >
                        Cancel PDF
                      </button>
                    )}
                  </div>
                </div>
              </div>
            )}
            {(pdfStatus?.status === "interrupted" || pdfStatus?.status === "failed") && !isPdfRunning && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-rose-100">
                <span>{pdfStatus.error_detail || pdfStatus.current_activity}</span>
                <button
                  type="button"
                  disabled={busyAction !== null}
                  onClick={() => void handleRetryPdf()}
                  className="inline-flex items-center gap-1 rounded bg-amber-500/25 px-2.5 py-1 text-[11px] font-semibold text-amber-50 hover:bg-amber-500/35"
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>Retry PDF</span>
                </button>
              </div>
            )}
          </div>
        )}

        {/* Main Workspace */}
        <div className="flex-1 overflow-y-auto p-4 sm:p-5">
          {loading && !notesData && pdfHistory.length === 0 ? (
            <div className="flex h-64 items-center justify-center text-sm text-slate-400">
              <Loader2 className="mr-2 h-5 w-5 animate-spin text-violet-400" />
              Loading Notes Editor &amp; PDF Studio...
            </div>
          ) : activeTab === "notes" ? (
            notesData ? (
              <BoardNotesEditorPanel
                videoId={videoId}
                notesData={notesData}
                reviewProgress={reviewProgress ?? fallbackProgress(notesData)}
                onNotesMutated={handleNotesMutated}
                onInspectFullscreen={setInspectedFrameUrl}
                onDirtyChange={setHasUnsavedChanges}
              />
            ) : (
              <div className="flex flex-col items-center justify-center gap-3 rounded-2xl border border-slate-800 bg-slate-900/40 p-10 text-center">
                <FileText className="h-10 w-10 text-violet-400" />
                <p className="text-sm font-medium text-white">
                  Chronological board notes have not been generated yet.
                </p>
                <p className="max-w-md text-xs text-slate-400">
                  Click <strong>Generate Reconstructed Notes</strong> or <strong>Generate PDF</strong> to convert
                  your OCR results and manual corrections into editable board notes without re-running OCR.
                </p>
                <button
                  type="button"
                  disabled={busyAction !== null}
                  onClick={() => void handleReconstruct(false)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-violet-600 px-4 py-2 text-xs font-semibold text-white hover:bg-violet-500"
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>Generate Reconstructed Notes</span>
                </button>
              </div>
            )
          ) : activeTab === "coverage" ? (
            notesData ? (
              <CoverageReportPanel
                videoId={videoId}
                notesData={notesData}
                onNotesMutated={handleNotesMutated}
              />
            ) : (
              <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-8 text-center text-xs text-slate-400">
                Generate reconstructed notes first to inspect frame coverage.
              </div>
            )
          ) : (
            <div className="grid grid-cols-1 gap-4 lg:h-[calc(94vh-235px)] lg:min-h-[540px] lg:grid-cols-12 lg:overflow-hidden">
              {/* Left History Sidebar */}
              <div className="flex max-h-[320px] flex-col gap-2.5 overflow-hidden rounded-xl border border-slate-800/80 bg-slate-900/35 p-3 lg:col-span-4 lg:h-full lg:max-h-none">
                <div className="flex shrink-0 items-center justify-between gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                  <span className="flex items-center gap-2">
                    <History className="h-4 w-4 text-blue-400" />
                    <span>Generated PDF Versions</span>
                  </span>
                  <span className="text-[10px] font-normal text-slate-500">
                    {pdfHistory.length} total
                  </span>
                </div>
                {pdfHistory.length === 0 ? (
                  <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 text-xs text-slate-400">
                    No PDF generated yet. Choose a mode above and click <strong>Generate PDF</strong>.
                  </div>
                ) : (
                  <div className="flex-1 space-y-2 overflow-y-auto pr-1">
                    {pdfHistory.map((item) => {
                      const active = item.pdf_job_id === activePreviewId;
                      return (
                        <div
                          key={item.pdf_job_id}
                          onClick={() => {
                            setSelectedPdfId(item.pdf_job_id);
                            setSelectedMode(item.output_mode);
                          }}
                          role="button"
                          tabIndex={0}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" || e.key === " ") {
                              setSelectedPdfId(item.pdf_job_id);
                              setSelectedMode(item.output_mode);
                            }
                          }}
                          className={`cursor-pointer rounded-xl border p-3 text-xs transition-colors ${
                            active
                              ? "border-blue-500/60 bg-blue-500/15"
                              : "border-slate-800 bg-slate-900/60 hover:border-slate-700"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-white">
                              {OUTPUT_MODE_OPTIONS.find((o) => o.id === item.output_mode)?.title ??
                                item.output_mode}
                            </span>
                            {item.is_outdated ? (
                              <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-200">
                                Outdated
                              </span>
                            ) : (
                              <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-emerald-200">
                                Current
                              </span>
                            )}
                          </div>
                          <p className="mt-1 text-[11px] text-slate-400">
                            {item.page_count} page(s) · {formatFileSize(item.file_size_bytes)} ·{" "}
                            {item.generation_duration_seconds.toFixed(2)}s
                          </p>
                          <p className="mt-0.5 text-[10px] text-slate-500">
                            {new Date(item.created_at).toLocaleString()}
                          </p>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* Right Inline A4 PDF Preview */}
              <div className="flex min-h-[540px] flex-col overflow-hidden rounded-xl border border-slate-800 bg-slate-950 lg:col-span-8 lg:h-full">
                {previewUrl && activeHistoryItem && (
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/80 px-3 py-2 text-[11px] text-slate-300">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-white">
                        {OUTPUT_MODE_OPTIONS.find((o) => o.id === activeHistoryItem.output_mode)?.title ??
                          activeHistoryItem.output_mode}
                      </span>
                      <span className="font-mono text-slate-400">
                        {activeHistoryItem.pdf_job_id}
                      </span>
                      <span>
                        {activeHistoryItem.page_count} page(s) · {formatFileSize(activeHistoryItem.file_size_bytes)}
                      </span>
                      {activeHistoryItem.is_outdated ? (
                        <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-200">
                          Outdated snapshot (preview preserved)
                        </span>
                      ) : (
                        <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] text-emerald-200">
                          Current
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => {
                          if (videoId) {
                            void openPdfPreviewTabAuthenticated(
                              videoId,
                              activePreviewId,
                              activeHistoryItem?.output_mode
                            ).catch(() => {});
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-slate-200 hover:text-white"
                      >
                        <ExternalLink className="h-3 w-3" />
                        <span>Open Tab</span>
                      </button>
                      {downloadUrl && videoId && (
                        <button
                          type="button"
                          onClick={() => {
                            void downloadPdfAuthenticated(
                              videoId,
                              activePreviewId,
                              activeHistoryItem?.output_mode
                            ).catch(() => {});
                          }}
                          className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-emerald-100 hover:bg-emerald-500/25"
                        >
                          <Download className="h-3 w-3" />
                          <span>Download</span>
                        </button>
                      )}
                    </div>
                  </div>
                )}

                {!previewUrl ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-xs text-slate-400">
                    <FileCheck2 className="h-10 w-10 text-slate-600" />
                    <p>Select or generate a PDF to preview rendered A4 pages.</p>
                  </div>
                ) : pdfPreviewLoading ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-xs text-slate-300">
                    <Loader2 className="h-6 w-6 animate-spin text-blue-400" />
                    <p>Loading PDF preview...</p>
                  </div>
                ) : pdfPreviewError ? (
                  <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8 text-center text-xs text-rose-200">
                    <AlertTriangle className="h-8 w-8 text-rose-400" />
                    <p className="max-w-md font-medium">{pdfPreviewError}</p>
                    <div className="flex flex-wrap items-center justify-center gap-2">
                      <button
                        type="button"
                        onClick={() => setPdfPreviewRetryTick((t) => t + 1)}
                        className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-200 hover:text-white"
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                        <span>Retry Preview</span>
                      </button>
                      {videoId && (
                        <button
                          type="button"
                          onClick={() => void handleGeneratePdf(true)}
                          className="inline-flex items-center gap-1 rounded border border-blue-500/40 bg-blue-500/15 px-3 py-1.5 text-blue-100 hover:bg-blue-500/25"
                        >
                          <Sparkles className="h-3.5 w-3.5" />
                          <span>Regenerate PDF</span>
                        </button>
                      )}
                    </div>
                  </div>
                ) : pdfBlobUrl ? (
                  <div className="flex flex-1 flex-col min-h-[420px]">
                    <div className="flex sm:hidden items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/90 px-3 py-2 text-xs text-slate-300">
                      <span>Mobile PDF Controls</span>
                      {videoId && (
                        <button
                          type="button"
                          onClick={() => {
                            void downloadPdfAuthenticated(
                              videoId,
                              activePreviewId,
                              activeHistoryItem?.output_mode
                            ).catch(() => {});
                          }}
                          className="rounded bg-emerald-600 px-2.5 py-1 font-semibold text-white"
                        >
                          Save PDF
                        </button>
                      )}
                    </div>
                    <iframe
                      key={pdfBlobUrl}
                      title="Generated Lecture PDF Preview"
                      src={`${pdfBlobUrl}#view=FitH`}
                      className="h-full min-h-[420px] sm:min-h-[520px] w-full flex-1 bg-white"
                    />
                  </div>
                ) : null}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Source Frame Fullscreen Lightbox */}
      {inspectedFrameUrl && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/90 p-4"
          onClick={() => setInspectedFrameUrl(null)}
        >
          <div
            className="max-w-5xl space-y-2 rounded-2xl border border-slate-700 bg-slate-950 p-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between text-xs text-slate-200">
              <span className="font-semibold">{inspectedFrameUrl.title}</span>
              <button
                type="button"
                onClick={() => setInspectedFrameUrl(null)}
                className="rounded border border-slate-700 px-2.5 py-0.5 text-slate-300 hover:text-white"
              >
                Close
              </button>
            </div>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={inspectedFrameUrl.url}
              alt={inspectedFrameUrl.title}
              className="max-h-[82vh] w-auto rounded border border-slate-800"
            />
          </div>
        </div>
      )}
    </div>
  );
}
