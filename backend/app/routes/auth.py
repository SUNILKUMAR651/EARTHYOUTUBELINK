from fastapi import APIRouter, Depends, Request, Response, status

from app.config import Settings, get_settings
from app.dependencies.auth import extract_bearer_or_cookie_token, require_authenticated_user
from app.schemas.auth_schema import (
    AuthSessionResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LegacyClaimRequest,
    LegacyClaimResponse,
    PasswordRecoveryCapabilitiesResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    UserLoginRequest,
    UserProfileSchema,
    UserRegisterRequest,
    UserSettingsPayload,
    VerifyResetOtpRequest,
    VerifyResetOtpResponse,
)
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication (Phase 9)"])


def get_auth_service(settings: Settings = Depends(get_settings)) -> AuthService:
    return AuthService(settings)


def _set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        max_age=max(60, int(settings.auth_session_ttl_seconds)),
        httponly=True,
        samesite="lax",
        secure=bool(settings.auth_cookie_secure),
        path="/",
    )


@router.post(
    "/register",
    response_model=AuthSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new BoardVerse AI account and start an authenticated session",
)
def register_user(
    payload: UserRegisterRequest,
    response: Response,
    settings: Settings = Depends(get_settings),
    service: AuthService = Depends(get_auth_service),
) -> AuthSessionResponse:
    session = service.register(
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
    )
    _set_session_cookie(response, settings, session.access_token)
    return session


@router.post(
    "/login",
    response_model=AuthSessionResponse,
    summary="Authenticate user credentials with rate limiting and return session token",
)
def login_user(
    payload: UserLoginRequest,
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    service: AuthService = Depends(get_auth_service),
) -> AuthSessionResponse:
    client_ip = request.client.host if request.client else "unknown"
    session = service.login(
        email=payload.email,
        password=payload.password,
        client_ip=client_ip,
    )
    _set_session_cookie(response, settings, session.access_token)
    return session


@router.post(
    "/logout",
    summary="Revoke the active authentication session and clear session cookies",
)
def logout_user(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings),
    service: AuthService = Depends(get_auth_service),
) -> dict:
    token = extract_bearer_or_cookie_token(request, settings)
    service.logout(token)
    response.delete_cookie(key=settings.auth_cookie_name, path="/")
    return {"status": "logged_out"}


@router.get(
    "/me",
    response_model=UserProfileSchema,
    summary="Return the currently authenticated user profile",
)
def get_me(
    request: Request,
    settings: Settings = Depends(get_settings),
    service: AuthService = Depends(get_auth_service),
) -> UserProfileSchema:
    token = extract_bearer_or_cookie_token(request, settings)
    if not token:
        user = require_authenticated_user(request, settings)
        if user is None:
            from fastapi import HTTPException

            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated.",
            )
        return user
    return service.authenticate_token(token)


@router.get(
    "/settings",
    response_model=UserSettingsPayload,
    summary="Load persisted workspace settings for the authenticated user",
)
def get_user_settings(
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: AuthService = Depends(get_auth_service),
) -> UserSettingsPayload:
    if user is None:
        return UserSettingsPayload(settings={})
    return UserSettingsPayload(settings=service.get_user_settings(user.id))


@router.put(
    "/settings",
    response_model=UserSettingsPayload,
    summary="Persist workspace settings for the authenticated user",
)
def update_user_settings(
    payload: UserSettingsPayload,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: AuthService = Depends(get_auth_service),
) -> UserSettingsPayload:
    if user is None:
        return payload
    return UserSettingsPayload(settings=service.update_user_settings(user.id, payload.settings))


@router.post(
    "/claim-legacy-projects",
    response_model=LegacyClaimResponse,
    summary="Safely claim ownership of unowned pre-Phase-9 local projects using the server recovery code",
)
def claim_legacy_projects(
    payload: LegacyClaimRequest,
    user: UserProfileSchema | None = Depends(require_authenticated_user),
    service: AuthService = Depends(get_auth_service),
) -> LegacyClaimResponse:
    if user is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in first to claim existing local projects.",
        )
    return service.claim_legacy_projects(user.id, payload.recovery_code)


@router.get(
    "/recovery-capabilities",
    response_model=PasswordRecoveryCapabilitiesResponse,
    summary="Report whether SMTP email password recovery is configured cleanly on this backend",
)
def get_recovery_capabilities(
    service: AuthService = Depends(get_auth_service),
) -> PasswordRecoveryCapabilitiesResponse:
    return service.get_recovery_capabilities()


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    summary="Send a cryptographically generated 6-digit password reset OTP via configured SMTP",
)
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> ForgotPasswordResponse:
    client_ip = request.client.host if request.client else "unknown"
    return service.request_password_reset_otp(email=payload.email, client_ip=client_ip)


@router.post(
    "/verify-reset-otp",
    response_model=VerifyResetOtpResponse,
    summary="Verify a 6-digit OTP (5-min expiry, max 5 attempts) and issue a short-lived single-use reset session",
)
def verify_reset_otp(
    payload: VerifyResetOtpRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> VerifyResetOtpResponse:
    client_ip = request.client.host if request.client else "unknown"
    return service.verify_reset_otp(email=payload.email, otp=payload.otp, client_ip=client_ip)


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    summary="Reset password using a verified single-use reset session and invalidate prior sessions",
)
def reset_password(
    payload: ResetPasswordRequest,
    service: AuthService = Depends(get_auth_service),
) -> ResetPasswordResponse:
    return service.reset_password_with_session(
        reset_session_token=payload.reset_session_token,
        new_password=payload.new_password,
        confirm_password=payload.confirm_password,
    )
