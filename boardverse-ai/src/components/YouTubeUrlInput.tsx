"use client";

import { useId, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Info,
  Link2,
  Loader2,
  Tv,
  X,
} from "lucide-react";
import { ApiError, fetchYouTubeMetadata } from "@/lib/api";
import { formatDuration, validateYouTubeUrl } from "@/lib/validation";
import type { YouTubeMetadataSummary } from "@/types/project";

interface YouTubeUrlInputProps {
  url: string;
  videoId: string | null;
  metadata?: YouTubeMetadataSummary | null;
  onChangeUrl: (url: string, videoId: string | null) => void;
  onMetadataChange?: (metadata: YouTubeMetadataSummary | null) => void;
}

const SAMPLE_YOUTUBE_URLS = [
  {
    label: "3Blue1Brown Vectors",
    url: "https://www.youtube.com/watch?v=fNk_zzaMoSs",
  },
  {
    label: "Short youtu.be link",
    url: "https://youtu.be/WUvTyaaNkzM",
  },
];

export function YouTubeUrlInput({
  url,
  videoId,
  metadata = null,
  onChangeUrl,
  onMetadataChange,
}: YouTubeUrlInputProps) {
  const inputId = useId();
  const [touched, setTouched] = useState(false);
  const [isFetching, setIsFetching] = useState(false);
  const [fetchError, setFetchError] = useState<string | null>(null);

  const trimmed = url.trim();
  const validation = trimmed ? validateYouTubeUrl(trimmed) : { valid: true };
  const showError = touched && trimmed.length > 0 && !validation.valid;

  const handleInputChange = (value: string) => {
    setFetchError(null);
    const result = validateYouTubeUrl(value);
    onChangeUrl(value, result.valid ? result.videoId ?? null : null);
    if (onMetadataChange) {
      onMetadataChange(null);
    }
  };

  const handleFetchMetadata = async (targetUrl?: string) => {
    const candidate = (targetUrl ?? url).trim();
    setTouched(true);
    setFetchError(null);

    const check = validateYouTubeUrl(candidate);
    if (!check.valid || !check.videoId) {
      return;
    }

    setIsFetching(true);
    try {
      const meta = await fetchYouTubeMetadata(candidate);
      if (onMetadataChange) {
        onMetadataChange(meta);
      }
    } catch (error) {
      if (onMetadataChange && (!metadata || metadata.video_id !== check.videoId)) {
        onMetadataChange(null);
      }
      setFetchError(
        error instanceof ApiError
          ? `Metadata lookup failed (HTTP ${error.statusCode}): ${error.message}`
          : "Unable to fetch YouTube metadata from backend."
      );
    } finally {
      setIsFetching(false);
    }
  };

  const handleClear = () => {
    setTouched(false);
    setFetchError(null);
    onChangeUrl("", null);
    if (onMetadataChange) {
      onMetadataChange(null);
    }
  };

  return (
    <div className="space-y-3">
      <div className="rounded-2xl border border-slate-800/90 bg-[#080d1b] p-5">
        <label
          htmlFor={inputId}
          className="block text-sm font-medium text-slate-200"
        >
          YouTube Lecture URL
        </label>
        <p className="mt-1 text-xs text-slate-400">
          Paste a link to an educational YouTube video (`watch?v=`, `youtu.be/`,
          `/shorts/`, or `/live/`).
        </p>

        <div className="mt-3 flex flex-col gap-2.5 sm:flex-row">
          <div className="relative flex-1">
            <Link2 className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <input
              id={inputId}
              type="url"
              value={url}
              onChange={(e) => handleInputChange(e.target.value)}
              onBlur={() => setTouched(true)}
              placeholder="https://www.youtube.com/watch?v=..."
              aria-invalid={showError}
              aria-describedby={`${inputId}-feedback`}
              className={`w-full rounded-xl border bg-slate-950/90 py-2.5 pl-10 pr-10 text-sm text-white placeholder:text-slate-500 transition-colors focus:outline-none ${
                showError
                  ? "border-rose-500/60 focus:border-rose-400"
                  : videoId
                  ? "border-emerald-500/50 focus:border-emerald-400"
                  : "border-slate-700/80 focus:border-violet-500"
              }`}
            />
            {url && (
              <button
                type="button"
                onClick={handleClear}
                aria-label="Clear YouTube URL"
                className="absolute right-2.5 top-1/2 -translate-y-1/2 rounded-lg p-1 text-slate-400 hover:bg-slate-800 hover:text-white transition-colors"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={() => void handleFetchMetadata()}
            disabled={isFetching}
            className="inline-flex items-center justify-center gap-2 rounded-xl border border-violet-500/40 bg-violet-600/20 px-4 py-2.5 text-xs sm:text-sm font-medium text-violet-100 hover:bg-violet-600/30 disabled:opacity-50 transition-colors"
          >
            {isFetching ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                <span>Fetching Info...</span>
              </>
            ) : (
              <span>Validate & Fetch Info</span>
            )}
          </button>
        </div>

        {/* Sample quick-fill pills for testing */}
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <span className="text-[11px] font-medium text-slate-500">
            Test formats:
          </span>
          {SAMPLE_YOUTUBE_URLS.map((sample) => (
            <button
              key={sample.url}
              type="button"
              onClick={() => {
                handleInputChange(sample.url);
                void handleFetchMetadata(sample.url);
              }}
              className="rounded-lg border border-slate-800 bg-slate-900/80 px-2.5 py-1 text-[11px] text-slate-300 hover:border-violet-500/40 hover:text-white transition-colors"
            >
              {sample.label}
            </button>
          ))}
        </div>
      </div>

      <div id={`${inputId}-feedback`} className="space-y-2.5">
        {showError && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs sm:text-sm text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
            <span>{validation.error}</span>
          </div>
        )}

        {touched && !trimmed && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-xs sm:text-sm text-amber-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
            <span>Enter a YouTube URL to validate it.</span>
          </div>
        )}

        {fetchError && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs sm:text-sm text-rose-200"
          >
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
            <span>{fetchError}</span>
          </div>
        )}

        {videoId && metadata && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-4 space-y-3">
            <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={metadata.thumbnail_url}
                alt={`Thumbnail for ${metadata.title}`}
                className="h-24 w-40 shrink-0 rounded-xl border border-slate-700/80 object-cover bg-slate-900"
              />
              <div className="min-w-0 flex-1 space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-medium text-emerald-200">
                    <CheckCircle2 className="h-3 w-3" />
                    <span>{metadata.availability_status}</span>
                  </span>
                  <span className="rounded-full border border-blue-500/30 bg-blue-500/10 px-2.5 py-0.5 text-[11px] font-medium text-blue-200">
                    Source: {metadata.metadata_source}
                  </span>
                </div>

                <h4 className="text-sm sm:text-base font-semibold text-white">
                  {metadata.title}
                </h4>

                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-300">
                  <span className="inline-flex items-center gap-1.5">
                    <Tv className="h-3.5 w-3.5 text-violet-400" />
                    <span>{metadata.channel_name}</span>
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <Clock className="h-3.5 w-3.5 text-blue-400" />
                    <span>
                      {metadata.duration_seconds !== null
                        ? `${formatDuration(metadata.duration_seconds)} (${
                            metadata.duration_seconds
                          }s)`
                        : "Duration unavailable (API key not configured)"}
                    </span>
                  </span>
                  <span>
                    Video ID:{" "}
                    <code className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-emerald-300">
                      {metadata.video_id}
                    </code>
                  </span>
                </div>
              </div>
            </div>

            <div className="flex items-start gap-2 rounded-lg border border-blue-500/20 bg-blue-500/10 px-3 py-2 text-xs text-blue-200">
              <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-blue-400" />
              <span>
                {metadata.message}
                {metadata.duration_note ? ` ${metadata.duration_note}` : ""}
              </span>
            </div>
          </div>
        )}

        {videoId && !metadata && (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/5 p-4">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex items-center gap-3 min-w-0">
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400">
                  <CheckCircle2 className="h-5 w-5" />
                </div>
                <div className="min-w-0">
                  <p className="text-sm font-medium text-white">
                    Valid YouTube Lecture Link Detected
                  </p>
                  <p className="mt-0.5 text-xs text-slate-400">
                    Parsed Video ID:{" "}
                    <code className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-emerald-300">
                      {videoId}
                    </code>
                  </p>
                </div>
              </div>

              <a
                href={`https://www.youtube.com/watch?v=${videoId}`}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 self-start sm:self-center rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-blue-500/40 hover:text-white transition-colors"
              >
                <span>Open on YouTube</span>
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
