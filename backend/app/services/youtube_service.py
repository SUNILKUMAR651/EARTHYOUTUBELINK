import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from fastapi import HTTPException, status

from app.config import Settings
from app.schemas.youtube_schema import YouTubeMetadataResponse

logger = logging.getLogger(__name__)

YOUTUBE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
ISO_DURATION_PATTERN = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$"
)


class YouTubeService:
    """Official YouTube metadata retrieval via Data API v3 (if configured) or public oEmbed with TTL cache."""

    _cache_lock = threading.Lock()
    DEFAULT_CACHE_TTL_SECONDS = 3600

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.cache_path = (self.settings.output_path / "youtube_metadata_cache.json").resolve()

    @staticmethod
    def extract_video_id(raw_url: str) -> str:
        trimmed = raw_url.strip()
        if not trimmed:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="YouTube URL is required.",
            )

        parsed = urllib.parse.urlparse(trimmed)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid YouTube URL format. Must start with http:// or https://.",
            )

        host = parsed.hostname.lower().removeprefix("www.") if parsed.hostname else ""

        video_id: str | None = None
        if host == "youtu.be":
            parts = [p for p in parsed.path.split("/") if p]
            if parts:
                video_id = parts[0]
        elif host in {"youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com"}:
            query_params = urllib.parse.parse_qs(parsed.query)
            if "v" in query_params and query_params["v"]:
                video_id = query_params["v"][0]
            else:
                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) >= 2 and parts[0] in {"embed", "shorts", "live"}:
                    video_id = parts[1]

        if not video_id or not YOUTUBE_ID_PATTERN.match(video_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Could not extract a valid 11-character YouTube video ID. "
                    "Supported URLs: youtube.com/watch?v=..., youtu.be/..., /shorts/..., or /live/..."
                ),
            )

        return video_id

    @staticmethod
    def _parse_iso8601_duration(duration_iso: str | None) -> float | None:
        if not duration_iso:
            return None
        match = ISO_DURATION_PATTERN.match(duration_iso.strip())
        if not match:
            return None
        days = int(match.group("days") or 0)
        hours = int(match.group("hours") or 0)
        minutes = int(match.group("minutes") or 0)
        seconds = float(match.group("seconds") or 0)
        total = days * 86400 + hours * 3600 + minutes * 60 + seconds
        return round(total, 3) if total > 0 else None

    @staticmethod
    def _http_get_json(url: str, timeout: int = 15, retries: int = 2) -> dict:
        last_exc: Exception | None = None
        for attempt in range(max(1, retries)):
            try:
                req = urllib.request.Request(
                    url,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": "BoardVerseAI/1.0",
                    },
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                # Never retry client 4xx errors; only retry transient 5xx responses
                if err.code < 500 or attempt + 1 >= retries:
                    raise
                last_exc = err
            except Exception as exc:
                last_exc = exc
                if attempt + 1 >= retries:
                    raise
            time.sleep(0.4 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Unexpected YouTube metadata HTTP loop exit.")

    def _read_cached_metadata(
        self, video_id: str, original_url: str, canonical_url: str, allow_stale: bool = False
    ) -> YouTubeMetadataResponse | None:
        with self._cache_lock:
            if not self.cache_path.exists():
                return None
            try:
                store = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except Exception:
                return None
            entry = store.get(video_id)
            if not isinstance(entry, dict):
                return None
            fetched_at_ts = float(entry.get("_fetched_at_epoch", 0.0))
            age = time.time() - fetched_at_ts
            if not allow_stale and age > self.DEFAULT_CACHE_TTL_SECONDS:
                return None
            payload = entry.get("metadata")
            if not isinstance(payload, dict):
                return None
            try:
                meta = YouTubeMetadataResponse.model_validate(payload)
                meta.original_url = original_url
                meta.canonical_url = canonical_url
                meta.cached = True
                return meta
            except Exception:
                return None

    def _write_cached_metadata(self, meta: YouTubeMetadataResponse) -> None:
        with self._cache_lock:
            store: dict = {}
            if self.cache_path.exists():
                try:
                    raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        store = raw
                except Exception:
                    store = {}
            store[meta.video_id] = {
                "_fetched_at_epoch": time.time(),
                "metadata": meta.model_dump(mode="json"),
            }
            tmp_path = self.cache_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(store, indent=2), encoding="utf-8")
            tmp_path.replace(self.cache_path)

    def _fetch_via_data_api_v3(
        self, video_id: str, original_url: str, canonical_url: str, api_key: str
    ) -> YouTubeMetadataResponse:
        query = urllib.parse.urlencode(
            {
                "part": "snippet,contentDetails,status",
                "id": video_id,
                "key": api_key,
            }
        )
        api_url = f"https://www.googleapis.com/youtube/v3/videos?{query}"

        try:
            payload = self._http_get_json(api_url)
        except urllib.error.HTTPError as err:
            if err.code in {401, 403}:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="YouTube Data API v3 rejected the configured YOUTUBE_API_KEY or quota was exceeded.",
                ) from err
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"YouTube Data API v3 request failed with HTTP {err.code}.",
            ) from err
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Unable to reach YouTube Data API v3: {exc}",
            ) from exc

        items = payload.get("items", [])
        if not items:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="YouTube video was not found or is private/unavailable.",
            )

        item = items[0]
        snippet = item.get("snippet", {})
        content_details = item.get("contentDetails", {})
        video_status = item.get("status", {})

        privacy_status = str(video_status.get("privacyStatus") or "public")
        if privacy_status == "private":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This YouTube video is private and cannot be accessed.",
            )

        thumbnails = snippet.get("thumbnails", {})
        thumb_url = (
            (thumbnails.get("high") or {}).get("url")
            or (thumbnails.get("medium") or {}).get("url")
            or (thumbnails.get("default") or {}).get("url")
            or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        )

        duration_iso = content_details.get("duration")
        duration_seconds = self._parse_iso8601_duration(duration_iso)
        embeddable = bool(video_status.get("embeddable", True))

        return YouTubeMetadataResponse(
            video_id=video_id,
            original_url=original_url,
            canonical_url=canonical_url,
            title=str(snippet.get("title") or f"YouTube Video ({video_id})"),
            channel_name=str(snippet.get("channelTitle") or "Unknown Channel"),
            thumbnail_url=str(thumb_url),
            duration_seconds=duration_seconds,
            duration_iso=duration_iso,
            published_at=snippet.get("publishedAt"),
            availability_status="available" if embeddable else "restricted",
            metadata_source="youtube_data_api_v3",
            processing_status="metadata_retrieved",
            ingestion_supported=False,
            cached=False,
            fetched_at=datetime.now(timezone.utc).isoformat(),
            duration_note=None,
            message=(
                "YouTube metadata retrieved via YouTube Data API v3. Direct YouTube video "
                "streams are unavailable under API/DRM policy; associate an authorized local "
                "video or permitted direct media URL to run frame extraction and OCR."
            ),
        )

    def _fetch_via_oembed(
        self, video_id: str, original_url: str, canonical_url: str
    ) -> YouTubeMetadataResponse:
        query = urllib.parse.urlencode({"url": canonical_url, "format": "json"})
        oembed_url = f"https://www.youtube.com/oembed?{query}"

        try:
            payload = self._http_get_json(oembed_url)
        except urllib.error.HTTPError as err:
            if err.code in {400, 404}:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="YouTube video was not found, was deleted, or is private.",
                ) from err
            if err.code in {401, 403}:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "YouTube restricted public oEmbed metadata for this video "
                        "(embedding disabled or access restricted)."
                    ),
                ) from err
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"YouTube oEmbed returned HTTP {err.code}.",
            ) from err
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Unable to reach YouTube oEmbed endpoint: {exc}",
            ) from exc

        thumb_url = str(
            payload.get("thumbnail_url")
            or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        )

        return YouTubeMetadataResponse(
            video_id=video_id,
            original_url=original_url,
            canonical_url=canonical_url,
            title=str(payload.get("title") or f"YouTube Video ({video_id})"),
            channel_name=str(payload.get("author_name") or "Unknown Channel"),
            thumbnail_url=thumb_url,
            duration_seconds=None,
            duration_iso=None,
            published_at=None,
            availability_status="available",
            metadata_source="youtube_oembed",
            processing_status="metadata_retrieved",
            ingestion_supported=False,
            cached=False,
            fetched_at=datetime.now(timezone.utc).isoformat(),
            duration_note=(
                "Duration is unavailable without an authorized YOUTUBE_API_KEY "
                "(YouTube Data API v3) in backend/.env."
            ),
            message=(
                "Public metadata retrieved via official YouTube oEmbed. Direct YouTube "
                "video downloads are unavailable under platform/DRM policy; associate an authorized "
                "local video or permitted direct media URL to run frame extraction and OCR."
            ),
        )

    def fetch_metadata(
        self, youtube_url: str, force_refresh: bool = False
    ) -> YouTubeMetadataResponse:
        video_id = self.extract_video_id(youtube_url)
        canonical_url = f"https://www.youtube.com/watch?v={video_id}"
        original_url = youtube_url.strip()
        api_key = self.settings.youtube_api_key.strip()

        if not force_refresh:
            cached_meta = self._read_cached_metadata(video_id, original_url, canonical_url)
            if cached_meta is not None:
                return cached_meta

        try:
            if api_key:
                result = self._fetch_via_data_api_v3(
                    video_id=video_id,
                    original_url=original_url,
                    canonical_url=canonical_url,
                    api_key=api_key,
                )
            else:
                result = self._fetch_via_oembed(
                    video_id=video_id,
                    original_url=original_url,
                    canonical_url=canonical_url,
                )
            self._write_cached_metadata(result)
            return result
        except HTTPException as exc:
            # Never lose previously cached valid metadata on transient 5xx/timeout refresh failures
            if exc.status_code >= 500:
                stale = self._read_cached_metadata(
                    video_id, original_url, canonical_url, allow_stale=True
                )
                if stale is not None:
                    stale.message = (
                        f"{stale.message} (Served cached metadata after transient upstream error: {exc.detail})"
                    )
                    return stale
            raise
