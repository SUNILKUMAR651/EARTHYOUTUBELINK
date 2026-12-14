import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.database import get_engine, session_scope
from app.db.models import (
    Base,
    FrameRecord,
    NotesRecord,
    OCRRecord,
    PDFRecord,
    PasswordResetOtp,
    PasswordResetSession,
    PasswordResetToken,
    ProcessingJobRecord,
    ProjectRecord,
    SchemaMigration,
    VideoRecord,
)

logger = logging.getLogger(__name__)

CURRENT_SCHEMA_VERSION = "2026_12_15_003_phase9_password_reset_otp"

_INITIALIZED_DBS: set[str] = set()
_INIT_LOCK = threading.Lock()

ACTIVE_JOB_STATES = {
    "queued",
    "preparing",
    "validating",
    "metadata_extracted",
    "extracting_frames",
    "sampling",
    "detecting_changes",
    "deduplicating",
    "scoring_quality",
    "detecting_board_region",
    "preprocessing_images",
    "extracting_text",
    "reconstructing",
    "rendering_pdf",
    "generating_pdf",
    "running",
}


def _to_portable_rel(path_str: str, base_dir: Path) -> str:
    raw = str(path_str or "").strip()
    if not raw:
        return ""
    try:
        p = Path(raw).resolve()
        base_resolved = base_dir.resolve()
        if base_resolved in p.parents or p == base_resolved:
            return p.relative_to(base_resolved).as_posix()
        return p.name
    except Exception:
        return Path(raw).name


def run_migrations(settings: Settings) -> dict[str, int | str | bool]:
    """Create schema non-destructively and record applied migration version."""
    engine = get_engine(settings)
    Base.metadata.create_all(bind=engine)
    applied_now = False
    with session_scope(settings) as db:
        existing = db.get(SchemaMigration, CURRENT_SCHEMA_VERSION)
        if existing is None:
            db.add(
                SchemaMigration(
                    version=CURRENT_SCHEMA_VERSION,
                    description="Phase 9 users, sessions, projects, videos, jobs, frames, OCR, notes, and PDF metadata tables",
                )
            )
            applied_now = True
    return {"version": CURRENT_SCHEMA_VERSION, "newly_applied": applied_now}


def _sync_projects_from_json(db: Session, settings: Settings) -> int:
    store_path = (settings.output_path / "projects_store.json").resolve()
    if not store_path.is_file():
        return 0
    try:
        raw = json.loads(store_path.read_text(encoding="utf-8"))
        projects = raw.get("projects", []) if isinstance(raw, dict) else []
    except Exception:
        return 0

    inserted = 0
    for item in projects:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        pid = str(item["id"])
        rec = db.get(ProjectRecord, pid)
        if rec is None:
            db.add(
                ProjectRecord(
                    id=pid,
                    owner_user_id=item.get("ownerUserId") or None,
                    title=str(item.get("title") or pid),
                    subject=str(item.get("subject") or ""),
                    source_type=str(item.get("sourceType") or "file"),
                    backend_video_id=item.get("backendVideoId") or None,
                    youtube_url=str(item.get("youtubeUrl") or ""),
                    youtube_video_id=item.get("youtubeVideoId") or None,
                    status=str(item.get("status") or "configured"),
                    output_mode=str(item.get("outputMode") or "hybrid"),
                    quality=str(item.get("quality") or "balanced"),
                    payload_json=json.dumps(item),
                )
            )
            inserted += 1
    return inserted


def _sync_videos_from_uploads(db: Session, settings: Settings) -> int:
    upload_dir = settings.upload_path
    if not upload_dir.is_dir():
        return 0
    inserted = 0
    for meta_file in upload_dir.glob("*.meta.json"):
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        vid = str(data.get("video_id") or "").strip()
        if not vid or db.get(VideoRecord, vid) is not None:
            continue
        stored = str(data.get("stored_filename") or f"{vid}.mp4")
        db.add(
            VideoRecord(
                video_id=vid,
                owner_user_id=data.get("owner_user_id") or None,
                project_id=data.get("project_id") or None,
                original_filename=str(data.get("original_filename") or stored),
                stored_filename=stored,
                portable_rel_path=f"uploads/{stored}",
                duration_seconds=float(data.get("duration_seconds") or 0.0),
                width=int(data.get("width") or 0),
                height=int(data.get("height") or 0),
                file_size_bytes=int(data.get("file_size_bytes") or 0),
                processing_status=str(data.get("processing_status") or data.get("status") or "uploaded"),
                metadata_json=json.dumps(data),
            )
        )
        inserted += 1
    return inserted


def _sync_frames_and_notes_summary(db: Session, settings: Settings) -> tuple[int, int, int]:
    frames_inserted = 0
    notes_inserted = 0
    pdfs_inserted = 0

    frames_root = settings.frames_path
    if frames_root.is_dir():
        for vid_dir in frames_root.iterdir():
            if not vid_dir.is_dir():
                continue
            vid = vid_dir.name
            existing_count = db.scalar(
                select(func.count()).select_from(FrameRecord).where(FrameRecord.video_id == vid)
            ) or 0
            if existing_count > 0:
                continue
            manifest_path = vid_dir / "manifest.json"
            if not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                frames = manifest.get("frames", []) if isinstance(manifest, dict) else []
            except Exception:
                continue
            for f in frames:
                if not isinstance(f, dict) or not f.get("frame_id"):
                    continue
                fid = str(f["frame_id"])
                rel_path = _to_portable_rel(str(f.get("image_path") or f"frames/{vid}/selected/{fid}.png"), settings.frames_path.parent)
                db.add(
                    FrameRecord(
                        video_id=vid,
                        frame_id=fid,
                        timestamp_seconds=float(f.get("timestamp_seconds") or 0.0),
                        quality_score=float(f.get("quality_score") or 0.0),
                        status=str(f.get("review_status") or "selected"),
                        portable_rel_path=rel_path,
                        metadata_json=json.dumps(f),
                    )
                )
                frames_inserted += 1

    notes_root = settings.notes_path
    if notes_root.is_dir():
        for vid_dir in notes_root.iterdir():
            if not vid_dir.is_dir():
                continue
            vid = vid_dir.name
            if db.get(NotesRecord, vid) is None:
                recon_path = vid_dir / "reconstruction.json"
                edits_path = vid_dir / "notes_edits.json"
                if recon_path.is_file():
                    try:
                        recon = json.loads(recon_path.read_text(encoding="utf-8"))
                        blocks = recon.get("blocks", []) if isinstance(recon, dict) else []
                        edits_cnt = 0
                        if edits_path.is_file():
                            ed = json.loads(edits_path.read_text(encoding="utf-8"))
                            if isinstance(ed, dict):
                                edits_cnt = len(ed.get("block_edits", {}))
                        db.add(
                            NotesRecord(
                                video_id=vid,
                                owner_user_id=None,
                                reconstruction_version=str(recon.get("reconstruction_version") or settings.notes_reconstruction_version),
                                block_count=len(blocks),
                                manual_edits_count=edits_cnt,
                                summary_json=json.dumps(
                                    {
                                        "title": recon.get("title"),
                                        "subject": recon.get("subject"),
                                        "total_blocks": len(blocks),
                                    }
                                ),
                            )
                        )
                        notes_inserted += 1
                    except Exception:
                        pass

            hist_path = vid_dir / "pdf_history.json"
            if hist_path.is_file():
                try:
                    hist_raw = json.loads(hist_path.read_text(encoding="utf-8"))
                    items = hist_raw.get("items", []) if isinstance(hist_raw, dict) else (hist_raw if isinstance(hist_raw, list) else [])
                except Exception:
                    items = []
                for item in items:
                    if not isinstance(item, dict) or not item.get("pdf_job_id"):
                        continue
                    jid = str(item["pdf_job_id"])
                    if db.get(PDFRecord, jid) is not None:
                        continue
                    rel_pdf = _to_portable_rel(str(item.get("file_path") or f"outputs/notes/{vid}/pdfs/{jid}/notes_{item.get('output_mode', 'hybrid')}.pdf"), settings.output_path.parent)
                    db.add(
                        PDFRecord(
                            pdf_job_id=jid,
                            video_id=vid,
                            owner_user_id=None,
                            output_mode=str(item.get("output_mode") or "hybrid"),
                            portable_rel_path=rel_pdf,
                            page_count=int(item.get("page_count") or 0),
                            file_size_bytes=int(item.get("file_size_bytes") or 0),
                            quality_gate_passed=bool(item.get("quality_gate_passed", True)),
                            is_outdated=bool(item.get("is_outdated", False)),
                        )
                    )
                    pdfs_inserted += 1

    return frames_inserted, notes_inserted, pdfs_inserted


def sync_legacy_json_to_db(settings: Settings) -> dict[str, int]:
    """Safely backfill relational tables from legacy Phase 1-8.3 file stores without changing ownership."""
    with session_scope(settings) as db:
        proj_cnt = _sync_projects_from_json(db, settings)
        vid_cnt = _sync_videos_from_uploads(db, settings)
        frm_cnt, notes_cnt, pdf_cnt = _sync_frames_and_notes_summary(db, settings)
    return {
        "projects_imported": proj_cnt,
        "videos_imported": vid_cnt,
        "frames_imported": frm_cnt,
        "notes_imported": notes_cnt,
        "pdfs_imported": pdf_cnt,
    }


def mark_interrupted_jobs_on_startup(settings: Settings) -> int:
    """Transition any in-flight processing jobs from previous server processes to 'interrupted'."""
    recovered = 0
    current_pid = os.getpid()
    now_iso = datetime.now(timezone.utc).isoformat()
    with session_scope(settings) as db:
        rows = db.scalars(
            select(ProcessingJobRecord).where(ProcessingJobRecord.status.in_(ACTIVE_JOB_STATES))
        ).all()
        for job in rows:
            if job.worker_pid is None or job.worker_pid != current_pid:
                job.status = "interrupted"
                job.stage_label = "Interrupted by server restart — ready to retry"
                if not job.error_message:
                    job.error_message = "Server restarted before job completed. Use Retry to continue safely."
                recovered += 1

    # Also reconcile legacy JSON status files left active from a crashed process
    for glob_root, pattern in [
        (settings.frames_path, "*/status.json"),
        (settings.ocr_path, "*/status.json"),
        (settings.notes_path, "*/reconstruction_status.json"),
        (settings.notes_path, "*/pdf_status.json"),
    ]:
        if not glob_root.is_dir():
            continue
        for status_file in glob_root.glob(pattern):
            try:
                raw = json.loads(status_file.read_text(encoding="utf-8"))
                st = str(raw.get("status") or "").lower()
                if st in ACTIVE_JOB_STATES:
                    raw["status"] = "interrupted"
                    raw["updated_at"] = now_iso
                    raw["message"] = (
                        "Interrupted by server restart. Click Retry to resume cleanly without losing completed work."
                    )
                    status_file.write_text(json.dumps(raw, indent=2), encoding="utf-8")
                    recovered += 1
            except Exception:
                continue

    if recovered:
        logger.info("Startup job recovery marked %d interrupted job(s).", recovered)
    return recovered


def ensure_database_initialized(settings: Settings) -> None:
    """Fast idempotent per-DB-URL initialization safe to invoke from HTTP request dependencies."""
    db_url = settings.resolved_database_url
    if db_url in _INITIALIZED_DBS:
        return
    with _INIT_LOCK:
        if db_url in _INITIALIZED_DBS:
            return
        run_migrations(settings)
        sync_legacy_json_to_db(settings)
        _INITIALIZED_DBS.add(db_url)


def initialize_database(settings: Settings) -> dict[str, int | str | bool]:
    """Run migrations, sync legacy JSON artifacts into DB, and reconcile interrupted jobs on startup."""
    mig = run_migrations(settings)
    synced = sync_legacy_json_to_db(settings)
    recovered = mark_interrupted_jobs_on_startup(settings)
    _INITIALIZED_DBS.add(settings.resolved_database_url)
    return {
        **mig,
        **synced,
        "interrupted_jobs_recovered": recovered,
    }
