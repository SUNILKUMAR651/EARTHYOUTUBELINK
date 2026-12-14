from difflib import SequenceMatcher
import re
from dataclasses import dataclass

from app.schemas.frame_schema import ExtractedFrameMetadata
from app.schemas.ocr_schema import (
    ExcludedRegionSchema,
    FrameOCRResult,
    FrameOCRStatusEnum,
    OCRReviewCategoryEnum,
    OCRTextBoxSchema,
    RemovedNoiseTokenSchema,
)

SHORT_PRESERVED_WORDS = {
    "a", "an", "as", "at", "be", "by", "do", "go", "he", "hi", "if", "in",
    "is", "it", "me", "my", "no", "of", "on", "or", "so", "to", "up", "us",
    "we", "x", "y", "z", "n", "m", "r", "k", "p", "q", "b", "c", "d",
    "के", "की", "का", "को", "में", "से", "पर", "है", "हैं", "था", "थी",
    "थे", "तो", "और", "या", "एक", "दो", "तीन", "चार", "दिन", "भाग", "हो",
}
MCQ_MARKER_RE = re.compile(r"^\(?[a-dA-D0-9][\.\)]?$")
MATH_TOKEN_RE = re.compile(r"^[\d+\-*/=^%×÷√<>().,]+$|^\d+[a-zA-Z]$|^[a-zA-Z]\^\d+$")
VALID_ALNUM_RE = re.compile(r"[A-Za-z0-9\u0900-\u097F]")


@dataclass
class TokenValidationDecision:
    keep: bool
    reason: str = ""


class OCRNoiseValidationService:
    """
    Phase 5.1 post-OCR spatial, box-level, and temporal noise validator.
    Separates confirmed background/bezel/teacher-interference noise from raw OCR
    into `validated_text` while keeping original `raw_text` untouched for audit.
    Never uses LLMs, paraphrasing, or fabricated text.
    """

    @staticmethod
    def _token_overlaps_exclusions(
        box: OCRTextBoxSchema,
        pw: int,
        ph: int,
        exclusions: list[ExcludedRegionSchema],
        pad: float = 0.025,
    ) -> bool:
        bx0 = box.x / float(max(1, pw))
        by0 = box.y / float(max(1, ph))
        bx1 = (box.x + box.width) / float(max(1, pw))
        by1 = (box.y + box.height) / float(max(1, ph))

        for ex in exclusions:
            if ex.label not in {"teacher_or_ui_occlusion", "teacher_skin_occlusion"}:
                continue
            ex0 = max(0.0, ex.norm_x - pad)
            ey0 = max(0.0, ex.norm_y - pad)
            ex1 = min(1.0, ex.norm_x + ex.norm_width + pad)
            ey1 = min(1.0, ex.norm_y + ex.norm_height + pad)
            if bx1 >= ex0 and bx0 <= ex1 and by1 >= ey0 and by0 <= ey1:
                return True
        return False

    @staticmethod
    def _is_preserved_short_token(word: str) -> bool:
        w = word.strip()
        if not w:
            return False
        if MCQ_MARKER_RE.match(w) or MATH_TOKEN_RE.match(w):
            return True
        if w.lower() in SHORT_PRESERVED_WORDS or w in SHORT_PRESERVED_WORDS:
            return True
        return False

    @staticmethod
    def _neighbor_supports_token(
        word: str,
        neighbor_texts: list[str],
    ) -> bool:
        clean = word.strip().lower()
        if len(clean) <= 1:
            return False
        for nt in neighbor_texts:
            if clean in nt.lower():
                return True
        return False

    @classmethod
    def validate_single_frame(
        cls,
        result: FrameOCRResult,
        neighbor_texts: list[str] | None = None,
    ) -> FrameOCRResult:
        if result.processing_status == FrameOCRStatusEnum.FAILED or not result.raw_text.strip():
            result.validated_text = result.raw_text
            result.validated_ocr_confidence = result.ocr_confidence
            return result

        neighbors = neighbor_texts or []
        pre = result.preprocessing
        pw = pre.processed_width if pre else max(1, result.board_detection.board_region.width)
        ph = pre.processed_height if pre else max(1, result.board_detection.board_region.height)
        exclusions = result.board_detection.exclusion_regions or []

        boxes = result.bounding_boxes
        if not boxes:
            from app.utils.devanagari_utils import normalize_devanagari_text

            result.validated_text = normalize_devanagari_text(result.raw_text)
            result.validated_ocr_confidence = result.ocr_confidence
            return result

        # Group boxes into sequential lines preserving exact Tesseract reading order (even when par_num differs)
        lines_list: list[list[OCRTextBoxSchema]] = []
        prev_bl: tuple[int, int] | None = None
        prev_wn = -1
        for b in boxes:
            bl = (b.block_num, b.line_num)
            if prev_bl is None or bl != prev_bl or b.word_num <= prev_wn:
                lines_list.append([])
            lines_list[-1].append(b)
            prev_bl = bl
            prev_wn = b.word_num

        removed_tokens: list[RemovedNoiseTokenSchema] = []
        kept_lines_boxes: list[list[OCRTextBoxSchema]] = []

        for line_boxes in lines_list:
            surviving_in_line: list[OCRTextBoxSchema] = []

            for b in line_boxes:
                w_txt = b.text.strip()
                nx = round(b.x / float(max(1, pw)), 4)
                ny = round(b.y / float(max(1, ph)), 4)
                nx_end = (b.x + b.width) / float(max(1, pw))
                ny_end = (b.y + b.height) / float(max(1, ph))

                is_preserved_short = cls._is_preserved_short_token(w_txt)
                has_alnum = bool(VALID_ALNUM_RE.search(w_txt))
                in_neighbor = cls._neighbor_supports_token(w_txt, neighbors)
                near_mask = cls._token_overlaps_exclusions(b, pw, ph, exclusions)
                at_perimeter = nx < 0.015 or nx_end > 0.985 or ny < 0.015 or ny_end > 0.945

                in_interior = 0.025 <= nx and nx_end <= 0.96 and 0.02 <= ny and ny_end <= 0.91
                is_genuine_digit_or_op = bool(
                    MCQ_MARKER_RE.match(w_txt)
                    or re.fullmatch(r"\d+(?:\.\d+)?%?", w_txt)
                    or w_txt in {"+", "-", "*", "/", "=", "^", "%", "×", "÷", "√", "<", ">"}
                    or bool(re.fullmatch(r"\d+/\d+", w_txt))
                )
                decision = TokenValidationDecision(keep=True)

                # Never strip genuine interior digits, MCQ options, or standalone math operators
                if in_interior and is_genuine_digit_or_op and (b.confidence >= 5.0 or in_neighbor or near_mask):
                    decision = TokenValidationDecision(True)

                # 1. Pure non-alphanumeric symbol outside math expression at low confidence
                elif not has_alnum and not MATH_TOKEN_RE.match(w_txt):
                    if b.confidence < 70.0 or len(w_txt) <= 2:
                        decision = TokenValidationDecision(False, "non_content_punctuation_artifact")

                # 2. Corner/bezel/bottom-toolbar edge artifact absent in neighbors
                elif at_perimeter and b.confidence < 72.0 and not in_neighbor:
                    if not (MATH_TOKEN_RE.match(w_txt) and b.confidence >= 55.0):
                        decision = TokenValidationDecision(False, "board_perimeter_or_toolbar_artifact")

                # 3. Zero / ultra-low confidence hallucinated word when not supported by neighbors
                elif b.confidence <= 18.0 and not in_neighbor:
                    if not (is_genuine_digit_or_op and in_interior and b.confidence >= 8.0):
                        decision = TokenValidationDecision(False, "ultra_low_confidence_noise")

                # 4. Foreground/teacher occlusion boundary artifact
                elif near_mask and b.confidence < 66.0 and not in_neighbor:
                    if not (is_preserved_short and b.confidence >= 45.0):
                        decision = TokenValidationDecision(False, "teacher_occlusion_boundary_noise")

                if decision.keep:
                    surviving_in_line.append(b)
                else:
                    removed_tokens.append(
                        RemovedNoiseTokenSchema(
                            text=w_txt,
                            reason=decision.reason,
                            confidence=b.confidence,
                            norm_x=min(1.0, max(0.0, nx)),
                            norm_y=min(1.0, max(0.0, ny)),
                        )
                    )

            if not surviving_in_line:
                continue

            # Line-level check: drop purely orphan low-conf gibberish lines (e.g. "Dy / 9 “ce -" or "jew Shea द")
            line_text_tmp = " ".join(x.text.strip() for x in surviving_in_line)
            has_math_expr = bool(re.search(r"(\d+\s*[+\-*/=^%×÷]\s*\d+|\d+/\d+|\^\d+)", line_text_tmp))
            has_mcq = bool(MCQ_MARKER_RE.match(surviving_in_line[0].text.strip()))
            valid_strong_words = [
                x for x in surviving_in_line
                if x.confidence >= 72.0 and len(re.sub(r"[^A-Za-z0-9\u0900-\u097F]", "", x.text)) >= 2
            ]
            line_weights = [max(1, len(x.text.strip())) for x in surviving_in_line]
            line_conf = sum(x.confidence * w for x, w in zip(surviving_in_line, line_weights)) / float(max(1, sum(line_weights)))
            line_y = min(x.y for x in surviving_in_line) / float(max(1, ph))

            is_orphan_garble = (
                not has_math_expr
                and not has_mcq
                and len(valid_strong_words) == 0
                and len(surviving_in_line) <= 4
                and line_conf < 65.0
                and (line_y > 0.45 or any(cls._token_overlaps_exclusions(x, pw, ph, exclusions, pad=0.04) for x in surviving_in_line))
                and not any(cls._neighbor_supports_token(x.text, neighbors) for x in surviving_in_line if len(x.text.strip()) >= 3)
            )

            if is_orphan_garble:
                for x in surviving_in_line:
                    removed_tokens.append(
                        RemovedNoiseTokenSchema(
                            text=x.text.strip(),
                            reason="isolated_low_conf_background_noise",
                            confidence=x.confidence,
                            norm_x=round(min(1.0, max(0.0, x.x / float(max(1, pw)))), 4),
                            norm_y=round(min(1.0, max(0.0, x.y / float(max(1, ph)))), 4),
                        )
                    )
                continue

            kept_lines_boxes.append(surviving_in_line)

        from app.utils.devanagari_utils import normalize_devanagari_text

        validated_lines = [
            normalize_devanagari_text(" ".join(b.text.strip() for b in ln))
            for ln in kept_lines_boxes
        ]
        validated_text = "\n".join(ln for ln in validated_lines if ln).strip()

        kept_flat = [b for ln in kept_lines_boxes for b in ln]
        if kept_flat:
            weights = [max(1, len(b.text.strip())) for b in kept_flat]
            val_conf = round(
                sum(b.confidence * w for b, w in zip(kept_flat, weights)) / float(max(1, sum(weights))),
                2,
            )
        else:
            val_conf = 0.0

        result.validated_text = validated_text
        result.validated_ocr_confidence = val_conf
        result.removed_noise_tokens = removed_tokens
        result.noise_filter_summary = (
            f"Removed {len(removed_tokens)} confirmed noise token(s) while preserving raw_text for audit."
            if removed_tokens
            else "No background noise tokens filtered."
        )
        # Re-evaluate math_review_required on surviving kept tokens so removed stray math noise doesn't cause false alarms
        if result.math_review_required and kept_flat:
            surv_math = [
                b for b in kept_flat
                if not re.fullmatch(r"[A-Za-z\u0900-\u097F]+/[A-Za-z\u0900-\u097F]+", b.text.strip())
                and (
                    b.text.strip() in {"+", "-", "*", "/", "=", "^", "%", "×", "÷", "√"}
                    or b.text.strip().isdigit()
                    or bool(re.search(r"(\d+\s*[+\-*/=^%×÷√]\s*\d*|\d+/\d+|[A-Za-z]\^\d+)", b.text.strip()))
                )
            ]
            low_m = [b for b in surv_math if b.confidence < 68.0]
            low_op = [
                b for b in surv_math
                if (any(op in b.text for op in ("^", "=", "×", "÷", "√")) or bool(re.search(r"\d+/\d+", b.text)))
                and b.confidence < 68.0
            ]
            if len(low_m) < 3 and len(low_op) == 0:
                result.math_review_required = False
                result.review_reasons = [
                    r for r in result.review_reasons if not r.startswith("Mathematical notation")
                ]
        return result

    @classmethod
    def validate_and_refine_sequence(
        cls,
        ordered_results: list[FrameOCRResult],
        frame_meta_map: dict[str, ExtractedFrameMetadata],
        confidence_threshold: float = 80.0,
    ) -> None:
        """
        1. Validate every frame against spatial noise rules + adjacent neighbor corroboration.
        2. Recover temporarily obscured lines (and replace partial smudge lines like corrupted
           question headers) into `validated_text` ONLY when verified by a cleaner nearby frame.
        3. Re-evaluate honest review_required flags so clean validated frames aren't falsely flagged.
        """
        n = len(ordered_results)
        for idx, cur in enumerate(ordered_results):
            nbr_texts: list[str] = []
            for j in range(max(0, idx - 3), min(n, idx + 4)):
                if j == idx:
                    continue
                nbr_texts.append(ordered_results[j].raw_text or "")
            cls.validate_single_frame(cur, neighbor_texts=nbr_texts)

        # Temporal line recovery strictly for genuine teacher-occluded frames without duplicating existing text
        for idx, cur in enumerate(ordered_results):
            if cur.processing_status == FrameOCRStatusEnum.FAILED:
                continue
            cur_conf = cur.validated_ocr_confidence if cur.validated_ocr_confidence is not None else cur.ocr_confidence
            if cur.board_detection.occlusion_ratio < 0.08 and not cur.board_detection.teacher_obscured_flag:
                continue
            cur_lines = [ln.strip() for ln in (cur.validated_text or cur.raw_text or "").splitlines() if ln.strip()]
            if not cur_lines:
                continue

            best_nbr: FrameOCRResult | None = None
            best_score = -1.0
            for j in range(max(0, idx - 4), min(n, idx + 5)):
                if j == idx:
                    continue
                lo, hi = min(idx, j), max(idx, j)
                crossed = any(
                    frame_meta_map.get(ordered_results[k].frame_id) is not None
                    and frame_meta_map[ordered_results[k].frame_id].candidate_event_type.value
                    in {"possible_erasure", "scene_transition"}
                    for k in range(lo + 1, hi + 1)
                )
                if crossed:
                    continue
                nbr = ordered_results[j]
                nbr_conf = nbr.validated_ocr_confidence if nbr.validated_ocr_confidence is not None else nbr.ocr_confidence
                if nbr_conf < max(84.0, cur_conf + 4.0):
                    continue
                if nbr.board_detection.occlusion_ratio >= cur.board_detection.occlusion_ratio:
                    continue
                nbr_lines = [ln.strip() for ln in (nbr.validated_text or nbr.raw_text or "").splitlines() if ln.strip()]
                if not nbr_lines:
                    continue
                # Verify same lecture problem/state via shared printed anchor lines
                shared = sum(
                    1 for cl in cur_lines
                    if any(SequenceMatcher(None, cl, nl).ratio() >= 0.72 for nl in nbr_lines)
                )
                if shared < max(1, int(len(cur_lines) * 0.4)):
                    continue
                sc = nbr_conf + float(shared) * 2.0 - nbr.board_detection.occlusion_ratio * 20.0
                if sc > best_score:
                    best_score = sc
                    best_nbr = nbr

            if best_nbr is not None:
                nbr_lines = [ln.strip() for ln in (best_nbr.validated_text or best_nbr.raw_text or "").splitlines() if ln.strip()]
                cur_full_lower = re.sub(r"\s+", " ", (cur.validated_text or cur.raw_text or "").lower())
                cur_word_set = {w for w in re.findall(r"[a-z0-9\u0900-\u097F]+", cur_full_lower) if len(w) >= 2}
                updated_lines = list(cur_lines)
                added_lines: list[str] = []
                for nl in nbr_lines:
                    nl_words = [w for w in re.findall(r"[a-z0-9\u0900-\u097F]+", nl.lower()) if len(w) >= 2]
                    if len(nl) < 8 or not nl_words:
                        continue
                    covered = sum(1 for w in nl_words if w in cur_word_set)
                    # Only append a missing neighbor line when >60% of its tokens are absent from the entire current frame
                    if (covered / float(len(nl_words))) < 0.40 and all(
                        SequenceMatcher(None, nl, ul).ratio() < 0.65 for ul in updated_lines
                    ):
                        added_lines.append(nl)

                if added_lines:
                    updated_lines.extend(added_lines)
                    cur.validated_text = "\n".join(updated_lines).strip()
                    if not cur.recovered_from_frame_id:
                        cur.recovered_from_frame_id = best_nbr.frame_id
                        cur.recovery_note = (
                            f"Verified {len(added_lines)} occluded line(s) from cleaner neighbor #{best_nbr.sequence_number}."
                        )

            # Recompute duplicate text state cleanly using validated_text
            if idx > 0:
                cur_meta = frame_meta_map.get(cur.frame_id)
                ev = cur_meta.candidate_event_type.value if cur_meta else ""
                if ev not in {"possible_erasure", "scene_transition"}:
                    prev = ordered_results[idx - 1]
                    t1 = re.sub(r"\s+", " ", (prev.validated_text or "").strip())
                    t2 = re.sub(r"\s+", " ", (cur.validated_text or "").strip())
                    if t1 and t2:
                        sim = SequenceMatcher(None, t1, t2).ratio()
                        cur.temporal_similarity_score = round(sim, 3)
                        if sim >= 0.90 and cur.board_detection.surface_type == prev.board_detection.surface_type:
                            cur.is_duplicate_text_state = True
                            cur.duplicate_of_frame_id = prev.duplicate_of_frame_id or prev.frame_id

            # Finalize honest review_required: if validated output achieved >= threshold and isn't unreadable math or severe occlusion, clear false alarms
            val_conf = cur.validated_ocr_confidence if cur.validated_ocr_confidence is not None else cur.ocr_confidence
            if (
                cur.processing_status != FrameOCRStatusEnum.FAILED
                and val_conf >= confidence_threshold
                and not cur.math_review_required
                and cur.board_detection.occlusion_ratio < 0.25
                and cur.review_category != OCRReviewCategoryEnum.SUSPECTED_NON_EDUCATIONAL
            ):
                cur.review_category = OCRReviewCategoryEnum.HIGH_CONFIDENCE_TEXT
                cur.review_required = False
                cur.processing_status = FrameOCRStatusEnum.SUCCESS
                cur.review_reasons = [
                    r for r in cur.review_reasons
                    if not r.startswith("OCR confidence") and not r.startswith("Teacher/UI") and not r.startswith("Board region")
                ]
