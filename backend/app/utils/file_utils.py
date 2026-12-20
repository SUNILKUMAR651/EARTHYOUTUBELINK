import re
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile, status

ALLOWED_MIME_TYPES: set[str] = {
    "video/mp4",
    "video/quicktime",
    "video/webm",
    "video/x-matroska",
    "video/x-msvideo",
    "video/avi",
    "application/octet-stream",
}

CHUNK_SIZE_BYTES = 4 * 1024 * 1024  # 4 MB streaming chunks for faster local/LAN uploads


def sanitize_original_filename(filename: str | None) -> str:
    """Strip directory components and unsafe characters from an uploaded filename."""
    if not filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must include a filename.",
        )

    base_name = Path(filename).name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base_name)
    if not cleaned or cleaned in {".", ".."}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename provided.",
        )
    return cleaned


def validate_video_extension(filename: str, allowed_extensions: set[str]) -> str:
    ext = Path(filename).suffix.lower()
    if ext not in allowed_extensions:
        allowed_list = ", ".join(sorted(allowed_extensions))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported video file extension '{ext or 'none'}'. Allowed: {allowed_list}.",
        )
    return ext


def validate_video_mime_type(content_type: str | None) -> str:
    mime = (content_type or "").split(";")[0].strip().lower()
    if not mime:
        return "application/octet-stream"
    if mime in ALLOWED_MIME_TYPES or mime.startswith("video/"):
        return mime
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Unsupported MIME type '{mime}'. Please upload a valid video file.",
    )


def has_valid_video_signature(header_bytes: bytes, extension: str) -> bool:
    """Verify basic container magic bytes for common video formats."""
    if len(header_bytes) < 12:
        return False

    if extension in {".mp4", ".mov"}:
        # ISO Base Media File Format: size (4 bytes) + 'ftyp' (4 bytes) or 'moov'/'mdat'
        return header_bytes[4:8] in {b"ftyp", b"moov", b"mdat", b"wide", b"free"}

    if extension in {".webm", ".mkv"}:
        # EBML header magic bytes
        return header_bytes.startswith(b"\x1a\x45\xdf\xa3")

    if extension == ".avi":
        return header_bytes[:4] == b"RIFF" and header_bytes[8:12] == b"AVI "

    return False


def validate_video_id(video_id: str) -> str:
    """Validate UUID format to prevent path traversal in status/notes lookups."""
    try:
        parsed = UUID(video_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid video_id format. Expected a valid UUID.",
        ) from exc
    return str(parsed)


def resolve_safe_upload_path(upload_dir: Path, stored_filename: str) -> Path:
    """Ensure the target path remains strictly inside upload_dir."""
    resolved_dir = upload_dir.resolve()
    target_path = (resolved_dir / stored_filename).resolve()
    if resolved_dir not in target_path.parents:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsafe file path detected.",
        )
    return target_path


async def save_upload_file_chunked(
    upload_file: UploadFile,
    upload_dir: Path,
    allowed_extensions: set[str],
    max_size_bytes: int,
) -> tuple[str, str, str, str, int]:
    """
    Validate and stream an UploadFile to disk in chunks without loading it into memory.
    Returns (video_id, original_filename, stored_filename, mime_type, total_bytes).
    """
    original_filename = sanitize_original_filename(upload_file.filename)
    extension = validate_video_extension(original_filename, allowed_extensions)
    mime_type = validate_video_mime_type(upload_file.content_type)

    video_id = str(uuid4())
    stored_filename = f"{video_id}{extension}"
    target_path = resolve_safe_upload_path(upload_dir, stored_filename)

    total_bytes = 0
    first_chunk_checked = False

    try:
        with target_path.open("wb", buffering=CHUNK_SIZE_BYTES) as buffer:
            while True:
                chunk = await upload_file.read(CHUNK_SIZE_BYTES)
                if not chunk:
                    break

                if not first_chunk_checked:
                    first_chunk_checked = True
                    if not has_valid_video_signature(chunk[:32], extension):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=(
                                f"File content does not match a valid {extension} video container."
                            ),
                        )

                total_bytes += len(chunk)
                if total_bytes > max_size_bytes:
                    max_mb = max_size_bytes // (1024 * 1024)
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"File exceeds the maximum allowed upload size of {max_mb} MB.",
                    )

                buffer.write(chunk)

        if total_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded video file is empty (0 bytes).",
            )
    except HTTPException:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        raise
    except OSError as exc:
        if target_path.exists():
            target_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save uploaded video file on server.",
        ) from exc
    finally:
        await upload_file.close()

    return video_id, original_filename, stored_filename, mime_type, total_bytes
