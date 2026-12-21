# BoardVerse AI — Hostinger / Linux VPS Production Deployment Guide

This guide documents cloning from GitHub and running BoardVerse AI (`backend/` + `boardverse-ai/`) on a Hostinger KVM VPS (recommended via Docker Compose) or bare-metal Ubuntu/Debian VPS.

## Option A: One-Stack Hostinger VPS via Docker Compose (Recommended)

1. Install Docker & Docker Compose plugin + Nginx + Certbot on your Hostinger Ubuntu VPS, then clone the repository:
   ```bash
   git clone https://github.com/SUNILKUMAR651/EARTHYOUTUBELINK.git
   cd EARTHYOUTUBELINK
   ```
2. Copy `deploy/.env.example` to `deploy/.env` and fill in your domain, database password, and secrets:
   ```bash
   cp deploy/.env.example deploy/.env
   # Generate AUTH_SECRET_KEY cleanly:
   openssl rand -hex 32
   ```
   Edit `deploy/.env` to set:
   - `POSTGRES_PASSWORD=<strong-password>`
   - `AUTH_SECRET_KEY=<64-char-hex-secret>`
   - `ALLOWED_ORIGINS=https://your-domain.com,https://www.your-domain.com`
   - `FRONTEND_BASE_URL=https://your-domain.com`
   - `NEXT_PUBLIC_API_BASE_URL=/api/v1`
   - `AUTH_COOKIE_SECURE=true` (set `false` ONLY temporarily if testing plain `http://YOUR_VPS_IP:3000` without SSL)
   - Optional: `YOUTUBE_API_KEY`, `YTDLP_COOKIES_FILE` (defaults to `/data/youtube_cookies.txt` — if YouTube requests sign-in / bot verification from your cloud VPS IP, place Netscape-format `cookies.txt` from a signed-in browser at `/data/youtube_cookies.txt` inside the backend volume), `YTDLP_PROXY`, and `SMTP_*` (Gmail App Password for Forgot-Password OTP emails).
3. Build and start PostgreSQL + FastAPI Backend (with FFmpeg, Node.js 22 LTS, yt-dlp, yt-dlp-ejs, Tesseract `eng+hin`, Noto Devanagari fonts) + Next.js Frontend:
   ```bash
   docker compose -f deploy/docker-compose.yml up -d --build
   ```
   Note: Even before creating `deploy/.env`, `deploy/docker-compose.yml` has safe defaults so containers start cleanly without missing-file errors.
4. Configure Hostinger domain HTTPS reverse proxy (`/api/v1/*` and `/`) via Nginx:
   - Copy `deploy/nginx.conf.example` to `/etc/nginx/sites-available/boardverse` and replace `boardverse.example.com` with your domain.
   - Obtain SSL via `sudo certbot --nginx -d your-domain.com -d www.your-domain.com` and reload Nginx (`sudo nginx -t && sudo systemctl reload nginx`).
   - Next.js also proxies `/api/v1/:path*` to `http://backend:8000` internally so same-origin browser requests work automatically.

## Option B: Bare-Metal Ubuntu / Debian VPS Setup (Without Docker)

### 1. System Prerequisites
```bash
sudo apt-get update
sudo apt-get install -y python3.12 python3.12-venv nodejs npm ffmpeg tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin fonts-noto-core nginx postgresql
```
Verify Devanagari, English OCR packs, FFmpeg, and Node.js:
```bash
ffmpeg -version && ffprobe -version && node -v && tesseract --list-langs
```
(`eng` and `hin` must both appear in `tesseract --list-langs`.)

### 2. Configuration
1. Copy `backend/.env.production.example` to `backend/.env` and replace all `<...>` placeholders (`AUTH_SECRET_KEY`, `DATABASE_URL`, `ALLOWED_ORIGINS`, `AUTH_COOKIE_SECURE=true`).
2. Copy `boardverse-ai/.env.production.example` to `boardverse-ai/.env.production.local` (or leave `NEXT_PUBLIC_API_BASE_URL` unset when serving through Nginx `/api/v1/` on the same domain—the client resolves `${window.location.origin}/api/v1` automatically).
3. Ensure `ENABLE_YTDLP_INGESTION=true` and `YTDLP_PATH=yt-dlp` (with `nodejs` installed for `yt-dlp-ejs`) are configured so YouTube URL downloads work on VPS. Keep `YOUTUBE_API_KEY` optional for rich metadata.

### 3. Database Setup & Non-Destructive Migration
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

### 4. Production Build & Startup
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

## Health Check & Backups
- **Health Endpoint:** `GET /api/v1/health` (returns HTTP `200`, FFmpeg, FFprobe, OpenCV, Tesseract `eng+hin`, and `fpdf2+uharfbuzz` readiness).
- **VPS YouTube Sign-In / Bot Check Cookies:** If YouTube flags your cloud VPS IP with bot verification, export Netscape-format `cookies.txt` from a signed-in browser session and place it in the persistent backend `/data` volume:
  ```bash
  docker compose --env-file deploy/.env -f deploy/docker-compose.yml cp youtube_cookies.txt backend:/data/youtube_cookies.txt
  ```
  The backend automatically detects `/data/youtube_cookies.txt` (`YTDLP_COOKIES_FILE`) without needing a rebuild.
- **Backup & Restore:** Back up PostgreSQL (`pg_dump -Fc boardverse > boardverse.dump`) alongside the persistent media volumes (`/data/uploads`, `/data/frames`, `/data/ocr`, `/data/outputs`). Restore with `pg_restore -d boardverse boardverse.dump` and rsync/extract media volumes.
