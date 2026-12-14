"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  BookOpen,
  FileVideo,
  FolderOpen,
  KeyRound,
  Link2,
  PlusCircle,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import { AuthGate } from "@/components/AuthGate";
import { DashboardStats } from "@/components/DashboardStats";
import { Header } from "@/components/Header";
import { NewProjectForm } from "@/components/NewProjectForm";
import { ProjectCard } from "@/components/ProjectCard";
import { SettingsSection } from "@/components/SettingsSection";
import { Sidebar } from "@/components/Sidebar";
import { VideoUpload } from "@/components/VideoUpload";
import { WorkflowSection } from "@/components/WorkflowSection";
import { YouTubeUrlInput } from "@/components/YouTubeUrlInput";
import { OUTPUT_MODE_OPTIONS } from "@/lib/constants";
import {
  checkBackendHealth,
  claimLegacyOwnership,
  deleteBackendProject,
  fetchCurrentUser,
  getAuthToken,
  getFramesOverview,
  getNotesOverview,
  getOcrOverview,
  getYouTubeIngestionCapabilities,
  listBackendProjects,
  listUploadedVideos,
  logoutAccount,
  persistUserSettings,
  recoverBackendUploadProjects,
  saveBackendProject,
  type AuthSessionResponse,
  type AuthUserProfile,
  type BackendConnectionState,
} from "@/lib/api";
import {
  addSavedProject,
  clearAllSavedProjects,
  deleteSavedProject,
  mergeBackendProjects,
  normalizeStoredProjects,
  saveWorkspaceSettings,
  updateSavedProject,
  useSavedProjects,
  useWorkspaceSettings,
} from "@/lib/storage";
import type {
  FrameOverviewStats,
  NavSectionId,
  NotesOverviewStats,
  OCROverviewStats,
  OutputMode,
  ProcessingQuality,
  ProjectDraft,
  SelectedVideoFile,
  VideoSourceType,
  WorkspaceSettings,
  YouTubeIngestionCapabilities,
  YouTubeMetadataSummary,
} from "@/types/project";

export function BoardVerseApp() {
  const [activeSection, setActiveSection] = useState<NavSectionId>("dashboard");
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const settings = useWorkspaceSettings();
  const projects = useSavedProjects();

  // Shared New Project / Upload / YouTube builder state
  const [sourceType, setSourceType] = useState<VideoSourceType>("file");
  const [selectedFile, setSelectedFile] = useState<SelectedVideoFile | null>(
    null
  );
  const [rawFile, setRawFile] = useState<File | null>(null);
  const [youtubeUrl, setYoutubeUrl] = useState("");
  const [youtubeVideoId, setYoutubeVideoId] = useState<string | null>(null);
  const [youtubeMetadata, setYoutubeMetadata] =
    useState<YouTubeMetadataSummary | null>(null);

  const [outputModeOverride, setOutputModeOverride] =
    useState<OutputMode | null>(null);
  const [qualityOverride, setQualityOverride] =
    useState<ProcessingQuality | null>(null);
  const [preserveStepsOverride, setPreserveStepsOverride] = useState<
    boolean | null
  >(null);
  const [flagLowConfidenceOverride, setFlagLowConfidenceOverride] = useState<
    boolean | null
  >(null);

  const outputMode = outputModeOverride ?? settings.defaultOutputMode;
  const quality = qualityOverride ?? settings.defaultQuality;
  const preserveIntermediateSteps =
    preserveStepsOverride ?? settings.preserveIntermediateSteps;
  const flagLowConfidence =
    flagLowConfidenceOverride ?? settings.flagLowConfidence;

  // My Projects filter state
  const [projectSearch, setProjectSearch] = useState("");
  const [projectFilter, setProjectFilter] = useState<"all" | VideoSourceType>(
    "all"
  );

  // Authentication state (Phase 9)
  const [authUser, setAuthUser] = useState<AuthUserProfile | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [authSessionNotice, setAuthSessionNotice] = useState<string | null>(null);
  const [legacyClaimableCount, setLegacyClaimableCount] = useState(0);
  const [recoveryCodeInput, setRecoveryCodeInput] = useState("");
  const [recoveryFeedback, setRecoveryFeedback] = useState<string | null>(null);

  // Backend health status state (Phase 2+) & Phase 4 frame overview
  const [backendConnection, setBackendConnection] =
    useState<BackendConnectionState>({ status: "checking" });
  const [frameOverview, setFrameOverview] =
    useState<FrameOverviewStats | null>(null);
  const [ocrOverview, setOcrOverview] =
    useState<OCROverviewStats | null>(null);
  const [notesOverview, setNotesOverview] =
    useState<NotesOverviewStats | null>(null);
  const [backendVideoIds, setBackendVideoIds] = useState<string[]>([]);
  const [youtubeCapabilities, setYoutubeCapabilities] =
    useState<YouTubeIngestionCapabilities | null>(null);
  const consecutiveOfflineRef = useRef<number>(0);

  const refreshFrameOverview = useCallback((signal?: AbortSignal) => {
    getFramesOverview(signal)
      .then((stats) => {
        if (!signal?.aborted) setFrameOverview(stats);
      })
      .catch(() => {
        // Keep previous stats if backend is unreachable
      });
    getOcrOverview(signal)
      .then((stats) => {
        if (!signal?.aborted) setOcrOverview(stats);
      })
      .catch(() => {
        // Keep previous stats if backend is unreachable
      });
    getNotesOverview(signal)
      .then((stats) => {
        if (!signal?.aborted) setNotesOverview(stats);
      })
      .catch(() => {});
    listUploadedVideos(signal)
      .then((videos) => {
        if (!signal?.aborted) {
          setBackendVideoIds(videos.map((v) => v.video_id));
        }
      })
      .catch(() => {});
  }, []);

  const applyHealthResult = useCallback(
    (health: Awaited<ReturnType<typeof checkBackendHealth>>) => {
      consecutiveOfflineRef.current = 0;
      setBackendConnection({
        status: health.status === "healthy" ? "connected" : "offline",
        serviceName: health.service,
        version: health.version,
        phase: health.phase,
        ffmpegAvailable: health.ffmpeg_available,
        ffprobeAvailable: health.ffprobe_available,
        opencvAvailable: health.opencv_available,
        ocrAvailable: health.ocr_available,
        ocrEngineVersion: health.ocr_engine_version,
      });
    },
    []
  );

  const applyHealthError = useCallback((error: unknown) => {
    const isTimeout =
      typeof error === "object" &&
      error !== null &&
      "statusCode" in error &&
      (error as { statusCode: number }).statusCode === 408;
    consecutiveOfflineRef.current += 1;
    // Do not flash "Backend Offline" on a single transient 408 timeout while CPU OCR is running
    setBackendConnection((prev) => {
      if (isTimeout && prev.status === "connected" && consecutiveOfflineRef.current < 2) {
        return prev;
      }
      return {
        status: "offline",
        error:
          error instanceof Error ? error.message : "Unable to reach backend.",
      };
    });
  }, []);

  const syncProjectsWithBackend = useCallback((signal?: AbortSignal) => {
    listBackendProjects(signal)
      .then((remoteProjects) => {
        if (signal?.aborted) return;
        const localOnly = mergeBackendProjects(remoteProjects);
        for (const item of localOnly) {
          void saveBackendProject(item).catch(() => {});
        }
      })
      .catch(() => {
        // Keep local projects intact when backend is offline.
      });
  }, []);

  useEffect(() => {
    normalizeStoredProjects();
    const controller = new AbortController();
    const token = getAuthToken();

    checkBackendHealth(controller.signal)
      .then((health) => {
        applyHealthResult(health);
        if (!token) {
          setAuthChecked(true);
          return;
        }
        fetchCurrentUser(controller.signal)
          .then((profile) => {
            if (controller.signal.aborted) return;
            setAuthUser(profile);
            setAuthChecked(true);
            syncProjectsWithBackend(controller.signal);
            refreshFrameOverview(controller.signal);
            getYouTubeIngestionCapabilities(controller.signal)
              .then((caps) => {
                if (!controller.signal.aborted) setYoutubeCapabilities(caps);
              })
              .catch(() => {});
          })
          .catch(() => {
            if (controller.signal.aborted) return;
            setAuthUser(null);
            setAuthChecked(true);
          });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        applyHealthError(error);
        setAuthChecked(true);
      });
    return () => controller.abort();
  }, [applyHealthError, applyHealthResult, refreshFrameOverview, syncProjectsWithBackend]);

  // Listen for 401 session expiration events globally
  useEffect(() => {
    const handleAuthExpired = () => {
      setAuthUser(null);
      setAuthChecked(true);
      setAuthSessionNotice("Your authentication session expired. Please sign in again.");
    };
    window.addEventListener("boardverse:auth-expired", handleAuthExpired);
    return () => {
      window.removeEventListener("boardverse:auth-expired", handleAuthExpired);
    };
  }, []);

  // Keep backend connection status truthful across runtime errors, tab focus, and periodic checks
  useEffect(() => {
    const runProbe = () => {
      checkBackendHealth()
        .then((health) => {
          applyHealthResult(health);
          if (authUser) {
            syncProjectsWithBackend();
            refreshFrameOverview();
          }
        })
        .catch(applyHealthError);
    };
    const handleUnreachable = () => {
      setBackendConnection((prev) =>
        prev.status === "offline"
          ? prev
          : {
              ...prev,
              status: "offline",
              error: "Lost connection to FastAPI backend.",
            }
      );
    };
    const handleReachable = () => {
      setBackendConnection((prev) => {
        if (prev.status === "connected") return prev;
        runProbe();
        return prev;
      });
    };

    window.addEventListener("boardverse:backend-unreachable", handleUnreachable);
    window.addEventListener("boardverse:backend-reachable", handleReachable);
    window.addEventListener("focus", runProbe);
    const interval = setInterval(runProbe, 20000);

    return () => {
      window.removeEventListener("boardverse:backend-unreachable", handleUnreachable);
      window.removeEventListener("boardverse:backend-reachable", handleReachable);
      window.removeEventListener("focus", runProbe);
      clearInterval(interval);
    };
  }, [applyHealthError, applyHealthResult, authUser, refreshFrameOverview, syncProjectsWithBackend]);

  const handleManualRetryBackend = () => {
    setBackendConnection({ status: "checking" });
    checkBackendHealth()
      .then((health) => {
        applyHealthResult(health);
        if (authUser) {
          syncProjectsWithBackend();
          refreshFrameOverview();
        }
      })
      .catch(applyHealthError);
  };

  const handleAuthenticated = useCallback(
    (session: AuthSessionResponse) => {
      clearAllSavedProjects();
      setAuthUser(session.user);
      setAuthChecked(true);
      setAuthSessionNotice(null);
      setLegacyClaimableCount(session.legacy_claimable_count ?? 0);
      syncProjectsWithBackend();
      refreshFrameOverview();
      getYouTubeIngestionCapabilities()
        .then((caps) => setYoutubeCapabilities(caps))
        .catch(() => {});
    },
    [refreshFrameOverview, syncProjectsWithBackend]
  );

  const handleLogout = useCallback(() => {
    void logoutAccount()
      .catch(() => {})
      .finally(() => {
        clearAllSavedProjects();
        setAuthUser(null);
        setFrameOverview(null);
        setOcrOverview(null);
        setNotesOverview(null);
        setBackendVideoIds([]);
        setLegacyClaimableCount(0);
        setAuthSessionNotice("Signed out cleanly.");
      });
  }, []);

  const handleClaimLegacy = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!recoveryCodeInput.trim()) return;
    setRecoveryFeedback(null);
    try {
      const res = await claimLegacyOwnership(recoveryCodeInput.trim());
      setRecoveryFeedback(res.message);
      setLegacyClaimableCount(0);
      setRecoveryCodeInput("");
      syncProjectsWithBackend();
      refreshFrameOverview();
    } catch (err) {
      setRecoveryFeedback(
        err instanceof Error ? err.message : "Unable to verify recovery code."
      );
    }
  };

  const handleSaveSettings = (updated: WorkspaceSettings) => {
    saveWorkspaceSettings(updated);
    if (authUser) {
      void persistUserSettings(updated as unknown as Record<string, unknown>).catch(() => {});
    }
    setOutputModeOverride(null);
    setQualityOverride(null);
    setPreserveStepsOverride(null);
    setFlagLowConfidenceOverride(null);
  };

  const handleCreateProject = useCallback((draft: ProjectDraft) => {
    addSavedProject(draft);
    void saveBackendProject(draft).catch(() => {});
  }, []);

  const handleUpdateProject = useCallback(
    (id: string, patch: Partial<ProjectDraft>) => {
      updateSavedProject(id, patch);
      const updated = (
        typeof window !== "undefined"
          ? (() => {
              try {
                const raw = window.localStorage.getItem(
                  "boardverse_phase1_projects_v1"
                );
                const list = raw ? (JSON.parse(raw) as ProjectDraft[]) : [];
                return list.find((p) => p.id === id) ?? null;
              } catch {
                return null;
              }
            })()
          : null
      );
      if (updated) {
        void saveBackendProject(updated).catch(() => {});
      }
    },
    []
  );

  const handleDeleteProject = useCallback((id: string) => {
    deleteSavedProject(id);
    void deleteBackendProject(id).catch(() => {});
  }, []);

  const handleSelectVideoFile = (fileInfo: SelectedVideoFile, file: File) => {
    setSelectedFile(fileInfo);
    setRawFile(file);
  };

  const handleClearVideoFile = () => {
    setSelectedFile(null);
    setRawFile(null);
  };

  const handleClearAllProjects = useCallback(() => {
    clearAllSavedProjects();
  }, []);

  const handleRecoverBackendUploads = useCallback(() => {
    recoverBackendUploadProjects()
      .then((remoteProjects) => {
        mergeBackendProjects(remoteProjects);
        refreshFrameOverview();
      })
      .catch(() => {});
  }, [refreshFrameOverview]);

  const hiddenBackendUploadsCount = useMemo(() => {
    if (backendVideoIds.length === 0) return 0;
    const visibleVideoIds = new Set(
      projects.map((p) => p.backendVideoId).filter((id): id is string => Boolean(id))
    );
    return backendVideoIds.filter((vid) => !visibleVideoIds.has(vid)).length;
  }, [backendVideoIds, projects]);

  const filteredProjects = useMemo(() => {
    const query = projectSearch.trim().toLowerCase();
    return projects.filter((project) => {
      const matchesSource =
        projectFilter === "all" || project.sourceType === projectFilter;
      const matchesQuery =
        !query ||
        project.title.toLowerCase().includes(query) ||
        project.subject.toLowerCase().includes(query) ||
        (project.fileInfo?.name.toLowerCase().includes(query) ?? false);
      return matchesSource && matchesQuery;
    });
  }, [projects, projectFilter, projectSearch]);

  const renderEmptyProjectsState = (compact = false) => (
    <div
      className={`rounded-2xl border border-dashed border-slate-700/80 bg-[#080d1b]/90 text-center ${
        compact ? "p-8" : "p-10 sm:p-12"
      }`}
    >
      <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl border border-violet-500/25 bg-gradient-to-br from-violet-500/15 to-blue-500/15 text-violet-300">
        <FolderOpen className="h-7 w-7" />
      </div>
      <h3 className="mt-4 text-base sm:text-lg font-semibold text-white">
        No lecture projects yet
      </h3>
      <p className="mx-auto mt-1.5 max-w-md text-xs sm:text-sm leading-relaxed text-slate-400">
        Start by uploading a whiteboard lecture video or validating a YouTube
        URL. Your saved Phase 1 project configurations will appear here.
      </p>
      <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
        <button
          type="button"
          onClick={() => setActiveSection("new-project")}
          className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-4 py-2.5 text-xs sm:text-sm font-medium text-white shadow-md hover:from-violet-500 hover:to-blue-500 transition-all"
        >
          <PlusCircle className="h-4 w-4" />
          <span>Create New Project</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveSection("video-upload")}
          className="inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-900 px-4 py-2.5 text-xs sm:text-sm font-medium text-slate-200 hover:border-violet-500/40 hover:text-white transition-colors"
        >
          <FileVideo className="h-4 w-4 text-violet-400" />
          <span>Upload Video</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveSection("youtube-url")}
          className="inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-900 px-4 py-2.5 text-xs sm:text-sm font-medium text-slate-200 hover:border-blue-500/40 hover:text-white transition-colors"
        >
          <Link2 className="h-4 w-4 text-blue-400" />
          <span>YouTube URL</span>
        </button>
      </div>
    </div>
  );

  if (!authChecked) {
    return (
      <div className="min-h-screen bg-[#040711] text-slate-200 flex items-center justify-center p-6 text-sm">
        Checking BoardVerse AI authentication session...
      </div>
    );
  }

  if (!authUser) {
    return (
      <AuthGate
        backendConnection={backendConnection}
        sessionNotice={authSessionNotice}
        onAuthenticated={handleAuthenticated}
        onRetryBackend={handleManualRetryBackend}
      />
    );
  }

  const displayUserName =
    authUser.full_name?.trim() ||
    (settings.userName !== "Alex Rivera" ? settings.userName.trim() : "") ||
    authUser.email;
  const displaySettings: WorkspaceSettings = {
    ...settings,
    userName: displayUserName,
  };

  return (
    <div className="min-h-screen overflow-x-hidden bg-transparent text-slate-100">
      <Sidebar
        activeSection={activeSection}
        onSelectSection={setActiveSection}
        mobileOpen={mobileMenuOpen}
        onCloseMobile={() => setMobileMenuOpen(false)}
        settings={displaySettings}
        projectCount={projects.length}
        backendConnection={backendConnection}
        onRetryBackend={handleManualRetryBackend}
      />

      <div className="lg:pl-72 flex min-h-screen flex-col min-w-0">
        <Header
          activeSection={activeSection}
          onOpenMobileMenu={() => setMobileMenuOpen(true)}
          onNavigate={setActiveSection}
          settings={settings}
          backendConnection={backendConnection}
          onRetryBackend={handleManualRetryBackend}
          currentUser={authUser}
          onLogout={handleLogout}
        />

        <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6 lg:px-8 space-y-6">
          {/* 1. DASHBOARD VIEW */}
          {activeSection === "dashboard" && (
            <>
              {/* Welcome Section */}
              <section className="relative overflow-hidden rounded-2xl border border-violet-500/25 bg-gradient-to-br from-[#101836] via-[#0b1122] to-[#090e1d] p-6 sm:p-8 shadow-xl shadow-black/30">
                <div className="relative z-10 flex flex-col gap-6 lg:flex-row lg:items-center lg:justify-between">
                  <div className="max-w-2xl">
                    <div className="inline-flex items-center gap-2 rounded-full border border-violet-500/30 bg-violet-500/15 px-3 py-1 text-xs font-medium text-violet-200">
                      <Sparkles className="h-3.5 w-3.5 text-violet-400" />
                      <span>Welcome back, {displayUserName}</span>
                    </div>

                    <h2 className="mt-3 text-2xl font-bold tracking-tight text-white sm:text-3xl">
                      Turn Whiteboard Lectures into Chronological PDF Notes
                    </h2>
                    <p className="mt-2 text-sm leading-relaxed text-slate-300">
                      BoardVerse AI captures every board addition, intermediate
                      mathematical step, and erasure in teaching order—paired
                      with confidence scores so you can review before exporting.
                    </p>

                    <div className="mt-5 flex flex-wrap items-center gap-3">
                      <button
                        type="button"
                        onClick={() => setActiveSection("new-project")}
                        className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-4 py-2.5 text-sm font-semibold text-white shadow-lg shadow-violet-950/50 hover:from-violet-500 hover:to-blue-500 transition-all"
                      >
                        <span>Start New Project</span>
                        <ArrowRight className="h-4 w-4" />
                      </button>

                      <button
                        type="button"
                        onClick={() => setActiveSection("how-it-works")}
                        className="inline-flex items-center gap-2 rounded-xl border border-slate-700/80 bg-slate-900/70 px-4 py-2.5 text-sm font-medium text-slate-200 hover:border-violet-500/40 hover:text-white transition-colors"
                      >
                        <BookOpen className="h-4 w-4 text-blue-400" />
                        <span>How It Works</span>
                      </button>
                    </div>
                  </div>

                  {/* Output Mode Quick Summary Card */}
                  <div className="rounded-2xl border border-slate-800/90 bg-[#070b18]/90 p-4 lg:w-80 shrink-0 space-y-2.5">
                    <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                      3 Output Modes Supported
                    </p>
                    {OUTPUT_MODE_OPTIONS.map((mode) => (
                      <div
                        key={mode.id}
                        className="flex items-center justify-between rounded-xl border border-slate-800/80 bg-slate-900/60 px-3 py-2 text-xs"
                      >
                        <span className="font-medium text-slate-100">
                          {mode.title}
                        </span>
                        <span className="text-slate-400">{mode.badge}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </section>

              {/* Project Statistics */}
              <DashboardStats
                projects={projects}
                settings={settings}
                frameOverview={frameOverview}
                ocrOverview={ocrOverview}
                notesOverview={notesOverview}
              />

              {/* Quick New Project Studio (Upload + YouTube URL + Processing Options) */}
              <section aria-label="Quick project studio" className="space-y-3">
                <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <h2 className="text-lg font-semibold text-white">
                      Quick Project Studio
                    </h2>
                    <p className="text-xs text-slate-400">
                      Upload a video or paste a YouTube link, configure your
                      output mode, and validate your draft.
                    </p>
                  </div>
                </div>

                <NewProjectForm
                  sourceType={sourceType}
                  onChangeSourceType={setSourceType}
                  selectedFile={selectedFile}
                  rawFile={rawFile}
                  onSelectFile={handleSelectVideoFile}
                  onClearFile={handleClearVideoFile}
                  youtubeUrl={youtubeUrl}
                  youtubeVideoId={youtubeVideoId}
                  youtubeMetadata={youtubeMetadata}
                  onChangeYoutubeUrl={(url, videoId) => {
                    setYoutubeUrl(url);
                    setYoutubeVideoId(videoId);
                  }}
                  onChangeYoutubeMetadata={setYoutubeMetadata}
                  outputMode={outputMode}
                  onChangeOutputMode={setOutputModeOverride}
                  quality={quality}
                  onChangeQuality={setQualityOverride}
                  preserveIntermediateSteps={preserveIntermediateSteps}
                  onTogglePreserveSteps={setPreserveStepsOverride}
                  flagLowConfidence={flagLowConfidence}
                  onToggleFlagLowConfidence={setFlagLowConfidenceOverride}
                  onCreateProject={handleCreateProject}
                  onUpdateProject={handleUpdateProject}
                  onExtractionUpdated={() => refreshFrameOverview()}
                  onViewProjects={() => setActiveSection("my-projects")}
                  compactHeader
                />
              </section>

              {/* Recent Projects Section */}
              <section aria-label="Recent projects" className="space-y-3">
                <div className="flex items-center justify-between">
                  <div>
                    <h2 className="text-lg font-semibold text-white">
                      Recent Projects
                    </h2>
                    <p className="text-xs text-slate-400">
                      Phase 1 validated project drafts stored locally in your
                      browser.
                    </p>
                  </div>
                  {projects.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setActiveSection("my-projects")}
                      className="text-xs font-medium text-violet-300 hover:text-violet-200 transition-colors"
                    >
                      View all ({projects.length}) →
                    </button>
                  )}
                </div>

                {backendConnection.status === "connected" && legacyClaimableCount > 0 && (
                  <form
                    onSubmit={handleClaimLegacy}
                    className="flex flex-col gap-2 rounded-xl border border-blue-500/30 bg-blue-500/10 px-4 py-3 text-xs text-blue-100 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="flex items-start gap-2">
                      <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-blue-300" />
                      <div>
                        <p className="font-semibold">
                          {legacyClaimableCount} unassigned local lecture project(s) detected on disk
                        </p>
                        <p className="text-blue-200/80">
                          Enter the server recovery code (<code className="text-blue-100">backend/outputs/.legacy_recovery.code</code>) to safely claim them to your account.
                        </p>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        value={recoveryCodeInput}
                        onChange={(e) => setRecoveryCodeInput(e.target.value)}
                        placeholder="BV-XXXXXXXXXXXX"
                        className="rounded-lg border border-blue-400/35 bg-slate-950/90 px-2.5 py-1.5 text-xs text-white placeholder:text-slate-500"
                      />
                      <button
                        type="submit"
                        className="rounded-lg bg-blue-600 px-3 py-1.5 font-semibold text-white hover:bg-blue-500"
                      >
                        Claim Ownership
                      </button>
                    </div>
                  </form>
                )}

                {recoveryFeedback && (
                  <div className="rounded-xl border border-slate-700 bg-slate-900/90 px-4 py-2 text-xs text-slate-200">
                    {recoveryFeedback}
                  </div>
                )}

                {backendConnection.status === "connected" && hiddenBackendUploadsCount > 0 && (
                <div className="flex flex-col gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-xs text-amber-100 sm:flex-row sm:items-center sm:justify-between">
                  <span>
                    {hiddenBackendUploadsCount} uploaded backend video
                    {hiddenBackendUploadsCount > 1 ? "s are" : " is"} currently hidden from My Projects (dismissed earlier). Your original video and extracted frames remain preserved on disk.
                  </span>
                  <button
                    type="button"
                    onClick={handleRecoverBackendUploads}
                    className="self-start sm:self-center shrink-0 rounded-lg border border-amber-400/40 bg-amber-500/20 px-3 py-1.5 font-semibold text-amber-100 hover:bg-amber-500/30"
                  >
                    Restore Hidden Video{hiddenBackendUploadsCount > 1 ? "s" : ""}
                  </button>
                </div>
              )}

              {projects.length === 0 ? (
                  renderEmptyProjectsState(true)
                ) : (
                  <div className="grid grid-cols-1 gap-4">
                    {projects.slice(0, 3).map((project) => (
                      <ProjectCard
                        key={project.id}
                        project={project}
                        onUpdateProject={handleUpdateProject}
                        onDelete={handleDeleteProject}
                        onExtractionUpdated={() => refreshFrameOverview()}
                        youtubeCapabilities={youtubeCapabilities}
                      />
                    ))}
                  </div>
                )}
              </section>

              {/* Workflow Explanation */}
              <WorkflowSection />
            </>
          )}

          {/* 2. NEW PROJECT VIEW */}
          {activeSection === "new-project" && (
            <NewProjectForm
              sourceType={sourceType}
              onChangeSourceType={setSourceType}
              selectedFile={selectedFile}
              rawFile={rawFile}
              onSelectFile={handleSelectVideoFile}
              onClearFile={handleClearVideoFile}
              youtubeUrl={youtubeUrl}
              youtubeVideoId={youtubeVideoId}
              youtubeMetadata={youtubeMetadata}
              onChangeYoutubeUrl={(url, videoId) => {
                setYoutubeUrl(url);
                setYoutubeVideoId(videoId);
              }}
              onChangeYoutubeMetadata={setYoutubeMetadata}
              outputMode={outputMode}
              onChangeOutputMode={setOutputModeOverride}
              quality={quality}
              onChangeQuality={setQualityOverride}
              preserveIntermediateSteps={preserveIntermediateSteps}
              onTogglePreserveSteps={setPreserveStepsOverride}
              flagLowConfidence={flagLowConfidence}
              onToggleFlagLowConfidence={setFlagLowConfidenceOverride}
              onCreateProject={handleCreateProject}
              onUpdateProject={handleUpdateProject}
              onExtractionUpdated={() => refreshFrameOverview()}
              onViewProjects={() => setActiveSection("my-projects")}
            />
          )}

          {/* 3. MY PROJECTS VIEW */}
          {activeSection === "my-projects" && (
            <section className="space-y-5">
              <div className="flex flex-col gap-4 rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-5 sm:flex-row sm:items-center sm:justify-between">
                <div className="relative flex-1 max-w-md">
                  <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
                  <input
                    type="search"
                    value={projectSearch}
                    onChange={(e) => setProjectSearch(e.target.value)}
                    placeholder="Search projects by title, subject, or file..."
                    aria-label="Search projects"
                    className="w-full rounded-xl border border-slate-700/80 bg-[#080d1b] py-2 pl-10 pr-4 text-sm text-white placeholder:text-slate-500 focus:border-violet-500 focus:outline-none"
                  />
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {(["all", "file", "youtube"] as const).map((filterKey) => (
                    <button
                      key={filterKey}
                      type="button"
                      onClick={() => setProjectFilter(filterKey)}
                      className={`rounded-xl px-3 py-1.5 text-xs font-medium transition-colors ${
                        projectFilter === filterKey
                          ? "bg-violet-600 text-white"
                          : "border border-slate-800 bg-slate-900 text-slate-300 hover:text-white"
                      }`}
                    >
                      {filterKey === "all"
                        ? "All"
                        : filterKey === "file"
                        ? "Video File"
                        : "YouTube"}
                    </button>
                  ))}

                  {backendConnection.status === "connected" && (
                    <button
                      type="button"
                      onClick={handleRecoverBackendUploads}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-200 hover:bg-emerald-500/20 transition-colors"
                    >
                      <FileVideo className="h-3.5 w-3.5" />
                      <span>Recover Backend Videos</span>
                    </button>
                  )}

                  {projects.length > 0 && (
                    <button
                      type="button"
                      onClick={handleClearAllProjects}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/20 transition-colors"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      <span>Clear All</span>
                    </button>
                  )}
                </div>
              </div>

              {backendConnection.status === "connected" && hiddenBackendUploadsCount > 0 && (
                <div className="flex flex-col gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-xs text-amber-100 sm:flex-row sm:items-center sm:justify-between">
                  <span>
                    {hiddenBackendUploadsCount} uploaded backend video
                    {hiddenBackendUploadsCount > 1 ? "s are" : " is"} currently hidden from My Projects (dismissed earlier). Your original video and extracted frames remain preserved on disk.
                  </span>
                  <button
                    type="button"
                    onClick={handleRecoverBackendUploads}
                    className="self-start sm:self-center shrink-0 rounded-lg border border-amber-400/40 bg-amber-500/20 px-3 py-1.5 font-semibold text-amber-100 hover:bg-amber-500/30"
                  >
                    Restore Hidden Video{hiddenBackendUploadsCount > 1 ? "s" : ""}
                  </button>
                </div>
              )}

              {projects.length === 0 ? (
                renderEmptyProjectsState(false)
              ) : filteredProjects.length === 0 ? (
                <div className="rounded-2xl border border-slate-800 bg-[#0b1122] p-10 text-center">
                  <p className="text-sm font-medium text-white">
                    No matching projects found
                  </p>
                  <p className="mt-1 text-xs text-slate-400">
                    Try clearing your search or switching the source filter.
                  </p>
                  <button
                    type="button"
                    onClick={() => {
                      setProjectSearch("");
                      setProjectFilter("all");
                    }}
                    className="mt-4 rounded-xl border border-slate-700 bg-slate-900 px-4 py-2 text-xs font-medium text-slate-200 hover:text-white"
                  >
                    Reset Filters
                  </button>
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-4">
                  {filteredProjects.map((project) => (
                    <ProjectCard
                      key={project.id}
                      project={project}
                      onUpdateProject={handleUpdateProject}
                      onDelete={handleDeleteProject}
                      onExtractionUpdated={() => refreshFrameOverview()}
                      youtubeCapabilities={youtubeCapabilities}
                    />
                  ))}
                </div>
              )}
            </section>
          )}

          {/* 4. VIDEO UPLOAD VIEW */}
          {activeSection === "video-upload" && (
            <section className="rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-6 shadow-lg shadow-black/20 space-y-5">
              <div>
                <h2 className="text-lg sm:text-xl font-semibold text-white">
                  Upload a Whiteboard Lecture Video
                </h2>
                <p className="mt-1 text-xs sm:text-sm text-slate-400">
                  Test file selection, drag-and-drop, video metadata inspection,
                  and format validation locally in your browser.
                </p>
              </div>

              <VideoUpload
                selectedFile={selectedFile}
                onSelectFile={handleSelectVideoFile}
                onClearFile={handleClearVideoFile}
              />

              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-slate-800 bg-[#080d1b] p-4">
                <p className="text-xs text-slate-300">
                  {selectedFile
                    ? `Ready to configure "${selectedFile.name}" with an output mode and quality preset.`
                    : "Once you select a video file, you can continue directly to New Project."}
                </p>
                <button
                  type="button"
                  onClick={() => {
                    setSourceType("file");
                    setActiveSection("new-project");
                  }}
                  className="inline-flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-4 py-2 text-xs sm:text-sm font-medium text-white hover:from-violet-500 hover:to-blue-500 transition-all shrink-0"
                >
                  <span>Continue to New Project</span>
                  <ArrowRight className="h-4 w-4" />
                </button>
              </div>
            </section>
          )}

          {/* 5. YOUTUBE URL VIEW */}
          {activeSection === "youtube-url" && (
            <section className="rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-6 shadow-lg shadow-black/20 space-y-5">
              <div>
                <h2 className="text-lg sm:text-xl font-semibold text-white">
                  Import Lecture from YouTube URL
                </h2>
                <p className="mt-1 text-xs sm:text-sm text-slate-400">
                  Validate educational YouTube links and extract their video ID
                  before attaching them to a project draft.
                </p>
              </div>

              <YouTubeUrlInput
                url={youtubeUrl}
                videoId={youtubeVideoId}
                metadata={youtubeMetadata}
                onChangeUrl={(url, videoId) => {
                  setYoutubeUrl(url);
                  setYoutubeVideoId(videoId);
                }}
                onMetadataChange={setYoutubeMetadata}
              />

              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between rounded-xl border border-slate-800 bg-[#080d1b] p-4">
                <p className="text-xs text-slate-300">
                  {youtubeVideoId
                    ? `YouTube Video ID "${youtubeVideoId}" is validated and ready for project setup.`
                    : "Validate a YouTube URL above, then continue to New Project."}
                </p>
                <button
                  type="button"
                  onClick={() => {
                    setSourceType("youtube");
                    setActiveSection("new-project");
                  }}
                  className="inline-flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-4 py-2 text-xs sm:text-sm font-medium text-white hover:from-violet-500 hover:to-blue-500 transition-all shrink-0"
                >
                  <span>Continue to New Project</span>
                  <ArrowRight className="h-4 w-4" />
                </button>
              </div>
            </section>
          )}

          {/* 6. HOW IT WORKS VIEW */}
          {activeSection === "how-it-works" && (
            <div className="space-y-6">
              <WorkflowSection expanded />

              <section className="rounded-2xl border border-slate-800/90 bg-[#0b1122]/90 p-6 shadow-lg shadow-black/20">
                <h2 className="text-lg font-semibold text-white">
                  Output Modes Explained
                </h2>
                <p className="mt-1 text-xs sm:text-sm text-slate-400">
                  Every lecture can be exported in the format that fits your
                  study workflow best.
                </p>

                <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-3">
                  {OUTPUT_MODE_OPTIONS.map((mode) => (
                    <div
                      key={mode.id}
                      className="rounded-2xl border border-slate-800 bg-[#080d1b] p-5"
                    >
                      <span className="rounded-full bg-violet-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-violet-200">
                        {mode.badge}
                      </span>
                      <h3 className="mt-3 text-base font-semibold text-white">
                        {mode.title}
                      </h3>
                      <p className="mt-2 text-xs leading-relaxed text-slate-300">
                        {mode.summary}
                      </p>
                      <p className="mt-3 text-[11px] text-slate-400">
                        Best for: {mode.bestFor}
                      </p>
                    </div>
                  ))}
                </div>
              </section>
            </div>
          )}

          {/* 7. SETTINGS VIEW */}
          {activeSection === "settings" && (
            <SettingsSection
              settings={settings}
              onSaveSettings={handleSaveSettings}
            />
          )}
        </main>
      </div>
    </div>
  );
}
