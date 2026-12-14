from datetime import datetime

from pydantic import BaseModel, Field


class UserRegisterRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(default="", max_length=160)


class UserLoginRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)


class UserProfileSchema(BaseModel):
    id: str
    email: str
    full_name: str
    role: str
    is_active: bool
    created_at: datetime


class AuthSessionResponse(BaseModel):
    user: UserProfileSchema
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    legacy_claimable_count: int = 0


class LegacyClaimRequest(BaseModel):
    recovery_code: str = Field(..., min_length=4, max_length=128)


class LegacyClaimResponse(BaseModel):
    claimed_projects: int
    claimed_videos: int
    message: str


class UserSettingsPayload(BaseModel):
    settings: dict = Field(default_factory=dict)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)


class ForgotPasswordResponse(BaseModel):
    status: str
    email_delivery_configured: bool
    message: str
    cooldown_seconds: int = 60
    otp_ttl_seconds: int = 300


class VerifyResetOtpRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=255)
    otp: str = Field(..., min_length=6, max_length=6, pattern=r"^\d{6}$")


class VerifyResetOtpResponse(BaseModel):
    status: str
    reset_session_token: str
    expires_in_seconds: int
    message: str


class ResetPasswordRequest(BaseModel):
    reset_session_token: str = Field(..., min_length=16, max_length=512)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)


class ResetPasswordResponse(BaseModel):
    status: str
    message: str


class PasswordRecoveryCapabilitiesResponse(BaseModel):
    email_delivery_configured: bool
    otp_ttl_seconds: int
    otp_max_attempts: int
    reset_session_ttl_seconds: int
    resend_cooldown_seconds: int
    local_reset_supported: bool = True
    message: str
