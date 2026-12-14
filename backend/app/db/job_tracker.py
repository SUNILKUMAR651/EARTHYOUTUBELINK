import json
import os

from app.config import Settings
from app.db.database import session_scope
from app.db.migrations import run_migrations
from app.db.models import ProcessingJobRecord


def sync_processing_job(
    settings: Settings,
    *,
    job_id: str,
    job_type: str,
    video_id: str | None,
    status_val: str,
    progress_percent: int = 0,
    stage_label: str = "",
    error_message: str | None = None,
    payload: dict | None = None,
    project_id: str | None = None,
    owner_user_id: str | None = None,
) -> None:
    """Persist background job state into SQLite/PostgreSQL processing_jobs safely."""
    if not job_id:
        return
    try:
        run_migrations(settings)
        with session_scope(settings) as db:
            rec = db.get(ProcessingJobRecord, job_id)
            serialized = json.dumps(payload) if payload is not None else "{}"
            pid = os.getpid()
            if rec is None:
                db.add(
                    ProcessingJobRecord(
                        job_id=job_id,
                        job_type=job_type,
                        video_id=video_id,
                        project_id=project_id,
                        owner_user_id=owner_user_id,
                        status=status_val,
                        progress_percent=int(progress_percent or 0),
                        stage_label=stage_label[:255],
                        error_message=error_message,
                        worker_pid=pid,
                        payload_json=serialized,
                    )
                )
            else:
                rec.status = status_val
                rec.progress_percent = int(progress_percent or 0)
                rec.stage_label = stage_label[:255]
                rec.error_message = error_message
                rec.worker_pid = pid
                if payload is not None:
                    rec.payload_json = serialized
    except Exception:
        pass
