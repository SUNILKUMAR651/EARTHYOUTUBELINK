# BoardVerse AI — Phase 10 Deployment Preparation Guide

This guide documents Linux VPS production setup for BoardVerse AI (`backend/` + `boardverse-ai/`).

## 1. System Prerequisites (Ubuntu / Debian)
```bash
sudo apt-get update
sudo apt-get install -y python3.12 python3.12-venv nodejs npm ffmpeg tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin fonts-noto-core nginx postgresql
```
Verify Devanagari & English OCR packs:
```bash
ffmpeg -version && ffprobe -version && tesseract --list-langs
```
(`eng` and `hin` must both appear in `tesseract --list-langs`.)

## 2. Configuration
1. Copy `backend/.env.production.example` to `backend/.env` and replace all `<...>` placeholders (`AUTH_SECRET_KEY`, `DATABASE_URL`, `ALLOWED_ORIGINS`, `AUTH_COOKIE_SECURE=true`).
2. Copy `boardverse-ai/.env.production.example` to `boardverse-ai/.env.production.local`.
3. Note: Keep `YOUTUBE_API_KEY` optional; public YouTube URLs do **not** bypass platform restrictions or download streams on a VPS. Users attach authorized local media files or permitted direct non-YouTube media URLs.

## 3. Database Setup & Non-Destructive Migration
```bash
cd backend
python3.12 -m venv venv
./venv/bin/pip install -r requirements.txt "psycopg[binary]>=3.2.0"
./venv/bin/python scripts/migrate_phase9_db.py
```
To explicitly recover unowned local projects for a registered owner:
```bash
./venv/bin/python scripts/migrate_phase9_db.py --claim-owner owner@example.com
```

## 4. Production Build & Startup
- **Backend (`--workers 1` preserves single-host in-process job coordination):**
  ```bash
  ./venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
  ```
- **Frontend:**
  ```bash
  cd ../boardverse-ai
  npm ci
  npm run build
  npm run start
  ```
- Or launch PostgreSQL + Backend + Frontend together via Docker Compose:
  ```bash
  docker compose -f deploy/docker-compose.yml up -d --build
  ```

## 5. Health Check & Backups
- **Health Endpoint:** `GET /api/v1/health` (returns HTTP `200`, FFmpeg, FFprobe, OpenCV, Tesseract, and `fpdf2+uharfbuzz` readiness).
- **Backup & Restore:** Back up PostgreSQL (`pg_dump -Fc boardverse > boardverse.dump`) alongside the persistent media volumes (`/data/uploads`, `/data/frames`, `/data/ocr`, `/data/outputs`). Restore with `pg_restore -d boardverse boardverse.dump` and rsync/extract media volumes.
