import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from fastapi import HTTPException, status

from app.config import Settings
from app.schemas.frame_schema import (
    CandidateEventTypeEnum,
    ExtractedFrameMetadata,
    ExtractionJobStatusEnum,
    ExtractionJobStatusResponse,
    ExtractionModeEnum,
    ExtractionSummarySchema,
    FrameExtractionRequest,
    normalize_extraction_mode,
)
from app.schemas.video_schema import VideoMetadataResponse, VideoProcessingStatusEnum
from app.services.ffmpeg_service import FFmpegService
from app.services.frame_deduplication_service import FrameDeduplicationService
from app.services.frame_quality_service import FrameQualityMetrics, FrameQualityService
from app.services.frame_sampling_service import FrameSamplingService
from app.services.frame_storage_service import FrameStorageService
from app.services.visual_change_service import PreparedFrameSignature, VisualChangeService
from app.utils.file_utils import resolve_safe_upload_path

logger = logging.getLogger(__name__)


@dataclass
class BufferedFrame:
    source_frame_number: int
    timestamp_seconds: float
    frame_bgr: np.ndarray
    signature: PreparedFrameSignature
    quality: FrameQualityMetrics


class ExtractionCancelledError(Exception):
    """Raised internally when a running extraction is cancelled cooperatively."""


def format_timestamp(seconds: float) -> str:
    safe_sec = max(0.0, seconds)
    hrs = int(safe_sec // 3600)
    mins = int((safe_sec % 3600) // 60)
    secs = safe_sec % 60.0
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:06.3f}"
    return f"{mins:02d}:{secs:06.3f}"


class FrameExtractionService:
    """
    Incremental intelligent frame extraction engine (Phase 4).
    Reads existing uploaded/prepared lecture videos without modifying originals,
    performs adaptive sampling, localized visual change detection, conservative
    duplicate filtering, quality scoring, and pre-transition preservation.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.ffmpeg_service = FFmpegService(settings)
        self.quality_service = FrameQualityService(settings)
        self.visual_service = VisualChangeService(settings)
        self.dedup_service = FrameDeduplicationService(settings, self.visual_service)
        self.sampling_service = FrameSamplingService(settings)
        self.storage_service = FrameStorageService(settings)

    def resolve_source_video(
        self, video_id: str, metadata: VideoMetadataResponse
    ) -> Path:
        """
        Locate the original uploaded video or its Phase 3 prepared copy without creating duplicates.
        Original uploaded video is never modified.
        """
        if metadata.processing_status != VideoProcessingStatusEnum.PREPARATION_COMPLETED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Video '{video_id}' has status '{metadata.processing_status.value}' "
                    "and has not completed Phase 3 preparation yet."
                ),
            )

        original_path = resolve_safe_upload_path(
            self.settings.upload_path, metadata.stored_filename
        )
        if not original_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Original video file '{metadata.stored_filename}' is missing from disk.",
            )

        if metadata.prepared_available:
            prepared_path = (
                self.settings.prepared_path / f"{video_id}_ready.mp4"
            ).resolve()
            if (
                self.settings.prepared_path.resolve() in prepared_path.parents
                and prepared_path.is_file()
            ):
                return prepared_path

        return original_path

    def run_extraction(
        self,
        video_id: str,
        metadata: VideoMetadataResponse,
        request: FrameExtractionRequest,
        run_id: str,
        project_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[ExtractionSummarySchema, list[ExtractedFrameMetadata]]:
        started_at = datetime.now(timezone.utc)
        start_monotonic = time.monotonic()
        mode: ExtractionModeEnum = normalize_extraction_mode(request.mode)
        api_prefix = self.settings.api_v1_prefix.rstrip("/")

        def check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise ExtractionCancelledError("Extraction was cancelled by user request.")
            elapsed = time.monotonic() - start_monotonic
            if elapsed > float(self.settings.frame_processing_timeout_seconds):
                raise TimeoutError(
                    f"Frame extraction exceeded configured timeout of "
                    f"{self.settings.frame_processing_timeout_seconds}s."
                )

        def publish_status(
            job_status: ExtractionJobStatusEnum,
            phase: str,
            progress_percent: int,
            activity: str,
            analyzed_count: int = 0,
            selected_count: int = 0,
            redundant_count: int = 0,
            configured_fps: float | None = None,
            error_detail: str | None = None,
            summary: ExtractionSummarySchema | None = None,
            completed_at: datetime | None = None,
        ) -> None:
            now = datetime.now(timezone.utc)
            is_running = job_status in {
                ExtractionJobStatusEnum.QUEUED,
                ExtractionJobStatusEnum.VALIDATING_VIDEO,
                ExtractionJobStatusEnum.EXTRACTING_FRAMES,
                ExtractionJobStatusEnum.ANALYZING_VISUAL_CHANGES,
                ExtractionJobStatusEnum.FILTERING_DUPLICATES,
                ExtractionJobStatusEnum.EVALUATING_QUALITY,
                ExtractionJobStatusEnum.SAVING_FRAMES,
                ExtractionJobStatusEnum.GENERATING_MANIFEST,
            }
            is_retryable = job_status in {
                ExtractionJobStatusEnum.FAILED,
                ExtractionJobStatusEnum.CANCELLED,
                ExtractionJobStatusEnum.INTERRUPTED,
                ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
            }
            status_obj = ExtractionJobStatusResponse(
                video_id=video_id,
                project_id=project_id,
                extraction_run_id=run_id,
                status=job_status,
                phase=phase,
                progress_percent=max(0, min(100, progress_percent)),
                analyzed_frame_count=analyzed_count,
                selected_frame_count=selected_count,
                redundant_frame_count=redundant_count,
                elapsed_seconds=round(time.monotonic() - start_monotonic, 2),
                current_activity=activity,
                extraction_mode=mode,
                configured_sample_fps=configured_fps,
                started_at=started_at,
                updated_at=now,
                completed_at=completed_at,
                error_detail=error_detail,
                can_cancel=is_running,
                can_retry=is_retryable,
                summary=summary,
            )
            self.storage_service.save_status(status_obj)

        strategy = self.sampling_service.build_strategy(
            mode=mode,
            source_fps=metadata.frame_rate,
            duration_seconds=metadata.duration_seconds,
            custom_sample_fps=request.custom_sample_fps,
        )

        cap: cv2.VideoCapture | None = None
        try:
            check_cancelled()
            publish_status(
                ExtractionJobStatusEnum.VALIDATING_VIDEO,
                "Phase 4 (Validating Video & Storage)",
                5,
                "Verifying source video readability, FFprobe metadata, and disk space...",
                configured_fps=strategy.base_sample_fps,
            )

            self.storage_service.check_disk_space()
            source_path = self.resolve_source_video(video_id, metadata)
            if metadata.prepared_available or metadata.duration_seconds <= 0 or metadata.frame_rate <= 0:
                live_probe = self.ffmpeg_service.extract_and_validate_metadata(source_path)
                duration_val = float(live_probe.duration_seconds)
                fps_val = float(live_probe.frame_rate)
                res_val = live_probe.resolution
            else:
                duration_val = float(metadata.duration_seconds)
                fps_val = float(metadata.frame_rate)
                res_val = metadata.resolution

            cap = cv2.VideoCapture(str(source_path))
            if not cap.isOpened():
                raise RuntimeError(
                    f"OpenCV could not open video file '{source_path.name}'."
                )

            self.storage_service.run_dir(video_id, run_id, create=True)

            duration_sec = max(duration_val, 0.1)
            cap_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            source_fps = (
                cap_fps
                if 0.5 <= cap_fps <= 240.0
                else (fps_val if fps_val > 0.1 else 25.0)
            )

            publish_status(
                ExtractionJobStatusEnum.EXTRACTING_FRAMES,
                "Phase 4 (Adaptive Frame Sampling)",
                10,
                f"Decoding frames incrementally at ~{strategy.base_sample_fps} fps ({mode.value} mode)...",
                configured_fps=strategy.base_sample_fps,
            )

            selected_frames: list[ExtractedFrameMetadata] = []
            recent_anchors: list[tuple[float, str, PreparedFrameSignature]] = []
            last_saved_sig: PreparedFrameSignature | None = None
            last_saved_ts: float = -1e9
            last_saved_frame_num: int = -1
            last_saved_quality: FrameQualityMetrics | None = None
            last_saved_event: CandidateEventTypeEnum | None = None

            analyzed_count = 0
            redundant_count = 0
            low_quality_count = 0
            transition_count = 0
            erasure_count = 0

            max_buffer_len = max(
                4,
                min(
                    12,
                    int(round(strategy.pre_transition_buffer_seconds * strategy.base_sample_fps))
                    + 3,
                ),
            )
            rolling_buffer: deque[BufferedFrame] = deque(maxlen=max_buffer_len)

            next_sample_ts = 0.0
            burst_until_ts = -1.0
            burst_cooldown_until_ts = -1.0
            frame_index = -1
            last_valid_pts = 0.0
            last_decoded_candidate: BufferedFrame | None = None
            prev_decoded_candidate: BufferedFrame | None = None
            pending_best_candidate: BufferedFrame | None = None
            pending_since_ts: float | None = None
            last_status_update_time = time.monotonic()

            def persist_selected_frame(
                candidate: BufferedFrame,
                event_type: CandidateEventTypeEnum,
                reason: str,
                visual_score: float,
                localized_score: float,
                ssim_prev: float | None,
                dup_score: float | None,
            ) -> None:
                nonlocal last_saved_sig, last_saved_ts, last_saved_frame_num
                nonlocal last_saved_quality, last_saved_event, low_quality_count

                seq_num = len(selected_frames) + 1
                frame_id = f"f_{seq_num:05d}_{uuid4().hex[:8]}"

                img_bytes, width, height, img_fmt = (
                    self.storage_service.save_frame_and_thumbnail(
                        video_id=video_id,
                        run_id=run_id,
                        frame_id=frame_id,
                        frame_bgr=candidate.frame_bgr,
                        output_format=request.output_format,
                    )
                )

                if candidate.quality.is_low_quality:
                    low_quality_count += 1

                frame_meta = ExtractedFrameMetadata(
                    frame_id=frame_id,
                    video_id=video_id,
                    project_id=project_id,
                    extraction_run_id=run_id,
                    sequence_number=seq_num,
                    source_frame_number=candidate.source_frame_number,
                    timestamp_seconds=round(candidate.timestamp_seconds, 3),
                    formatted_timestamp=format_timestamp(candidate.timestamp_seconds),
                    width=width,
                    height=height,
                    image_format=img_fmt,
                    image_size_bytes=img_bytes,
                    image_url=f"{api_prefix}/video/{video_id}/frames/{frame_id}/image?run_id={run_id}",
                    thumbnail_url=f"{api_prefix}/video/{video_id}/frames/{frame_id}/thumbnail?run_id={run_id}",
                    sharpness_score=candidate.quality.sharpness_score,
                    brightness_score=candidate.quality.brightness_score,
                    contrast_score=candidate.quality.contrast_score,
                    exposure_status=candidate.quality.exposure_status,
                    visual_change_score=visual_score,
                    localized_change_score=localized_score,
                    ssim_with_previous=ssim_prev,
                    duplicate_similarity_score=dup_score,
                    selection_reason=reason,
                    candidate_event_type=event_type,
                    quality_warning=candidate.quality.quality_warning,
                    is_low_quality=candidate.quality.is_low_quality,
                    extraction_timestamp=datetime.now(timezone.utc),
                )
                selected_frames.append(frame_meta)
                last_saved_sig = candidate.signature
                last_saved_ts = candidate.timestamp_seconds
                last_saved_frame_num = candidate.source_frame_number
                last_saved_quality = candidate.quality
                last_saved_event = event_type
                recent_anchors.append(
                    (
                        candidate.timestamp_seconds,
                        self.dedup_service.frame_digest(candidate.signature),
                        candidate.signature,
                    )
                )
                if len(recent_anchors) > 12:
                    del recent_anchors[:-12]

            while True:
                check_cancelled()
                grabbed = cap.grab()
                if not grabbed:
                    break
                frame_index += 1

                raw_pts_ms = float(cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
                if raw_pts_ms > 0.0 and (raw_pts_ms / 1000.0) >= last_valid_pts:
                    pts_sec = raw_pts_ms / 1000.0
                elif frame_index == 0:
                    pts_sec = 0.0
                else:
                    pts_sec = max(last_valid_pts + (1.0 / source_fps), frame_index / source_fps)
                last_valid_pts = pts_sec

                in_burst = pts_sec <= burst_until_ts
                current_interval = (
                    strategy.burst_interval_seconds
                    if in_burst
                    else strategy.base_interval_seconds
                )

                if frame_index > 0 and pts_sec + 1e-4 < next_sample_ts:
                    continue

                ok, frame_bgr = cap.retrieve()
                if not ok or frame_bgr is None or frame_bgr.size == 0:
                    continue

                next_sample_ts = pts_sec + current_interval
                analyzed_count += 1

                signature = self.visual_service.build_signature(frame_bgr)
                quality = self.quality_service.evaluate_frame(frame_bgr)
                candidate = BufferedFrame(
                    source_frame_number=frame_index,
                    timestamp_seconds=pts_sec,
                    frame_bgr=frame_bgr,
                    signature=signature,
                    quality=quality,
                )
                last_decoded_candidate = candidate

                if last_saved_sig is None:
                    persist_selected_frame(
                        candidate=candidate,
                        event_type=CandidateEventTypeEnum.INITIAL_FRAME,
                        reason="Initial lecture frame captured as starting visual reference.",
                        visual_score=1.0,
                        localized_score=1.0,
                        ssim_prev=None,
                        dup_score=None,
                    )
                    prev_decoded_candidate = candidate
                    rolling_buffer.append(candidate)
                    continue

                change = self.visual_service.compare(
                    prev_sig=last_saved_sig,
                    curr_sig=signature,
                    sensitivity_multiplier=strategy.sensitivity_multiplier,
                    preserve_intermediate_steps=request.preserve_intermediate_steps,
                )

                dup_check = self.dedup_service.check_duplicate(
                    candidate_sig=signature,
                    recent_anchors=recent_anchors,
                    metrics_with_last=change,
                    conservative_mode=request.conservative_duplicate_filtering,
                    candidate_timestamp=pts_sec,
                )

                is_major_transition = change.candidate_event_type in {
                    CandidateEventTypeEnum.SCENE_TRANSITION,
                    CandidateEventTypeEnum.POSSIBLE_ERASURE,
                }
                is_possible_erasure = (
                    change.candidate_event_type == CandidateEventTypeEnum.POSSIBLE_ERASURE
                )

                step_motion_ratio = (
                    self.visual_service.quick_step_motion_ratio(
                        prev_decoded_candidate.signature, signature
                    )
                    if prev_decoded_candidate is not None
                    else 0.0
                )
                stabilize_active = (
                    self.settings.frame_motion_stabilize_enabled
                    and mode
                    in {ExtractionModeEnum.BALANCED, ExtractionModeEnum.HIGH_QUALITY}
                    and not is_major_transition
                )

                is_dup_candidate = False if is_major_transition else dup_check.is_duplicate
                if change.is_meaningful_change and not is_dup_candidate:
                    # Only enter burst sampling around major transitions or substantial changes,
                    # with a cooldown so Balanced (2 FPS) does not lock permanently in burst mode.
                    strong_trigger = is_major_transition or change.combined_change_score >= 0.14
                    if strong_trigger and (
                        is_major_transition or pts_sec >= burst_cooldown_until_ts
                    ):
                        burst_until_ts = max(
                            burst_until_ts, pts_sec + strategy.burst_window_seconds
                        )
                        burst_cooldown_until_ts = (
                            burst_until_ts + strategy.burst_cooldown_seconds
                        )

                    # Motion-stabilization coalescing: hold continuous hand/teacher motion briefly until settled
                    commit_candidate = candidate
                    commit_change = change
                    commit_dup = dup_check
                    defer_for_motion = False

                    if stabilize_active and step_motion_ratio >= self.settings.frame_motion_step_threshold:
                        if pending_since_ts is None:
                            pending_since_ts = pts_sec
                            pending_best_candidate = candidate
                        else:
                            if pending_best_candidate is None or (
                                (not quality.is_low_quality and pending_best_candidate.quality.is_low_quality)
                                or (
                                    quality.is_low_quality == pending_best_candidate.quality.is_low_quality
                                    and quality.sharpness_score >= pending_best_candidate.quality.sharpness_score
                                )
                            ):
                                pending_best_candidate = candidate

                        if (pts_sec - pending_since_ts) < strategy.motion_max_wait_seconds:
                            defer_for_motion = True
                        elif pending_best_candidate is not None and pending_best_candidate is not candidate:
                            commit_candidate = pending_best_candidate
                            commit_change = self.visual_service.compare(
                                prev_sig=last_saved_sig,
                                curr_sig=commit_candidate.signature,
                                sensitivity_multiplier=strategy.sensitivity_multiplier,
                                preserve_intermediate_steps=request.preserve_intermediate_steps,
                            )
                            commit_dup = self.dedup_service.check_duplicate(
                                candidate_sig=commit_candidate.signature,
                                recent_anchors=recent_anchors,
                                metrics_with_last=commit_change,
                                conservative_mode=request.conservative_duplicate_filtering,
                                candidate_timestamp=commit_candidate.timestamp_seconds,
                            )

                    if defer_for_motion:
                        redundant_count += 1
                    elif not commit_change.is_meaningful_change or commit_dup.is_duplicate:
                        pending_best_candidate = None
                        pending_since_ts = None
                        redundant_count += 1
                    else:
                        pending_best_candidate = None
                        pending_since_ts = None

                        if is_major_transition:
                            transition_count += 1
                            if is_possible_erasure:
                                erasure_count += 1

                            if request.preserve_pre_erasure_frames and len(rolling_buffer) >= 1:
                                pre_candidates = [
                                    b
                                    for b in rolling_buffer
                                    if b.source_frame_number > last_saved_frame_num
                                    and b.timestamp_seconds < pts_sec
                                    and (pts_sec - b.timestamp_seconds)
                                    <= strategy.pre_transition_buffer_seconds
                                ]
                                if pre_candidates:
                                    best_pre = max(
                                        pre_candidates,
                                        key=lambda b: (
                                            0 if b.quality.is_low_quality else 1,
                                            b.quality.sharpness_score,
                                            b.timestamp_seconds,
                                        ),
                                    )
                                    pre_change = self.visual_service.compare(
                                        prev_sig=last_saved_sig,
                                        curr_sig=best_pre.signature,
                                        sensitivity_multiplier=strategy.sensitivity_multiplier,
                                        preserve_intermediate_steps=True,
                                    )
                                    pre_dup = self.dedup_service.check_duplicate(
                                        candidate_sig=best_pre.signature,
                                        recent_anchors=recent_anchors,
                                        metrics_with_last=pre_change,
                                        conservative_mode=True,
                                        candidate_timestamp=best_pre.timestamp_seconds,
                                    )
                                    if not pre_dup.is_duplicate:
                                        persist_selected_frame(
                                            candidate=best_pre,
                                            event_type=CandidateEventTypeEnum.PRE_TRANSITION,
                                            reason=(
                                                "Pre-transition buffer frame preserved right before "
                                                f"{commit_change.candidate_event_type.value} at {format_timestamp(pts_sec)}."
                                            ),
                                            visual_score=pre_change.combined_change_score,
                                            localized_score=pre_change.localized_change_score,
                                            ssim_prev=pre_change.ssim_score,
                                            dup_score=pre_dup.similarity_score,
                                        )
                                        commit_change = self.visual_service.compare(
                                            prev_sig=last_saved_sig,
                                            curr_sig=commit_candidate.signature,
                                            sensitivity_multiplier=strategy.sensitivity_multiplier,
                                            preserve_intermediate_steps=request.preserve_intermediate_steps,
                                        )

                        event_type = commit_change.candidate_event_type
                        reason = commit_change.selection_reason
                        if (
                            last_saved_event
                            in {
                                CandidateEventTypeEnum.SCENE_TRANSITION,
                                CandidateEventTypeEnum.POSSIBLE_ERASURE,
                            }
                            and (commit_candidate.timestamp_seconds - last_saved_ts) <= 2.0
                            and not is_major_transition
                        ):
                            event_type = CandidateEventTypeEnum.POST_TRANSITION
                            reason = f"Post-transition stabilization candidate: {commit_change.selection_reason}"

                        persist_selected_frame(
                            candidate=commit_candidate,
                            event_type=event_type,
                            reason=reason,
                            visual_score=commit_change.combined_change_score,
                            localized_score=commit_change.localized_change_score,
                            ssim_prev=commit_change.ssim_score,
                            dup_score=commit_dup.similarity_score,
                        )

                elif (pts_sec - last_saved_ts) >= (
                    strategy.periodic_checkpoint_seconds * (2.0 if duration_sec > 900.0 else 1.0)
                ):
                    pending_best_candidate = None
                    pending_since_ts = None
                    persist_selected_frame(
                        candidate=candidate,
                        event_type=CandidateEventTypeEnum.PERIODIC_CHECKPOINT,
                        reason=(
                            f"Periodic timeline checkpoint ({strategy.periodic_checkpoint_seconds:.0f}s interval) "
                            "for chronological continuity."
                        ),
                        visual_score=change.combined_change_score,
                        localized_score=change.localized_change_score,
                        ssim_prev=change.ssim_score,
                        dup_score=dup_check.similarity_score,
                    )
                else:
                    pending_best_candidate = None
                    pending_since_ts = None
                    if (
                        last_saved_quality is not None
                        and last_saved_quality.is_low_quality
                        and not quality.is_low_quality
                        and (pts_sec - last_saved_ts) <= 1.5
                        and dup_check.similarity_score >= 0.96
                        and quality.sharpness_score > last_saved_quality.sharpness_score * 1.25
                    ):
                        persist_selected_frame(
                            candidate=candidate,
                            event_type=CandidateEventTypeEnum.VISUAL_CHANGE,
                            reason=(
                                "Clearer nearby frame captured following a low-sharpness frame "
                                f"(Laplacian {last_saved_quality.sharpness_score:.1f} -> {quality.sharpness_score:.1f})."
                            ),
                            visual_score=change.combined_change_score,
                            localized_score=change.localized_change_score,
                            ssim_prev=change.ssim_score,
                            dup_score=dup_check.similarity_score,
                        )
                    else:
                        redundant_count += 1

                prev_decoded_candidate = candidate
                rolling_buffer.append(candidate)

                now_mono = time.monotonic()
                if now_mono - last_status_update_time >= 0.9 or analyzed_count % 15 == 0:
                    last_status_update_time = now_mono
                    pct = 10 + int(min(82.0, (pts_sec / duration_sec) * 82.0))
                    publish_status(
                        ExtractionJobStatusEnum.ANALYZING_VISUAL_CHANGES,
                        "Phase 4 (Analyzing Visual Changes & Quality)",
                        pct,
                        f"Analyzed {analyzed_count} frames ({format_timestamp(pts_sec)} / {format_timestamp(duration_sec)}); selected {len(selected_frames)} frames...",
                        analyzed_count=analyzed_count,
                        selected_count=len(selected_frames),
                        redundant_count=redundant_count,
                        configured_fps=strategy.base_sample_fps,
                    )

            check_cancelled()

            if (
                last_decoded_candidate is not None
                and last_saved_sig is not None
                and last_decoded_candidate.source_frame_number > last_saved_frame_num
            ):
                final_change = self.visual_service.compare(
                    prev_sig=last_saved_sig,
                    curr_sig=last_decoded_candidate.signature,
                    sensitivity_multiplier=strategy.sensitivity_multiplier,
                    preserve_intermediate_steps=request.preserve_intermediate_steps,
                )
                final_dup = self.dedup_service.check_duplicate(
                    candidate_sig=last_decoded_candidate.signature,
                    recent_anchors=recent_anchors,
                    metrics_with_last=final_change,
                    conservative_mode=True,
                    candidate_timestamp=last_decoded_candidate.timestamp_seconds,
                )
                if final_change.is_meaningful_change or not final_dup.is_duplicate:
                    persist_selected_frame(
                        candidate=last_decoded_candidate,
                        event_type=CandidateEventTypeEnum.FINAL_FRAME,
                        reason="Final lecture frame preserved at end of video.",
                        visual_score=final_change.combined_change_score,
                        localized_score=final_change.localized_change_score,
                        ssim_prev=final_change.ssim_score,
                        dup_score=final_dup.similarity_score,
                    )

            if analyzed_count == 0 or len(selected_frames) == 0:
                raise RuntimeError("Video contained no decodable video frames.")

            publish_status(
                ExtractionJobStatusEnum.GENERATING_MANIFEST,
                "Phase 4 (Writing Frame Manifest)",
                96,
                f"Persisting chronological manifest for {len(selected_frames)} selected frames...",
                analyzed_count=analyzed_count,
                selected_count=len(selected_frames),
                redundant_count=redundant_count,
                configured_fps=strategy.base_sample_fps,
            )

            completed_at = datetime.now(timezone.utc)
            total_duration = round(time.monotonic() - start_monotonic, 2)
            storage_bytes = self.storage_service.compute_run_storage_bytes(video_id, run_id)

            summary = ExtractionSummarySchema(
                video_id=video_id,
                project_id=project_id,
                extraction_run_id=run_id,
                original_duration_seconds=round(duration_val, 3),
                original_resolution=res_val,
                original_frame_rate=round(fps_val, 3),
                extraction_mode=mode,
                configured_sample_fps=strategy.base_sample_fps,
                output_format=request.output_format,
                analyzed_frame_count=analyzed_count,
                selected_frame_count=len(selected_frames),
                redundant_frame_count=redundant_count,
                low_quality_candidate_count=low_quality_count,
                potential_transition_count=transition_count,
                possible_erasure_count=erasure_count,
                total_extraction_duration_seconds=total_duration,
                generated_storage_bytes=storage_bytes,
                processing_status=ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
                started_at=started_at,
                completed_at=completed_at,
            )

            self.storage_service.save_manifest(
                video_id=video_id,
                run_id=run_id,
                summary=summary,
                frames=selected_frames,
            )
            self.storage_service.seed_review_selections_for_run(
                video_id=video_id,
                run_id=run_id,
                frames=selected_frames,
            )
            summary.generated_storage_bytes = self.storage_service.compute_run_storage_bytes(
                video_id, run_id
            )
            self.storage_service.save_manifest(
                video_id=video_id,
                run_id=run_id,
                summary=summary,
                frames=selected_frames,
            )

            publish_status(
                ExtractionJobStatusEnum.EXTRACTION_COMPLETED,
                "Phase 4 (Frame Extraction Completed)",
                100,
                (
                    f"Extracted {len(selected_frames)} chronological frames from "
                    f"{analyzed_count} analyzed frames ({redundant_count} duplicates skipped)."
                ),
                analyzed_count=analyzed_count,
                selected_count=len(selected_frames),
                redundant_count=redundant_count,
                configured_fps=strategy.base_sample_fps,
                summary=summary,
                completed_at=completed_at,
            )

            should_auto_ocr = (
                request.auto_run_ocr
                if request.auto_run_ocr is not None
                else self.settings.ocr_auto_run_after_extraction
            )
            vision_fast_path_started = False
            if self.settings.vision_provider_configured:
                try:
                    import json as _json

                    meta_p = resolve_safe_upload_path(
                        self.settings.upload_path, f"{video_id}.meta.json"
                    )
                    if meta_p.is_file():
                        meta_rec = _json.loads(meta_p.read_text(encoding="utf-8"))
                        if bool(meta_rec.get("auto_generate_pdf", False)):
                            from app.schemas.notes_schema import PDFGenerationRequest
                            from app.schemas.video_schema import OutputModeEnum
                            from app.services.notes_job_service import NotesJobService

                            raw_mode = str(
                                meta_rec.get("output_mode")
                                or self.settings.notes_default_pdf_mode
                                or "board-exact"
                            ).lower()
                            try:
                                out_mode = OutputModeEnum(raw_mode)
                            except ValueError:
                                out_mode = OutputModeEnum.BOARD_EXACT

                            NotesJobService(self.settings).start_pdf_generation(
                                video_id,
                                PDFGenerationRequest(
                                    output_mode=out_mode,
                                    project_id=project_id,
                                ),
                            )
                            vision_fast_path_started = True
                            logger.info(
                                "Vision AI fast-path started directly for video %s (skipped slow Tesseract OCR).",
                                video_id,
                            )
                except Exception as exc:
                    logger.warning(
                        "Vision AI direct fast-path skipped for video %s; falling back to OCR: %s",
                        video_id,
                        exc,
                    )

            if should_auto_ocr and not vision_fast_path_started:
                try:
                    from app.schemas.ocr_schema import OCRScopeEnum, OCRStartRequest
                    from app.services.ocr_job_service import OCRJobService

                    OCRJobService(self.settings).start_ocr(
                        video_id=video_id,
                        request=OCRStartRequest(
                            scope=OCRScopeEnum.ALL,
                            force_reprocess=False,
                            project_id=project_id,
                        ),
                    )
                except Exception as exc:
                    logger.warning(
                        "Automatic post-extraction OCR skipped for video %s: %s",
                        video_id,
                        exc,
                    )

            return summary, selected_frames

        except ExtractionCancelledError as exc:
            logger.info("Frame extraction cancelled for video %s run %s", video_id, run_id)
            self.storage_service.cleanup_run_artifacts(video_id, run_id)
            publish_status(
                ExtractionJobStatusEnum.CANCELLED,
                "Phase 4 (Extraction Cancelled)",
                0,
                "Frame extraction cancelled by user; partial artifacts cleaned up.",
                configured_fps=strategy.base_sample_fps,
                error_detail=str(exc),
                completed_at=datetime.now(timezone.utc),
            )
            raise
        except Exception as exc:
            logger.exception(
                "Frame extraction failed for video %s run %s: %s", video_id, run_id, exc
            )
            self.storage_service.cleanup_run_artifacts(video_id, run_id)
            publish_status(
                ExtractionJobStatusEnum.FAILED,
                "Phase 4 (Extraction Failed)",
                0,
                f"Frame extraction failed: {exc}",
                configured_fps=strategy.base_sample_fps,
                error_detail=str(exc),
                completed_at=datetime.now(timezone.utc),
            )
            raise
        finally:
            if cap is not None:
                cap.release()
