"use client";

import { useEffect } from "react";
import {
  BookOpen,
  FolderKanban,
  LayoutDashboard,
  Link2,
  PlusCircle,
  RefreshCw,
  Settings,
  Sparkles,
  Upload,
  X,
} from "lucide-react";
import { NAV_ITEMS } from "@/lib/constants";
import type { BackendConnectionState } from "@/lib/api";
import type { NavSectionId, WorkspaceSettings } from "@/types/project";

interface SidebarProps {
  activeSection: NavSectionId;
  onSelectSection: (section: NavSectionId) => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
  settings: WorkspaceSettings;
  projectCount: number;
  backendConnection: BackendConnectionState;
  onRetryBackend: () => void;
}

const SECTION_ICONS: Record<NavSectionId, typeof LayoutDashboard> = {
  dashboard: LayoutDashboard,
  "new-project": PlusCircle,
  "my-projects": FolderKanban,
  "video-upload": Upload,
  "youtube-url": Link2,
  "how-it-works": BookOpen,
  settings: Settings,
};

export function Sidebar({
  activeSection,
  onSelectSection,
  mobileOpen,
  onCloseMobile,
  settings,
  projectCount,
  backendConnection,
  onRetryBackend,
}: SidebarProps) {
  useEffect(() => {
    if (!mobileOpen) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onCloseMobile();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [mobileOpen, onCloseMobile]);

  const initials = settings.userName
    .split(" ")
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("") || "BV";

  const handleNavClick = (id: NavSectionId) => {
    onSelectSection(id);
    onCloseMobile();
  };

  const navContent = (
    <div className="flex h-full flex-col justify-between bg-[#090e1d] border-r border-slate-800/80 px-4 py-5">
      <div>
        {/* Brand Header */}
        <div className="flex items-center justify-between px-2 pb-6">
          <button
            type="button"
            onClick={() => handleNavClick("dashboard")}
            className="flex items-center gap-3 text-left group rounded-xl focus-visible:outline-none"
          >
            <div className="relative flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-violet-600 via-indigo-600 to-blue-600 shadow-lg shadow-violet-950/50 ring-1 ring-white/15">
              <svg
                viewBox="0 0 24 24"
                className="h-5 w-5 text-white"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <rect x="3" y="4" width="18" height="12" rx="2" />
                <path d="M7 9h6" />
                <path d="M7 12h10" />
                <path d="M8 20h8" />
                <path d="M12 16v4" />
              </svg>
            </div>
            <div>
              <div className="flex items-center gap-1.5">
                <span className="text-base font-semibold tracking-tight text-white group-hover:text-violet-200 transition-colors">
                  BoardVerse AI
                </span>
              </div>
              <p className="text-[11px] font-medium text-slate-400">
                Lecture-to-Notes Studio
              </p>
            </div>
          </button>

          <button
            type="button"
            onClick={onCloseMobile}
            className="lg:hidden rounded-lg p-1.5 text-slate-400 hover:bg-slate-800/80 hover:text-white transition-colors"
            aria-label="Close navigation menu"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Backend & Workspace Status Card */}
        <div className="mb-5 rounded-xl border border-violet-500/20 bg-gradient-to-r from-violet-500/10 to-blue-500/10 px-3 py-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs font-medium text-violet-200 min-w-0">
              <Sparkles className="h-3.5 w-3.5 text-violet-400 shrink-0" />
              <span className="truncate">
                {backendConnection.status === "connected"
                  ? `${backendConnection.phase ?? "Phase 4"} · Backend Connected`
                  : backendConnection.status === "checking"
                  ? "Connecting to Backend..."
                  : "Backend Offline (Local Mode)"}
              </span>
            </div>
            <button
              type="button"
              onClick={onRetryBackend}
              title="Refresh backend connection status"
              aria-label="Refresh backend connection status"
              className="rounded-md p-1 text-slate-400 hover:bg-slate-800/70 hover:text-white transition-colors"
            >
              <RefreshCw
                className={`h-3 w-3 ${
                  backendConnection.status === "checking" ? "animate-spin" : ""
                }`}
              />
            </button>
          </div>
          <p className="mt-1 text-[11px] leading-relaxed text-slate-400">
            {backendConnection.status === "connected"
              ? `${backendConnection.serviceName ?? "FastAPI"} v${backendConnection.version ?? "1.0.0"} · ${
                  backendConnection.ffmpegAvailable && backendConnection.ffprobeAvailable
                    ? backendConnection.opencvAvailable
                      ? backendConnection.ocrAvailable
                        ? "FFmpeg, OpenCV & OCR Ready"
                        : "FFmpeg & OpenCV Ready (OCR Missing)"
                      : "FFmpeg Ready"
                    : "FFmpeg Missing"
                }`
              : backendConnection.status === "checking"
              ? "Checking FastAPI health endpoint..."
              : "Phase 1 UI works locally. Start FastAPI on port 8000 for API checks."}
          </p>
        </div>

        {/* Navigation Links */}
        <nav aria-label="Main Navigation" className="space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = SECTION_ICONS[item.id];
            const isActive = activeSection === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => handleNavClick(item.id)}
                aria-current={isActive ? "page" : undefined}
                className={`w-full flex items-center justify-between rounded-xl px-3 py-2.5 text-sm font-medium transition-all ${
                  isActive
                    ? "bg-gradient-to-r from-violet-600/25 to-blue-600/15 text-white border border-violet-500/35 shadow-sm shadow-violet-950/30"
                    : "text-slate-400 hover:bg-slate-800/60 hover:text-slate-100 border border-transparent"
                }`}
              >
                <span className="flex items-center gap-3">
                  <Icon
                    className={`h-4 w-4 shrink-0 ${
                      isActive ? "text-violet-300" : "text-slate-400"
                    }`}
                  />
                  <span>{item.label}</span>
                </span>
                {item.id === "my-projects" && (
                  <span
                    className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                      isActive
                        ? "bg-violet-500/30 text-violet-100"
                        : "bg-slate-800 text-slate-300"
                    }`}
                  >
                    {projectCount}
                  </span>
                )}
              </button>
            );
          })}
        </nav>
      </div>

      {/* User Workspace / Profile Area */}
      <div className="pt-4 border-t border-slate-800/80">
        <button
          type="button"
          onClick={() => handleNavClick("settings")}
          className="w-full flex items-center gap-3 rounded-xl border border-slate-800/90 bg-slate-900/60 p-3 text-left hover:border-violet-500/40 hover:bg-slate-900 transition-colors"
        >
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-gradient-to-br from-blue-600 to-violet-600 text-xs font-bold text-white">
            {initials}
          </div>
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-medium text-slate-100">
              {settings.userName}
            </p>
            <p className="truncate text-xs text-slate-400">
              {settings.workspaceName}
            </p>
          </div>
        </button>
      </div>
    </div>
  );

  return (
    <>
      {/* Desktop Sidebar */}
      <aside className="hidden lg:fixed lg:inset-y-0 lg:left-0 lg:z-30 lg:block lg:w-72">
        {navContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-50 lg:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="Mobile navigation menu"
        >
          <div
            className="fixed inset-0 bg-black/70 backdrop-blur-sm"
            onClick={onCloseMobile}
            aria-hidden="true"
          />
          <div className="fixed inset-y-0 left-0 w-72 max-w-[85vw] shadow-2xl">
            {navContent}
          </div>
        </div>
      )}
    </>
  );
}
