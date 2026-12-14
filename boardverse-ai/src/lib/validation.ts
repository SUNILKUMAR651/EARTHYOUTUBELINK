import {
  ACCEPTED_VIDEO_EXTENSIONS,
  ACCEPTED_VIDEO_MIME_TYPES,
  MAX_RECOMMENDED_FILE_SIZE_BYTES,
} from "@/lib/constants";
import type { ValidationResult } from "@/types/project";

export function getFileExtension(fileName: string): string {
  const dotIndex = fileName.lastIndexOf(".");
  if (dotIndex === -1) return "";
  return fileName.slice(dotIndex).toLowerCase();
}

export function validateVideoFile(file: File): ValidationResult {
  const extension = getFileExtension(file.name);
  const hasValidExtension = ACCEPTED_VIDEO_EXTENSIONS.includes(
    extension as (typeof ACCEPTED_VIDEO_EXTENSIONS)[number]
  );
  const hasValidMime =
    file.type === "" ||
    ACCEPTED_VIDEO_MIME_TYPES.includes(
      file.type as (typeof ACCEPTED_VIDEO_MIME_TYPES)[number]
    ) ||
    file.type.startsWith("video/");

  if (!hasValidExtension) {
    return {
      valid: false,
      error: `Unsupported file type (${extension || "unknown"}). Please select a video file: ${ACCEPTED_VIDEO_EXTENSIONS.join(", ")}.`,
    };
  }

  if (!hasValidMime) {
    return {
      valid: false,
      error: `Invalid MIME type "${file.type}". Please choose a valid lecture video file.`,
    };
  }

  if (file.size === 0) {
    return {
      valid: false,
      error: "The selected file is empty (0 bytes). Please choose a valid video.",
    };
  }

  if (file.size > MAX_RECOMMENDED_FILE_SIZE_BYTES) {
    return {
      valid: false,
      error:
        "This file exceeds the 2 GB recommended browser limit for upcoming Phase 2 uploads.",
    };
  }

  return { valid: true };
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(value >= 10 ? 1 : 2)} ${units[unitIndex]}`;
}

export function formatDuration(seconds?: number): string {
  if (!seconds || !Number.isFinite(seconds) || seconds <= 0) return "Unknown";
  const hrs = Math.floor(seconds / 3600);
  const mins = Math.floor((seconds % 3600) / 60);
  const secs = Math.floor(seconds % 60);
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

const YOUTUBE_ID_REGEX = /^[a-zA-Z0-9_-]{11}$/;

export function extractYouTubeVideoId(rawUrl: string): string | null {
  const trimmed = rawUrl.trim();
  if (!trimmed) return null;

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }

  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return null;
  }

  const host = parsed.hostname.toLowerCase().replace(/^www\./, "");

  if (host === "youtu.be") {
    const id = parsed.pathname.split("/").filter(Boolean)[0] ?? "";
    return YOUTUBE_ID_REGEX.test(id) ? id : null;
  }

  if (
    host === "youtube.com" ||
    host === "m.youtube.com" ||
    host === "music.youtube.com"
  ) {
    const vParam = parsed.searchParams.get("v");
    if (vParam && YOUTUBE_ID_REGEX.test(vParam)) {
      return vParam;
    }

    const parts = parsed.pathname.split("/").filter(Boolean);
    if (
      parts.length >= 2 &&
      (parts[0] === "embed" || parts[0] === "shorts" || parts[0] === "live")
    ) {
      return YOUTUBE_ID_REGEX.test(parts[1]) ? parts[1] : null;
    }
  }

  return null;
}

export function validateYouTubeUrl(rawUrl: string): ValidationResult & {
  videoId?: string;
} {
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    return {
      valid: false,
      error: "Please enter a YouTube lecture URL.",
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return {
      valid: false,
      error:
        "Invalid URL format. Include https:// (e.g., https://www.youtube.com/watch?v=dQw4w9WgXcQ).",
    };
  }

  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return {
      valid: false,
      error: "URL must start with https:// or http://.",
    };
  }

  const videoId = extractYouTubeVideoId(trimmed);
  if (!videoId) {
    return {
      valid: false,
      error:
        "Please enter a valid YouTube video URL (youtube.com/watch?v=..., youtu.be/..., /shorts/..., or /live/...).",
    };
  }

  return { valid: true, videoId };
}

export function validateProjectTitle(title: string): ValidationResult {
  const trimmed = title.trim();
  if (!trimmed) {
    return {
      valid: false,
      error: "Project title is required.",
    };
  }
  if (trimmed.length < 3) {
    return {
      valid: false,
      error: "Project title must be at least 3 characters long.",
    };
  }
  if (trimmed.length > 80) {
    return {
      valid: false,
      error: "Project title must be 80 characters or fewer.",
    };
  }
  return { valid: true };
}
