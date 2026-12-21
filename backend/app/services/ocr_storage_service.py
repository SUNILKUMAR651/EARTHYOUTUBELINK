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
from app.schemas.ocr_schema import (
    BoardRegionSchema,
    FrameOCRResult,
    FrameOCRStatusEnum,
    OCRJobStatusEnum,
    OCRJobStatusResponse,
    OCROverviewStatsResponse,
    OCRSummarySchema,
)
from app.services.frame_storage_service import FrameStorageService
from app.utils.file_utils import validate_video_id

SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_OCR_JSON_LOCK = threading.RLock()


class OCRStorageService:
    """
    Persistent atomic filesystem storage for Phase 5 OCR jobs, results,
    processed board images, manual board regions, and review flags.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_dir = self.settings.ocr_path

    @staticmethod
    def validate_id(value: str, label: str = "id") -> str:
        if not SAFE_ID_PATTERN.match(value):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid {label} format.",
            )
        return value

    def _resolve_inside_base(self, *parts: str) -> Path:
        base_resolved = self.base_dir.resolve()
        target = (base_resolved / Path(*parts)).resolve()
        if target != base_resolved and base_resolved not in target.parents:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsafe OCR storage path detected.",
            )
        return target

    def video_dir(self, video_id: str) -> Path:
        safe_vid = validate_video_id(video_id)
        p = self._resolve_inside_base(safe_vid)
        p.mkdir(parents=True, exist_ok=True)
        return p

    def run_dir(self, video_id: str, ocr_run_id: str, create: bool = True) -> Path:
        safe_vid = validate_video_id(video_id)
        safe_run = self.validate_id(ocr_run_id, "ocr_run_id")
        p = self._resolve_inside_base(safe_vid, safe_run)
        if create:
            (p / "processed").mkdir(parents=True, exist_ok=True)
        return p

    def status_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "status.json")

    def manual_regions_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "manual_regions.json")

    def video_board_region_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "video_board_region.json")

    def manual_corrections_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "manual_corrections.json")

    def review_overrides_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "review_overrides.json")

    @staticmethod
    def atomic_write_json(target: Path, payload: dict) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(payload, indent=2, ensure_ascii=False)
        with _OCR_JSON_LOCK:
            tmp = target.with_name(f"{target.name}.{uuid4().hex[:8]}.tmp")
            tmp.write_text(encoded, encoding="utf-8")
            for attempt in range(6):
                try:
                    os.replace(tmp, target)
                    return
                except PermissionError:
                    if attempt == 5:
                        target.write_text(encoded, encoding="utf-8")
                        tmp.unlink(missing_ok=True)
                        return
                    time.sleep(0.02 * (attempt + 1))

    def save_processed_image(
        self, video_id: str, ocr_run_id: str, frame_id: str, image: np.ndarray
    ) -> Path:
        safe_fid = self.validate_id(frame_id, "frame_id")
        rdir = self.run_dir(video_id, ocr_run_id, create=True)
        out_path = (rdir / "processed" / f"{safe_fid}.png").resolve()
        if rdir.resolve() not in out_path.parents:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid processed image path.",
            )
        ok = cv2.imwrite(str(out_path), image, [cv2.IMWRITE_PNG_COMPRESSION, 3])
        if not ok or not out_path.is_file():
            raise RuntimeError(f"Failed to persist processed board image for '{safe_fid}'.")
        return out_path

    def save_aux_image(
        self, video_id: str, ocr_run_id: str, frame_id: str, subdir: str, image: np.ndarray
    ) -> Path:
        safe_fid = self.validate_id(frame_id, "frame_id")
        if subdir not in {"masks", "equations"}:
            raise HTTPException(status_code=400, detail="Invalid OCR artifact directory.")
        rdir = self.run_dir(video_id, ocr_run_id, create=True)
        folder = (rdir / subdir).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        out_path = (folder / f"{safe_fid}.png").resolve()
        if rdir.resolve() not in out_path.parents:
            raise HTTPException(status_code=400, detail="Invalid image path.")
        ok = cv2.imwrite(str(out_path), image, [cv2.IMWRITE_PNG_COMPRESSION, 3])
        if not ok or not out_path.is_file():
            raise RuntimeError(f"Failed to save {subdir} image for '{safe_fid}'.")
        return out_path

    def resolve_aux_image_path(
        self, video_id: str, frame_id: str, subdir: str, ocr_run_id: str | None = None
    ) -> Path:
        safe_fid = self.validate_id(frame_id, "frame_id")
        if subdir not in {"processed", "masks", "equations"}:
            raise HTTPException(status_code=400, detail="Invalid OCR image type.")
        target_run = ocr_run_id or self.get_latest_completed_run_id(video_id)
        if not target_run:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No OCR run found for video '{video_id}'.",
            )
        rdir = self.run_dir(video_id, target_run, create=False)
        img_path = (rdir / subdir / f"{safe_fid}.png").resolve()
        if rdir.resolve() not in img_path.parents or not img_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{subdir.title()} image for frame '{safe_fid}' is unavailable.",
            )
        return img_path

    def copy_processed_image(
        self,
        video_id: str,
        src_ocr_run_id: str,
        dst_ocr_run_id: str,
        frame_id: str,
    ) -> bool:
        safe_fid = self.validate_id(frame_id, "frame_id")
        src_root = self.run_dir(video_id, src_ocr_run_id, create=False)
        dst_dir = self.run_dir(video_id, dst_ocr_run_id, create=True)
        src = (src_root / "processed" / f"{safe_fid}.png").resolve()
        if not src.is_file():
            return False
        dst = (dst_dir / "processed" / f"{safe_fid}.png").resolve()
        shutil.copy2(src, dst)
        for aux in ("masks", "equations"):
            aux_src = (src_root / aux / f"{safe_fid}.png").resolve()
            if aux_src.is_file():
                (dst_dir / aux).mkdir(parents=True, exist_ok=True)
                shutil.copy2(aux_src, (dst_dir / aux / f"{safe_fid}.png").resolve())
        return dst.is_file()

    def resolve_processed_image_path(
        self, video_id: str, frame_id: str, ocr_run_id: str | None = None
    ) -> Path:
        safe_fid = self.validate_id(frame_id, "frame_id")
        target_run = ocr_run_id or self.get_latest_completed_run_id(video_id)
        if not target_run:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No OCR run found for video '{video_id}'.",
            )
        rdir = self.run_dir(video_id, target_run, create=False)
        img_path = (rdir / "processed" / f"{safe_fid}.png").resolve()
        if rdir.resolve() not in img_path.parents or not img_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Processed board image for frame '{safe_fid}' is unavailable.",
            )
        return img_path

    def save_status(self, status_obj: OCRJobStatusResponse) -> None:
        payload = status_obj.model_dump(mode="json")
        self.atomic_write_json(
            self.status_path(status_obj.video_id),
            payload,
        )
        from app.db.job_tracker import sync_processing_job

        sync_processing_job(
            self.settings,
            job_id=status_obj.ocr_run_id or f"ocr_{status_obj.video_id}",
            job_type="ocr",
            video_id=status_obj.video_id,
            status_val=status_obj.status.value,
            progress_percent=status_obj.progress_percent,
            stage_label=status_obj.current_activity or status_obj.status.value,
            error_message=status_obj.error_detail,
            payload=payload,
            project_id=status_obj.project_id,
        )

    def load_status(self, video_id: str) -> OCRJobStatusResponse | None:
        target = self.status_path(video_id)
        if not target.exists():
            return None
        for attempt in range(2):
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
                return OCRJobStatusResponse.model_validate(raw)
            except PermissionError:
                if attempt == 0:
                    time.sleep(0.02)
                    continue
                return None
            except Exception:
                return None
        return None

    def save_results(
        self,
        video_id: str,
        ocr_run_id: str,
        summary: OCRSummarySchema,
        results: list[FrameOCRResult],
    ) -> None:
        rdir = self.run_dir(video_id, ocr_run_id, create=True)
        payload = {
            "video_id": video_id,
            "ocr_run_id": ocr_run_id,
            "schema_version": "1.0",
            "summary": summary.model_dump(mode="json"),
            "results": [item.model_dump(mode="json") for item in results],
        }
        self.atomic_write_json(rdir / "results.json", payload)

    def get_latest_completed_run_id(self, video_id: str) -> str | None:
        status_obj = self.load_status(video_id)
        if status_obj and status_obj.ocr_run_id:
            manifest = self.run_dir(video_id, status_obj.ocr_run_id, create=False) / "results.json"
            if manifest.exists():
                return status_obj.ocr_run_id

        vdir = self._resolve_inside_base(validate_video_id(video_id))
        if not vdir.exists():
            return None
        candidates: list[tuple[float, str]] = []
        for sub in vdir.iterdir():
            if sub.is_dir():
                mf = sub / "results.json"
                if mf.exists():
                    candidates.append((mf.stat().st_mtime, sub.name))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][1]

    def load_results(
        self, video_id: str, ocr_run_id: str | None = None
    ) -> tuple[OCRSummarySchema | None, list[FrameOCRResult]]:
        target_run = ocr_run_id or self.get_latest_completed_run_id(video_id)
        if not target_run:
            return None, []
        manifest_path = self.run_dir(video_id, target_run, create=False) / "results.json"
        if not manifest_path.exists():
            return None, []
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        summary = OCRSummarySchema.model_validate(raw["summary"])
        results = [FrameOCRResult.model_validate(item) for item in raw.get("results", [])]
        # Overlay persisted manual review overrides and manual OCR text corrections
        overrides = self.load_review_overrides(video_id)
        corrections = self.load_manual_corrections(video_id)
        for res in results:
            if res.raw_ocr_confidence is None:
                res.raw_ocr_confidence = res.ocr_confidence
            if overrides and res.frame_id in overrides:
                ov = overrides[res.frame_id]
                res.review_required = bool(ov.get("review_required", res.review_required))
                if ov.get("note"):
                    if ov["note"] not in res.review_reasons:
                        res.review_reasons = [str(ov["note"]), *res.review_reasons]
            if corrections and res.frame_id in corrections:
                corr = corrections[res.frame_id]
                res.has_manual_correction = True
                res.corrected_text = str(corr.get("corrected_text", ""))
                res.correction_note = corr.get("correction_note")
                if corr.get("corrected_at"):
                    try:
                        res.corrected_at = datetime.fromisoformat(str(corr["corrected_at"]))
                    except Exception:
                        pass
        return summary, results

    def compute_run_storage_bytes(self, video_id: str, ocr_run_id: str) -> int:
        rdir = self.run_dir(video_id, ocr_run_id, create=False)
        if not rdir.exists():
            return 0
        return sum(p.stat().st_size for p in rdir.rglob("*") if p.is_file())

    def load_manual_regions(self, video_id: str) -> dict[str, BoardRegionSchema]:
        path = self.manual_regions_path(video_id)
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            out: dict[str, BoardRegionSchema] = {}
            for fid, item in raw.get("regions", {}).items():
                out[fid] = BoardRegionSchema.model_validate(item)
            return out
        except Exception:
            return {}

    def save_manual_region(
        self, video_id: str, frame_id: str, region: BoardRegionSchema
    ) -> BoardRegionSchema:
        safe_fid = self.validate_id(frame_id, "frame_id")
        regions = self.load_manual_regions(video_id)
        regions[safe_fid] = region
        self.atomic_write_json(
            self.manual_regions_path(video_id),
            {
                "video_id": validate_video_id(video_id),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "regions": {k: v.model_dump(mode="json") for k, v in regions.items()},
            },
        )
        return region

    def load_review_overrides(self, video_id: str) -> dict[str, dict]:
        path = self.review_overrides_path(video_id)
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            overrides = raw.get("overrides", {})
            return overrides if isinstance(overrides, dict) else {}
        except Exception:
            return {}

    def save_review_override(
        self, video_id: str, frame_id: str, review_required: bool, note: str | None = None
    ) -> dict:
        safe_fid = self.validate_id(frame_id, "frame_id")
        overrides = self.load_review_overrides(video_id)
        overrides[safe_fid] = {
            "review_required": review_required,
            "note": note,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self.atomic_write_json(
            self.review_overrides_path(video_id),
            {
                "video_id": validate_video_id(video_id),
                "overrides": overrides,
            },
        )
        return overrides[safe_fid]

    def load_video_board_region(self, video_id: str) -> BoardRegionSchema | None:
        path = self.video_board_region_path(video_id)
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if "region" in raw:
                return BoardRegionSchema.model_validate(raw["region"])
            return BoardRegionSchema.model_validate(raw)
        except Exception:
            return None

    def save_video_board_region(
        self, video_id: str, region: BoardRegionSchema
    ) -> BoardRegionSchema:
        self.atomic_write_json(
            self.video_board_region_path(video_id),
            {
                "video_id": validate_video_id(video_id),
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "region": region.model_dump(mode="json"),
            },
        )
        return region

    def delete_video_board_region(self, video_id: str) -> bool:
        path = self.video_board_region_path(video_id)
        if path.exists():
            path.unlink()
            return True
        return False

    def load_manual_corrections(self, video_id: str) -> dict[str, dict]:
        path = self.manual_corrections_path(video_id)
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            corr = raw.get("corrections", {})
            return corr if isinstance(corr, dict) else {}
        except Exception:
            return {}

    def save_manual_correction(
        self, video_id: str, frame_id: str, corrected_text: str, note: str | None = None
    ) -> dict:
        safe_fid = self.validate_id(frame_id, "frame_id")
        corrections = self.load_manual_corrections(video_id)
        corrections[safe_fid] = {
            "corrected_text": corrected_text,
            "correction_note": note,
            "corrected_at": datetime.now(timezone.utc).isoformat(),
        }
        self.atomic_write_json(
            self.manual_corrections_path(video_id),
            {
                "video_id": validate_video_id(video_id),
                "corrections": corrections,
            },
        )
        return corrections[safe_fid]

    @staticmethod
    def recompute_summary(
        summary: OCRSummarySchema, results: list[FrameOCRResult], storage_bytes: int
    ) -> OCRSummarySchema:
        total = len(results)
        succ = sum(1 for r in results if r.processing_status == FrameOCRStatusEnum.SUCCESS)
        low_c = sum(1 for r in results if r.processing_status == FrameOCRStatusEnum.LOW_CONFIDENCE)
        empty = sum(1 for r in results if r.processing_status == FrameOCRStatusEnum.EMPTY)
        failed = sum(1 for r in results if r.processing_status == FrameOCRStatusEnum.FAILED)
        rev = sum(1 for r in results if r.review_required)
        confs = [
            r.ocr_confidence
            for r in results
            if r.processing_status in {FrameOCRStatusEnum.SUCCESS, FrameOCRStatusEnum.LOW_CONFIDENCE}
        ]
        avg_conf = round(sum(confs) / float(len(confs)), 2) if confs else 0.0
        return summary.model_copy(
            update={
                "processed_frames": total,
                "successful_frames": succ,
                "low_confidence_frames": low_c,
                "empty_text_frames": empty,
                "failed_frames": failed,
                "review_required_frames": rev,
                "math_frames_count": sum(1 for r in results if r.math_detected),
                "obstructed_frames_count": sum(1 for r in results if r.board_detection.teacher_obscured_flag),
                "duplicate_text_frames_count": sum(1 for r in results if r.is_duplicate_text_state),
                "recovered_occlusion_frames_count": sum(1 for r in results if r.recovered_from_frame_id),
                "corrected_frames_count": sum(1 for r in results if r.has_manual_correction),
                "noise_filtered_frames_count": sum(1 for r in results if len(r.removed_noise_tokens) > 0),
                "total_noise_tokens_removed": sum(len(r.removed_noise_tokens) for r in results),
                "average_confidence": avg_conf,
                "generated_storage_bytes": storage_bytes,
            }
        )

    def compute_overview_stats(
        self,
        active_running_video_ids: set[str],
        allowed_video_ids: set[str] | None = None,
    ) -> OCROverviewStatsResponse:
        frame_storage = FrameStorageService(self.settings)
        frame_overview = frame_storage.compute_overview_stats(set(), allowed_video_ids=allowed_video_ids)

        ocr_videos = 0
        ocr_running = (
            len(active_running_video_ids & allowed_video_ids)
            if allowed_video_ids is not None
            else len(active_running_video_ids)
        )
        total_processed = 0
        successful = 0
        low_conf = 0
        failed = 0
        review_req = 0

        if self.base_dir.exists():
            for v_dir in self.base_dir.iterdir():
                if not v_dir.is_dir():
                    continue
                vid = v_dir.name
                if allowed_video_ids is not None and vid not in allowed_video_ids:
                    continue
                summary, results = self.load_results(vid)
                if summary and results:
                    ocr_videos += 1
                    total_processed += len(results)
                    successful += sum(
                        1 for r in results if r.processing_status == FrameOCRStatusEnum.SUCCESS
                    )
                    low_conf += sum(
                        1 for r in results if r.processing_status == FrameOCRStatusEnum.LOW_CONFIDENCE
                    )
                    failed += sum(
                        1 for r in results if r.processing_status == FrameOCRStatusEnum.FAILED
                    )
                    review_req += sum(1 for r in results if r.review_required)

        return OCROverviewStatsResponse(
            total_prepared_videos=frame_overview.videos_prepared,
            videos_with_extracted_frames=frame_overview.videos_with_extracted_frames,
            ocr_processed_videos=ocr_videos,
            ocr_jobs_running=ocr_running,
            total_ocr_processed_frames=total_processed,
            successful_ocr_results=successful,
            low_confidence_results=low_conf,
            failed_ocr_results=failed,
            frames_requiring_review=review_req,
        )
