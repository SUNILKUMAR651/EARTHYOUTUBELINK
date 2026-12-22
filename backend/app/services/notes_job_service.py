import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, status

from app.config import Settings
from app.schemas.notes_schema import (
    ContentProvenanceEnum,
    NoteBlockSchema,
    NoteBlockTypeEnum,
    NotesJobStageEnum,
    NotesOverviewStatsResponse,
    NotesResponse,
    PDFGenerationRequest,
    PDFHistoryResponse,
    PDFJobStatusResponse,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
    ReconstructionJobStatusResponse,
    ReconstructionStartRequest,
    ReviewVerificationStatusEnum,
)
from app.schemas.video_schema import OutputModeEnum
from app.services.board_reconstruction_service import BoardReconstructionService
from app.services.frame_storage_service import FrameStorageService
from app.services.notes_storage_service import NotesStorageService
from app.services.ocr_storage_service import OCRStorageService
from app.services.pdf_generation_service import PDFGenerationService
from app.services.vision_notes_service import VisionNotesService
from app.utils.file_utils import resolve_safe_upload_path, validate_video_id

_JOB_LOCK = threading.RLock()
_ACTIVE_FUTURES: dict[str, dict] = {}
_RECON_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="boardverse-recon")
_PDF_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="boardverse-pdf")
_EXECUTOR = _RECON_EXECUTOR
_VERSION_CACHE_LOCK = threading.Lock()
_VERSION_CACHE: dict[str, tuple[tuple, tuple[str, str, str] | None]] = {}


def _prune_stale_futures_locked() -> None:
    """Remove completed/crashed futures so stale entries never trap future jobs with HTTP 409."""
    stale = [
        k
        for k, entry in _ACTIVE_FUTURES.items()
        if entry.get("future") is not None and entry["future"].done()
    ]
    for k in stale:
        _ACTIVE_FUTURES.pop(k, None)

_ACTIVE_STAGES = {
    NotesJobStageEnum.WAITING,
    NotesJobStageEnum.PREPARING_CONTENT,
    NotesJobStageEnum.RECONSTRUCTING_BOARD,
    NotesJobStageEnum.PROCESSING_EQUATIONS,
    NotesJobStageEnum.PROCESSING_IMAGES,
    NotesJobStageEnum.GENERATING_PDF,
    NotesJobStageEnum.VALIDATING_PDF,
}


class NotesJobService:
    """
    Non-blocking background job orchestrator for Phase 6 chronological board
    reconstruction and multi-mode PDF generation.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.frame_storage = FrameStorageService(settings)
        self.ocr_storage = OCRStorageService(settings)
        self.notes_storage = NotesStorageService(settings)
        self.reconstruction_service = BoardReconstructionService(settings)
        self.pdf_service = PDFGenerationService(settings)

    def _recover_if_interrupted_recon(self, video_id: str) -> ReconstructionJobStatusResponse | None:
        st = self.notes_storage.load_reconstruction_status(video_id)
        if not st:
            return None
        with _JOB_LOCK:
            _prune_stale_futures_locked()
            in_mem = f"recon:{video_id}" in _ACTIVE_FUTURES
        if st.status in _ACTIVE_STAGES and not in_mem:
            st.status = NotesJobStageEnum.INTERRUPTED
            st.phase = "Phase 6 (Reconstruction Interrupted)"
            st.current_activity = "Reconstruction was interrupted or stopped unexpectedly. Click Retry to resume cleanly."
            st.can_cancel = False
            st.can_retry = True
            st.updated_at = datetime.now(timezone.utc)
            self.notes_storage.save_reconstruction_status(st)
        return st

    def _recover_if_interrupted_pdf(self, video_id: str) -> PDFJobStatusResponse | None:
        st = self.notes_storage.load_pdf_status(video_id)
        if not st:
            return None
        with _JOB_LOCK:
            _prune_stale_futures_locked()
            in_mem = any(k.startswith(f"pdf:{video_id}:") for k in _ACTIVE_FUTURES)
        if st.status in _ACTIVE_STAGES and not in_mem:
            st.status = NotesJobStageEnum.INTERRUPTED
            st.phase = "Phase 6 (PDF Generation Interrupted)"
            st.current_activity = "PDF generation was interrupted by server restart. Retry safely without re-running OCR."
            st.can_cancel = False
            st.can_retry = True
            st.updated_at = datetime.now(timezone.utc)
            self.notes_storage.save_pdf_status(st)
        return st

    @staticmethod
    def _file_sig(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
            return (st.st_size, int(st.st_mtime_ns))
        except OSError:
            return None

    def _resolve_live_version_info(self, video_id: str) -> tuple[str, str, str] | None:
        """
        Resolve (extraction_run_id, ocr_run_id, source_content_version) without loading
        or Pydantic-validating full results.json / manifest.json on every poll.
        """
        safe_vid = validate_video_id(video_id)
        ocr_run = self.ocr_storage.get_latest_completed_run_id(safe_vid)
        ext_run_hint = self.frame_storage.get_latest_completed_run_id(safe_vid)
        vision_enabled = bool(self.settings.vision_provider_configured)
        if not ext_run_hint or (not ocr_run and not vision_enabled):
            return None

        results_file = (
            self.settings.ocr_path / safe_vid / ocr_run / "results.json"
            if ocr_run
            else None
        )
        manifest_file = self.settings.frames_path / safe_vid / ext_run_hint / "manifest.json"
        ocr_dir = self.settings.ocr_path / safe_vid
        sig_key = (
            ocr_run or "vision_direct",
            ext_run_hint,
            self.settings.notes_reconstruction_version,
            vision_enabled,
            self._file_sig(results_file) if results_file is not None else None,
            self._file_sig(manifest_file),
            self._file_sig(ocr_dir / "manual_corrections.json"),
            self._file_sig(ocr_dir / "review_overrides.json"),
            self._file_sig(ocr_dir / "manual_regions.json"),
            self._file_sig(ocr_dir / "video_board_region.json"),
            self._file_sig(self.notes_storage.notes_edits_path(safe_vid)),
        )
        with _VERSION_CACHE_LOCK:
            cached = _VERSION_CACHE.get(safe_vid)
            if cached is not None and cached[0] == sig_key:
                return cached[1]

        info: tuple[str, str, str] | None = None
        if sig_key[4] is not None and sig_key[5] is not None and results_file is not None and ocr_run:
            try:
                raw_ocr = json.loads(results_file.read_text(encoding="utf-8"))
                raw_frame = json.loads(manifest_file.read_text(encoding="utf-8"))
                ocr_summary_raw = raw_ocr.get("summary") or {}
                frame_summary_raw = raw_frame.get("summary") or {}
                if raw_ocr.get("results") and raw_frame.get("frames"):
                    ext_run = (
                        ocr_summary_raw.get("extraction_run_id")
                        or frame_summary_raw.get("extraction_run_id")
                        or ext_run_hint
                    )
                    resolved_ocr_run = ocr_summary_raw.get("ocr_run_id") or ocr_run
                    live_ver = self.notes_storage.compute_source_content_version(
                        safe_vid, ext_run, resolved_ocr_run
                    )
                    info = (ext_run, resolved_ocr_run, live_ver)
            except Exception:
                info = None
        elif vision_enabled and sig_key[5] is not None:
            try:
                raw_frame = json.loads(manifest_file.read_text(encoding="utf-8"))
                frame_summary_raw = raw_frame.get("summary") or {}
                if raw_frame.get("frames"):
                    ext_run = frame_summary_raw.get("extraction_run_id") or ext_run_hint
                    live_ver = self.notes_storage.compute_source_content_version(
                        safe_vid, ext_run, "vision_direct"
                    )
                    info = (ext_run, "vision_direct", live_ver)
            except Exception:
                info = None

        with _VERSION_CACHE_LOCK:
            _VERSION_CACHE[safe_vid] = (sig_key, info)
        return info

    def _current_live_content_version(self, video_id: str) -> str | None:
        info = self._resolve_live_version_info(video_id)
        return info[2] if info else None

    def _validate_prerequisites(self, video_id: str) -> tuple[str, str]:
        safe_vid = validate_video_id(video_id)
        meta_path = resolve_safe_upload_path(self.settings.upload_path, f"{safe_vid}.meta.json")
        if not meta_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )
        info = self._resolve_live_version_info(safe_vid)
        if not info:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )
        return info[0], info[1]

    def resolve_project_to_video(self, project_id: str) -> str:
        store_file = self.settings.output_path / "projects_store.json"
        if not store_file.is_file():
            raise HTTPException(status_code=404, detail="Project store not found.")
        raw = json.loads(store_file.read_text(encoding="utf-8"))
        match = next((p for p in raw.get("projects", []) if p.get("id") == project_id), None)
        if not match:
            raise HTTPException(status_code=404, detail=f"Project '{project_id}' was not found.")
        vid = match.get("backendVideoId")
        if not vid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )
        return str(vid)

    def apply_saved_editor_state(
        self, video_id: str, doc: ReconstructedNotesResponse
    ) -> ReconstructedNotesResponse:
        """Reapply persisted Phase 8 notes_edits.json overrides after board reconstruction."""
        edits = self.notes_storage.load_notes_edits(video_id)
        if not edits:
            return doc

        if edits.get("title_override"):
            doc.project_title = str(edits["title_override"])
        if edits.get("subject_override") is not None:
            doc.subject = edits.get("subject_override")

        deleted_ids = set(edits.get("deleted_block_ids", []))
        if deleted_ids:
            doc.blocks = [b for b in doc.blocks if b.block_id not in deleted_ids]

        existing_ids = {b.block_id for b in doc.blocks}
        for raw_added in edits.get("added_blocks", []) + edits.get("promoted_blocks", []):
            try:
                blk_obj = ReconstructedBoardBlockSchema.model_validate(raw_added)
                if blk_obj.block_id not in existing_ids and blk_obj.block_id not in deleted_ids:
                    doc.blocks.append(blk_obj)
                    existing_ids.add(blk_obj.block_id)
            except Exception:
                continue

        overrides: dict = edits.get("block_overrides", {})
        for blk in doc.blocks:
            ov = overrides.get(blk.block_id)
            if not ov:
                continue
            if not blk.raw_text_snapshot and blk.text_content:
                blk.raw_text_snapshot = blk.text_content
            if ov.get("block_type"):
                try:
                    blk.block_type = NoteBlockTypeEnum(ov["block_type"])
                except Exception:
                    pass
            if ov.get("text_content") is not None:
                blk.text_content = ov["text_content"]
            if "correction_note" in ov:
                blk.correction_note = ov["correction_note"]
            if ov.get("manual_correction_status") in {"corrected", "unmodified"}:
                blk.manual_correction_status = ov["manual_correction_status"]
                if blk.manual_correction_status == "corrected":
                    blk.content_provenance = ContentProvenanceEnum.MANUAL_CORRECTION
            if ov.get("verification_status"):
                try:
                    ver = ReviewVerificationStatusEnum(ov["verification_status"])
                    blk.verification_status = ver
                    blk.review_status = (
                        "approved"
                        if ver in {ReviewVerificationStatusEnum.VERIFIED, ReviewVerificationStatusEnum.MANUALLY_CORRECTED}
                        else "review_required"
                    )
                except Exception:
                    pass
            if ov.get("version"):
                blk.version = int(ov["version"])

        order: list[str] = edits.get("block_order", [])
        if order:
            order_pos = {bid: i for i, bid in enumerate(order)}
            doc.blocks.sort(key=lambda b: order_pos.get(b.block_id, 100000 + b.sequence_number))

        for i, blk in enumerate(doc.blocks, start=1):
            blk.sequence_number = i
        doc.total_blocks = len(doc.blocks)
        doc.review_required_blocks = sum(1 for b in doc.blocks if b.review_status != "approved")
        live_ver = self._current_live_content_version(video_id)
        if live_ver:
            doc.summary.source_content_version = live_ver
        self.notes_storage.save_reconstruction(doc)
        return doc

    def _sync_project_notes_fields(self, video_id: str) -> None:
        """Non-destructively keep projects_store.json aligned with persisted Phase 6 artifacts."""
        store_file = self.settings.output_path / "projects_store.json"
        if not store_file.is_file():
            return
        try:
            raw = json.loads(store_file.read_text(encoding="utf-8"))
            projects = raw.get("projects", [])
            changed = False
            pdf_st = self.get_pdf_status(video_id)
            rec = self.notes_storage.load_reconstruction(video_id)
            for proj in projects:
                if proj.get("backendVideoId") != video_id:
                    continue
                proj["backendNotesPdfReady"] = pdf_st.pdf_ready
                proj["backendNotesStatus"] = pdf_st.status.value
                proj["backendNotesNotice"] = pdf_st.current_activity
                proj["notesStatus"] = pdf_st.status.value
                proj["reconstructedBlockCount"] = rec.total_blocks if rec else 0
                proj["latestPdfJobId"] = pdf_st.latest_pdf.pdf_job_id if pdf_st.latest_pdf else None
                proj["latestPdfMode"] = pdf_st.latest_pdf.output_mode.value if pdf_st.latest_pdf else None
                proj["pdfOutdated"] = pdf_st.is_outdated
                changed = True
            if changed:
                self.notes_storage.atomic_write_json(store_file, {"projects": projects})
        except Exception:
            pass

    def start_reconstruction(
        self,
        video_id: str,
        req: ReconstructionStartRequest | None = None,
    ) -> ReconstructionJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        ext_run, ocr_run = self._validate_prerequisites(safe_vid)
        req = req or ReconstructionStartRequest()
        live_ver = self.notes_storage.compute_source_content_version(safe_vid, ext_run, ocr_run)

        key = f"recon:{safe_vid}"
        self._recover_if_interrupted_recon(safe_vid)
        with _JOB_LOCK:
            _prune_stale_futures_locked()
            if key in _ACTIVE_FUTURES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A board reconstruction job is already running for this video.",
                )

            existing_rec = self.notes_storage.load_reconstruction(safe_vid)
            if (
                not req.force_reconstruct
                and existing_rec
                and existing_rec.summary.source_content_version == live_ver
            ):
                done_st = ReconstructionJobStatusResponse(
                    video_id=safe_vid,
                    project_id=existing_rec.project_id or req.project_id,
                    reconstruction_job_id=f"rec_{live_ver[:8]}",
                    status=(
                        NotesJobStageEnum.REVIEW_REQUIRED
                        if existing_rec.review_required_blocks > 0
                        else NotesJobStageEnum.COMPLETED
                    ),
                    phase="Phase 6 (Board Reconstruction Completed)",
                    progress_percent=100.0,
                    total_frames=existing_rec.summary.total_input_frames,
                    processed_frames=existing_rec.summary.total_input_frames,
                    total_blocks=existing_rec.total_blocks,
                    review_required_blocks=existing_rec.review_required_blocks,
                    elapsed_seconds=existing_rec.summary.duration_seconds,
                    current_activity=f"Reused verified reconstruction ({existing_rec.total_blocks} chronological blocks).",
                    can_cancel=False,
                    can_retry=True,
                    is_outdated=False,
                    source_content_version=live_ver,
                    updated_at=datetime.now(timezone.utc),
                    summary=existing_rec.summary,
                )
                self.notes_storage.save_reconstruction_status(done_st)
                return done_st

            cancel_event = threading.Event()
            job_id = f"rec_{int(time.time())}"
            init_st = ReconstructionJobStatusResponse(
                video_id=safe_vid,
                project_id=req.project_id,
                reconstruction_job_id=job_id,
                status=NotesJobStageEnum.WAITING,
                phase="Phase 6 (Queued for Board Reconstruction)",
                progress_percent=0.0,
                total_frames=0,
                processed_frames=0,
                total_blocks=0,
                review_required_blocks=0,
                elapsed_seconds=0.0,
                current_activity="Queued chronological board reconstruction job.",
                can_cancel=True,
                can_retry=False,
                is_outdated=False,
                source_content_version=live_ver,
                updated_at=datetime.now(timezone.utc),
            )
            self.notes_storage.save_reconstruction_status(init_st)
            fut = _RECON_EXECUTOR.submit(
                self._run_reconstruction_worker, safe_vid, job_id, req.project_id, cancel_event
            )
            _ACTIVE_FUTURES[key] = {"future": fut, "cancel_event": cancel_event}
            return init_st

    def cancel_reconstruction_job(self, video_id: str) -> ReconstructionJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        key = f"recon:{safe_vid}"
        with _JOB_LOCK:
            _prune_stale_futures_locked()
            entry = _ACTIVE_FUTURES.get(key)
            if entry is not None:
                entry["cancel_event"].set()
        st = self.get_reconstruction_status(safe_vid)
        if entry is not None:
            st.current_activity = "Cancellation requested..."
        return st

    def retry_reconstruction_job(self, video_id: str) -> ReconstructionJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        prev = self.get_reconstruction_status(safe_vid)
        return self.start_reconstruction(
            safe_vid,
            ReconstructionStartRequest(
                project_id=prev.project_id,
                force_reconstruct=True,
            ),
        )

    def _run_reconstruction_worker(
        self,
        video_id: str,
        job_id: str,
        project_id: str | None,
        cancel_event: threading.Event,
    ) -> None:
        key = f"recon:{video_id}"
        started = time.monotonic()
        try:
            def _on_progress(done: int, total: int, msg: str) -> None:
                pct = round((done / max(1, total)) * 95.0, 1)
                if done == 1 or done % 25 == 0 or done == total:
                    self.notes_storage.save_reconstruction_status(
                        ReconstructionJobStatusResponse(
                            video_id=video_id,
                            project_id=project_id,
                            reconstruction_job_id=job_id,
                            status=NotesJobStageEnum.RECONSTRUCTING_BOARD,
                            phase="Phase 6 (Reconstructing Chronological Board States)",
                            progress_percent=pct,
                            total_frames=total,
                            processed_frames=done,
                            total_blocks=0,
                            review_required_blocks=0,
                            elapsed_seconds=round(time.monotonic() - started, 2),
                            current_activity=msg,
                            can_cancel=True,
                            can_retry=False,
                            is_outdated=False,
                            updated_at=datetime.now(timezone.utc),
                        )
                    )

            doc = self.reconstruction_service.reconstruct(
                video_id=video_id,
                project_id=project_id,
                progress_callback=_on_progress,
                cancel_check=cancel_event.is_set,
            )
            doc = self.apply_saved_editor_state(video_id, doc)
            final_stage = (
                NotesJobStageEnum.REVIEW_REQUIRED
                if doc.review_required_blocks > 0
                else NotesJobStageEnum.COMPLETED
            )
            self.notes_storage.save_reconstruction_status(
                ReconstructionJobStatusResponse(
                    video_id=video_id,
                    project_id=doc.project_id,
                    reconstruction_job_id=job_id,
                    status=final_stage,
                    phase="Phase 6 (Board Reconstruction Completed)",
                    progress_percent=100.0,
                    total_frames=doc.summary.total_input_frames,
                    processed_frames=doc.summary.total_input_frames,
                    total_blocks=doc.total_blocks,
                    review_required_blocks=doc.review_required_blocks,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    current_activity=(
                        f"Reconstructed {doc.total_blocks} chronological blocks "
                        f"({doc.summary.deduplicated_frames} repeated frames collapsed, "
                        f"{doc.review_required_blocks} block(s) flagged for review)."
                    ),
                    can_cancel=False,
                    can_retry=True,
                    is_outdated=False,
                    source_content_version=doc.summary.source_content_version,
                    updated_at=datetime.now(timezone.utc),
                    summary=doc.summary,
                )
            )
            self._sync_project_notes_fields(video_id)
        except InterruptedError:
            self.notes_storage.save_reconstruction_status(
                ReconstructionJobStatusResponse(
                    video_id=video_id,
                    project_id=project_id,
                    reconstruction_job_id=job_id,
                    status=NotesJobStageEnum.CANCELLED,
                    phase="Phase 6 (Reconstruction Cancelled)",
                    progress_percent=0.0,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    current_activity="Reconstruction job was cancelled safely.",
                    can_cancel=False,
                    can_retry=True,
                    updated_at=datetime.now(timezone.utc),
                )
            )
        except Exception as exc:
            self.notes_storage.save_reconstruction_status(
                ReconstructionJobStatusResponse(
                    video_id=video_id,
                    project_id=project_id,
                    reconstruction_job_id=job_id,
                    status=NotesJobStageEnum.FAILED,
                    phase="Phase 6 (Reconstruction Failed)",
                    progress_percent=0.0,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    current_activity="Board reconstruction encountered an error.",
                    error_detail=str(exc),
                    can_cancel=False,
                    can_retry=True,
                    updated_at=datetime.now(timezone.utc),
                )
            )
        finally:
            with _JOB_LOCK:
                _ACTIVE_FUTURES.pop(key, None)

    def get_reconstruction_status(self, video_id: str) -> ReconstructionJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        st = self._recover_if_interrupted_recon(safe_vid)
        live_ver = self._current_live_content_version(safe_vid)
        if st:
            st.is_outdated = bool(
                live_ver and st.source_content_version and st.source_content_version != live_ver
            )
            return st
        return ReconstructionJobStatusResponse(
            video_id=safe_vid,
            status=NotesJobStageEnum.WAITING,
            phase="Phase 6 (Awaiting Reconstruction)",
            progress_percent=0.0,
            current_activity=(
                "Ready to reconstruct chronological board notes."
                if live_ver
                else "Video content and OCR results are required before PDF generation."
            ),
            can_cancel=False,
            can_retry=bool(live_ver),
            is_outdated=False,
            source_content_version=live_ver,
            updated_at=datetime.now(timezone.utc),
        )

    def get_reconstructed_notes(
        self, video_id: str, review_only: bool = False
    ) -> ReconstructedNotesResponse:
        safe_vid = validate_video_id(video_id)
        notes = self.notes_storage.load_reconstruction(safe_vid)
        if not notes:
            # Ensure proper actionable 422 if video/OCR missing, or 404 if OCR ready but reconstruction hasn't run yet
            self._validate_prerequisites(safe_vid)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Reconstructed notes not yet generated for this video. Run Generate Notes first.",
            )
        live_ver = self._current_live_content_version(safe_vid)
        notes.is_outdated = bool(live_ver and notes.summary.source_content_version != live_ver)
        if review_only:
            filtered = [b for b in notes.blocks if b.review_status != "approved"]
            notes = notes.model_copy(update={"blocks": filtered})
        return notes

    def ensure_pdf_ready(
        self,
        video_id: str,
        req: PDFGenerationRequest | None = None,
    ) -> PDFJobStatusResponse:
        """
        Idempotently ensure an up-to-date, integrity-verified PDF exists in the requested
        output_mode for direct download without starting duplicate jobs or serving stale PDFs.
        """
        safe_vid = validate_video_id(video_id)
        req = req or PDFGenerationRequest()
        meta_path = resolve_safe_upload_path(self.settings.upload_path, f"{safe_vid}.meta.json")
        if not meta_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF download.",
            )

        info = self._resolve_live_version_info(safe_vid)
        if not info:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF download.",
            )
        _, _, live_ver = info
        self._recover_if_interrupted_pdf(safe_vid)
        pdf_key = f"pdf:{safe_vid}:{live_ver}:{req.output_mode.value}"

        with _JOB_LOCK:
            _prune_stale_futures_locked()
            if pdf_key in _ACTIVE_FUTURES:
                live_st = self.notes_storage.load_pdf_status(safe_vid)
                if live_st is not None:
                    return live_st
            if any(k.startswith(f"pdf:{safe_vid}:") for k in _ACTIVE_FUTURES):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Another PDF generation job is currently running for this video.",
                )

        # Perform disk history/reconstruction checks OUTSIDE _JOB_LOCK to avoid blocking status polls
        if not req.force_regenerate:
            history = self.notes_storage.load_pdf_history(safe_vid)
            candidate_items = [
                item
                for item in history
                if not item.is_outdated
                and item.output_mode == req.output_mode
                and item.source_content_version == live_ver
                and item.quality_gate_passed
            ]
            if candidate_items:
                rec_version = None
                existing_rec = self.notes_storage.load_reconstruction(safe_vid)
                if (
                    existing_rec
                    and not existing_rec.is_outdated
                    and existing_rec.summary.source_content_version == live_ver
                ):
                    rec_version = existing_rec.summary.reconstruction_version
                if rec_version is not None:
                    for item in candidate_items:
                        if item.reconstruction_version != rec_version:
                            continue
                        path = self.notes_storage.pdf_file_path(
                            safe_vid, item.pdf_job_id, item.output_mode.value, create=False
                        )
                        try:
                            is_valid_pdf = self.notes_storage.fast_verify_pdf_file(path, item.file_size_bytes)
                            if not is_valid_pdf and path.is_file():
                                is_valid_pdf = self.notes_storage.validate_pdf_integrity(path) >= 1
                            if is_valid_pdf:
                                ready_st = PDFJobStatusResponse(
                                    video_id=safe_vid,
                                    project_id=item.project_id or req.project_id,
                                    pdf_job_id=item.pdf_job_id,
                                    output_mode=req.output_mode,
                                    status=item.status,
                                    phase="Phase 6 (PDF Ready)",
                                    progress_percent=100.0,
                                    current_activity=f"Verified latest {req.output_mode.value} PDF ({item.page_count} page(s)) ready for download.",
                                    elapsed_seconds=item.generation_duration_seconds,
                                    pdf_ready=True,
                                    is_outdated=False,
                                    reused_reconstruction=True,
                                    source_content_version=live_ver,
                                    can_cancel=False,
                                    can_retry=True,
                                    latest_pdf=item,
                                    updated_at=datetime.now(timezone.utc),
                                )
                                self.notes_storage.save_pdf_status(ready_st)
                                return ready_st
                        except Exception:
                            continue

        return self.start_pdf_generation(
            safe_vid,
            PDFGenerationRequest(
                output_mode=req.output_mode,
                project_id=req.project_id,
                force_regenerate=True,
                include_timestamps=req.include_timestamps,
            ),
        )

    def start_pdf_generation(
        self,
        video_id: str,
        req: PDFGenerationRequest | None = None,
    ) -> PDFJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        req = req or PDFGenerationRequest()
        meta_path = resolve_safe_upload_path(self.settings.upload_path, f"{safe_vid}.meta.json")
        if not meta_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        info = self._resolve_live_version_info(safe_vid)
        if not info:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )
        _, _, live_ver = info

        # Duplicate concurrent job guard across video + content_version + output_mode
        self._recover_if_interrupted_pdf(safe_vid)
        pdf_key = f"pdf:{safe_vid}:{live_ver}:{req.output_mode.value}"
        with _JOB_LOCK:
            _prune_stale_futures_locked()
            if any(k.startswith(f"pdf:{safe_vid}:") and k == pdf_key for k in _ACTIVE_FUTURES):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"A PDF generation job in '{req.output_mode.value}' mode is already running for this content version.",
                )
            if any(k.startswith(f"pdf:{safe_vid}:") for k in _ACTIVE_FUTURES):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Another PDF generation job is currently running for this video.",
                )

            # Reuse existing up-to-date PDF if matching mode + version already valid unless force_regenerate
            history = self.notes_storage.load_pdf_history(safe_vid)
            if not req.force_regenerate:
                for item in history:
                    if item.output_mode == req.output_mode and item.source_content_version == live_ver:
                        path = self.notes_storage.pdf_file_path(safe_vid, item.pdf_job_id, item.output_mode.value, create=False)
                        if path.is_file():
                            reused_st = PDFJobStatusResponse(
                                video_id=safe_vid,
                                project_id=item.project_id or req.project_id,
                                pdf_job_id=item.pdf_job_id,
                                output_mode=req.output_mode,
                                status=item.status,
                                phase="Phase 6 (PDF Ready)",
                                progress_percent=100.0,
                                current_activity=f"Existing {req.output_mode.value} PDF ({item.page_count} page(s)) matches current OCR/corrections.",
                                elapsed_seconds=item.generation_duration_seconds,
                                pdf_ready=True,
                                is_outdated=False,
                                reused_reconstruction=True,
                                source_content_version=live_ver,
                                can_cancel=False,
                                can_retry=True,
                                latest_pdf=item,
                                updated_at=datetime.now(timezone.utc),
                            )
                            self.notes_storage.save_pdf_status(reused_st)
                            return reused_st

            pdf_job_id = f"pdf_{int(time.time())}_{req.output_mode.value[:3]}_{uuid4().hex[:4]}"
            cancel_event = threading.Event()
            init_st = PDFJobStatusResponse(
                video_id=safe_vid,
                project_id=req.project_id,
                pdf_job_id=pdf_job_id,
                output_mode=req.output_mode,
                status=NotesJobStageEnum.PREPARING_CONTENT,
                phase=f"Phase 6 (Preparing {req.output_mode.value} PDF)",
                progress_percent=10.0,
                current_activity="Queued chronological reconstruction check & PDF rendering.",
                elapsed_seconds=0.0,
                pdf_ready=False,
                is_outdated=False,
                reused_reconstruction=False,
                source_content_version=live_ver,
                can_cancel=True,
                can_retry=False,
                updated_at=datetime.now(timezone.utc),
            )
            self.notes_storage.save_pdf_status(init_st)
            fut = _PDF_EXECUTOR.submit(
                self._run_pdf_worker, safe_vid, pdf_job_id, req, live_ver, cancel_event
            )
            _ACTIVE_FUTURES[pdf_key] = {"future": fut, "cancel_event": cancel_event, "pdf_job_id": pdf_job_id}
            return init_st

    def _run_pdf_worker(
        self,
        video_id: str,
        pdf_job_id: str,
        req: PDFGenerationRequest,
        live_ver: str,
        cancel_event: threading.Event,
    ) -> None:
        pdf_key = f"pdf:{video_id}:{live_ver}:{req.output_mode.value}"
        started = time.monotonic()

        def _update(stage: NotesJobStageEnum, pct: float, activity: str, **extra) -> None:
            self.notes_storage.save_pdf_status(
                PDFJobStatusResponse(
                    video_id=video_id,
                    project_id=req.project_id,
                    pdf_job_id=pdf_job_id,
                    output_mode=req.output_mode,
                    status=stage,
                    phase=f"Phase 6 ({stage.value.replace('_', ' ').title()})",
                    progress_percent=pct,
                    current_activity=activity,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    source_content_version=live_ver,
                    can_cancel=stage in _ACTIVE_STAGES,
                    can_retry=stage not in _ACTIVE_STAGES,
                    updated_at=datetime.now(timezone.utc),
                    **extra,
                )
            )

        try:
            notes = None
            reused_rec = False
            existing_rec = self.notes_storage.load_reconstruction(video_id)
            vision_provider = self.settings.vision_provider_configured
            wants_vision_qa = bool(
                vision_provider
                and req.output_mode in {OutputModeEnum.BOARD_EXACT, OutputModeEnum.HYBRID}
            )
            existing_is_vision = bool(
                existing_rec and any(b.block_id.startswith("vqa_") for b in existing_rec.blocks)
            )
            if (
                existing_rec
                and existing_rec.summary.source_content_version == live_ver
                and (not wants_vision_qa or existing_is_vision)
            ):
                notes = existing_rec
                reused_rec = True
                _update(NotesJobStageEnum.PROCESSING_EQUATIONS, 45.0, "Reusing existing up-to-date board reconstruction.")
            elif req.output_mode == OutputModeEnum.ORIGINAL_SNAPSHOT:
                _update(NotesJobStageEnum.RECONSTRUCTING_BOARD, 35.0, "Selecting cleanest solved board slides per question...")
                notes = self.reconstruction_service.build_fast_visual_notes(
                    video_id=video_id,
                    project_id=req.project_id,
                    cancel_check=cancel_event.is_set,
                )
            elif wants_vision_qa:
                _update(
                    NotesJobStageEnum.RECONSTRUCTING_BOARD,
                    25.0,
                    f"Transcribing exact Hindi/English questions & board solutions with {vision_provider} Vision AI...",
                )
                last_cb_ts = [time.monotonic()]

                def _vision_progress(done: int, total: int, msg: str) -> None:
                    now_m = time.monotonic()
                    if done < total and (now_m - last_cb_ts[0]) < 1.5:
                        return
                    last_cb_ts[0] = now_m
                    frac = done / float(max(1, total))
                    pct = round(25.0 + frac * 42.0, 1)
                    _update(NotesJobStageEnum.RECONSTRUCTING_BOARD, min(67.0, pct), msg)

                notes = VisionNotesService(self.settings).build_vision_notes(
                    video_id=video_id,
                    project_id=req.project_id,
                    progress_callback=_vision_progress,
                    cancel_check=cancel_event.is_set,
                )
                if notes.total_blocks == 0:
                    has_ocr = bool(self.ocr_storage.get_latest_completed_run_id(video_id))
                    _update(
                        NotesJobStageEnum.RECONSTRUCTING_BOARD,
                        45.0,
                        (
                            "Vision AI found no readable slide text; falling back to local board reconstruction..."
                            if has_ocr
                            else "Vision AI found no readable slide text; falling back to clean board slides..."
                        ),
                    )
                    notes = (
                        self.reconstruction_service.reconstruct(
                            video_id=video_id,
                            project_id=req.project_id,
                            cancel_check=cancel_event.is_set,
                        )
                        if has_ocr
                        else self.reconstruction_service.build_fast_visual_notes(
                            video_id=video_id,
                            project_id=req.project_id,
                            cancel_check=cancel_event.is_set,
                        )
                    )
                notes = self.apply_saved_editor_state(video_id, notes)
            else:
                _update(NotesJobStageEnum.RECONSTRUCTING_BOARD, 25.0, "Reconstructing chronological lecture board states...")
                last_cb_ts = [time.monotonic()]

                def _recon_progress(done: int, total: int, msg: str) -> None:
                    now_m = time.monotonic()
                    if done < total and (now_m - last_cb_ts[0]) < 2.5:
                        return
                    last_cb_ts[0] = now_m
                    frac = done / float(max(1, total))
                    pct = round(25.0 + frac * 40.0, 1)
                    _update(NotesJobStageEnum.RECONSTRUCTING_BOARD, min(65.0, pct), msg)

                notes = self.reconstruction_service.reconstruct(
                    video_id=video_id,
                    project_id=req.project_id,
                    progress_callback=_recon_progress,
                    cancel_check=cancel_event.is_set,
                )
                notes = self.apply_saved_editor_state(video_id, notes)

            if cancel_event.is_set():
                raise InterruptedError("PDF generation cancelled.")

            _update(
                NotesJobStageEnum.GENERATING_PDF,
                70.0,
                f"Rendering A4 PDF ({req.output_mode.value}) across {notes.total_blocks} chronological blocks...",
                reused_reconstruction=reused_rec,
            )

            pdf_item = self.pdf_service.generate_pdf(
                notes=notes,
                output_mode=req.output_mode,
                pdf_job_id=pdf_job_id,
                include_timestamps=req.include_timestamps,
            )
            _update(
                NotesJobStageEnum.VALIDATING_PDF,
                92.0,
                "Validating PDF structure and page integrity...",
                reused_reconstruction=reused_rec,
            )
            self.notes_storage.validate_pdf_integrity(
                self.notes_storage.pdf_file_path(video_id, pdf_item.pdf_job_id, pdf_item.output_mode.value, create=False)
            )

            self.notes_storage.save_pdf_status(
                PDFJobStatusResponse(
                    video_id=video_id,
                    project_id=notes.project_id,
                    pdf_job_id=pdf_item.pdf_job_id,
                    output_mode=req.output_mode,
                    status=pdf_item.status,
                    phase="Phase 6 (PDF Ready)" if pdf_item.status == NotesJobStageEnum.COMPLETED else "Phase 6 (PDF Ready · Review Required)",
                    progress_percent=100.0,
                    current_activity=(
                        f"Generated {pdf_item.page_count}-page PDF ({req.output_mode.value}, "
                        f"{pdf_item.file_size_bytes / 1024:.1f} KB) with {pdf_item.total_blocks} items."
                    ),
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    pdf_ready=True,
                    is_outdated=False,
                    reused_reconstruction=reused_rec,
                    source_content_version=live_ver,
                    can_cancel=False,
                    can_retry=True,
                    latest_pdf=pdf_item,
                    updated_at=datetime.now(timezone.utc),
                )
            )
            self._sync_project_notes_fields(video_id)
        except InterruptedError:
            _update(NotesJobStageEnum.CANCELLED, 0.0, "PDF generation was cancelled safely.", pdf_ready=False)
        except Exception as exc:
            _update(
                NotesJobStageEnum.FAILED,
                0.0,
                "PDF generation failed.",
                pdf_ready=False,
                error_detail=str(exc),
            )
        finally:
            with _JOB_LOCK:
                _ACTIVE_FUTURES.pop(pdf_key, None)

    def cancel_pdf_job(self, video_id: str) -> PDFJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        with _JOB_LOCK:
            _prune_stale_futures_locked()
            matched = [v for k, v in _ACTIVE_FUTURES.items() if k.startswith(f"pdf:{safe_vid}:")]
            for entry in matched:
                entry["cancel_event"].set()
        st = self.get_pdf_status(safe_vid)
        if matched:
            st.current_activity = "Cancellation requested..."
        return st

    def retry_pdf_job(self, video_id: str) -> PDFJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        prev = self.get_pdf_status(safe_vid)
        return self.start_pdf_generation(
            safe_vid,
            PDFGenerationRequest(
                output_mode=prev.output_mode,
                project_id=prev.project_id,
                force_regenerate=True,
            ),
        )

    def get_pdf_status(self, video_id: str) -> PDFJobStatusResponse:
        safe_vid = validate_video_id(video_id)
        st = self._recover_if_interrupted_pdf(safe_vid)
        if st and st.status in _ACTIVE_STAGES:
            return st

        live_ver = self._current_live_content_version(safe_vid)
        history = self.notes_storage.load_pdf_history(safe_vid)

        latest_valid = None
        for item in history:
            path = self.notes_storage.pdf_file_path(safe_vid, item.pdf_job_id, item.output_mode.value, create=False)
            if path.is_file():
                is_stale = bool(live_ver and item.source_content_version != live_ver)
                item.is_outdated = is_stale
                item.stale_reason = (
                    "Manual OCR corrections or review edits were saved after this PDF was generated."
                    if is_stale
                    else None
                )
                latest_valid = item
                break

        if latest_valid:
            is_stale = latest_valid.is_outdated
            return PDFJobStatusResponse(
                video_id=safe_vid,
                project_id=latest_valid.project_id or (st.project_id if st else None),
                pdf_job_id=latest_valid.pdf_job_id,
                output_mode=latest_valid.output_mode,
                status=st.status if (st and st.status == NotesJobStageEnum.FAILED) else latest_valid.status,
                phase="Phase 6 (PDF Ready · Outdated)" if is_stale else ("Phase 6 (PDF Ready · Review Required)" if latest_valid.review_required_blocks > 0 else "Phase 6 (PDF Ready)"),
                progress_percent=100.0,
                current_activity=(
                    latest_valid.stale_reason
                    if is_stale and latest_valid.stale_reason
                    else f"{latest_valid.output_mode.value} PDF ready ({latest_valid.page_count} page(s), {latest_valid.file_size_bytes / 1024:.1f} KB)."
                ),
                elapsed_seconds=latest_valid.generation_duration_seconds,
                pdf_ready=True,
                is_outdated=is_stale,
                stale_reason=latest_valid.stale_reason,
                reused_reconstruction=True,
                source_content_version=live_ver,
                can_cancel=False,
                can_retry=True,
                error_detail=st.error_detail if st and st.status == NotesJobStageEnum.FAILED else None,
                latest_pdf=latest_valid,
                updated_at=latest_valid.created_at,
            )

        if st:
            return st

        return PDFJobStatusResponse(
            video_id=safe_vid,
            output_mode=OutputModeEnum.HYBRID,
            status=NotesJobStageEnum.WAITING,
            phase="Phase 6 (Awaiting Notes & PDF Generation)",
            progress_percent=0.0,
            current_activity=(
                "OCR results available. Ready to reconstruct board notes and generate PDF."
                if live_ver
                else "Video content and OCR results are required before PDF generation."
            ),
            pdf_ready=False,
            is_outdated=False,
            source_content_version=live_ver,
            can_cancel=False,
            can_retry=bool(live_ver),
            updated_at=datetime.now(timezone.utc),
        )

    def get_pdf_history(self, video_id: str) -> PDFHistoryResponse:
        safe_vid = validate_video_id(video_id)
        live_ver = self._current_live_content_version(safe_vid)
        history = self.notes_storage.load_pdf_history(safe_vid)
        valid_items = []
        for item in history:
            p = self.notes_storage.pdf_file_path(safe_vid, item.pdf_job_id, item.output_mode.value, create=False)
            if p.is_file():
                is_stale = bool(live_ver and item.source_content_version != live_ver)
                item.is_outdated = is_stale
                item.stale_reason = (
                    "Manual OCR corrections or review edits were saved after this PDF was generated."
                    if is_stale
                    else None
                )
                valid_items.append(item)
        return PDFHistoryResponse(
            video_id=safe_vid,
            project_id=valid_items[0].project_id if valid_items else None,
            current_content_version=live_ver,
            total_generated=len(valid_items),
            items=valid_items,
        )

    def get_overview(self, allowed_video_ids: set[str] | None = None) -> NotesOverviewStatsResponse:
        with _JOB_LOCK:
            _prune_stale_futures_locked()
            if allowed_video_ids is not None:
                running = sum(1 for k in _ACTIVE_FUTURES if k.split(":", 1)[0] in allowed_video_ids)
            else:
                running = len(_ACTIVE_FUTURES)
        return self.notes_storage.compute_overview(
            active_job_count=running,
            allowed_video_ids=allowed_video_ids,
        )

    def get_notes_summary_response(self, video_id: str) -> NotesResponse:
        safe_vid = validate_video_id(video_id)
        meta_path = resolve_safe_upload_path(self.settings.upload_path, f"{safe_vid}.meta.json")
        if not meta_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No uploaded video found for video_id '{safe_vid}'.",
            )
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        raw_mode = meta.get("output_mode")
        default_mode = OutputModeEnum(raw_mode) if raw_mode else None

        rec = self.notes_storage.load_reconstruction(safe_vid)
        pdf_st = self.get_pdf_status(safe_vid)
        live_ver = self._current_live_content_version(safe_vid)

        if not rec and not pdf_st.pdf_ready:
            return NotesResponse(
                video_id=safe_vid,
                status="awaiting_reconstruction" if live_ver else "awaiting_ai_pipeline",
                phase_notice=(
                    "OCR results are available. Click Generate Notes or Generate PDF in Phase 6 to create chronological board notes."
                    if live_ver
                    else "Video content and OCR results are required before PDF generation."
                ),
                output_mode=default_mode,
                generated_at=None,
                overall_confidence=None,
                blocks=[],
                pdf_ready=False,
            )

        blocks_out: list[NoteBlockSchema] = []
        if rec:
            for b in rec.blocks:
                blocks_out.append(
                    NoteBlockSchema(
                        step_index=b.sequence_number,
                        timestamp_seconds=b.timestamp_seconds,
                        block_type=b.block_type.value,
                        content=b.text_content or f"[{b.block_type.value.replace('_', ' ').title()}: image evidence preserved]",
                        confidence_score=round(max(0.0, min(1.0, b.ocr_confidence / 100.0)), 4),
                        needs_review=(b.review_status != "approved"),
                        formatted_timestamp=b.formatted_timestamp,
                        source_frame_id=b.source_frame_id,
                        image_url=b.image_url,
                        manual_correction_applied=(b.manual_correction_status == "corrected"),
                    )
                )

        overall_conf = (
            round(max(0.0, min(1.0, rec.summary.average_confidence / 100.0)), 4)
            if rec
            else None
        )
        latest_pdf = pdf_st.latest_pdf
        return NotesResponse(
            video_id=safe_vid,
            status=pdf_st.status.value if pdf_st.pdf_ready else (NotesJobStageEnum.REVIEW_REQUIRED.value if rec and rec.review_required_blocks > 0 else NotesJobStageEnum.COMPLETED.value),
            phase_notice=pdf_st.current_activity if pdf_st.pdf_ready else f"Chronological reconstruction complete ({len(blocks_out)} blocks). Generate a PDF to preview or download.",
            output_mode=latest_pdf.output_mode if latest_pdf else default_mode,
            generated_at=latest_pdf.created_at if latest_pdf else (rec.summary.generated_at if rec else None),
            overall_confidence=overall_conf,
            blocks=blocks_out,
            pdf_ready=pdf_st.pdf_ready,
            project_id=rec.project_id if rec else pdf_st.project_id,
            source_type=rec.source_type if rec else "file",
            latest_pdf_job_id=latest_pdf.pdf_job_id if latest_pdf else None,
            latest_pdf_mode=latest_pdf.output_mode if latest_pdf else None,
            pdf_outdated=pdf_st.is_outdated,
            total_blocks=len(blocks_out),
            review_required_blocks=rec.review_required_blocks if rec else 0,
            preview_url=latest_pdf.preview_url if latest_pdf else None,
            download_url=latest_pdf.download_url if latest_pdf else None,
            reconstruction_version=self.settings.notes_reconstruction_version,
        )
