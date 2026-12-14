"use client";

import { LogOut, Menu, Plus, ShieldCheck } from "lucide-react";
import { NAV_ITEMS } from "@/lib/constants";
import type { AuthUserProfile, BackendConnectionState } from "@/lib/api";
import type { NavSectionId, WorkspaceSettings } from "@/types/project";

interface HeaderProps {
  activeSection: NavSectionId;
  onOpenMobileMenu: () => void;
  onNavigate: (section: NavSectionId) => void;
  settings: WorkspaceSettings;
  backendConnection: BackendConnectionState;
  onRetryBackend: () => void;
  currentUser?: AuthUserProfile | null;
  onLogout?: () => void;
}

export function Header({
  activeSection,
  onOpenMobileMenu,
  onNavigate,
  settings,
  backendConnection,
  onRetryBackend,
  currentUser,
  onLogout,
}: HeaderProps) {
  const currentNav =
    NAV_ITEMS.find((item) => item.id === activeSection) ?? NAV_ITEMS[0];

  return (
    <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-[#060914]/85 backdrop-blur-md">
      <div className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-4 py-3.5 sm:px-6 lg:px-8">
        <div className="flex items-center gap-3 min-w-0">
          <button
            type="button"
            onClick={onOpenMobileMenu}
            className="inline-flex lg:hidden items-center justify-center rounded-xl border border-slate-800 bg-slate-900/80 p-2 text-slate-300 hover:border-slate-700 hover:text-white transition-colors"
            aria-label="Open navigation menu"
          >
            <Menu className="h-5 w-5" />
          </button>

          <div className="min-w-0">
            <h1 className="truncate text-lg font-semibold tracking-tight text-white sm:text-xl">
              {currentNav.label}
            </h1>
            <p className="hidden sm:block truncate text-xs text-slate-400">
              {currentNav.description}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2.5 sm:gap-3">
          <button
            type="button"
            onClick={onRetryBackend}
            title={
              backendConnection.status === "connected"
                ? "FastAPI backend is healthy (click to re-check)"
                : "Click to re-check FastAPI backend health"
            }
            className={`hidden sm:inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium transition-colors ${
              backendConnection.status === "connected"
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20"
                : backendConnection.status === "checking"
                ? "border-slate-700 bg-slate-800/80 text-slate-300"
                : "border-amber-500/30 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20"
            }`}
          >
            <span
              className={`h-2 w-2 rounded-full ${
                backendConnection.status === "connected"
                  ? "bg-emerald-400"
                  : backendConnection.status === "checking"
                  ? "bg-slate-400 animate-pulse"
                  : "bg-amber-400"
              }`}
            />
            <span>
              {backendConnection.status === "connected"
                ? "API Online"
                : backendConnection.status === "checking"
                ? "Checking API"
                : "API Offline"}
            </span>
          </button>

          <div className="hidden md:flex items-center gap-1.5 rounded-full border border-blue-500/25 bg-blue-500/10 px-3 py-1.5 text-xs font-medium text-blue-200">
            <ShieldCheck className="h-3.5 w-3.5 text-blue-400" />
            <span>{currentUser?.full_name || settings.workspaceName}</span>
          </div>

          {currentUser && onLogout && (
            <button
              type="button"
              onClick={onLogout}
              title={`Signed in as ${currentUser.email} — Sign Out`}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-900/90 px-2.5 py-2 text-xs font-medium text-slate-300 hover:border-rose-500/40 hover:text-rose-200 transition-colors"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">Sign Out</span>
            </button>
          )}

          {activeSection !== "new-project" && (
            <button
              type="button"
              onClick={() => onNavigate("new-project")}
              className="inline-flex items-center gap-1.5 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-3.5 py-2 text-xs sm:text-sm font-medium text-white shadow-md shadow-violet-950/40 hover:from-violet-500 hover:to-blue-500 transition-all"
            >
              <Plus className="h-4 w-4" />
              <span>New Project</span>
            </button>
          )}
        </div>
      </div>
    </header>
  );
}
