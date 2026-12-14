# BoardVerse AI — Phase 4 Implementation & Verification Report

**Date:** 2026-12-12  
**Phase:** Phase 4 — Intelligent Video Frame Extraction Engine  
**Workspace:** `c:\Users\megha.MEGHAYADAV123\OneDrive\Desktop\TubePaper AI`  
**Frontend Directory:** `boardverse-ai` (`http://localhost:3000`)  
**Backend Directory:** `backend` (`http://localhost:8000`, Swagger: `http://localhost:8000/docs`)  
**Pre-Phase 4 Verified Backup:** `backups/phase3-pre-phase4` (72 files, 165,376,912 bytes, 0 SHA-256 mismatches)  
**Pre-Gallery-Fix Verified Backup:** `backups/phase4-pre-gallery-fix` (96 files, 0 SHA-256 mismatches)  
**Pre-Auto-Extract-Fix Verified Backup:** `backups/phase4-pre-auto-extract-fix` (98 files, 0 SHA-256 mismatches)  
**Pre-Optimization Verified Backup:** `backups/phase4-pre-opt-fix` (75 files, 0 SHA-256 mismatches)

---

## 1. Implementation Summary

Phase 4 adds an incremental, computer-vision-backed video frame extraction engine and a full-resolution frame review gallery directly into the existing BoardVerse AI FastAPI backend and Next.js frontend without reinitializing either project or modifying existing uploaded videos.

### Capabilities Delivered
- **Incremental Adaptive Extraction (`OpenCV` + `FFprobe`):** Sequential frame decoding using container presentation timestamps (`CAP_PROP_POS_MSEC` with monotonic VFR fallback) and bounded rolling frame buffers (never loading full videos into RAM).
- **Three Extraction Modes Mapped to Project Presets:**
  - `balanced` (~2 fps initial, 5 fps burst, 15s checkpoint)
  - `high_quality` (~5 fps initial, 10 fps burst, higher localized sensitivity)
  - `maximum_accuracy` (~10 fps / source FPS, conservative duplicate filtering)
  - Plus optional `custom_sample_fps` override (`0.2`–`60` fps).
- **Multi-Signal Visual Change Detection:** Combines luminance-normalized pixel differences with 2×2 morphological noise suppression, 8×6 localized grid cell differences (to preserve small mathematical symbols), Wang-style SSIM, 64-bit DCT pHash, Canny edge-change ratio, histogram Bhattacharyya distance, and localized stroke-drop heuristics for `possible_erasure` / `scene_transition` candidates.
- **Pre-Transition Buffer & Quality Evaluation:** Short rolling buffer (`frame_pre_transition_buffer_seconds`, default 2s) preserves the sharpest non-duplicate `pre_transition` frame immediately before transitions/erasures. Frame quality (`sharpness_score` via variance of Laplacian, brightness, contrast, exposure warnings) flags low-quality candidates without discarding unique visual states.
- **Conservative Temporal Duplicate Filtering:** Exact SHA-256 + pHash + SSIM + localized threshold comparison strictly within a 45s rolling temporal window so similar board states later in a lecture are never globally dropped.
- **Persistent Frame Storage & Separate Review Decisions:** Stores full-resolution originals (`png` or `jpg`), 320px JPEG thumbnails, atomic `manifest.json`, `status.json`, and `review_selections.json` under `backend/frames/{video_id}/{extraction_run_id}/`.
- **Frontend Integration:** Added extraction configuration dialog, live polling progress/cancel/retry bar, separate Phase 3 and Phase 4 status badges on `ProjectCard`, responsive `FrameGallery` with summary metrics, filters, sorting, pagination, review selection persistence, full-screen `FrameViewer` (zoom/fit/keyboard navigation/original download), real `DashboardStats` metrics via `/api/v1/video/frames/overview`, and one-click `Recover Backend Videos` + `Associate Local Video` on YouTube drafts without altering original YouTube metadata.

---

## 2. Files Created & Modified

### Backend Files Created
- `backend/app/schemas/frame_schema.py` — Phase 4 Pydantic schemas (`ExtractionModeEnum`, `ExtractionJobStatusEnum`, `CandidateEventTypeEnum`, `FrameExtractionRequest`, `ExtractedFrameMetadata`, `ExtractionSummarySchema`, `ExtractionJobStatusResponse`, `FrameListResponse`, `FrameReviewSelectionSchema`, `FrameOverviewStatsResponse`).
- `backend/app/services/frame_quality_service.py` — Variance of Laplacian sharpness, brightness, contrast, exposure, and warning evaluator.
- `backend/app/services/visual_change_service.py` — Multi-signal visual change, localized 8×6 grid diff, SSIM, DCT pHash, Canny edge delta, and possible-erasure candidate detector.
- `backend/app/services/frame_deduplication_service.py` — Conservative temporal duplicate filter.
- `backend/app/services/frame_sampling_service.py` — Adaptive base/burst sampling strategy builder.
- `backend/app/services/frame_storage_service.py` — Secure path-contained frame/thumbnail writer, atomic JSON manifest/status/review persistence, disk checks, and overview stats aggregator.
- `backend/app/services/frame_extraction_service.py` — Incremental OpenCV decoding loop, rolling pre-transition buffer, and manifest builder.
- `backend/app/services/frame_job_service.py` — Thread-safe bounded `ThreadPoolExecutor` job coordinator, duplicate-run `409` prevention, cooperative cancellation, retry, and backend-restart `interrupted` detection.
- `backend/app/routes/frames.py` — Phase 4 FastAPI router mounted under `/api/v1/video/...`.
- `backend/tests/test_visual_change.py`
- `backend/tests/test_frame_quality.py`
- `backend/tests/test_frame_deduplication.py`
- `backend/tests/test_frame_extraction.py`
- `backend/tests/test_frame_api.py`

### Backend Files Modified
- `backend/requirements.txt` — Added `opencv-python-headless`, `numpy`, `pillow`, `pytest`, `httpx`.
- `backend/app/config.py`, `backend/.env`, `backend/.env.example` — Added Phase 4 frame extraction configuration variables.
- `backend/app/main.py` — Mounted `frames.router`.
- `backend/app/routes/health.py` — Added `opencv_available` and updated `phase` to `Phase 4`.
- `backend/app/schemas/project_schema.py` & `backend/app/services/project_service.py` — Added optional Phase 4 tracking fields and `recover_dismissed_uploads()`.
- `backend/app/routes/projects.py` — Added `POST /api/v1/projects/recover-uploads`.

### Frontend Files Created
- `boardverse-ai/src/components/FrameQualityIndicator.tsx`
- `boardverse-ai/src/components/FrameExtractionStatus.tsx`
- `boardverse-ai/src/components/FrameExtractionProgress.tsx`
- `boardverse-ai/src/components/FrameExtractionDialog.tsx`
- `boardverse-ai/src/components/FrameExtractionSummary.tsx`
- `boardverse-ai/src/components/FrameFilters.tsx`
- `boardverse-ai/src/components/FrameCard.tsx`
- `boardverse-ai/src/components/FrameViewer.tsx`
- `boardverse-ai/src/components/FrameGallery.tsx`

### Frontend Files Modified
- `boardverse-ai/src/types/project.ts` — Added Phase 4 TypeScript interfaces and optional `ProjectDraft` extraction fields.
- `boardverse-ai/src/lib/api.ts` — Added Phase 4 API client functions and `resolveBackendAssetUrl()`.
- `boardverse-ai/src/components/ProjectCard.tsx` — Added Phase 4 status badge, Extract/View/Cancel/Retry actions, live job polling, and YouTube local video association.
- `boardverse-ai/src/components/DashboardStats.tsx` — Wired real backend Phase 4 stats (`Videos Extracted`, `Selected Frames`, `Frames Requiring Review`) while keeping `PDF Notes Generated: 0`.
- `boardverse-ai/src/components/Sidebar.tsx` — Displays `Phase 4 · Backend Connected` and `FFmpeg & OpenCV Ready`.
- `boardverse-ai/src/components/BoardVerseApp.tsx` — Fetches `/api/v1/video/frames/overview` and adds `Recover Backend Videos` action in My Projects.

---

## 3. Dependencies Installed (`backend/venv`)

- `opencv-python-headless` `5.1.0.95` (`cv2` `5.1.0`)
- `numpy` `2.5.5`
- `pillow` `13.0.0`
- `pytest` `9.2.0`
- `httpx` `0.29.0`

---

## 4. Existing Data & Original Video Preservation Results

- **Original Uploaded Videos Preserved (SHA-256 Verified Before & After Extraction):**
  - `38acd384-369d-4a70-880d-40c0a93fc958` (`WIN_20261207_22_36_55_Pro.mp4`, 32,874,587 bytes): SHA-256 `77d647f5553fd3d954548e2f7a6589cbea27852e0b9269ad35432e8dc3503d74` **MATCHED** after extraction (**PASS**).
  - `9b491a9a-949e-4f64-ac06-5785d49e20c3` (`WIN_20250918_10_26_57_Pro.mp4`, 131,867,422 bytes): SHA-256 `578c63349a4253160662b81f43a37535561c4faf023d2f57c65bca620eadc3b2` **MATCHED** after extraction (**PASS**).
- **Existing Projects & Metadata:**
  - `backend/outputs/projects_store.json` retained YouTube project `c6af1be3-4683-456c-a486-fe62e2d0294d` (`"unit 1"`, `youtubeVideoId: "e40N_MdZR4I"`, `status: "metadata_retrieved"`) and recovered project `recovered-38acd384-369d-4a70-880d-40c0a93fc958` with zero duplicates.
  - Note: `9b491a9a-949e-4f64-ac06-5785d49e20c3` was already listed under `dismissed_video_ids` in `projects_store.json` from prior workspace activity; its `.mp4` and `.meta.json` files remain intact and can be restored to My Projects in one click via the new **Recover Backend Videos** button (`POST /api/v1/projects/recover-uploads`).

---

## 5. Actual Extraction Results on Both Existing Videos (`balanced` mode, PNG)

| Metric | Video 1 (`38acd384-369d-4a70-880d-40c0a93fc958`) | Video 2 (`9b491a9a-949e-4f64-ac06-5785d49e20c3`) |
| --- | --- | --- |
| Extraction Run ID | `e35c76b8-ab7d-49ab-9531-2df0947d285e` | `7d582d80-ee98-43ce-b3da-2e493acba8d8` |
| Duration / Resolution / FPS | `62.377s` · `1280x720` · `15.023 fps` | `129.617s` · `1280x720` · `29.996 fps` |
| Configured Sample Rate | `2.0 fps` (adaptive bursts) | `2.0 fps` (adaptive bursts) |
| Analyzed Frame Count | `206` | `585` |
| Selected Frame Count | `61` | `379` |
| Redundant Frames Skipped | `146` | `214` |
| Potential Transitions / Possible Erasures | `1` transition · `0` erasures | `12` transitions · `1` erasure |
| Low-Quality Flagged Candidates | `61` (see Section 8 threshold note) | `379` (see Section 8 threshold note) |
| Extraction Duration | `45.4s` | `161.6s` |
| Generated Storage Size | `43,233,609` bytes (`~41.2 MB`) | `261,753,881` bytes (`~249.6 MB`) |
| Original Resolution Preserved | `1280x720` PNG + 320px JPG thumbs | `1280x720` PNG + 320px JPG thumbs |
| Image & Thumbnail HTTP Serving | `200 OK` (`image/png`, `image/jpeg`) | `200 OK` (`image/png`, `image/jpeg`) |

---

## 5B. Frame Extraction Optimization Results (`b858d284-07fc-4e89-b3ca-d79299a94e8e`, 5m49s Math Lecture)

Isolated post-edit benchmark executed on `project_video.mp4` (`349.669s`, `848x478`, `69,316,689` bytes) without modifying or deleting the user's original run (`7214d1b6-b442-4588-8099-c21f7d953a22`):

| Metric (`balanced` mode) | Before Optimization (Baseline PNG) | After Optimization (PNG Level 4) | Delta |
| --- | --- | --- | --- |
| Analyzed Frame Count | `1744` (`~5.0 fps` locked) | `834` (`~2.38 fps` adaptive) | **-52.2%** |
| Selected Frame Count | `1691` | `247` | **-85.4%** |
| Redundant / Motion Frames Skipped | `53` | `621` | **+568 skipped** |
| Possible Erasures / Transitions Detected | `2` erasures · `2` transitions | `5` erasures · `34` transitions | **+3 erasures · +32 transitions** |
| Extraction Duration | `367.06s` | `41.38s` | **-88.7% (8.87× faster)** |
| Generated Storage Size | `556,790,055` bytes (`531.0 MB`) | `79,961,254` bytes (`76.26 MB`) | **-85.6%** |

*Notes:* Running the same optimized pipeline with `output_format="jpg"` (`FRAME_JPEG_QUALITY=95`) measured `29.68 MB` (`31,119,940` bytes) storage in an isolated pre-erasure-guard benchmark run. On disk, run `b858d284-07fc-4e89-b3ca-d79299a94e8e` now reflects the optimized `247` selected / `834` analyzed frames (`76.27 MB`), bringing active totals across all 3 videos (`61 + 379 + 247`) to `687` selected frames.

---

## 6. Test Matrix & Verification Results

| Test / Check | Classification | Observed Evidence |
| --- | --- | --- |
| Backend Pytest Suite (`pytest tests -v`) | **PASS** | `12 passed` in `12.02s` across `test_frame_api.py`, `test_frame_deduplication.py`, `test_frame_extraction.py`, `test_frame_quality.py`, and `test_visual_change.py` — covering all 7 filters, all 4 sorts, review marking/unmarking (including low-quality frames), Re-Extract Frames, invalid upload `400` rejection, automatic Phase 4 extraction on upload, duplicate `409` guard, cancellation, and interrupted retry. |
| Live API, Frame Integrity & Data Preservation Check | **PASS** | Verified against running FastAPI server (`127.0.0.1:8000`): `GET /api/v1/health` (`Phase 4`, `FFmpeg=True`, `OpenCV=True`), `GET /api/v1/projects` (`3` projects, zero duplicates), `GET /api/v1/video/frames/overview` (`3/3` extracted, `687` selected frames: `61` + `379` + `247`, `439` needing review, `0` failed), chronological timestamps, PNG/JPEG `Image.verify()` + `200 OK` images & thumbnails, `GET /api/v1/notes/{id}` (`pdf_ready=False`), and SHA-256 match for both original MP4 backups. |
| Live Upload → Auto Phase 4 → Re-Extract → Review Persistence → Restart E2E | **PASS** | Earlier controlled `9.0s` lecture MP4 E2E verified Phase 3 completion, automatic Phase 4 completion (`4` frames / `19` analyzed in `1.23s`), proxy `200 OK`, all 7 filters, sorting, review unmarking persistence, live `409` duplicate guard, Re-Extract to JPG, temporary YouTube `Associate Local Video` persistence across backend restart, and invalid `.txt` `400` rejection with clean teardown. |
| Controlled Synthetic Video Test (12s, no audio, 9 states) | **PASS** | Verified in `pytest` (`test_controlled_synthetic_educational_video_extraction`): retained sequential math equations, flagged blurry unique step (`is_low_quality=True`), detected erasure & pre-transition states, skipped duplicates, preserved `1280x720` resolution and chronological timestamps. |
| Live YouTube Metadata & Preservation | **PASS** | `POST /api/v1/youtube/metadata` returned HTTP `200` (`youtube_oembed`) for `e40N_MdZR4I`; saved YouTube draft `c6af1be3-4683-456c-a486-fe62e2d0294d` and its metadata remained intact without claiming direct YouTube stream extraction. |
| Frontend TypeScript (`npx.cmd tsc --noEmit`) | **PASS** | Exited `0` in `task-795`. |
| Frontend ESLint (`npm.cmd run lint`) | **PASS** | Exited `0` in `task-795`. |
| Frontend Production Build (`npm.cmd run build`) | **PASS** | Exited `0` (`task-795`, Next.js 16.5.1 Turbopack build + static generation). |
| Automated Browser E2E via Chrome DevTools MCP | **BLOCKED** | Unavailable without Chrome remote debugging enabled (`DevToolsActivePort` absent). Interactive browser controls must be verified manually at `http://localhost:3000`. |

---

## 7. Errors Discovered & Fixes Applied

1. **Global SSIM Vetoing Small Math Symbol Changes:** In `visual_change_service.py`, `localized_change >= loc_thresh` was initially gated by `ssim_score < 0.996`. On a 1280×720 board, changing `Step 1` to `Step 2` yielded `localized_change_score=0.0166` while global `ssim_score=0.9994`. Removing the `ssim_score < 0.996` veto allowed localized mathematical updates to be preserved reliably.
2. **Synchronous Route Handlers & Event-Loop Blocking:** Converting Phase 4 endpoints in `backend/app/routes/frames.py` and blocking handlers in `youtube.py`, `projects.py`, `notes.py`, and `video.py` from `async def` to `def` ensures FastAPI executes synchronous OpenCV, FFprobe, YouTube `urllib`, and disk JSON I/O on AnyIO's worker threadpool without stalling the asyncio event loop.
3. **Webcam Noise Sensitivity:** Added 2×2 morphological opening (`cv2.MORPH_OPEN`) and tuned `frame_visual_change_threshold=0.055` / `frame_localized_change_threshold=0.025` to reduce false triggers from webcam sensor noise while retaining localized strokes.
4. **React 19 `react-hooks/set-state-in-effect` ESLint Errors:** Refactored `FrameViewer.tsx`, `FrameGallery.tsx`, and `ProjectCard.tsx` to avoid synchronous `setState` inside `useEffect` bodies.
5. **Frame Gallery `(HTTP 0): Failed to fetch` & False Empty-Filter Message:**
   - *Root Causes Diagnosed:* (a) The backend on port `8000` was not running when actions were clicked, while `BoardVerseApp.tsx` only checked `/health` once on mount so the header stayed stuck on `API Online`; (b) `ALLOWED_ORIGINS` only allowed `http://localhost:3000` (missing `http://127.0.0.1:3000`) and lacked IPv4 `127.0.0.1:8000` fallback on Windows IPv6 `::1` stalls; (c) `FrameGallery.tsx` rendered `"No frames match the current filter"` even when `errorMessage` was active, used `Promise.all` instead of `Promise.allSettled` (without passing `AbortSignal` to `getFrameReviewSelections`), and did not reset `eventFilter` to `"all"` on reopen.
   - *Fixes Applied:* Added `http://127.0.0.1:3000` to `ALLOWED_ORIGINS` (`config.py`, `.env`, `.env.example`), added Next.js same-origin image/thumbnail rewrite (`next.config.ts`), added automatic IPv4 `127.0.0.1:8000` API fallback & `boardverse:backend-unreachable`/`reachable` events (`api.ts`) + periodic/focus health probing (`BoardVerseApp.tsx`), added image fallback in `FrameCard.tsx` & `FrameViewer.tsx`, separated Loading / API Error + Retry / No Extracted Frames / No Matching Filter states in `FrameGallery.tsx`, and conditionally mounted `FrameGallery` in `ProjectCard.tsx` so `"All frames"` is always the default filter.
6. **YouTube Refresh Preservation & Project Count Drift (`3` → `2`):** Preserved prior YouTube metadata when refresh fails (`YouTubeUrlInput.tsx` & `ProjectCard.tsx`), synced Phase 4 fields and reconciled dismissed `recovered-*` drafts in `mergeBackendProjects()` (`storage.ts`), and added a non-intrusive hidden-uploads notice in `BoardVerseApp.tsx` without auto-restoring deleted items.
7. **Newly Uploaded Videos Not Automatically Extracting Frames:**
   - *Root Cause:* `VideoService.run_preparation(video_id)` completed Phase 3 (`preparation_completed`) without invoking `FrameJobService.start_extraction(...)`, and both `NewProjectForm.tsx` and `ProjectCard.tsx` (`handleInlineFileUpload`) stopped polling once Phase 3 reached `preparation_completed` without subscribing to automatic Phase 4 extraction progress or refreshing dashboard counts. Additionally, `ProjectService.upsert_project()` could drop Phase 4 summary status fields if a client project save omitted them.
   - *Files Modified:*
     - `backend/app/config.py`, `backend/.env`, `backend/.env.example`: Added `FRAME_AUTO_EXTRACT_ON_UPLOAD=true` (`frame_auto_extract_on_upload`).
     - `backend/app/schemas/video_schema.py`: Added `frame_extraction_status` and `frame_extraction_run_id` to `VideoUploadResponse` and `VideoStatusResponse`.
     - `backend/app/routes/video.py` & `backend/app/services/video_service.py`: Added `preserve_intermediate_steps` and `auto_extract_frames` upload form options, persisted them in `{video_id}.meta.json`, and implemented `_trigger_auto_frame_extraction()` invoked automatically at the end of `run_preparation()` only after Phase 3 reaches `preparation_completed` (reusing `FrameJobService.start_extraction()` with duplicate `409` protection).
     - `backend/app/services/project_service.py`: Preserved on-disk Phase 4 `status.json` metadata during `upsert_project()`.
     - `boardverse-ai/src/lib/api.ts`, `boardverse-ai/src/components/FrameExtractionStatus.tsx`, `boardverse-ai/src/components/NewProjectForm.tsx`, `boardverse-ai/src/components/ProjectCard.tsx`, `boardverse-ai/src/components/BoardVerseApp.tsx`: Forwarded upload flags, added `Phase 4: Frame Extraction Queued` badge, polled Phase 4 live progress automatically after Phase 3 completes, surfaced `Total Analyzed` / `Selected Frames` / `View Frames` / `Re-Extract Frames` / `Retry Extraction` directly in `NewProjectForm` and `ProjectCard`, and refreshed dashboard stats via `onExtractionUpdated`.
     - `backend/tests/test_frame_api.py`: Added `test_upload_triggers_automatic_frame_extraction_and_rejects_invalid_video`.
8. **Balanced 2 FPS Analyzing 1744 Frames (5 FPS Lock), Selecting 1691/1744, and 367s/531MB Storage:**
   - *Root Causes Diagnosed:*
     1. Every selected localized change extended `burst_until_ts = pts_sec + 1.5` unconditionally at `5.0 fps`, keeping `Balanced` (`2.0 fps`) locked in `5.0 fps` burst mode for all `349.67s` (`1744` frames).
     2. Continuous teacher/hand motion caused immediate anchor drift onto mid-motion frames (making every 0.2s movement look like a `localized_change` + triggering `edge_change >= 0.012`), producing `1686` `localized_change` frames (`531 MB` lossless PNG).
     3. `FrameDeduplicationService.check_duplicate()` called `compare()` (full float64 SSIM + 8×6 Python grid) against up to 8 recent anchors per analyzed frame, and `is_major_transition` allowed old blank anchors in `recent_anchors` to suppress returning-to-blank erasures.
     4. `FrameGallery.tsx` and `FrameViewer.tsx` forced `isNeedsReview` via `|| frame.is_low_quality`, preventing users from unmarking `Needs Review` on low-quality candidates.
   - *Fixes Applied:*
     - Restricted burst triggers to major transitions or `combined_change_score >= 0.14` with a `1.6s` cooldown (`frame_sampling_service.py`, `frame_extraction_service.py`).
     - Added O(1) motion-stabilization coalescing (`FRAME_MOTION_STABILIZE_ENABLED=true`, `FRAME_MOTION_STEP_THRESHOLD=0.018`, `FRAME_MOTION_MAX_WAIT_SECONDS=2.2`) to wait briefly for active hand/teacher motion to settle while always flushing pre-transition buffers before erasures/transitions (`frame_extraction_service.py`, `visual_change_service.py`, `config.py`).
     - Added O(1) pHash pre-filtering in `FrameDeduplicationService.check_duplicate()`, float32 downscaled SSIM in `VisualChangeService.compute_ssim()`, configurable lossless `FRAME_PNG_COMPRESSION=4` in `frame_storage_service.py`, and erasure bypass of stale `recent_anchors`.
     - Auto-seeded `needs_review_frame_ids` from `is_low_quality` frames per run in `frame_storage_service.py` and removed the `|| frame.is_low_quality` UI override in `FrameGallery.tsx` & `FrameViewer.tsx` so marking AND unmarking **Review** persists accurately; synced Dashboard stats on gallery close in `ProjectCard.tsx` and `NewProjectForm.tsx`.
     - Added `test_gallery_filters_sorting_review_unmarking_and_reextract` in `backend/tests/test_frame_api.py`.

---

## 8. Remaining Limitations & Calibration Notes

- **Webcam Sharpness Threshold Calibration:** The real uploaded webcam videos (`WIN_20261207_22_36_55_Pro.mp4` and `WIN_20250918_10_26_57_Pro.mp4`) naturally exhibit Laplacian variance around `10–25` due to camera softness/H.264 compression, so the default `FRAME_BLUR_LAPLACIAN_THRESHOLD=65.0` flagged all frames from those webcam recordings as low-quality review candidates (preserving every frame, without discarding any). Users recording with soft webcams can lower `FRAME_BLUR_LAPLACIAN_THRESHOLD` (e.g. to `15.0`–`25.0`) in `backend/.env`.
- **Automated Browser E2E Unavailable Without Remote Debugging:** Automated Chrome DevTools testing remains marked `BLOCKED` by user privacy choice (no Chrome remote debugging). All backend APIs, extraction pipelines, TypeScript types, lint rules, and the production Next.js bundle passed; interactive UI behavior should be confirmed using the manual browser steps below at `http://localhost:3000`.
- **Future Phases Unimplemented (Per Boundary):** Board region segmentation, perspective correction, OCR, handwriting/math recognition, AI note synthesis, and PDF export remain pending Phases 5–9.

---

## 9. Exact Startup Commands & Running URLs

### Backend (`http://localhost:8000`)
```powershell
cd "c:\Users\megha.MEGHAYADAV123\OneDrive\Desktop\TubePaper AI\backend"
.\venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```
- API Root: http://localhost:8000/api/v1/
- Health Check: http://localhost:8000/api/v1/health
- Swagger Docs: http://localhost:8000/docs

### Frontend (`http://localhost:3000`)
```powershell
cd "c:\Users\megha.MEGHAYADAV123\OneDrive\Desktop\TubePaper AI\boardverse-ai"
npm.cmd run start
```
*(Or `npm.cmd run dev` for hot-reloading development mode.)*
- Dashboard & Gallery UI: http://localhost:3000

### Manual Browser Verification Steps
1. Open http://localhost:3000 and verify **API Online**, **Phase 4 · Backend Connected** (`FFmpeg & OpenCV Ready`), **Videos Extracted: 3**, **Selected Frames: 687**, and **PDF Notes Generated: 0**.
2. Open **My Projects**; verify all 3 existing projects (`video project`, `unit 1` YouTube draft, and `WIN_20261207_22_36_55_Pro`) render with zero duplicates (click **Recover Backend Videos** if you also want `WIN_20250918_10_26_57_Pro` shown alongside them).
3. Click **View Frames** on `video project` (`247` frames) or `WIN_20261207_22_36_55_Pro` (`61` frames) and test:
   - Thumbnails loading and chronological order (`#1`, `#2`, ... with timestamps).
   - All 7 filters (**All frames**, **Visual changes**, **Possible board erasures**, **Scene transitions**, **Periodic checkpoints**, **Low-quality candidates**, **Selected frames**) and all 4 sort options.
   - **Select Visible**, **Deselect Visible**, individual frame selection, **Important** toggle on/off, and **Review** mark/unmark.
   - Full-screen **FrameViewer** zoom (`+`, `-`, `Fit`), `←`/`→` keyboard navigation, and **Download Original**.
4. Test **Re-Extract Frames** (mode/format options + progress bar) and test **Associate Local Video** on a YouTube project using a local MP4 copy (verifying original YouTube metadata remains intact).
5. Upload a brand-new local `.mp4` in **New Project** (or **Quick Project Studio**): verify Phase 3 completes (`Preparation Completed`), Phase 4 automatically transitions from `Queued` -> `Extracting Frames` -> `Frame Extraction Completed` without clicking an extract button, and extracted frames persist across a browser refresh (`F5`).

---

## 10. Phase 5 Readiness Assessment

**Status:** **READY FOR PHASE 5 (OCR & Board-Region Pipeline)** from all backend, extraction, API, TypeScript, lint, and build verification checks; interactive browser UI actions are ready for your manual walkthrough at `http://localhost:3000`. Phase 4 already produces chronologically ordered full-resolution PNG/JPG frames, `manifest.json` manifests, and user-curated `review_selections.json` frame lists per `video_id`.
