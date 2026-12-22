import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, status

from app.config import Settings


@dataclass
class FFprobeVideoMetadata:
    duration_seconds: float
    width: int
    height: int
    resolution: str
    frame_rate: float
    frame_rate_raw: str
    video_codec: str
    audio_codec: str | None
    pixel_format: str | None
    file_format: str


class FFmpegService:
    """Service wrapper around FFmpeg and FFprobe configured via environment variables."""

    _avail_cache: dict[tuple[str, str], tuple[float, dict[str, bool]]] = {}

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def resolve_binary(self, configured_path: str, tool_name: str) -> str:
        candidate = configured_path.strip()
        if candidate:
            path_obj = Path(candidate)
            if path_obj.is_file():
                return str(path_obj)
            resolved = shutil.which(candidate)
            if resolved:
                return resolved

        fallback = shutil.which(tool_name)
        if fallback:
            return fallback

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                f"{tool_name} is not installed or not accessible at '{configured_path}'. "
                "On Windows, install FFmpeg via 'winget install Gyan.FFmpeg' or set "
                f"{tool_name.upper()}_PATH in backend/.env."
            ),
        )

    def check_availability(self) -> dict[str, bool]:
        cache_key = (self.settings.ffmpeg_path.strip(), self.settings.ffprobe_path.strip())
        now_m = time.monotonic()
        cached = self._avail_cache.get(cache_key)
        if cached is not None and (now_m - cached[0]) < 30.0:
            return dict(cached[1])

        ffmpeg_ok = False
        ffprobe_ok = False
        try:
            self.resolve_binary(self.settings.ffmpeg_path, "ffmpeg")
            ffmpeg_ok = True
        except HTTPException:
            ffmpeg_ok = False

        try:
            self.resolve_binary(self.settings.ffprobe_path, "ffprobe")
            ffprobe_ok = True
        except HTTPException:
            ffprobe_ok = False

        result = {
            "ffmpeg_available": ffmpeg_ok,
            "ffprobe_available": ffprobe_ok,
        }
        self._avail_cache[cache_key] = (now_m, result)
        return dict(result)

    @staticmethod
    def _parse_frame_rate(raw_rate: str | None) -> float:
        if not raw_rate or raw_rate in {"0/0", "N/A"}:
            return 0.0
        if "/" in raw_rate:
            num_str, den_str = raw_rate.split("/", 1)
            try:
                num = float(num_str)
                den = float(den_str)
                return round(num / den, 3) if den > 0 else 0.0
            except ValueError:
                return 0.0
        try:
            return round(float(raw_rate), 3)
        except ValueError:
            return 0.0

    def extract_and_validate_metadata(self, file_path: Path) -> FFprobeVideoMetadata:
        ffprobe_bin = self.resolve_binary(self.settings.ffprobe_path, "ffprobe")

        cmd = [
            ffprobe_bin,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(file_path),
        ]

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(
                status_code=status.HTTP_408_REQUEST_TIMEOUT,
                detail="FFprobe timed out while inspecting the uploaded video.",
            ) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Failed to execute FFprobe: {exc}",
            ) from exc

        if result.returncode != 0 or not result.stdout.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Uploaded video is corrupted, incomplete, or unreadable by FFprobe."
                ),
            )

        try:
            probe_data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="FFprobe returned invalid metadata for this video file.",
            ) from exc

        streams = probe_data.get("streams", [])
        fmt = probe_data.get("format", {})

        video_stream = next(
            (s for s in streams if s.get("codec_type") == "video"),
            None,
        )
        if not video_stream:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No valid video stream found in the uploaded file.",
            )

        audio_stream = next(
            (s for s in streams if s.get("codec_type") == "audio"),
            None,
        )

        width = int(video_stream.get("width") or 0)
        height = int(video_stream.get("height") or 0)
        if width <= 0 or height <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Video resolution could not be detected from the video stream.",
            )

        raw_rate = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "0/0"
        frame_rate = self._parse_frame_rate(raw_rate)
        if frame_rate <= 0:
            fallback_rate = video_stream.get("r_frame_rate") or "0/0"
            frame_rate = self._parse_frame_rate(fallback_rate)
            raw_rate = fallback_rate
        if frame_rate <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Video frame rate could not be detected or is invalid.",
            )

        duration_raw = fmt.get("duration") or video_stream.get("duration")
        try:
            duration_seconds = round(float(duration_raw), 3) if duration_raw else 0.0
        except (TypeError, ValueError):
            duration_seconds = 0.0

        if duration_seconds <= 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Video duration must be greater than 0 seconds.",
            )

        video_codec = str(video_stream.get("codec_name") or "unknown")
        audio_codec = str(audio_stream.get("codec_name")) if audio_stream else None
        pixel_format = (
            str(video_stream.get("pix_fmt")) if video_stream.get("pix_fmt") else None
        )
        file_format = str(fmt.get("format_name") or file_path.suffix.lstrip("."))

        return FFprobeVideoMetadata(
            duration_seconds=duration_seconds,
            width=width,
            height=height,
            resolution=f"{width}x{height}",
            frame_rate=frame_rate,
            frame_rate_raw=str(raw_rate),
            video_codec=video_codec,
            audio_codec=audio_codec,
            pixel_format=pixel_format,
            file_format=file_format,
        )

    def prepare_video_for_processing(
        self,
        source_path: Path,
        video_id: str,
        metadata: FFprobeVideoMetadata,
    ) -> tuple[bool, str]:
        """
        Verify stream readability and create a processing-ready MP4 copy in outputs/prepared/
        only when format/codec standardization is needed. Original upload is never modified.
        """
        ffmpeg_bin = self.resolve_binary(self.settings.ffmpeg_path, "ffmpeg")

        is_mp4_container = source_path.suffix.lower() == ".mp4"
        is_h264 = metadata.video_codec.lower() == "h264"
        is_standard_pix_fmt = (metadata.pixel_format or "").lower() in {
            "yuv420p",
            "yuvj420p",
        }

        if is_mp4_container and is_h264 and is_standard_pix_fmt:
            # Verify header & initial packets quickly without scanning multi-hundred-MB files end-to-end
            verify_cmd = [
                ffmpeg_bin,
                "-v",
                "error",
                "-i",
                str(source_path),
                "-t",
                "5",
                "-map",
                "0:v:0",
                "-c",
                "copy",
                "-f",
                "null",
                "-",
            ]
            verify_result = subprocess.run(
                verify_cmd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if verify_result.returncode != 0:
                err_msg = verify_result.stderr.strip() or "FFmpeg detected stream corruption."
                raise RuntimeError(err_msg)

            return (
                False,
                "Original MP4 (H.264/yuv420p) verified intact and already processing-ready; preserved unchanged without redundant re-encoding.",
            )

        # OpenCV reads MP4/MOV/MKV/WEBM/AVI and HEVC/VP9/AV1 directly via FFmpeg.
        # Probe-decode the first 5 seconds so valid uploads skip slow 15-30 min full re-encoding.
        decode_probe_cmd = [
            ffmpeg_bin,
            "-v",
            "error",
            "-i",
            str(source_path),
            "-t",
            "5",
            "-map",
            "0:v:0",
            "-threads",
            "0",
            "-f",
            "null",
            "-",
        ]
        try:
            decode_probe = subprocess.run(
                decode_probe_cmd,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if decode_probe.returncode == 0:
                return (
                    False,
                    f"Original {metadata.video_codec.upper()} video ({source_path.suffix.lower().lstrip('.')}) verified readable without slow re-encoding; preserved unchanged for fast frame extraction.",
                )
        except Exception:
            pass

        prepared_output = (
            self.settings.prepared_path / f"{video_id}_ready.mp4"
        ).resolve()

        cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-i",
            str(source_path),
            "-map",
            "0:v:0",
        ]

        if is_h264 and is_standard_pix_fmt:
            cmd.extend(["-c:v", "copy"])
        else:
            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-crf",
                    "22",
                    "-preset",
                    "ultrafast",
                    "-threads",
                    "0",
                    "-pix_fmt",
                    "yuv420p",
                ]
            )

        # Prepared copy is exclusively for visual frame extraction; keep original audio untouched in uploads/
        cmd.append("-an")
        cmd.extend(["-movflags", "+faststart", str(prepared_output)])

        prep_result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

        if prep_result.returncode != 0 or not prepared_output.exists():
            if prepared_output.exists():
                prepared_output.unlink(missing_ok=True)
            err_msg = (
                prep_result.stderr.strip()
                or "FFmpeg failed while preparing the video for processing."
            )
            raise RuntimeError(err_msg)

        mode_desc = "lossless remux" if (is_h264 and is_standard_pix_fmt) else "high-quality H.264 standardization"
        return (
            True,
            f"Created processing-ready MP4 copy ({mode_desc}) in outputs/prepared/{video_id}_ready.mp4 while preserving the original upload.",
        )
