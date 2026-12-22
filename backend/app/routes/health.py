from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.services.ffmpeg_service import FFmpegService
from app.services.ocr_service import OCRService

router = APIRouter(tags=["Health"])


def _check_opencv_available() -> bool:
    try:
        import cv2  # noqa: F401

        return True
    except Exception:
        return False


@router.get("/", summary="API v1 welcome endpoint")
async def read_api_root(settings: Settings = Depends(get_settings)) -> dict:
    return {
        "message": "Welcome to BoardVerse AI Backend API",
        "app_name": settings.app_name,
        "version": settings.app_version,
        "api_prefix": settings.api_v1_prefix,
        "phase": "Phase 7 - Board Reconstruction & PDF Studio",
        "docs_url": "/docs",
    }


@router.get("/health", summary="Backend health check")
def health_check(settings: Settings = Depends(get_settings)) -> dict:
    ffmpeg_status = FFmpegService(settings).check_availability()
    ocr_status = OCRService(settings).check_availability()
    return {
        "status": "healthy",
        "service": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
        "phase": "Phase 7",
        "ffmpeg_available": ffmpeg_status["ffmpeg_available"],
        "ffprobe_available": ffmpeg_status["ffprobe_available"],
        "opencv_available": _check_opencv_available(),
        "ocr_engine": ocr_status.engine,
        "ocr_available": ocr_status.available,
        "ocr_engine_version": ocr_status.version,
        "ocr_languages": ocr_status.languages,
        "pdf_engine": "fpdf2+uharfbuzz",
        "pdf_available": True,
        "devanagari_shaping": True,
        "youtube_api_key_configured": bool(settings.youtube_api_key.strip()),
        "vision_ai_configured": settings.vision_provider_configured is not None,
        "vision_ai_provider": settings.vision_provider_configured,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
