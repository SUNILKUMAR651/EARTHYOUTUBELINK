from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(BACKEND_ROOT / ".env")


class Settings(BaseSettings):
    """Application settings loaded from environment variables and backend/.env."""

    app_name: str = "BoardVerse AI API"
    app_version: str = "1.0.0"
    environment: str = "development"
    api_v1_prefix: str = "/api/v1"
    host: str = "0.0.0.0"
    port: int = 8000
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    upload_dir: str = "uploads"
    output_dir: str = "outputs"
    prepared_dir: str = "outputs/prepared"
    max_upload_size_mb: int = 500
    allowed_video_extensions: str = ".mp4,.mov,.webm,.mkv,.avi"
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    youtube_api_key: str = ""
    authorized_media_dir: str = ""
    ytdlp_path: str = "yt-dlp"
    ytdlp_max_height: int = 720
    ytdlp_cookies_file: str = ""
    ytdlp_proxy: str = ""
    ytdlp_force_ipv4: bool = True
    enable_ytdlp_ingestion: bool = False

    # Phase 4: Intelligent Frame Extraction configuration
    frame_auto_extract_on_upload: bool = True
    frame_storage_path: str = "frames"
    frame_default_mode: str = "balanced"
    frame_balanced_sample_fps: float = 2.0
    frame_high_quality_sample_fps: float = 5.0
    frame_max_accuracy_sample_fps: float = 10.0
    frame_output_format: str = "jpg"
    frame_png_compression: int = 1
    frame_jpeg_quality: int = 92
    frame_thumbnail_width: int = 320
    frame_max_concurrent_jobs: int = 1
    frame_processing_timeout_seconds: int = 7200
    frame_pre_transition_buffer_seconds: float = 2.0
    frame_min_free_disk_mb: int = 1024
    frame_visual_change_threshold: float = 0.055
    frame_localized_change_threshold: float = 0.025
    frame_erasure_drop_threshold: float = 0.14
    frame_scene_transition_threshold: float = 0.24
    frame_duplicate_ssim_threshold: float = 0.985
    frame_duplicate_phash_max_distance: int = 4
    frame_blur_laplacian_threshold: float = 65.0
    frame_periodic_checkpoint_seconds: float = 15.0
    frame_motion_stabilize_enabled: bool = True
    frame_motion_step_threshold: float = 0.018
    frame_motion_max_wait_seconds: float = 2.2

    # Phase 5 & 5.1: Intelligent Board Region Detection, Preprocessing & Local OCR
    ocr_engine: str = "tesseract"
    tesseract_path: str = "tesseract"
    tessdata_dir: str = "assets/tessdata"
    ocr_languages: str = "eng+hin"
    ocr_auto_run_after_extraction: bool = False
    ocr_confidence_threshold: float = 80.0
    ocr_max_concurrent_jobs: int = 2
    ocr_batch_size: int = 12
    ocr_storage_path: str = "ocr"
    ocr_processing_timeout_seconds: int = 3600
    ocr_enable_banner_exclusion: bool = True
    ocr_enable_teacher_masking: bool = True
    ocr_enable_multiframe_recovery: bool = True
    ocr_region_retry_threshold: float = 84.0

    # Phase 6: Intelligent Board Reconstruction & Professional PDF Generation
    notes_storage_path: str = "outputs/notes"
    fonts_cache_path: str = "assets/fonts"
    notes_max_concurrent_jobs: int = 1
    notes_default_pdf_mode: str = "board-exact"
    notes_min_free_disk_mb: int = 256
    notes_reconstruction_version: str = "8.5"

    # Optional Vision AI Transcription (Exact Hindi + English Questions & Handwritten Board Solutions)
    gemini_api_key: str = ""
    gemini_vision_model: str = "gemini-3.5-flash-lite"
    openai_api_key: str = ""
    openai_vision_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    vision_max_workers: int = 4
    vision_request_timeout_seconds: float = 45.0

    # Phase 9: Database, Authentication, Security & Resource Limits
    database_url: str = ""
    database_echo: bool = False
    auth_required: bool = True
    auth_secret_key: str = ""
    auth_session_ttl_seconds: int = 86400
    auth_cookie_name: str = "bv_session"
    auth_cookie_secure: bool = False
    auth_login_max_attempts: int = 5
    auth_login_window_seconds: int = 60
    password_reset_otp_ttl_seconds: int = 300
    password_reset_otp_max_attempts: int = 5
    password_reset_session_ttl_seconds: int = 300
    password_reset_cooldown_seconds: int = 60
    password_reset_max_requests: int = 5
    password_reset_window_seconds: int = 900
    frontend_base_url: str = "http://localhost:3000"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    api_rate_limit_requests: int = 300
    api_rate_limit_window_seconds: int = 60
    legacy_recovery_code: str = ""
    max_video_duration_seconds: int = 14400
    allow_private_media_urls: bool = False

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def vision_provider_configured(self) -> str | None:
        if self.gemini_api_key.strip():
            return "gemini"
        if self.openai_api_key.strip():
            return "openai"
        return None

    @property
    def allowed_origins_list(self) -> list[str]:
        return [
            origin.strip()
            for origin in self.allowed_origins.split(",")
            if origin.strip()
        ]

    @property
    def allowed_extensions_set(self) -> set[str]:
        return {
            ext.strip().lower()
            for ext in self.allowed_video_extensions.split(",")
            if ext.strip()
        }

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def upload_path(self) -> Path:
        path = (BACKEND_ROOT / self.upload_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def output_path(self) -> Path:
        path = (BACKEND_ROOT / self.output_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def prepared_path(self) -> Path:
        path = (BACKEND_ROOT / self.prepared_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def frames_path(self) -> Path:
        raw_path = Path(self.frame_storage_path)
        path = raw_path.resolve() if raw_path.is_absolute() else (BACKEND_ROOT / raw_path).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def ocr_path(self) -> Path:
        raw_path = Path(self.ocr_storage_path)
        path = raw_path.resolve() if raw_path.is_absolute() else (BACKEND_ROOT / raw_path).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def notes_path(self) -> Path:
        raw_path = Path(self.notes_storage_path)
        path = raw_path.resolve() if raw_path.is_absolute() else (BACKEND_ROOT / raw_path).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def fonts_path(self) -> Path:
        raw_path = Path(self.fonts_cache_path)
        path = raw_path.resolve() if raw_path.is_absolute() else (BACKEND_ROOT / raw_path).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def authorized_media_path(self) -> Path | None:
        raw = self.authorized_media_dir.strip()
        if not raw:
            return None
        raw_path = Path(raw)
        path = raw_path.resolve() if raw_path.is_absolute() else (BACKEND_ROOT / raw_path).resolve()
        return path if path.is_dir() else None

    def _ytdlp_cookies_candidates(self) -> list[Path]:
        candidates: list[Path] = []
        raw = self.ytdlp_cookies_file.strip()
        if raw:
            raw_path = Path(raw)
            candidates.append(raw_path.resolve() if raw_path.is_absolute() else (BACKEND_ROOT / raw_path).resolve())
        candidates.append((self.upload_path.parent / "youtube_cookies.txt").resolve())
        candidates.append((self.output_path / "youtube_cookies.txt").resolve())
        return candidates

    @staticmethod
    def _is_valid_netscape_cookies_file(path: Path) -> bool:
        try:
            if not path.is_file() or path.stat().st_size == 0:
                return False
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return False
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("#HttpOnly_"):
                line = line[len("#HttpOnly_"):]
            elif line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                domain = parts[0].lower()
                if "youtube." in domain or "youtu.be" in domain or "google." in domain:
                    return True
        return False

    @property
    def resolved_ytdlp_cookies_file(self) -> Path | None:
        for path in self._ytdlp_cookies_candidates():
            if self._is_valid_netscape_cookies_file(path):
                return path
        return None

    @property
    def invalid_ytdlp_cookies_file(self) -> Path | None:
        for path in self._ytdlp_cookies_candidates():
            if path.is_file() and path.stat().st_size > 0 and not self._is_valid_netscape_cookies_file(path):
                return path
        return None

    @property
    def resolved_tessdata_dir(self) -> Path | None:
        candidates = []
        raw = self.tessdata_dir.strip()
        if raw:
            raw_path = Path(raw)
            candidates.append(raw_path.resolve() if raw_path.is_absolute() else (BACKEND_ROOT / raw_path).resolve())
        candidates.append((BACKEND_ROOT / "assets" / "tessdata").resolve())
        for path in candidates:
            if path.is_dir() and any(path.glob("*.traineddata")):
                return path
        return None

    @property
    def effective_smtp_from_email(self) -> str:
        return self.smtp_from_email.strip() or self.smtp_username.strip()

    @property
    def smtp_configured(self) -> bool:
        host = self.smtp_host.strip()
        if not host or not self.effective_smtp_from_email:
            return False
        if "gmail" in host.lower():
            return bool(self.smtp_username.strip() and self.smtp_password.strip())
        return True

    @property
    def resolved_database_url(self) -> str:
        raw = self.database_url.strip()
        if raw:
            return raw
        db_file = (self.output_path / "boardverse.db").resolve()
        return f"sqlite:///{db_file.as_posix()}"

    @property
    def resolved_auth_secret(self) -> str:
        raw = self.auth_secret_key.strip()
        if raw:
            return raw
        secret_file = (self.output_path / ".auth_secret.key").resolve()
        if secret_file.is_file():
            stored = secret_file.read_text(encoding="utf-8").strip()
            if len(stored) >= 32:
                return stored
        import secrets

        generated = secrets.token_urlsafe(48)
        secret_file.write_text(generated, encoding="utf-8")
        return generated

    @property
    def resolved_legacy_recovery_code(self) -> str:
        raw = self.legacy_recovery_code.strip()
        if raw:
            return raw
        code_file = (self.output_path / ".legacy_recovery.code").resolve()
        if code_file.is_file():
            stored = code_file.read_text(encoding="utf-8").strip()
            if stored:
                return stored
        import secrets

        generated = f"BV-{secrets.token_hex(6).upper()}"
        code_file.write_text(generated, encoding="utf-8")
        return generated


@lru_cache
def get_settings() -> Settings:
    return Settings()
