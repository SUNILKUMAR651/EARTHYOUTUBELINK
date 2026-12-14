import hmac
import json
import logging
import re
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import func, select

from app.config import Settings
from app.db.database import session_scope
from app.db.migrations import ensure_database_initialized
from app.db.models import (
    NotesRecord,
    PDFRecord,
    PasswordResetOtp,
    PasswordResetSession,
    PasswordResetToken,
    ProcessingJobRecord,
    ProjectRecord,
    User,
    UserSession,
    UserSetting,
    VideoRecord,
)
from app.schemas.auth_schema import (
    AuthSessionResponse,
    ForgotPasswordResponse,
    LegacyClaimResponse,
    PasswordRecoveryCapabilitiesResponse,
    ResetPasswordResponse,
    UserProfileSchema,
    VerifyResetOtpResponse,
)
from app.utils.security_utils import (
    SlidingWindowRateLimiter,
    generate_numeric_otp,
    hash_keyed_value,
    hash_password,
    hash_token,
    sign_session_token,
    verify_keyed_value,
    verify_password,
    verify_session_token,
)

logger = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
OTP_RE = re.compile(r"^\d{6}$")
_LOGIN_LIMITER = SlidingWindowRateLimiter()
_RESET_REQUEST_LIMITER = SlidingWindowRateLimiter()
_RESET_COOLDOWN_LIMITER = SlidingWindowRateLimiter()
_OTP_VERIFY_LIMITER = SlidingWindowRateLimiter()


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
        _RESET_REQUEST_LIMITER.reset()
        _RESET_COOLDOWN_LIMITER.reset()
        _OTP_VERIFY_LIMITER.reset()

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

    def get_recovery_capabilities(self) -> PasswordRecoveryCapabilitiesResponse:
        smtp_ready = self.settings.smtp_configured
        return PasswordRecoveryCapabilitiesResponse(
            email_delivery_configured=smtp_ready,
            otp_ttl_seconds=max(60, int(self.settings.password_reset_otp_ttl_seconds)),
            otp_max_attempts=max(1, int(self.settings.password_reset_otp_max_attempts)),
            reset_session_ttl_seconds=max(60, int(self.settings.password_reset_session_ttl_seconds)),
            resend_cooldown_seconds=max(5, int(self.settings.password_reset_cooldown_seconds)),
            local_reset_supported=True,
            message=(
                "6-digit email OTP verification (5-minute expiry, 5-attempt limit) is enabled via SMTP."
                if smtp_ready
                else (
                    "Email-based 6-digit OTP delivery is pending Gmail SMTP / App Password configuration "
                    "in backend/.env. Administrators can recover access via scripts/reset_user_password.py."
                )
            ),
        )

    def _send_reset_otp_email(self, recipient_email: str, otp_code: str) -> None:
        ttl_minutes = max(1, round(self.settings.password_reset_otp_ttl_seconds / 60))
        msg = EmailMessage()
        msg["Subject"] = "BoardVerse AI — Password Reset Verification Code (OTP)"
        msg["From"] = self.settings.effective_smtp_from_email
        msg["To"] = recipient_email
        msg.set_content(
            "You requested a password reset for your BoardVerse AI account.\n\n"
            f"Your 6-digit verification code (OTP): {otp_code}\n\n"
            f"This code expires in {ttl_minutes} minutes and allows up to "
            f"{max(1, int(self.settings.password_reset_otp_max_attempts))} verification attempts.\n\n"
            "Do not share this code with anyone. If you did not request a password reset, you can safely ignore this email."
        )

        host = self.settings.smtp_host.strip()
        port = int(self.settings.smtp_port)
        if self.settings.smtp_use_ssl:
            with smtplib.SMTP_SSL(host, port, timeout=15) as server:
                if self.settings.smtp_username.strip():
                    server.login(self.settings.smtp_username.strip(), self.settings.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                if self.settings.smtp_use_tls:
                    server.starttls()
                if self.settings.smtp_username.strip():
                    server.login(self.settings.smtp_username.strip(), self.settings.smtp_password)
                server.send_message(msg)

    @staticmethod
    def _invalidate_user_recovery_artifacts(db, user_id: str, now: datetime) -> None:
        for prev_otp in db.scalars(
            select(PasswordResetOtp).where(
                PasswordResetOtp.user_id == user_id,
                PasswordResetOtp.used_at.is_(None),
            )
        ).all():
            prev_otp.used_at = now
        for prev_sess in db.scalars(
            select(PasswordResetSession).where(
                PasswordResetSession.user_id == user_id,
                PasswordResetSession.used_at.is_(None),
            )
        ).all():
            prev_sess.used_at = now
        for prev_tok in db.scalars(
            select(PasswordResetToken).where(
                PasswordResetToken.user_id == user_id,
                PasswordResetToken.used_at.is_(None),
            )
        ).all():
            prev_tok.used_at = now

    def request_password_reset_otp(
        self,
        email: str,
        client_ip: str = "unknown",
    ) -> ForgotPasswordResponse:
        normalized = self._normalize_email(email)

        cooldown_secs = max(5, int(self.settings.password_reset_cooldown_seconds))
        cd_ok, cd_retry = _RESET_COOLDOWN_LIMITER.check_and_record(
            f"reset_cd:{client_ip}:{normalized}",
            max_attempts=1,
            window_seconds=cooldown_secs,
        )
        if not cd_ok:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {cd_retry} seconds before requesting another OTP.",
                headers={"Retry-After": str(cd_retry)},
            )

        ip_rate_ok, ip_retry = _RESET_REQUEST_LIMITER.check_and_record(
            f"reset_rate:{client_ip}",
            max_attempts=self.settings.password_reset_max_requests,
            window_seconds=self.settings.password_reset_window_seconds,
        )
        if not ip_rate_ok:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Too many OTP requests from this network. Wait {ip_retry} seconds and try again.",
                headers={"Retry-After": str(ip_retry)},
            )

        email_rate_ok, email_retry = _RESET_REQUEST_LIMITER.check_and_record(
            f"reset_email:{normalized}",
            max_attempts=self.settings.password_reset_max_requests,
            window_seconds=self.settings.password_reset_window_seconds,
        )
        if not email_rate_ok:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Too many OTP requests for this email. Wait {email_retry} seconds and try again.",
                headers={"Retry-After": str(email_retry)},
            )

        if not self.settings.smtp_configured:
            # Never simulate or pretend an email was delivered when SMTP is unavailable
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Email OTP delivery is pending Gmail SMTP / App Password configuration on this server. "
                    "Configure SMTP_* environment variables or ask an administrator to run scripts/reset_user_password.py."
                ),
            )

        now = datetime.now(timezone.utc)
        otp_ttl_secs = max(60, int(self.settings.password_reset_otp_ttl_seconds))
        max_attempts = max(1, int(self.settings.password_reset_otp_max_attempts))
        expires_at = now + timedelta(seconds=otp_ttl_secs)
        otp_code = generate_numeric_otp(6)
        otp_id = str(uuid4())
        secret = self.settings.resolved_auth_secret
        target_email: str | None = None

        with session_scope(self.settings) as db:
            user = db.scalar(select(User).where(User.email == normalized))
            if user is not None and user.is_active:
                self._invalidate_user_recovery_artifacts(db, user.id, now)
                otp_hash = hash_keyed_value(
                    otp_code,
                    secret,
                    context=f"otp:{user.id}:{otp_id}",
                )
                db.add(
                    PasswordResetOtp(
                        id=otp_id,
                        user_id=user.id,
                        otp_hash=otp_hash,
                        attempts=0,
                        max_attempts=max_attempts,
                        expires_at=expires_at,
                    )
                )
                target_email = user.email
            else:
                # Constant-work dummy hash computation to avoid timing leaks on unknown emails
                hash_keyed_value(otp_code, secret, context="otp:dummy")

        if target_email:
            try:
                self._send_reset_otp_email(target_email, otp_code)
            except Exception as exc:
                with session_scope(self.settings) as db:
                    failed_otp = db.get(PasswordResetOtp, otp_id)
                    if failed_otp is not None:
                        failed_otp.used_at = datetime.now(timezone.utc)
                logger.warning("SMTP OTP delivery failed: %s", type(exc).__name__)
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Unable to send verification OTP email via configured SMTP server. Verify Gmail App Password and SMTP settings.",
                ) from exc

        return ForgotPasswordResponse(
            status="ok",
            email_delivery_configured=True,
            cooldown_seconds=cooldown_secs,
            otp_ttl_seconds=otp_ttl_secs,
            message=(
                "If an account matches that email address, a 6-digit verification code "
                "(valid for 5 minutes) has been sent."
            ),
        )

    def verify_reset_otp(
        self,
        email: str,
        otp: str,
        client_ip: str = "unknown",
    ) -> VerifyResetOtpResponse:
        normalized = self._normalize_email(email)
        clean_otp = otp.strip()
        if not OTP_RE.match(clean_otp):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Enter a valid 6-digit verification code.",
            )

        ip_ok, ip_retry = _OTP_VERIFY_LIMITER.check_and_record(
            f"otp_verify_ip:{client_ip}",
            max_attempts=20,
            window_seconds=max(60, int(self.settings.password_reset_window_seconds)),
        )
        if not ip_ok:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Too many verification attempts. Wait {ip_retry} seconds and try again.",
                headers={"Retry-After": str(ip_retry)},
            )

        now = datetime.now(timezone.utc)
        secret = self.settings.resolved_auth_secret
        session_ttl = max(60, int(self.settings.password_reset_session_ttl_seconds))
        session_expires = now + timedelta(seconds=session_ttl)
        raw_reset_session = secrets.token_urlsafe(32)
        too_many_attempts = False
        invalid_reason: str | None = None

        with session_scope(self.settings) as db:
            user = db.scalar(select(User).where(User.email == normalized))
            otp_row = None
            if user is not None and user.is_active:
                otp_row = db.scalar(
                    select(PasswordResetOtp)
                    .where(
                        PasswordResetOtp.user_id == user.id,
                        PasswordResetOtp.used_at.is_(None),
                    )
                    .order_by(PasswordResetOtp.created_at.desc())
                )

            if user is None or not user.is_active or otp_row is None:
                verify_keyed_value(clean_otp, "0" * 64, secret, context="otp:dummy")
                invalid_reason = "Invalid or expired verification code. Request a new 6-digit OTP and try again."
            elif _as_utc(otp_row.expires_at) <= now:
                otp_row.used_at = now
                invalid_reason = "Verification code has expired (5-minute limit). Request a new 6-digit OTP."
            elif int(otp_row.attempts) >= int(otp_row.max_attempts):
                otp_row.used_at = now
                too_many_attempts = True
                invalid_reason = "Maximum incorrect OTP attempts reached. Request a new 6-digit OTP."
            elif not verify_keyed_value(
                clean_otp,
                otp_row.otp_hash,
                secret,
                context=f"otp:{user.id}:{otp_row.id}",
            ):
                otp_row.attempts = int(otp_row.attempts) + 1
                if otp_row.attempts >= int(otp_row.max_attempts):
                    otp_row.used_at = now
                    too_many_attempts = True
                    invalid_reason = "Maximum incorrect OTP attempts (5) reached. Request a new 6-digit OTP."
                else:
                    invalid_reason = "Invalid or expired verification code. Check the 6-digit code and try again."
            else:
                # Valid OTP: consume OTP, clear prior reset sessions, issue single-use short-lived reset session
                otp_row.used_at = now
                for prev_sess in db.scalars(
                    select(PasswordResetSession).where(
                        PasswordResetSession.user_id == user.id,
                        PasswordResetSession.used_at.is_(None),
                    )
                ).all():
                    prev_sess.used_at = now
                db.add(
                    PasswordResetSession(
                        id=str(uuid4()),
                        user_id=user.id,
                        otp_id=otp_row.id,
                        token_hash=hash_keyed_value(
                            raw_reset_session,
                            secret,
                            context="reset_session",
                        ),
                        expires_at=session_expires,
                    )
                )

        if invalid_reason is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS if too_many_attempts else status.HTTP_400_BAD_REQUEST,
                detail=invalid_reason,
            )

        return VerifyResetOtpResponse(
            status="verified",
            reset_session_token=raw_reset_session,
            expires_in_seconds=session_ttl,
            message="OTP verified. Set your new password within 5 minutes.",
        )

    def reset_password_with_session(
        self,
        reset_session_token: str,
        new_password: str,
        confirm_password: str,
    ) -> ResetPasswordResponse:
        if len(new_password) < 8:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="New password must be at least 8 characters long.",
            )
        if new_password != confirm_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="New password and confirm password do not match.",
            )

        clean_token = reset_session_token.strip()
        if not clean_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Verified password reset session is missing. Verify your 6-digit OTP first.",
            )

        secret = self.settings.resolved_auth_secret
        tok_hash = hash_keyed_value(clean_token, secret, context="reset_session")
        now = datetime.now(timezone.utc)
        error_detail: str | None = None

        with session_scope(self.settings) as db:
            row = db.scalar(
                select(PasswordResetSession).where(PasswordResetSession.token_hash == tok_hash)
            )
            if row is None or row.used_at is not None:
                error_detail = "Your password reset session is invalid or has already been used. Request a new OTP."
            elif _as_utc(row.expires_at) <= now:
                row.used_at = now
                error_detail = "Your password reset session has expired. Verify a new OTP to continue."
            else:
                user = db.get(User, row.user_id)
                if user is None or not user.is_active:
                    error_detail = "Account associated with this reset session is unavailable."
                else:
                    user.password_hash = hash_password(new_password)
                    user.updated_at = now
                    row.used_at = now
                    self._invalidate_user_recovery_artifacts(db, user.id, now)
                    for sess in db.scalars(
                        select(UserSession).where(
                            UserSession.user_id == user.id,
                            UserSession.revoked_at.is_(None),
                        )
                    ).all():
                        sess.revoked_at = now

        if error_detail is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error_detail,
            )

        _LOGIN_LIMITER.reset()
        _OTP_VERIFY_LIMITER.reset()
        return ResetPasswordResponse(
            status="password_reset",
            message="Password updated successfully. Sign in with your new password.",
        )
