"use client";

import { CheckSquare, FileCheck2, Film, FolderKanban, ScanText } from "lucide-react";
import { OUTPUT_MODE_OPTIONS } from "@/lib/constants";
import type {
  FrameOverviewStats,
  NotesOverviewStats,
  OCROverviewStats,
  ProjectDraft,
  WorkspaceSettings,
} from "@/types/project";

interface DashboardStatsProps {
  projects: ProjectDraft[];
  settings: WorkspaceSettings;
  frameOverview?: FrameOverviewStats | null;
  ocrOverview?: OCROverviewStats | null;
  notesOverview?: NotesOverviewStats | null;
}

export function DashboardStats({
  projects,
  settings,
  frameOverview,
  ocrOverview,
  notesOverview,
}: DashboardStatsProps) {
  const defaultModeLabel =
    OUTPUT_MODE_OPTIONS.find((m) => m.id === settings.defaultOutputMode)
      ?.title ?? "Hybrid";

  const uploadedCount = projects.filter((p) => Boolean(p.backendVideoId)).length;
  const preparedVideos =
    ocrOverview?.total_prepared_videos ??
    frameOverview?.videos_prepared ??
    uploadedCount;
  const extractedVideoCount =
    ocrOverview?.videos_with_extracted_frames ??
    frameOverview?.videos_with_extracted_frames ??
    projects.filter((p) => p.frameExtractionStatus === "extraction_completed").length;
  const totalSelectedFrames =
    frameOverview?.total_selected_frames ??
    projects.reduce((sum, p) => sum + (p.frameCount ?? 0), 0);
  const runningJobs = frameOverview?.extraction_jobs_running ?? 0;

  const ocrVideos = ocrOverview?.ocr_processed_videos ?? 0;
  const ocrProcessedFrames = ocrOverview?.total_ocr_processed_frames ?? 0;
  const ocrSuccessFrames = ocrOverview?.successful_ocr_results ?? 0;
  const ocrLowConfFrames = ocrOverview?.low_confidence_results ?? 0;
  const ocrReviewFrames =
    ocrOverview?.frames_requiring_review ??
    frameOverview?.frames_requiring_review ??
    0;

  const stats = [
    {
      label: "Prepared & Extracted",
      value: `${extractedVideoCount} / ${preparedVideos}`,
      subtext:
        runningJobs > 0
          ? `${runningJobs} extraction job(s) active · ${ocrVideos} OCR-processed video(s)`
          : `${projects.length} project(s) · ${ocrVideos} video(s) with Phase 5 OCR`,
      icon: FolderKanban,
      accent: "from-violet-500/20 to-violet-500/5 border-violet-500/25",
      iconColor: "text-violet-400",
    },
    {
      label: "Frames & OCR Progress",
      value: `${ocrProcessedFrames} / ${totalSelectedFrames}`,
      subtext:
        (ocrOverview?.ocr_jobs_running ?? 0) > 0
          ? `${ocrOverview?.ocr_jobs_running} OCR job(s) currently running`
          : `${totalSelectedFrames} extracted frame(s) · ${ocrProcessedFrames} OCR-processed`,
      icon: ScanText,
      accent: "from-indigo-500/20 to-indigo-500/5 border-indigo-500/25",
      iconColor: "text-indigo-400",
    },
    {
      label: "OCR Quality & Review",
      value: `${ocrSuccessFrames} OK · ${ocrReviewFrames} Review`,
      subtext: `${ocrLowConfFrames} low-confidence (<${settings.confidenceThreshold}%) · ${ocrOverview?.failed_ocr_results ?? 0} failed`,
      icon: CheckSquare,
      accent: "from-purple-500/20 to-purple-500/5 border-purple-500/25",
      iconColor: "text-purple-400",
    },
    {
      label: "PDF Notes Generated",
      value: `${notesOverview?.total_pdfs_generated ?? 0}`,
      subtext:
        (notesOverview?.total_pdfs_generated ?? 0) > 0
          ? `${notesOverview?.pdfs_ready_videos ?? 0} video(s) · ${notesOverview?.total_reconstructed_blocks ?? 0} blocks${
              (notesOverview?.pdfs_outdated_count ?? 0) > 0
                ? ` · ${notesOverview?.pdfs_outdated_count} outdated`
                : ""
            }`
          : `Mode: ${defaultModeLabel} · Threshold: ${settings.confidenceThreshold}% (Awaiting PDF generation)`,
      icon: FileCheck2,
      accent: "from-blue-500/20 to-blue-500/5 border-blue-500/25",
      iconColor: "text-blue-400",
    },
  ];

  // Keep unused icon import check quiet if needed
  void Film;

  return (
    <section aria-label="Project statistics" className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
      {stats.map((stat) => {
        const Icon = stat.icon;
        return (
          <div
            key={stat.label}
            className="rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-5 shadow-lg shadow-black/20 transition-colors hover:border-slate-700/80"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  {stat.label}
                </p>
                <p className="mt-2 text-2xl font-semibold tracking-tight text-white">
                  {stat.value}
                </p>
              </div>
              <div
                className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border bg-gradient-to-br ${stat.accent}`}
              >
                <Icon className={`h-5 w-5 ${stat.iconColor}`} />
              </div>
            </div>
            <p className="mt-3 text-xs text-slate-400">{stat.subtext}</p>
          </div>
        );
      })}
    </section>
  );
}
