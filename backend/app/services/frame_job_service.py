import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException, status

from app.config import Settings
from app.schemas.frame_schema import (
    ExtractionJobStatusEnum,
    ExtractionJobStatusResponse,
    ExtractionStartResponse,
    FrameExtractionRequest,
    normalize_extraction_mode,
)
from app.schemas.video_schema import VideoMetadataResponse, VideoProcessingStatusEnum
from app.services.frame_extraction_service import (
    ExtractionCancelledError,
    FrameExtractionService,
)
from app.services.frame_sampling_service import FrameSamplingService
from app.services.frame_storage_service import FrameStorageService
from app.services.project_service import ProjectService
from app.services.video_service import VideoService
from app.utils.file_utils import validate_video_id

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = {
    ExtractionJobStatusEnum.QUEUED,
    ExtractionJobStatusEnum.VALIDATING_VIDEO,
    ExtractionJobStatusEnum.EXTRACTING_FRAMES,
    ExtractionJobStatusEnum.ANALYZING_VISUAL_CHANGES,
    ExtractionJobStatusEnum.FILTERING_DUPLICATES,
    ExtractionJobStatusEnum.EVALUATING_QUALITY,
    ExtractionJobStatusEnum.SAVING_FRAMES,
    ExtractionJobStatusEnum.GENERATING_MANIFEST,
}


@dataclass
class _ActiveJobEntry:
    video_id: str
    run_id: str
    cancel_event: threading.Event
    request: FrameExtractionRequest


class FrameJobService:
    """Bounded background coordinator for Phase 4 frame extraction jobs."""

    _lock = threading.Lock()
    _executor: ThreadPoolExecutor | None = None
    _active_jobs: dict[str, _ActiveJobEntry] = {}
    _last_requests: dict[str, FrameExtractionRequest] = {}

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.storage_service = FrameStorageService(settings)
        self.video_service = VideoService(settings)
        self.extraction_service = FrameExtractionService(settings)

    @classmethod
    def _get_executor(cls, max_workers: int) -> ThreadPoolExecutor:
        with cls._lock:
            if cls._executor is None:
                cls._executor = ThreadPoolExecutor(
                    max_workers=max(1, max_workers),
                    thread_name_prefix="bv-frame-extract",
                )
            return cls._executor

    @classmethod
    def get_active_video_ids(cls) -> set[str]:
        with cls._lock:
            return set(cls._active_jobs.keys())

    def _resolve_linked_project_id(self, video_id: str, explicit_project_id: str | None) -> str | None:
        if explicit_project_id:
            return explicit_project_id
        try:
            projects = ProjectService(self.settings).list_projects()
            match = next((p for p in projects if p.backendVideoId == video_id), None)
            return match.id if match else None
        except Exception:
            return None

    def _sync_project_extraction_state(
        self,
        video_id: str,
        project_id: str | None,
        extraction_status: str,
        run_id: str | None,
        mode: str | None,
        frame_count: int | None,
    ) -> None:
        try:
            project_service = ProjectService(self.settings)
            projects = project_service.list_projects()
            updated_at = datetime.now(timezone.utc).isoformat()
            for proj in projects:
                if proj.backendVideoId == video_id or (project_id and proj.id == project_id):
                    proj.frameExtractionStatus = extraction_status
                    proj.frameExtractionRunId = run_id
                    proj.frameExtractionMode = mode
                    proj.frameCount = frame_count
                    proj.frameExtractionUpdatedAt = updated_at
                    project_service.upsert_project(proj)
        except Exception as exc:
            logger.warning("Failed to update project extraction metadata for %s: %s", video_id, exc)

    def start_extraction(
        self, video_id: str, request: FrameExtractionRequest
    ) -> ExtractionStartResponse:
        safe_vid = validate_video_id(video_id)
        metadata = self.video_service.get_metadata(safe_vid)
        if metadata.processing_status != VideoProcessingStatusEnum.PREPARATION_COMPLETED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Video '{safe_vid}' has not completed Phase 3 preparation "
                    f"(current status: {metadata.processing_status.value})."
                ),
            )

        # Verify source video file exists and disk space is sufficient before queuing
        self.extraction_service.resolve_source_video(safe_vid, metadata)
        self.storage_service.check_disk_space()

        project_id = self._resolve_linked_project_id(safe_vid, request.project_id)
        mode = normalize_extraction_mode(request.mode)
        strategy = FrameSamplingService(self.settings).build_strategy(
            mode=mode,
            source_fps=metadata.frame_rate,
            duration_seconds=metadata.duration_seconds,
            custom_sample_fps=request.custom_sample_fps,
        )

        with self._lock:
            existing = self._active_jobs.get(safe_vid)
            if existing is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Frame extraction is already in progress for video '{safe_vid}' "
                        f"(run_id={existing.run_id})."
                    ),
                )

            run_id = str(uuid4())
            cancel_event = threading.Event()
            self._active_jobs[safe_vid] = _ActiveJobEntry(
                video_id=safe_vid,
                run_id=run_id,
                cancel_event=cancel_event,
                request=request,
            )
            self._last_requests[safe_vid] = request

        now = datetime.now(timezone.utc)
        queued_status = ExtractionJobStatusResponse(
            video_id=safe_vid,
            project_id=project_id,
            extraction_run_id=run_id,
            status=ExtractionJobStatusEnum.QUEUED,
            phase="Phase 4 (Queued for Extraction)",
            progress_percent=1,
            analyzed_frame_count=0,
            selected_frame_count=0,
            redundant_frame_count=0,
            elapsed_seconds=0.0,
            current_activity="Queued for incremental adaptive frame extraction...",
            extraction_mode=mode,
            configured_sample_fps=strategy.base_sample_fps,
            started_at=now,
            updated_at=now,
            completed_at=None,
            error_detail=None,
            can_cancel=True,
            can_retry=False,
            summary=None,
        )
        self.storage_service.save_status(queued_status)
        self._sync_project_extraction_state(
            video_id=safe_vid,
            project_id=project_id,
            extraction_status=ExtractionJobStatusEnum.QUEUED.value,
            run_id=run_id,
            mode=mode.value,
            frame_count=None,
        )

        executor = self._get_executor(self.settings.frame_max_concurrent_jobs)
        executor.submit(
            self._worker_task,
            safe_vid,
            run_id,
            metadata,
            request,
            project_id,
            cancel_event,
        )

        return ExtractionStartResponse(
            video_id=safe_vid,
            extraction_run_id=run_id,
            status=ExtractionJobStatusEnum.QUEUED,
            message="Frame extraction job queued.",
            job=queued_status,
        )

    def _worker_task(
        self,
        video_id: str,
        run_id: str,
        metadata: VideoMetadataResponse,
        request: FrameExtractionRequest,
        project_id: str | None,
        cancel_event: threading.Event,
    ) -> None:
        mode = normalize_extraction_mode(request.mode)
        try:
            summary, _ = self.extraction_service.run_extraction(
                video_id=video_id,
                metadata=metadata,
                request=request,
                run_id=run_id,
                project_id=project_id,
                cancel_event=cancel_event,
            )

            # Initialize default review selections for newly completed run if none exist for this run yet
            existing_review = self.storage_service.load_review_selections(video_id)
            if (
                not self.storage_service.review_path(video_id).exists()
                or existing_review.extraction_run_id != run_id
            ):
                _, frames = self.storage_service.load_manifest(video_id, run_id=run_id)
                self.storage_service.save_review_selections(
                    video_id=video_id,
                    selected_frame_ids=[f.frame_id for f in frames],
                    important_frame_ids=[],
                    needs_review_frame_ids=[f.frame_id for f in frames if f.is_low_quality],
                )

            self._sync_project_extraction_state(
                video_id=video_id,
                project_id=project_id,
                extraction_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED.value,
                run_id=run_id,
                mode=mode.value,
                frame_count=summary.selected_frame_count,
            )
        except ExtractionCancelledError:
            self._sync_project_extraction_state(
                video_id=video_id,
                project_id=project_id,
                extraction_status=ExtractionJobStatusEnum.CANCELLED.value,
                run_id=run_id,
                mode=mode.value,
                frame_count=None,
            )
        except Exception:
            self._sync_project_extraction_state(
                video_id=video_id,
                project_id=project_id,
                extraction_status=ExtractionJobStatusEnum.FAILED.value,
                run_id=run_id,
                mode=mode.value,
                frame_count=None,
            )
        finally:
            with self._lock:
                entry = self._active_jobs.get(video_id)
                if entry is not None and entry.run_id == run_id:
                    self._active_jobs.pop(video_id, None)

    def get_status(self, video_id: str) -> ExtractionJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        self.video_service.get_metadata(safe_vid)
        status_obj = self.storage_service.load_status(safe_vid)

        if status_obj is None:
            return ExtractionJobStatusResponse(
                video_id=safe_vid,
                status=ExtractionJobStatusEnum.NOT_STARTED,
                phase="Phase 4 (Frames Not Extracted)",
                progress_percent=0,
                current_activity="Frames have not been extracted yet.",
                can_cancel=False,
                can_retry=False,
            )

        with self._lock:
            active = self._active_jobs.get(safe_vid)
            is_live = active is not None and active.run_id == status_obj.extraction_run_id

        # Safely detect interrupted jobs after a backend restart
        if status_obj.status in ACTIVE_JOB_STATUSES and not is_live:
            now = datetime.now(timezone.utc)
            status_obj.status = ExtractionJobStatusEnum.INTERRUPTED
            status_obj.phase = "Phase 4 (Interrupted by Backend Restart)"
            status_obj.current_activity = (
                "Extraction job was interrupted when the backend stopped. Click Retry Extraction to run cleanly."
            )
            status_obj.updated_at = now
            status_obj.completed_at = now
            status_obj.can_cancel = False
            status_obj.can_retry = True
            if not status_obj.error_detail:
                status_obj.error_detail = "Worker stopped before final manifest was written."
            self.storage_service.save_status(status_obj)

        return status_obj

    def cancel_extraction(self, video_id: str) -> ExtractionJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        with self._lock:
            active = self._active_jobs.get(safe_vid)

        if active is None:
            current = self.get_status(safe_vid)
            if current.status in ACTIVE_JOB_STATUSES:
                return current
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No active frame extraction job is currently running for this video.",
            )

        active.cancel_event.set()
        current = self.storage_service.load_status(safe_vid)
        if current is not None:
            current.current_activity = "Cancellation requested — stopping extraction safely..."
            current.can_cancel = False
            self.storage_service.save_status(current)
            return current
        return self.get_status(safe_vid)

    def retry_extraction(
        self, video_id: str, override_request: FrameExtractionRequest | None = None
    ) -> ExtractionStartResponse:
        safe_vid = validate_video_id(video_id)
        with self._lock:
            if safe_vid in self._active_jobs:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Cannot retry while an extraction job is already running for this video.",
                )
            prev_req = self._last_requests.get(safe_vid)

        if override_request is not None:
            req = override_request
        elif prev_req is not None:
            req = prev_req
        else:
            prev_status = self.storage_service.load_status(safe_vid)
            req = FrameExtractionRequest(
                mode=prev_status.extraction_mode.value
                if prev_status and prev_status.extraction_mode
                else self.settings.frame_default_mode
            )

        return self.start_extraction(video_id=safe_vid, request=req)
