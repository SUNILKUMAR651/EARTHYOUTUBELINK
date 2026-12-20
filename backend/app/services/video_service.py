import json
import logging
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import BackgroundTasks, HTTPException, UploadFile, status

from app.config import Settings
from app.db.database import session_scope
from app.db.migrations import ensure_database_initialized
from app.db.models import VideoRecord
from app.schemas.video_schema import (
    OutputModeEnum,
    ProcessingQualityEnum,
    VideoMetadataResponse,
    VideoProcessingStatusEnum,
    VideoStatusResponse,
    VideoUploadResponse,
)
from app.services.ffmpeg_service import FFmpegService, FFprobeVideoMetadata
from app.services.frame_storage_service import FrameStorageService
from app.utils.file_utils import (
    resolve_safe_upload_path,
    save_upload_file_chunked,
    validate_video_id,
)
from app.utils.security_utils import validate_public_http_url

logger = logging.getLogger(__name__)
_VIDEO_META_LOCK = threading.RLock()

STATUS_PROGRESS_MAP: dict[VideoProcessingStatusEnum, tuple[int, str]] = {
    VideoProcessingStatusEnum.UPLOADED: (25, "Phase 3 (File Uploaded)"),
    VideoProcessingStatusEnum.VALIDATING: (45, "Phase 3 (Validating with FFprobe)"),
    VideoProcessingStatusEnum.METADATA_EXTRACTED: (
        75,
        "Phase 3 (Metadata Extracted · Preparing)",
    ),
    VideoProcessingStatusEnum.PREPARATION_COMPLETED: (
        100,
        "Phase 3 (Preparation Completed)",
    ),
    VideoProcessingStatusEnum.FAILED: (0, "Phase 3 (Failed)"),
}


class VideoService:
    """Service layer for video uploads, FFprobe inspection, and FFmpeg preparation (Phase 3)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.ffmpeg_service = FFmpegService(settings)

    def _meta_path(self, video_id: str) -> Path:
        return resolve_safe_upload_path(
            self.settings.upload_path, f"{video_id}.meta.json"
        )

    def _read_metadata_file(self, video_id: str) -> dict:
        safe_id = validate_video_id(video_id)
        meta_path = self._meta_path(safe_id)
        with _VIDEO_META_LOCK:
            if not meta_path.exists():
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"No uploaded video found for video_id '{safe_id}'.",
                )
            return json.loads(meta_path.read_text(encoding="utf-8"))

    def _write_metadata_file(self, video_id: str, payload: dict) -> None:
        meta_path = self._meta_path(video_id)
        encoded = json.dumps(payload, indent=2)
        with _VIDEO_META_LOCK:
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = meta_path.with_name(f"{meta_path.name}.{uuid4().hex[:8]}.tmp")
            try:
                tmp_path.write_text(encoded, encoding="utf-8")
                tmp_path.replace(meta_path)
            except OSError:
                meta_path.write_text(encoded, encoding="utf-8")
            finally:
                tmp_path.unlink(missing_ok=True)

    @staticmethod
    def _build_metadata_response(data: dict) -> VideoMetadataResponse | None:
        required_keys = {
            "duration_seconds",
            "width",
            "height",
            "resolution",
            "frame_rate",
            "frame_rate_raw",
            "video_codec",
            "file_format",
        }
        if not required_keys.issubset(data.keys()):
            return None

        raw_status = data.get(
            "processing_status",
            data.get("status", VideoProcessingStatusEnum.METADATA_EXTRACTED.value),
        )
        return VideoMetadataResponse(
            video_id=data["video_id"],
            original_filename=data["original_filename"],
            stored_filename=data["stored_filename"],
            file_size_bytes=data["file_size_bytes"],
            duration_seconds=data["duration_seconds"],
            width=data["width"],
            height=data["height"],
            resolution=data["resolution"],
            frame_rate=data["frame_rate"],
            frame_rate_raw=data["frame_rate_raw"],
            video_codec=data["video_codec"],
            audio_codec=data.get("audio_codec"),
            pixel_format=data.get("pixel_format"),
            file_format=data["file_format"],
            output_mode=data["output_mode"],
            quality=data["quality"],
            uploaded_at=data["uploaded_at"],
            processing_status=VideoProcessingStatusEnum(raw_status),
            prepared_available=bool(data.get("prepared_available", False)),
            preparation_note=data.get("preparation_note"),
        )

    async def handle_upload(
        self,
        file: UploadFile,
        output_mode: OutputModeEnum,
        quality: ProcessingQualityEnum,
        background_tasks: BackgroundTasks | None = None,
        preserve_intermediate_steps: bool = True,
        auto_extract_frames: bool = True,
        auto_run_ocr: bool | None = None,
        auto_generate_pdf: bool = False,
        owner_user_id: str | None = None,
    ) -> VideoUploadResponse:
        (
            video_id,
            original_filename,
            stored_filename,
            mime_type,
            file_size_bytes,
        ) = await save_upload_file_chunked(
            upload_file=file,
            upload_dir=self.settings.upload_path,
            allowed_extensions=self.settings.allowed_extensions_set,
            max_size_bytes=self.settings.max_upload_size_bytes,
        )

        video_path = resolve_safe_upload_path(
            self.settings.upload_path, stored_filename
        )
        return self._finalize_saved_video(
            video_id=video_id,
            original_filename=original_filename,
            stored_filename=stored_filename,
            mime_type=mime_type,
            file_size_bytes=file_size_bytes,
            video_path=video_path,
            output_mode=output_mode,
            quality=quality,
            background_tasks=background_tasks,
            preserve_intermediate_steps=preserve_intermediate_steps,
            auto_extract_frames=auto_extract_frames,
            auto_run_ocr=auto_run_ocr,
            auto_generate_pdf=auto_generate_pdf,
            owner_user_id=owner_user_id,
        )

    def ingest_local_source_path(
        self,
        source_path: Path,
        original_filename: str,
        output_mode: OutputModeEnum,
        quality: ProcessingQualityEnum,
        background_tasks: BackgroundTasks | None = None,
        preserve_intermediate_steps: bool = True,
        auto_extract_frames: bool = True,
        auto_run_ocr: bool | None = None,
        auto_generate_pdf: bool = False,
        owner_user_id: str | None = None,
        move_source: bool = False,
    ) -> VideoUploadResponse:
        """
        Copy or move a verified authorized local video file into managed upload storage and
        trigger the existing Phase 3 preparation + automatic Phase 4 frame extraction.
        """
        ext = Path(original_filename).suffix.lower() or source_path.suffix.lower()
        if ext not in self.settings.allowed_extensions_set:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Unsupported video file extension '{ext}'. "
                    f"Allowed: {', '.join(sorted(self.settings.allowed_extensions_set))}."
                ),
            )
        file_size_bytes = source_path.stat().st_size
        if file_size_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Authorized source video file is empty (0 bytes).",
            )
        if file_size_bytes > self.settings.max_upload_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Authorized source video exceeds configured max upload size.",
            )

        video_id = str(uuid4())
        stored_filename = f"{video_id}{ext}"
        dest_path = resolve_safe_upload_path(self.settings.upload_path, stored_filename)
        if move_source:
            try:
                source_path.replace(dest_path)
            except OSError:
                shutil.move(str(source_path), str(dest_path))
        else:
            shutil.copy2(source_path, dest_path)

        mime_map = {
            ".mp4": "video/mp4",
            ".mov": "video/quicktime",
            ".webm": "video/webm",
            ".mkv": "video/x-matroska",
            ".avi": "video/x-msvideo",
        }
        return self._finalize_saved_video(
            video_id=video_id,
            original_filename=original_filename,
            stored_filename=stored_filename,
            mime_type=mime_map.get(ext, "video/mp4"),
            file_size_bytes=file_size_bytes,
            video_path=dest_path,
            output_mode=output_mode,
            quality=quality,
            background_tasks=background_tasks,
            preserve_intermediate_steps=preserve_intermediate_steps,
            auto_extract_frames=auto_extract_frames,
            auto_run_ocr=auto_run_ocr,
            auto_generate_pdf=auto_generate_pdf,
            owner_user_id=owner_user_id,
        )

    def ingest_authorized_direct_media_url(
        self,
        media_url: str,
        output_mode: OutputModeEnum,
        quality: ProcessingQualityEnum,
        background_tasks: BackgroundTasks | None = None,
        preserve_intermediate_steps: bool = True,
        auto_extract_frames: bool = True,
        auto_run_ocr: bool | None = None,
        auto_generate_pdf: bool = False,
        owner_user_id: str | None = None,
    ) -> VideoUploadResponse:
        """
        Download a strictly authorized, non-DRM direct HTTP/HTTPS media file URL (.mp4/.mov/.webm/.mkv/.avi)
        into managed upload storage without scraping, SSRF, or bypassing YouTube platform restrictions.
        """
        raw = validate_public_http_url(
            media_url,
            allow_private=bool(self.settings.allow_private_media_urls),
        )
        parsed = urllib.parse.urlparse(raw)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        blocked_hosts = {
            "youtube.com",
            "m.youtube.com",
            "music.youtube.com",
            "youtu.be",
            "youtube-nocookie.com",
            "googlevideo.com",
        }
        if host in blocked_hosts or any(host.endswith(f".{bh}") for bh in blocked_hosts):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "Direct YouTube page/stream URLs are blocked to respect platform Terms of Service, "
                    "authentication, and DRM protections. Provide an authorized non-YouTube direct media URL "
                    "or use Associate Local Video."
                ),
            )

        class _SafeSSRFRedirectHandler(urllib.request.HTTPRedirectHandler):
            def __init__(self, allow_private_urls: bool) -> None:
                super().__init__()
                self.allow_private_urls = allow_private_urls

            def redirect_request(self, req, fp, code, msg, headers, newurl):
                abs_target = urllib.parse.urljoin(req.full_url, newurl)
                validate_public_http_url(abs_target, allow_private=self.allow_private_urls)
                t_host = (urllib.parse.urlparse(abs_target).hostname or "").lower().removeprefix("www.")
                if t_host in blocked_hosts or any(t_host.endswith(f".{bh}") for bh in blocked_hosts):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="Redirects to YouTube video pages or private networks are blocked.",
                    )
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        opener = urllib.request.build_opener(
            _SafeSSRFRedirectHandler(bool(self.settings.allow_private_media_urls))
        )

        url_name = Path(parsed.path).name or "authorized_lecture.mp4"
        ext = Path(url_name).suffix.lower()
        video_id = str(uuid4())
        temp_path = resolve_safe_upload_path(self.settings.upload_path, f"{video_id}.download.tmp")

        max_bytes = self.settings.max_upload_size_bytes
        downloaded = 0
        detected_ext = ext if ext in self.settings.allowed_extensions_set else ""
        try:
            req = urllib.request.Request(
                raw,
                headers={"User-Agent": "BoardVerseAI/1.0"},
                method="GET",
            )
            with opener.open(req, timeout=30) as resp:
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype.startswith("text/html"):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="Media URL returned an HTML webpage instead of a direct video file.",
                    )
                if not detected_ext:
                    ctype_map = {
                        "video/mp4": ".mp4",
                        "video/quicktime": ".mov",
                        "video/webm": ".webm",
                        "video/x-matroska": ".mkv",
                        "video/x-msvideo": ".avi",
                    }
                    detected_ext = ctype_map.get(ctype, "")
                if detected_ext not in self.settings.allowed_extensions_set:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=(
                            f"Direct media URL must reference a supported video format "
                            f"({', '.join(sorted(self.settings.allowed_extensions_set))}); got content-type '{ctype or 'unknown'}'."
                        ),
                    )
                with temp_path.open("wb") as out_f:
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if downloaded > max_bytes:
                            raise HTTPException(
                                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                                detail=f"Remote media exceeds max allowed upload size ({self.settings.max_upload_size_mb} MB).",
                            )
                        out_f.write(chunk)
        except HTTPException:
            temp_path.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as err:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Authorized media URL returned HTTP {err.code}.",
            ) from err
        except Exception as exc:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Unable to download authorized media URL: {exc}",
            ) from exc

        if downloaded == 0:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Authorized media URL returned an empty (0-byte) file.",
            )

        stored_filename = f"{video_id}{detected_ext}"
        dest_path = resolve_safe_upload_path(self.settings.upload_path, stored_filename)
        temp_path.replace(dest_path)
        clean_name = url_name if Path(url_name).suffix.lower() == detected_ext else f"authorized_lecture{detected_ext}"
        return self._finalize_saved_video(
            video_id=video_id,
            original_filename=clean_name,
            stored_filename=stored_filename,
            mime_type=f"video/{detected_ext.lstrip('.')}" if detected_ext != ".mov" else "video/quicktime",
            file_size_bytes=downloaded,
            video_path=dest_path,
            output_mode=output_mode,
            quality=quality,
            background_tasks=background_tasks,
            preserve_intermediate_steps=preserve_intermediate_steps,
            auto_extract_frames=auto_extract_frames,
            auto_run_ocr=auto_run_ocr,
            auto_generate_pdf=auto_generate_pdf,
            owner_user_id=owner_user_id,
        )

    def _sync_video_db(self, metadata_record: dict) -> None:
        try:
            ensure_database_initialized(self.settings)
            vid = str(metadata_record["video_id"])
            stored = str(metadata_record.get("stored_filename") or f"{vid}.mp4")
            with session_scope(self.settings) as db:
                rec = db.get(VideoRecord, vid)
                serialized = json.dumps(metadata_record)
                if rec is None:
                    db.add(
                        VideoRecord(
                            video_id=vid,
                            owner_user_id=metadata_record.get("owner_user_id"),
                            project_id=metadata_record.get("project_id"),
                            original_filename=str(metadata_record.get("original_filename") or stored),
                            stored_filename=stored,
                            portable_rel_path=f"uploads/{stored}",
                            duration_seconds=float(metadata_record.get("duration_seconds") or 0.0),
                            width=int(metadata_record.get("width") or 0),
                            height=int(metadata_record.get("height") or 0),
                            file_size_bytes=int(metadata_record.get("file_size_bytes") or 0),
                            processing_status=str(metadata_record.get("processing_status") or "uploaded"),
                            metadata_json=serialized,
                        )
                    )
                else:
                    if metadata_record.get("owner_user_id"):
                        rec.owner_user_id = metadata_record.get("owner_user_id")
                    rec.duration_seconds = float(metadata_record.get("duration_seconds") or rec.duration_seconds)
                    rec.width = int(metadata_record.get("width") or rec.width)
                    rec.height = int(metadata_record.get("height") or rec.height)
                    rec.processing_status = str(metadata_record.get("processing_status") or rec.processing_status)
                    rec.metadata_json = serialized
        except Exception:
            pass

    def _finalize_saved_video(
        self,
        video_id: str,
        original_filename: str,
        stored_filename: str,
        mime_type: str,
        file_size_bytes: int,
        video_path: Path,
        output_mode: OutputModeEnum,
        quality: ProcessingQualityEnum,
        background_tasks: BackgroundTasks | None = None,
        preserve_intermediate_steps: bool = True,
        auto_extract_frames: bool = True,
        auto_run_ocr: bool | None = None,
        auto_generate_pdf: bool = False,
        owner_user_id: str | None = None,
    ) -> VideoUploadResponse:
        uploaded_at = datetime.now(timezone.utc)

        metadata_record: dict = {
            "video_id": video_id,
            "owner_user_id": owner_user_id,
            "original_filename": original_filename,
            "stored_filename": stored_filename,
            "content_type": mime_type,
            "file_size_bytes": file_size_bytes,
            "output_mode": output_mode.value,
            "quality": quality.value,
            "preserve_intermediate_steps": preserve_intermediate_steps,
            "auto_extract_frames": auto_extract_frames,
            "auto_run_ocr": auto_run_ocr,
            "auto_generate_pdf": auto_generate_pdf,
            "status": VideoProcessingStatusEnum.VALIDATING.value,
            "processing_status": VideoProcessingStatusEnum.VALIDATING.value,
            "uploaded_at": uploaded_at.isoformat(),
            "prepared_available": False,
        }
        self._write_metadata_file(video_id, metadata_record)

        try:
            probe_meta = self.ffmpeg_service.extract_and_validate_metadata(video_path)
            if (
                self.settings.max_video_duration_seconds > 0
                and probe_meta.duration_seconds > self.settings.max_video_duration_seconds
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Video duration ({probe_meta.duration_seconds:.0f}s) exceeds configured limit "
                        f"({self.settings.max_video_duration_seconds}s)."
                    ),
                )
        except HTTPException:
            # Remove unreadable/invalid binary and mark metadata cleanup cleanly
            if video_path.exists():
                video_path.unlink(missing_ok=True)
            meta_file = self._meta_path(video_id)
            if meta_file.exists():
                meta_file.unlink(missing_ok=True)
            raise

        metadata_record.update(
            {
                "duration_seconds": probe_meta.duration_seconds,
                "width": probe_meta.width,
                "height": probe_meta.height,
                "resolution": probe_meta.resolution,
                "frame_rate": probe_meta.frame_rate,
                "frame_rate_raw": probe_meta.frame_rate_raw,
                "video_codec": probe_meta.video_codec,
                "audio_codec": probe_meta.audio_codec,
                "pixel_format": probe_meta.pixel_format,
                "file_format": probe_meta.file_format,
                "status": VideoProcessingStatusEnum.METADATA_EXTRACTED.value,
                "processing_status": VideoProcessingStatusEnum.METADATA_EXTRACTED.value,
                "preparation_note": "FFprobe metadata extracted. Starting FFmpeg preparation check...",
            }
        )
        self._write_metadata_file(video_id, metadata_record)
        self._sync_video_db(metadata_record)

        if background_tasks is not None:
            background_tasks.add_task(self.run_preparation, video_id)
        else:
            self.run_preparation(video_id)
            metadata_record = self._read_metadata_file(video_id)

        current_status = VideoProcessingStatusEnum(
            metadata_record.get(
                "status", VideoProcessingStatusEnum.METADATA_EXTRACTED.value
            )
        )
        progress_percent, _ = STATUS_PROGRESS_MAP[current_status]
        metadata_response = self._build_metadata_response(metadata_record)

        frame_status = FrameStorageService(self.settings).load_status(video_id)

        return VideoUploadResponse(
            video_id=video_id,
            original_filename=original_filename,
            stored_filename=stored_filename,
            content_type=mime_type,
            file_size_bytes=file_size_bytes,
            output_mode=output_mode,
            quality=quality,
            status=current_status,
            progress_percent=progress_percent,
            uploaded_at=uploaded_at,
            metadata=metadata_response,
            message=(
                "Video uploaded and inspected with FFprobe. FFmpeg preparation "
                "is running; Phase 4 frame extraction will queue automatically upon completion."
            ),
            frame_extraction_status=(
                frame_status.status.value if frame_status is not None else "not_started"
            ),
            frame_extraction_run_id=(
                frame_status.extraction_run_id if frame_status is not None else None
            ),
        )

    def _trigger_auto_frame_extraction(self, video_id: str, record: dict) -> None:
        """Automatically queue Phase 4 frame extraction after Phase 3 preparation succeeds."""
        if not self.settings.frame_auto_extract_on_upload:
            return
        if not bool(record.get("auto_extract_frames", True)):
            return

        from app.schemas.frame_schema import (
            FrameExtractionRequest,
            normalize_extraction_mode,
        )
        from app.services.frame_job_service import FrameJobService

        raw_quality = str(record.get("quality") or "").strip().lower()
        mode = normalize_extraction_mode(raw_quality)
        req = FrameExtractionRequest(
            mode=mode.value,
            custom_sample_fps=1.0 if raw_quality == "fast-preview" else None,
            preserve_intermediate_steps=bool(
                record.get("preserve_intermediate_steps", True)
            ),
            conservative_duplicate_filtering=(
                raw_quality != "fast-preview"
                or float(record.get("duration_seconds") or 0.0) <= 180.0
            ),
            preserve_pre_erasure_frames=True,
            output_format=self.settings.frame_output_format,
            auto_run_ocr=record.get("auto_run_ocr"),
        )
        try:
            FrameJobService(self.settings).start_extraction(
                video_id=video_id,
                request=req,
            )
        except HTTPException as exc:
            if exc.status_code == status.HTTP_409_CONFLICT:
                logger.info(
                    "Automatic Phase 4 extraction already active for video %s: %s",
                    video_id,
                    exc.detail,
                )
            else:
                logger.warning(
                    "Could not auto-queue Phase 4 extraction for %s (HTTP %s): %s",
                    video_id,
                    exc.status_code,
                    exc.detail,
                )
        except Exception as exc:
            logger.exception(
                "Unexpected error auto-queuing Phase 4 extraction for %s: %s",
                video_id,
                exc,
            )

    def run_preparation(self, video_id: str) -> None:
        """Background FFmpeg preparation step transitioning metadata_extracted -> preparation_completed/failed."""
        try:
            record = self._read_metadata_file(video_id)
            stored_filename = record["stored_filename"]
            video_path = resolve_safe_upload_path(
                self.settings.upload_path, stored_filename
            )

            probe_meta = FFprobeVideoMetadata(
                duration_seconds=float(record["duration_seconds"]),
                width=int(record["width"]),
                height=int(record["height"]),
                resolution=str(record["resolution"]),
                frame_rate=float(record["frame_rate"]),
                frame_rate_raw=str(record["frame_rate_raw"]),
                video_codec=str(record["video_codec"]),
                audio_codec=record.get("audio_codec"),
                pixel_format=record.get("pixel_format"),
                file_format=str(record["file_format"]),
            )

            prepared_available, prep_note = (
                self.ffmpeg_service.prepare_video_for_processing(
                    source_path=video_path,
                    video_id=video_id,
                    metadata=probe_meta,
                )
            )
            record["status"] = VideoProcessingStatusEnum.PREPARATION_COMPLETED.value
            record["processing_status"] = (
                VideoProcessingStatusEnum.PREPARATION_COMPLETED.value
            )
            record["prepared_available"] = prepared_available
            record["preparation_note"] = prep_note
            record["error_detail"] = None
            self._write_metadata_file(video_id, record)
            self._sync_video_db(record)

            # Automatically queue Phase 4 frame extraction once Phase 3 succeeds
            self._trigger_auto_frame_extraction(video_id, record)
        except Exception as exc:
            try:
                record = self._read_metadata_file(video_id)
                record["status"] = VideoProcessingStatusEnum.FAILED.value
                record["processing_status"] = VideoProcessingStatusEnum.FAILED.value
                record["error_detail"] = str(exc)
                record["preparation_note"] = f"FFmpeg preparation failed: {exc}"
                self._write_metadata_file(video_id, record)
                self._sync_video_db(record)
            except Exception:
                pass

    def _ensure_metadata_for_legacy_upload(
        self, record: dict, run_prep: bool = False
    ) -> dict:
        """Backfill FFprobe metadata (and optional FFmpeg prep) for Phase 2 uploads without re-uploading."""
        if self._build_metadata_response(record) is not None:
            return record

        stored_filename = record.get("stored_filename")
        video_id = record.get("video_id")
        if not stored_filename or not video_id:
            return record

        with _VIDEO_META_LOCK:
            try:
                latest = self._read_metadata_file(video_id)
                if self._build_metadata_response(latest) is not None:
                    return latest
                if latest.get("status") != VideoProcessingStatusEnum.UPLOADED.value:
                    return latest
                record = latest
            except HTTPException:
                return record

        video_path = resolve_safe_upload_path(
            self.settings.upload_path, stored_filename
        )
        if not video_path.exists():
            return record

        probe_meta = self.ffmpeg_service.extract_and_validate_metadata(video_path)
        with _VIDEO_META_LOCK:
            try:
                latest = self._read_metadata_file(video_id)
                if self._build_metadata_response(latest) is not None:
                    return latest
                record = latest
            except HTTPException:
                return record

            record.update(
                {
                    "duration_seconds": probe_meta.duration_seconds,
                    "width": probe_meta.width,
                    "height": probe_meta.height,
                    "resolution": probe_meta.resolution,
                    "frame_rate": probe_meta.frame_rate,
                    "frame_rate_raw": probe_meta.frame_rate_raw,
                    "video_codec": probe_meta.video_codec,
                    "audio_codec": probe_meta.audio_codec,
                    "pixel_format": probe_meta.pixel_format,
                    "file_format": probe_meta.file_format,
                    "status": VideoProcessingStatusEnum.METADATA_EXTRACTED.value,
                    "processing_status": VideoProcessingStatusEnum.METADATA_EXTRACTED.value,
                    "prepared_available": bool(record.get("prepared_available", False)),
                    "preparation_note": "FFprobe metadata extracted from existing Phase 2 upload.",
                }
            )
            self._write_metadata_file(video_id, record)

        if run_prep:
            self.run_preparation(video_id)
            record = self._read_metadata_file(video_id)

        return record

    def get_status(self, video_id: str) -> VideoStatusResponse:
        data = self._read_metadata_file(video_id)
        if self._build_metadata_response(data) is None and data.get("status") == VideoProcessingStatusEnum.UPLOADED.value:
            data = self._ensure_metadata_for_legacy_upload(data, run_prep=True)

        raw_status = data.get("status", VideoProcessingStatusEnum.UPLOADED.value)
        try:
            current_status = VideoProcessingStatusEnum(raw_status)
        except ValueError:
            current_status = VideoProcessingStatusEnum.UPLOADED

        progress_percent, phase_label = STATUS_PROGRESS_MAP[current_status]
        metadata_response = self._build_metadata_response(data)

        if current_status == VideoProcessingStatusEnum.PREPARATION_COMPLETED:
            message = data.get(
                "preparation_note",
                "FFmpeg preparation completed. Ready for Phase 4 frame extraction.",
            )
        elif current_status == VideoProcessingStatusEnum.FAILED:
            message = data.get(
                "error_detail",
                "Video validation or FFmpeg preparation failed.",
            )
        else:
            message = data.get(
                "preparation_note",
                "Video inspection / FFmpeg preparation in progress.",
            )

        frame_status = FrameStorageService(self.settings).load_status(data["video_id"])

        return VideoStatusResponse(
            video_id=data["video_id"],
            status=current_status,
            phase=phase_label,
            progress_percent=progress_percent,
            original_filename=data.get("original_filename"),
            file_size_bytes=data.get("file_size_bytes"),
            output_mode=data.get("output_mode"),
            quality=data.get("quality"),
            uploaded_at=data.get("uploaded_at"),
            prepared_available=bool(data.get("prepared_available", False)),
            error_detail=data.get("error_detail"),
            metadata=metadata_response,
            message=message,
            frame_extraction_status=(
                frame_status.status.value if frame_status is not None else "not_started"
            ),
            frame_extraction_run_id=(
                frame_status.extraction_run_id if frame_status is not None else None
            ),
        )

    def get_metadata(self, video_id: str) -> VideoMetadataResponse:
        data = self._read_metadata_file(video_id)
        if self._build_metadata_response(data) is None:
            data = self._ensure_metadata_for_legacy_upload(data, run_prep=True)
        metadata_response = self._build_metadata_response(data)
        if metadata_response is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="FFprobe metadata is not available for this video yet.",
            )
        return metadata_response

    def list_videos(
        self,
        owner_user_id: str | None = None,
        enforce_owner: bool = False,
    ) -> list[VideoMetadataResponse]:
        """List uploaded videos with valid metadata sorted newest first, scoped by owner when enforced."""
        items: list[VideoMetadataResponse] = []
        for meta_file in self.settings.upload_path.glob("*.meta.json"):
            try:
                with _VIDEO_META_LOCK:
                    data = json.loads(meta_file.read_text(encoding="utf-8"))
                if enforce_owner and data.get("owner_user_id") != owner_user_id:
                    continue
                stored_filename = data.get("stored_filename")
                if not stored_filename:
                    continue
                video_path = resolve_safe_upload_path(
                    self.settings.upload_path, stored_filename
                )
                if not video_path.exists():
                    continue
                if (
                    self._build_metadata_response(data) is None
                    and data.get("status") == VideoProcessingStatusEnum.UPLOADED.value
                ):
                    data = self._ensure_metadata_for_legacy_upload(data, run_prep=True)
                meta_res = self._build_metadata_response(data)
                if meta_res is not None:
                    items.append(meta_res)
            except Exception:
                continue

        items.sort(key=lambda item: item.uploaded_at, reverse=True)
        return items
