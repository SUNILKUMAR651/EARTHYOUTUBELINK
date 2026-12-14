r"""
Non-destructive Phase 9 database migration & legacy ownership recovery CLI.

Usage (from backend/):
  .\venv\Scripts\python.exe scripts/migrate_phase9_db.py
  .\venv\Scripts\python.exe scripts/migrate_phase9_db.py --claim-owner user@example.com
"""

import argparse
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select

from app.config import get_settings
from app.db.database import session_scope
from app.db.migrations import initialize_database
from app.db.models import User
from app.services.auth_service import AuthService


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize/migrate BoardVerse AI database safely.")
    parser.add_argument(
        "--claim-owner",
        default="",
        help="Optional registered user email to explicitly claim unowned legacy local projects.",
    )
    args = parser.parse_args()

    settings = get_settings()
    summary = initialize_database(settings)
    print(f"[BoardVerse DB] Initialized schema={summary['version']} newly_applied={summary['newly_applied']}")
    print(
        f"[BoardVerse DB] Synced legacy records: projects={summary['projects_imported']} "
        f"videos={summary['videos_imported']} frames={summary['frames_imported']} "
        f"notes={summary['notes_imported']} pdfs={summary['pdfs_imported']} "
        f"recovered_jobs={summary['interrupted_jobs_recovered']}"
    )

    if args.claim_owner.strip():
        target_email = args.claim_owner.strip().lower()
        with session_scope(settings) as db:
            user = db.scalar(select(User).where(User.email == target_email))
            if user is None:
                print(f"[BoardVerse DB] ERROR: User '{target_email}' is not registered yet.")
                return 1
            user_id = user.id
        res = AuthService(settings).claim_legacy_projects(
            user_id=user_id,
            recovery_code=settings.resolved_legacy_recovery_code,
        )
        print(f"[BoardVerse DB] {res.message}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
