import hmac
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import func, select

from app.config import Settings
from app.db.database import session_scope
from app.db.migrations import ensure_database_initialized
from app.db.models import (
    NotesRecord,
    PDFRecord,
    ProcessingJobRecord,
    ProjectRecord,
    User,
    UserSession,
    UserSetting,
    VideoRecord,
)
from app.schemas.auth_schema import (
    AuthSessionResponse,
    LegacyClaimResponse,
    UserProfileSchema,
)
from app.utils.security_utils import (
    SlidingWindowRateLimiter,
    hash_password,
    hash_token,
    sign_session_token,
    verify_password,
    verify_session_token,
)

logger = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_LOGIN_LIMITER = SlidingWindowRateLimiter()


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class AuthService:
    """User registration, login, session management, rate limiting, and ownership recovery."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        ensure_database_initialized(settings)

    @staticmethod
    def reset_rate_limiter() -> None:
        _LOGIN_LIMITER.reset()

    @staticmethod
    def _normalize_email(email: str) -> str:
        cleaned = email.strip().lower()
        if not EMAIL_RE.match(cleaned):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please enter a valid email address.",
            )
        return cleaned

    @staticmethod
    def _to_profile(user: User) -> UserProfileSchema:
        return UserProfileSchema(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            is_active=user.is_active,
            created_at=_as_utc(user.created_at),
        )

    def _legacy_claimable_count(self) -> int:
        with session_scope(self.settings) as db:
            proj_cnt = db.scalar(
                select(func.count()).select_from(ProjectRecord).where(ProjectRecord.owner_user_id.is_(None))
            ) or 0
            vid_cnt = db.scalar(
                select(func.count()).select_from(VideoRecord).where(VideoRecord.owner_user_id.is_(None))
            ) or 0
            return int(max(proj_cnt, vid_cnt))

    def _create_session(self, user: User) -> AuthSessionResponse:
        session_id = str(uuid4())
        expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=max(60, int(self.settings.auth_session_ttl_seconds))
        )
        token = sign_session_token(
            session_id=session_id,
            user_id=user.id,
            expires_at_epoch=int(expires_at.timestamp()),
            secret=self.settings.resolved_auth_secret,
        )
        with session_scope(self.settings) as db:
            db.add(
                UserSession(
                    id=session_id,
                    user_id=user.id,
                    token_hash=hash_token(token),
                    expires_at=expires_at,
                )
            )
        return AuthSessionResponse(
            user=self._to_profile(user),
            access_token=token,
            token_type="bearer",
            expires_at=expires_at,
            legacy_claimable_count=self._legacy_claimable_count(),
        )

    def register(self, email: str, password: str, full_name: str = "") -> AuthSessionResponse:
        normalized = self._normalize_email(email)
        if len(password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password must be at least 8 characters long.",
            )
        clean_name = full_name.strip()[:160] or normalized.split("@", 1)[0]
        user_id = str(uuid4())
        pw_hash = hash_password(password)

        with session_scope(self.settings) as db:
            existing = db.scalar(select(User).where(User.email == normalized))
            if existing is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An account with this email already exists.",
                )
            user = User(
                id=user_id,
                email=normalized,
                full_name=clean_name,
                password_hash=pw_hash,
                role="student",
                is_active=True,
            )
            db.add(user)
            db.add(UserSetting(user_id=user_id, settings_json="{}"))
            db.flush()
            db.refresh(user)

        return self._create_session(user)

    def login(self, email: str, password: str, client_ip: str = "unknown") -> AuthSessionResponse:
        normalized = self._normalize_email(email)
        limiter_key = f"login:{client_ip}:{normalized}"
        allowed, retry_after = _LOGIN_LIMITER.check_and_record(
            limiter_key,
            max_attempts=self.settings.auth_login_max_attempts,
            window_seconds=self.settings.auth_login_window_seconds,
        )
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Too many login attempts. Please wait {retry_after} seconds and try again.",
                headers={"Retry-After": str(retry_after)},
            )

        with session_scope(self.settings) as db:
            user = db.scalar(select(User).where(User.email == normalized))
            if user is None or not user.is_active or not verify_password(password, user.password_hash):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid email or password.",
                )

        # Reset brute-force counter on successful authentication
        _LOGIN_LIMITER.reset(limiter_key)
        return self._create_session(user)

    def authenticate_token(self, token: str) -> UserProfileSchema:
        payload = verify_session_token(token, self.settings.resolved_auth_secret)
        if payload is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication session has expired or is invalid. Please sign in again.",
            )

        tok_hash = hash_token(token)
        now = datetime.now(timezone.utc)
        with session_scope(self.settings) as db:
            session_row = db.scalar(
                select(UserSession).where(
                    UserSession.id == str(payload["sid"]),
                    UserSession.user_id == str(payload["uid"]),
                    UserSession.token_hash == tok_hash,
                )
            )
            if session_row is None or session_row.revoked_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session is no longer active. Please sign in again.",
                )
            if _as_utc(session_row.expires_at) <= now:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Authentication session expired. Please sign in again.",
                )
            user = db.get(User, str(payload["uid"]))
            if user is None or not user.is_active:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User account is unavailable.",
                )
            return self._to_profile(user)

    def logout(self, token: str | None) -> None:
        if not token:
            return
        tok_hash = hash_token(token)
        now = datetime.now(timezone.utc)
        with session_scope(self.settings) as db:
            row = db.scalar(select(UserSession).where(UserSession.token_hash == tok_hash))
            if row is not None and row.revoked_at is None:
                row.revoked_at = now

    def get_user_settings(self, user_id: str) -> dict:
        with session_scope(self.settings) as db:
            row = db.get(UserSetting, user_id)
            if row is None:
                return {}
            try:
                parsed = json.loads(row.settings_json or "{}")
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}

    def update_user_settings(self, user_id: str, settings_payload: dict) -> dict:
        with session_scope(self.settings) as db:
            row = db.get(UserSetting, user_id)
            serialized = json.dumps(settings_payload)
            if row is None:
                db.add(UserSetting(user_id=user_id, settings_json=serialized))
            else:
                row.settings_json = serialized
        return settings_payload

    def claim_legacy_projects(self, user_id: str, recovery_code: str) -> LegacyClaimResponse:
        expected = self.settings.resolved_legacy_recovery_code
        provided = recovery_code.strip()
        if not provided or not hmac.compare_digest(provided, expected):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid recovery code. Unowned local projects were not assigned.",
            )

        claimed_projects = 0
        claimed_videos = 0
        with session_scope(self.settings) as db:
            for proj in db.scalars(select(ProjectRecord).where(ProjectRecord.owner_user_id.is_(None))).all():
                proj.owner_user_id = user_id
                try:
                    payload = json.loads(proj.payload_json or "{}")
                    if isinstance(payload, dict):
                        payload["ownerUserId"] = user_id
                        proj.payload_json = json.dumps(payload)
                except Exception:
                    pass
                claimed_projects += 1

            for vid in db.scalars(select(VideoRecord).where(VideoRecord.owner_user_id.is_(None))).all():
                vid.owner_user_id = user_id
                claimed_videos += 1

            for note in db.scalars(select(NotesRecord).where(NotesRecord.owner_user_id.is_(None))).all():
                note.owner_user_id = user_id

            for pdf in db.scalars(select(PDFRecord).where(PDFRecord.owner_user_id.is_(None))).all():
                pdf.owner_user_id = user_id

            for job in db.scalars(select(ProcessingJobRecord).where(ProcessingJobRecord.owner_user_id.is_(None))).all():
                job.owner_user_id = user_id

        # Keep projects_store.json and .meta.json in sync safely
        store_path = (self.settings.output_path / "projects_store.json").resolve()
        if store_path.is_file():
            try:
                raw = json.loads(store_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("projects"), list):
                    changed = False
                    for item in raw["projects"]:
                        if isinstance(item, dict) and not item.get("ownerUserId"):
                            item["ownerUserId"] = user_id
                            changed = True
                    if changed:
                        store_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
            except Exception:
                pass

        for meta_file in self.settings.upload_path.glob("*.meta.json"):
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and not meta.get("owner_user_id"):
                    meta["owner_user_id"] = user_id
                    meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            except Exception:
                pass

        return LegacyClaimResponse(
            claimed_projects=claimed_projects,
            claimed_videos=claimed_videos,
            message=(
                f"Safely recovered ownership of {claimed_projects} legacy project(s) "
                f"and {claimed_videos} lecture video(s)."
            ),
        )
