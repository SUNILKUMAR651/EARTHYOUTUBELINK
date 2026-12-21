import json
import os
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from fastapi import HTTPException, status

from app.config import Settings
from app.schemas.frame_schema import (
    ExtractedFrameMetadata,
    ExtractionJobStatusEnum,
    ExtractionJobStatusResponse,
    ExtractionSummarySchema,
    FrameOverviewStatsResponse,
    FrameReviewSelectionSchema,
)
from app.utils.file_utils import validate_video_id

SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_JSON_IO_LOCK = threading.RLock()


class FrameStorageService:
    """Secure, atomic filesystem storage for extracted frames, thumbnails, manifests, job status, and review selections."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_dir = self.settings.frames_path

    @staticmethod
    def validate_run_id(run_id: str) -> str:
        if not SAFE_ID_PATTERN.match(run_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid extraction_run_id format.",
            )
        return run_id

    @staticmethod
    def validate_frame_id(frame_id: str) -> str:
        if not SAFE_ID_PATTERN.match(frame_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid frame_id format.",
            )
        return frame_id

    def _resolve_inside_base(self, *parts: str) -> Path:
        base_resolved = self.base_dir.resolve()
        target = (base_resolved / Path(*parts)).resolve()
        if target != base_resolved and base_resolved not in target.parents:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsafe frame storage path detected.",
            )
        return target

    def video_dir(self, video_id: str) -> Path:
        safe_vid = validate_video_id(video_id)
        path = self._resolve_inside_base(safe_vid)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def run_dir(self, video_id: str, run_id: str, create: bool = True) -> Path:
        safe_vid = validate_video_id(video_id)
        safe_run = self.validate_run_id(run_id)
        path = self._resolve_inside_base(safe_vid, safe_run)
        if create:
            (path / "originals").mkdir(parents=True, exist_ok=True)
            (path / "thumbnails").mkdir(parents=True, exist_ok=True)
        return path

    def status_path(self, video_id: str) -> Path:
        safe_vid = validate_video_id(video_id)
        return self._resolve_inside_base(safe_vid, "status.json")

    def review_path(self, video_id: str) -> Path:
        safe_vid = validate_video_id(video_id)
        return self._resolve_inside_base(safe_vid, "review_selections.json")

    @staticmethod
    def atomic_write_json(target: Path, payload: dict) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(payload, indent=2)
        with _JSON_IO_LOCK:
            tmp_path = target.with_name(f"{target.name}.{uuid4().hex[:8]}.tmp")
            tmp_path.write_text(encoded, encoding="utf-8")
            for attempt in range(6):
                try:
                    os.replace(tmp_path, target)
                    return
                except PermissionError:
                    if attempt == 5:
                        # Fallback direct write if Windows indexer/AV holds transient replace lock
                        target.write_text(encoded, encoding="utf-8")
                        tmp_path.unlink(missing_ok=True)
                        return
                    time.sleep(0.02 * (attempt + 1))

    def check_disk_space(self) -> None:
        min_bytes = int(self.settings.frame_min_free_disk_mb) * 1024 * 1024
        free_bytes = shutil.disk_usage(self.base_dir).free
        if free_bytes < min_bytes:
            free_mb = free_bytes // (1024 * 1024)
            raise RuntimeError(
                f"Insufficient disk space for frame extraction ({free_mb} MB free, "
                f"minimum required {self.settings.frame_min_free_disk_mb} MB)."
            )

    def save_frame_and_thumbnail(
        self,
        video_id: str,
        run_id: str,
        frame_id: str,
        frame_bgr: np.ndarray,
        output_format: str = "png",
    ) -> tuple[int, int, int, str]:
        safe_fmt = "jpg" if output_format.lower() in {"jpg", "jpeg"} else "png"
        safe_fid = self.validate_frame_id(frame_id)
        run_path = self.run_dir(video_id, run_id, create=True)

        orig_path = (run_path / "originals" / f"{safe_fid}.{safe_fmt}").resolve()
        thumb_path = (run_path / "thumbnails" / f"{safe_fid}.jpg").resolve()

        # Verify path containment
        if run_path.resolve() not in orig_path.parents or run_path.resolve() not in thumb_path.parents:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid frame output path.",
            )

        height, width = frame_bgr.shape[:2]

        if safe_fmt == "png":
            png_comp = max(0, min(9, int(self.settings.frame_png_compression)))
            ok = cv2.imwrite(str(orig_path), frame_bgr, [cv2.IMWRITE_PNG_COMPRESSION, png_comp])
        else:
            ok = cv2.imwrite(
                str(orig_path),
                frame_bgr,
                [cv2.IMWRITE_JPEG_QUALITY, int(self.settings.frame_jpeg_quality)],
            )

        if not ok or not orig_path.exists():
            raise RuntimeError(f"Failed to write extracted frame image '{safe_fid}.{safe_fmt}'.")

        thumb_w = max(120, int(self.settings.frame_thumbnail_width))
        if width > thumb_w:
            scale = thumb_w / float(width)
            thumb_h = max(1, int(round(height * scale)))
            thumb_img = cv2.resize(frame_bgr, (thumb_w, thumb_h), interpolation=cv2.INTER_AREA)
        else:
            thumb_img = frame_bgr

        thumb_ok = cv2.imwrite(str(thumb_path), thumb_img, [cv2.IMWRITE_JPEG_QUALITY, 82])
        if not thumb_ok or not thumb_path.exists():
            raise RuntimeError(f"Failed to write thumbnail image '{safe_fid}.jpg'.")

        return orig_path.stat().st_size, width, height, safe_fmt

    def compute_run_storage_bytes(self, video_id: str, run_id: str) -> int:
        run_path = self.run_dir(video_id, run_id, create=False)
        if not run_path.exists():
            return 0
        total = 0
        for p in run_path.rglob("*"):
            if p.is_file():
                total += p.stat().st_size
        return total

    def save_status(self, status_obj: ExtractionJobStatusResponse) -> None:
        target = self.status_path(status_obj.video_id)
        payload = status_obj.model_dump(mode="json")
        self.atomic_write_json(target, payload)
        from app.db.job_tracker import sync_processing_job

        sync_processing_job(
            self.settings,
            job_id=status_obj.extraction_run_id or f"frames_{status_obj.video_id}",
            job_type="frame_extraction",
            video_id=status_obj.video_id,
            status_val=status_obj.status.value,
            progress_percent=status_obj.progress_percent,
            stage_label=status_obj.current_activity or status_obj.status.value,
            error_message=status_obj.error_detail,
            payload=payload,
        )

    def load_status(self, video_id: str) -> ExtractionJobStatusResponse | None:
        target = self.status_path(video_id)
        if not target.exists():
            return None
        for attempt in range(2):
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
                return ExtractionJobStatusResponse.model_validate(raw)
            except PermissionError:
                if attempt == 0:
                    time.sleep(0.02)
                    continue
                return None
            except Exception:
                return None
        return None

    def save_manifest(
        self,
        video_id: str,
        run_id: str,
        summary: ExtractionSummarySchema,
        frames: list[ExtractedFrameMetadata],
    ) -> None:
        run_path = self.run_dir(video_id, run_id, create=True)
        manifest_path = run_path / "manifest.json"
        payload = {
            "video_id": video_id,
            "extraction_run_id": run_id,
            "summary": summary.model_dump(mode="json"),
            "frames": [f.model_dump(mode="json") for f in frames],
        }
        self.atomic_write_json(manifest_path, payload)

    def get_latest_completed_run_id(self, video_id: str) -> str | None:
        status_obj = self.load_status(video_id)
        if (
            status_obj
            and status_obj.extraction_run_id
            and status_obj.status == ExtractionJobStatusEnum.EXTRACTION_COMPLETED
        ):
            manifest = self.run_dir(video_id, status_obj.extraction_run_id, create=False) / "manifest.json"
            if manifest.exists():
                return status_obj.extraction_run_id

        v_dir = self._resolve_inside_base(validate_video_id(video_id))
        if not v_dir.exists():
            return None

        candidates: list[tuple[float, str]] = []
        for sub in v_dir.iterdir():
            if sub.is_dir():
                manifest = sub / "manifest.json"
                if manifest.exists():
                    candidates.append((manifest.stat().st_mtime, sub.name))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][1]

    def load_manifest(
        self, video_id: str, run_id: str | None = None
    ) -> tuple[ExtractionSummarySchema | None, list[ExtractedFrameMetadata]]:
        target_run = run_id or self.get_latest_completed_run_id(video_id)
        if not target_run:
            return None, []
        manifest_path = self.run_dir(video_id, target_run, create=False) / "manifest.json"
        if not manifest_path.exists():
            return None, []
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        summary = ExtractionSummarySchema.model_validate(raw["summary"])
        frames = [ExtractedFrameMetadata.model_validate(item) for item in raw.get("frames", [])]
        return summary, frames

    def resolve_frame_file_path(
        self,
        video_id: str,
        run_id: str,
        frame_id: str,
        image_format: str = "png",
        kind: str = "original",
    ) -> tuple[Path, str]:
        """Fast path resolver that avoids reloading/validating the full manifest.json per frame."""
        safe_fid = self.validate_frame_id(frame_id)
        run_path = self.run_dir(video_id, run_id, create=False)
        if kind == "thumbnail":
            img_path = (run_path / "thumbnails" / f"{safe_fid}.jpg").resolve()
            media_type = "image/jpeg"
        else:
            ext = "jpg" if (image_format or "png").lower() in {"jpg", "jpeg"} else "png"
            img_path = (run_path / "originals" / f"{safe_fid}.{ext}").resolve()
            media_type = "image/jpeg" if ext == "jpg" else "image/png"
        if run_path.resolve() not in img_path.parents or not img_path.is_file():
            return self.resolve_frame_image_path(video_id, frame_id, kind=kind, run_id=run_id)
        return img_path, media_type

    def resolve_frame_image_path(
        self, video_id: str, frame_id: str, kind: str = "original", run_id: str | None = None
    ) -> tuple[Path, str]:
        safe_fid = self.validate_frame_id(frame_id)
        summary, frames = self.load_manifest(video_id, run_id=run_id)
        if not summary:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No extracted frames manifest found for video '{video_id}'.",
            )

        match = next((f for f in frames if f.frame_id == safe_fid), None)
        if not match:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Frame '{safe_fid}' was not found for video '{video_id}'.",
            )

        run_path = self.run_dir(video_id, summary.extraction_run_id, create=False)
        if kind == "thumbnail":
            img_path = (run_path / "thumbnails" / f"{safe_fid}.jpg").resolve()
            media_type = "image/jpeg"
        else:
            ext = "jpg" if match.image_format.lower() in {"jpg", "jpeg"} else "png"
            img_path = (run_path / "originals" / f"{safe_fid}.{ext}").resolve()
            media_type = "image/jpeg" if ext == "jpg" else "image/png"

        if run_path.resolve() not in img_path.parents or not img_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Frame image file for '{safe_fid}' is unavailable on disk.",
            )

        return img_path, media_type

    def cleanup_run_artifacts(self, video_id: str, run_id: str) -> None:
        """Safely remove partial/failed extraction run directory without ever touching uploaded videos."""
        try:
            run_path = self.run_dir(video_id, run_id, create=False)
            if run_path.exists() and run_path.is_dir():
                shutil.rmtree(run_path, ignore_errors=True)
        except Exception:
            pass

    def load_review_selections(self, video_id: str) -> FrameReviewSelectionSchema:
        safe_vid = validate_video_id(video_id)
        path = self.review_path(safe_vid)
        latest_run = self.get_latest_completed_run_id(safe_vid)
        if not path.exists():
            _, frames = (
                self.load_manifest(safe_vid, run_id=latest_run)
                if latest_run
                else (None, [])
            )
            return FrameReviewSelectionSchema(
                video_id=safe_vid,
                extraction_run_id=latest_run,
                needs_review_frame_ids=[f.frame_id for f in frames if f.is_low_quality],
            )
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            obj = FrameReviewSelectionSchema.model_validate(raw)
            if not obj.extraction_run_id:
                obj.extraction_run_id = latest_run
            return obj
        except Exception:
            return FrameReviewSelectionSchema(
                video_id=safe_vid,
                extraction_run_id=latest_run,
            )

    def save_review_selections(
        self,
        video_id: str,
        selected_frame_ids: list[str],
        important_frame_ids: list[str],
        needs_review_frame_ids: list[str],
    ) -> FrameReviewSelectionSchema:
        safe_vid = validate_video_id(video_id)
        summary, frames = self.load_manifest(safe_vid)
        valid_ids = {f.frame_id for f in frames}

        def _filter_unique(items: list[str]) -> list[str]:
            seen: set[str] = set()
            out: list[str] = []
            for fid in items:
                if fid in valid_ids and fid not in seen:
                    seen.add(fid)
                    out.append(fid)
            return out

        payload = FrameReviewSelectionSchema(
            video_id=safe_vid,
            extraction_run_id=summary.extraction_run_id if summary else None,
            selected_frame_ids=_filter_unique(selected_frame_ids),
            important_frame_ids=_filter_unique(important_frame_ids),
            needs_review_frame_ids=_filter_unique(needs_review_frame_ids),
            updated_at=datetime.now(timezone.utc),
        )
        self.atomic_write_json(self.review_path(safe_vid), payload.model_dump(mode="json"))
        return payload

    def seed_review_selections_for_run(
        self, video_id: str, run_id: str, frames: list[ExtractedFrameMetadata]
    ) -> FrameReviewSelectionSchema:
        """Seed initial review flags from low-quality candidates when a new extraction run finishes."""
        safe_vid = validate_video_id(video_id)
        existing = self.load_review_selections(safe_vid)
        if self.review_path(safe_vid).exists() and existing.extraction_run_id == run_id:
            return existing
        low_q_ids = [f.frame_id for f in frames if f.is_low_quality]
        return self.save_review_selections(
            video_id=safe_vid,
            selected_frame_ids=[],
            important_frame_ids=[],
            needs_review_frame_ids=low_q_ids,
        )

    def compute_overview_stats(
        self,
        active_running_video_ids: set[str],
        allowed_video_ids: set[str] | None = None,
    ) -> FrameOverviewStatsResponse:
        videos_prepared = 0
        for meta_file in self.settings.upload_path.glob("*.meta.json"):
            try:
                raw = json.loads(meta_file.read_text(encoding="utf-8"))
                vid_meta = str(raw.get("video_id") or "")
                if allowed_video_ids is not None and vid_meta not in allowed_video_ids:
                    continue
                if raw.get("processing_status") == "preparation_completed":
                    videos_prepared += 1
            except Exception:
                continue

        videos_with_frames = 0
        total_selected_frames = 0
        frames_requiring_review = 0
        failed_jobs = 0
        running_jobs = 0

        if self.base_dir.exists():
            for v_dir in self.base_dir.iterdir():
                if not v_dir.is_dir():
                    continue
                vid = v_dir.name
                if allowed_video_ids is not None and vid not in allowed_video_ids:
                    continue
                status_obj = self.load_status(vid)
                if status_obj:
                    if vid in active_running_video_ids or status_obj.status in {
                        ExtractionJobStatusEnum.QUEUED,
                        ExtractionJobStatusEnum.VALIDATING_VIDEO,
                        ExtractionJobStatusEnum.EXTRACTING_FRAMES,
                        ExtractionJobStatusEnum.ANALYZING_VISUAL_CHANGES,
                        ExtractionJobStatusEnum.FILTERING_DUPLICATES,
                        ExtractionJobStatusEnum.EVALUATING_QUALITY,
                        ExtractionJobStatusEnum.SAVING_FRAMES,
                        ExtractionJobStatusEnum.GENERATING_MANIFEST,
                    }:
                        if vid in active_running_video_ids:
                            running_jobs += 1
                    elif status_obj.status == ExtractionJobStatusEnum.FAILED:
                        failed_jobs += 1

                summary, frames = self.load_manifest(vid)
                if summary and frames:
                    videos_with_frames += 1
                    total_selected_frames += len(frames)
                    review_sel = self.load_review_selections(vid)
                    if (
                        self.review_path(vid).exists()
                        and review_sel.extraction_run_id == summary.extraction_run_id
                    ):
                        frames_requiring_review += len(review_sel.needs_review_frame_ids)
                    else:
                        flagged_ids = {f.frame_id for f in frames if f.is_low_quality}
                        flagged_ids.update(review_sel.needs_review_frame_ids)
                        frames_requiring_review += len(flagged_ids)

        return FrameOverviewStatsResponse(
            videos_prepared=videos_prepared,
            videos_with_extracted_frames=videos_with_frames,
            extraction_jobs_running=running_jobs,
            total_selected_frames=total_selected_frames,
            frames_requiring_review=frames_requiring_review,
            failed_extraction_jobs=failed_jobs,
        )
