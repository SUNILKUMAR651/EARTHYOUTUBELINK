"use client";

import { useId, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  FileVideo,
  Info,
  Trash2,
  UploadCloud,
} from "lucide-react";
import { ACCEPTED_VIDEO_EXTENSIONS } from "@/lib/constants";
import {
  formatDuration,
  formatFileSize,
  getFileExtension,
  validateVideoFile,
} from "@/lib/validation";
import type { SelectedVideoFile } from "@/types/project";

interface VideoUploadProps {
  selectedFile: SelectedVideoFile | null;
  onSelectFile: (fileInfo: SelectedVideoFile, rawFile: File) => void;
  onClearFile: () => void;
  compact?: boolean;
}

export function VideoUpload({
  selectedFile,
  onSelectFile,
  onClearFile,
  compact = false,
}: VideoUploadProps) {
  const inputId = useId();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const readLocalVideoMetadata = (file: File): Promise<Partial<SelectedVideoFile>> => {
    return new Promise((resolve) => {
      const objectUrl = URL.createObjectURL(file);
      const video = document.createElement("video");
      video.preload = "metadata";

      const cleanup = () => {
        URL.revokeObjectURL(objectUrl);
      };

      video.onloadedmetadata = () => {
        const duration = Number.isFinite(video.duration) ? video.duration : undefined;
        const width = video.videoWidth || undefined;
        const height = video.videoHeight || undefined;
        cleanup();
        resolve({ durationSeconds: duration, width, height });
      };

      video.onerror = () => {
        cleanup();
        resolve({});
      };

      video.src = objectUrl;
    });
  };

  const processFile = async (file: File | undefined) => {
    if (!file) return;
    const validation = validateVideoFile(file);
    if (!validation.valid) {
      setErrorMessage(validation.error ?? "Invalid video file selected.");
      return;
    }

    setErrorMessage(null);
    const meta = await readLocalVideoMetadata(file);

    onSelectFile(
      {
        name: file.name,
        sizeBytes: file.size,
        mimeType: file.type || "video/unknown",
        extension: getFileExtension(file.name),
        lastModified: file.lastModified,
        durationSeconds: meta.durationSeconds,
        width: meta.width,
        height: meta.height,
      },
      file
    );
  };

  const handleInputChange = async (
    event: React.ChangeEvent<HTMLInputElement>
  ) => {
    const file = event.target.files?.[0];
    await processFile(file);
    event.target.value = "";
  };

  const handleDragOver = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    if (!isDragging) setIsDragging(true);
  };

  const handleDragLeave = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
  };

  const handleDrop = async (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
    const file = event.dataTransfer.files?.[0];
    await processFile(file);
  };

  const handleRemove = () => {
    setErrorMessage(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    onClearFile();
  };

  return (
    <div className="space-y-3">
      <div
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`relative rounded-2xl border-2 border-dashed transition-all ${
          compact ? "p-5" : "p-7 sm:p-8"
        } ${
          isDragging
            ? "border-violet-400 bg-violet-500/15 shadow-lg shadow-violet-950/30"
            : selectedFile
            ? "border-emerald-500/40 bg-emerald-500/5"
            : "border-slate-700/80 bg-[#080d1b] hover:border-violet-500/50 hover:bg-slate-900/50"
        }`}
      >
        <input
          id={inputId}
          ref={fileInputRef}
          type="file"
          accept={ACCEPTED_VIDEO_EXTENSIONS.join(",")}
          onChange={handleInputChange}
          className="sr-only"
          aria-describedby={`${inputId}-help`}
        />

        <div className="flex flex-col items-center text-center">
          <div
            className={`flex h-12 w-12 items-center justify-center rounded-2xl border ${
              isDragging
                ? "border-violet-400/50 bg-violet-500/20 text-violet-200"
                : "border-slate-700/80 bg-slate-900 text-violet-400"
            }`}
          >
            <UploadCloud className="h-6 w-6" />
          </div>

          <h3 className="mt-3 text-sm font-semibold text-white sm:text-base">
            {isDragging
              ? "Drop your lecture video here"
              : "Drag and drop your lecture video"}
          </h3>
          <p
            id={`${inputId}-help`}
            className="mt-1 max-w-md text-xs text-slate-400"
          >
            Supports {ACCEPTED_VIDEO_EXTENSIONS.join(", ")} (up to 500 MB per
            backend upload config). Files are uploaded to FastAPI when you
            submit the project form.
          </p>

          <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
            <label
              htmlFor={inputId}
              className="cursor-pointer rounded-xl bg-gradient-to-r from-violet-600 to-blue-600 px-4 py-2 text-xs sm:text-sm font-medium text-white shadow-sm hover:from-violet-500 hover:to-blue-500 transition-all"
            >
              {selectedFile ? "Choose a Different File" : "Browse Video File"}
            </label>

            {selectedFile && (
              <button
                type="button"
                onClick={handleRemove}
                className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2 text-xs sm:text-sm font-medium text-rose-200 hover:bg-rose-500/20 transition-colors"
              >
                <Trash2 className="h-4 w-4" />
                <span>Remove File</span>
              </button>
            )}
          </div>
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs sm:text-sm text-rose-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>{errorMessage}</span>
        </div>
      )}

      {selectedFile && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-start gap-3 min-w-0">
              <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-emerald-500/15 border border-emerald-500/30 text-emerald-400">
                <FileVideo className="h-5 w-5" />
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <p className="truncate text-sm font-medium text-white">
                    {selectedFile.name}
                  </p>
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-400">
                  <span>Size: {formatFileSize(selectedFile.sizeBytes)}</span>
                  <span>Format: {selectedFile.extension.toUpperCase()}</span>
                  {selectedFile.durationSeconds !== undefined && (
                    <span>
                      Duration: {formatDuration(selectedFile.durationSeconds)}
                    </span>
                  )}
                  {selectedFile.width && selectedFile.height && (
                    <span>
                      Resolution: {selectedFile.width}×{selectedFile.height}
                    </span>
                  )}
                </div>
              </div>
            </div>

            <button
              type="button"
              onClick={handleRemove}
              aria-label={`Remove selected file ${selectedFile.name}`}
              className="self-start sm:self-center inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-300 hover:border-rose-500/40 hover:text-rose-200 transition-colors"
            >
              <Trash2 className="h-3.5 w-3.5" />
              <span>Remove</span>
            </button>
          </div>

          <div className="mt-3 flex items-center gap-2 rounded-lg bg-blue-500/10 border border-blue-500/20 px-3 py-2 text-xs text-blue-200">
            <Info className="h-3.5 w-3.5 shrink-0 text-blue-400" />
            <span>
              File validated locally. Submit the project form below to upload
              this video to the FastAPI backend.
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
