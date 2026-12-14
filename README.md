# BoardVerse AI

**BoardVerse AI** converts educational lecture videos (digital boards, chalkboards, whiteboards, and presentation slides) into structured, chronological, student-ready A4 PDF lecture notes with Devanagari Hindi and English support, teacher occlusion removal, clean board reconstruction, side-by-side Notes Editor verification, and three PDF output modes (**Hybrid**, **Board Exact**, and **Original Snapshot**).

> **Architecture Note:** BoardVerse AI is strictly a visual board-to-PDF application (voice/transcription modules were permanently removed in Phase 7). Audio tracks in source videos remain untouched on disk.

---

## Repository Structure

```text
BoardVerse AI/
├── deploy/                   # Production Dockerfiles, docker-compose, Nginx HTTPS config, and deployment guide
├── backend/                  # FastAPI backend, OpenCV CV pipeline, Tesseract OCR, fpdf2 PDF engine, SQLite/PostgreSQL DB
│   ├── app/                  # Routes, schemas, auth dependencies, DB models/migrations, CV/OCR/PDF services
│   ├── assets/fonts/         # Devanagari/Unicode TTF fonts (NirmalaUI Regular & Bold) for HarfBuzz shaping
│   ├── scripts/              # Non-destructive Phase 9 DB migration & ownership recovery CLI
│   ├── tests/                # Backend pytest regression & Phase 9 production-readiness suites
│   ├── .env.example          # Backend development environment template (copy to backend/.env)
│   ├── .env.production.example # Backend PostgreSQL + HTTPS production environment template
│   └── requirements.txt      # Python package dependencies (includes sqlalchemy>=2.0.30)
├── boardverse-ai/            # Next.js 16 + TypeScript + Tailwind CSS dark-theme frontend & Auth Workspace
│   ├── public/               # Static frontend SVG assets
│   ├── src/                  # App Router pages, AuthGate, dashboard, PDF Studio, side-by-side Notes Editor
│   ├── .env.example          # Frontend environment template (copy to boardverse-ai/.env.local)
│   ├── .env.production.example # Frontend production API origin template
│   ├── package.json          # Node.js dependencies and scripts
│   └── package-lock.json     # Locked frontend dependency tree
├── PHASE_3_REPORT.md ... PHASE_9_REPORT.md   # Chronological milestone & verification reports
├── KNOWN_ISSUES.md           # Documented PDF quality edge cases and open limitations
└── .gitignore                # Excludes secrets, .env files, venv, node_modules, media, frames, PDFs, DBs, backups
```

---

## Prerequisites (Windows 11)

- **Python 3.11+**
- **Node.js 20+** and **npm**
- **FFmpeg & FFprobe** available on `PATH` (or configured via `FFMPEG_PATH` / `FFPROBE_PATH`)
- **Tesseract OCR v5+** with English (`eng`) and Hindi (`hin`) traineddata installed (`OCR_LANGUAGES=eng+hin`)

Verify system tools in PowerShell:

```powershell
python --version
node --version
ffmpeg -version
ffprobe -version
tesseract --version
tesseract --list-langs
```

---

## Installation & Configuration

### 1. Backend Setup (`backend/`)

```powershell
cd backend
python -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Review `backend/.env` and replace placeholder values only if needed:
- `ALLOWED_ORIGINS=http://localhost:3000,http://127.0.0.1:3000`
- `FFMPEG_PATH` / `FFPROBE_PATH` / `TESSERACT_PATH`
- Optional `YOUTUBE_API_KEY` (leave blank to use public YouTube oEmbed metadata without duration quota)
- Optional `AUTHORIZED_MEDIA_DIR` for explicitly authorized local `<youtube_id>.mp4` files
- `AUTH_REQUIRED=true` (enforces registration, login, project ownership isolation, and session expiration)
- Optional `DATABASE_URL` (leave blank for portable SQLite in `backend/outputs/boardverse.db`, or set PostgreSQL URL in production)

Initialize the relational database (optional — also runs automatically at backend startup):

```powershell
.\venv\Scripts\python.exe scripts\migrate_phase9_db.py
# To recover unassigned local Phase 1-8.3 projects for a registered account:
.\venv\Scripts\python.exe scripts\migrate_phase9_db.py --claim-owner your-email@example.com
```

### 2. Frontend Setup (`boardverse-ai/`)

```powershell
cd ..\boardverse-ai
npm.cmd install
Copy-Item .env.example .env.local
```

Verify `boardverse-ai/.env.local` points to your local backend API:

```env
NEXT_PUBLIC_API_BASE_URL=http://localhost:8000/api/v1
```

---

## Running the Application

Start the **Backend** (Terminal 1 from `backend/`):

```powershell
.\venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
```

Start the **Frontend** (Terminal 2 from `boardverse-ai/`):

```powershell
npm.cmd run dev
```

Access the running services:
- **Frontend Dashboard:** http://localhost:3000
- **Backend Health Check:** http://localhost:8000/api/v1/health
- **Interactive Swagger API Docs:** http://localhost:8000/docs

---

## Key Features & PDF Modes

- **Automatic Upload-to-PDF Pipeline:** Upload lecture video → FFmpeg preparation → adaptive frame extraction → board detection & teacher occlusion removal → Hindi/English OCR → chronological solution reconstruction → duplicate suppression → PDF quality validation → ready for direct download.
- **Three PDF Output Modes:**
  1. **Hybrid (Default):** Searchable Hindi/English questions and MCQ options paired with clean teacher-removed board solution stages.
  2. **Board Exact:** Structured board typography and equations backed by visual evidence where OCR is uncertain.
  3. **Original Snapshot:** Clean chronological board snapshots deduplicated against unchanged teacher movements and webcam overlays.
- **Side-by-Side Notes Editor:** Optional inspection workspace comparing clean/raw frames against OCR text, block types, and manual edits without losing original evidence.

---

## Testing & Verification Commands

Run backend regression tests (from `backend/`):

```powershell
.\venv\Scripts\python.exe -m pytest tests -q
.\venv\Scripts\python.exe -m pip check
```

Run frontend checks (from `boardverse-ai/`):

```powershell
.\node_modules\.bin\tsc.cmd --noEmit
npm.cmd run lint
npm.cmd run build
```

---

## Documentation, Security & Deployment Readiness

- **Milestone Reports:** See `PHASE_3_REPORT.md` through `PHASE_9_REPORT.md` and [PHASE_9_FINAL_REPORT.md](./PHASE_9_FINAL_REPORT.md).
- **YouTube Integration Note:** Public YouTube URLs retrieve official metadata cleanly (`youtube_oembed` / `youtube_data_api_v3`). Because YouTube does not allow unauthenticated stream extraction, attaching an authorized local video or permitted direct non-YouTube media URL triggers automatic FFmpeg → Frame Extraction → OCR → Reconstruction → PDF delivery cleanly.
- **Production VPS Guide & Docker/Nginx Templates:** See [deploy/DEPLOYMENT.md](./deploy/DEPLOYMENT.md), [deploy/docker-compose.yml](./deploy/docker-compose.yml), and [deploy/nginx.conf.example](./deploy/nginx.conf.example).
- **Open Limitations:** See [KNOWN_ISSUES.md](./KNOWN_ISSUES.md).
- **Sensitive & Runtime Data:** Local `.env` files, API keys, passwords, SQLite DBs, uploaded MP4s, extracted frames, OCR stores, generated PDFs, `venv/`, `node_modules/`, `.next/`, and recovery `backups/` are excluded by `.gitignore`.
