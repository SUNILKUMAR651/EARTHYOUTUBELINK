"use client";

import {
  Camera,
  CheckSquare,
  FileText,
  History,
  ScanText,
  ShieldCheck,
} from "lucide-react";

interface WorkflowSectionProps {
  expanded?: boolean;
}

const PIPELINE_STEPS = [
  {
    step: "01",
    title: "Smart Frame Extraction",
    description:
      "Detects meaningful visual changes in lecture videos so redundant frames are skipped while every new stroke is captured.",
    icon: Camera,
    accent: "text-violet-400 bg-violet-500/15 border-violet-500/30",
  },
  {
    step: "02",
    title: "Board & Writing Detection",
    description:
      "Isolates physical whiteboards, chalkboards, or digital tablets and tracks additions, corrections, and erasures.",
    icon: ScanText,
    accent: "text-blue-400 bg-blue-500/15 border-blue-500/30",
  },
  {
    step: "03",
    title: "Chronological Step History",
    description:
      "Preserves the exact order in which the teacher writes and keeps intermediate mathematical derivations intact.",
    icon: History,
    accent: "text-indigo-400 bg-indigo-500/15 border-indigo-500/30",
  },
  {
    step: "04",
    title: "Confidence Review & Editing",
    description:
      "Displays recognition confidence scores for handwriting, equations, and diagrams so you can verify and edit anything uncertain.",
    icon: CheckSquare,
    accent: "text-purple-400 bg-purple-500/15 border-purple-500/30",
  },
  {
    step: "05",
    title: "Structured PDF Notes Export",
    description:
      "Generates clean, printable PDF study notes combining original board snapshots, LaTeX equations, and reconstructed text.",
    icon: FileText,
    accent: "text-emerald-400 bg-emerald-500/15 border-emerald-500/30",
  },
];

export function WorkflowSection({ expanded = false }: WorkflowSectionProps) {
  return (
    <section
      aria-label="How BoardVerse AI works"
      className="rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-6 shadow-lg shadow-black/20"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-violet-500/25 bg-violet-500/10 px-3 py-1 text-[11px] font-semibold uppercase tracking-wider text-violet-300">
            Architecture Preview
          </span>
          <h2 className="mt-2 text-lg font-semibold text-white sm:text-xl">
            How BoardVerse AI Converts Lectures into Notes
          </h2>
          <p className="mt-1 text-xs sm:text-sm text-slate-400">
            Designed to preserve teaching order and surface confidence scores — never blind guesswork.
          </p>
        </div>
      </div>

      <div className="mt-6 grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-5">
        {PIPELINE_STEPS.map((item) => {
          const Icon = item.icon;
          return (
            <div
              key={item.step}
              className="flex flex-col rounded-2xl border border-slate-800/90 bg-[#080d1b] p-4 hover:border-slate-700 transition-colors"
            >
              <div className="flex items-center justify-between">
                <div
                  className={`flex h-9 w-9 items-center justify-center rounded-xl border ${item.accent}`}
                >
                  <Icon className="h-4 w-4" />
                </div>
                <span className="font-mono text-xs font-semibold text-slate-500">
                  STEP {item.step}
                </span>
              </div>

              <h3 className="mt-3.5 text-sm font-semibold text-white">
                {item.title}
              </h3>
              <p className="mt-1.5 text-xs leading-relaxed text-slate-400">
                {item.description}
              </p>
            </div>
          );
        })}
      </div>

      <div className="mt-5 rounded-xl border border-blue-500/25 bg-gradient-to-r from-blue-500/10 via-violet-500/10 to-transparent p-4">
        <div className="flex items-start gap-3">
          <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-blue-400" />
          <div>
            <h3 className="text-sm font-semibold text-white">
              Honest Recognition with Confidence Scores
            </h3>
            <p className="mt-1 text-xs leading-relaxed text-slate-300">
              Handwriting, chalkboard glare, and fast math notation are never 100%
              error-free. In Phase 2+, BoardVerse AI will attach confidence scores
              to every recognized equation and line, highlighting uncertain regions
              alongside the original board snapshot so you stay in full control.
            </p>
            {expanded && (
              <p className="mt-2 text-xs leading-relaxed text-slate-400">
                Planned backend stack: FastAPI + FFmpeg + OpenCV for frame &
                board diffing, Gemini Vision + PaddleOCR + SymPy/LaTeX for
                multi-modal recognition, and Playwright + KaTeX for crisp PDF
                rendering.
              </p>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
