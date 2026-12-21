from difflib import SequenceMatcher
import hashlib
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
from fastapi import HTTPException, status

from app.config import Settings
from app.schemas.frame_schema import ExtractedFrameMetadata
from app.schemas.ocr_schema import (
    BoardDetectionMetadata,
    BoardRegionSchema,
    BoardSurfaceTypeEnum,
    ExcludedRegionSchema,
    FrameOCRResult,
    FrameOCRStatusEnum,
    ManualBoardRegionRequest,
    OCRJobStatusEnum,
    OCRJobStatusResponse,
    OCRLowConfidenceReprocessRequest,
    OCRReviewCategoryEnum,
    OCRScopeEnum,
    OCRStartRequest,
    OCRStartResponse,
    OCRSummarySchema,
)
from app.services.board_detection_service import BoardDetectionService
from app.services.frame_storage_service import FrameStorageService
from app.services.image_preprocessing_service import ImagePreprocessingService
from app.services.ocr_service import OCRService
from app.services.ocr_storage_service import OCRStorageService
from app.services.ocr_validation_service import OCRNoiseValidationService
from app.services.video_service import VideoService
from app.utils.file_utils import validate_video_id

logger = logging.getLogger(__name__)

ACTIVE_OCR_JOB_STATUSES = {
    OCRJobStatusEnum.QUEUED,
    OCRJobStatusEnum.DETECTING_BOARD_REGION,
    OCRJobStatusEnum.PREPROCESSING_IMAGES,
    OCRJobStatusEnum.EXTRACTING_TEXT,
}


@dataclass
class _ActiveOCRJob:
    video_id: str
    ocr_run_id: str
    cancel_event: threading.Event


class OCRJobService:
    """
    Bounded background OCR orchestrator with duplicate-job prevention,
    incremental batched processing, unchanged-frame result caching,
    selective retries/reprocessing, manual board-region re-OCR, and restart recovery.
    """

    _lock = threading.RLock()
    _executor: ThreadPoolExecutor | None = None
    _executor_workers: int = 1
    _active_jobs: dict[str, _ActiveOCRJob] = {}

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.frame_storage = FrameStorageService(settings)
        self.ocr_storage = OCRStorageService(settings)
        self.board_service = BoardDetectionService()
        self.pre_service = ImagePreprocessingService()
        self.ocr_service = OCRService(settings)

    @classmethod
    def _get_executor(cls, max_workers: int) -> ThreadPoolExecutor:
        with cls._lock:
            workers = max(1, min(4, max_workers))
            if cls._executor is None or cls._executor_workers != workers:
                cls._executor = ThreadPoolExecutor(
                    max_workers=workers,
                    thread_name_prefix="boardverse-ocr",
                )
                cls._executor_workers = workers
            return cls._executor

    @classmethod
    def get_active_video_ids(cls) -> set[str]:
        with cls._lock:
            return set(cls._active_jobs.keys())

    @staticmethod
    def _compute_input_signature(
        img_path: Path,
        languages: str,
        threshold: float,
        manual_region: BoardRegionSchema | None,
        enable_banner_exclusion: bool = True,
        enable_teacher_masking: bool = True,
    ) -> str:
        st = img_path.stat()
        region_str = (
            f"{manual_region.norm_x},{manual_region.norm_y},{manual_region.norm_width},{manual_region.norm_height}"
            if manual_region is not None
            else "auto"
        )
        raw = (
            f"v52:{img_path.name}:{st.st_size}:{int(st.st_mtime_ns)}:"
            f"{languages}:{threshold}:{region_str}:{enable_banner_exclusion}:{enable_teacher_masking}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _resolve_target_frames(
        self, video_id: str, request: OCRStartRequest
    ) -> tuple[str, list[ExtractedFrameMetadata]]:
        summary, all_frames = self.frame_storage.load_manifest(video_id)
        if summary is None or not all_frames:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Video '{video_id}' has no completed Phase 4 extracted frames yet. "
                    "Extract frames before running Phase 5 OCR."
                ),
            )

        if request.scope == OCRScopeEnum.ALL:
            targets = list(all_frames)
        elif request.scope == OCRScopeEnum.CUSTOM:
            wanted = set(request.frame_ids or [])
            targets = [f for f in all_frames if f.frame_id in wanted]
            if not targets:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No matching extracted frames found for custom frame_ids.",
                )
        else:
            rev = self.frame_storage.load_review_selections(video_id)
            if request.scope == OCRScopeEnum.SELECTED:
                wanted = set(rev.selected_frame_ids)
                targets = [f for f in all_frames if f.frame_id in wanted]
            elif request.scope == OCRScopeEnum.IMPORTANT:
                wanted = set(rev.important_frame_ids)
                targets = [f for f in all_frames if f.frame_id in wanted]
            elif request.scope == OCRScopeEnum.REVIEW:
                wanted = set(rev.needs_review_frame_ids)
                targets = [
                    f for f in all_frames if f.frame_id in wanted or f.is_low_quality
                ]
            else:
                targets = list(all_frames)

            if not targets:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"No frames matched OCR scope '{request.scope.value}'.",
                )

        targets.sort(key=lambda f: (f.sequence_number, f.timestamp_seconds))
        return summary.extraction_run_id, targets

    def get_status(self, video_id: str) -> OCRJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        VideoService(self.settings).get_metadata(safe_vid)

        stored = self.ocr_storage.load_status(safe_vid)
        with self._lock:
            is_running_mem = safe_vid in self._active_jobs

        if stored is None:
            return OCRJobStatusResponse(
                video_id=safe_vid,
                status=OCRJobStatusEnum.AWAITING_OCR,
                phase="Phase 5 (Awaiting OCR)",
                progress_percent=0,
                current_activity="Extracted frames are ready for board detection and OCR.",
                can_cancel=False,
                can_retry=False,
            )

        if stored.status in ACTIVE_OCR_JOB_STATUSES and not is_running_mem:
            stored.status = OCRJobStatusEnum.INTERRUPTED
            stored.phase = "Phase 5 (OCR Interrupted)"
            stored.current_activity = (
                "OCR job was interrupted by a backend restart or shutdown. Retry safely."
            )
            stored.can_cancel = False
            stored.can_retry = True
            stored.error_detail = (
                stored.error_detail
                or "Interrupted while background OCR processing was running."
            )
            self.ocr_storage.save_status(stored)

        return stored

    def start_ocr(
        self, video_id: str, request: OCRStartRequest, preserve_untouched_existing: bool = False
    ) -> OCRStartResponse:
        safe_vid = validate_video_id(video_id)
        VideoService(self.settings).get_metadata(safe_vid)

        # Ensure OCR engine availability upfront before queueing
        engine_status = self.ocr_service.check_availability()
        if not engine_status.available:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Local Tesseract OCR engine is unavailable on the server.",
            )

        if not request.preserve_manual_corrections and not request.confirm_overwrite_corrections:
            existing_corr = self.ocr_storage.load_manual_corrections(safe_vid)
            if existing_corr:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"{len(existing_corr)} frame(s) have saved manual OCR corrections. "
                        "Keep preserve_manual_corrections=true or pass confirm_overwrite_corrections=true."
                    ),
                )

        extraction_run_id, targets = self._resolve_target_frames(safe_vid, request)
        ocr_run_id = str(uuid4())
        now = datetime.now(timezone.utc)

        with self._lock:
            existing = self._active_jobs.get(safe_vid)
            if existing is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"An OCR job ('{existing.ocr_run_id}') is already running "
                        f"for video '{safe_vid}'."
                    ),
                )
            cancel_ev = threading.Event()
            self._active_jobs[safe_vid] = _ActiveOCRJob(
                video_id=safe_vid,
                ocr_run_id=ocr_run_id,
                cancel_event=cancel_ev,
            )

        job_status = OCRJobStatusResponse(
            video_id=safe_vid,
            project_id=request.project_id,
            ocr_run_id=ocr_run_id,
            status=OCRJobStatusEnum.QUEUED,
            phase="Phase 5 (Queued for Board Detection & OCR)",
            progress_percent=2,
            total_frames=len(targets),
            processed_frames=0,
            current_activity=f"Queued {len(targets)} frame(s) for board detection and Tesseract OCR...",
            can_cancel=True,
            can_retry=False,
            updated_at=now,
        )
        self.ocr_storage.save_status(job_status)

        executor = self._get_executor(self.settings.ocr_max_concurrent_jobs)
        executor.submit(
            self._worker_run,
            safe_vid,
            extraction_run_id,
            ocr_run_id,
            targets,
            request,
            preserve_untouched_existing,
            cancel_ev,
        )

        return OCRStartResponse(
            video_id=safe_vid,
            ocr_run_id=ocr_run_id,
            status=OCRJobStatusEnum.QUEUED,
            message=f"Phase 5 OCR job queued for {len(targets)} frame(s).",
            job=job_status,
        )

    def cancel_ocr(self, video_id: str) -> OCRJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        VideoService(self.settings).get_metadata(safe_vid)
        with self._lock:
            active = self._active_jobs.get(safe_vid)
            if active is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"No active OCR job is currently running for video '{safe_vid}'.",
                )
            active.cancel_event.set()

        current = self.get_status(safe_vid)
        current.current_activity = "Cancelling OCR job after current frame..."
        self.ocr_storage.save_status(current)
        return current

    def retry_failed(self, video_id: str, project_id: str | None = None) -> OCRStartResponse:
        safe_vid = validate_video_id(video_id)
        st = self.get_status(safe_vid)
        prev_summary, prev_results = self.ocr_storage.load_results(safe_vid)

        if st.status in ACTIVE_OCR_JOB_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An OCR job is already running for this video.",
            )

        if prev_results:
            failed_ids = [
                r.frame_id
                for r in prev_results
                if r.processing_status == FrameOCRStatusEnum.FAILED
            ]
            if failed_ids:
                req = OCRStartRequest(
                    scope=OCRScopeEnum.CUSTOM,
                    frame_ids=failed_ids,
                    force_reprocess=True,
                    project_id=project_id or (prev_summary.project_id if prev_summary else None),
                )
                return self.start_ocr(safe_vid, req, preserve_untouched_existing=True)

        # Fallback: full retry (e.g., interrupted before manifest written)
        req = OCRStartRequest(
            scope=OCRScopeEnum.ALL,
            force_reprocess=False,
            project_id=project_id or st.project_id,
        )
        return self.start_ocr(safe_vid, req, preserve_untouched_existing=False)

    def reprocess_low_confidence(
        self, video_id: str, payload: OCRLowConfidenceReprocessRequest
    ) -> OCRStartResponse:
        safe_vid = validate_video_id(video_id)
        prev_summary, prev_results = self.ocr_storage.load_results(safe_vid)
        if not prev_results:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No existing OCR results found to filter low-confidence frames.",
            )
        target_ids = [
            r.frame_id
            for r in prev_results
            if r.processing_status in {FrameOCRStatusEnum.LOW_CONFIDENCE, FrameOCRStatusEnum.FAILED}
            or r.review_required
        ]
        if not target_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="All processed frames already meet confidence and review criteria.",
            )
        req = OCRStartRequest(
            scope=OCRScopeEnum.CUSTOM,
            frame_ids=target_ids,
            languages=payload.languages,
            force_reprocess=True,
            preserve_manual_corrections=payload.preserve_manual_corrections,
            confirm_overwrite_corrections=payload.confirm_overwrite_corrections,
            project_id=payload.project_id or (prev_summary.project_id if prev_summary else None),
        )
        return self.start_ocr(safe_vid, req, preserve_untouched_existing=True)

    def _process_single_frame(
        self,
        video_id: str,
        project_id: str | None,
        extraction_run_id: str,
        ocr_run_id: str,
        frame_meta: ExtractedFrameMetadata,
        languages: str,
        threshold: float,
        manual_region: BoardRegionSchema | None,
        prev_bgr,
        video_board_region: BoardRegionSchema | None = None,
        video_exclusions: list[ExcludedRegionSchema] | None = None,
        saved_video_manual_region: BoardRegionSchema | None = None,
        prev_frame_meta: ExtractedFrameMetadata | None = None,
    ) -> tuple[FrameOCRResult, object | None]:
        t0 = time.monotonic()
        api_prefix = self.settings.api_v1_prefix.rstrip("/")
        processed_url = (
            f"{api_prefix}/video/{video_id}/ocr/results/{frame_meta.frame_id}/processed-image?run_id={ocr_run_id}"
        )

        try:
            img_path, _ = self.frame_storage.resolve_frame_file_path(
                video_id=video_id,
                run_id=extraction_run_id,
                frame_id=frame_meta.frame_id,
                image_format=frame_meta.image_format,
                kind="original",
            )
            frame_bgr = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if frame_bgr is None or frame_bgr.size == 0:
                raise RuntimeError(f"Frame image '{img_path.name}' could not be decoded.")

            if prev_bgr is None and prev_frame_meta is not None:
                try:
                    prev_img_path, _ = self.frame_storage.resolve_frame_file_path(
                        video_id=video_id,
                        run_id=extraction_run_id,
                        frame_id=prev_frame_meta.frame_id,
                        image_format=prev_frame_meta.image_format,
                        kind="original",
                    )
                    prev_bgr = cv2.imread(str(prev_img_path), cv2.IMREAD_COLOR)
                except Exception:
                    prev_bgr = None

            effective_manual = manual_region or saved_video_manual_region
            sig = self._compute_input_signature(
                img_path,
                languages,
                threshold,
                effective_manual,
                self.settings.ocr_enable_banner_exclusion,
                self.settings.ocr_enable_teacher_masking,
            )

            board_out = self.board_service.detect_and_crop(
                frame_bgr=frame_bgr,
                manual_override=effective_manual,
                prev_frame_bgr=prev_bgr,
                video_board_region=video_board_region,
                video_exclusions=video_exclusions,
                enable_banner_exclusion=self.settings.ocr_enable_banner_exclusion,
                enable_teacher_masking=self.settings.ocr_enable_teacher_masking,
            )
            pre_res, fallback_variants_fn = self.pre_service.prepare_primary_and_lazy_fallbacks(
                board_out.cleaned_bgr
            )
            ocr_out = self.ocr_service.extract_text_from_variants(
                variants=pre_res.variants,
                base_pre_meta=pre_res.metadata,
                languages=languages,
                confidence_threshold=threshold,
                board_confidence=board_out.metadata.detection_confidence,
                teacher_obscured=board_out.metadata.teacher_obscured_flag,
                board_review_required=board_out.metadata.board_review_required,
                is_low_quality_frame=frame_meta.is_low_quality,
                occlusion_ratio=board_out.metadata.occlusion_ratio,
                original_cropped_bgr=board_out.cropped_bgr,
                fallback_variants_fn=fallback_variants_fn,
            )
            self.ocr_storage.save_processed_image(
                video_id=video_id,
                ocr_run_id=ocr_run_id,
                frame_id=frame_meta.frame_id,
                image=ocr_out.selected_image,
            )
            mask_url: str | None = None
            if board_out.mask_preview_bgr is not None:
                self.ocr_storage.save_aux_image(
                    video_id, ocr_run_id, frame_meta.frame_id, "masks", board_out.mask_preview_bgr
                )
                mask_url = (
                    f"{api_prefix}/video/{video_id}/ocr/results/{frame_meta.frame_id}/mask-image?run_id={ocr_run_id}"
                )

            eq_url: str | None = None
            if ocr_out.equation_crop_bgr is not None:
                self.ocr_storage.save_aux_image(
                    video_id, ocr_run_id, frame_meta.frame_id, "equations", ocr_out.equation_crop_bgr
                )
                eq_url = (
                    f"{api_prefix}/video/{video_id}/ocr/results/{frame_meta.frame_id}/equation-crop?run_id={ocr_run_id}"
                )

            dur_ms = round((time.monotonic() - t0) * 1000.0, 2)
            res = FrameOCRResult(
                project_id=project_id,
                video_id=video_id,
                frame_id=frame_meta.frame_id,
                extraction_run_id=extraction_run_id,
                ocr_run_id=ocr_run_id,
                sequence_number=frame_meta.sequence_number,
                timestamp_seconds=frame_meta.timestamp_seconds,
                formatted_timestamp=frame_meta.formatted_timestamp,
                original_image_url=frame_meta.image_url,
                thumbnail_url=frame_meta.thumbnail_url,
                processed_image_url=processed_url,
                mask_image_url=mask_url,
                equation_crop_url=eq_url,
                board_detection=board_out.metadata,
                preprocessing=ocr_out.preprocessing_meta,
                raw_text=ocr_out.raw_text,
                validated_text=ocr_out.raw_text,
                bounding_boxes=ocr_out.bounding_boxes,
                ocr_confidence=ocr_out.ocr_confidence,
                raw_ocr_confidence=ocr_out.raw_ocr_confidence,
                validated_ocr_confidence=ocr_out.ocr_confidence,
                detected_language=ocr_out.detected_language,
                ocr_engine="tesseract",
                ocr_engine_version=ocr_out.engine_version,
                languages_used=languages,
                processing_status=ocr_out.processing_status,
                review_category=ocr_out.review_category,
                math_detected=ocr_out.math_detected,
                math_symbols_found=ocr_out.math_symbols_found or [],
                math_review_required=ocr_out.math_review_required,
                processing_duration_ms=dur_ms,
                review_required=ocr_out.review_required,
                review_reasons=ocr_out.review_reasons,
                error_detail=None,
                input_signature=sig,
                updated_at=datetime.now(timezone.utc),
            )
            OCRNoiseValidationService.validate_single_frame(res)
            return res, frame_bgr
        except Exception as exc:
            dur_ms = round((time.monotonic() - t0) * 1000.0, 2)
            w = max(1, frame_meta.width)
            h = max(1, frame_meta.height)
            fallback_board = BoardDetectionMetadata(
                surface_type=BoardSurfaceTypeEnum.FULL_SCREEN_DIGITAL,
                board_region=BoardRegionSchema(
                    x=0, y=0, width=w, height=h, norm_x=0.0, norm_y=0.0, norm_width=1.0, norm_height=1.0
                ),
                detection_confidence=0.0,
                detection_method="error_fallback",
                board_review_required=True,
                detection_note="Board detection failed because source frame was missing or unreadable.",
            )
            res = FrameOCRResult(
                project_id=project_id,
                video_id=video_id,
                frame_id=frame_meta.frame_id,
                extraction_run_id=extraction_run_id,
                ocr_run_id=ocr_run_id,
                sequence_number=frame_meta.sequence_number,
                timestamp_seconds=frame_meta.timestamp_seconds,
                formatted_timestamp=frame_meta.formatted_timestamp,
                original_image_url=frame_meta.image_url,
                thumbnail_url=frame_meta.thumbnail_url,
                processed_image_url=None,
                board_detection=fallback_board,
                preprocessing=None,
                raw_text="",
                bounding_boxes=[],
                ocr_confidence=0.0,
                raw_ocr_confidence=0.0,
                detected_language="empty",
                ocr_engine="tesseract",
                ocr_engine_version="unknown",
                languages_used=languages,
                processing_status=FrameOCRStatusEnum.FAILED,
                review_category=OCRReviewCategoryEnum.FAILED_OCR,
                processing_duration_ms=dur_ms,
                review_required=True,
                review_reasons=["OCR frame processing failed; manual inspection required."],
                error_detail=str(exc),
                input_signature="",
                updated_at=datetime.now(timezone.utc),
            )
            return res, None

    def _worker_run(
        self,
        video_id: str,
        extraction_run_id: str,
        ocr_run_id: str,
        targets: list[ExtractedFrameMetadata],
        request: OCRStartRequest,
        preserve_untouched_existing: bool,
        cancel_event: threading.Event,
    ) -> None:
        started_at = datetime.now(timezone.utc)
        start_mono = time.monotonic()
        languages = (request.languages or self.settings.ocr_languages or "eng+hin").strip()
        threshold = float(
            request.confidence_threshold
            if request.confidence_threshold is not None
            else self.settings.ocr_confidence_threshold
        )

        try:
            manual_regions = self.ocr_storage.load_manual_regions(video_id)
            saved_video_region = self.ocr_storage.load_video_board_region(video_id)
            manual_corrections = (
                self.ocr_storage.load_manual_corrections(video_id)
                if request.preserve_manual_corrections
                else {}
            )
            prev_summary, prev_results = self.ocr_storage.load_results(video_id)
            prev_by_fid = {r.frame_id: r for r in prev_results}

            # Detect static non-board overlays (top banners / bottom toolbars) once per video
            detected_video_region = None
            detected_video_exclusions: list[ExcludedRegionSchema] = []
            if saved_video_region is None and self.settings.ocr_enable_banner_exclusion:
                _, all_manifest_frames = self.frame_storage.load_manifest(video_id, run_id=extraction_run_id)
                sample_pool = all_manifest_frames if len(all_manifest_frames) >= 2 else targets
                if len(sample_pool) > 16:
                    idxs = {
                        int(round(i * (len(sample_pool) - 1) / 15.0))
                        for i in range(16)
                    }
                    sample_frames = [sample_pool[i] for i in sorted(idxs)]
                else:
                    sample_frames = sample_pool
                sample_paths: list[Path] = []
                for sf in sample_frames:
                    try:
                        p, _ = self.frame_storage.resolve_frame_image_path(
                            video_id, sf.frame_id, "original", extraction_run_id
                        )
                        sample_paths.append(p)
                    except Exception:
                        pass
                if sample_paths:
                    detected_video_region, detected_video_exclusions = (
                        BoardDetectionService.analyze_video_static_overlays(sample_paths)
                    )

            target_map = {f.frame_id: f for f in targets}
            results_by_fid: dict[str, FrameOCRResult] = {}

            # Preserve untouched frames from previous run during selective reprocess / retry-failed
            if preserve_untouched_existing and prev_results:
                for prev_item in prev_results:
                    if prev_item.frame_id not in target_map:
                        copied = prev_item.model_copy(
                            update={
                                "ocr_run_id": ocr_run_id,
                                "processed_image_url": (
                                    f"{self.settings.api_v1_prefix.rstrip('/')}/video/{video_id}/ocr/results/{prev_item.frame_id}/processed-image?run_id={ocr_run_id}"
                                    if prev_item.processed_image_url
                                    else None
                                ),
                                "mask_image_url": (
                                    f"{self.settings.api_v1_prefix.rstrip('/')}/video/{video_id}/ocr/results/{prev_item.frame_id}/mask-image?run_id={ocr_run_id}"
                                    if prev_item.mask_image_url
                                    else None
                                ),
                                "equation_crop_url": (
                                    f"{self.settings.api_v1_prefix.rstrip('/')}/video/{video_id}/ocr/results/{prev_item.frame_id}/equation-crop?run_id={ocr_run_id}"
                                    if prev_item.equation_crop_url
                                    else None
                                ),
                            }
                        )
                        if prev_item.ocr_run_id:
                            self.ocr_storage.copy_processed_image(
                                video_id, prev_item.ocr_run_id, ocr_run_id, prev_item.frame_id
                            )
                        results_by_fid[prev_item.frame_id] = copied

            reused_count = 0
            processed_so_far = 0
            succ_count = 0
            failed_count = 0
            low_conf_count = 0
            review_count = 0
            batch_size = max(1, int(self.settings.ocr_batch_size))
            frame_workers = min(6, max(2, os.cpu_count() or 4))
            prev_meta_by_fid = {
                targets[i].frame_id: (targets[i - 1] if i > 0 else None)
                for i in range(len(targets))
            }

            def _record_result(frame_meta: ExtractedFrameMetadata, res: FrameOCRResult) -> None:
                nonlocal processed_so_far, succ_count, failed_count, low_conf_count, review_count
                if frame_meta.frame_id in prev_by_fid:
                    prev_item = prev_by_fid[frame_meta.frame_id]
                    res.baseline_raw_text = (
                        prev_item.baseline_raw_text
                        if prev_item.baseline_raw_text is not None
                        else prev_item.raw_text
                    )
                    res.baseline_validated_text = (
                        prev_item.baseline_validated_text
                        if prev_item.baseline_validated_text is not None
                        else (prev_item.validated_text or prev_item.raw_text)
                    )
                    res.baseline_ocr_confidence = (
                        prev_item.baseline_ocr_confidence
                        if prev_item.baseline_ocr_confidence is not None
                        else prev_item.ocr_confidence
                    )
                if frame_meta.frame_id in manual_corrections:
                    corr = manual_corrections[frame_meta.frame_id]
                    res.has_manual_correction = True
                    res.corrected_text = str(corr.get("corrected_text", ""))
                    res.correction_note = corr.get("correction_note")

                results_by_fid[frame_meta.frame_id] = res
                processed_so_far += 1
                if res.processing_status == FrameOCRStatusEnum.SUCCESS:
                    succ_count += 1
                elif res.processing_status == FrameOCRStatusEnum.LOW_CONFIDENCE:
                    low_conf_count += 1
                elif res.processing_status == FrameOCRStatusEnum.FAILED:
                    failed_count += 1
                if res.review_required:
                    review_count += 1

            def _publish_progress(frame_meta: ExtractedFrameMetadata, idx_hint: int) -> None:
                stage_pct = 5 + int((processed_so_far / float(max(1, len(targets)))) * 90)
                phase_enum = (
                    OCRJobStatusEnum.DETECTING_BOARD_REGION
                    if idx_hint % 3 == 0
                    else (
                        OCRJobStatusEnum.PREPROCESSING_IMAGES
                        if idx_hint % 3 == 1
                        else OCRJobStatusEnum.EXTRACTING_TEXT
                    )
                )
                self.ocr_storage.save_status(
                    OCRJobStatusResponse(
                        video_id=video_id,
                        project_id=request.project_id,
                        ocr_run_id=ocr_run_id,
                        status=phase_enum,
                        phase=f"Phase 5 ({phase_enum.value.replace('_', ' ').title()})",
                        progress_percent=min(95, stage_pct),
                        total_frames=len(targets),
                        processed_frames=processed_so_far,
                        successful_frames=succ_count,
                        failed_frames=failed_count,
                        low_confidence_frames=low_conf_count,
                        review_required_frames=review_count,
                        elapsed_seconds=round(time.monotonic() - start_mono, 2),
                        current_activity=(
                            f"Processing frame #{frame_meta.sequence_number} "
                            f"({frame_meta.formatted_timestamp}) [{min(len(targets), processed_so_far + 1)}/{len(targets)}]..."
                        ),
                        can_cancel=True,
                        can_retry=False,
                        updated_at=datetime.now(timezone.utc),
                    )
                )

            with ThreadPoolExecutor(max_workers=frame_workers, thread_name_prefix="bv-ocr-frame") as frame_pool:
                for b_start in range(0, len(targets), batch_size):
                    batch = targets[b_start : b_start + batch_size]
                    pending_items: list[tuple[int, ExtractedFrameMetadata]] = []

                    for idx, frame_meta in enumerate(batch):
                        if cancel_event.is_set():
                            raise InterruptedError("OCR job was cancelled by user request.")
                        if (time.monotonic() - start_mono) > float(self.settings.ocr_processing_timeout_seconds):
                            raise TimeoutError("OCR processing exceeded configured timeout.")

                        manual_reg = manual_regions.get(frame_meta.frame_id)
                        effective_manual = manual_reg or saved_video_region
                        reused = False
                        if not request.force_reprocess and frame_meta.frame_id in prev_by_fid:
                            prev_res = prev_by_fid[frame_meta.frame_id]
                            if prev_res.processing_status != FrameOCRStatusEnum.FAILED:
                                try:
                                    img_path, _ = self.frame_storage.resolve_frame_file_path(
                                        video_id=video_id,
                                        run_id=extraction_run_id,
                                        frame_id=frame_meta.frame_id,
                                        image_format=frame_meta.image_format,
                                        kind="original",
                                    )
                                    sig = self._compute_input_signature(
                                        img_path,
                                        languages,
                                        threshold,
                                        effective_manual,
                                        self.settings.ocr_enable_banner_exclusion,
                                        self.settings.ocr_enable_teacher_masking,
                                    )
                                    if sig == prev_res.input_signature and self.ocr_storage.copy_processed_image(
                                        video_id, prev_res.ocr_run_id, ocr_run_id, frame_meta.frame_id
                                    ):
                                        res = prev_res.model_copy(
                                            update={
                                                "ocr_run_id": ocr_run_id,
                                                "processed_image_url": (
                                                    f"{self.settings.api_v1_prefix.rstrip('/')}/video/{video_id}/ocr/results/{frame_meta.frame_id}/processed-image?run_id={ocr_run_id}"
                                                ),
                                                "mask_image_url": (
                                                    f"{self.settings.api_v1_prefix.rstrip('/')}/video/{video_id}/ocr/results/{frame_meta.frame_id}/mask-image?run_id={ocr_run_id}"
                                                    if prev_res.mask_image_url
                                                    else None
                                                ),
                                                "equation_crop_url": (
                                                    f"{self.settings.api_v1_prefix.rstrip('/')}/video/{video_id}/ocr/results/{frame_meta.frame_id}/equation-crop?run_id={ocr_run_id}"
                                                    if prev_res.equation_crop_url
                                                    else None
                                                ),
                                            }
                                        )
                                        reused = True
                                        reused_count += 1
                                        _record_result(frame_meta, res)
                                        if processed_so_far == 1 or processed_so_far % 3 == 0:
                                            _publish_progress(frame_meta, idx)
                                except Exception:
                                    reused = False

                        if not reused:
                            pending_items.append((idx, frame_meta))

                    if pending_items:
                        _publish_progress(pending_items[0][1], pending_items[0][0])
                        if len(pending_items) == 1:
                            idx0, fm0 = pending_items[0]
                            res0, _ = self._process_single_frame(
                                video_id=video_id,
                                project_id=request.project_id,
                                extraction_run_id=extraction_run_id,
                                ocr_run_id=ocr_run_id,
                                frame_meta=fm0,
                                languages=languages,
                                threshold=threshold,
                                manual_region=manual_regions.get(fm0.frame_id),
                                prev_bgr=None,
                                video_board_region=detected_video_region,
                                video_exclusions=detected_video_exclusions,
                                saved_video_manual_region=saved_video_region,
                                prev_frame_meta=prev_meta_by_fid.get(fm0.frame_id),
                            )
                            _record_result(fm0, res0)
                        else:
                            fut_map = {
                                frame_pool.submit(
                                    self._process_single_frame,
                                    video_id,
                                    request.project_id,
                                    extraction_run_id,
                                    ocr_run_id,
                                    fm,
                                    languages,
                                    threshold,
                                    manual_regions.get(fm.frame_id),
                                    None,
                                    detected_video_region,
                                    detected_video_exclusions,
                                    saved_video_region,
                                    prev_meta_by_fid.get(fm.frame_id),
                                ): (idx_item, fm)
                                for idx_item, fm in pending_items
                            }
                            for fut in as_completed(fut_map):
                                if cancel_event.is_set():
                                    for pending_fut in fut_map:
                                        pending_fut.cancel()
                                    raise InterruptedError("OCR job was cancelled by user request.")
                                if (time.monotonic() - start_mono) > float(self.settings.ocr_processing_timeout_seconds):
                                    raise TimeoutError("OCR processing exceeded configured timeout.")
                                idx_item, fm = fut_map[fut]
                                res_item, _ = fut.result()
                                _record_result(fm, res_item)
                                if processed_so_far == 1 or processed_so_far % 2 == 0 or processed_so_far == len(targets):
                                    _publish_progress(fm, idx_item)

            ordered_results = sorted(
                results_by_fid.values(),
                key=lambda r: (r.sequence_number, r.timestamp_seconds),
            )
            _, mf_all = self.frame_storage.load_manifest(video_id, run_id=extraction_run_id)
            mf_map = {f.frame_id: f for f in (mf_all or targets)}
            OCRNoiseValidationService.validate_and_refine_sequence(
                ordered_results, mf_map, confidence_threshold=threshold
            )
            if self.settings.ocr_enable_multiframe_recovery and len(ordered_results) >= 2:
                # Recompute duplicate flags cleanly on validated_text if needed without polluting raw_text
                self._apply_multiframe_temporal_refinement(ordered_results, mf_map)
            eng_ver = self.ocr_service.check_availability().version
            storage_bytes = self.ocr_storage.compute_run_storage_bytes(video_id, ocr_run_id)
            empty_count = sum(
                1 for r in ordered_results if r.processing_status == FrameOCRStatusEnum.EMPTY
            )
            confs = [
                r.ocr_confidence
                for r in ordered_results
                if r.processing_status in {FrameOCRStatusEnum.SUCCESS, FrameOCRStatusEnum.LOW_CONFIDENCE}
            ]
            avg_conf = round(sum(confs) / float(len(confs)), 2) if confs else 0.0
            completed_at = datetime.now(timezone.utc)
            dur_total = round(time.monotonic() - start_mono, 2)

            prev_summary_snapshot = None
            if prev_summary is not None and not preserve_untouched_existing:
                prev_summary_snapshot = {
                    "ocr_run_id": prev_summary.ocr_run_id,
                    "processed_frames": prev_summary.processed_frames,
                    "successful_frames": prev_summary.successful_frames,
                    "low_confidence_frames": prev_summary.low_confidence_frames,
                    "review_required_frames": prev_summary.review_required_frames,
                    "average_confidence": prev_summary.average_confidence,
                    "total_duration_seconds": prev_summary.total_duration_seconds,
                    "generated_storage_bytes": prev_summary.generated_storage_bytes,
                }
            elif prev_summary is not None and prev_summary.previous_run_summary:
                prev_summary_snapshot = prev_summary.previous_run_summary

            summary = OCRSummarySchema(
                video_id=video_id,
                project_id=request.project_id,
                extraction_run_id=extraction_run_id,
                ocr_run_id=ocr_run_id,
                ocr_engine="tesseract",
                ocr_engine_version=eng_ver,
                languages_used=languages,
                confidence_threshold=threshold,
                total_target_frames=len(ordered_results),
                processed_frames=len(ordered_results),
                successful_frames=sum(1 for r in ordered_results if r.processing_status == FrameOCRStatusEnum.SUCCESS),
                low_confidence_frames=sum(1 for r in ordered_results if r.processing_status == FrameOCRStatusEnum.LOW_CONFIDENCE),
                empty_text_frames=empty_count,
                failed_frames=sum(1 for r in ordered_results if r.processing_status == FrameOCRStatusEnum.FAILED),
                review_required_frames=sum(1 for r in ordered_results if r.review_required),
                reused_cached_frames=reused_count,
                math_frames_count=sum(1 for r in ordered_results if r.math_detected),
                obstructed_frames_count=sum(1 for r in ordered_results if r.board_detection.teacher_obscured_flag),
                duplicate_text_frames_count=sum(1 for r in ordered_results if r.is_duplicate_text_state),
                recovered_occlusion_frames_count=sum(1 for r in ordered_results if r.recovered_from_frame_id),
                corrected_frames_count=sum(1 for r in ordered_results if r.has_manual_correction),
                noise_filtered_frames_count=sum(1 for r in ordered_results if len(r.removed_noise_tokens) > 0),
                total_noise_tokens_removed=sum(len(r.removed_noise_tokens) for r in ordered_results),
                average_confidence=avg_conf,
                total_duration_seconds=dur_total,
                generated_storage_bytes=storage_bytes,
                previous_run_summary=prev_summary_snapshot,
                started_at=started_at,
                completed_at=completed_at,
            )
            self.ocr_storage.save_results(video_id, ocr_run_id, summary, ordered_results)
            summary.generated_storage_bytes = self.ocr_storage.compute_run_storage_bytes(video_id, ocr_run_id)
            self.ocr_storage.save_results(video_id, ocr_run_id, summary, ordered_results)

            final_status = (
                OCRJobStatusEnum.FAILED
                if summary.failed_frames == summary.processed_frames and summary.processed_frames > 0
                else (
                    OCRJobStatusEnum.REVIEW_REQUIRED
                    if summary.review_required_frames > 0
                    else OCRJobStatusEnum.OCR_COMPLETED
                )
            )
            self.ocr_storage.save_status(
                OCRJobStatusResponse(
                    video_id=video_id,
                    project_id=request.project_id,
                    ocr_run_id=ocr_run_id,
                    status=final_status,
                    phase=(
                        "Phase 5 (OCR Completed · Review Required)"
                        if final_status == OCRJobStatusEnum.REVIEW_REQUIRED
                        else "Phase 5 (OCR Completed)"
                    ),
                    progress_percent=100,
                    total_frames=summary.total_target_frames,
                    processed_frames=summary.processed_frames,
                    successful_frames=summary.successful_frames,
                    failed_frames=summary.failed_frames,
                    low_confidence_frames=summary.low_confidence_frames,
                    review_required_frames=summary.review_required_frames,
                    elapsed_seconds=dur_total,
                    current_activity=(
                        f"Processed {summary.processed_frames} frame(s): "
                        f"{summary.successful_frames} successful, {summary.low_confidence_frames} low-confidence, "
                        f"{summary.failed_frames} failed."
                    ),
                    can_cancel=False,
                    can_retry=True,
                    updated_at=completed_at,
                    summary=summary,
                )
            )
            if final_status in {OCRJobStatusEnum.OCR_COMPLETED, OCRJobStatusEnum.REVIEW_REQUIRED}:
                try:
                    from app.utils.file_utils import resolve_safe_upload_path
                    meta_p = resolve_safe_upload_path(self.settings.upload_path, f"{video_id}.meta.json")
                    if meta_p.is_file():
                        import json as _json
                        meta_rec = _json.loads(meta_p.read_text(encoding="utf-8"))
                        if bool(meta_rec.get("auto_generate_pdf", False)):
                            from app.schemas.notes_schema import PDFGenerationRequest
                            from app.schemas.video_schema import OutputModeEnum
                            from app.services.notes_job_service import NotesJobService

                            raw_mode = str(meta_rec.get("output_mode") or self.settings.notes_default_pdf_mode or "hybrid").lower()
                            try:
                                out_mode = OutputModeEnum(raw_mode)
                            except ValueError:
                                out_mode = OutputModeEnum.HYBRID
                            NotesJobService(self.settings).start_pdf_generation(
                                video_id,
                                PDFGenerationRequest(
                                    output_mode=out_mode,
                                    project_id=request.project_id,
                                ),
                            )
                except Exception as auto_pdf_exc:
                    logger.warning(
                        "Automatic post-OCR PDF generation skipped for video %s: %s",
                        video_id,
                        auto_pdf_exc,
                    )
        except InterruptedError as exc:
            self.ocr_storage.save_status(
                OCRJobStatusResponse(
                    video_id=video_id,
                    project_id=request.project_id,
                    ocr_run_id=ocr_run_id,
                    status=OCRJobStatusEnum.CANCELLED,
                    phase="Phase 5 (OCR Cancelled)",
                    progress_percent=0,
                    current_activity="OCR job cancelled by user.",
                    error_detail=str(exc),
                    can_cancel=False,
                    can_retry=True,
                    updated_at=datetime.now(timezone.utc),
                )
            )
        except Exception as exc:
            logger.exception("OCR job failed for video %s run %s: %s", video_id, ocr_run_id, exc)
            self.ocr_storage.save_status(
                OCRJobStatusResponse(
                    video_id=video_id,
                    project_id=request.project_id,
                    ocr_run_id=ocr_run_id,
                    status=OCRJobStatusEnum.FAILED,
                    phase="Phase 5 (OCR Failed)",
                    progress_percent=0,
                    current_activity=f"OCR processing failed: {exc}",
                    error_detail=str(exc),
                    can_cancel=False,
                    can_retry=True,
                    updated_at=datetime.now(timezone.utc),
                )
            )
        finally:
            with self._lock:
                cur = self._active_jobs.get(video_id)
                if cur is not None and cur.ocr_run_id == ocr_run_id:
                    self._active_jobs.pop(video_id, None)

    def update_manual_board_region(
        self, video_id: str, frame_id: str, payload: ManualBoardRegionRequest
    ) -> FrameOCRResult:
        safe_vid = validate_video_id(video_id)
        safe_fid = self.ocr_storage.validate_id(frame_id, "frame_id")
        VideoService(self.settings).get_metadata(safe_vid)

        summary, frames = self.frame_storage.load_manifest(safe_vid)
        frame_meta = next((f for f in frames if f.frame_id == safe_fid), None)
        if summary is None or frame_meta is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Extracted frame '{safe_fid}' not found for video '{safe_vid}'.",
            )

        w, h = frame_meta.width, frame_meta.height
        x = max(0, min(w - 2, int(round(payload.norm_x * w))))
        y = max(0, min(h - 2, int(round(payload.norm_y * h))))
        cw = max(8, min(w - x, int(round(payload.norm_width * w))))
        ch = max(8, min(h - y, int(round(payload.norm_height * h))))
        region = BoardRegionSchema(
            x=x,
            y=y,
            width=cw,
            height=ch,
            norm_x=round(x / w, 4),
            norm_y=round(y / h, 4),
            norm_width=round(cw / w, 4),
            norm_height=round(ch / h, 4),
            polygon_points=[[x, y], [x + cw, y], [x + cw, y + ch], [x, y + ch]],
        )
        self.ocr_storage.save_manual_region(safe_vid, safe_fid, region)
        if payload.apply_to_video:
            self.ocr_storage.save_video_board_region(safe_vid, region)

        ocr_summary, ocr_results = self.ocr_storage.load_results(safe_vid)
        if ocr_summary is None or not ocr_results:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Run Phase 5 OCR before applying manual board region updates.",
            )

        target_run = ocr_summary.ocr_run_id
        if payload.reprocess_frame:
            prev_match = next((r for r in ocr_results if r.frame_id == safe_fid), None)
            updated_res, _ = self._process_single_frame(
                video_id=safe_vid,
                project_id=ocr_summary.project_id,
                extraction_run_id=summary.extraction_run_id,
                ocr_run_id=target_run,
                frame_meta=frame_meta,
                languages=ocr_summary.languages_used,
                threshold=ocr_summary.confidence_threshold,
                manual_region=region,
                prev_bgr=None,
            )
            if prev_match is not None:
                updated_res.baseline_raw_text = (
                    prev_match.baseline_raw_text
                    if prev_match.baseline_raw_text is not None
                    else prev_match.raw_text
                )
                updated_res.baseline_ocr_confidence = (
                    prev_match.baseline_ocr_confidence
                    if prev_match.baseline_ocr_confidence is not None
                    else prev_match.ocr_confidence
                )
            corrections = self.ocr_storage.load_manual_corrections(safe_vid)
            if safe_fid in corrections:
                corr = corrections[safe_fid]
                updated_res.has_manual_correction = True
                updated_res.corrected_text = str(corr.get("corrected_text", ""))
                updated_res.correction_note = corr.get("correction_note")
            new_results = [
                updated_res if r.frame_id == safe_fid else r for r in ocr_results
            ]
        else:
            new_results = []
            updated_res = None
            for r in ocr_results:
                if r.frame_id == safe_fid:
                    r.board_detection.board_region = region
                    r.board_detection.is_manual_override = True
                    r.board_detection.surface_type = BoardSurfaceTypeEnum.MANUAL_OVERRIDE
                    updated_res = r
                new_results.append(r)
            if updated_res is None:
                raise HTTPException(status_code=404, detail="OCR frame result not found.")

        storage_bytes = self.ocr_storage.compute_run_storage_bytes(safe_vid, target_run)
        new_summary = self.ocr_storage.recompute_summary(ocr_summary, new_results, storage_bytes)
        self.ocr_storage.save_results(safe_vid, target_run, new_summary, new_results)

        status_obj = self.ocr_storage.load_status(safe_vid)
        if status_obj is not None:
            status_obj.successful_frames = new_summary.successful_frames
            status_obj.failed_frames = new_summary.failed_frames
            status_obj.low_confidence_frames = new_summary.low_confidence_frames
            status_obj.review_required_frames = new_summary.review_required_frames
            status_obj.summary = new_summary
            if new_summary.review_required_frames == 0 and new_summary.failed_frames == 0:
                status_obj.status = OCRJobStatusEnum.OCR_COMPLETED
            self.ocr_storage.save_status(status_obj)

        return updated_res

    def update_review_flag(
        self, video_id: str, frame_id: str, review_required: bool, note: str | None = None
    ) -> FrameOCRResult:
        safe_vid = validate_video_id(video_id)
        safe_fid = self.ocr_storage.validate_id(frame_id, "frame_id")
        VideoService(self.settings).get_metadata(safe_vid)

        self.ocr_storage.save_review_override(safe_vid, safe_fid, review_required, note)
        ocr_summary, ocr_results = self.ocr_storage.load_results(safe_vid)
        if ocr_summary is None:
            raise HTTPException(status_code=404, detail="No OCR results found for this video.")
        match = next((r for r in ocr_results if r.frame_id == safe_fid), None)
        if match is None:
            raise HTTPException(status_code=404, detail=f"OCR result for frame '{safe_fid}' not found.")

        storage_bytes = self.ocr_storage.compute_run_storage_bytes(safe_vid, ocr_summary.ocr_run_id)
        new_summary = self.ocr_storage.recompute_summary(ocr_summary, ocr_results, storage_bytes)
        self.ocr_storage.save_results(safe_vid, ocr_summary.ocr_run_id, new_summary, ocr_results)

        status_obj = self.ocr_storage.load_status(safe_vid)
        if status_obj is not None:
            status_obj.review_required_frames = new_summary.review_required_frames
            status_obj.summary = new_summary
            self.ocr_storage.save_status(status_obj)

        return match

    def save_manual_correction(
        self, video_id: str, frame_id: str, corrected_text: str, note: str | None = None
    ) -> FrameOCRResult:
        safe_vid = validate_video_id(video_id)
        safe_fid = self.ocr_storage.validate_id(frame_id, "frame_id")
        VideoService(self.settings).get_metadata(safe_vid)

        self.ocr_storage.save_manual_correction(safe_vid, safe_fid, corrected_text, note)
        ocr_summary, ocr_results = self.ocr_storage.load_results(safe_vid)
        if ocr_summary is None:
            raise HTTPException(status_code=404, detail="No OCR results found for this video.")
        match = next((r for r in ocr_results if r.frame_id == safe_fid), None)
        if match is None:
            raise HTTPException(status_code=404, detail=f"OCR result for frame '{safe_fid}' not found.")

        storage_bytes = self.ocr_storage.compute_run_storage_bytes(safe_vid, ocr_summary.ocr_run_id)
        new_summary = self.ocr_storage.recompute_summary(ocr_summary, ocr_results, storage_bytes)
        self.ocr_storage.save_results(safe_vid, ocr_summary.ocr_run_id, new_summary, ocr_results)
        status_obj = self.ocr_storage.load_status(safe_vid)
        if status_obj is not None:
            status_obj.summary = new_summary
            self.ocr_storage.save_status(status_obj)
        return match

    @staticmethod
    def _apply_multiframe_temporal_refinement(
        ordered_results: list[FrameOCRResult],
        frame_meta_map: dict[str, ExtractedFrameMetadata],
    ) -> None:
        """
        Cross-frame temporal OCR analysis across consecutive frames:
        1. Identify repeated identical/near-identical text states (>= 0.94 normalized ratio).
        2. Recover missing lines for teacher-obstructed frames ONLY when clearly observed
           on a less-occluded adjacent frame within +-4 frames of the same board state.
        """
        norm = lambda s: re.sub(r"\s+", " ", (s or "").strip())

        for idx, cur in enumerate(ordered_results):
            if idx == 0 or cur.processing_status == FrameOCRStatusEnum.FAILED:
                continue
            cur_meta = frame_meta_map.get(cur.frame_id)
            ev = cur_meta.candidate_event_type.value if cur_meta else ""
            if ev in {"possible_erasure", "scene_transition"}:
                continue

            prev = ordered_results[idx - 1]
            c_txt = norm(cur.raw_text)
            p_txt = norm(prev.raw_text)
            if c_txt and p_txt:
                sim = SequenceMatcher(None, p_txt, c_txt).ratio()
                cur.temporal_similarity_score = round(sim, 3)
                if sim >= 0.89 and cur.board_detection.surface_type == prev.board_detection.surface_type:
                    cur.is_duplicate_text_state = True
                    cur.duplicate_of_frame_id = prev.duplicate_of_frame_id or prev.frame_id

        # Clearer neighbor occlusion recovery (strictly conservative, never crosses scene transitions/erasures)
        for idx, cur in enumerate(ordered_results):
            if (
                not cur.board_detection.teacher_obscured_flag
                and cur.review_category != OCRReviewCategoryEnum.PARTIALLY_OBSTRUCTED
            ) or cur.processing_status == FrameOCRStatusEnum.FAILED:
                continue
            cur_lines = [ln.strip() for ln in (cur.raw_text or "").splitlines() if ln.strip()]
            if not cur_lines:
                continue

            best_neighbor: FrameOCRResult | None = None
            best_extra_lines: list[str] = []
            for j in range(max(0, idx - 4), min(len(ordered_results), idx + 5)):
                if j == idx:
                    continue
                # Ensure no transition or erasure separates idx and j
                lo, hi = min(idx, j), max(idx, j)
                crossed_boundary = any(
                    frame_meta_map.get(ordered_results[k].frame_id) is not None
                    and frame_meta_map[ordered_results[k].frame_id].candidate_event_type.value
                    in {"possible_erasure", "scene_transition"}
                    for k in range(lo + 1, hi + 1)
                )
                if crossed_boundary:
                    continue
                nbr = ordered_results[j]
                if (
                    nbr.board_detection.occlusion_ratio > cur.board_detection.occlusion_ratio - 0.03
                    or nbr.ocr_confidence < 76.0
                    or nbr.ocr_confidence <= cur.ocr_confidence + 3.0
                ):
                    continue
                nbr_lines = [ln.strip() for ln in (nbr.raw_text or "").splitlines() if ln.strip()]
                if len(nbr_lines) <= len(cur_lines):
                    continue
                # Verify same lecture question/board state via shared anchor lines (>= 40%)
                shared = sum(
                    1 for ln in cur_lines
                    if any(SequenceMatcher(None, ln, nl).ratio() >= 0.72 for nl in nbr_lines)
                )
                if shared / float(max(1, len(cur_lines))) < 0.40:
                    continue
                extras = [
                    nl for nl in nbr_lines
                    if all(SequenceMatcher(None, nl, cl).ratio() < 0.72 for cl in cur_lines)
                ]
                if len(extras) > len(best_extra_lines):
                    best_extra_lines = extras
                    best_neighbor = nbr

            if best_neighbor is not None and best_extra_lines:
                base_val = (cur.validated_text or cur.raw_text).rstrip()
                recovered_block = "\n".join(best_extra_lines)
                cur.validated_text = f"{base_val}\n[Recovered from clear frame #{best_neighbor.sequence_number}]:\n{recovered_block}".strip()
                cur.recovered_from_frame_id = best_neighbor.frame_id
                cur.recovery_note = (
                    f"Appended {len(best_extra_lines)} obscured line(s) verified on clearer frame "
                    f"#{best_neighbor.sequence_number} ({best_neighbor.formatted_timestamp})."
                )
                if cur.recovery_note not in cur.review_reasons:
                    cur.review_reasons.append(cur.recovery_note)
