from pydantic import BaseModel, Field

from app.schemas.video_schema import (
    OutputModeEnum,
    ProcessingQualityEnum,
    VideoMetadataResponse,
)
from app.schemas.youtube_schema import YouTubeMetadataResponse


class SelectedFileSchema(BaseModel):
    name: str
    sizeBytes: int
    mimeType: str
    extension: str
    lastModified: int
    durationSeconds: float | None = None
    width: int | None = None
    height: int | None = None


class ProjectDraftSchema(BaseModel):
    id: str
    ownerUserId: str | None = None
    title: str
    subject: str = ""
    sourceType: str = Field(..., description="file | youtube")
    fileInfo: SelectedFileSchema | None = None
    youtubeUrl: str = ""
    youtubeVideoId: str | None = None
    outputMode: OutputModeEnum = OutputModeEnum.HYBRID
    quality: ProcessingQualityEnum = ProcessingQualityEnum.BALANCED
    preserveIntermediateSteps: bool = True
    flagLowConfidence: bool = True
    createdAt: str
    status: str = "configured-phase-1"
    backendVideoId: str | None = None
    backendStoredFilename: str | None = None
    backendStatus: str | None = None
    backendPhase: str | None = None
    backendProgressPercent: int | None = None
    backendUploadedAt: str | None = None
    backendMessage: str | None = None
    backendMetadata: VideoMetadataResponse | None = None
    youtubeMetadata: YouTubeMetadataResponse | None = None
    youtubeIngestionStatus: str | None = None
    backendNotesStatus: str | None = None
    backendNotesNotice: str | None = None
    backendNotesPdfReady: bool | None = None
    frameExtractionStatus: str | None = None
    frameExtractionRunId: str | None = None
    frameExtractionMode: str | None = None
    frameCount: int | None = None
    frameExtractionUpdatedAt: str | None = None
    ocrStatus: str | None = None
    ocrRunId: str | None = None
    ocrProcessedCount: int | None = None
    ocrSuccessCount: int | None = None
    ocrFailedCount: int | None = None
    ocrReviewCount: int | None = None
    notesStatus: str | None = None
    reconstructedBlockCount: int | None = None
    latestPdfJobId: str | None = None
    latestPdfMode: str | None = None
    pdfOutdated: bool | None = None
