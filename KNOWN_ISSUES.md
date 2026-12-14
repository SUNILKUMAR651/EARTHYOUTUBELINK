# Known Issues & Open Limitations (Phase 8.3 Checkpoint)

This document tracks verified remaining quality gaps and edge-case risks in the **BoardVerse AI** Phase 8.3 development checkpoint (`C:\Projects\TubePaper AI`). For full visual inspection details and test verification results, see [PHASE_8_3_REPORT.md](./PHASE_8_3_REPORT.md).

---

## 1. Teacher Visibility & Board Masking Risks
- **Unrecoverable Earlier-State Occlusion Risk:** Although the video-wide empty-board canvas estimation (`estimate_empty_board_canvas`) and updated person masking eliminated visible teacher faces, bodies, hands, shirts, glasses, and webcams across all 21 visually inspected pages of the Phase 8.3 acceptance PDFs, future lectures where a teacher stands continuously over unique writing *before* an immediate board erasure (with no clean donor pixels from neighboring frames of the same board state) can still retain partial silhouette artifacts or lose occluded pixels because BoardVerse AI never hallucinates hidden handwriting.
- **Minor Blank-Board Cosmetic Speck:** In the mathematics lecture (`video project`), a small (~8 px) pale pinkish speck remains in the blank lower board area of Q2 intermediate stage `f_00102` (zero human features).
- **Masked Webcam Patch Appearance:** On slide-style lectures with a persistent corner picture-in-picture webcam overlay (`new lecture`), replacing the webcam region with surrounding background board pixels leaves a flat uniform dark board patch in the bottom-right region.

## 2. Incomplete Solution & OCR Text Recovery
- **Question 3 Typed Option `(a)` Omission (`video project`):** All four MCQ options `(a) 50 days/दिन`, `(b) 52 days/दिन`, `(c) 54 days/दिन`, and `(d) 56 days/दिन` are crisp and legible inside Q3's clean board images across all three PDF modes, but the searchable typed text currently omits `(a) 50 days/दिन` and begins at `(b)`.
- **AI Lecture Typed Bullet OCR Slips (`new lecture`):** Searchable typed bullet text in `Hybrid` and `Board Exact` retains minor raw Tesseract character/punctuation errors (`BiaslVariance Tradeoff`, `Supervised (Haeression, classification).`, `° FNN.CNN & RNN architecture`, `OpenAl APis`, `SOL for Data science`, `Multiple inor & major projects`), whereas the embedded clean board snapshots remain sharp and readable.
- **Handwritten Symbol Transcription Limits:** Complex multi-line derivations, vertical factorization tables, fractions, and mathematical cancellations rely on embedded clean-board images rather than full LaTeX/symbolic text conversion whenever OCR confidence is insufficient.

## 3. Duplicate Slide & Near-Identical Solution Stage Risks
- **Pre/Post-Annotation Similar Slide Retention (`new lecture`):** Duplicate suppression cleanly collapsed 401 frames down to 3 board snapshots (`clean slide`, `annotated red-ink slide`, `post-annotation clean state`), but the first clean slide and third post-annotation clean state remain visually very similar when temporary presenter pointer/red marks disappear without permanently altering slide text.
- **Visually Close Clean-Board Math Steps (`Board Exact`):** Once teacher pointing hands and occlusions are removed between adjacent stages (e.g., Q2 Steps 2–3 and Q4 Steps 1–2 in `video project`), consecutive clean board composites can look nearly identical despite minor pixel/chalk differences.

## 4. Browser Verification & External Media Limitations
- **Simulated Mobile Viewports & Physical Device Checks:** Live Chrome DevTools simulation (`360px`, `390px`, `768px`) could not run automatically because `chrome://inspect/#remote-debugging` (`DevToolsActivePort`) was inactive on the Windows host, and physical phone device testing has not yet been performed. Automated HTTP/SSR (`http://localhost:3000`, `http://localhost:8000/api/v1/health`), Tailwind responsive classes (`overflow-x-hidden`, mobile sidebar drawer, mobile PDF viewer fallback), ESLint, TypeScript, and `next build` all passed.
- **Pending YouTube Project (`unit 1`):** External YouTube watch URLs supply metadata only and cannot be ingested without explicitly authorized local media (`AUTHORIZED_MEDIA_DIR`), an authorized direct non-YouTube media URL, or attaching a local video file, so `unit 1` remains intentionally guarded (`HTTP 422` on reconstruct without authorized frames). When authorized media is attached or associated, the full pipeline automatically chains through PDF completion.
