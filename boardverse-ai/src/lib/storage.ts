import { useSyncExternalStore } from "react";
import { DEFAULT_WORKSPACE_SETTINGS } from "@/lib/constants";
import type { ProjectDraft, WorkspaceSettings } from "@/types/project";

const PROJECTS_STORAGE_KEY = "boardverse_phase1_projects_v1";
const SETTINGS_STORAGE_KEY = "boardverse_phase1_settings_v1";

const EMPTY_PROJECTS: ProjectDraft[] = [];

type Listener = () => void;

const projectListeners = new Set<Listener>();
const settingsListeners = new Set<Listener>();

let cachedProjectsRaw: string | null | undefined;
let cachedProjects: ProjectDraft[] = EMPTY_PROJECTS;

let cachedSettingsRaw: string | null | undefined;
let cachedSettings: WorkspaceSettings = DEFAULT_WORKSPACE_SETTINGS;

function subscribeProjects(listener: Listener): () => void {
  projectListeners.add(listener);
  return () => {
    projectListeners.delete(listener);
  };
}

function subscribeSettings(listener: Listener): () => void {
  settingsListeners.add(listener);
  return () => {
    settingsListeners.delete(listener);
  };
}

function isRecoveredId(id: string): boolean {
  return id.startsWith("recovered-");
}

function scoreDraftRichness(project: ProjectDraft): number {
  let score = 0;
  if (!isRecoveredId(project.id)) score += 100;
  if (project.backendVideoId) score += 20;
  if (project.backendMetadata) score += 10;
  if (project.youtubeMetadata) score += 10;
  if (project.subject && project.subject !== "Recovered Backend Upload") score += 2;
  return score;
}

/**
 * Idempotently deduplicates project lists without removing intentionally separate
 * user projects that happen to reference the same video file.
 */
export function deduplicateProjects(projects: ProjectDraft[]): ProjectDraft[] {
  // 1. Deduplicate identical project IDs (keeping richer record)
  const byId = new Map<string, ProjectDraft>();
  for (const item of projects) {
    if (!item || typeof item.id !== "string") continue;
    const existing = byId.get(item.id);
    if (!existing || scoreDraftRichness(item) >= scoreDraftRichness(existing)) {
      byId.set(item.id, item);
    }
  }

  const uniqueById = Array.from(byId.values());

  // Build lookup of recovered entries by video_id and by (filename, sizeBytes)
  const recoveredByVideoId = new Map<string, ProjectDraft>();
  for (const item of uniqueById) {
    if (isRecoveredId(item.id) && item.backendVideoId) {
      recoveredByVideoId.set(item.backendVideoId, item);
    }
  }

  // Enrich legacy Phase 1/2 local file drafts that match a recovered video by name + size
  const enriched = uniqueById.map((item) => {
    if (
      !isRecoveredId(item.id) &&
      item.sourceType === "file" &&
      !item.backendVideoId &&
      item.fileInfo
    ) {
      for (const recovered of recoveredByVideoId.values()) {
        if (
          recovered.fileInfo &&
          recovered.fileInfo.name === item.fileInfo.name &&
          recovered.fileInfo.sizeBytes === item.fileInfo.sizeBytes
        ) {
          return {
            ...item,
            status: recovered.status,
            backendVideoId: recovered.backendVideoId,
            backendStoredFilename: recovered.backendStoredFilename,
            backendStatus: recovered.backendStatus,
            backendPhase: recovered.backendPhase,
            backendProgressPercent: recovered.backendProgressPercent,
            backendUploadedAt: recovered.backendUploadedAt,
            backendMessage: recovered.backendMessage,
            backendMetadata: recovered.backendMetadata,
          };
        }
      }
    }
    return item;
  });

  // Track all video IDs already represented by a real (non-recovered) user project
  const userVideoIds = new Set<string>();
  for (const item of enriched) {
    if (!isRecoveredId(item.id) && item.backendVideoId) {
      userVideoIds.add(item.backendVideoId);
    }
  }

  // Filter out redundant recovered-<videoId> entries if a real user project owns that videoId,
  // ensure each recovered-<videoId> appears at most once, and deduplicate accidental
  // duplicate unassociated YouTube drafts with identical (youtubeVideoId, normalized title).
  const seenRecoveredVideoIds = new Set<string>();
  const seenYoutubeSignatures = new Set<string>();
  const finalList: ProjectDraft[] = [];

  for (const item of enriched) {
    if (isRecoveredId(item.id) && item.backendVideoId) {
      if (
        userVideoIds.has(item.backendVideoId) ||
        seenRecoveredVideoIds.has(item.backendVideoId)
      ) {
        continue;
      }
      seenRecoveredVideoIds.add(item.backendVideoId);
    }
    if (item.sourceType === "youtube" && item.youtubeVideoId && !item.backendVideoId) {
      const sig = `${item.youtubeVideoId}::${item.title.trim().toLowerCase()}`;
      if (seenYoutubeSignatures.has(sig)) {
        continue;
      }
      seenYoutubeSignatures.add(sig);
    }
    finalList.push(item);
  }

  return finalList;
}

function getProjectsSnapshot(): ProjectDraft[] {
  if (typeof window === "undefined") return EMPTY_PROJECTS;
  try {
    const raw = window.localStorage.getItem(PROJECTS_STORAGE_KEY);
    if (raw === cachedProjectsRaw) {
      return cachedProjects;
    }
    cachedProjectsRaw = raw;
    if (!raw) {
      cachedProjects = EMPTY_PROJECTS;
      return cachedProjects;
    }
    const parsed: unknown = JSON.parse(raw);
    cachedProjects = Array.isArray(parsed)
      ? deduplicateProjects(parsed as ProjectDraft[])
      : EMPTY_PROJECTS;
    return cachedProjects;
  } catch {
    return EMPTY_PROJECTS;
  }
}

function getProjectsServerSnapshot(): ProjectDraft[] {
  return EMPTY_PROJECTS;
}

function getSettingsSnapshot(): WorkspaceSettings {
  if (typeof window === "undefined") return DEFAULT_WORKSPACE_SETTINGS;
  try {
    const raw = window.localStorage.getItem(SETTINGS_STORAGE_KEY);
    if (raw === cachedSettingsRaw) {
      return cachedSettings;
    }
    cachedSettingsRaw = raw;
    if (!raw) {
      cachedSettings = DEFAULT_WORKSPACE_SETTINGS;
      return cachedSettings;
    }
    const parsed = JSON.parse(raw) as Partial<WorkspaceSettings>;
    cachedSettings = {
      ...DEFAULT_WORKSPACE_SETTINGS,
      ...parsed,
    };
    return cachedSettings;
  } catch {
    return DEFAULT_WORKSPACE_SETTINGS;
  }
}

function getSettingsServerSnapshot(): WorkspaceSettings {
  return DEFAULT_WORKSPACE_SETTINGS;
}

export function useSavedProjects(): ProjectDraft[] {
  return useSyncExternalStore(
    subscribeProjects,
    getProjectsSnapshot,
    getProjectsServerSnapshot
  );
}

export function useWorkspaceSettings(): WorkspaceSettings {
  return useSyncExternalStore(
    subscribeSettings,
    getSettingsSnapshot,
    getSettingsServerSnapshot
  );
}

export function saveProjects(projects: ProjectDraft[]): void {
  if (typeof window === "undefined") return;
  const deduped = deduplicateProjects(projects);
  try {
    const serialized = JSON.stringify(deduped);
    window.localStorage.setItem(PROJECTS_STORAGE_KEY, serialized);
    cachedProjectsRaw = serialized;
    cachedProjects = deduped;
  } catch {
    // Ignore storage quota errors in Phase 1 local draft storage.
  }
  projectListeners.forEach((listener) => listener());
}

export function normalizeStoredProjects(): void {
  if (typeof window === "undefined") return;
  try {
    const raw = window.localStorage.getItem(PROJECTS_STORAGE_KEY);
    if (!raw) return;
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return;
    const deduped = deduplicateProjects(parsed as ProjectDraft[]);
    if (deduped.length !== parsed.length) {
      saveProjects(deduped);
    }
  } catch {
    // Ignore malformed storage
  }
}

export function addSavedProject(draft: ProjectDraft): void {
  const current = getProjectsSnapshot();
  saveProjects([draft, ...current]);
}

export function updateSavedProject(
  id: string,
  patch: Partial<ProjectDraft>
): void {
  const current = getProjectsSnapshot();
  saveProjects(
    current.map((item) => (item.id === id ? { ...item, ...patch } : item))
  );
}

export function deleteSavedProject(id: string): void {
  const current = getProjectsSnapshot();
  saveProjects(current.filter((item) => item.id !== id));
}

export function clearAllSavedProjects(): void {
  saveProjects([]);
}

export function mergeBackendProjects(
  backendProjects: ProjectDraft[]
): ProjectDraft[] {
  const local = getProjectsSnapshot();
  const byId = new Map<string, ProjectDraft>();
  const byVideoId = new Map<string, ProjectDraft>();

  for (const item of local) {
    byId.set(item.id, item);
    if (item.backendVideoId) {
      byVideoId.set(item.backendVideoId, item);
    }
  }

  const merged: ProjectDraft[] = [...local];
  let changed = false;

  for (const remote of backendProjects) {
    // Match by exact project ID first; if remote is an auto-recovered record,
    // match any existing local project referencing that same backendVideoId or filename+size.
    let existing = byId.get(remote.id);

    if (!existing && isRecoveredId(remote.id) && remote.backendVideoId) {
      existing = byVideoId.get(remote.backendVideoId);
      if (!existing && remote.fileInfo) {
        existing = merged.find(
          (item) =>
            item.sourceType === "file" &&
            !item.backendVideoId &&
            item.fileInfo?.name === remote.fileInfo?.name &&
            item.fileInfo?.sizeBytes === remote.fileInfo?.sizeBytes
        );
      }
    }

    if (!existing) {
      merged.push(remote);
      changed = true;
    } else if (
      existing.backendVideoId !== remote.backendVideoId ||
      (!existing.backendMetadata && remote.backendMetadata) ||
      (!existing.youtubeMetadata && remote.youtubeMetadata) ||
      existing.youtubeIngestionStatus !== remote.youtubeIngestionStatus ||
      existing.frameExtractionStatus !== remote.frameExtractionStatus ||
      existing.frameExtractionRunId !== remote.frameExtractionRunId ||
      existing.frameCount !== remote.frameCount ||
      existing.ocrStatus !== remote.ocrStatus ||
      existing.ocrRunId !== remote.ocrRunId ||
      existing.ocrProcessedCount !== remote.ocrProcessedCount
    ) {
      const idx = merged.findIndex((p) => p.id === existing.id);
      if (idx !== -1) {
        const videoDetached = Boolean(existing.backendVideoId && !remote.backendVideoId);
        merged[idx] = {
          ...existing,
          status: remote.status,
          fileInfo: videoDetached ? null : remote.fileInfo ?? existing.fileInfo,
          backendVideoId: remote.backendVideoId ?? undefined,
          backendStoredFilename: remote.backendStoredFilename ?? undefined,
          backendStatus: remote.backendStatus ?? (videoDetached ? "metadata_retrieved" : existing.backendStatus),
          backendPhase: remote.backendPhase ?? existing.backendPhase,
          backendProgressPercent:
            remote.backendProgressPercent ?? (videoDetached ? undefined : existing.backendProgressPercent),
          backendUploadedAt: remote.backendUploadedAt ?? (videoDetached ? undefined : existing.backendUploadedAt),
          backendMessage: remote.backendMessage ?? existing.backendMessage,
          backendMetadata: videoDetached ? undefined : remote.backendMetadata ?? existing.backendMetadata,
          youtubeMetadata: remote.youtubeMetadata ?? existing.youtubeMetadata,
          youtubeIngestionStatus:
            remote.youtubeIngestionStatus ?? existing.youtubeIngestionStatus,
          frameExtractionStatus:
            videoDetached ? null : remote.frameExtractionStatus ?? existing.frameExtractionStatus,
          frameExtractionRunId:
            videoDetached ? null : remote.frameExtractionRunId ?? existing.frameExtractionRunId,
          frameExtractionMode:
            videoDetached ? null : remote.frameExtractionMode ?? existing.frameExtractionMode,
          frameCount: videoDetached ? null : remote.frameCount ?? existing.frameCount,
          frameExtractionUpdatedAt:
            videoDetached ? null : remote.frameExtractionUpdatedAt ?? existing.frameExtractionUpdatedAt,
          ocrStatus: videoDetached ? null : remote.ocrStatus ?? existing.ocrStatus,
          ocrRunId: videoDetached ? null : remote.ocrRunId ?? existing.ocrRunId,
          ocrProcessedCount:
            videoDetached ? null : remote.ocrProcessedCount ?? existing.ocrProcessedCount,
          ocrSuccessCount:
            videoDetached ? null : remote.ocrSuccessCount ?? existing.ocrSuccessCount,
          ocrFailedCount:
            videoDetached ? null : remote.ocrFailedCount ?? existing.ocrFailedCount,
          ocrReviewCount:
            videoDetached ? null : remote.ocrReviewCount ?? existing.ocrReviewCount,
        };
        changed = true;
      }
    }
  }

  const remoteIds = new Set(backendProjects.map((p) => p.id));

  // Keep recovered-* entries consistent with the authoritative backend store
  // (so projects dismissed on the backend don't drift between tabs/refreshes).
  const synced = merged.filter(
    (item) => !isRecoveredId(item.id) || remoteIds.has(item.id)
  );
  if (synced.length !== merged.length) {
    changed = true;
  }

  const dedupedMerged = deduplicateProjects(synced);
  if (changed || dedupedMerged.length !== local.length) {
    dedupedMerged.sort(
      (a, b) =>
        new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime()
    );
    saveProjects(dedupedMerged);
  }

  // Return any local-only user projects not yet persisted on the backend
  return dedupedMerged.filter(
    (item) => !isRecoveredId(item.id) && !remoteIds.has(item.id)
  );
}

export function saveWorkspaceSettings(settings: WorkspaceSettings): void {
  if (typeof window === "undefined") return;
  try {
    const serialized = JSON.stringify(settings);
    window.localStorage.setItem(SETTINGS_STORAGE_KEY, serialized);
    cachedSettingsRaw = serialized;
    cachedSettings = settings;
  } catch {
    // Ignore storage quota errors in Phase 1 local preferences.
  }
  settingsListeners.forEach((listener) => listener());
}
