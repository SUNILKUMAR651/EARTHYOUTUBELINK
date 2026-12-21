import type {
  ExtractionJobStatusResponse,
  ExtractionStartResponse,
  ExtractionSummary,
  FrameEvidenceResponse,
  FrameEventFilter,
  FrameExtractionConfig,
  FrameListResponse,
  FrameOverviewStats,
  FrameReviewSelection,
  FrameSortOption,
  NoteBlockItem,
  NoteBlockType,
  NotesEditorMutationResponse,
  NotesEditorWorkspaceResponse,
  NotesOverviewStats,
  OCRJobStatusResponse,
  OCROverviewStats,
  OCRResultFilter,
  OCRResultListResponse,
  OCRScope,
  OCRSortOption,
  OCRStartResponse,
  OutputMode,
  PDFHistoryResponse,
  PDFJobStatusResponse,
  ProcessingQuality,
  ProjectDraft,
  ReconstructedNotesResponse,
  ReconstructionJobStatusResponse,
  ReviewVerificationStatus,
  VideoMetadataSummary,
  YouTubeIngestionCapabilities,
  YouTubeIngestionResponse,
  YouTubeMetadataSummary,
  YouTubeProjectStatusResponse,
} from "@/types/project";

const DEFAULT_API_BASE_URL = "http://localhost:8000/api/v1";
const AUTH_TOKEN_STORAGE_KEY = "boardverse_auth_token_v1";

export function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(AUTH_TOKEN_STORAGE_KEY);
    return raw && raw.trim().length > 0 ? raw.trim() : null;
  } catch {
    return null;
  }
}

export function setAuthToken(token: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, token);
  } catch {
    // Ignore storage quota issues cleanly
  }
}

export function clearAuthToken(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
  } catch {
    // Ignore storage issues cleanly
  }
}

export function getAuthFetchInit(init: RequestInit = {}): RequestInit {
  const token = getAuthToken();
  const headers = new Headers(init.headers ?? undefined);
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  return {
    ...init,
    credentials: "include",
    headers,
  };
}

export interface AuthUserProfile {
  id: string;
  email: string;
  full_name: string;
  role: string;
  is_active: boolean;
  created_at: string;
}

export interface AuthSessionResponse {
  user: AuthUserProfile;
  access_token: string;
  token_type: string;
  expires_at: string;
  legacy_claimable_count: number;
}

export function getApiBaseUrl(): string {
  const configured = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();
  if (configured && configured.length > 0) {
    return configured.replace(/\/+$/, "");
  }
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host === "localhost" || host === "127.0.0.1") {
      return `${window.location.protocol}//${host}:8000/api/v1`;
    }
    return `${window.location.origin}/api/v1`;
  }
  return DEFAULT_API_BASE_URL;
}

export function resolveBackendAssetUrl(apiRelativePath: string): string {
  if (/^https?:\/\//i.test(apiRelativePath)) {
    return apiRelativePath;
  }
  const baseUrl = getApiBaseUrl();
  try {
    const parsed = new URL(baseUrl);
    if (apiRelativePath.startsWith("/")) {
      return `${parsed.origin}${apiRelativePath}`;
    }
    return `${baseUrl}/${apiRelativePath}`;
  } catch {
    if (apiRelativePath.startsWith("/")) {
      return apiRelativePath;
    }
    return `${baseUrl}/${apiRelativePath}`;
  }
}

export function resolveProxyAssetUrl(apiRelativePath: string): string {
  if (apiRelativePath.startsWith("/api/v1/")) {
    return apiRelativePath;
  }
  try {
    const parsed = new URL(apiRelativePath);
    return `${parsed.pathname}${parsed.search}`;
  } catch {
    return apiRelativePath.startsWith("/")
      ? apiRelativePath
      : `/api/v1/${apiRelativePath}`;
  }
}

function emitBackendConnectivityEvent(reachable: boolean): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(
    new CustomEvent(
      reachable ? "boardverse:backend-reachable" : "boardverse:backend-unreachable"
    )
  );
}

export interface BackendHealthResponse {
  status: string;
  service: string;
  version: string;
  environment: string;
  phase: string;
  ffmpeg_available?: boolean;
  ffprobe_available?: boolean;
  opencv_available?: boolean;
  ocr_engine?: string;
  ocr_available?: boolean;
  ocr_engine_version?: string;
  ocr_languages?: string[];
  pdf_engine?: string;
  pdf_available?: boolean;
  devanagari_shaping?: boolean;
  youtube_api_key_configured?: boolean;
  timestamp: string;
}

export interface BackendVideoMetadata extends VideoMetadataSummary {
  video_id: string;
  original_filename: string;
  stored_filename: string;
  file_size_bytes: number;
  output_mode: OutputMode;
  quality: ProcessingQuality;
  uploaded_at: string;
  processing_status: string;
}

export interface BackendUploadResponse {
  video_id: string;
  original_filename: string;
  stored_filename: string;
  content_type: string;
  file_size_bytes: number;
  output_mode: OutputMode;
  quality: ProcessingQuality;
  status: string;
  progress_percent: number;
  uploaded_at: string;
  metadata: BackendVideoMetadata | null;
  message: string;
  frame_extraction_status?: string | null;
  frame_extraction_run_id?: string | null;
}

export interface BackendVideoStatusResponse {
  video_id: string;
  status: string;
  phase: string;
  progress_percent: number;
  original_filename: string | null;
  file_size_bytes: number | null;
  output_mode: OutputMode | null;
  quality: ProcessingQuality | null;
  uploaded_at: string | null;
  prepared_available?: boolean;
  error_detail?: string | null;
  metadata?: BackendVideoMetadata | null;
  message: string;
  frame_extraction_status?: string | null;
  frame_extraction_run_id?: string | null;
}

export type BackendNoteBlock = NoteBlockItem;

export interface BackendNotesResponse {
  video_id: string;
  status: string;
  phase_notice: string;
  output_mode: OutputMode | null;
  generated_at: string | null;
  overall_confidence: number | null;
  blocks: BackendNoteBlock[];
  pdf_ready: boolean;
}

export interface BackendConnectionState {
  status: "checking" | "connected" | "offline";
  serviceName?: string;
  version?: string;
  phase?: string;
  ffmpegAvailable?: boolean;
  ffprobeAvailable?: boolean;
  opencvAvailable?: boolean;
  ocrAvailable?: boolean;
  ocrEngineVersion?: string;
  error?: string;
}

export class ApiError extends Error {
  statusCode: number;
  detail: unknown;

  constructor(message: string, statusCode: number, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.statusCode = statusCode;
    this.detail = detail;
  }
}

function extractErrorMessage(payload: unknown, fallbackStatus: number): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail.length > 0) {
      return detail
        .map((item) =>
          typeof item === "object" && item && "msg" in item
            ? String((item as { msg: unknown }).msg)
            : JSON.stringify(item)
        )
        .join("; ");
    }
  }
  return `Request failed with status ${fallbackStatus}`;
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {},
  timeoutMs = 5000
): Promise<T> {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

  const externalSignal = init.signal;
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  const fetchAndParse = async (targetUrl: string): Promise<T> => {
    const authInit = getAuthFetchInit({
      ...init,
      signal: controller.signal,
    });
    const response = await fetch(targetUrl, authInit);

    const contentType = response.headers.get("content-type") ?? "";
    const payload = contentType.includes("application/json")
      ? await response.json()
      : null;

    if (!response.ok) {
      if (
        response.status === 401 &&
        typeof window !== "undefined" &&
        !path.startsWith("/auth/login") &&
        !path.startsWith("/auth/register")
      ) {
        clearAuthToken();
        window.dispatchEvent(new CustomEvent("boardverse:auth-expired"));
      }
      throw new ApiError(
        extractErrorMessage(payload, response.status),
        response.status,
        payload
      );
    }

    emitBackendConnectivityEvent(true);
    return payload as T;
  };

  try {
    const primaryUrl = `${getApiBaseUrl()}${path}`;
    try {
      return await fetchAndParse(primaryUrl);
    } catch (primaryErr) {
      // Only fall back to direct IPv4 127.0.0.1 backend on network/CORS errors (not HTTP 4xx/5xx or aborts)
      const isAbort =
        (primaryErr instanceof DOMException && primaryErr.name === "AbortError") ||
        controller.signal.aborted;
      const isHttpErr = primaryErr instanceof ApiError;
      const ipv4FallbackUrl = primaryUrl.includes("localhost:")
        ? primaryUrl.replace("localhost:", "127.0.0.1:")
        : `http://127.0.0.1:8000/api/v1${path}`;
      if (!isAbort && !isHttpErr && typeof window !== "undefined" && primaryUrl !== ipv4FallbackUrl) {
        try {
          return await fetchAndParse(ipv4FallbackUrl);
        } catch (fallbackErr) {
          if (fallbackErr instanceof ApiError) {
            throw fallbackErr;
          }
          // Fall through to unified network error below
        }
      }
      throw primaryErr;
    }
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.statusCode === 0) {
        emitBackendConnectivityEvent(false);
      } else {
        emitBackendConnectivityEvent(true);
      }
      throw error;
    }
    if (error instanceof DOMException && error.name === "AbortError") {
      // Request timeout during heavy CPU OCR does not mean FastAPI stopped
      throw new ApiError("Backend request timed out while server was busy.", 408);
    }
    emitBackendConnectivityEvent(false);
    throw new ApiError(
      error instanceof Error
        ? `${error.message} (verify FastAPI is running on http://localhost:8000)`
        : "Unable to reach the FastAPI backend.",
      0
    );
  } finally {
    clearTimeout(timeoutId);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export async function checkBackendHealth(
  signal?: AbortSignal
): Promise<BackendHealthResponse> {
  return requestJson<BackendHealthResponse>(
    "/health",
    {
      method: "GET",
      cache: "no-store",
      signal,
    },
    15000
  );
}

function sendMultipartWithProgress<T>(
  path: string,
  formData: FormData,
  onProgress?: (percent: number) => void
): Promise<T> {
  return new Promise((resolve, reject) => {
    const attemptSend = (url: string, allowIpv4Fallback: boolean) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url);
      xhr.withCredentials = true;
      const token = getAuthToken();
      if (token) {
        xhr.setRequestHeader("Authorization", `Bearer ${token}`);
      }
      xhr.timeout = 1800000;

      xhr.upload.onprogress = (event) => {
        if (!onProgress) return;
        if (event.lengthComputable && event.total > 0) {
          const pct = Math.min(100, Math.round((event.loaded / event.total) * 100));
          onProgress(pct);
        }
      };

      xhr.onload = () => {
        let payload: unknown = null;
        try {
          payload = xhr.responseText ? JSON.parse(xhr.responseText) : null;
        } catch {
          payload = null;
        }

        if (xhr.status >= 200 && xhr.status < 300) {
          emitBackendConnectivityEvent(true);
          if (onProgress) onProgress(100);
          resolve(payload as T);
        } else {
          reject(
            new ApiError(
              extractErrorMessage(payload, xhr.status),
              xhr.status,
              payload
            )
          );
        }
      };

      xhr.onerror = () => {
        const ipv4Url = url.includes("localhost:")
          ? url.replace("localhost:", "127.0.0.1:")
          : `http://127.0.0.1:8000/api/v1${path}`;
        if (allowIpv4Fallback && typeof window !== "undefined" && ipv4Url !== url) {
          attemptSend(ipv4Url, false);
          return;
        }
        emitBackendConnectivityEvent(false);
        reject(
          new ApiError(
            "Network error: Unable to reach the FastAPI backend for upload.",
            0
          )
        );
      };

      xhr.ontimeout = () => {
        reject(
          new ApiError("Video upload timed out while waiting for backend.", 408)
        );
      };

      xhr.send(formData);
    };

    attemptSend(`${getApiBaseUrl()}${path}`, true);
  });
}

export function uploadVideoToBackend(
  file: File,
  outputMode: OutputMode,
  quality: ProcessingQuality,
  onProgress?: (percent: number) => void,
  options?: {
    preserveIntermediateSteps?: boolean;
    autoExtractFrames?: boolean;
    autoRunOcr?: boolean;
    autoGeneratePdf?: boolean;
  }
): Promise<BackendUploadResponse> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("output_mode", outputMode);
  formData.append("quality", quality);
  formData.append(
    "preserve_intermediate_steps",
    String(options?.preserveIntermediateSteps ?? true)
  );
  formData.append(
    "auto_extract_frames",
    String(options?.autoExtractFrames ?? true)
  );
  formData.append(
    "auto_run_ocr",
    String(options?.autoRunOcr ?? false)
  );
  formData.append(
    "auto_generate_pdf",
    String(options?.autoGeneratePdf ?? false)
  );
  return sendMultipartWithProgress<BackendUploadResponse>(
    "/video/upload",
    formData,
    onProgress
  );
}

export async function getVideoProcessingStatus(
  videoId: string
): Promise<BackendVideoStatusResponse> {
  return requestJson<BackendVideoStatusResponse>(
    `/video/status/${encodeURIComponent(videoId)}`,
    { method: "GET", cache: "no-store" },
    10000
  );
}

export async function getVideoMetadata(
  videoId: string
): Promise<BackendVideoMetadata> {
  return requestJson<BackendVideoMetadata>(
    `/video/metadata/${encodeURIComponent(videoId)}`,
    { method: "GET", cache: "no-store" },
    10000
  );
}

export async function getVideoNotes(
  videoId: string
): Promise<BackendNotesResponse> {
  return requestJson<BackendNotesResponse>(
    `/notes/${encodeURIComponent(videoId)}`,
    { method: "GET", cache: "no-store" }
  );
}

export async function listBackendProjects(
  signal?: AbortSignal
): Promise<ProjectDraft[]> {
  return requestJson<ProjectDraft[]>(
    "/projects",
    {
      method: "GET",
      cache: "no-store",
      signal,
    },
    15000
  );
}

export async function saveBackendProject(
  project: ProjectDraft
): Promise<ProjectDraft> {
  return requestJson<ProjectDraft>(
    "/projects",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(project),
      keepalive: true,
    },
    10000
  );
}

export async function deleteBackendProject(projectId: string): Promise<void> {
  await requestJson<{ deleted: boolean; project_id: string }>(
    `/projects/${encodeURIComponent(projectId)}`,
    { method: "DELETE", keepalive: true },
    10000
  );
}

export async function recoverBackendUploadProjects(): Promise<ProjectDraft[]> {
  return requestJson<ProjectDraft[]>(
    "/projects/recover-uploads",
    { method: "POST" },
    15000
  );
}

export async function fetchYouTubeMetadata(
  youtubeUrl: string,
  forceRefresh = false
): Promise<YouTubeMetadataSummary> {
  const payload = { youtube_url: youtubeUrl, force_refresh: forceRefresh };
  try {
    return await requestJson<YouTubeMetadataSummary>(
      "/youtube/metadata",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
      20000
    );
  } catch (err) {
    if (err instanceof ApiError && (err.statusCode === 408 || err.statusCode >= 502)) {
      await new Promise((r) => setTimeout(r, 400));
      return requestJson<YouTubeMetadataSummary>(
        "/youtube/metadata",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        },
        20000
      );
    }
    throw err;
  }
}

export async function getYouTubeIngestionCapabilities(
  signal?: AbortSignal
): Promise<YouTubeIngestionCapabilities> {
  return requestJson<YouTubeIngestionCapabilities>(
    "/youtube/ingestion/capabilities",
    { method: "GET", cache: "no-store", signal },
    12000
  );
}

export async function startYouTubeIngestion(
  projectId: string
): Promise<YouTubeIngestionResponse> {
  return requestJson<YouTubeIngestionResponse>(
    `/youtube/projects/${encodeURIComponent(projectId)}/ingest`,
    { method: "POST" },
    30000
  );
}

export async function ingestAuthorizedDirectMediaUrl(
  projectId: string,
  payload: {
    media_url: string;
    auto_extract_frames?: boolean;
    auto_run_ocr?: boolean;
    auto_generate_pdf?: boolean;
  }
): Promise<YouTubeIngestionResponse> {
  return requestJson<YouTubeIngestionResponse>(
    `/youtube/projects/${encodeURIComponent(projectId)}/ingest-media-url`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    60000
  );
}

export async function processYouTubeProject(
  projectId: string,
  payload: {
    mode?: string;
    run_frame_extraction?: boolean;
    run_ocr?: boolean;
    generate_pdf?: boolean;
    force_reprocess?: boolean;
  } = {}
): Promise<YouTubeProjectStatusResponse> {
  return requestJson<YouTubeProjectStatusResponse>(
    `/youtube/projects/${encodeURIComponent(projectId)}/process`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    30000
  );
}

export function associateLocalVideoToYouTubeProject(
  projectId: string,
  file: File,
  outputMode: OutputMode,
  quality: ProcessingQuality,
  onProgress?: (percent: number) => void,
  options?: {
    preserveIntermediateSteps?: boolean;
    autoExtractFrames?: boolean;
    autoRunOcr?: boolean;
    autoGeneratePdf?: boolean;
  }
): Promise<YouTubeIngestionResponse> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("output_mode", outputMode);
  formData.append("quality", quality);
  formData.append(
    "preserve_intermediate_steps",
    String(options?.preserveIntermediateSteps ?? true)
  );
  formData.append(
    "auto_extract_frames",
    String(options?.autoExtractFrames ?? true)
  );
  formData.append(
    "auto_run_ocr",
    String(options?.autoRunOcr ?? false)
  );
  formData.append(
    "auto_generate_pdf",
    String(options?.autoGeneratePdf ?? options?.autoRunOcr ?? false)
  );
  return sendMultipartWithProgress<YouTubeIngestionResponse>(
    `/youtube/projects/${encodeURIComponent(projectId)}/associate-video`,
    formData,
    onProgress
  );
}

export async function getYouTubeProjectStatus(
  projectId: string
): Promise<YouTubeProjectStatusResponse> {
  return requestJson<YouTubeProjectStatusResponse>(
    `/youtube/projects/${encodeURIComponent(projectId)}/status`,
    { method: "GET", cache: "no-store" },
    10000
  );
}

export async function startYouTubeDownloadAndProcess(
  projectId: string,
  payload: {
    auto_extract_frames?: boolean;
    auto_run_ocr?: boolean;
    auto_generate_pdf?: boolean;
    mode?: string;
    quality?: string;
  } = {}
): Promise<YouTubeProjectStatusResponse> {
  return requestJson<YouTubeProjectStatusResponse>(
    `/youtube/projects/${encodeURIComponent(projectId)}/ingest-youtube`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    30000
  );
}

export async function detachYouTubeProjectVideo(
  projectId: string
): Promise<YouTubeProjectStatusResponse> {
  return requestJson<YouTubeProjectStatusResponse>(
    `/youtube/projects/${encodeURIComponent(projectId)}/video`,
    { method: "DELETE" },
    15000
  );
}

export async function listUploadedVideos(
  signal?: AbortSignal
): Promise<BackendVideoMetadata[]> {
  return requestJson<BackendVideoMetadata[]>(
    "/video/list",
    { method: "GET", cache: "no-store", signal },
    10000
  );
}

export async function getFramesOverview(
  signal?: AbortSignal
): Promise<FrameOverviewStats> {
  return requestJson<FrameOverviewStats>(
    "/video/frames/overview",
    { method: "GET", cache: "no-store", signal },
    10000
  );
}

export async function startFrameExtraction(
  videoId: string,
  config: FrameExtractionConfig
): Promise<ExtractionStartResponse> {
  return requestJson<ExtractionStartResponse>(
    `/video/${encodeURIComponent(videoId)}/frames/extract`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    },
    15000
  );
}

export async function getFrameExtractionStatus(
  videoId: string,
  signal?: AbortSignal
): Promise<ExtractionJobStatusResponse> {
  return requestJson<ExtractionJobStatusResponse>(
    `/video/${encodeURIComponent(videoId)}/frames/status`,
    { method: "GET", cache: "no-store", signal },
    10000
  );
}

export async function cancelFrameExtraction(
  videoId: string
): Promise<ExtractionJobStatusResponse> {
  return requestJson<ExtractionJobStatusResponse>(
    `/video/${encodeURIComponent(videoId)}/frames/cancel`,
    { method: "POST" },
    10000
  );
}

export async function retryFrameExtraction(
  videoId: string,
  config?: FrameExtractionConfig
): Promise<ExtractionStartResponse> {
  return requestJson<ExtractionStartResponse>(
    `/video/${encodeURIComponent(videoId)}/frames/retry`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: config ? JSON.stringify(config) : undefined,
    },
    15000
  );
}

export async function getFrameExtractionSummary(
  videoId: string,
  runId?: string
): Promise<ExtractionSummary> {
  const qs = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
  return requestJson<ExtractionSummary>(
    `/video/${encodeURIComponent(videoId)}/frames/summary${qs}`,
    { method: "GET", cache: "no-store" },
    10000
  );
}

export async function listExtractedFrames(
  videoId: string,
  options: {
    page?: number;
    pageSize?: number;
    sortBy?: FrameSortOption;
    eventFilter?: FrameEventFilter;
    runId?: string;
    signal?: AbortSignal;
  } = {}
): Promise<FrameListResponse> {
  const params = new URLSearchParams();
  if (options.page) params.set("page", String(options.page));
  if (options.pageSize) params.set("page_size", String(options.pageSize));
  if (options.sortBy) params.set("sort_by", options.sortBy);
  if (options.eventFilter) params.set("event_filter", options.eventFilter);
  if (options.runId) params.set("run_id", options.runId);
  const query = params.toString();
  return requestJson<FrameListResponse>(
    `/video/${encodeURIComponent(videoId)}/frames${query ? `?${query}` : ""}`,
    { method: "GET", cache: "no-store", signal: options.signal },
    15000
  );
}

export async function getFrameReviewSelections(
  videoId: string,
  signal?: AbortSignal
): Promise<FrameReviewSelection> {
  return requestJson<FrameReviewSelection>(
    `/video/${encodeURIComponent(videoId)}/frames/review`,
    { method: "GET", cache: "no-store", signal },
    10000
  );
}

export async function updateFrameReviewSelections(
  videoId: string,
  payload: {
    selected_frame_ids: string[];
    important_frame_ids: string[];
    needs_review_frame_ids: string[];
  }
): Promise<FrameReviewSelection> {
  return requestJson<FrameReviewSelection>(
    `/video/${encodeURIComponent(videoId)}/frames/review`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    10000
  );
}

// Phase 5: Board Detection, Preprocessing & OCR APIs
export async function getOcrOverview(
  signal?: AbortSignal
): Promise<OCROverviewStats> {
  return requestJson<OCROverviewStats>(
    "/video/ocr/overview",
    { method: "GET", cache: "no-store", signal },
    10000
  );
}

export async function startOcrProcessing(
  videoId: string,
  payload: {
    scope?: OCRScope;
    frame_ids?: string[];
    languages?: string;
    confidence_threshold?: number;
    force_reprocess?: boolean;
    preserve_manual_corrections?: boolean;
    confirm_overwrite_corrections?: boolean;
    project_id?: string | null;
  } = {}
): Promise<OCRStartResponse> {
  return requestJson<OCRStartResponse>(
    `/video/${encodeURIComponent(videoId)}/ocr/start`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    15000
  );
}

export async function getOcrStatus(
  videoId: string,
  signal?: AbortSignal
): Promise<OCRJobStatusResponse> {
  return requestJson<OCRJobStatusResponse>(
    `/video/${encodeURIComponent(videoId)}/ocr/status`,
    { method: "GET", cache: "no-store", signal },
    10000
  );
}

export async function cancelOcrProcessing(
  videoId: string
): Promise<OCRJobStatusResponse> {
  return requestJson<OCRJobStatusResponse>(
    `/video/${encodeURIComponent(videoId)}/ocr/cancel`,
    { method: "POST" },
    10000
  );
}

export async function retryFailedOcr(
  videoId: string,
  projectId?: string | null
): Promise<OCRStartResponse> {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return requestJson<OCRStartResponse>(
    `/video/${encodeURIComponent(videoId)}/ocr/retry-failed${qs}`,
    { method: "POST" },
    15000
  );
}

export async function reprocessOcrFrames(
  videoId: string,
  payload: {
    frame_ids: string[];
    languages?: string;
    force_reprocess?: boolean;
    preserve_manual_corrections?: boolean;
    confirm_overwrite_corrections?: boolean;
    project_id?: string | null;
  }
): Promise<OCRStartResponse> {
  return requestJson<OCRStartResponse>(
    `/video/${encodeURIComponent(videoId)}/ocr/reprocess`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    15000
  );
}

export async function reprocessLowConfidenceOcr(
  videoId: string,
  payload: {
    languages?: string;
    preserve_manual_corrections?: boolean;
    confirm_overwrite_corrections?: boolean;
    project_id?: string | null;
  } = {}
): Promise<OCRStartResponse> {
  return requestJson<OCRStartResponse>(
    `/video/${encodeURIComponent(videoId)}/ocr/reprocess-low-confidence`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    15000
  );
}

export async function listOcrResults(
  videoId: string,
  options: {
    page?: number;
    pageSize?: number;
    resultFilter?: OCRResultFilter;
    sortBy?: OCRSortOption;
    runId?: string;
    signal?: AbortSignal;
  } = {}
): Promise<OCRResultListResponse> {
  const params = new URLSearchParams();
  if (options.page) params.set("page", String(options.page));
  if (options.pageSize) params.set("page_size", String(options.pageSize));
  if (options.resultFilter) params.set("result_filter", options.resultFilter);
  if (options.sortBy) params.set("sort_by", options.sortBy);
  if (options.runId) params.set("run_id", options.runId);
  const query = params.toString();
  return requestJson<OCRResultListResponse>(
    `/video/${encodeURIComponent(videoId)}/ocr/results${query ? `?${query}` : ""}`,
    { method: "GET", cache: "no-store", signal: options.signal },
    15000
  );
}

export async function updateManualBoardRegion(
  videoId: string,
  frameId: string,
  payload: {
    norm_x: number;
    norm_y: number;
    norm_width: number;
    norm_height: number;
    reprocess_frame?: boolean;
    apply_to_video?: boolean;
  }
) {
  return requestJson<import("@/types/project").FrameOCRResult>(
    `/video/${encodeURIComponent(videoId)}/ocr/results/${encodeURIComponent(frameId)}/board-region`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    30000
  );
}

export async function saveOcrTextCorrection(
  videoId: string,
  frameId: string,
  payload: { corrected_text: string; note?: string | null }
) {
  return requestJson<import("@/types/project").FrameOCRResult>(
    `/video/${encodeURIComponent(videoId)}/ocr/results/${encodeURIComponent(frameId)}/correction`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    10000
  );
}

export async function updateOcrReviewFlag(
  videoId: string,
  frameId: string,
  payload: { review_required: boolean; note?: string | null }
) {
  return requestJson<import("@/types/project").FrameOCRResult>(
    `/video/${encodeURIComponent(videoId)}/ocr/results/${encodeURIComponent(frameId)}/review`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    10000
  );
}

// ---------- Phase 6: Board Reconstruction & PDF Generation ----------

export async function getNotesOverview(
  signal?: AbortSignal
): Promise<NotesOverviewStats> {
  return requestJson<NotesOverviewStats>(
    "/notes/overview",
    { method: "GET", cache: "no-store", signal },
    8000
  );
}

export async function startBoardReconstruction(
  videoId: string,
  payload: { project_id?: string | null; force_reconstruct?: boolean } = {}
): Promise<ReconstructionJobStatusResponse> {
  return requestJson<ReconstructionJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/reconstruct`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    15000
  );
}

export async function getReconstructionStatus(
  videoId: string,
  signal?: AbortSignal
): Promise<ReconstructionJobStatusResponse> {
  return requestJson<ReconstructionJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/reconstruction/status`,
    { method: "GET", cache: "no-store", signal },
    10000
  );
}

export async function cancelBoardReconstruction(
  videoId: string
): Promise<ReconstructionJobStatusResponse> {
  return requestJson<ReconstructionJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/reconstruction/cancel`,
    { method: "POST" },
    10000
  );
}

export async function retryBoardReconstruction(
  videoId: string
): Promise<ReconstructionJobStatusResponse> {
  return requestJson<ReconstructionJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/reconstruction/retry`,
    { method: "POST" },
    15000
  );
}

export async function getReconstructedNotes(
  videoId: string,
  reviewOnly = false,
  signal?: AbortSignal
): Promise<ReconstructedNotesResponse> {
  return requestJson<ReconstructedNotesResponse>(
    `/notes/${encodeURIComponent(videoId)}/reconstructed${reviewOnly ? "?review_only=true" : ""}`,
    { method: "GET", cache: "no-store", signal },
    15000
  );
}

export async function ensurePdfReady(
  videoId: string,
  payload: {
    output_mode: OutputMode;
    project_id?: string | null;
    include_timestamps?: boolean;
  }
): Promise<PDFJobStatusResponse> {
  const path = `/notes/${encodeURIComponent(videoId)}/pdf/ensure`;
  const init: RequestInit = {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
  try {
    return await requestJson<PDFJobStatusResponse>(path, init, 90000);
  } catch (err) {
    if (err instanceof ApiError && err.statusCode === 408) {
      // Idempotent endpoint: retry once automatically if VPS CPU was momentarily saturated
      return await requestJson<PDFJobStatusResponse>(path, init, 90000);
    }
    throw err;
  }
}

export async function generatePdfNotes(
  videoId: string,
  payload: {
    output_mode: OutputMode;
    project_id?: string | null;
    force_regenerate?: boolean;
    include_timestamps?: boolean;
  }
): Promise<PDFJobStatusResponse> {
  return requestJson<PDFJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/pdf/generate`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    60000
  );
}

export async function regeneratePdfNotes(
  videoId: string,
  payload: {
    output_mode: OutputMode;
    project_id?: string | null;
    include_timestamps?: boolean;
  }
): Promise<PDFJobStatusResponse> {
  return requestJson<PDFJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/pdf/regenerate`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, force_regenerate: true }),
    },
    60000
  );
}

export async function getPdfStatus(
  videoId: string,
  signal?: AbortSignal
): Promise<PDFJobStatusResponse> {
  return requestJson<PDFJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/pdf/status`,
    { method: "GET", cache: "no-store", signal },
    30000
  );
}

export async function getPdfHistory(
  videoId: string,
  signal?: AbortSignal
): Promise<PDFHistoryResponse> {
  return requestJson<PDFHistoryResponse>(
    `/notes/${encodeURIComponent(videoId)}/pdf/history`,
    { method: "GET", cache: "no-store", signal },
    30000
  );
}

export async function cancelPdfJob(
  videoId: string
): Promise<PDFJobStatusResponse> {
  return requestJson<PDFJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/pdf/cancel`,
    { method: "POST" },
    10000
  );
}

export async function retryPdfJob(
  videoId: string
): Promise<PDFJobStatusResponse> {
  return requestJson<PDFJobStatusResponse>(
    `/notes/${encodeURIComponent(videoId)}/pdf/retry`,
    { method: "POST" },
    15000
  );
}

export function getPdfPreviewUrl(
  videoId: string,
  pdfId?: string | null,
  mode?: OutputMode
): string {
  const params = new URLSearchParams();
  if (pdfId) params.set("pdf_id", pdfId);
  if (mode) params.set("mode", mode);
  const q = params.toString();
  return `/api/v1/notes/${encodeURIComponent(videoId)}/pdf/preview${q ? `?${q}` : ""}`;
}

export function getPdfDownloadUrl(
  videoId: string,
  pdfId?: string | null,
  mode?: OutputMode
): string {
  const params = new URLSearchParams();
  if (pdfId) params.set("pdf_id", pdfId);
  if (mode) params.set("mode", mode);
  const q = params.toString();
  return `/api/v1/notes/${encodeURIComponent(videoId)}/pdf/download${q ? `?${q}` : ""}`;
}

export async function downloadPdfAuthenticated(
  videoId: string,
  pdfId?: string | null,
  mode?: OutputMode
): Promise<void> {
  const relUrl = getPdfDownloadUrl(videoId, pdfId, mode);
  const candidates = [relUrl, resolveBackendAssetUrl(relUrl)];
  let lastErr: Error | null = null;
  for (const target of candidates) {
    try {
      const res = await fetch(
        target,
        getAuthFetchInit({ method: "GET", cache: "no-store" })
      );
      if (!res.ok) {
        let detail = `Failed to download PDF (HTTP ${res.status}).`;
        try {
          const payload = (await res.json()) as { detail?: string };
          if (payload?.detail) detail = payload.detail;
        } catch {
          // Ignore non-JSON body
        }
        throw new ApiError(detail, res.status);
      }
      const blob = await res.blob();
      if (blob.size < 128) {
        throw new ApiError("Downloaded PDF response was empty or incomplete.", 422);
      }
      const objUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = objUrl;
      a.download = `BoardVerse_Notes_${videoId.slice(0, 8)}_${mode ?? "hybrid"}.pdf`;
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(objUrl), 15000);
      return;
    } catch (err) {
      if (err instanceof ApiError && err.statusCode > 0) {
        throw err;
      }
      lastErr = err instanceof Error ? err : new Error("PDF download failed");
    }
  }
  throw lastErr ?? new ApiError("Unable to download PDF.", 0);
}

export async function openPdfPreviewTabAuthenticated(
  videoId: string,
  pdfId?: string | null,
  mode?: OutputMode
): Promise<void> {
  const relUrl = getPdfPreviewUrl(videoId, pdfId, mode);
  const candidates = [relUrl, resolveBackendAssetUrl(relUrl)];
  for (const target of candidates) {
    try {
      const res = await fetch(
        target,
        getAuthFetchInit({ method: "GET", cache: "no-store" })
      );
      if (!res.ok) {
        let detail = `Failed to open PDF preview (HTTP ${res.status}).`;
        try {
          const payload = (await res.json()) as { detail?: string };
          if (payload?.detail) detail = payload.detail;
        } catch {
          // Ignore
        }
        throw new ApiError(detail, res.status);
      }
      const blob = await res.blob();
      const objUrl = URL.createObjectURL(blob);
      window.open(objUrl, "_blank", "noopener,noreferrer");
      setTimeout(() => URL.revokeObjectURL(objUrl), 60000);
      return;
    } catch (err) {
      if (err instanceof ApiError && err.statusCode > 0) {
        throw err;
      }
    }
  }
  throw new ApiError("Unable to open PDF preview tab.", 0);
}

export async function registerAccount(payload: {
  email: string;
  password: string;
  full_name?: string;
}): Promise<AuthSessionResponse> {
  const res = await requestJson<AuthSessionResponse>(
    "/auth/register",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    10000
  );
  setAuthToken(res.access_token);
  return res;
}

export async function loginAccount(payload: {
  email: string;
  password: string;
}): Promise<AuthSessionResponse> {
  const res = await requestJson<AuthSessionResponse>(
    "/auth/login",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    10000
  );
  setAuthToken(res.access_token);
  return res;
}

export async function logoutAccount(): Promise<void> {
  try {
    await requestJson<{ status: string }>(
      "/auth/logout",
      { method: "POST" },
      5000
    );
  } finally {
    clearAuthToken();
  }
}

export async function fetchCurrentUser(
  signal?: AbortSignal
): Promise<AuthUserProfile> {
  return requestJson<AuthUserProfile>(
    "/auth/me",
    { method: "GET", cache: "no-store", signal },
    8000
  );
}

export async function claimLegacyOwnership(recoveryCode: string): Promise<{
  claimed_projects: number;
  claimed_videos: number;
  message: string;
}> {
  return requestJson(
    "/auth/claim-legacy-projects",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ recovery_code: recoveryCode }),
    },
    15000
  );
}

export async function persistUserSettings(
  settings: Record<string, unknown>
): Promise<void> {
  await requestJson(
    "/auth/settings",
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings }),
    },
    8000
  );
}

export interface PasswordRecoveryCapabilities {
  email_delivery_configured: boolean;
  otp_ttl_seconds: number;
  otp_max_attempts: number;
  reset_session_ttl_seconds: number;
  resend_cooldown_seconds: number;
  local_reset_supported: boolean;
  message: string;
}

export async function getPasswordRecoveryCapabilities(
  signal?: AbortSignal
): Promise<PasswordRecoveryCapabilities> {
  return requestJson<PasswordRecoveryCapabilities>(
    "/auth/recovery-capabilities",
    { method: "GET", cache: "no-store", signal },
    8000
  );
}

export async function requestForgotPassword(email: string): Promise<{
  status: string;
  email_delivery_configured: boolean;
  message: string;
  cooldown_seconds: number;
  otp_ttl_seconds: number;
}> {
  return requestJson(
    "/auth/forgot-password",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email }),
    },
    15000
  );
}

export async function verifyResetOtp(payload: {
  email: string;
  otp: string;
}): Promise<{
  status: string;
  reset_session_token: string;
  expires_in_seconds: number;
  message: string;
}> {
  return requestJson(
    "/auth/verify-reset-otp",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    12000
  );
}

export async function submitResetPassword(payload: {
  reset_session_token: string;
  new_password: string;
  confirm_password: string;
}): Promise<{ status: string; message: string }> {
  return requestJson(
    "/auth/reset-password",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    12000
  );
}

export async function getNotesEditorWorkspace(
  videoId: string,
  signal?: AbortSignal
): Promise<NotesEditorWorkspaceResponse> {
  return requestJson<NotesEditorWorkspaceResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor`,
    { method: "GET", cache: "no-store", signal },
    15000
  );
}

export async function updateNotesTitle(
  videoId: string,
  payload: { project_title: string; subject?: string | null }
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/title`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    12000
  );
}

export async function createNotesBlock(
  videoId: string,
  payload: {
    block_type: NoteBlockType;
    text_content: string;
    insert_after_block_id?: string | null;
    source_frame_id?: string | null;
    correction_note?: string | null;
    verification_status?: ReviewVerificationStatus;
  }
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/blocks`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    12000
  );
}

export async function updateNotesBlock(
  videoId: string,
  blockId: string,
  payload: {
    block_type?: NoteBlockType;
    text_content?: string | null;
    correction_note?: string | null;
    verification_status?: ReviewVerificationStatus;
    expected_version?: number | null;
    mcq_options?: Array<{ label: string; text: string }>;
    visible_marked_answer?: string | null;
  }
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/blocks/${encodeURIComponent(blockId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    12000
  );
}

export async function restoreNotesBlock(
  videoId: string,
  blockId: string
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/blocks/${encodeURIComponent(blockId)}/restore`,
    { method: "POST" },
    12000
  );
}

export async function deleteNotesBlock(
  videoId: string,
  blockId: string
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/blocks/${encodeURIComponent(blockId)}`,
    { method: "DELETE" },
    12000
  );
}

export async function reorderNotesBlocks(
  videoId: string,
  blockIds: string[]
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/blocks/reorder`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ block_ids: blockIds }),
    },
    12000
  );
}

export async function bulkVerifyNotesBlocks(
  videoId: string,
  payload: {
    block_ids?: string[] | null;
    include_pending_only?: boolean;
    allow_low_confidence?: boolean;
  }
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/blocks/bulk-verify`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    12000
  );
}

export async function getFrameEvidence(
  videoId: string,
  frameId: string,
  signal?: AbortSignal
): Promise<FrameEvidenceResponse> {
  return requestJson<FrameEvidenceResponse>(
    `/notes/${encodeURIComponent(videoId)}/frames/${encodeURIComponent(frameId)}/evidence`,
    { method: "GET", cache: "no-store", signal },
    12000
  );
}

export async function associateCoverageFrame(
  videoId: string,
  payload: {
    frame_id: string;
    target_block_id?: string | null;
    create_new_block?: boolean;
    block_type?: NoteBlockType;
    text_content?: string | null;
  }
): Promise<NotesEditorMutationResponse> {
  return requestJson<NotesEditorMutationResponse>(
    `/notes/${encodeURIComponent(videoId)}/editor/coverage/associate`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    12000
  );
}
