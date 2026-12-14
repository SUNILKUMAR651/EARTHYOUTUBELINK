r"""
Administrator-only local password recovery utility for an existing BoardVerse AI account.

Usage (from C:\Projects\TubePaper AI\backend):
  .\venv\Scripts\python.exe scripts\reset_user_password.py --email <registered-user-email>

Preserves all projects, user IDs, videos, OCR results, and PDFs without resetting the database.
Also invalidates any active login sessions, OTPs, and password reset sessions cleanly.
"""

import argparse
import getpass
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
    PasswordResetOtp,
    PasswordResetSession,
    PasswordResetToken,
    User,
    UserSession,
)
from app.services.auth_service import AuthService
from app.utils.security_utils import hash_password


def reset_existing_user_password(
    email: str,
    new_password: str,
    settings=None,
) -> str:
    """Update password_hash and invalidate OTPs, reset sessions, and active login sessions cleanly."""
    if len(new_password) < 8:
        raise ValueError("Password must be at least 8 characters long.")

    active_settings = settings or get_settings()
    ensure_database_initialized(active_settings)
    normalized = email.strip().lower()
    now = datetime.now(timezone.utc)

    with session_scope(active_settings) as db:
        user = db.scalar(select(User).where(User.email == normalized))
        if user is None:
            raise LookupError(f"No registered account found for '{normalized}'.")
        user.password_hash = hash_password(new_password)
        user.updated_at = now
        for otp in db.scalars(
            select(PasswordResetOtp).where(
                PasswordResetOtp.user_id == user.id,
                PasswordResetOtp.used_at.is_(None),
            )
        ).all():
            otp.used_at = now
        for rs in db.scalars(
            select(PasswordResetSession).where(
                PasswordResetSession.user_id == user.id,
                PasswordResetSession.used_at.is_(None),
            )
        ).all():
            rs.used_at = now
        for tok in db.scalars(
            select(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id,
                PasswordResetToken.used_at.is_(None),
            )
        ).all():
            tok.used_at = now
        for sess in db.scalars(
            select(UserSession).where(
                UserSession.user_id == user.id,
                UserSession.revoked_at.is_(None),
            )
        ).all():
            sess.revoked_at = now

    AuthService.reset_rate_limiter()
    return user.id


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Administrator-only local password recovery utility for an existing BoardVerse AI account."
    )
    parser.add_argument("--email", required=True, help="Registered account email address.")
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read new password from stdin instead of interactive prompt.",
    )
    args = parser.parse_args()

    if args.password_stdin:
        new_pw = sys.stdin.readline().rstrip("\r\n")
    else:
        new_pw = getpass.getpass("Enter new password (min 8 characters): ")
        confirm_pw = getpass.getpass("Confirm new password: ")
        if new_pw != confirm_pw:
            print("[BoardVerse Auth] ERROR: Passwords do not match.")
            return 1

    try:
        user_id = reset_existing_user_password(args.email, new_pw)
    except (ValueError, LookupError) as exc:
        print(f"[BoardVerse Auth] ERROR: {exc}")
        return 1

    print(
        f"[BoardVerse Auth] Password reset completed for '{args.email.strip().lower()}' "
        f"(user_id={user_id}). All existing projects, videos, OCR results, and PDFs remain preserved."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
