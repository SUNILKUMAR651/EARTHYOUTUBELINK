from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select

from app.config import Settings, get_settings
from app.db.database import session_scope
from app.db.migrations import ensure_database_initialized
from app.db.models import ProjectRecord, VideoRecord
from app.schemas.auth_schema import UserProfileSchema
from app.services.auth_service import AuthService


def extract_bearer_or_cookie_token(request: Request, settings: Settings) -> str | None:
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(settings.auth_cookie_name, "").strip()
    return cookie_token or None


def get_current_user_optional(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> UserProfileSchema | None:
    token = extract_bearer_or_cookie_token(request, settings)
    if not token:
        return None
    return AuthService(settings).authenticate_token(token)


def require_authenticated_user(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> UserProfileSchema | None:
    """
    Enforce authentication when settings.auth_required is True (default in live & production).
    If a Bearer/session token is provided even when auth_required=False, it is still validated.
    """
    token = extract_bearer_or_cookie_token(request, settings)
    if not token:
        if settings.auth_required:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required. Please sign in to access this resource.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return None
    return AuthService(settings).authenticate_token(token)


def assert_project_access(
    settings: Settings,
    user: UserProfileSchema | None,
    project_id: str,
) -> None:
    if user is None:
        return
    ensure_database_initialized(settings)
    with session_scope(settings) as db:
        proj = db.get(ProjectRecord, project_id)
        if proj is not None and proj.owner_user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to access this project.",
            )


def assert_video_access(
    settings: Settings,
    user: UserProfileSchema | None,
    video_id: str,
) -> None:
    if user is None:
        return
    ensure_database_initialized(settings)
    with session_scope(settings) as db:
        vid = db.get(VideoRecord, video_id)
        if vid is not None:
            if vid.owner_user_id != user.id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You do not have permission to access this lecture video.",
                )
            return
        # Fallback check via project mapping
        proj = db.scalar(select(ProjectRecord).where(ProjectRecord.backend_video_id == video_id))
        if proj is not None and proj.owner_user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to access this lecture video.",
            )


def get_user_video_ids(settings: Settings, user: UserProfileSchema | None) -> set[str] | None:
    """Return owned video_ids for an authenticated user, or None when running unauthenticated legacy mode."""
    if user is None:
        return None
    ensure_database_initialized(settings)
    with session_scope(settings) as db:
        vid_ids = set(
            db.scalars(select(VideoRecord.video_id).where(VideoRecord.owner_user_id == user.id)).all()
        )
        proj_vid_ids = set(
            v
            for v in db.scalars(
                select(ProjectRecord.backend_video_id).where(
                    ProjectRecord.owner_user_id == user.id,
                    ProjectRecord.backend_video_id.is_not(None),
                )
            ).all()
            if v
        )
        return vid_ids | proj_vid_ids
