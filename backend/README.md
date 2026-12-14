# BoardVerse AI — FastAPI Backend (Phase 3)

This is the Python **FastAPI** backend for **BoardVerse AI** with **FFmpeg** and **FFprobe** video validation, metadata extraction, and processing-ready video preparation.

## Prerequisites (Windows 11)

- **Python 3.11+**
- **FFmpeg & FFprobe**
  - Verify installation:
    ```powershell
    ffmpeg -version
    ffprobe -version
    ```
  - If not installed on Windows, install with WinGet:
    ```powershell
    winget install Gyan.FFmpeg
    ```
  - Or set `FFMPEG_PATH` and `FFPROBE_PATH` in `backend/.env` (see `backend/.env.example`).

## Setup & Run (Windows PowerShell)

1. Open a terminal inside `backend/`:
   ```powershell
   cd backend
   ```
2. Create and use the virtual environment:
   ```powershell
   python -m venv venv
   .\venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` if needed and verify `ALLOWED_ORIGINS=http://localhost:3000`, `FFMPEG_PATH`, and `FFPROBE_PATH`.
   - *(Optional)* Set `YOUTUBE_API_KEY=<your-youtube-data-api-v3-key>` in `backend/.env` to also fetch exact YouTube video durations via YouTube Data API v3. Without a key, `POST /api/v1/youtube/metadata` uses the official public YouTube oEmbed endpoint (title, channel, thumbnail, availability).
4. Start the FastAPI server:
   ```powershell
   .\venv\Scripts\uvicorn.exe app.main:app --reload --host 0.0.0.0 --port 8000
   ```
5. Open Swagger documentation at [http://localhost:8000/docs](http://localhost:8000/docs).

## Implemented Endpoints (`/api/v1`)

- `GET /api/v1/` — API welcome message and version info
- `GET /api/v1/health` — Backend health check (including FFmpeg/FFprobe availability)
- `POST /api/v1/video/upload` — Chunked video upload, container/FFprobe validation, metadata extraction, and background FFmpeg preparation
- `GET /api/v1/video/list` — List all uploaded videos stored on the backend
- `GET /api/v1/video/status/{video_id}` — Real processing status (`uploaded`, `validating`, `metadata_extracted`, `preparation_completed`, `failed`)
- `GET /api/v1/video/metadata/{video_id}` — Extracted FFprobe metadata (duration, resolution, FPS, codecs, format)
- `POST /api/v1/youtube/metadata` — Validate YouTube URL and retrieve official YouTube metadata (title, channel, thumbnail, availability, and duration when `YOUTUBE_API_KEY` is configured)
- `GET /api/v1/projects`, `POST /api/v1/projects`, `DELETE /api/v1/projects/{project_id}` — Persistent backend project store with upload recovery
- `GET /api/v1/notes/{video_id}` — Structured notes contract placeholder (Phases 5–8)
