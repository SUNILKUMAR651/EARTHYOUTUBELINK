r"""
Administrator-only local project and media ownership transfer utility for BoardVerse AI.

Usage (from C:\Projects\TubePaper AI\backend):
  .\venv\Scripts\python.exe scripts\transfer_project_ownership.py --from-email <old-owner-email> --to-email <new-owner-email>

Preserves both user accounts, project IDs, videos, frames, OCR results, manual corrections,
notes, and generated PDFs while updating all related database and metadata ownership records.
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select

from app.config import get_settings
from app.db.database import session_scope
from app.db.migrations import ensure_database_initialized
from app.db.models import (
    NotesRecord,
    PDFRecord,
    ProcessingJobRecord,
    ProjectRecord,
    User,
    VideoRecord,
)


def transfer_user_project_ownership(
    from_email: str,
    to_email: str,
    settings=None,
) -> dict[str, object]:
    """Transfer all projects and linked asset ownership from one existing user to another."""
    active_settings = settings or get_settings()
    ensure_database_initialized(active_settings)

    src_email = from_email.strip().lower()
    dst_email = to_email.strip().lower()
    if src_email == dst_email:
        raise ValueError("Source and destination email addresses must be different.")

    now = datetime.now(timezone.utc)
    transferred_project_ids: list[str] = []
    transferred_video_ids: set[str] = set()
    updated_counts = {
        "projects": 0,
        "videos": 0,
        "notes_records": 0,
        "pdf_records": 0,
        "processing_jobs": 0,
        "projects_store_json": 0,
        "upload_meta_json": 0,
    }

    with session_scope(active_settings) as db:
        old_user = db.scalar(select(User).where(User.email == src_email))
        if old_user is None:
            raise LookupError(f"Source account '{src_email}' was not found in the active database.")
        new_user = db.scalar(select(User).where(User.email == dst_email))
        if new_user is None or not new_user.is_active:
            raise LookupError(f"Destination account '{dst_email}' was not found or is inactive.")

        old_uid = old_user.id
        new_uid = new_user.id

        # 1. Transfer projects owned by old_uid
        projects = db.scalars(
            select(ProjectRecord).where(ProjectRecord.owner_user_id == old_uid)
        ).all()
        for proj in projects:
            proj.owner_user_id = new_uid
            proj.updated_at = now
            if proj.backend_video_id:
                transferred_video_ids.add(proj.backend_video_id)
            try:
                payload = json.loads(proj.payload_json or "{}")
                if isinstance(payload, dict):
                    payload["ownerUserId"] = new_uid
                    proj.payload_json = json.dumps(payload)
            except Exception:
                pass
            transferred_project_ids.append(proj.id)
            updated_counts["projects"] += 1

        # 2. Transfer videos owned by old_uid or referenced by transferred projects
        videos = db.scalars(select(VideoRecord)).all()
        for vid in videos:
            if vid.owner_user_id == old_uid or vid.video_id in transferred_video_ids:
                transferred_video_ids.add(vid.video_id)
                if vid.owner_user_id != new_uid:
                    vid.owner_user_id = new_uid
                    vid.updated_at = now
                    updated_counts["videos"] += 1

        # 3. Transfer notes_records owned by old_uid or attached to transferred videos
        for note in db.scalars(select(NotesRecord)).all():
            if note.owner_user_id == old_uid or (
                note.owner_user_id is None and note.video_id in transferred_video_ids
            ):
                note.owner_user_id = new_uid
                note.updated_at = now
                updated_counts["notes_records"] += 1

        # 4. Transfer pdf_records owned by old_uid or attached to transferred videos
        for pdf in db.scalars(select(PDFRecord)).all():
            if pdf.owner_user_id == old_uid or (
                pdf.owner_user_id is None and pdf.video_id in transferred_video_ids
            ):
                pdf.owner_user_id = new_uid
                updated_counts["pdf_records"] += 1

        # 5. Transfer processing_jobs owned by old_uid or linked to transferred projects/videos
        project_id_set = set(transferred_project_ids)
        for job in db.scalars(select(ProcessingJobRecord)).all():
            matches_project = job.project_id in project_id_set
            matches_video = job.video_id in transferred_video_ids
            if job.owner_user_id == old_uid or (
                job.owner_user_id is None and (matches_project or matches_video)
            ):
                job.owner_user_id = new_uid
                job.updated_at = now
                updated_counts["processing_jobs"] += 1

    # 6. Keep projects_store.json synchronized safely
    store_path = (active_settings.output_path / "projects_store.json").resolve()
    if store_path.is_file():
        raw = json.loads(store_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("projects"), list):
            changed = False
            for item in raw["projects"]:
                if not isinstance(item, dict):
                    continue
                if item.get("id") in transferred_project_ids or item.get("ownerUserId") == old_uid:
                    item["ownerUserId"] = new_uid
                    updated_counts["projects_store_json"] += 1
                    changed = True
            if changed:
                store_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    # 7. Keep upload .meta.json files synchronized safely
    for meta_file in active_settings.upload_path.glob("*.meta.json"):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            continue
        vid_id = meta.get("video_id")
        if meta.get("owner_user_id") == old_uid or (
            vid_id in transferred_video_ids and meta.get("owner_user_id") != new_uid
        ):
            meta["owner_user_id"] = new_uid
            meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            updated_counts["upload_meta_json"] += 1

    return {
        "from_email": src_email,
        "from_user_id": old_uid,
        "to_email": dst_email,
        "to_user_id": new_uid,
        "project_ids": transferred_project_ids,
        "video_ids": sorted(transferred_video_ids),
        "updated_counts": updated_counts,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Transfer BoardVerse AI project ownership between existing user accounts."
    )
    parser.add_argument("--from-email", required=True, help="Current owner email address.")
    parser.add_argument("--to-email", required=True, help="Target registered owner email address.")
    args = parser.parse_args()

    try:
        result = transfer_user_project_ownership(args.from_email, args.to_email)
    except (ValueError, LookupError) as exc:
        print(f"[BoardVerse Transfer] ERROR: {exc}")
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
