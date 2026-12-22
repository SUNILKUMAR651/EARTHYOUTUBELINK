import json
import re
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import cv2
import numpy as np
from fastapi import HTTPException, status
from PIL import Image

from app.config import Settings
from app.schemas.frame_schema import CandidateEventTypeEnum, ExtractedFrameMetadata
from app.schemas.notes_schema import (
    BoardStateChangeTypeEnum,
    ContentProvenanceEnum,
    FrameCoverageEntrySchema,
    NoteBlockTypeEnum,
    ReconstructedBoardBlockSchema,
    ReconstructedNotesResponse,
    ReconstructionSummarySchema,
)
from app.schemas.ocr_schema import (
    BoardRegionSchema,
    FrameOCRResult,
    FrameOCRStatusEnum,
)
from app.services.board_composite_service import BoardCompositeService, fuse_printed_lines_with_ocr
from app.services.frame_storage_service import FrameStorageService
from app.services.notes_storage_service import NotesStorageService
from app.services.ocr_storage_service import OCRStorageService
from collections import Counter

from app.utils.devanagari_utils import (
    contains_devanagari,
    detect_uncertain_hindi_tokens,
    heal_broken_hindi_spaces_from_reference,
    normalize_devanagari_text,
)
from app.utils.file_utils import resolve_safe_upload_path, validate_video_id

_NUM_OP_RE = re.compile(r"\d+(?:\.\d+)?|[+\-*/=<>^√∑∫∆×÷≠≤≥±%]")
_QUESTION_START_RE = re.compile(
    r"^(?:Q(?:uestion)?\.?\s*(\d+)|(\d+)\s*[.)]\s+\S|प्र(?:श्न)?\.?\s*(\d+))",
    re.IGNORECASE,
)
_MCQ_LINE_RE = re.compile(r"^\(?([a-eA-E])\)\s*(.+)$|^([a-eA-E])[.)]\s+(.+)$")
_ANY_OPTION_LIKE_RE = re.compile(r"^[\(\{\[]?([A-Za-z0-9\u0966-\u096F]{1,2})[\)\}\].]\s+\S")
_MATH_OPERATOR_RE = re.compile(
    r"(?:=|\^|√|∑|∫|∆|π|θ|×|÷|≠|≤|≥|±|\d+\s*[+\-*/×÷=]\s*\d+|\d+\s*/\s*\d+|[xyzabc]\s*[+\-*/=^]\s*[\dxyzabc])",
    re.IGNORECASE,
)
_REAL_MATH_SYMBOL_RE = re.compile(r"(?:\^|√|∑|∫|∆|≠|≤|≥|±|×|÷)")
_MATH_TOKEN_WORDS = {
    "sin", "cos", "tan", "cot", "sec", "csc", "log", "ln", "lim", "exp",
    "max", "min", "mod", "gcd", "lcm", "hcf", "sum", "avg",
}


def _is_genuine_math_expression(line: str) -> bool:
    """
    Distinguish genuine mathematical equations/expressions/fractions from ordinary
    prose or technical topic lists that happen to contain '=', '-', '/', or a stray digit.
    """
    s = (line or "").strip()
    if not s or _MCQ_LINE_RE.match(s) or _QUESTION_START_RE.match(s):
        return False

    norm = s.replace("−", "-").replace("—", "-")
    # Strip tight compound hyphenations like "K-means" or "Pre-processing" before algebraic symbol check
    norm_sym = re.sub(r"\b[A-Za-z]{1,3}-[A-Za-z]{2,}\b", "", norm)
    # Check pure arithmetic / numeric fractions / algebraic binary expressions
    has_numeric_frac = bool(re.search(r"\b\d{1,4}\s*/\s*\d{1,4}\b", norm))
    has_numeric_op = bool(re.search(r"\b\d+(?:\.\d+)?\s*[+\-*=×÷^]\s*[\d(]", norm))
    has_sym_eq = bool(
        re.search(r"(?:^|[\s(\d])[A-Za-z]\s*[+\-*=^]\s*[\dA-Za-z(]", norm_sym)
        or re.search(r"\)\s*=", norm)
    )
    has_math_sym = bool(_REAL_MATH_SYMBOL_RE.search(norm))

    alpha_words = [
        w
        for w in re.findall(r"[A-Za-z\u0900-\u097F]{2,}", norm)
        if w.lower() not in _MATH_TOKEN_WORDS
    ]
    if _PROSE_WORDS_RE.search(norm) and len(alpha_words) >= 4:
        return False

    # Comma immediately before '=' (e.g. "Precision, Recall, = GenAI") or >=3 non-math topic words without digits/math ops is prose
    if "=" in norm and not (has_numeric_op or has_numeric_frac or has_math_sym):
        if re.search(r",\s*=", norm):
            return False
        if len(alpha_words) >= 3 and not re.search(r"\d", norm):
            return False

    if has_numeric_frac or has_numeric_op:
        # Even with numeric fraction/op, long multi-word non-math sentences aren't pure equations
        return len(alpha_words) <= 4 or (len(norm) <= 45 and bool(re.search(r"=", norm)))
    if has_math_sym:
        return len(alpha_words) <= 4
    if has_sym_eq:
        return len(alpha_words) <= 2
    return False
_PROSE_WORDS_RE = re.compile(
    r"\b(?:find|the|number|of|if|is|are|was|were|what|which|when|how|work|days|hours|tank|filled|water|capacity|then|complete|remaining|together|hcf|lcm)\b",
    re.IGNORECASE,
)
_RECOVERY_PREFIX_RE = re.compile(r"^\[Recovered from clear frame #\d+\]:\s*", re.IGNORECASE)
_DEVANAGARI_DIGIT_RE = re.compile(r"[\u0966-\u096F]+")
_MIXED_INTRA_WORD_SCRIPT_RE = re.compile(r"[\u0900-\u097F][A-Za-z]|[A-Za-z][\u0900-\u097F]")
_ALLOWED_SHORT_TOKENS = {
    "=", "+", "-", "×", "÷", "/", "*", "%", "^", "x", "y", "a", "b", "c", "d", "n",
    "of", "is", "in", "to", "a", "an", "or", "by", "on", "at", "if", "so", "be",
    "का", "के", "की", "से", "में", "है", "हैं", "हो", "तो", "या", "और", "पर", "को",
}
_VALID_ENGLISH_UNITS = {"day", "days", "hr", "hrs", "hour", "hours", "min", "sec", "litre", "litres", "liter", "liters", "cm", "km", "kg", "m", "s"}


def _extract_math_signature(text: str) -> list[str]:
    """Extract ordered numeric literals and math operators so distinct equations never collide."""
    return _NUM_OP_RE.findall(text.replace("−", "-").replace("—", "-"))


def _normalize_text_for_compare(text: str) -> str:
    cleaned = text.strip().lower()
    cleaned = cleaned.replace("−", "-").replace("।", ".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def _extract_question_number(text: str) -> str | None:
    for ln in text.splitlines():
        m = _QUESTION_START_RE.match(ln.strip())
        if m:
            return m.group(1) or m.group(2) or m.group(3)
    return None


def _is_mcq_option_same_slot(line_a: str, line_b: str) -> bool:
    ma = _MCQ_LINE_RE.match(line_a.strip())
    mb = _MCQ_LINE_RE.match(line_b.strip())
    if not ma or not mb:
        return False
    opt_a = (ma.group(1) or ma.group(3) or "").lower()
    opt_b = (mb.group(1) or mb.group(3) or "").lower()
    if opt_a != opt_b:
        return False
    body_a = (ma.group(2) or ma.group(4) or "").strip()
    body_b = (mb.group(2) or mb.group(4) or "").strip()
    nums_a = re.findall(r"\d+(?:\.\d+)?", body_a)
    nums_b = re.findall(r"\d+(?:\.\d+)?", body_b)
    if nums_a and nums_b:
        if nums_a[0] == nums_b[0] and (
            SequenceMatcher(None, _normalize_text_for_compare(body_a), _normalize_text_for_compare(body_b)).ratio() >= 0.50
            or body_a.split()[0].lower() == body_b.split()[0].lower()
        ):
            return True
        return False
    return SequenceMatcher(None, _normalize_text_for_compare(body_a), _normalize_text_for_compare(body_b)).ratio() >= 0.78


def lines_semantically_equal(line_a: str, line_b: str, min_ratio: float = 0.88) -> bool:
    """
    Conservative line comparison: NEVER collapses lines with different mathematical numbers,
    fractions, exponents, MCQ values, or operators (e.g. '2x + 3 = 7' vs '2x + 3 = 9').
    """
    na = _normalize_text_for_compare(line_a)
    nb = _normalize_text_for_compare(line_b)
    if not na or not nb:
        return na == nb
    if na == nb:
        return True

    if _is_mcq_option_same_slot(line_a, line_b):
        return True

    # Upper bound on SequenceMatcher ratio is 2*min_len/(len_a+len_b); skip O(N*M) comparison if impossible
    max_len = max(len(na), len(nb))
    if min(len(na), len(nb)) < (max_len * (min_ratio / (2.0 - min_ratio))):
        return False

    sig_a = _extract_math_signature(na)
    sig_b = _extract_math_signature(nb)
    if sig_a != sig_b:
        return False

    ratio = SequenceMatcher(None, na, nb).ratio()
    return ratio >= min_ratio


def _is_covered_by_existing_lines(candidate: str, existing_lines: list[str]) -> bool:
    """
    Detect whether candidate is already captured OR is merely a partial/noisy truncation
    of an existing board line (e.g. '(d) 45' followed by '= (d) 45 = ro' or partial sentence).
    Never suppresses a distinct equation like '2x + 3 = 9' when '2x + 3 = 7' exists.
    """
    nc = _normalize_text_for_compare(candidate)
    if not nc:
        return True

    if any(lines_semantically_equal(candidate, el) for el in existing_lines):
        return True

    is_pure_math_eq = bool(_is_genuine_math_expression(nc) and len(nc) <= 50 and not _PROSE_WORDS_RE.search(nc))
    c_words = [w for w in re.split(r"\W+", nc) if len(w) >= 2] if len(nc) >= 14 else []
    c_word_count = len(c_words)
    for el in existing_lines:
        ne = _normalize_text_for_compare(el)
        if not ne:
            continue
        if len(nc) >= 12 and len(ne) > len(nc) and nc[: min(24, len(nc) - 3)] in ne:
            return True
        if len(nc) >= 14 and len(ne) >= 14:
            if c_word_count >= 3 and not is_pure_math_eq:
                e_words = {w for w in re.split(r"\W+", ne) if len(w) >= 2}
                overlap = sum(1 for w in c_words if w in e_words) / c_word_count
                if overlap >= 0.52:
                    return True
                # Fuzzy substring/sequence similarity (skip impossible lengths in O(1))
                if min(len(nc), len(ne)) >= int(max(len(nc), len(ne)) * 0.44):
                    if SequenceMatcher(None, nc, ne).ratio() >= 0.62:
                        return True
        mcq_m = re.search(r"\([a-e]\)\s*(\d+)", ne)
        if mcq_m and mcq_m.group(0) in nc and len(nc) <= len(ne) + 14:
            return True
    return False


def _is_corrupted_mcq_option(s: str) -> bool:
    """Detect corrupted MCQ option lines (e.g. '(०) 50 days/faa', '(a) 36 litres/eitex', '(d) = \"Lem')."""
    if _ANY_OPTION_LIKE_RE.match(s) and not _MCQ_LINE_RE.match(s) and not _QUESTION_START_RE.match(s):
        return True
    m = _MCQ_LINE_RE.match(s)
    if not m:
        return False
    body = (m.group(2) or m.group(4) or "").strip()
    if not body:
        return True
    if _DEVANAGARI_DIGIT_RE.search(body) or _MIXED_INTRA_WORD_SCRIPT_RE.search(body):
        return True
    if re.search(r'["“”\'‘’«»~`|\\\[\]{}°=]', body):
        return True
    # Validate bilingual slash unit anywhere on line like "50 days/दिन" or "36 litres/लीटर"
    if _MCQ_LINE_RE.match(s) and re.search(r"[/,]\s*$", body):
        return True
    slash_u = re.search(r"\b([A-Za-z]+)/([^\s]+)", s)
    if slash_u:
        left_u = slash_u.group(1).lower()
        right_u = slash_u.group(2)
        if left_u in _VALID_ENGLISH_UNITS:
            is_dev = bool(re.fullmatch(r"[\u0900-\u097F]{2,}", right_u))
            is_eng = right_u.lower() in _VALID_ENGLISH_UNITS
            if not is_dev and not is_eng:
                return True
    elif re.search(r"\b(days|day|litres|liter|liters|hours|hrs)\b", body, re.IGNORECASE) and body.endswith("/"):
        return True
    # Reject options with no digits when body looks like 1-2 char stub or non-word noise (e.g. '(a) a', '"Lem', 'RE Her')
    if not re.search(r"\d", body) and len(body) <= 2:
        return True
    if not re.search(r"\d", body) and len(body) <= 12 and not re.fullmatch(r"[A-Za-z\u0900-\u097F\s]+", body):
        return True
    return False


def _is_unreliable_garbled_ocr_line(line: str, res: FrameOCRResult) -> bool:
    """
    Strictly reject non-manual OCR lines that are corrupted by handwriting, occlusion,
    or mixed-script artifacts so student PDFs never contain meaningless gibberish.
    """
    if res.has_manual_correction:
        return False
    s = line.strip()
    if not s:
        return True
    if res.processing_status == FrameOCRStatusEnum.FAILED:
        return False

    # 1. Mixed script inside a single word (e.g. 'किHलने', 'दिSन')
    if _MIXED_INTRA_WORD_SCRIPT_RE.search(s):
        return True

    # 2. Corrupted Devanagari digits inside math/English/mixed lines (e.g. '12४0/3०', '७५७४७', '३/4')
    if _DEVANAGARI_DIGIT_RE.search(s):
        if re.search(r"[A-Za-z0-9=+\-*/%]", s) or len(_DEVANAGARI_DIGIT_RE.findall(s)) >= 1:
            return True

    # 3. Corrupted MCQ option line or corrupted bilingual slash unit anywhere on line
    if _is_corrupted_mcq_option(s):
        return True
    slash_any = re.search(r"\b([A-Za-z]+)/([^\s]+)", s)
    if slash_any and slash_any.group(1).lower() in _VALID_ENGLISH_UNITS:
        ru = slash_any.group(2)
        if not re.fullmatch(r"[\u0900-\u097F]{2,}", ru) and ru.lower() not in _VALID_ENGLISH_UNITS:
            return True

    # 4. Broken sentence / truncated prefix / arrow / symbol artifacts
    if re.match(r"^(?:==>|<=|>=|-[a-z]{2,}|[=\*>\|]{1,2}\s+\S)", s):
        return True
    if re.match(r"^[a-z]{1,3}\s+(?:[=\d]|of\b|men\b|working\b)", s) and not re.match(r"^[a-z]\s*=\s*[\d\-]", s):
        return True
    if ".." in s or " * " in s or re.search(r"[\u0900-\u097F]{2,}\s+[a-z]\s*$", s):
        return True
    if re.fullmatch(r"\d[\d\s]{1,10}[\u0900-\u097F:।]{1,5}", s):
        return True
    if re.fullmatch(r"\d+(?:\s+\d+){0,4}", s) or s.endswith(("=", "+", "-", "×", "÷")):
        return True
    # Incomplete truncated question line (e.g. "2. 5 और")
    if _QUESTION_START_RE.match(s) and len(s) < 18 and not re.search(r"[?।:]\s*$", s):
        return True

    # 5. Stray OCR quotes/special characters in non-manual text
    weird_chars = len(re.findall(r'[«»~`|\\\[\]{}°‘’"\'“”]', s))
    if weird_chars >= 2 or (weird_chars >= 1 and res.ocr_confidence < 90.0):
        return True

    # 6. Lowercase English gibberish mixed directly into a Devanagari prose sentence (e.g. '4. feet cat का...', '3. = ote प्रतिदिन...')
    has_dev_words = len(re.findall(r"[\u0900-\u097F]{2,}", s)) >= 2
    lowercase_eng_words = [
        w for w in re.findall(r"\b[a-z]{2,}\b", s)
        if w not in _VALID_ENGLISH_UNITS and w not in {"hcf", "lcm"}
    ]
    if has_dev_words and len(lowercase_eng_words) >= 1:
        return True
    # Also catch isolated Devanagari character(s)/noise injected inside an English topic line (e.g. 'OpenAI APIs न. 1119280/05' or 'Git & GitHub १')
    if len(re.findall(r"\b[A-Za-z]{2,}\b", s)) >= 2 and re.search(r"[\u0900-\u097F]", s) and not _MCQ_LINE_RE.match(s):
        return True
    # Isolated digits flanking a tiny syllable fragment (e.g. '7 हि 7') or absurd 5+ digit slash stamp glued to non-math prose
    if re.fullmatch(r"\d+\s+[\u0900-\u097F]{1,3}\s+\d+", s):
        return True
    if re.search(r"\b\d{5,}/\d{1,3}\b", s):
        return True

    # 7. Digit+letter fusion artifacts like '38lite', '3ba', '374' in Hindi sentence, or '401.' prefix on non-question
    if re.search(r"\b\d+[a-z]{2,}\b", s) and not re.search(r"\b\d+(?:st|nd|rd|th)\b", s, re.IGNORECASE):
        return True

    # 8. Short/fragment token soup (e.g. '1 OO', '37 9', 's = ma 4', 'sj 24', 'A,', 'el)')
    is_bullet_item = s.startswith("• ")
    alnum_all = re.sub(r"[^\w\u0900-\u097F]", "", s)
    if (
        len(alnum_all) <= 3
        and not is_bullet_item
        and not _MCQ_LINE_RE.match(s)
        and not _QUESTION_START_RE.match(s)
        and not _MATH_OPERATOR_RE.search(s)
        and not re.search(r"[\u0900-\u097F]{2,}", s)
    ):
        return True
    tokens = s.lstrip("• ").split() if is_bullet_item else s.split()
    if tokens and not _MCQ_LINE_RE.match(s) and not is_bullet_item:
        short_garbage_tokens = sum(
            1
            for t in tokens
            if len(re.sub(r"[^\w\u0900-\u097F]", "", t)) <= 2
            and not t.isdigit()
            and t.lower() not in _ALLOWED_SHORT_TOKENS
        )
        if len(tokens) >= 2 and short_garbage_tokens / len(tokens) >= 0.45:
            return True

    # 9. Unrecognized short English/garbled OCR tokens in math/HCF snippets (e.g. 'The HCF of nd', '2. 5 और रू का HCE है:')
    if len(s) <= 35 and re.search(r"\b(?:nd|fr|ae|oer|ar|tem|anand|gpl|ra|af|ner|lem|tll|ba|sj|ma|oo|hce|kcf|rce|faa|fet|fea|eitex|eftex|enex|etex)\b", s, re.IGNORECASE):
        return True
    if re.search(r"\b(?:of|and)\s+[a-z]\s+(?:is|are)\b", s, re.IGNORECASE):
        return True
    if re.search(r"\b(?:HCF|LCM)\b", s, re.IGNORECASE) and not re.search(r"\d", s) and len(s) <= 32:
        return True
    if _QUESTION_START_RE.match(s) and len(s) <= 28 and re.search(r"\b[A-Z]{2,4}\b", s) and not re.search(r"\b(?:HCF|LCM|BODMAS|SI|CI)\b", s):
        return True

    # 10. Handwritten math flagged for visual fallback with weak overall text confidence
    if res.math_review_required and res.equation_crop_url and res.ocr_confidence < 72.0 and not _QUESTION_START_RE.match(s):
        return True

    return False


def _is_transient_ocr_smudge(line: str, res: FrameOCRResult) -> bool:
    """
    Filter short non-educational hand/motion garble ONLY when it has no digits, math structure,
    or real Devanagari words >= 3 chars, and is not manually corrected.
    """
    if res.has_manual_correction:
        return False
    s = line.strip()
    if not s:
        return True
    if any(ch.isdigit() for ch in s):
        return False
    if _MATH_OPERATOR_RE.search(s) or _MCQ_LINE_RE.match(s) or _QUESTION_START_RE.match(s):
        return False
    alnum = re.sub(r"[^\w\u0900-\u097F]", "", s)
    if len(alnum) <= 2 and not re.search(r"[\u0900-\u097F]", alnum):
        return True
    if re.fullmatch(r"[A-Za-z\s]{1,10}", s) and len(alnum) <= 5 and res.ocr_confidence < 92.0:
        if not _PROSE_WORDS_RE.search(s):
            return True
    if res.board_detection.teacher_obscured_flag and len(s.split()) <= 2 and len(alnum) <= 8 and not re.search(r"[\u0900-\u097F]{3,}", s):
        return True
    return False


def _is_meaningful_addition(line: str, res: FrameOCRResult) -> bool:
    """Reject tiny non-manual fragment noise (e.g. '=z', '(a).', '1') while keeping real equations like 'x = 3'."""
    if res.has_manual_correction:
        return True
    s = line.strip()
    if not s:
        return False
    if "=" in s:
        lhs, rhs = s.split("=", 1)
        if re.search(r"[A-Za-z0-9\u0900-\u097F]", lhs) and re.search(r"[A-Za-z0-9\u0900-\u097F]", rhs):
            return True
    alnum = re.sub(r"[^\w\u0900-\u097F]", "", s)
    if len(alnum) < 4 and not _QUESTION_START_RE.match(s) and not _MCQ_LINE_RE.match(s):
        return False
    if re.fullmatch(r"[\u0900-\u097F]{1,4}\s+\d+", s):
        return False
    if re.fullmatch(r"\(?[a-eA-E]\)?[.)]?", s):
        return False
    return True


def _clean_line_text(line: str) -> str:
    txt = _RECOVERY_PREFIX_RE.sub("", line.strip()).strip()
    txt = re.sub(r"(?<=[A-Za-z])¥|¥(?=[A-Za-z])", "V", txt)
    txt = re.sub(r"\(\s*([a-eA-E])\s*\)", lambda m: f"({m.group(1).lower()})", txt)
    txt = re.sub(r"\s*[|_]+\s*$", "", txt).strip()
    txt = re.sub(r"^(\(?[a-eA-E]\)\s*\d+(?:/\d+)?)\s+[_\-|\\=]{1,3}.*$", r"\1", txt).strip()
    return normalize_devanagari_text(txt)


def _classify_line_block_type(line: str, has_math_flag: bool) -> NoteBlockTypeEnum:
    stripped = line.strip()
    if _MCQ_LINE_RE.match(stripped):
        return NoteBlockTypeEnum.MCQ_OPTIONS
    if _QUESTION_START_RE.match(stripped):
        return NoteBlockTypeEnum.QUESTION
    if "|" in stripped and stripped.count("|") >= 2:
        return NoteBlockTypeEnum.TABLE
    if _is_genuine_math_expression(stripped):
        return NoteBlockTypeEnum.MATHEMATICAL_EQUATION
    alpha_words_ge2 = re.findall(r"[A-Za-z\u0900-\u097F]{2,}", stripped)
    if (
        has_math_flag
        and len(stripped) <= 32
        and any(ch.isdigit() for ch in stripped)
        and len(alpha_words_ge2) <= 1
        and not _PROSE_WORDS_RE.search(stripped)
        and not re.search(r"[\u0900-\u097F]{3,}", stripped)
    ):
        return NoteBlockTypeEnum.HANDWRITTEN_CALCULATION
    if (
        len(stripped) <= 60
        and (
            (
                not stripped.endswith((".", "।", "?", ":"))
                and any(kw in stripped.lower() for kw in ("unit", "chapter", "अध्याय", "part ", "class ", "topic", "lecture", "syllabus", "agenda", "overview"))
            )
            or (
                stripped.endswith(("?", ":"))
                and len(stripped.split()) <= 7
                and not any(ch.isdigit() for ch in stripped)
                and not re.search(r"[\u0900-\u097F]", stripped)
            )
        )
    ):
        return NoteBlockTypeEnum.HEADING
    return NoteBlockTypeEnum.PARAGRAPH


def _group_typed_blocks(
    lines: list[str], math_detected: bool
) -> list[tuple[NoteBlockTypeEnum, str]]:
    groups: list[tuple[NoteBlockTypeEnum, list[str]]] = []
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        btype = _classify_line_block_type(line, math_detected)
        if not groups:
            groups.append((btype, [line]))
            continue

        prev_type, prev_lines = groups[-1]
        is_eng_question_continuation = (
            prev_type == NoteBlockTypeEnum.QUESTION
            and btype == NoteBlockTypeEnum.MATHEMATICAL_EQUATION
            and len(re.findall(r"\b[A-Za-z]{2,}\b", line)) >= 3
            and (line.endswith(("?", ":")) or re.match(r"^(?:Find|The|What|Calculate|If|How|Determine)\b", line, re.IGNORECASE))
        )
        if btype == NoteBlockTypeEnum.MCQ_OPTIONS and prev_type == NoteBlockTypeEnum.MCQ_OPTIONS:
            prev_lines.append(line)
        elif btype == NoteBlockTypeEnum.QUESTION and prev_type == NoteBlockTypeEnum.QUESTION and len(prev_lines) < 3:
            prev_lines.append(line)
        elif is_eng_question_continuation:
            prev_lines.append(line)
        elif btype == NoteBlockTypeEnum.PARAGRAPH and prev_type == NoteBlockTypeEnum.QUESTION and not _MCQ_LINE_RE.match(line) and not _QUESTION_START_RE.match(line):
            prev_lines.append(line)
        elif btype == NoteBlockTypeEnum.PARAGRAPH and prev_type == NoteBlockTypeEnum.PARAGRAPH and len(prev_lines) < 6:
            prev_lines.append(line)
        elif btype == NoteBlockTypeEnum.TABLE and prev_type == NoteBlockTypeEnum.TABLE:
            prev_lines.append(line)
        elif btype in (NoteBlockTypeEnum.MATHEMATICAL_EQUATION, NoteBlockTypeEnum.HANDWRITTEN_CALCULATION) and prev_type == btype and len(prev_lines) < 4:
            if "=" in line and any("=" in pl for pl in prev_lines) and not lines_semantically_equal(line, prev_lines[-1]):
                groups.append((btype, [line]))
            else:
                prev_lines.append(line)
        else:
            groups.append((btype, [line]))

    return [(bt, "\n".join(ls)) for bt, ls in groups]


class BoardReconstructionService:
    """
    Chronological lecture board reconstruction engine reusing Phase 4 extracted frames
    and Phase 5 / 5.1 OCR results, manual corrections, and unclipped clean board evidence.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.frame_storage = FrameStorageService(settings)
        self.ocr_storage = OCRStorageService(settings)
        self.notes_storage = NotesStorageService(settings)
        self.composite_service = BoardCompositeService(settings.tesseract_path)

    def _load_project_context(self, video_id: str, project_id_hint: str | None = None) -> dict:
        store_file = self.settings.output_path / "projects_store.json"
        if store_file.is_file():
            try:
                raw = json.loads(store_file.read_text(encoding="utf-8"))
                for proj in raw.get("projects", []):
                    if proj.get("backendVideoId") == video_id or (
                        project_id_hint and proj.get("id") == project_id_hint
                    ):
                        title = proj.get("title") or "Lecture Notes"
                        yt_meta = proj.get("youtubeMetadata") or {}
                        src_type = proj.get("sourceType") or "file"
                        attribution = (
                            f"YouTube: {yt_meta.get('title') or title} ({yt_meta.get('channel_name') or 'Unknown channel'})"
                            if src_type == "youtube"
                            else (proj.get("fileInfo") or {}).get("name") or title
                        )
                        return {
                            "project_id": proj.get("id"),
                            "project_title": title,
                            "subject": proj.get("subject") or "",
                            "source_type": src_type,
                            "source_attribution": attribution,
                        }
            except Exception:
                pass

        meta_path = resolve_safe_upload_path(self.settings.upload_path, f"{video_id}.meta.json")
        orig_name = video_id
        if meta_path.is_file():
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8"))
                orig_name = m.get("original_filename") or video_id
            except Exception:
                pass
        return {
            "project_id": project_id_hint,
            "project_title": orig_name,
            "subject": "",
            "source_type": "file",
            "source_attribution": orig_name,
        }

    def _resolve_local_frame_path(self, video_id: str, extraction_run_id: str, frame_id: str) -> Path | None:
        rdir = self.frame_storage.run_dir(video_id, extraction_run_id, create=False)
        for ext in ("png", "jpg"):
            cand = (rdir / "originals" / f"{frame_id}.{ext}").resolve()
            if rdir.resolve() in cand.parents and cand.is_file():
                return cand
        return None

    def _is_equation_crop_clipped(self, video_id: str, res: FrameOCRResult) -> bool:
        """Check whether saved equation_crop is narrowly clipped compared to full board_region."""
        if not res.equation_crop_url:
            return True
        try:
            eq_p = self.ocr_storage.resolve_aux_image_path(
                video_id, res.frame_id, "equations", res.ocr_run_id
            )
            with Image.open(eq_p) as im:
                ew, eh = im.size
        except Exception:
            return True
        br = res.board_detection.board_region
        bw = max(1, br.width)
        bh = max(1, br.height)
        return ew < bw * 0.72 or eh < bh * 0.40

    def _select_block_image_ref(
        self,
        video_id: str,
        res: FrameOCRResult,
        btype: NoteBlockTypeEnum,
        has_text: bool,
    ) -> tuple[str | None, str | None]:
        """
        Choose clean board evidence image without aggressive clipping.
        Questions, MCQ options, and pre-erasure/board snapshots always prefer full clean board view.
        """
        if res.equation_crop_url and not has_text and btype in (
            NoteBlockTypeEnum.MATHEMATICAL_EQUATION,
            NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
        ):
            if not self._is_equation_crop_clipped(video_id, res):
                return "equation_crop", res.equation_crop_url
            return "original_frame", res.original_image_url

        if res.equation_crop_url and not self._is_equation_crop_clipped(video_id, res) and btype not in (
            NoteBlockTypeEnum.QUESTION,
            NoteBlockTypeEnum.MCQ_OPTIONS,
            NoteBlockTypeEnum.BOARD_SNAPSHOT,
        ):
            return "equation_crop", res.equation_crop_url

        if res.original_image_url:
            return "original_frame", res.original_image_url
        if res.processed_image_url:
            return "processed_board", res.processed_image_url
        return None, None

    def _compute_board_crop_signature(
        self,
        res: FrameOCRResult,
        video_id: str,
        extraction_run_id: str,
    ) -> np.ndarray | None:
        img = None
        if res.processed_image_url:
            try:
                proc_path = self.ocr_storage.resolve_processed_image_path(
                    video_id, res.frame_id, res.ocr_run_id
                )
                img = cv2.imread(str(proc_path), cv2.IMREAD_GRAYSCALE)
            except Exception:
                img = None

        if img is None:
            orig_path = self._resolve_local_frame_path(video_id, extraction_run_id, res.frame_id)
            if orig_path is not None:
                raw = cv2.imread(str(orig_path), cv2.IMREAD_GRAYSCALE)
                if raw is not None:
                    br = res.board_detection.board_region
                    x1 = max(0, br.x)
                    y1 = max(0, br.y)
                    x2 = min(raw.shape[1], br.x + br.width)
                    y2 = min(raw.shape[0], br.y + br.height)
                    img = raw[y1:y2, x1:x2] if x2 > x1 and y2 > y1 else raw

        if img is None or img.size == 0:
            return None
        return cv2.resize(img, (128, 72), interpolation=cv2.INTER_AREA)

    @staticmethod
    def _visual_delta(sig_a: np.ndarray | None, sig_b: np.ndarray | None) -> float:
        if sig_a is None or sig_b is None:
            return 1.0
        diff = cv2.absdiff(sig_a, sig_b)
        return round(float(np.mean(diff > 24)), 4)

    def _detect_pre_erasure_milestones(
        self,
        sec_frames: list[FrameOCRResult],
        safe_vid: str,
        extraction_run_id: str,
        base_bgr: np.ndarray | None,
        end_frame: FrameOCRResult,
        max_milestones: int = 14,
        crop_cache: dict[str, np.ndarray | None] | None = None,
    ) -> list[FrameOCRResult]:
        """
        Detect distinct transient pre-erasure writing, diagram, or annotation bursts
        across section frames while ignoring duplicate static frames, corner PiP webcams,
        and solid foreground/teacher movement.
        """
        if len(sec_frames) < 4:
            return []

        raw_imgs: list[tuple[FrameOCRResult, np.ndarray]] = []
        tw, th = 424, 239
        stride = 1 if len(sec_frames) <= 48 else max(1, len(sec_frames) // 36)
        sampled = list(sec_frames[::stride])
        if end_frame not in sampled:
            sampled.append(end_frame)
        for rf in sampled:
            crop = crop_cache.get(rf.frame_id) if crop_cache is not None else None
            if crop is None:
                orig_p = self._resolve_local_frame_path(safe_vid, extraction_run_id, rf.frame_id)
                if orig_p is None:
                    continue
                br = rf.board_detection.board_region.model_dump() if rf.board_detection.board_region else None
                crop = self.composite_service.load_cropped_board(orig_p, br)
                if crop is None or crop.size == 0:
                    continue
                if crop_cache is not None and len(crop_cache) < 64:
                    crop_cache[rf.frame_id] = crop
            if len(raw_imgs) == 0:
                ch, cw = crop.shape[:2]
                tw = min(424, max(160, cw))
                th = max(90, int(round(ch * (tw / float(max(1, cw))))))
            raw_imgs.append((rf, cv2.resize(crop, (tw, th), interpolation=cv2.INTER_AREA)))

        if len(raw_imgs) < 4:
            return []

        if base_bgr is not None and base_bgr.size > 0:
            ref_bgr = cv2.resize(base_bgr, (tw, th), interpolation=cv2.INTER_AREA)
        else:
            ref_bgr = raw_imgs[0][1]

        sample_step = max(1, len(raw_imgs) // 8)
        pip_samples = [pair[1] for pair in raw_imgs[::sample_step][:8]]
        pip_mask, _ = self.composite_service.detect_pip_overlay_mask(ref_bgr, pip_samples)
        valid_mask = np.ones((th, tw), dtype=bool)
        if np.count_nonzero(pip_mask) > 0:
            pip_dil = cv2.dilate(pip_mask, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
            valid_mask = pip_dil == 0

        end_bgr = ref_bgr
        for rf, im in raw_imgs:
            if rf.frame_id == end_frame.frame_id:
                end_bgr = im
                break

        ref_i16 = ref_bgr.astype(np.int16)
        ref_chr = np.max(ref_i16, axis=2) - np.min(ref_i16, axis=2)
        solid_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
        dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        stroke_dil_k = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))

        def _thin_stroke_mask(im: np.ndarray) -> np.ndarray:
            im_i16 = im.astype(np.int16)
            diff_max = np.max(np.abs(im_i16 - ref_i16), axis=2)
            chr_im = np.max(im_i16, axis=2) - np.min(im_i16, axis=2)
            chr_delta = np.abs(chr_im - ref_chr)
            solid_raw = (diff_max > 24).astype(np.uint8) * 255
            solid_blobs = cv2.dilate(cv2.morphologyEx(solid_raw, cv2.MORPH_OPEN, solid_k), dil_k)
            thin = (((diff_max > 34) | (chr_delta > 42)) & (solid_blobs == 0) & valid_mask)
            return thin.astype(np.uint8) * 255

        end_strokes = _thin_stroke_mask(end_bgr)
        end_strokes_dil = cv2.dilate(end_strokes, stroke_dil_k) > 0
        min_px = max(72, int(th * tw * 0.00072))

        frame_records: list[tuple[FrameOCRResult, np.ndarray, int]] = []
        for rf, im in raw_imgs:
            st = _thin_stroke_mask(im)
            cnt = int(np.count_nonzero(st))
            frame_records.append((rf, st, cnt))

        # Group contiguous active bursts separated by <= 2 silent gap frames,
        # splitting sub-bursts whenever an existing stroke cluster is largely erased and redrawn elsewhere.
        burst_peaks: list[tuple[FrameOCRResult, np.ndarray, int]] = []
        cur_best: tuple[FrameOCRResult, np.ndarray, int] | None = None
        cur_best_dil: np.ndarray | None = None
        gap_run = 0

        for rf, st, cnt in frame_records:
            if cnt >= min_px:
                gap_run = 0
                if cur_best is None:
                    cur_best = (rf, st, cnt)
                    cur_best_dil = cv2.dilate(st, stroke_dil_k) > 0
                else:
                    # Check if previous peak strokes disappeared (IoU drop -> prior strokes erased)
                    st_dil = cv2.dilate(st, stroke_dil_k) > 0
                    inter = int(np.count_nonzero(cur_best_dil & st_dil))  # type: ignore[operator]
                    union = max(1, int(np.count_nonzero(cur_best_dil | st_dil)))  # type: ignore[operator]
                    iou = float(inter) / float(union)
                    if (
                        iou < 0.35
                        and cur_best[2] >= min_px
                        and (rf.timestamp_seconds - cur_best[0].timestamp_seconds) >= 3.2
                        and not rf.board_detection.teacher_obscured_flag
                        and not cur_best[0].board_detection.teacher_obscured_flag
                    ):
                        burst_peaks.append(cur_best)
                        cur_best = (rf, st, cnt)
                        cur_best_dil = st_dil
                    else:
                        best_occ = float(cur_best[0].board_detection.occlusion_ratio or 0.0)
                        curr_occ = float(rf.board_detection.occlusion_ratio or 0.0)
                        # Prefer peak stroke count unless current has meaningfully higher stroke coverage or much less occlusion
                        if (cnt > cur_best[2] and curr_occ <= best_occ + 0.04) or (cnt >= cur_best[2] * 0.85 and curr_occ + 0.05 < best_occ):
                            cur_best = (rf, st, cnt)
                            cur_best_dil = st_dil
            else:
                if cur_best is not None:
                    gap_run += 1
                    if gap_run >= 3:
                        burst_peaks.append(cur_best)
                        cur_best = None
                        cur_best_dil = None
                        gap_run = 0
        if cur_best is not None:
            burst_peaks.append(cur_best)

        # Keep only peaks that contain genuine erased/non-redundant strokes not already preserved identically
        selected: list[tuple[FrameOCRResult, np.ndarray, int]] = []
        for idx_b, (rf, st, cnt) in enumerate(burst_peaks):
            # If > 80% of this peak's strokes still remain verbatim in the final end_frame, skip unless it has unique content
            in_end = int(np.count_nonzero((st > 0) & end_strokes_dil))
            if (float(in_end) / float(max(1, cnt))) >= 0.80:
                continue
            # Also skip if immediately superseded by the next consecutive peak with >= 80% containment (no erasure between them)
            if idx_b + 1 < len(burst_peaks):
                nxt_rf, nxt_st, _ = burst_peaks[idx_b + 1]
                nxt_dil = cv2.dilate(nxt_st, stroke_dil_k) > 0
                in_nxt = int(np.count_nonzero((st > 0) & nxt_dil))
                if (float(in_nxt) / float(max(1, cnt))) >= 0.80 and (nxt_rf.timestamp_seconds - rf.timestamp_seconds) <= 10.0:
                    continue
            # Ensure spatial distinctness vs recently selected peak if within 5s
            if selected:
                prev_rf, prev_st, _ = selected[-1]
                prev_dil = cv2.dilate(prev_st, stroke_dil_k) > 0
                st_dil = cv2.dilate(st, stroke_dil_k) > 0
                iou_prev = float(np.count_nonzero(prev_dil & st_dil)) / float(max(1, np.count_nonzero(prev_dil | st_dil)))
                if iou_prev >= 0.65 and (rf.timestamp_seconds - prev_rf.timestamp_seconds) <= 5.0:
                    if cnt > selected[-1][2]:
                        selected[-1] = (rf, st, cnt)
                    continue
            selected.append((rf, st, cnt))
            if len(selected) >= max_milestones:
                break

        return [item[0] for item in selected]

    def _detect_math_solution_stages(
        self,
        sec_frames: list[FrameOCRResult],
        safe_vid: str,
        extraction_run_id: str,
        base_q_bgr: np.ndarray | None,
        end_bgr: np.ndarray | None,
        end_frame: FrameOCRResult,
        max_earlier_stages: int | None = None,
        video_empty_bg: np.ndarray | None = None,
        crop_cache: dict[str, np.ndarray | None] | None = None,
    ) -> list[FrameOCRResult]:
        """
        Capture chronologically distinct intermediate handwritten solution stages
        (e.g., factorization tables, formula setups, uncancelled equations, cancellations,
        and intermediate calculations later erased/overwritten) in a math/problem-solving section
        without imposing an arbitrary cap on valid stage counts.
        """
        if len(sec_frames) < 8:
            return []

        raw_imgs: list[tuple[FrameOCRResult, np.ndarray]] = []
        tw, th = 424, 239
        stride = 1 if len(sec_frames) <= 48 else max(1, len(sec_frames) // 36)
        sampled = [rf for rf in sec_frames[::stride] if rf.timestamp_seconds <= end_frame.timestamp_seconds]
        if end_frame not in sampled:
            sampled.append(end_frame)
        for rf in sampled:
            crop = crop_cache.get(rf.frame_id) if crop_cache is not None else None
            if crop is None:
                orig_p = self._resolve_local_frame_path(safe_vid, extraction_run_id, rf.frame_id)
                if orig_p is None:
                    continue
                br = rf.board_detection.board_region.model_dump() if rf.board_detection.board_region else None
                crop = self.composite_service.load_cropped_board(orig_p, br)
                if crop is None or crop.size == 0:
                    continue
                if crop_cache is not None and len(crop_cache) < 64:
                    crop_cache[rf.frame_id] = crop
            if not raw_imgs:
                ch, cw = crop.shape[:2]
                tw = min(424, max(160, cw))
                th = max(90, int(round(ch * (tw / float(max(1, cw))))))
            raw_imgs.append((rf, cv2.resize(crop, (tw, th), interpolation=cv2.INTER_AREA)))

        if len(raw_imgs) < 5:
            return []

        ref_base = (
            cv2.resize(base_q_bgr, (tw, th), interpolation=cv2.INTER_AREA)
            if (base_q_bgr is not None and base_q_bgr.size > 0)
            else raw_imgs[0][1]
        )
        ref_end = (
            cv2.resize(end_bgr, (tw, th), interpolation=cv2.INTER_AREA)
            if (end_bgr is not None and end_bgr.size > 0)
            else raw_imgs[-1][1]
        )

        # Build clean teacher-free reference background for accurate live person masking per candidate frame
        is_dark = float(np.median(ref_base)) < 120.0
        border_col = np.median(ref_base[:12, :, :].reshape(-1, 3), axis=0).astype(np.int16)

        def _bg_occ(im: np.ndarray) -> float:
            yc = cv2.cvtColor(im, cv2.COLOR_BGR2YCrCb)
            sk = (yc[:, :, 1] >= 133) & (yc[:, :, 1] <= 178) & (yc[:, :, 2] >= 77) & (yc[:, :, 2] <= 130)
            df = np.max(np.abs(im.astype(np.int16) - border_col), axis=2) > 24
            solid_fg = cv2.morphologyEx(df.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))
            return float(np.count_nonzero(sk)) * 3.0 + float(np.count_nonzero(solid_fg))

        ranked_refs = sorted(raw_imgs, key=lambda p: _bg_occ(p[1]))
        min_ref_occ = _bg_occ(ranked_refs[0][1])
        clean_refs = [im for _, im in ranked_refs if _bg_occ(im) <= max(min_ref_occ * 2.0, float(th * tw) * 0.020)]
        if len(clean_refs) < 2:
            clean_refs = [im for _, im in ranked_refs[: max(2, len(ranked_refs) // 4)]]
        clean_sec_bg = np.percentile(np.stack(clean_refs[: max(2, min(6, len(clean_refs)))], axis=0), 50 if is_dark else 65, axis=0).astype(np.uint8)

        empty_sec_bg = (
            cv2.resize(video_empty_bg, (tw, th), interpolation=cv2.INTER_AREA)
            if (video_empty_bg is not None and video_empty_bg.size > 0)
            else clean_sec_bg
        )
        ref_i16 = ref_base.astype(np.int16)
        ref_chr = np.max(ref_i16, axis=2) - np.min(ref_i16, axis=2)
        ref_printed_dil = cv2.dilate(
            (np.max(np.abs(ref_i16 - border_col), axis=2) > 26).astype(np.uint8) * 255,
            cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11)),
        ) > 0
        solid_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
        dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        stroke_dil_k = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
        person_dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))

        def _chalk_and_occ(im: np.ndarray) -> tuple[np.ndarray, float]:
            pmask = self.composite_service.detect_person_mask(im, clean_sec_bg, empty_sec_bg)
            live_occ = float(np.count_nonzero(pmask)) / float(max(1, th * tw))
            pmask_dil = cv2.dilate(pmask, person_dil_k) > 0
            im_i16 = im.astype(np.int16)
            diff_max = np.max(np.abs(im_i16 - ref_i16), axis=2)
            chr_delta = np.abs((np.max(im_i16, axis=2) - np.min(im_i16, axis=2)) - ref_chr)
            solid_blobs = cv2.dilate(cv2.morphologyEx((diff_max > 24).astype(np.uint8) * 255, cv2.MORPH_OPEN, solid_k), dil_k)
            chalk = (((diff_max > 32) | (chr_delta > 40)) & (solid_blobs == 0) & (~pmask_dil) & (~ref_printed_dil))
            return chalk.astype(np.uint8) * 255, live_occ

        end_chalk, _ = _chalk_and_occ(ref_end)
        end_cnt = max(1, int(np.count_nonzero(end_chalk)))
        end_dil = cv2.dilate(end_chalk, stroke_dil_k) > 0
        min_stage_px = max(240, int(th * tw * 0.0024))
        min_erased_px = max(145, int(th * tw * 0.00145))

        first_ts = raw_imgs[0][0].timestamp_seconds
        last_ts = end_frame.timestamp_seconds
        if (last_ts - first_ts) < 12.0:
            return []

        # Record candidate frames up to 4.5s before end_frame (or up to 1.5s if genuine pre-erasure writing exists)
        records: list[tuple[FrameOCRResult, np.ndarray, int, int, float]] = []
        for rf, im in raw_imgs:
            if rf.frame_id == end_frame.frame_id or rf.timestamp_seconds > last_ts - 1.5 or rf.timestamp_seconds < first_ts + 2.0:
                continue
            st, live_occ = _chalk_and_occ(im)
            cnt = int(np.count_nonzero(st))
            if cnt < min_stage_px:
                continue
            unpres = int(np.count_nonzero((st > 0) & (~end_dil)))
            if rf.timestamp_seconds > last_ts - 4.5 and unpres < min_erased_px:
                continue
            occ = max(live_occ, float(rf.board_detection.occlusion_ratio or 0.0))
            records.append((rf, st, cnt, unpres, occ))

        if not records:
            return []

        picked: list[tuple[FrameOCRResult, np.ndarray, float]] = []
        min_erased_px = max(145, int(th * tw * 0.00145))

        # Pass 1: Pre-erasure / overwritten / uncancelled stages where strokes are absent or cancelled later.
        # Group temporally adjacent frames (<= 8.0s) and prefer frames with peak pre-erasure strokes and lower occlusion.
        erased_cands = [rec for rec in records if rec[3] >= min_erased_px and rec[4] <= 0.36]
        erased_bursts: list[list[tuple[FrameOCRResult, np.ndarray, int, int, float]]] = []
        for rec in erased_cands:
            if not erased_bursts or (rec[0].timestamp_seconds - erased_bursts[-1][-1][0].timestamp_seconds) > 8.0:
                erased_bursts.append([rec])
            else:
                erased_bursts[-1].append(rec)

        for burst in erased_bursts:
            best_b = max(
                burst,
                key=lambda r: (
                    1 if r[4] <= 0.16 else 0,
                    int(r[3] * (1.0 - min(0.45, r[4]))),
                    r[2],
                    -round(r[4], 2),
                ),
            )
            picked.append((best_b[0], best_b[1], best_b[4]))

        # Pass 2: Distinct foundational setup / formula / complete uncancelled calculation stages that stabilized before later steps
        setup_cands = [
            rec
            for rec in records
            if rec[2] >= max(min_stage_px, int(end_cnt * 0.30))
            and rec[4] <= 0.32
            and all(abs(rec[0].timestamp_seconds - p[0].timestamp_seconds) >= 8.0 for p in picked)
        ]
        if setup_cands:
            setup_bursts: list[list[tuple[FrameOCRResult, np.ndarray, int, int, float]]] = []
            for rec in setup_cands:
                if not setup_bursts or (rec[0].timestamp_seconds - setup_bursts[-1][-1][0].timestamp_seconds) > 10.0:
                    setup_bursts.append([rec])
                else:
                    setup_bursts[-1].append(rec)

            for sb in setup_bursts:
                best_s = max(
                    sb,
                    key=lambda r: (
                        1 if r[4] <= 0.16 else 0,
                        min(r[2], int(end_cnt * 0.96)),
                        -round(r[4], 2),
                    ),
                )
                s_dil = cv2.dilate(best_s[1], stroke_dil_k) > 0
                later_ref = picked[0][1] if (picked and picked[0][0].timestamp_seconds > best_s[0].timestamp_seconds) else end_chalk
                later_cnt = max(1, int(np.count_nonzero(later_ref)))
                new_later = int(np.count_nonzero((later_ref > 0) & (~s_dil)))
                later_ts = picked[0][0].timestamp_seconds if (picked and picked[0][0].timestamp_seconds > best_s[0].timestamp_seconds) else last_ts
                is_incomplete_stub = best_s[3] < min_erased_px and (float(best_s[2]) / float(later_cnt)) < 0.42
                if not is_incomplete_stub and (best_s[3] >= min_erased_px or (float(new_later) / float(later_cnt) >= 0.30 and (later_ts - best_s[0].timestamp_seconds) >= 9.0)):
                    picked.append((best_s[0], best_s[1], best_s[4]))

        picked.sort(key=lambda item: (item[0].timestamp_seconds, item[0].sequence_number))

        # Pass 3: Superset & redundancy pruning — if earlier stage A has >=82% of its strokes intact in a
        # later cleaner stage B (no erasure occurred between A and B) and either A was a mid-stroke fragment or
        # A & B represent the same cumulative plateau without a distinct >=32% new region expansion, drop redundant A.
        kept: list[tuple[FrameOCRResult, np.ndarray, float]] = []
        for idx_a, (rf_a, st_a, occ_a) in enumerate(picked):
            cnt_a = max(1, int(np.count_nonzero(st_a)))
            superseded = False
            for rf_b, st_b, occ_b in picked[idx_a + 1 :]:
                st_b_dil = cv2.dilate(st_b, stroke_dil_k) > 0
                erased_between = int(np.count_nonzero((st_a > 0) & (~st_b_dil)))
                preserved_ratio = float(cnt_a - erased_between) / float(cnt_a)
                cnt_b = max(1, int(np.count_nonzero(st_b)))
                st_a_dil = cv2.dilate(st_a, stroke_dil_k) > 0
                new_in_b = float(np.count_nonzero((st_b > 0) & (~st_a_dil))) / float(cnt_b)
                if erased_between < min_erased_px and preserved_ratio >= 0.80 and (occ_b <= occ_a + 0.08 or occ_b <= 0.16):
                    # Drop redundant A when B is cleaner/richer completion of same stage, or A was a minor partial stroke
                    if new_in_b < 0.34 or (rf_b.timestamp_seconds - rf_a.timestamp_seconds) < 9.0 or cnt_a < int(cnt_b * 0.48) or cnt_a < max(360, int(end_cnt * 0.36)):
                        superseded = True
                        break
            if not superseded:
                # Drop A if it is nearly identical to end_frame OR is a negligible fragment
                erased_vs_end = int(np.count_nonzero((st_a > 0) & (~end_dil)))
                st_a_dil = cv2.dilate(st_a, stroke_dil_k) > 0
                new_vs_end = float(np.count_nonzero((end_chalk > 0) & (~st_a_dil))) / float(end_cnt)
                if erased_vs_end < min_erased_px and (cnt_a >= int(end_cnt * 0.85) and new_vs_end < 0.14):
                    continue
                if erased_vs_end < min_erased_px and (float(cnt_a) / float(end_cnt)) < 0.34 and new_vs_end < 0.65:
                    continue
                kept.append((rf_a, st_a, occ_a))

        # Deduplicate remaining bursts <= 6.0s apart with >=72% IoU keeping the cleaner one
        deduped: list[tuple[FrameOCRResult, np.ndarray, float]] = []
        for rf, st, occ_v in kept:
            if deduped and (rf.timestamp_seconds - deduped[-1][0].timestamp_seconds) <= 6.0:
                prev_st = deduped[-1][1]
                inter = int(np.count_nonzero((st > 0) & (prev_st > 0)))
                union = max(1, int(np.count_nonzero((st > 0) | (prev_st > 0))))
                if (inter / float(union)) >= 0.72:
                    if occ_v < deduped[-1][2]:
                        deduped[-1] = (rf, st, occ_v)
                    continue
            deduped.append((rf, st, occ_v))

        if max_earlier_stages is not None:
            return [pair[0] for pair in deduped[:max_earlier_stages]]
        return [pair[0] for pair in deduped]

    @staticmethod
    def _effective_text_and_provenance(
        res: FrameOCRResult,
    ) -> tuple[str, ContentProvenanceEnum]:
        if res.has_manual_correction and res.corrected_text is not None and res.corrected_text.strip():
            return res.corrected_text.strip(), ContentProvenanceEnum.MANUAL_CORRECTION
        if res.validated_text and res.validated_text.strip():
            return res.validated_text.strip(), ContentProvenanceEnum.VALIDATED_OCR
        if res.equation_crop_url or res.processed_image_url or res.original_image_url:
            if res.processing_status == FrameOCRStatusEnum.FAILED:
                return "", ContentProvenanceEnum.UNRESOLVED_CONTENT
            return "", ContentProvenanceEnum.BOARD_IMAGE_FALLBACK
        return "", ContentProvenanceEnum.UNRESOLVED_CONTENT

    def _clean_frame_lines(self, res: FrameOCRResult) -> list[str]:
        txt, _ = self._effective_text_and_provenance(res)
        return [
            _clean_line_text(ln)
            for ln in txt.splitlines()
            if _clean_line_text(ln)
            and _is_meaningful_addition(_clean_line_text(ln), res)
            and not _is_transient_ocr_smudge(_clean_line_text(ln), res)
            and not _is_unreliable_garbled_ocr_line(_clean_line_text(ln), res)
        ]

    @staticmethod
    def _is_clear_frame(res: FrameOCRResult) -> bool:
        return (not res.board_detection.teacher_obscured_flag) or (res.board_detection.occlusion_ratio <= 0.03)

    def _split_into_board_sections(
        self,
        ordered_results: list[FrameOCRResult],
        frame_meta_by_id: dict[str, ExtractedFrameMetadata],
    ) -> list[list[FrameOCRResult]]:
        if not ordered_results:
            return []

        eff_cache: dict[str, tuple[list[str], str | None]] = {}
        overlap_cache: dict[tuple[tuple[str, ...], tuple[str, ...]], tuple[int, float]] = {}

        def _parsed_lines(r: FrameOCRResult) -> tuple[list[str], str | None]:
            eff_text, _ = self._effective_text_and_provenance(r)
            cached = eff_cache.get(eff_text)
            if cached is not None:
                return cached
            lines = [_clean_line_text(ln) for ln in eff_text.splitlines() if _clean_line_text(ln)]
            qnum = _extract_question_number(eff_text)
            val = (lines, qnum)
            eff_cache[eff_text] = val
            return val

        sections: list[list[FrameOCRResult]] = [[ordered_results[0]]]
        anchor_lines, anchor_q = _parsed_lines(ordered_results[0])

        for res in ordered_results[1:]:
            curr_lines, curr_q = _parsed_lines(res)
            fmeta = frame_meta_by_id.get(res.frame_id)
            is_erasure_event = bool(
                fmeta
                and fmeta.candidate_event_type
                in {CandidateEventTypeEnum.POSSIBLE_ERASURE, CandidateEventTypeEnum.SCENE_TRANSITION}
            )

            overlap_count = 0
            overlap_ratio = 0.0
            if anchor_lines and curr_lines:
                ov_key = (tuple(curr_lines), tuple(anchor_lines))
                ov_hit = overlap_cache.get(ov_key)
                if ov_hit is None:
                    overlap_count = sum(
                        1
                        for ln in curr_lines
                        if _is_covered_by_existing_lines(ln, anchor_lines)
                    )
                    overlap_ratio = overlap_count / max(1, min(len(anchor_lines), 6))
                    overlap_cache[ov_key] = (overlap_count, overlap_ratio)
                else:
                    overlap_count, overlap_ratio = ov_hit

            q_changed = bool(anchor_q and curr_q and anchor_q != curr_q and int(curr_q) > int(anchor_q) and overlap_ratio < 0.55)
            low_overlap_erasure = bool(
                len(sections[-1]) >= 2
                and len(curr_lines) >= 2
                and overlap_count == 0
                and is_erasure_event
            )
            complete_wipe_without_flag = bool(
                len(sections[-1]) >= 3
                and len(curr_lines) >= 2
                and overlap_count == 0
                and not res.board_detection.teacher_obscured_flag
                and not any(_MATH_OPERATOR_RE.search(ln) for ln in curr_lines)
            )

            if q_changed or low_overlap_erasure or complete_wipe_without_flag:
                sections.append([res])
                anchor_q = curr_q
                anchor_lines = curr_lines
            else:
                sections[-1].append(res)
                if curr_lines and (
                    not anchor_lines
                    or res.has_manual_correction
                    or (not res.board_detection.teacher_obscured_flag and res.ocr_confidence >= 84.0 and len(curr_lines) > len(anchor_lines))
                ):
                    anchor_lines = curr_lines

        return sections

    def build_fast_visual_notes(
        self,
        video_id: str,
        project_id: str | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ReconstructedNotesResponse:
        """
        Ultra-fast visual slide-book builder for Original Snapshot ("Board Slides & Solutions") mode.
        Scans lightweight thumbnails to detect EVERY distinct question/topic slide (even when OCR misses
        a question number or a teacher stands on the side), then picks the single cleanest, fullest
        solved board frame per slide using center-occlusion + handwritten ink density.
        """
        safe_vid = validate_video_id(video_id)
        started = time.monotonic()
        meta_path = resolve_safe_upload_path(self.settings.upload_path, f"{safe_vid}.meta.json")
        if not meta_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        ext_run = self.frame_storage.get_latest_completed_run_id(safe_vid)
        ocr_run = self.ocr_storage.get_latest_completed_run_id(safe_vid)
        if not ext_run:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        manifest_path = self.frame_storage.run_dir(safe_vid, ext_run, create=False) / "manifest.json"
        if not manifest_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        frame_items = raw_manifest.get("frames") or []
        if not frame_items:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        ocr_sum_raw: dict = {}
        ocr_items: list[dict] = []
        results_path = (
            self.ocr_storage.run_dir(safe_vid, ocr_run, create=False) / "results.json"
            if ocr_run
            else None
        )
        if results_path is not None and results_path.is_file():
            # Lightweight plain JSON load (avoids slow Pydantic validation of huge bounding-box arrays)
            raw_results = json.loads(results_path.read_text(encoding="utf-8"))
            ocr_sum_raw = raw_results.get("summary") or {}
            ocr_items = raw_results.get("results") or []
            if not ocr_items:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Video content and OCR results are required before PDF generation.",
                )
            resolved_ocr_run = ocr_run
        elif self.settings.vision_provider_configured:
            # Vision AI fast-path: build slide candidates directly from Phase 4 frames without OCR
            ocr_items = frame_items
            resolved_ocr_run = "vision_direct"
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        project_ctx = self._load_project_context(safe_vid, project_id_hint=project_id)
        frame_sum_raw = raw_manifest.get("summary") or {}
        effective_project_id = (
            project_ctx["project_id"]
            or ocr_sum_raw.get("project_id")
            or frame_sum_raw.get("project_id")
        )
        extraction_run_id = ocr_sum_raw.get("extraction_run_id") or frame_sum_raw.get("extraction_run_id") or ext_run
        content_version = self.notes_storage.compute_source_content_version(
            safe_vid, extraction_run_id, resolved_ocr_run
        )

        ordered = sorted(
            ocr_items,
            key=lambda r: (int(r.get("sequence_number", 0)), float(r.get("timestamp_seconds", 0.0))),
        )
        run_path = self.frame_storage.run_dir(safe_vid, extraction_run_id, create=False)
        thumbs_dir = run_path / "thumbnails"
        origs_dir = run_path / "originals"

        # Fast visual scan across thumbnails (cap <= 450 evenly-spaced samples + first/last for huge runs)
        scan_step = max(1, len(ordered) // 450)
        scan_items = ordered[::scan_step]
        if ordered[-1]["frame_id"] != scan_items[-1]["frame_id"]:
            scan_items.append(ordered[-1])

        def _thumb_sig(r_dict: dict) -> dict | None:
            fid = str(r_dict.get("frame_id") or "")
            tp = thumbs_dir / f"{fid}.jpg"
            img_path = tp if tp.is_file() else (origs_dir / f"{fid}.png")
            if not img_path.is_file():
                img_path = origs_dir / f"{fid}.jpg"
            if not img_path.is_file():
                return None
            bgr = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if bgr is None or bgr.size == 0:
                return None
            h0, w0 = bgr.shape[:2]
            bd = (r_dict.get("board_detection") or {}).get("board_region")
            if isinstance(bd, dict) and bd.get("norm_width", 1.0) > 0.25 and bd.get("norm_height", 1.0) > 0.25:
                y0 = max(0, min(h0 - 8, int(round(float(bd.get("norm_y", 0.0)) * h0))))
                y1 = max(y0 + 8, min(h0, int(round((float(bd.get("norm_y", 0.0)) + float(bd.get("norm_height", 1.0))) * h0))))
                x0 = max(0, min(w0 - 8, int(round(float(bd.get("norm_x", 0.0)) * w0))))
                x1 = max(x0 + 8, min(w0, int(round((float(bd.get("norm_x", 0.0)) + float(bd.get("norm_width", 1.0))) * w0))))
                bgr = bgr[y0:y1, x0:x1]
            small = cv2.resize(bgr, (240, 135), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            yc = cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb)
            skin = (
                (yc[:, :, 1] >= 133)
                & (yc[:, :, 1] <= 178)
                & (yc[:, :, 2] >= 77)
                & (yc[:, :, 2] <= 130)
            ).astype(np.uint8) * 255
            skin = cv2.morphologyEx(skin, cv2.MORPH_OPEN, np.ones((3, 3), dtype=np.uint8)) > 0
            skin_ratio = float(np.count_nonzero(skin)) / float(skin.size)

            # Skip near-blank transition frames during grouping
            mid_roi = gray[18:118, 24:210]
            mid_med = float(np.median(mid_roi))
            mid_ink = float(np.count_nonzero(np.abs(mid_roi.astype(np.int16) - mid_med) > 22)) / float(mid_roi.size)
            if mid_ink < 0.0045 and float(np.std(mid_roi)) < 9.5:
                return None

            is_dark = float(np.median(gray)) < 120.0
            roi_g = gray[12:125, 58:200]
            roi_s = skin[12:125, 58:200]
            center_skin = float(np.count_nonzero(roi_s)) / float(max(1, roi_s.size))
            if not is_dark:
                solid_fg = cv2.morphologyEx((roi_g < 95).astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((9, 9), dtype=np.uint8)) > 0
                center_occ = float(np.count_nonzero(solid_fg | roi_s)) / float(max(1, roi_g.size))
            else:
                center_occ = center_skin

            k_ink = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
            op = cv2.MORPH_TOPHAT if is_dark else cv2.MORPH_BLACKHAT
            # Mask out entire teacher torso/shirt (not just face skin!) so shirt logos never count as handwriting ink
            if not is_dark:
                teacher_dark = cv2.morphologyEx((gray < 105).astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((9, 9), dtype=np.uint8)) > 0
                person_ignore = cv2.dilate((skin | teacher_dark).astype(np.uint8) * 255, np.ones((11, 11), dtype=np.uint8)) > 0
            else:
                person_ignore = cv2.dilate(skin.astype(np.uint8) * 255, np.ones((11, 11), dtype=np.uint8)) > 0
            ink_map = (cv2.morphologyEx(gray, op, k_ink) > 30) & (~person_ignore)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            color_ink = (hsv[:, :, 1] > 55) & (~person_ignore) if not is_dark else np.zeros_like(ink_map)
            ink_score = float(np.count_nonzero(ink_map | color_ink)) / float(gray.size)
            # Track handwritten solution ink specifically in the working area (left 46% width), free of teacher torso
            sol_mask = (ink_map | color_ink)[:, :112]
            sol_ink = float(np.count_nonzero(sol_mask)) / float(max(1, sol_mask.size))

            # Blurred ink/text edge map strictly on right printed-question zone (free of left handwriting/teacher)
            edge_map = cv2.GaussianBlur(ink_map.astype(np.float32), (5, 5), 0)
            right_edge = edge_map[10:125, 110:228]

            # Right-side printed text hash helps separate Q1 vs Q2 vs Q3... cleanly
            txt_raw = str(r_dict.get("validated_text") or r_dict.get("raw_text") or "")
            q_m = re.search(r"(?:^|\n)\s*(?:Q(?:uestion)?\.?\s*)?(\d{1,3})\s*[.)]\s+\S", txt_raw)
            q_num = q_m.group(1) if q_m else None
            if q_num and not (1 <= int(q_num) <= 200):
                q_num = None
            return {
                "is_dark": is_dark,
                "skin_ratio": skin_ratio,
                "center_skin": center_skin,
                "center_occ": center_occ,
                "ink_score": ink_score,
                "sol_ink": sol_ink,
                "edge_map": edge_map,
                "right_edge": right_edge,
                "skin": skin,
                "q_num": q_num,
                "txt_raw": txt_raw,
            }

        def _same_sig(a: dict, b: dict) -> bool:
            if a["is_dark"] != b["is_dark"]:
                return False
            # Correlate ONLY text/stroke edge maps (NOT blank white background pixels!)
            ea, eb = a["right_edge"], b["right_edge"]
            if float(np.std(ea)) < 0.02 or float(np.std(eb)) < 0.02:
                ea, eb = a["edge_map"], b["edge_map"]
            sa, sb = float(np.std(ea)), float(np.std(eb))
            if sa < 0.02 or sb < 0.02:
                return False
            va = (ea - float(np.mean(ea))).ravel()
            vb = (eb - float(np.mean(eb))).ravel()
            denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
            if denom <= 1e-6:
                return False
            corr = float(np.dot(va, vb) / denom)
            if corr >= 0.62:
                return True
            if corr >= 0.45 and a["q_num"] and b["q_num"] and a["q_num"] == b["q_num"]:
                return True
            return False

        def _sig_rank(sig: dict, ts: float) -> tuple:
            # Prefer unobstructed center question box, then FULLEST teacher-free handwritten solution, then latest moment!
            if sig["center_skin"] >= 0.025 or sig["center_occ"] >= 0.18:
                occ_bucket = 0
            else:
                occ_bucket = 1
            return (
                occ_bucket,
                round(sig["sol_ink"], 3),
                round(sig["ink_score"], 3),
                ts,
            )

        groups: list[dict] = []
        for r_dict in scan_items:
            if cancel_check and cancel_check():
                raise InterruptedError("Visual PDF generation cancelled by user.")
            sig = _thumb_sig(r_dict)
            if sig is None:
                continue
            ts = float(r_dict.get("timestamp_seconds", 0.0))
            rank = _sig_rank(sig, ts)
            matched_g = None
            # Keep strictly chronological (last 2 groups only) so slides never jump across chapters!
            for cand_g in reversed(groups[-2:]):
                if _same_sig(cand_g["anchor_sig"], sig):
                    matched_g = cand_g
                    break
            if matched_g is not None:
                matched_g["fids"].append(r_dict["frame_id"])
                matched_g["end_ts"] = ts
                matched_g["end_fts"] = str(r_dict.get("formatted_timestamp") or "")
                if rank > matched_g["best_rank"]:
                    matched_g["best_r"] = r_dict
                    matched_g["best_sig"] = sig
                    matched_g["best_rank"] = rank
                if sig["q_num"] and not matched_g["q_num"]:
                    matched_g["q_num"] = sig["q_num"]
                # Refresh anchor to cleanest frame so future frames compare against unobstructed printed text
                if sig["center_occ"] < matched_g["anchor_sig"]["center_occ"]:
                    matched_g["anchor_sig"] = sig
            else:
                groups.append(
                    {
                        "anchor_sig": sig,
                        "best_sig": sig,
                        "best_r": r_dict,
                        "best_rank": rank,
                        "fids": [r_dict["frame_id"]],
                        "end_ts": ts,
                        "end_fts": str(r_dict.get("formatted_timestamp") or ""),
                        "q_num": sig["q_num"],
                    }
                )

        # Also consolidate consecutive groups sharing the same reliable question number
        # (survives teacher standing across the middle of the slide mid-explanation)
        merged_groups: list[dict] = []
        for g in groups:
            if merged_groups:
                prev_g = merged_groups[-1]
                same_q = bool(
                    g["q_num"]
                    and prev_g["q_num"]
                    and g["q_num"] == prev_g["q_num"]
                )
                if same_q:
                    prev_g["fids"].extend(g["fids"])
                    prev_g["end_ts"] = g["end_ts"]
                    prev_g["end_fts"] = g["end_fts"]
                    if g["best_rank"] > prev_g["best_rank"]:
                        prev_g["best_r"] = g["best_r"]
                        prev_g["best_sig"] = g["best_sig"]
                        prev_g["best_rank"] = g["best_rank"]
                    continue
            merged_groups.append(g)

        # Drop single-frame fleeting flashes (<2 samples when >6 groups exist)
        kept_groups = [
            g for g in merged_groups
            if len(g["fids"]) >= 2 or len(merged_groups) <= 6
        ]
        if not kept_groups:
            kept_groups = merged_groups

        blocks: list[ReconstructedBoardBlockSchema] = []
        for idx_g, grp in enumerate(kept_groups):
            best_r = grp["best_r"]
            fid = str(best_r["frame_id"])
            bd_raw = best_r.get("board_detection") or {}
            br_raw = bd_raw.get("board_region")
            br_obj = BoardRegionSchema.model_validate(br_raw) if isinstance(br_raw, dict) else None
            txt_raw = str(best_r.get("validated_text") or best_r.get("raw_text") or "")
            q_num = grp["q_num"]
            label_txt = f"{q_num}. " if q_num else ""
            if q_num:
                qm_ln = re.search(rf"(?:^|\n)\s*((?:Q(?:uestion)?\.?\s*)?{re.escape(q_num)}\s*[.)][^\n]*)", txt_raw)
                if qm_ln:
                    label_txt = qm_ln.group(1).strip()
            blocks.append(
                ReconstructedBoardBlockSchema(
                    block_id=f"vis_{idx_g + 1:04d}_{uuid4().hex[:6]}",
                    project_id=effective_project_id,
                    video_id=safe_vid,
                    source_type=project_ctx["source_type"],
                    sequence_number=idx_g + 1,
                    block_type=NoteBlockTypeEnum.QUESTION if q_num else NoteBlockTypeEnum.BOARD_SNAPSHOT,
                    state_change_type=BoardStateChangeTypeEnum.INITIAL_BOARD,
                    content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
                    source_frame_id=fid,
                    related_frame_ids=grp["fids"],
                    timestamp_seconds=float(best_r.get("timestamp_seconds", 0.0)),
                    formatted_timestamp=str(best_r.get("formatted_timestamp") or ""),
                    end_timestamp_seconds=grp["end_ts"],
                    end_formatted_timestamp=grp["end_fts"],
                    board_region=br_obj,
                    surface_type=str(bd_raw.get("surface_type") or "whiteboard"),
                    text_content=label_txt,
                    image_ref_type="original_frame",
                    image_url=str(best_r.get("original_image_url") or best_r.get("image_url") or ""),
                    fallback_image_url=str(best_r.get("original_image_url") or best_r.get("image_url") or ""),
                    ocr_confidence=float(best_r.get("ocr_confidence") or 0.0),
                    review_status="approved",
                    erasure_preserved=True,
                    math_detected=bool(best_r.get("math_detected")),
                    reconstruction_version=self.settings.notes_reconstruction_version,
                )
            )

        duration = round(time.monotonic() - started, 3)
        summary = ReconstructionSummarySchema(
            project_id=effective_project_id,
            video_id=safe_vid,
            source_type=project_ctx["source_type"],
            extraction_run_id=extraction_run_id,
            ocr_run_id=resolved_ocr_run,
            source_content_version=content_version,
            reconstruction_version=self.settings.notes_reconstruction_version,
            total_input_frames=len(ordered),
            deduplicated_frames=max(0, len(ordered) - len(blocks)),
            total_blocks=len(blocks),
            manual_correction_blocks=0,
            math_equation_blocks=sum(1 for b in blocks if b.math_detected),
            diagram_snapshot_blocks=len(blocks),
            erasure_preserved_blocks=len(blocks),
            occlusion_recovered_blocks=0,
            review_required_blocks=0,
            unresolved_blocks=0,
            average_confidence=round(
                sum(b.ocr_confidence for b in blocks) / float(max(1, len(blocks))), 2
            ),
            duration_seconds=duration,
            generated_at=datetime.now(timezone.utc),
        )
        return ReconstructedNotesResponse(
            video_id=safe_vid,
            project_id=effective_project_id,
            project_title=project_ctx["project_title"],
            subject=project_ctx["subject"],
            source_type=project_ctx["source_type"],
            source_attribution=project_ctx["source_attribution"],
            summary=summary,
            blocks=blocks,
            total_blocks=len(blocks),
            review_required_blocks=0,
            is_outdated=False,
        )

    def reconstruct(
        self,
        video_id: str,
        project_id: str | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> ReconstructedNotesResponse:
        safe_vid = validate_video_id(video_id)
        started = time.monotonic()

        meta_path = resolve_safe_upload_path(self.settings.upload_path, f"{safe_vid}.meta.json")
        if not meta_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        frame_summary, frame_list = self.frame_storage.load_manifest(safe_vid)
        ocr_summary, ocr_results = self.ocr_storage.load_results(safe_vid)
        if not frame_summary or not frame_list or not ocr_summary or not ocr_results:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Video content and OCR results are required before PDF generation.",
            )

        project_ctx = self._load_project_context(safe_vid, project_id_hint=project_id)
        effective_project_id = project_ctx["project_id"] or ocr_summary.project_id or frame_summary.project_id
        extraction_run_id = ocr_summary.extraction_run_id or frame_summary.extraction_run_id
        ocr_run_id = ocr_summary.ocr_run_id
        content_version = self.notes_storage.compute_source_content_version(
            safe_vid, extraction_run_id, ocr_run_id
        )

        frame_meta_by_id: dict[str, ExtractedFrameMetadata] = {f.frame_id: f for f in frame_list}
        ordered_results = sorted(
            ocr_results,
            key=lambda item: (item.sequence_number, item.timestamp_seconds),
        )
        total_input = len(ordered_results)
        sections = self._split_into_board_sections(ordered_results, frame_meta_by_id)

        # Estimate clean empty board background once across the entire lecture timeline
        vid_step = max(1, len(ordered_results) // 28)
        vid_bg_crops: list[np.ndarray] = []
        for vr in ordered_results[::vid_step]:
            orig_vp = self._resolve_local_frame_path(safe_vid, extraction_run_id, vr.frame_id)
            if orig_vp is None:
                continue
            v_br = vr.board_detection.board_region.model_dump() if vr.board_detection.board_region else None
            vc = self.composite_service.load_cropped_board(orig_vp, v_br)
            if vc is not None and vc.size > 0:
                vid_bg_crops.append(vc)
        video_empty_bg = self.composite_service.estimate_empty_board_canvas(vid_bg_crops) if len(vid_bg_crops) >= 3 else None

        blocks: list[ReconstructedBoardBlockSchema] = []
        deduplicated_count = 0
        processed_counter = 0
        coverage_by_id: dict[str, FrameCoverageEntrySchema] = {}
        recovery_donor_frames: set[str] = set()
        composite_donor_frames: set[str] = set()
        consolidated_donor_frames: set[str] = set()

        clean_lines_cache: dict[str, list[str]] = {}

        def _get_clean_lines(r: FrameOCRResult) -> list[str]:
            cached = clean_lines_cache.get(r.frame_id)
            if cached is None:
                cached = self._clean_frame_lines(r)
                clean_lines_cache[r.frame_id] = cached
            return cached

        for sec_idx, sec_frames in enumerate(sections):
            clear_frames = [f for f in sec_frames if self._is_clear_frame(f)]
            has_clear_frame = len(clear_frames) > 0

            # Best unobscured / minimal-occlusion visual frame for this section (preferring end of section where solution is complete)
            def _visual_score(r: FrameOCRResult) -> tuple:
                occ_ratio = float(r.board_detection.occlusion_ratio or 0.0)
                return (
                    1 if not r.board_detection.teacher_obscured_flag else 0,
                    -round(occ_ratio, 3),
                    r.sequence_number,
                    round(float(r.ocr_confidence), 1),
                )

            best_visual_frame = max(sec_frames, key=_visual_score)

            # 1. Pick highest-priority text anchor frame (manual correction -> cleanest unobscured frame -> cleanest overall)
            def _anchor_score(r: FrameOCRResult) -> tuple:
                _, prov = self._effective_text_and_provenance(r)
                clean_lns = _get_clean_lines(r)
                usable_chars = sum(len(l) for l in clean_lns)
                has_q = 1 if any(_QUESTION_START_RE.match(l) for l in clean_lns) else 0
                occ_ratio = float(r.board_detection.occlusion_ratio or 0.0)
                occ_bucket = 3 if not r.board_detection.teacher_obscured_flag else (2 if occ_ratio <= 0.08 else (1 if occ_ratio <= 0.16 else 0))
                return (
                    1 if prov == ContentProvenanceEnum.MANUAL_CORRECTION else 0,
                    1 if usable_chars > 0 else 0,
                    occ_bucket,
                    has_q,
                    1 if r.processing_status == FrameOCRStatusEnum.SUCCESS else 0,
                    1 if r.ocr_confidence >= 84.0 else 0,
                    min(usable_chars, 320),
                    round(float(r.ocr_confidence), 1),
                )

            anchor_frame = max(sec_frames, key=_anchor_score)
            _, anchor_prov = self._effective_text_and_provenance(anchor_frame)
            anchor_lines = list(_get_clean_lines(anchor_frame))

            sec_dicts = [
                {
                    "frame_id": r.frame_id,
                    "sequence_number": r.sequence_number,
                    "board_detection": {
                        "board_region": r.board_detection.board_region.model_dump()
                        if r.board_detection.board_region
                        else None
                    },
                }
                for r in sec_frames
            ]
            sec_dict_by_id = {d["frame_id"]: d for d in sec_dicts}
            sec_crop_cache: dict[str, np.ndarray | None] = {}
            sec_composite_ctx: dict[str, Any] = {}

            def _crop_loader(d: dict) -> np.ndarray | None:
                fid = str(d.get("frame_id") or "")
                if fid in sec_crop_cache:
                    return sec_crop_cache[fid]
                orig = self._resolve_local_frame_path(safe_vid, extraction_run_id, fid)
                if orig is None:
                    sec_crop_cache[fid] = None
                    return None
                br = (d.get("board_detection") or {}).get("board_region")
                loaded = self.composite_service.load_cropped_board(orig, br)
                if len(sec_crop_cache) < 64:
                    sec_crop_cache[fid] = loaded
                return loaded

            clean_comps: dict[str, object] = {}

            def _materialize_clean(frame_id: str):
                if frame_id in clean_comps:
                    return clean_comps[frame_id]
                tgt_dict = sec_dict_by_id.get(frame_id)
                if tgt_dict is None:
                    clean_comps[frame_id] = None
                    return None
                comp = self.composite_service.recover_clean_composite(
                    sec_dicts,
                    tgt_dict,
                    _crop_loader,
                    video_empty_bg=video_empty_bg,
                    section_context=sec_composite_ctx,
                )
                clean_comps[frame_id] = comp
                save_img = None
                orig_crop = _crop_loader(tgt_dict)
                if comp is not None and comp.image_bgr.size > 0 and comp.image_bgr.shape[0] >= 24 and comp.image_bgr.shape[1] >= 24:
                    use_comp = not comp.needs_review
                    if use_comp and orig_crop is not None and orig_crop.shape[:2] == comp.image_bgr.shape[:2]:
                        # Reject destructive composites that punched holes through printed/handwritten text strokes
                        o_gray = cv2.cvtColor(orig_crop, cv2.COLOR_BGR2GRAY)
                        c_gray = cv2.cvtColor(comp.image_bgr, cv2.COLOR_BGR2GRAY)
                        is_d = float(np.median(o_gray)) < 120.0
                        k_ink = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
                        op_m = cv2.MORPH_TOPHAT if is_d else cv2.MORPH_BLACKHAT
                        o_ink = int(np.count_nonzero(cv2.morphologyEx(o_gray, op_m, k_ink) > 36))
                        c_ink = int(np.count_nonzero(cv2.morphologyEx(c_gray, op_m, k_ink) > 36))
                        if o_ink > 200 and c_ink < int(o_ink * 0.90):
                            use_comp = False
                        elif len(comp.donor_frame_ids) == 0 and comp.foreground_ratio > 0.15:
                            use_comp = False
                    save_img = comp.image_bgr if use_comp else orig_crop
                elif orig_crop is not None and orig_crop.size > 0:
                    save_img = orig_crop
                if save_img is not None and save_img.size > 0 and save_img.shape[0] >= 24 and save_img.shape[1] >= 24:
                    try:
                        out_clean = self.notes_storage.clean_board_path(safe_vid, frame_id, create=True)
                        cv2.imwrite(str(out_clean), save_img, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
                    except Exception:
                        pass
                return comp

            init_comp = _materialize_clean(sec_frames[0].frame_id)
            _materialize_clean(anchor_frame.frame_id)
            best_comp = _materialize_clean(best_visual_frame.frame_id)

            if anchor_prov != ContentProvenanceEnum.MANUAL_CORRECTION:
                def _compute_printed_need(lines_to_check: list[str]) -> tuple[set[str], bool, bool, str | None, dict[str, str]]:
                    found_opts: set[str] = set()
                    for l_x in lines_to_check:
                        m_opt = _MCQ_LINE_RE.match(l_x)
                        if m_opt:
                            found_opts.add((m_opt.group(1) or m_opt.group(3)).lower())
                    span_inc = bool(
                        found_opts
                        and (
                            len(found_opts) < 4
                            or any(
                                chr(code) not in found_opts
                                for code in range(ord("a"), ord(max(found_opts)) + 1)
                            )
                        )
                    )
                    frac_pairs = [m for l_x in lines_to_check for m in re.findall(r"\b(\d{1,3})/(\d{1,3})\b", l_x)]
                    mis_frac = any(
                        re.search(rf"\b{re.escape(n)}[7Il\|]{re.escape(d)}\b", l_x)
                        for n, d in frac_pairs
                        for l_x in lines_to_check
                    ) or any(
                        re.search(r"\b\d+[Il\|]\d+\b", l_x)
                        or re.search(r"\b\d7\d(?=\s*(?:part|भाग|of\b|हिस्सा|/))", l_x, flags=re.IGNORECASE)
                        for l_x in lines_to_check
                    )

                    unit_pat = re.compile(r"^[\(\[]?([a-eA-E])[\)\].]\s*(.+?)/([\u0900-\u097F]{2,})\s*$")
                    found_u: list[tuple[str, str]] = []
                    for l_x in lines_to_check:
                        um = unit_pat.match(l_x.strip())
                        if um:
                            found_u.append((um.group(1).lower(), um.group(3)))
                    if len(found_u) < 2:
                        return found_opts, span_inc, mis_frac, None, {}
                    u_counts = Counter(u for _, u in found_u)
                    mj_u, mj_c = u_counts.most_common(1)[0]
                    if mj_c < 2 or mj_c * 2 <= len(found_u):
                        return found_opts, span_inc, mis_frac, None, {}
                    mins: dict[str, str] = {}
                    for l_u, u_v in found_u:
                        if u_v != mj_u and SequenceMatcher(None, u_v, mj_u).ratio() >= 0.45:
                            mins[l_u] = u_v
                    return found_opts, span_inc, mis_frac, mj_u, mins

                opt_letters_found, expected_span_incomplete, has_misread_frac_token, maj_unit, minority_units = _compute_printed_need(anchor_lines)
                has_uncertain_hindi = any(detect_uncertain_hindi_tokens(ln) for ln in anchor_lines)
                need_printed_pass = bool(
                    len(anchor_lines) < 2
                    or anchor_frame.ocr_confidence < 68.0
                    or (has_misread_frac_token and anchor_frame.ocr_confidence < 75.0)
                    or (bool(minority_units) and anchor_frame.ocr_confidence < 75.0)
                )

                high_conf_ref = anchor_frame.model_copy(
                    update={"ocr_confidence": 92.0, "math_review_required": False, "review_required": False}
                )
                clean_init_bgr = (
                    init_comp.image_bgr
                    if init_comp is not None and init_comp.image_bgr.size > 0
                    else (best_comp.image_bgr if best_comp is not None else None)
                )
                if clean_init_bgr is not None and need_printed_pass:
                    raw_printed = self.composite_service.extract_printed_board_lines(clean_init_bgr)
                    valid_printed = [
                        _clean_line_text(ln)
                        for ln in raw_printed
                        if _clean_line_text(ln)
                        and not _is_unreliable_garbled_ocr_line(_clean_line_text(ln), high_conf_ref)
                    ]
                    if valid_printed:
                        fused = fuse_printed_lines_with_ocr(anchor_lines, valid_printed, manual_corrected=False)
                        anchor_lines = [
                            _clean_line_text(ln)
                            for ln in fused
                            if _clean_line_text(ln)
                            and not _is_unreliable_garbled_ocr_line(_clean_line_text(ln), high_conf_ref)
                        ]
                        opt_letters_found, expected_span_incomplete, has_misread_frac_token, maj_unit, minority_units = _compute_printed_need(anchor_lines)
                    checked_best_printed = False
                    if (
                        best_comp is not None
                        and best_comp.image_bgr.size > 0
                        and best_visual_frame.frame_id != sec_frames[0].frame_id
                        and len(anchor_lines) < 2
                    ):
                        checked_best_printed = True
                        raw_best = self.composite_service.extract_printed_board_lines(best_comp.image_bgr)
                        valid_best = [
                            _clean_line_text(ln)
                            for ln in raw_best
                            if _clean_line_text(ln)
                            and not _is_unreliable_garbled_ocr_line(_clean_line_text(ln), high_conf_ref)
                        ]
                        if valid_best:
                            fused_best = fuse_printed_lines_with_ocr(anchor_lines, valid_best, manual_corrected=False)
                            anchor_lines = [
                                _clean_line_text(ln)
                                for ln in fused_best
                                if _clean_line_text(ln)
                                and not _is_unreliable_garbled_ocr_line(_clean_line_text(ln), high_conf_ref)
                            ]
                            opt_letters_found, expected_span_incomplete, has_misread_frac_token, maj_unit, minority_units = _compute_printed_need(anchor_lines)

                    if (expected_span_incomplete or has_misread_frac_token or minority_units) and len(sec_frames) > 1:
                        n_sec = len(sec_frames)
                        cand_neighbors: list[FrameOCRResult] = []
                        cand_indices = [1, 2, 3, max(1, n_sec // 5), max(1, n_sec // 2), n_sec - 1]
                        for idx_n in cand_indices:
                            if 0 <= idx_n < n_sec:
                                nf = sec_frames[idx_n]
                                if nf.frame_id != sec_frames[0].frame_id and nf not in cand_neighbors:
                                    cand_neighbors.append(nf)
                        if best_visual_frame.frame_id != sec_frames[0].frame_id and best_visual_frame not in cand_neighbors:
                            cand_neighbors.append(best_visual_frame)

                        max_nb = 1
                        empty_nb_streak = 0
                        for nf in cand_neighbors[:max_nb]:
                            if checked_best_printed and nf.frame_id == best_visual_frame.frame_id:
                                continue
                            still_missing = bool(
                                opt_letters_found
                                and (
                                    len(opt_letters_found) < 4
                                    or any(
                                        chr(code) not in opt_letters_found
                                        for code in range(ord("a"), ord(max(opt_letters_found)) + 1)
                                    )
                                )
                            )
                            if not still_missing and not has_misread_frac_token and not minority_units:
                                break
                            ncomp = _materialize_clean(nf.frame_id)
                            if ncomp is None or ncomp.image_bgr.size == 0:
                                continue
                            nb_raw = self.composite_service.extract_printed_board_lines(ncomp.image_bgr)
                            nb_valid = [
                                _clean_line_text(ln)
                                for ln in nb_raw
                                if _clean_line_text(ln)
                                and not _is_unreliable_garbled_ocr_line(_clean_line_text(ln), high_conf_ref)
                            ]
                            if not nb_valid:
                                empty_nb_streak += 1
                                if empty_nb_streak >= 2:
                                    break
                                continue
                            empty_nb_streak = 0

                            # Recover missing MCQ option letters & clean minority Hindi unit variances from clean neighbor frame
                            recovered_any = False
                            for nb_ln in nb_valid:
                                mm = _MCQ_LINE_RE.match(nb_ln)
                                if mm:
                                    ltr = (mm.group(1) or mm.group(3)).lower()
                                    if ltr not in opt_letters_found:
                                        anchor_lines.append(nb_ln)
                                        opt_letters_found.add(ltr)
                                        recovered_any = True
                                    else:
                                        # Upgrade existing option line if neighbor fixes stray bracket OR resolves minority bilingual unit via clean sibling consensus
                                        for existing_i, ex_ln in enumerate(anchor_lines):
                                            em = _MCQ_LINE_RE.match(ex_ln)
                                            if em and (em.group(1) or em.group(3)).lower() == ltr:
                                                bracket_fix = bool(
                                                    re.search(r"[\)\]][/\\]", ex_ln)
                                                    and not re.search(r"[\)\]][/\\]", nb_ln)
                                                )
                                                unit_fix = bool(
                                                    maj_unit
                                                    and ltr in minority_units
                                                    and nb_ln.strip().endswith(f"/{maj_unit}")
                                                    and SequenceMatcher(
                                                        None,
                                                        ex_ln.rsplit("/", 1)[0].strip().lower(),
                                                        nb_ln.rsplit("/", 1)[0].strip().lower(),
                                                    ).ratio() >= 0.85
                                                )
                                                if bracket_fix or unit_fix:
                                                    anchor_lines[existing_i] = nb_ln
                                                    recovered_any = True
                                                break
                            if recovered_any:
                                _, _, _, maj_unit, minority_units = _compute_printed_need(anchor_lines)

                            # Recover clean X/Y fraction token in stem using neighbor evidence (or verified block fraction)
                            if has_misread_frac_token:
                                nb_fracs = [m for ln in nb_valid for m in re.findall(r"\b(\d{1,3})/(\d{1,3})\b", ln)]
                                frac_in_block = [m for ln in anchor_lines for m in re.findall(r"\b(\d{1,3})/(\d{1,3})\b", ln)]
                                evidence_fracs = nb_fracs + frac_in_block
                                for ln_i, aln in enumerate(anchor_lines):
                                    for num, den in evidence_fracs:
                                        updated_ln = re.sub(
                                            rf"\b{re.escape(num)}[7Il\|]{re.escape(den)}\b",
                                            f"{num}/{den}",
                                            aln,
                                        )
                                        if updated_ln != aln:
                                            anchor_lines[ln_i] = updated_ln
                                            recovered_any = True
                                            has_misread_frac_token = False
                            if recovered_any:
                                recovery_donor_frames.add(nf.frame_id)

                        # Keep MCQ options cleanly grouped & sorted after non-MCQ stem lines
                        non_mcq = [ln for ln in anchor_lines if not _MCQ_LINE_RE.match(ln)]
                        mcq_lns = [ln for ln in anchor_lines if _MCQ_LINE_RE.match(ln)]
                        mcq_lns.sort(
                            key=lambda s: ((_MCQ_LINE_RE.match(s).group(1) or _MCQ_LINE_RE.match(s).group(3)).lower())  # type: ignore[union-attr]
                        )
                        anchor_lines = non_mcq + mcq_lns

                    if anchor_prov != ContentProvenanceEnum.MANUAL_CORRECTION and any(
                        contains_devanagari(ln) for ln in anchor_lines
                    ):
                        sec_ref_texts = [
                            (f.validated_text or f.raw_text or "")
                            for f in sec_frames
                            if f.frame_id != anchor_frame.frame_id
                        ]
                        anchor_lines = [
                            heal_broken_hindi_spaces_from_reference(ln, sec_ref_texts)
                            for ln in anchor_lines
                        ]

                for comp_obj in clean_comps.values():
                    if comp_obj is not None and getattr(comp_obj, "donor_frame_ids", None):
                        composite_donor_frames.update(comp_obj.donor_frame_ids)

            sec_emitted_lines: list[str] = []
            sec_blocks: list[ReconstructedBoardBlockSchema] = []
            sec_first = sec_frames[0]
            sec_last = sec_frames[-1]
            sec_change_type = (
                BoardStateChangeTypeEnum.INITIAL_BOARD
                if sec_idx == 0
                else BoardStateChangeTypeEnum.SCENE_TRANSITION
            )
            emitted_visual_frames: set[str] = set()

            # Use clearer visual frame when text anchor (e.g. manual edit on early frame) is heavily occluded
            anchor_occ = float(anchor_frame.board_detection.occlusion_ratio or 0.0)
            best_vis_occ = float(best_visual_frame.board_detection.occlusion_ratio or 0.0)
            preferred_visual = (
                best_visual_frame
                if (best_vis_occ + 0.04 < anchor_occ or (anchor_frame.board_detection.teacher_obscured_flag and not best_visual_frame.board_detection.teacher_obscured_flag))
                else anchor_frame
            )

            if anchor_lines:
                grouped = _group_typed_blocks(anchor_lines, anchor_frame.math_detected)
                for g_idx, (btype, chunk_text) in enumerate(grouped):
                    needs_fallback = (
                        anchor_prov != ContentProvenanceEnum.MANUAL_CORRECTION
                        and (
                            btype in (NoteBlockTypeEnum.MATHEMATICAL_EQUATION, NoteBlockTypeEnum.HANDWRITTEN_CALCULATION)
                            or (
                                anchor_frame.review_required
                                and btype not in (NoteBlockTypeEnum.QUESTION, NoteBlockTypeEnum.MCQ_OPTIONS)
                            )
                        )
                    )
                    img_type = None
                    img_url = None
                    if needs_fallback:
                        img_type, img_url = self._select_block_image_ref(
                            safe_vid, preferred_visual, btype, has_text=True
                        )

                    src_frame_for_blk = preferred_visual if ((needs_fallback and img_url) or preferred_visual != anchor_frame) else anchor_frame
                    blk_comp = _materialize_clean(src_frame_for_blk.frame_id) if img_url else None
                    blk_review_reasons = list(anchor_frame.review_reasons)
                    blk_review_status = "review_required" if anchor_frame.review_required else "approved"
                    if blk_comp is not None and blk_comp.needs_review:
                        blk_review_status = "review_required"
                        msg = "Residual foreground/teacher obstruction could not be recovered from neighboring frames."
                        if msg not in blk_review_reasons:
                            blk_review_reasons.append(msg)
                    if btype == NoteBlockTypeEnum.MCQ_OPTIONS and recovery_donor_frames:
                        rec_note = f"Recovered missing MCQ option(s) via clean/highlight-aware frames ({', '.join(sorted(recovery_donor_frames))}); verify against board."
                        if rec_note not in blk_review_reasons:
                            blk_review_reasons.append(rec_note)
                    if anchor_prov != ContentProvenanceEnum.MANUAL_CORRECTION:
                        suspect_hi = detect_uncertain_hindi_tokens(chunk_text)
                        if suspect_hi:
                            blk_review_status = "review_required"
                            hi_note = f"Uncertain Devanagari word formatting ({', '.join(suspect_hi[:3])}); verify against board."
                            if hi_note not in blk_review_reasons:
                                blk_review_reasons.append(hi_note)
                    blk = ReconstructedBoardBlockSchema(
                        block_id=f"blk_{len(blocks) + len(sec_blocks) + 1:04d}_{uuid4().hex[:6]}",
                        project_id=effective_project_id,
                        video_id=safe_vid,
                        source_type=project_ctx["source_type"],
                        sequence_number=len(blocks) + len(sec_blocks) + 1,
                        block_type=btype,
                        state_change_type=sec_change_type if g_idx == 0 else BoardStateChangeTypeEnum.NEW_ADDITION,
                        content_provenance=anchor_prov,
                        source_frame_id=src_frame_for_blk.frame_id,
                        related_frame_ids=[f.frame_id for f in sec_frames[:15]],
                        timestamp_seconds=sec_first.timestamp_seconds,
                        formatted_timestamp=sec_first.formatted_timestamp,
                        end_timestamp_seconds=sec_last.timestamp_seconds,
                        end_formatted_timestamp=sec_last.formatted_timestamp,
                        board_region=src_frame_for_blk.board_detection.board_region,
                        surface_type=src_frame_for_blk.board_detection.surface_type.value,
                        text_content=chunk_text,
                        raw_text_snapshot=anchor_frame.raw_text,
                        image_ref_type=img_type,
                        image_url=img_url,
                        fallback_image_url=preferred_visual.original_image_url,
                        ocr_confidence=round(float(anchor_frame.ocr_confidence), 2),
                        manual_correction_status="corrected" if anchor_prov == ContentProvenanceEnum.MANUAL_CORRECTION else "unmodified",
                        correction_note=anchor_frame.correction_note if anchor_prov == ContentProvenanceEnum.MANUAL_CORRECTION else None,
                        review_status=blk_review_status,
                        review_reasons=blk_review_reasons,
                        erasure_preserved=(sec_idx > 0 and g_idx == 0),
                        math_detected=(
                            btype in (NoteBlockTypeEnum.MATHEMATICAL_EQUATION, NoteBlockTypeEnum.HANDWRITTEN_CALCULATION, NoteBlockTypeEnum.FORMULA)
                            or _is_genuine_math_expression(chunk_text)
                        ),
                        reconstruction_version=self.settings.notes_reconstruction_version,
                    )
                    sec_blocks.append(blk)
                    if img_url:
                        emitted_visual_frames.add(src_frame_for_blk.frame_id)
                sec_emitted_lines.extend(anchor_lines)

            section_has_question = any(b.block_type == NoteBlockTypeEnum.QUESTION for b in sec_blocks)

            # 2. Walk chronologically inside this section to extract genuine new text steps,
            #    manual corrections, occlusion recoveries, and failed-frame unresolved states.
            last_visual_sig = self._compute_board_crop_signature(preferred_visual, safe_vid, extraction_run_id)
            section_sigs: dict[str, np.ndarray | None] = {}
            sec_tok_union: set[str] = {
                t
                for el in sec_emitted_lines
                for t in re.findall(r"[A-Za-z0-9\u0900-\u097F]{2,}", el.lower())
            }
            seen_eff_lines_in_sec: set[tuple] = set()

            for f in sec_frames:
                processed_counter += 1
                if cancel_check and cancel_check():
                    raise InterruptedError("Reconstruction cancelled by user.")
                if progress_callback:
                    progress_callback(
                        processed_counter,
                        total_input,
                        f"Reconstructing section {sec_idx + 1}/{len(sections)} ({processed_counter}/{total_input})",
                    )

                _, prov = self._effective_text_and_provenance(f)
                cand_lines = _get_clean_lines(f)
                f_occ_ratio = float(f.board_detection.occlusion_ratio or 0.0)
                is_occluded = f.board_detection.teacher_obscured_flag and f_occ_ratio >= 0.05
                is_verified_recovery = (
                    f.recovered_from_frame_id is not None
                    and not f.math_review_required
                    and f.ocr_confidence >= 80.0
                )

                cand_sec_key = (tuple(cand_lines), is_occluded, bool(f.recovered_from_frame_id), bool(f.math_review_required), round(float(f.ocr_confidence), 0) >= 88.0)
                skip_dup_cand = (
                    prov != ContentProvenanceEnum.MANUAL_CORRECTION
                    and bool(cand_lines)
                    and cand_sec_key in seen_eff_lines_in_sec
                )
                if not skip_dup_cand and prov != ContentProvenanceEnum.MANUAL_CORRECTION and cand_lines:
                    seen_eff_lines_in_sec.add(cand_sec_key)
                has_sec_bullets = len(sec_emitted_lines) >= 6 and any(el.startswith("• ") for el in sec_emitted_lines)

                new_lines: list[str] = []
                for ln in ([] if skip_dup_cand else cand_lines):
                    if not _is_meaningful_addition(ln, f):
                        continue
                    if _is_covered_by_existing_lines(ln, sec_emitted_lines + new_lines):
                        continue
                    if has_sec_bullets:
                        cand_toks = re.findall(r"[A-Za-z0-9\u0900-\u097F]{2,}", ln.lower())
                        if cand_toks:
                            thresh_cov = 0.25 if (not ln.lstrip().startswith("• ") and not _is_genuine_math_expression(ln)) else 0.50
                            if (sum(1 for t in cand_toks if t in sec_tok_union) / float(len(cand_toks))) >= thresh_cov:
                                continue
                    if section_has_question and _QUESTION_START_RE.match(ln) and prov != ContentProvenanceEnum.MANUAL_CORRECTION:
                        continue
                    if is_occluded and prov != ContentProvenanceEnum.MANUAL_CORRECTION and not is_verified_recovery:
                        # Skip noisy/occluded additions when unobscured frames exist in the section
                        if has_clear_frame:
                            continue
                        # Even without fully clear frames, require high-confidence clean text
                        if f.ocr_confidence < 88.0 or f.math_review_required:
                            continue
                    if is_occluded and is_verified_recovery and not _is_genuine_math_expression(ln):
                        # Do not emit noisy prose/MCQ echoes from occluded frames if clear frames exist
                        if has_clear_frame:
                            continue

                    has_strong_signal = (
                        prov == ContentProvenanceEnum.MANUAL_CORRECTION
                        or is_verified_recovery
                        or (
                            not is_occluded
                            and _is_genuine_math_expression(ln)
                            and f.ocr_confidence >= 74.0
                        )
                        or (
                            not is_occluded
                            and not f.math_review_required
                            and f.ocr_confidence >= 80.0
                            and len(ln) >= 6
                        )
                    )
                    if has_strong_signal:
                        new_lines.append(ln)

                if new_lines:
                    grouped_new = _group_typed_blocks(new_lines, f.math_detected)
                    for btype, chunk_text in grouped_new:
                        if section_has_question and btype == NoteBlockTypeEnum.QUESTION and prov != ContentProvenanceEnum.MANUAL_CORRECTION:
                            continue
                        change_ev = (
                            BoardStateChangeTypeEnum.CORRECTED_WRITING
                            if prov == ContentProvenanceEnum.MANUAL_CORRECTION
                            else BoardStateChangeTypeEnum.OCCLUSION_RECOVERED
                            if f.recovered_from_frame_id
                            else BoardStateChangeTypeEnum.NEW_ADDITION
                        )
                        img_type = None
                        img_url = None
                        if f.processing_status == FrameOCRStatusEnum.FAILED:
                            img_type = "original_frame"
                            img_url = f.original_image_url
                        elif f.equation_crop_url and (
                            btype in (NoteBlockTypeEnum.MATHEMATICAL_EQUATION, NoteBlockTypeEnum.HANDWRITTEN_CALCULATION)
                            or f.math_review_required
                        ):
                            vis_src = best_visual_frame if is_occluded else f
                            img_type, img_url = self._select_block_image_ref(
                                safe_vid, vis_src, btype, has_text=True
                            )

                        vis_src_blk = best_visual_frame if (img_url and is_occluded) else f
                        sec_blocks.append(
                            ReconstructedBoardBlockSchema(
                                block_id=f"blk_{len(blocks) + len(sec_blocks) + 1:04d}_{uuid4().hex[:6]}",
                                project_id=effective_project_id,
                                video_id=safe_vid,
                                source_type=project_ctx["source_type"],
                                sequence_number=len(blocks) + len(sec_blocks) + 1,
                                block_type=btype,
                                state_change_type=change_ev,
                                content_provenance=prov,
                                source_frame_id=vis_src_blk.frame_id,
                                related_frame_ids=[f.frame_id],
                                timestamp_seconds=f.timestamp_seconds,
                                formatted_timestamp=f.formatted_timestamp,
                                board_region=vis_src_blk.board_detection.board_region,
                                surface_type=vis_src_blk.board_detection.surface_type.value,
                                text_content=chunk_text,
                                raw_text_snapshot=f.raw_text,
                                image_ref_type=img_type,
                                image_url=img_url,
                                fallback_image_url=vis_src_blk.original_image_url,
                                ocr_confidence=round(float(f.ocr_confidence), 2),
                                manual_correction_status="corrected" if prov == ContentProvenanceEnum.MANUAL_CORRECTION else "unmodified",
                                correction_note=f.correction_note if prov == ContentProvenanceEnum.MANUAL_CORRECTION else None,
                                review_status="review_required" if f.review_required else "approved",
                                review_reasons=list(f.review_reasons),
                                erasure_preserved=False,
                                math_detected=(
                                    btype in (NoteBlockTypeEnum.MATHEMATICAL_EQUATION, NoteBlockTypeEnum.HANDWRITTEN_CALCULATION, NoteBlockTypeEnum.FORMULA)
                                    or _is_genuine_math_expression(chunk_text)
                                ),
                                reconstruction_version=self.settings.notes_reconstruction_version,
                            )
                        )
                        if btype == NoteBlockTypeEnum.QUESTION:
                            section_has_question = True
                        if img_url:
                            emitted_visual_frames.add(vis_src_blk.frame_id)
                    sec_emitted_lines.extend(new_lines)
                    for el_n in new_lines:
                        sec_tok_union.update(re.findall(r"[A-Za-z0-9\u0900-\u097F]{2,}", el_n.lower()))
                else:
                    deduplicated_count += 1

                if f.processing_status == FrameOCRStatusEnum.FAILED and not sec_emitted_lines:
                    sec_blocks.append(
                        ReconstructedBoardBlockSchema(
                            block_id=f"blk_{len(blocks) + len(sec_blocks) + 1:04d}_{uuid4().hex[:6]}",
                            project_id=effective_project_id,
                            video_id=safe_vid,
                            source_type=project_ctx["source_type"],
                            sequence_number=len(blocks) + len(sec_blocks) + 1,
                            block_type=NoteBlockTypeEnum.UNRESOLVED_CONTENT,
                            state_change_type=BoardStateChangeTypeEnum.UNRESOLVED,
                            content_provenance=ContentProvenanceEnum.UNRESOLVED_CONTENT,
                            source_frame_id=f.frame_id,
                            related_frame_ids=[f.frame_id],
                            timestamp_seconds=f.timestamp_seconds,
                            formatted_timestamp=f.formatted_timestamp,
                            board_region=f.board_detection.board_region,
                            surface_type=f.board_detection.surface_type.value,
                            text_content="",
                            raw_text_snapshot=f.raw_text,
                            image_ref_type="original_frame",
                            image_url=f.original_image_url,
                            fallback_image_url=f.original_image_url,
                            ocr_confidence=round(float(f.ocr_confidence), 2),
                            manual_correction_status="unmodified",
                            review_status="unresolved",
                            review_reasons=list(f.review_reasons or ["OCR failed on source frame."]),
                            erasure_preserved=False,
                            math_detected=f.math_detected,
                            reconstruction_version=self.settings.notes_reconstruction_version,
                        )
                    )

            # 3. Capture cleanest unobscured visual/handwritten calculation milestones + pre-erasure bursts
            min_occ_in_sec = min(float(f.board_detection.occlusion_ratio or 0.0) for f in sec_frames)
            visual_candidates = [
                f
                for f in sec_frames
                if (f.equation_crop_url or f.processed_image_url or f.math_detected or not sec_blocks)
                and (
                    self._is_clear_frame(f)
                    if has_clear_frame
                    else f.frame_id == best_visual_frame.frame_id
                )
            ]
            section_has_real_math = section_has_question or any(
                b.block_type in (
                    NoteBlockTypeEnum.MATHEMATICAL_EQUATION,
                    NoteBlockTypeEnum.HANDWRITTEN_CALCULATION,
                    NoteBlockTypeEnum.FORMULA,
                )
                for b in sec_blocks
            )
            base_vis_bgr = (
                init_comp.image_bgr
                if init_comp is not None and init_comp.image_bgr.size > 0
                else (best_comp.image_bgr if best_comp is not None else None)
            )
            end_vis_bgr = (
                best_comp.image_bgr
                if best_comp is not None and best_comp.image_bgr.size > 0
                else None
            )

            pre_erasure_bursts: list[FrameOCRResult] = []
            math_earlier_stages: list[FrameOCRResult] = []
            if section_has_real_math:
                math_earlier_stages = self._detect_math_solution_stages(
                    sec_frames=sec_frames,
                    safe_vid=safe_vid,
                    extraction_run_id=extraction_run_id,
                    base_q_bgr=base_vis_bgr,
                    end_bgr=end_vis_bgr,
                    end_frame=best_visual_frame,
                    video_empty_bg=video_empty_bg,
                    crop_cache=sec_crop_cache,
                )
            else:
                pre_erasure_bursts = self._detect_pre_erasure_milestones(
                    sec_frames=sec_frames,
                    safe_vid=safe_vid,
                    extraction_run_id=extraction_run_id,
                    base_bgr=base_vis_bgr,
                    end_frame=best_visual_frame,
                    crop_cache=sec_crop_cache,
                )

            milestone_frames: list[FrameOCRResult] = []
            seen_milestone_ids: set[str] = set()
            consolidated_rel_by_id: dict[str, tuple[list[str], float]] = {}

            init_vis_frame = sec_frames[0] if self._is_clear_frame(sec_frames[0]) else anchor_frame
            if pre_erasure_bursts:
                if init_vis_frame.frame_id not in emitted_visual_frames:
                    milestone_frames.append(init_vis_frame)
                    seen_milestone_ids.add(init_vis_frame.frame_id)

                # Consolidate compatible non-conflicting slide annotations onto minimal clean board snapshot(s)
                ann_pairs: list[tuple[str, np.ndarray]] = []
                frame_by_id_sec = {r.frame_id: r for r in sec_frames}
                for bf in pre_erasure_bursts:
                    bcomp = _materialize_clean(bf.frame_id)
                    if bcomp is not None and bcomp.image_bgr.size > 0:
                        ann_pairs.append((bf.frame_id, bcomp.image_bgr))
                if base_vis_bgr is not None and ann_pairs:
                    consolidated_groups = self.composite_service.consolidate_compatible_annotations(
                        base_vis_bgr, ann_pairs
                    )
                else:
                    consolidated_groups = []

                if consolidated_groups:
                    for canvas_bgr, donor_fids in consolidated_groups:
                        rep_fid = donor_fids[-1]
                        rep_frame = frame_by_id_sec.get(rep_fid)
                        if rep_frame is None or rep_fid in emitted_visual_frames or rep_fid in seen_milestone_ids:
                            continue
                        try:
                            out_clean = self.notes_storage.clean_board_path(safe_vid, rep_fid, create=True)
                            cv2.imwrite(str(out_clean), canvas_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 86])
                        except Exception:
                            pass
                        milestone_frames.append(rep_frame)
                        seen_milestone_ids.add(rep_fid)
                        end_ts = max(
                            frame_by_id_sec[dfid].timestamp_seconds
                            for dfid in donor_fids
                            if dfid in frame_by_id_sec
                        )
                        consolidated_rel_by_id[rep_fid] = (donor_fids, end_ts)
                        consolidated_donor_frames.update(dfid for dfid in donor_fids if dfid != rep_fid)
                else:
                    for bf in pre_erasure_bursts:
                        if bf.frame_id not in emitted_visual_frames and bf.frame_id not in seen_milestone_ids:
                            milestone_frames.append(bf)
                            seen_milestone_ids.add(bf.frame_id)

            for msf in math_earlier_stages:
                if msf.frame_id not in emitted_visual_frames and msf.frame_id not in seen_milestone_ids:
                    _materialize_clean(msf.frame_id)
                    milestone_frames.append(msf)
                    seen_milestone_ids.add(msf.frame_id)

            if visual_candidates and not math_earlier_stages and not pre_erasure_bursts:
                last_milestone_sig = last_visual_sig
                for vf in visual_candidates:
                    if vf.frame_id == best_visual_frame.frame_id or vf.frame_id in seen_milestone_ids or vf.frame_id == sec_frames[0].frame_id:
                        continue
                    sig = section_sigs.get(vf.frame_id)
                    if sig is None:
                        sig = self._compute_board_crop_signature(vf, safe_vid, extraction_run_id)
                        section_sigs[vf.frame_id] = sig
                    delta = self._visual_delta(sig, last_milestone_sig)
                    if delta >= 0.11 and abs(best_visual_frame.timestamp_seconds - vf.timestamp_seconds) >= 12.0 and (
                        not milestone_frames
                        or (vf.timestamp_seconds - milestone_frames[-1].timestamp_seconds) >= 12.0
                    ):
                        milestone_frames.append(vf)
                        seen_milestone_ids.add(vf.frame_id)
                        last_milestone_sig = sig

            # Avoid emitting a trailing end-of-section duplicate of the clean initial board when no new state remains at section end
            best_sig = section_sigs.get(best_visual_frame.frame_id)
            if best_sig is None:
                best_sig = self._compute_board_crop_signature(best_visual_frame, safe_vid, extraction_run_id)
                section_sigs[best_visual_frame.frame_id] = best_sig
            anchor_sig = section_sigs.get(anchor_frame.frame_id)
            if anchor_sig is None:
                anchor_sig = self._compute_board_crop_signature(anchor_frame, safe_vid, extraction_run_id)
                section_sigs[anchor_frame.frame_id] = anchor_sig
            is_end_dup_of_initial = bool(
                pre_erasure_bursts
                and best_visual_frame.frame_id != anchor_frame.frame_id
                and self._visual_delta(best_sig, anchor_sig) < 0.025
            )
            if (
                best_visual_frame.frame_id not in emitted_visual_frames
                and best_visual_frame.frame_id not in seen_milestone_ids
                and not is_end_dup_of_initial
            ):
                milestone_frames.append(best_visual_frame)
                seen_milestone_ids.add(best_visual_frame.frame_id)

            milestone_frames.sort(key=lambda r: (r.timestamp_seconds, r.sequence_number))

            math_stage_ids = {ms.frame_id for ms in math_earlier_stages}
            if milestone_frames:
                for m_idx, mf in enumerate(milestone_frames):
                    if mf.frame_id in emitted_visual_frames:
                        continue
                    # Preserve consolidated canvas untouched when mf.frame_id was materialized via consolidate_compatible_annotations
                    if mf.frame_id in consolidated_rel_by_id:
                        mf_comp = None
                    else:
                        mf_comp = _materialize_clean(mf.frame_id)
                    is_pre_erasure_burst = (mf in pre_erasure_bursts) or (mf.frame_id in math_stage_ids) or (mf.frame_id in consolidated_rel_by_id)
                    mf_review_status = "review_required" if mf.review_required else "approved"
                    mf_review_reasons = list(mf.review_reasons)
                    if mf_comp is not None and mf_comp.needs_review:
                        mf_review_status = "review_required"
                        msg = "Residual foreground/teacher obstruction could not be recovered from neighboring frames."
                        if msg not in mf_review_reasons:
                            mf_review_reasons.append(msg)
                    is_final_pre_erasure = (m_idx == len(milestone_frames) - 1) and (not pre_erasure_bursts)
                    mf_has_real_math = any(_is_genuine_math_expression(ln) for ln in self._clean_frame_lines(mf))
                    btype = (
                        NoteBlockTypeEnum.HANDWRITTEN_CALCULATION
                        if (section_has_real_math or mf_has_real_math) and (mf.math_detected or mf.equation_crop_url or mf.frame_id in math_stage_ids)
                        else NoteBlockTypeEnum.BOARD_SNAPSHOT
                    )
                    img_type, img_url = self._select_block_image_ref(
                        safe_vid, mf, btype, has_text=False
                    )
                    state_chg = (
                        sec_change_type
                        if (m_idx == 0 and mf.frame_id == init_vis_frame.frame_id)
                        else (
                            BoardStateChangeTypeEnum.PRE_ERASURE_PRESERVED
                            if (is_pre_erasure_burst or (is_final_pre_erasure and len(sections) > 1))
                            else BoardStateChangeTypeEnum.NEW_ADDITION
                        )
                    )
                    cons_info = consolidated_rel_by_id.get(mf.frame_id)
                    rel_ids = list(cons_info[0]) if cons_info else [mf.frame_id]
                    end_ts_val = cons_info[1] if cons_info else (sec_last.timestamp_seconds if is_final_pre_erasure else None)
                    end_fmt_val = None
                    if end_ts_val is not None:
                        em_m, em_s = divmod(end_ts_val, 60.0)
                        end_fmt_val = sec_last.formatted_timestamp if (is_final_pre_erasure and not cons_info) else f"{int(em_m):02d}:{em_s:06.3f}"
                    sec_blocks.append(
                        ReconstructedBoardBlockSchema(
                            block_id=f"blk_{len(blocks) + len(sec_blocks) + 1:04d}_{uuid4().hex[:6]}",
                            project_id=effective_project_id,
                            video_id=safe_vid,
                            source_type=project_ctx["source_type"],
                            sequence_number=len(blocks) + len(sec_blocks) + 1,
                            block_type=btype,
                            state_change_type=state_chg,
                            content_provenance=ContentProvenanceEnum.BOARD_IMAGE_FALLBACK,
                            source_frame_id=mf.frame_id,
                            related_frame_ids=rel_ids,
                            timestamp_seconds=mf.timestamp_seconds,
                            formatted_timestamp=mf.formatted_timestamp,
                            end_timestamp_seconds=end_ts_val,
                            end_formatted_timestamp=end_fmt_val,
                            board_region=mf.board_detection.board_region,
                            surface_type=mf.board_detection.surface_type.value,
                            text_content="",
                            raw_text_snapshot=mf.raw_text,
                            image_ref_type=img_type,
                            image_url=img_url,
                            fallback_image_url=mf.original_image_url,
                            ocr_confidence=round(float(mf.ocr_confidence), 2),
                            manual_correction_status="unmodified",
                            review_status=mf_review_status,
                            review_reasons=mf_review_reasons,
                            erasure_preserved=is_pre_erasure_burst or (is_final_pre_erasure and (sec_idx < len(sections) - 1 or len(sections) > 1)),
                            math_detected=(btype == NoteBlockTypeEnum.HANDWRITTEN_CALCULATION),
                            reconstruction_version=self.settings.notes_reconstruction_version,
                        )
                    )
                    emitted_visual_frames.add(mf.frame_id)

            blocks.extend(sec_blocks)

        blocks.sort(key=lambda b: (b.timestamp_seconds, b.sequence_number))
        for seq, b in enumerate(blocks, start=1):
            b.sequence_number = seq

        used_source_frames = {b.source_frame_id for b in blocks if b.source_frame_id}
        for res in ordered_results:
            fid = res.frame_id
            if fid in used_source_frames:
                role = "selected_board_state"
                reason = "Primary board text or visual solution state preserved in reconstructed notes."
                included = True
            elif fid in recovery_donor_frames:
                role = "option_recovery_donor"
                reason = "Contributed missing MCQ option or verified fraction text."
                included = True
            elif fid in consolidated_donor_frames:
                role = "consolidated_annotation_donor"
                reason = "Unique slide annotation strokes preserved cleanly in consolidated board snapshot."
                included = True
            elif fid in composite_donor_frames:
                role = "composite_donor"
                reason = "Supplied clean unobstructed board pixels behind teacher occlusion."
                included = True
            elif res.board_detection.teacher_obscured_flag and float(res.board_detection.occlusion_ratio or 0.0) >= 0.05:
                role = "teacher_only_movement"
                reason = "teacher_obscured_echo_or_teacher_movement"
                included = False
            elif res.processing_status == FrameOCRStatusEnum.FAILED or res.review_required:
                role = "low_quality_recoverable" if res.ocr_confidence >= 50.0 else "unresolved_content_review"
                reason = "low_confidence_or_review_required_state"
                included = False
            else:
                role = "represented_by_equivalent_frame"
                reason = "redundant_duplicate_board_state"
                included = False
            coverage_by_id[fid] = FrameCoverageEntrySchema(
                frame_id=fid,
                sequence_number=res.sequence_number,
                timestamp_seconds=res.timestamp_seconds,
                included=included,
                role=role,
                reason=reason,
            )

        coverage_entries = [coverage_by_id[r.frame_id] for r in ordered_results if r.frame_id in coverage_by_id]
        included_frames_count = sum(1 for c in coverage_entries if c.included)
        excluded_frames_count = len(coverage_entries) - included_frames_count
        try:
            cov_path = self.notes_storage.coverage_report_path(safe_vid)
            cov_path.parent.mkdir(parents=True, exist_ok=True)
            cov_path.write_text(
                json.dumps(
                    {
                        "video_id": safe_vid,
                        "total_frames": len(coverage_entries),
                        "included_frames_count": included_frames_count,
                        "excluded_frames_count": excluded_frames_count,
                        "frames": [c.model_dump(mode="json") for c in coverage_entries],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

        elapsed = round(time.monotonic() - started, 3)
        manual_cnt = sum(1 for b in blocks if b.manual_correction_status == "corrected")
        math_cnt = sum(1 for b in blocks if b.math_detected or b.block_type in (NoteBlockTypeEnum.MATHEMATICAL_EQUATION, NoteBlockTypeEnum.HANDWRITTEN_CALCULATION))
        diag_cnt = sum(1 for b in blocks if b.block_type in (NoteBlockTypeEnum.DIAGRAM, NoteBlockTypeEnum.GRAPH, NoteBlockTypeEnum.TABLE, NoteBlockTypeEnum.BOARD_SNAPSHOT))
        erasure_cnt = sum(1 for b in blocks if b.erasure_preserved)
        occ_cnt = sum(1 for b in blocks if b.state_change_type == BoardStateChangeTypeEnum.OCCLUSION_RECOVERED)
        rev_cnt = sum(1 for b in blocks if b.review_status != "approved")
        unres_cnt = sum(1 for b in blocks if b.review_status == "unresolved")
        avg_conf = round(sum(b.ocr_confidence for b in blocks) / len(blocks), 2) if blocks else 0.0

        summary = ReconstructionSummarySchema(
            project_id=effective_project_id,
            video_id=safe_vid,
            source_type=project_ctx["source_type"],
            extraction_run_id=extraction_run_id,
            ocr_run_id=ocr_run_id,
            source_content_version=content_version,
            reconstruction_version=self.settings.notes_reconstruction_version,
            total_input_frames=total_input,
            deduplicated_frames=deduplicated_count,
            total_blocks=len(blocks),
            manual_correction_blocks=manual_cnt,
            math_equation_blocks=math_cnt,
            diagram_snapshot_blocks=diag_cnt,
            erasure_preserved_blocks=erasure_cnt,
            occlusion_recovered_blocks=occ_cnt,
            review_required_blocks=rev_cnt,
            unresolved_blocks=unres_cnt,
            average_confidence=avg_conf,
            duration_seconds=elapsed,
            generated_at=datetime.now(timezone.utc),
        )

        notes_doc = ReconstructedNotesResponse(
            video_id=safe_vid,
            project_id=effective_project_id,
            project_title=project_ctx["project_title"],
            subject=project_ctx["subject"],
            source_type=project_ctx["source_type"],
            source_attribution=project_ctx["source_attribution"],
            summary=summary,
            blocks=blocks,
            total_blocks=len(blocks),
            review_required_blocks=rev_cnt,
            is_outdated=False,
            included_frames_count=included_frames_count,
            excluded_frames_count=excluded_frames_count,
            frame_coverage_report=coverage_entries,
        )
        self.notes_storage.save_reconstruction(notes_doc)
        return notes_doc
