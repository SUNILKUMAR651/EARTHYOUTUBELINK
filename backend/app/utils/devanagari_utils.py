"""Generalized Devanagari (Hindi) Unicode normalization, evidence-based word recovery,
and uncertain-token detection utilities.

All transformations are rule-based Unicode/structural checks or strictly driven by
corroborating neighboring-frame OCR evidence. No lecture-specific words are hardcoded.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

# Devanagari combining marks / matras / signs (must attach to a preceding base)
_DEVANAGARI_COMBINING_MARKS = (
    "\u0900-\u0903"  # inverted candrabindu, candrabindu, anusvara, visarga
    "\u093A-\u093C"  # vowel signs OE/OOE, nukta
    "\u093E-\u094F"  # dependent vowel signs aa..aw + virama/halant + prishthamatra
    "\u0951-\u0957"  # stress signs + UDATTA/ANUDATTA + vowel signs
    "\u0962-\u0963"  # vowel sign vocalic l/ll
)

_DEVA_CONSONANTS = "\u0915-\u0939\u0958-\u095F"
_DEVA_BASES = f"{_DEVA_CONSONANTS}\u0904-\u0914\u0960-\u0961\u0972-\u097F"

_SPLIT_COMBINING_RE = re.compile(
    rf"([{_DEVA_BASES}\u094D])\s+([{_DEVANAGARI_COMBINING_MARKS}]+)"
)
_PREBASE_I_SWAP_RE = re.compile(
    rf"(^|[\s/(\[\"'‘“\-])\u093F((?:[{_DEVA_CONSONANTS}]\u094D)?[{_DEVA_CONSONANTS}])"
)
# Bare single-consonant + anusvara stub (C + ं, without intermediate matra) split from next syllable
_ANUSVARA_STUB_SPLIT_RE = re.compile(
    rf"(?<![\u0900-\u097F])([{_DEVA_CONSONANTS}]\u0902)\s+([{_DEVA_CONSONANTS}][{_DEVANAGARI_COMBINING_MARKS}]{{0,2}})(?=$|[\s.,?!/)।,:;])"
)
# Bare single-consonant + halant stub (C + ्) split from next consonant
_HALANT_STUB_SPLIT_RE = re.compile(
    rf"(?<![\u0900-\u097F])([{_DEVA_CONSONANTS}]\u094D)\s+([{_DEVA_CONSONANTS}])"
)
# Isolated short-i non-'क' consonant stub (e.g. दि न -> दिन, नि काला -> निकाला); preserves 'कि' ("that")
_SHORT_I_STUB_SPLIT_RE = re.compile(
    r"(?<![\u0900-\u097F])([\u0916-\u0939\u0958-\u095F]\u093F)\s+([\u0915-\u0939\u0958-\u095F])"
)
_UNMATCHED_CLOSE_BEFORE_SLASH_RE = re.compile(
    r"\b([A-Za-z]{2,})([\)\]]+)(/[\u0900-\u097F]+)"
)
_ADJ_DEVA_PAIR_RE = re.compile(r"([\u0900-\u097F]+)\s+([\u0900-\u097F]+)")
_DEVA_WORD_RE = re.compile(r"[\u0900-\u097F]+")
_MIXED_TOKEN_RE = re.compile(r"(?=.*[A-Za-z])(?=.*[\u0900-\u097F])[^\s/]+")
_LEADING_MARK_TOKEN_RE = re.compile(rf"^[{_DEVANAGARI_COMBINING_MARKS}][\u0900-\u097F]*")
_UNCLOSED_STUB_RE = re.compile(rf"^[{_DEVA_CONSONANTS}][\u0902\u093F\u094D]$")


def contains_devanagari(text: str | None) -> bool:
    """Return True if text contains any Unicode Devanagari character."""
    return bool(text and re.search(r"[\u0900-\u097F]", text))


def normalize_devanagari_text(text: str) -> str:
    """
    Apply conservative, structurally valid Devanagari Unicode normalization and
    punctuation cleanup without altering valid Hindi words or educational meaning.
    """
    if not text:
        return ""
    out = unicodedata.normalize("NFC", text)
    if contains_devanagari(out):
        # 1. Reattach space-separated combining matras/signs onto their base glyph
        out = _SPLIT_COMBINING_RE.sub(r"\1\2", out)
        # 2. Repair leading misplaced pre-base short-i matra before initial consonant/conjunct
        out = _PREBASE_I_SWAP_RE.sub("\\1\\2\u093F", out)
        # 3. Rejoin bare C+ं / C+् / non-'कि' C+ि OCR word-split fragments
        out = _ANUSVARA_STUB_SPLIT_RE.sub(r"\1\2", out)
        out = _HALANT_STUB_SPLIT_RE.sub(r"\1\2", out)
        out = _SHORT_I_STUB_SPLIT_RE.sub(r"\1\2", out)

        # 4. Strip unmatched closing ')' or ']' injected between Latin unit & '/Hindi'
        def _clean_unmatched_close(m: re.Match[str]) -> str:
            # Keep genuine paired closing paren when a matching '(' appeared earlier in line
            prefix = out[: m.start()]
            if prefix.count("(") > prefix.count(")") and ")" in m.group(2):
                return m.group(0)
            return f"{m.group(1)}{m.group(3)}"

        out = _UNMATCHED_CLOSE_BEFORE_SLASH_RE.sub(_clean_unmatched_close, out)

    return re.sub(r"[ \t]{2,}", " ", out).strip()


def heal_broken_hindi_spaces_from_reference(
    text: str,
    reference_texts: Iterable[str],
) -> str:
    """
    Merge accidentally split Hindi word pairs (such as 'कि सी' -> 'किसी') strictly when
    the intact joined Devanagari word is corroborated in clean neighboring-frame OCR.
    Never invents or rewrites words absent from source evidence.
    """
    if not text or not contains_devanagari(text):
        return text

    ref_words: set[str] = set()
    for ref in reference_texts:
        if not ref:
            continue
        norm_ref = normalize_devanagari_text(ref)
        for w in _DEVA_WORD_RE.findall(norm_ref):
            if len(w) >= 2:
                ref_words.add(w)

    if not ref_words:
        return text

    current = text
    # At most two passes handle 2-part and 3-part OCR horizontal splits cleanly
    for _ in range(2):
        changed = False

        def _maybe_merge(m: re.Match[str]) -> str:
            nonlocal changed
            w1, w2 = m.group(1), m.group(2)
            # Only consider genuine split fragments where at least one half is short/fragmented
            if min(len(w1), len(w2)) > 4:
                return m.group(0)
            joined = f"{w1}{w2}"
            if joined in ref_words and (
                len(w1) <= 3
                or len(w2) <= 3
                or w1.endswith(("\u0902", "\u093F", "\u094D"))
            ):
                changed = True
                return joined
            return m.group(0)

        current = _ADJ_DEVA_PAIR_RE.sub(_maybe_merge, current)
        if not changed:
            break

    return current


def detect_uncertain_hindi_tokens(text: str) -> list[str]:
    """
    Identify suspicious or structurally broken Devanagari tokens so callers can
    flag them for manual review without modifying unverified educational meaning.
    """
    if not text or not contains_devanagari(text):
        return []

    suspect: list[str] = []
    for raw_tok in text.split():
        for sub_tok in raw_tok.split("/"):
            tok = sub_tok.strip(".,:;!?()[]{}\"'‘’“”।")
            if not tok:
                continue
            if _MIXED_TOKEN_RE.match(tok):
                suspect.append(tok)
            elif _LEADING_MARK_TOKEN_RE.match(tok):
                suspect.append(tok)
            elif _UNCLOSED_STUB_RE.match(tok):
                # Ignore genuine standalone conjunction 'कि'
                if tok != "\u0915\u093F":
                    suspect.append(tok)
    return suspect
