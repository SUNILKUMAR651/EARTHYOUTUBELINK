import hashlib
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, status
from pypdf import PdfReader

from app.config import Settings
from app.schemas.notes_schema import (
    NotesJobStageEnum,
    NotesOverviewStatsResponse,
    PDFHistoryItemSchema,
    PDFJobStatusResponse,
    ReconstructedNotesResponse,
    ReconstructionJobStatusResponse,
)
from app.utils.file_utils import validate_video_id

SAFE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_NOTES_JSON_LOCK = threading.RLock()


class NotesStorageService:
    """
    Persistent atomic filesystem storage for Phase 6 reconstructed board notes,
    PDF versions, generation history, job state, and stale-version tracking.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base_dir = self.settings.notes_path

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
                detail="Unsafe notes storage path detected.",
            )
        return target

    def video_dir(self, video_id: str, create: bool = True) -> Path:
        safe_vid = validate_video_id(video_id)
        p = self._resolve_inside_base(safe_vid)
        if create:
            p.mkdir(parents=True, exist_ok=True)
        return p

    def reconstruction_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "reconstruction.json")

    def coverage_report_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "coverage_report.json")

    def notes_edits_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "notes_edits.json")

    def clean_board_path(self, video_id: str, frame_id: str, create: bool = False) -> Path:
        safe_vid = validate_video_id(video_id)
        safe_fid = self.validate_id(frame_id, "frame_id")
        target = self._resolve_inside_base(safe_vid, "clean_boards", f"{safe_fid}.jpg")
        if create:
            target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def reconstruction_status_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "reconstruction_status.json")

    def pdf_status_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "pdf_status.json")

    def pdf_history_path(self, video_id: str) -> Path:
        return self._resolve_inside_base(validate_video_id(video_id), "pdf_history.json")

    def pdf_file_path(
        self, video_id: str, pdf_job_id: str, output_mode: str, create: bool = False
    ) -> Path:
        safe_vid = validate_video_id(video_id)
        safe_pdf = self.validate_id(pdf_job_id, "pdf_job_id")
        safe_mode = re.sub(r"[^a-z0-9_-]", "-", output_mode.lower()).strip("-") or "hybrid"
        folder = self._resolve_inside_base(safe_vid, "pdfs", safe_pdf)
        if create:
            folder.mkdir(parents=True, exist_ok=True)
        out = (folder / f"notes_{safe_mode}.pdf").resolve()
        if folder not in out.parents:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid PDF path.")
        return out

    @staticmethod
    def atomic_write_json(target: Path, payload: dict) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(payload, indent=2, ensure_ascii=False)
        with _NOTES_JSON_LOCK:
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

    def check_disk_space(self) -> None:
        min_bytes = int(self.settings.notes_min_free_disk_mb) * 1024 * 1024
        free_bytes = shutil.disk_usage(self.base_dir).free
        if free_bytes < min_bytes:
            free_mb = free_bytes // (1024 * 1024)
            raise RuntimeError(
                f"Insufficient disk space for PDF generation ({free_mb} MB free, "
                f"minimum required {self.settings.notes_min_free_disk_mb} MB)."
            )

    def compute_source_content_version(
        self,
        video_id: str,
        extraction_run_id: str,
        ocr_run_id: str,
    ) -> str:
        """
        Compute deterministic content digest across frame run, OCR run, manual text
        corrections, manual board regions, and review overrides.
        """
        safe_vid = validate_video_id(video_id)
        hasher = hashlib.sha256()
        hasher.update(safe_vid.encode("utf-8"))
        hasher.update(f"|ext={extraction_run_id}|ocr={ocr_run_id}|v={self.settings.notes_reconstruction_version}".encode("utf-8"))

        ocr_dir = self.settings.ocr_path / safe_vid
        for name in ("manual_corrections.json", "review_overrides.json", "manual_regions.json", "video_board_region.json"):
            p = ocr_dir / name
            if p.is_file():
                hasher.update(name.encode("utf-8"))
                hasher.update(p.read_bytes())

        results_file = ocr_dir / ocr_run_id / "results.json"
        if results_file.is_file():
            st = results_file.stat()
            hasher.update(f"|results={st.st_size}:{int(st.st_mtime_ns)}".encode("utf-8"))
        elif ocr_run_id == "vision_direct":
            manifest_file = self.settings.frames_path / safe_vid / extraction_run_id / "manifest.json"
            if manifest_file.is_file():
                st = manifest_file.stat()
                hasher.update(f"|manifest={st.st_size}:{int(st.st_mtime_ns)}".encode("utf-8"))

        edits_file = self.notes_edits_path(safe_vid)
        if edits_file.is_file():
            hasher.update(b"notes_edits.json")
            hasher.update(edits_file.read_bytes())

        return hasher.hexdigest()[:16]

    def save_reconstruction(self, notes: ReconstructedNotesResponse) -> None:
        self.atomic_write_json(
            self.reconstruction_path(notes.video_id),
            notes.model_dump(mode="json"),
        )

    @staticmethod
    def _read_json_unlocked(target: Path) -> dict | None:
        for attempt in range(2):
            try:
                return json.loads(target.read_text(encoding="utf-8"))
            except PermissionError:
                if attempt == 0:
                    time.sleep(0.02)
                    continue
                return None
            except Exception:
                return None
        return None

    def load_reconstruction(self, video_id: str) -> ReconstructedNotesResponse | None:
        p = self.reconstruction_path(video_id)
        if not p.is_file():
            return None
        raw = self._read_json_unlocked(p)
        if raw is None:
            return None
        try:
            return ReconstructedNotesResponse.model_validate(raw)
        except Exception:
            return None

    def save_reconstruction_status(self, status_obj: ReconstructionJobStatusResponse) -> None:
        payload = status_obj.model_dump(mode="json")
        self.atomic_write_json(
            self.reconstruction_status_path(status_obj.video_id),
            payload,
        )
        from app.db.job_tracker import sync_processing_job

        sync_processing_job(
            self.settings,
            job_id=status_obj.reconstruction_job_id or f"recon_{status_obj.video_id}",
            job_type="reconstruction",
            video_id=status_obj.video_id,
            status_val=status_obj.status.value,
            progress_percent=status_obj.progress_percent,
            stage_label=status_obj.current_activity or status_obj.status.value,
            error_message=status_obj.error_detail,
            payload=payload,
            project_id=status_obj.project_id,
        )

    def load_reconstruction_status(self, video_id: str) -> ReconstructionJobStatusResponse | None:
        p = self.reconstruction_status_path(video_id)
        if not p.is_file():
            return None
        raw = self._read_json_unlocked(p)
        if raw is None:
            return None
        try:
            return ReconstructionJobStatusResponse.model_validate(raw)
        except Exception:
            return None

    def save_pdf_status(self, status_obj: PDFJobStatusResponse) -> None:
        payload = status_obj.model_dump(mode="json")
        self.atomic_write_json(
            self.pdf_status_path(status_obj.video_id),
            payload,
        )
        from app.db.job_tracker import sync_processing_job

        sync_processing_job(
            self.settings,
            job_id=status_obj.pdf_job_id or f"pdf_{status_obj.video_id}",
            job_type="pdf",
            video_id=status_obj.video_id,
            status_val=status_obj.status.value,
            progress_percent=status_obj.progress_percent,
            stage_label=status_obj.current_activity or status_obj.status.value,
            error_message=status_obj.error_detail,
            payload=payload,
            project_id=status_obj.project_id,
        )

    def load_pdf_status(self, video_id: str) -> PDFJobStatusResponse | None:
        p = self.pdf_status_path(video_id)
        if not p.is_file():
            return None
        raw = self._read_json_unlocked(p)
        if raw is None:
            return None
        try:
            return PDFJobStatusResponse.model_validate(raw)
        except Exception:
            return None

    def load_pdf_history(self, video_id: str) -> list[PDFHistoryItemSchema]:
        p = self.pdf_history_path(video_id)
        if not p.is_file():
            return []
        raw = self._read_json_unlocked(p)
        if raw is None:
            return []
        try:
            return [PDFHistoryItemSchema.model_validate(item) for item in raw.get("items", [])]
        except Exception:
            return []

    def append_pdf_history(self, item: PDFHistoryItemSchema) -> list[PDFHistoryItemSchema]:
        existing = self.load_pdf_history(item.video_id)
        filtered = [entry for entry in existing if entry.pdf_job_id != item.pdf_job_id]
        updated = [item, *filtered]
        self.atomic_write_json(
            self.pdf_history_path(item.video_id),
            {"video_id": item.video_id, "items": [e.model_dump(mode="json") for e in updated]},
        )
        return updated

    @staticmethod
    def fast_verify_pdf_file(pdf_path: Path, expected_size_bytes: int | None = None) -> bool:
        """Fast non-blocking check (<0.1ms) that an already-verified PDF exists and starts with %PDF-."""
        try:
            if not pdf_path.is_file():
                return False
            st_size = pdf_path.stat().st_size
            if st_size < 128:
                return False
            if expected_size_bytes is not None and expected_size_bytes > 0 and st_size != expected_size_bytes:
                return False
            with pdf_path.open("rb") as fh:
                return fh.read(5) == b"%PDF-"
        except OSError:
            return False

    def validate_pdf_integrity(self, pdf_path: Path) -> int:
        """Verify generated PDF physically exists, is non-empty, and parses cleanly with >=1 page."""
        if not pdf_path.is_file() or pdf_path.stat().st_size < 128:
            raise RuntimeError("Generated PDF file is missing or empty.")
        try:
            reader = PdfReader(str(pdf_path))
            page_count = len(reader.pages)
        except Exception as exc:
            raise RuntimeError(f"Generated PDF failed integrity check: {exc}") from exc
        if page_count < 1:
            raise RuntimeError("Generated PDF has zero pages.")
        return page_count

    def resolve_existing_pdf(
        self,
        video_id: str,
        pdf_id: str | None = None,
        output_mode: str | None = None,
    ) -> tuple[PDFHistoryItemSchema, Path]:
        history = self.load_pdf_history(video_id)
        if not history:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No generated PDF found for video '{video_id}'. Generate a PDF first.",
            )

        selected: PDFHistoryItemSchema | None = None
        if pdf_id:
            safe_id = self.validate_id(pdf_id, "pdf_id")
            for item in history:
                if item.pdf_job_id == safe_id:
                    selected = item
                    break
        elif output_mode:
            for item in history:
                if item.output_mode.value == output_mode:
                    selected = item
                    break
        else:
            selected = history[0]

        if selected is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Requested PDF version or mode was not found.",
            )

        path = self.pdf_file_path(video_id, selected.pdf_job_id, selected.output_mode.value, create=False)
        if not path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="PDF artifact file is missing from storage. Please regenerate the PDF.",
            )
        if path.stat().st_size < 128:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="PDF artifact file appears damaged or empty. Regenerate the PDF to restore a readable copy.",
            )
        return selected, path

    def compute_overview(
        self,
        active_job_count: int = 0,
        allowed_video_ids: set[str] | None = None,
    ) -> NotesOverviewStatsResponse:
        if not self.base_dir.exists():
            return NotesOverviewStatsResponse(pdf_jobs_running=active_job_count)

        reconstructed_videos = 0
        reconstructed_blocks = 0
        total_pdfs = 0
        pdfs_ready_videos = 0
        outdated_count = 0
        review_blocks = 0

        for sub in self.base_dir.iterdir():
            if not sub.is_dir():
                continue
            vid = sub.name
            if allowed_video_ids is not None and vid not in allowed_video_ids:
                continue
            rec = self.load_reconstruction(vid)
            if rec:
                reconstructed_videos += 1
                reconstructed_blocks += rec.total_blocks
                review_blocks += rec.review_required_blocks

            history = self.load_pdf_history(vid)
            valid_items = [
                h
                for h in history
                if self.pdf_file_path(vid, h.pdf_job_id, h.output_mode.value, create=False).is_file()
            ]
            if valid_items:
                pdfs_ready_videos += 1
                total_pdfs += len(valid_items)
                if rec and valid_items[0].source_content_version != rec.summary.source_content_version:
                    outdated_count += 1
                else:
                    # Also check live OCR version if status exists
                    ps = self.load_pdf_status(vid)
                    if ps and ps.is_outdated:
                        outdated_count += 1

        return NotesOverviewStatsResponse(
            total_reconstructed_videos=reconstructed_videos,
            total_reconstructed_blocks=reconstructed_blocks,
            total_pdfs_generated=total_pdfs,
            pdfs_ready_videos=pdfs_ready_videos,
            pdfs_outdated_count=outdated_count,
            pdf_jobs_running=active_job_count,
            review_required_blocks=review_blocks,
        )

    def load_notes_edits(self, video_id: str) -> dict:
        p = self.notes_edits_path(video_id)
        if not p.is_file():
            return {}
        try:
            with _NOTES_JSON_LOCK:
                return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def save_notes_edits(self, video_id: str, payload: dict) -> None:
        p = self.notes_edits_path(video_id)
        with _NOTES_JSON_LOCK:
            self.atomic_write_json(p, payload)
