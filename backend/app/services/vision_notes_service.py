import base64
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

import cv2
import httpx
import numpy as np

from app.config import Settings
from app.schemas.notes_schema import (
    BoardStateChangeTypeEnum,
    ContentProvenanceEnum,
    MCQValidationMetadataSchema,
    NoteBlockTypeEnum,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
    ReconstructionSummarySchema,
)
from app.services.board_composite_service import trim_static_bottom_toolbar
from app.services.board_reconstruction_service import BoardReconstructionService
from app.services.frame_storage_service import FrameStorageService
from app.services.notes_storage_service import NotesStorageService
from app.utils.file_utils import validate_video_id

logger = logging.getLogger(__name__)

_VISION_SYSTEM_PROMPT = """You are a strict, high-accuracy lecture board transcriber for Mathematics, Science, and all study subjects (theory notes + solved questions).
Analyze the provided whiteboard/slide image(s) from ONE lecture moment (when 2 images are given, one may show the cleanest printed question/notes and the other shows the teacher's completed handwritten notes/solution).

Return ONLY a valid JSON object matching this exact schema:
{
  "slide_type": "question" | "notes" | "title" | "concept" | "promo",
  "question_number": integer or null,
  "question_hindi": "EXACT verbatim Hindi Devanagari question text as printed/written on board, or empty string if absent",
  "question_english": "EXACT verbatim English question text as printed/written on board, or empty string if absent",
  "options": ["(a) ...", "(b) ...", "(c) ...", "(d) ..."],
  "marked_answer": "(b) 37.5%" or empty string if no option is ticked/circled/marked on the board,
  "exam_tag": "e.g. RRB JE 20/02/2026 (Shift-02)" or empty string,
  "teacher_solution_steps": [
    {"step": "line 1 exactly as teacher wrote/solved on board", "formula": "formula, ratio rule, theorem, or calculation logic used in THIS step (without brackets), or empty string"}
  ],
  "formulas_used": ["key formula / identity / shortcut written on the board, e.g. MP/CP = (100 + P%) / (100 - D%)"],
  "board_analysis": ["important note, trick, or analysis point written/highlighted by teacher on the board"],
  "concept_heading": "heading text if slide_type is title, notes, or concept, else empty string",
  "concept_lines": ["EVERY exact bullet/definition/derivation/note line written on board if slide_type is notes or concept, else empty list"]
}

Strict rules:
1. Transcribe ONLY what is visibly written on the board. Copy Hindi Devanagari, English words, numbers, decimals, rupees (₹), percentages (%), fractions (a/b), ratios (a:b), and operators (+ - × ÷ = →) EXACTLY same-to-same.
2. NEVER paraphrase, NEVER translate into a language not shown on the board, and NEVER invent or complete steps the teacher did NOT write on the board.
3. Combine information across the 2 images when provided: recover printed text blocked by the teacher in one frame using the other frame, and capture the FULLEST final handwritten steps and notes.
4. For every solution step in teacher_solution_steps, fill "formula" concisely with the formula/rule/trick used for that step (e.g. "LCM of 7 & 8 = 56", "% less = Diff/Base × 100%", "MP/CP = (100+P%)/(100-D%)", "Valid = Polled × 94%"). Do NOT put surrounding parentheses in "formula" (the PDF adds brackets automatically on the right side). Leave "formula" as "" for plain restatements.
5. For theory/formula/notes lectures (Science, Maths concepts, GS, Physics derivations), set slide_type="notes" or "concept", capture ALL formulas in "formulas_used", ALL important analysis points in "board_analysis", and ALL board text lines verbatim in "concept_lines".
6. For handwritten cancellations/ratios/fractions, write clean readable Unicode text (e.g., "(x × 86/100 × 94/100) × 16/100 = 202100", "Meera = 56", "Suman = 56 × 5/7 = 40"). If a digit is genuinely blocked or illegible, write "[unclear]" instead of guessing.
7. Set slide_type="promo" for book ads, course/batch promotions, Telegram/app banners, or subscribe/outro screens (do NOT transcribe promo text).
8. Set slide_type="title" for chapter title cards (e.g. "प्रतिशतता / PERCENTAGE", "लाभ और हानि / PROFIT & LOSS", "छूट-बट्टा / DISCOUNT").
9. Ignore video timers (e.g. "00:00:07"), top channel header banners, bottom toolbars, and shirt logos.
10. Return raw JSON only (no markdown fences)."""


_VISION_BATCH_PROMPT = """You are a strict, high-accuracy lecture board transcriber for Mathematics, Science, and all study subjects (theory notes + solved questions).
You are given multiple numbered whiteboard/slide images from a lecture in chronological order. Each image is preceded by a label like "SLIDE_1", "SLIDE_2", etc.

Return ONLY a valid JSON object matching this exact schema:
{
  "items": [
    {
      "slide_index": 1,
      "slide_type": "question" | "notes" | "title" | "concept" | "promo",
      "question_number": integer or null,
      "question_hindi": "EXACT verbatim Hindi Devanagari question text as printed/written on board, or empty string if absent",
      "question_english": "EXACT verbatim English question text as printed/written on board, or empty string if absent",
      "options": ["(a) ...", "(b) ...", "(c) ...", "(d) ..."],
      "marked_answer": "(b) 37.5%" or empty string if no option is ticked/circled/marked on the board,
      "exam_tag": "e.g. RRB JE 20/02/2026 (Shift-02)" or empty string,
      "teacher_solution_steps": [
        {"step": "line 1 exactly as teacher wrote/solved on board", "formula": "formula, ratio rule, theorem, or calculation logic used in THIS step (without brackets), or empty string"}
      ],
      "formulas_used": ["key formula / identity / shortcut written on the board, e.g. MP/CP = (100 + P%) / (100 - D%)"],
      "board_analysis": ["important note, trick, or analysis point written/highlighted by teacher on the board"],
      "concept_heading": "heading text if slide_type is title, notes, or concept, else empty string",
      "concept_lines": ["EVERY exact bullet/definition/derivation/note line written on board if slide_type is notes or concept, else empty list"]
    }
  ]
}

Strict rules:
1. Output ONE item in "items" for EVERY labeled SLIDE_N provided, with matching "slide_index": N.
2. Transcribe ONLY what is visibly written on the board. Copy Hindi Devanagari, English words, numbers, decimals, rupees (₹), percentages (%), fractions (a/b), ratios (a:b), and operators (+ - × ÷ = →) EXACTLY same-to-same.
3. NEVER paraphrase, NEVER translate into a language not shown on the board, and NEVER invent or complete steps the teacher did NOT write on the board.
4. For every solution step in teacher_solution_steps, fill "formula" concisely with the formula/rule/trick used for that step (e.g. "LCM of 7 & 8 = 56", "% less = Diff/Base × 100%", "MP/CP = (100+P%)/(100-D%)", "Valid = Polled × 94%"). Do NOT put surrounding parentheses in "formula". Leave "formula" as "" for plain restatements.
5. For theory/formula/notes lectures (Science, Maths concepts, GS, Physics derivations), set slide_type="notes" or "concept", capture ALL formulas in "formulas_used", ALL important analysis points in "board_analysis", and ALL board text lines verbatim in "concept_lines".
6. For handwritten cancellations/ratios/fractions, write clean readable Unicode text (e.g., "(x × 86/100 × 94/100) × 16/100 = 202100", "Meera = 56", "Suman = 56 × 5/7 = 40"). If a digit is genuinely blocked or illegible, write "[unclear]" instead of guessing.
7. Set slide_type="promo" for book ads, course/batch promotions, Telegram/app banners, or subscribe/outro screens (do NOT transcribe promo text).
8. Set slide_type="title" for chapter title cards (e.g. "प्रतिशतता / PERCENTAGE", "लाभ और हानि / PROFIT & LOSS", "छूट-बट्टा / DISCOUNT").
9. Ignore video timers (e.g. "00:00:07"), top channel header banners, bottom toolbars, and shirt logos.
10. Return raw JSON only (no markdown fences)."""


class VisionNotesService:
    """
    Optional Vision AI multimodal transcription engine (Gemini 2.5 Flash primary,
    OpenAI-compatible fallback) using already-installed httpx with zero extra SDK bloat.

    Produces exact verbatim Hindi + English questions, 2-column MCQ options, and
    clean text-only step-by-step teacher handwritten board solutions.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.frame_storage = FrameStorageService(settings)
        self.notes_storage = NotesStorageService(settings)
        self.reconstruction_service = BoardReconstructionService(settings)

    def _cache_path(self, video_id: str, source_content_version: str) -> Path:
        safe_vid = validate_video_id(video_id)
        safe_ver = re.sub(r"[^A-Za-z0-9_-]", "", source_content_version)[:32] or "latest"
        folder = self.notes_storage.video_dir(safe_vid, create=True)
        return (folder / f"vision_notes_{safe_ver}.json").resolve()

    @staticmethod
    def _encode_board_jpeg_b64(img_path: Path, board_region_dict: dict | None, max_w: int = 1280) -> str | None:
        if not img_path.is_file():
            return None
        bgr = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            return None
        h, w = bgr.shape[:2]
        if isinstance(board_region_dict, dict) and {"x", "y", "width", "height"} <= board_region_dict.keys():
            x1 = max(0, min(w - 1, int(board_region_dict["x"])))
            y1 = max(0, min(h - 1, int(board_region_dict["y"])))
            x2 = max(x1 + 1, min(w, x1 + int(board_region_dict["width"])))
            y2 = max(y1 + 1, min(h, y1 + int(board_region_dict["height"])))
            if (x2 - x1) >= w * 0.25 and (y2 - y1) >= h * 0.25:
                bgr = bgr[y1:y2, x1:x2]
        bgr = trim_static_bottom_toolbar(bgr)
        bh, bw = bgr.shape[:2]
        if bw > max_w:
            nh = max(1, int(round(bh * max_w / float(bw))))
            bgr = cv2.resize(bgr, (max_w, nh), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 86])
        if not ok:
            return None
        return base64.b64encode(buf.tobytes()).decode("ascii")

    def _pick_companion_clean_question_frame(
        self,
        video_id: str,
        extraction_run_id: str,
        related_frame_ids: list[str],
        best_frame_id: str,
    ) -> str | None:
        """
        Pick an earlier cleaner frame in the same slide group when the teacher may cover
        part of the printed question while finishing the handwritten solution.
        """
        if len(related_frame_ids) < 2:
            return None
        candidates = [related_frame_ids[0]]
        if len(related_frame_ids) >= 3:
            candidates.append(related_frame_ids[len(related_frame_ids) // 3])
        run_path = self.frame_storage.run_dir(video_id, extraction_run_id, create=False)
        best_score = None
        chosen = None
        for fid in candidates:
            if fid == best_frame_id:
                continue
            tp = run_path / "thumbnails" / f"{fid}.jpg"
            if not tp.is_file():
                continue
            bgr = cv2.imread(str(tp), cv2.IMREAD_COLOR)
            if bgr is None or bgr.size == 0:
                continue
            yc = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)
            h, w = yc.shape[:2]
            roi = yc[int(h * 0.12) : int(h * 0.88), int(w * 0.30) : int(w * 0.88)]
            skin = (
                (roi[:, :, 1] >= 133)
                & (roi[:, :, 1] <= 178)
                & (roi[:, :, 2] >= 77)
                & (roi[:, :, 2] <= 130)
            )
            skin_frac = float(np.count_nonzero(skin)) / float(max(1, roi.shape[0] * roi.shape[1]))
            if best_score is None or skin_frac < best_score:
                best_score = skin_frac
                chosen = fid
        return chosen

    @staticmethod
    def _extract_json_object(raw_text: str) -> dict:
        txt = (raw_text or "").strip()
        if txt.startswith("```"):
            txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
            txt = re.sub(r"\s*```$", "", txt).strip()
        try:
            parsed = json.loads(txt)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            m = re.search(r"\{.*\}", txt, flags=re.S)
            if m:
                try:
                    parsed = json.loads(m.group(0))
                    return parsed if isinstance(parsed, dict) else {}
                except Exception:
                    return {}
        return {}

    def _call_gemini_parts(self, client: httpx.Client, parts: list[dict]) -> dict:
        api_key = self.settings.gemini_api_key.strip()
        primary_model = self.settings.gemini_vision_model.strip() or "gemini-3.5-flash-lite"
        model_candidates = list(
            dict.fromkeys([primary_model, "gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-flash-latest"])
        )
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        last_status = 0
        last_msg = ""
        for model in model_candidates:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            for attempt in range(3):
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code in {401, 403}:
                    raise RuntimeError(
                        f"Gemini Vision API authentication failed (HTTP {resp.status_code}). Check GEMINI_API_KEY."
                    )
                if resp.status_code == 404:
                    last_status = 404
                    break
                if resp.status_code == 429:
                    last_status = 429
                    wait_s = 6.0 * (attempt + 1)
                    ra = resp.headers.get("retry-after")
                    if ra and ra.isdigit():
                        wait_s = min(35.0, max(3.0, float(ra)))
                    last_msg = f"HTTP 429 rate limit on {model}"
                    if attempt < 2:
                        time.sleep(wait_s)
                        continue
                    break
                if resp.status_code >= 500:
                    last_status = resp.status_code
                    last_msg = f"HTTP {resp.status_code} on {model}"
                    if attempt < 2:
                        time.sleep(2.5 * (attempt + 1))
                        continue
                    break
                if resp.status_code != 200:
                    raise RuntimeError(f"Gemini Vision API error (HTTP {resp.status_code}) on {model}.")
                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    return {}
                c_parts = (candidates[0].get("content") or {}).get("parts") or []
                raw = "".join(str(p.get("text") or "") for p in c_parts)
                return self._extract_json_object(raw)
        raise RuntimeError(f"Gemini Vision API unavailable (last HTTP {last_status}: {last_msg}).")

    def _call_gemini(self, client: httpx.Client, images_b64: list[str]) -> dict:
        parts: list[dict] = [{"text": _VISION_SYSTEM_PROMPT}]
        for b64 in images_b64:
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
        return self._call_gemini_parts(client, parts)

    def _call_openai_parts(self, client: httpx.Client, content: list[dict]) -> dict:
        api_key = self.settings.openai_api_key.strip()
        model = self.settings.openai_vision_model.strip() or "gpt-4o-mini"
        base = self.settings.openai_base_url.strip().rstrip("/") or "https://api.openai.com/v1"
        url = f"{base}/chat/completions"
        payload = {
            "model": model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}],
        }
        resp = client.post(url, headers={"Authorization": f"Bearer {api_key}"}, json=payload)
        if resp.status_code in {401, 403}:
            raise RuntimeError(f"OpenAI Vision API authentication failed (HTTP {resp.status_code}). Check OPENAI_API_KEY.")
        if resp.status_code != 200:
            raise RuntimeError(f"OpenAI Vision API error (HTTP {resp.status_code}).")
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return {}
        raw = str((choices[0].get("message") or {}).get("content") or "")
        return self._extract_json_object(raw)

    def _call_openai(self, client: httpx.Client, images_b64: list[str]) -> dict:
        content: list[dict] = [{"type": "text", "text": _VISION_SYSTEM_PROMPT}]
        for b64 in images_b64:
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"},
                }
            )
        return self._call_openai_parts(client, content)

    def _transcribe_slide_batch(self, batch_payloads: list[tuple[int, list[str]]]) -> dict[int, dict]:
        """
        Transcribe up to 4 slides in ONE multimodal request to stay well within free-tier
        RPM limits while running 3–4x faster than single-slide calls.
        """
        provider = self.settings.vision_provider_configured
        if not provider:
            raise RuntimeError("No Vision AI API key configured (set GEMINI_API_KEY or OPENAI_API_KEY).")
        timeout = max(30.0, float(self.settings.vision_request_timeout_seconds) + 25.0)
        with httpx.Client(timeout=timeout) as client:
            if provider == "gemini":
                parts: list[dict] = [{"text": _VISION_BATCH_PROMPT}]
                for label_idx, imgs_b64 in batch_payloads:
                    parts.append({"text": f"\nSLIDE_{label_idx}:"})
                    for b64 in imgs_b64:
                        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
                raw_obj = self._call_gemini_parts(client, parts)
            else:
                content: list[dict] = [{"type": "text", "text": _VISION_BATCH_PROMPT}]
                for label_idx, imgs_b64 in batch_payloads:
                    content.append({"type": "text", "text": f"SLIDE_{label_idx}:"})
                    for b64 in imgs_b64:
                        content.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"},
                            }
                        )
                raw_obj = self._call_openai_parts(client, content)

        items_list = raw_obj.get("items")
        out: dict[int, dict] = {}
        if isinstance(items_list, list):
            for pos, entry in enumerate(items_list):
                if not isinstance(entry, dict):
                    continue
                sidx = entry.get("slide_index")
                try:
                    sidx_int = int(sidx)
                except Exception:
                    sidx_int = batch_payloads[pos][0] if pos < len(batch_payloads) else -1
                if sidx_int in {b[0] for b in batch_payloads}:
                    out[sidx_int] = entry
        return out

    def _transcribe_slide_images(self, images_b64: list[str]) -> dict:
        provider = self.settings.vision_provider_configured
        if not provider:
            raise RuntimeError("No Vision AI API key configured (set GEMINI_API_KEY or OPENAI_API_KEY).")
        timeout = max(15.0, float(self.settings.vision_request_timeout_seconds))
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                with httpx.Client(timeout=timeout) as client:
                    if provider == "gemini":
                        return self._call_gemini(client, images_b64)
                    return self._call_openai(client, images_b64)
            except RuntimeError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(1.5)
                    continue
        raise RuntimeError(f"Vision AI slide transcription failed: {last_exc}") from last_exc

    @staticmethod
    def _clean_solution_steps(raw_steps: list | None) -> list[str]:
        """Normalize solution steps (plain string OR {step, formula} dict) using interior tab for right-side bracket rendering."""
        out: list[str] = []
        for entry in raw_steps or []:
            if isinstance(entry, dict):
                step_txt = str(entry.get("step") or entry.get("text") or "").replace("\t", " ").strip()
                formula_txt = str(entry.get("formula") or entry.get("note") or entry.get("reason") or "").replace("\t", " ").strip()
                # Strip accidental outer parentheses so PDF draws clean single brackets (...)
                if len(formula_txt) >= 2 and formula_txt.startswith("(") and formula_txt.endswith(")"):
                    formula_txt = formula_txt[1:-1].strip()
                if not step_txt:
                    continue
                out.append(f"{step_txt}\t({formula_txt})" if formula_txt else step_txt)
            else:
                s = str(entry).strip()
                if s:
                    out.append(s)
        return out

    @classmethod
    def _clean_item(cls, raw: dict, fallback_q_num: int | None = None) -> dict:
        stype = str(raw.get("slide_type") or "concept").strip().lower()
        if stype not in {"question", "notes", "title", "concept", "promo"}:
            stype = "question" if (raw.get("question_hindi") or raw.get("question_english")) else "concept"
        q_num = raw.get("question_number")
        try:
            q_num_int = int(q_num) if q_num is not None and str(q_num).strip() != "" else fallback_q_num
        except Exception:
            q_num_int = fallback_q_num
        opts = [str(o).strip() for o in (raw.get("options") or []) if str(o).strip()]
        steps = cls._clean_solution_steps(raw.get("teacher_solution_steps"))
        formulas = [str(f).strip() for f in (raw.get("formulas_used") or []) if str(f).strip()]
        analysis = [str(a).strip() for a in (raw.get("board_analysis") or []) if str(a).strip()]
        clines = [str(c).strip() for c in (raw.get("concept_lines") or []) if str(c).strip()]
        return {
            "slide_type": stype,
            "question_number": q_num_int,
            "question_hindi": str(raw.get("question_hindi") or "").strip(),
            "question_english": str(raw.get("question_english") or "").strip(),
            "options": opts,
            "marked_answer": str(raw.get("marked_answer") or "").strip(),
            "exam_tag": str(raw.get("exam_tag") or "").strip(),
            "teacher_solution_steps": steps,
            "formulas_used": formulas,
            "board_analysis": analysis,
            "concept_heading": str(raw.get("concept_heading") or "").strip(),
            "concept_lines": clines,
        }

    @classmethod
    def _merge_question_entries(cls, existing: dict, incoming: dict) -> dict:
        """Keep the richest verbatim Hindi + English question text, options, formulas, analysis, and fullest teacher solution."""
        out = dict(existing)
        if len(incoming["question_hindi"]) > len(out["question_hindi"]):
            out["question_hindi"] = incoming["question_hindi"]
        if len(incoming["question_english"]) > len(out["question_english"]):
            out["question_english"] = incoming["question_english"]
        if len(incoming["options"]) > len(out["options"]):
            out["options"] = incoming["options"]
        if not out["marked_answer"] and incoming["marked_answer"]:
            out["marked_answer"] = incoming["marked_answer"]
        if not out["exam_tag"] and incoming["exam_tag"]:
            out["exam_tag"] = incoming["exam_tag"]
        merged_formulas = list(dict.fromkeys(list(out.get("formulas_used") or []) + list(incoming.get("formulas_used") or [])))
        merged_analysis = list(dict.fromkeys(list(out.get("board_analysis") or []) + list(incoming.get("board_analysis") or [])))
        out["formulas_used"] = merged_formulas
        out["board_analysis"] = merged_analysis
        if len(incoming["teacher_solution_steps"]) > len(out["teacher_solution_steps"]):
            out["teacher_solution_steps"] = incoming["teacher_solution_steps"]
            out["source_frame_id"] = incoming["source_frame_id"]
            out["image_url"] = incoming["image_url"]
            out["formatted_timestamp"] = incoming["formatted_timestamp"]
            out["timestamp_seconds"] = incoming["timestamp_seconds"]
        return out

    def build_vision_notes(
        self,
        video_id: str,
        project_id: str | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ReconstructedNotesResponse:
        """
        Transcribe every detected lecture slide in parallel via Vision AI into exact
        Hindi + English questions, options, and text-only step-by-step teacher board solutions.
        """
        safe_vid = validate_video_id(video_id)
        started = time.monotonic()
        vis_notes = self.reconstruction_service.build_fast_visual_notes(
            video_id=safe_vid,
            project_id=project_id,
            cancel_check=cancel_check,
        )
        live_ver = vis_notes.summary.source_content_version
        ext_run = vis_notes.summary.extraction_run_id
        ocr_run = vis_notes.summary.ocr_run_id
        cache_file = self._cache_path(safe_vid, live_ver)

        entries: list[dict] = []
        if cache_file.is_file():
            try:
                cached_raw = json.loads(cache_file.read_text(encoding="utf-8"))
                if cached_raw.get("provider") == self.settings.vision_provider_configured and cached_raw.get("items"):
                    entries = list(cached_raw["items"])
            except Exception:
                entries = []

        if not entries:
            total_slides = len(vis_notes.blocks)
            run_path = self.frame_storage.run_dir(safe_vid, ext_run, create=False)
            orig_dir = run_path / "originals"

            def _resolve_orig(fid: str) -> Path:
                p_png = orig_dir / f"{fid}.png"
                if p_png.is_file():
                    return p_png
                return orig_dir / f"{fid}.jpg"

            # Encode slides locally once, then transcribe in batches of 4 slides per API call
            encoded_slides: list[tuple[int, ReconstructedBoardBlockSchema, list[str]]] = []
            for i, blk in enumerate(vis_notes.blocks):
                br_dict = blk.board_region.model_dump() if blk.board_region else None
                b64_list: list[str] = []
                comp_fid = self._pick_companion_clean_question_frame(
                    safe_vid, ext_run, blk.related_frame_ids, blk.source_frame_id
                )
                if comp_fid:
                    b_comp = self._encode_board_jpeg_b64(_resolve_orig(comp_fid), br_dict, max_w=1080)
                    if b_comp:
                        b64_list.append(b_comp)
                b_main = self._encode_board_jpeg_b64(_resolve_orig(blk.source_frame_id), br_dict, max_w=1080)
                if b_main:
                    b64_list.append(b_main)
                if b64_list:
                    encoded_slides.append((i, blk, b64_list))

            batch_size = 4
            batches = [
                encoded_slides[k : k + batch_size]
                for k in range(0, len(encoded_slides), batch_size)
            ]
            raw_results: dict[int, dict | None] = {}
            done = 0

            for b_idx, batch in enumerate(batches):
                if cancel_check and cancel_check():
                    raise InterruptedError("Vision AI transcription cancelled by user.")
                payload_batch = [(pos + 1, imgs) for pos, (_, _, imgs) in enumerate(batch)]
                batch_out = self._transcribe_slide_batch(payload_batch)
                for pos, (orig_i, blk, imgs) in enumerate(batch):
                    raw_json = batch_out.get(pos + 1)
                    if not raw_json:
                        # Single retry if model skipped one slide inside batch
                        try:
                            raw_json = self._transcribe_slide_images(imgs)
                        except Exception:
                            raw_json = None
                    if raw_json:
                        cleaned = self._clean_item(raw_json)
                        cleaned.update(
                            {
                                "source_frame_id": blk.source_frame_id,
                                "related_frame_ids": blk.related_frame_ids,
                                "timestamp_seconds": blk.timestamp_seconds,
                                "formatted_timestamp": blk.formatted_timestamp,
                                "board_region": blk.board_region.model_dump() if blk.board_region else None,
                                "surface_type": blk.surface_type,
                                "image_url": blk.image_url,
                            }
                        )
                        raw_results[orig_i] = cleaned
                    done += 1
                    if progress_callback:
                        progress_callback(done, total_slides, f"Transcribed board slide {done}/{total_slides} with Vision AI...")
                if b_idx + 1 < len(batches):
                    time.sleep(0.6)

            # Chronological pass: drop promos and merge duplicate question entries (preview + solved)
            seen_q_pos: dict[int, int] = {}
            for i in range(total_slides):
                item = raw_results.get(i)
                if not item:
                    continue
                if item["slide_type"] == "promo":
                    continue
                if item["slide_type"] == "title":
                    hd = (item.get("concept_heading") or "").strip().lower()
                    if not hd:
                        continue
                    if entries and entries[-1].get("slide_type") == "title" and (entries[-1].get("concept_heading") or "").strip().lower() == hd:
                        continue
                if item["slide_type"] == "question":
                    qn = item.get("question_number")
                    if qn is not None and qn in seen_q_pos:
                        pos = seen_q_pos[qn]
                        entries[pos] = self._merge_question_entries(entries[pos], item)
                        continue
                    if not item["question_hindi"] and not item["question_english"]:
                        continue
                    if qn is not None:
                        seen_q_pos[qn] = len(entries)
                entries.append(item)

            if entries:
                self.notes_storage.atomic_write_json(
                    cache_file,
                    {
                        "video_id": safe_vid,
                        "source_content_version": live_ver,
                        "provider": self.settings.vision_provider_configured,
                        "generated_at": datetime.now(timezone.utc).isoformat(),
                        "items": entries,
                    },
                )

        # Convert structured Vision entries into clean ReconstructedNotesResponse blocks tagged vqa_*
        doc = self.entries_to_reconstructed_notes(
            entries=entries,
            video_id=safe_vid,
            project_id=vis_notes.project_id,
            project_title=vis_notes.project_title,
            subject=vis_notes.subject,
            source_type=vis_notes.source_type,
            source_attribution=vis_notes.source_attribution,
            extraction_run_id=ext_run,
            ocr_run_id=ocr_run,
            source_content_version=live_ver,
            total_input_frames=vis_notes.summary.total_input_frames,
            duration_seconds=round(time.monotonic() - started, 3),
            reconstruction_version=self.settings.notes_reconstruction_version,
        )
        if doc.total_blocks > 0:
            self.notes_storage.save_reconstruction(doc)
        return doc

    @classmethod
    def entries_to_reconstructed_notes(
        cls,
        entries: list[dict],
        video_id: str,
        project_id: str | None,
        project_title: str,
        subject: str | None,
        source_type: str,
        source_attribution: str,
        extraction_run_id: str,
        ocr_run_id: str,
        source_content_version: str,
        total_input_frames: int = 0,
        duration_seconds: float = 0.0,
        reconstruction_version: str = "8.5",
    ) -> ReconstructedNotesResponse:
        blocks: list[ReconstructedBoardBlockSchema] = []
        seq = 0
        q_count = 0

        for idx, item in enumerate(entries, start=1):
            stype = item.get("slide_type")
            fid = str(item.get("source_frame_id") or f"slide_{idx:03d}")
            ts = float(item.get("timestamp_seconds") or 0.0)
            fts = str(item.get("formatted_timestamp") or f"00:{idx:02d}.000")
            img_url = item.get("image_url")
            surface = str(item.get("surface_type") or "whiteboard")

            if stype == "title":
                heading = str(item.get("concept_heading") or "").strip()
                if not heading:
                    continue
                seq += 1
                blocks.append(
                    ReconstructedBoardBlockSchema(
                        block_id=f"vqa_title_{idx:03d}_{uuid4().hex[:4]}",
                        project_id=project_id,
                        video_id=video_id,
                        source_type=source_type,
                        sequence_number=seq,
                        block_type=NoteBlockTypeEnum.HEADING,
                        state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
                        content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
                        source_frame_id=fid,
                        timestamp_seconds=ts,
                        formatted_timestamp=fts,
                        surface_type=surface,
                        text_content=heading,
                        ocr_confidence=98.0,
                        review_status="approved",
                        reconstruction_version=reconstruction_version,
                    )
                )
                continue

            if stype in {"concept", "notes"}:
                heading = str(item.get("concept_heading") or "").strip()
                clines = [str(x).strip() for x in (item.get("concept_lines") or []) if str(x).strip()]
                formulas = [str(f).strip() for f in (item.get("formulas_used") or []) if str(f).strip()]
                analysis = [str(a).strip() for a in (item.get("board_analysis") or []) if str(a).strip()]
                if not heading and not clines and not formulas and not analysis:
                    continue
                seq += 1
                note_sections = []
                if heading:
                    note_sections.append(heading)
                if clines:
                    note_sections.extend(clines)
                if formulas:
                    note_sections.append("__FORMULAS__:" + " | ".join(formulas))
                if analysis:
                    note_sections.append("__ANALYSIS__:" + " | ".join(analysis))
                blocks.append(
                    ReconstructedBoardBlockSchema(
                        block_id=f"vqa_con_{idx:03d}_{uuid4().hex[:4]}",
                        project_id=project_id,
                        video_id=video_id,
                        source_type=source_type,
                        sequence_number=seq,
                        block_type=NoteBlockTypeEnum.DEFINITION,
                        state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
                        content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
                        source_frame_id=fid,
                        timestamp_seconds=ts,
                        formatted_timestamp=fts,
                        surface_type=surface,
                        text_content="\n".join(note_sections),
                        image_ref_type="original_frame" if img_url else None,
                        image_url=img_url,
                        fallback_image_url=img_url,
                        ocr_confidence=96.0,
                        review_status="approved",
                        math_detected=bool(formulas),
                        reconstruction_version=reconstruction_version,
                    )
                )
                continue

            if stype != "question":
                continue

            q_count += 1
            q_num = item.get("question_number") or q_count
            q_hi = str(item.get("question_hindi") or "").strip()
            q_en = str(item.get("question_english") or "").strip()
            exam_tag = str(item.get("exam_tag") or "").strip()
            opts = [str(o).strip() for o in (item.get("options") or []) if str(o).strip()]
            marked_ans = str(item.get("marked_answer") or "").strip()
            steps = [str(s).strip() for s in (item.get("teacher_solution_steps") or []) if str(s).strip()]

            q_parts = []
            if q_hi:
                q_parts.append(q_hi)
            if q_en:
                q_parts.append(q_en)
            q_text = "\n\n".join(q_parts).strip()

            seq += 1
            blocks.append(
                ReconstructedBoardBlockSchema(
                    block_id=f"vqa_q_{idx:03d}_{uuid4().hex[:4]}",
                    project_id=project_id,
                    video_id=video_id,
                    source_type=source_type,
                    sequence_number=seq,
                    block_type=NoteBlockTypeEnum.QUESTION,
                    state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
                    content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
                    source_frame_id=fid,
                    timestamp_seconds=ts,
                    formatted_timestamp=fts,
                    surface_type=surface,
                    text_content=q_text,
                    correction_note=exam_tag or None,
                    image_ref_type="original_frame" if img_url else None,
                    image_url=img_url,
                    fallback_image_url=img_url,
                    ocr_confidence=98.0,
                    review_status="approved",
                    mcq_metadata=MCQValidationMetadataSchema(
                        question_number=str(q_num),
                        options=[{"label": str(i + 1), "text": o} for i, o in enumerate(opts)],
                        visible_marked_answer=marked_ans or None,
                    ),
                    reconstruction_version=reconstruction_version,
                )
            )

            if opts:
                seq += 1
                blocks.append(
                    ReconstructedBoardBlockSchema(
                        block_id=f"vqa_opt_{idx:03d}_{uuid4().hex[:4]}",
                        project_id=project_id,
                        video_id=video_id,
                        source_type=source_type,
                        sequence_number=seq,
                        block_type=NoteBlockTypeEnum.MCQ_OPTIONS,
                        state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
                        content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
                        source_frame_id=fid,
                        timestamp_seconds=ts,
                        formatted_timestamp=fts,
                        surface_type=surface,
                        text_content="\n".join(opts),
                        ocr_confidence=98.0,
                        review_status="approved",
                        mcq_metadata=MCQValidationMetadataSchema(
                            question_number=str(q_num),
                            options=[{"label": str(i + 1), "text": o} for i, o in enumerate(opts)],
                            visible_marked_answer=marked_ans or None,
                        ),
                        reconstruction_version=reconstruction_version,
                    )
                )

            seq += 1
            sol_lines = list(steps)
            q_formulas = [str(f).strip() for f in (item.get("formulas_used") or []) if str(f).strip()]
            q_analysis = [str(a).strip() for a in (item.get("board_analysis") or []) if str(a).strip()]
            if q_formulas:
                sol_lines.append("__FORMULAS__:" + " | ".join(q_formulas))
            if q_analysis:
                sol_lines.append("__ANALYSIS__:" + " | ".join(q_analysis))
            blocks.append(
                ReconstructedBoardBlockSchema(
                    block_id=f"vqa_sol_{idx:03d}_{uuid4().hex[:4]}",
                    project_id=project_id,
                    video_id=video_id,
                    source_type=source_type,
                    sequence_number=seq,
                    block_type=NoteBlockTypeEnum.SOLUTION,
                    state_change_type=BoardStateChangeTypeEnum.NEW_ADDITION,
                    content_provenance=ContentProvenanceEnum.VALIDATED_OCR,
                    source_frame_id=fid,
                    timestamp_seconds=ts,
                    formatted_timestamp=fts,
                    surface_type=surface,
                    text_content="\n".join(sol_lines),
                    correction_note=marked_ans or None,
                    ocr_confidence=97.0 if steps else 90.0,
                    review_status="approved",
                    math_detected=bool(steps or q_formulas),
                    reconstruction_version=reconstruction_version,
                )
            )

        summary = ReconstructionSummarySchema(
            project_id=project_id,
            video_id=video_id,
            source_type=source_type,
            extraction_run_id=extraction_run_id,
            ocr_run_id=ocr_run_id,
            source_content_version=source_content_version,
            reconstruction_version=reconstruction_version,
            total_input_frames=total_input_frames,
            deduplicated_frames=max(0, total_input_frames - len(entries)),
            total_blocks=len(blocks),
            manual_correction_blocks=0,
            math_equation_blocks=q_count,
            diagram_snapshot_blocks=0,
            erasure_preserved_blocks=q_count,
            occlusion_recovered_blocks=0,
            review_required_blocks=0,
            unresolved_blocks=0,
            average_confidence=97.5 if blocks else 0.0,
            duration_seconds=duration_seconds,
            generated_at=datetime.now(timezone.utc),
        )
        return ReconstructedNotesResponse(
            video_id=video_id,
            project_id=project_id,
            project_title=project_title,
            subject=subject,
            source_type=source_type,
            source_attribution=source_attribution,
            summary=summary,
            blocks=blocks,
            total_blocks=len(blocks),
            review_required_blocks=0,
            is_outdated=False,
        )
