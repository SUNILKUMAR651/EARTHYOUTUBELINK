import type {
  NavSectionId,
  OutputMode,
  ProcessingQuality,
  WorkspaceSettings,
} from "@/types/project";

export interface NavItemConfig {
  id: NavSectionId;
  label: string;
  description: string;
}

export const NAV_ITEMS: NavItemConfig[] = [
  {
    id: "dashboard",
    label: "Dashboard",
    description: "Workspace overview and quick actions",
  },
  {
    id: "new-project",
    label: "New Project",
    description: "Configure a lecture-to-notes project",
  },
  {
    id: "my-projects",
    label: "My Projects",
    description: "Saved Phase 1 project configurations",
  },
  {
    id: "video-upload",
    label: "Video Upload",
    description: "Select or drag-and-drop a lecture video",
  },
  {
    id: "youtube-url",
    label: "YouTube URL",
    description: "Validate an educational YouTube lecture link",
  },
  {
    id: "how-it-works",
    label: "How It Works",
    description: "Chronological board reconstruction pipeline",
  },
  {
    id: "settings",
    label: "Settings",
    description: "Workspace profile and processing defaults",
  },
];

export const ACCEPTED_VIDEO_EXTENSIONS = [
  ".mp4",
  ".mov",
  ".webm",
  ".mkv",
  ".avi",
] as const;

export const ACCEPTED_VIDEO_MIME_TYPES = [
  "video/mp4",
  "video/quicktime",
  "video/webm",
  "video/x-matroska",
  "video/x-msvideo",
  "video/avi",
] as const;

export const MAX_RECOMMENDED_FILE_SIZE_BYTES = 2 * 1024 * 1024 * 1024; // 2 GB

export interface OutputModeOption {
  id: OutputMode;
  title: string;
  badge: string;
  summary: string;
  bestFor: string;
}

export const OUTPUT_MODE_OPTIONS: OutputModeOption[] = [
  {
    id: "board-exact",
    title: "Exact Q&A Text PDF",
    badge: "Recommended · Text Only",
    summary:
      "Exact Hindi & English questions, 2-column options, and step-by-step teacher board solutions in clean text format — no pictures.",
    bestFor: "Maths, science & printable study books (uses Vision AI when configured)",
  },
  {
    id: "original-snapshot",
    title: "Board Slides & Solutions",
    badge: "Visual Slide Book",
    summary:
      "Clean, large full-width lecture slides (2 per A4 page) showing every question with the teacher's handwritten solution — zero OCR clutter.",
    bestFor: "Fast visual revision PDFs straight from the board",
  },
  {
    id: "hybrid",
    title: "Hybrid Study Notes",
    badge: "Text + Board Proof",
    summary:
      "Pairs exact Hindi/English questions and text solutions with a board snapshot beneath each question for visual verification.",
    bestFor: "Complete revision with both clean text and source proof",
  },
];

export interface ProcessingQualityOption {
  id: ProcessingQuality;
  title: string;
  detail: string;
  samplingHint: string;
}

export const PROCESSING_QUALITY_OPTIONS: ProcessingQualityOption[] = [
  {
    id: "fast-preview",
    title: "Fast Preview",
    detail: "Coarser frame sampling for quick lecture outlines.",
    samplingHint: "Lower detail · Faster future queue",
  },
  {
    id: "balanced",
    title: "Balanced",
    detail: "Standard whiteboard change detection for typical lectures.",
    samplingHint: "Recommended · Standard accuracy",
  },
  {
    id: "high-precision",
    title: "High Precision",
    detail: "Dense frame capture for rapid writing, small equations, and subtle erasures.",
    samplingHint: "Maximum clarity · Dense step tracking",
  },
];

export const DEFAULT_WORKSPACE_SETTINGS: WorkspaceSettings = {
  workspaceName: "Personal Study Studio",
  userName: "Learner",
  userRole: "ML & Engineering Learner",
  defaultOutputMode: "board-exact",
  defaultQuality: "balanced",
  confidenceThreshold: 80,
  preserveIntermediateSteps: true,
  flagLowConfidence: true,
};
