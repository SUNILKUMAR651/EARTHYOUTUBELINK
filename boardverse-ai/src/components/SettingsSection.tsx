"use client";

import { useId, useState } from "react";
import { AlertCircle, CheckCircle2, RotateCcw, Save, User } from "lucide-react";
import {
  DEFAULT_WORKSPACE_SETTINGS,
  OUTPUT_MODE_OPTIONS,
  PROCESSING_QUALITY_OPTIONS,
} from "@/lib/constants";
import type {
  OutputMode,
  ProcessingQuality,
  WorkspaceSettings,
} from "@/types/project";

interface SettingsSectionProps {
  settings: WorkspaceSettings;
  onSaveSettings: (updated: WorkspaceSettings) => void;
}

export function SettingsSection({
  settings,
  onSaveSettings,
}: SettingsSectionProps) {
  const workspaceInputId = useId();
  const userNameInputId = useId();
  const userRoleInputId = useId();
  const thresholdId = useId();

  const [draft, setDraft] = useState<WorkspaceSettings>(settings);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setStatusMessage(null);

    if (!draft.workspaceName.trim() || !draft.userName.trim()) {
      setErrorMessage("Workspace name and user name cannot be empty.");
      return;
    }

    setErrorMessage(null);
    const cleaned: WorkspaceSettings = {
      ...draft,
      workspaceName: draft.workspaceName.trim(),
      userName: draft.userName.trim(),
      userRole: draft.userRole.trim() || "Learner",
    };
    onSaveSettings(cleaned);
    setDraft(cleaned);
    setStatusMessage("Workspace preferences saved locally in your browser.");
  };

  const handleResetDefaults = () => {
    setErrorMessage(null);
    setDraft(DEFAULT_WORKSPACE_SETTINGS);
    onSaveSettings(DEFAULT_WORKSPACE_SETTINGS);
    setStatusMessage("Settings restored to BoardVerse AI defaults.");
  };

  return (
    <form
      onSubmit={handleSubmit}
      className="rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-6 shadow-lg shadow-black/20 space-y-6"
    >
      <div className="border-b border-slate-800/80 pb-4">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-blue-300">
          <User className="h-3.5 w-3.5 text-blue-400" />
          <span>Workspace & Defaults</span>
        </div>
        <h2 className="mt-1.5 text-lg sm:text-xl font-semibold text-white">
          Workspace Settings
        </h2>
        <p className="mt-1 text-xs sm:text-sm text-slate-400">
          Customize your profile label, default output mode, and confidence
          threshold for Phase 1 & upcoming Phase 2 processing.
        </p>
      </div>

      {/* Profile & Workspace */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div>
          <label
            htmlFor={workspaceInputId}
            className="block text-sm font-medium text-slate-200"
          >
            Workspace Name
          </label>
          <input
            id={workspaceInputId}
            type="text"
            value={draft.workspaceName}
            onChange={(e) =>
              setDraft((prev) => ({ ...prev, workspaceName: e.target.value }))
            }
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-[#080d1b] px-3.5 py-2.5 text-sm text-white focus:border-violet-500 focus:outline-none"
          />
        </div>

        <div>
          <label
            htmlFor={userNameInputId}
            className="block text-sm font-medium text-slate-200"
          >
            Your Name
          </label>
          <input
            id={userNameInputId}
            type="text"
            value={draft.userName}
            onChange={(e) =>
              setDraft((prev) => ({ ...prev, userName: e.target.value }))
            }
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-[#080d1b] px-3.5 py-2.5 text-sm text-white focus:border-violet-500 focus:outline-none"
          />
        </div>

        <div>
          <label
            htmlFor={userRoleInputId}
            className="block text-sm font-medium text-slate-200"
          >
            Role / Focus
          </label>
          <input
            id={userRoleInputId}
            type="text"
            value={draft.userRole}
            onChange={(e) =>
              setDraft((prev) => ({ ...prev, userRole: e.target.value }))
            }
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-[#080d1b] px-3.5 py-2.5 text-sm text-white focus:border-violet-500 focus:outline-none"
          />
        </div>
      </div>

      {/* Default Output Mode & Quality */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <label
            htmlFor="default-output-mode"
            className="block text-sm font-medium text-slate-200"
          >
            Default Output Mode
          </label>
          <select
            id="default-output-mode"
            value={draft.defaultOutputMode}
            onChange={(e) =>
              setDraft((prev) => ({
                ...prev,
                defaultOutputMode: e.target.value as OutputMode,
              }))
            }
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-[#080d1b] px-3.5 py-2.5 text-sm text-white focus:border-violet-500 focus:outline-none"
          >
            {OUTPUT_MODE_OPTIONS.map((mode) => (
              <option key={mode.id} value={mode.id}>
                {mode.title} — {mode.badge}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label
            htmlFor="default-quality"
            className="block text-sm font-medium text-slate-200"
          >
            Default Processing Quality
          </label>
          <select
            id="default-quality"
            value={draft.defaultQuality}
            onChange={(e) =>
              setDraft((prev) => ({
                ...prev,
                defaultQuality: e.target.value as ProcessingQuality,
              }))
            }
            className="mt-1.5 w-full rounded-xl border border-slate-700/80 bg-[#080d1b] px-3.5 py-2.5 text-sm text-white focus:border-violet-500 focus:outline-none"
          >
            {PROCESSING_QUALITY_OPTIONS.map((q) => (
              <option key={q.id} value={q.id}>
                {q.title}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Confidence Threshold Slider */}
      <div className="rounded-2xl border border-slate-800 bg-[#080d1b] p-4 space-y-3">
        <div className="flex items-center justify-between gap-2">
          <label
            htmlFor={thresholdId}
            className="text-sm font-medium text-slate-200"
          >
            OCR Confidence Review Threshold
          </label>
          <span className="rounded-lg bg-violet-500/20 px-2.5 py-1 font-mono text-xs font-semibold text-violet-200">
            {draft.confidenceThreshold}%
          </span>
        </div>
        <input
          id={thresholdId}
          type="range"
          min={50}
          max={95}
          step={5}
          value={draft.confidenceThreshold}
          onChange={(e) =>
            setDraft((prev) => ({
              ...prev,
              confidenceThreshold: Number(e.target.value),
            }))
          }
          className="w-full accent-violet-500"
        />
        <p className="text-xs text-slate-400">
          Any recognized equation or handwriting scoring below{" "}
          <strong className="text-slate-200">{draft.confidenceThreshold}%</strong>{" "}
          will be highlighted for manual review before PDF export.
        </p>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="flex items-center gap-2 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs sm:text-sm text-rose-200"
        >
          <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
          <span>{errorMessage}</span>
        </div>
      )}

      {statusMessage && (
        <div
          role="status"
          className="flex items-center gap-2 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-4 py-3 text-xs sm:text-sm text-emerald-100"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          <span>{statusMessage}</span>
        </div>
      )}

      <div className="flex flex-col-reverse gap-3 border-t border-slate-800/80 pt-5 sm:flex-row sm:items-center sm:justify-between">
        <button
          type="button"
          onClick={handleResetDefaults}
          className="inline-flex items-center justify-center gap-2 rounded-xl border border-slate-700/80 bg-slate-900 px-4 py-2.5 text-xs sm:text-sm font-medium text-slate-300 hover:text-white transition-colors"
        >
          <RotateCcw className="h-4 w-4" />
          <span>Reset Defaults</span>
        </button>

        <button
          type="submit"
          className="inline-flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-5 py-2.5 text-xs sm:text-sm font-semibold text-white shadow-md hover:from-violet-500 hover:to-blue-500 transition-all"
        >
          <Save className="h-4 w-4" />
          <span>Save Settings</span>
        </button>
      </div>
    </form>
  );
}
