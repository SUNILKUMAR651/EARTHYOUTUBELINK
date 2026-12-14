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

    # Phase 4: Intelligent Frame Extraction configuration
    frame_auto_extract_on_upload: bool = True
    frame_storage_path: str = "frames"
    frame_default_mode: str = "balanced"
    frame_balanced_sample_fps: float = 2.0
    frame_high_quality_sample_fps: float = 5.0
    frame_max_accuracy_sample_fps: float = 10.0
    frame_output_format: str = "png"
    frame_png_compression: int = 4
    frame_jpeg_quality: int = 95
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
    ocr_languages: str = "eng+hin"
    ocr_auto_run_after_extraction: bool = False
    ocr_confidence_threshold: float = 80.0
    ocr_max_concurrent_jobs: int = 1
    ocr_batch_size: int = 8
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
    notes_default_pdf_mode: str = "hybrid"
    notes_min_free_disk_mb: int = 256
    notes_reconstruction_version: str = "8.3"

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
