import logging
import os
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import cv2
import numpy as np

from app.utils.devanagari_utils import normalize_devanagari_text

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_OPTION_PREFIX_RE = re.compile(r"^[\(\{\[]?\s*[a-eA-E]\s*[\)\}\].]\s*")


@dataclass
class CompositeRecoveryResult:
    """Result of multi-frame board obstruction detection and pixel recovery."""

    image_bgr: np.ndarray
    foreground_ratio: float
    unrecovered_ratio: float
    needs_review: bool
    donor_frame_ids: list[str]


def trim_static_bottom_toolbar(bgr: np.ndarray) -> np.ndarray:
    """
    Trim static bright digital-board whiteboard toolbars at the bottom edge of
    dark-background slides while leaving genuine light-paper boards untouched.
    """
    if bgr.size == 0:
        return bgr
    h, w = bgr.shape[:2]
    if h < 120 or w < 120:
        return bgr
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    center_med = float(np.median(gray[int(h * 0.25):int(h * 0.75), :]))
    if center_med >= 115.0:
        return bgr
    row_p75 = np.percentile(gray, 75, axis=1)
    row_mean = np.mean(gray, axis=1)
    scan_floor = max(int(h * 0.88), h - 38)
    cut_y = h
    for y in range(h - 1, scan_floor - 1, -1):
        if row_p75[y] >= 175.0 or row_mean[y] >= 120.0:
            cut_y = y
        elif cut_y < h and (h - cut_y) >= 4:
            break
    trimmed_rows = h - cut_y
    if 4 <= trimmed_rows <= 38 and cut_y >= int(h * 0.88):
        return bgr[:max(16, cut_y - 2), :]
    return bgr


class BoardCompositeService:
    """
    Phase 6.2 board-only image recovery and high-precision printed/math OCR service.

    Combines temporal board background estimation, skin/border-anchored foreground
    segmentation, clean donor compositing, and stacked-fraction / bilingual line OCR.
    Never fabricates or hallucinates unreadable content.
    """

    def __init__(self, tesseract_path: Optional[str] = None) -> None:
        self.tesseract_path = tesseract_path

    def _tesseract_available(self) -> bool:
        if pytesseract is None:
            return False
        if self.tesseract_path and os.path.exists(self.tesseract_path):
            pytesseract.pytesseract.tesseract_cmd = self.tesseract_path
            return True
        return False

    @staticmethod
    def load_cropped_board(frame_path: Path, board_region: Optional[dict]) -> Optional[np.ndarray]:
        """Read an original frame from disk and extract its board region if present."""
        if not frame_path.exists():
            return None
        bgr = cv2.imread(str(frame_path))
        if bgr is None or bgr.size == 0:
            return None
        h, w = bgr.shape[:2]
        if isinstance(board_region, dict) and {"x", "y", "width", "height"} <= board_region.keys():
            x1 = max(0, int(board_region["x"]))
            y1 = max(0, int(board_region["y"]))
            x2 = min(w, x1 + max(1, int(board_region["width"])))
            y2 = min(h, y1 + max(1, int(board_region["height"])))
            if x2 - x1 >= 24 and y2 - y1 >= 24:
                bgr = bgr[y1:y2, x1:x2]
        return trim_static_bottom_toolbar(bgr)

    @staticmethod
    def detect_pip_overlay_mask(
        target_bgr: np.ndarray,
        sample_bgrs: Optional[list[np.ndarray]] = None,
    ) -> tuple[np.ndarray, bool]:
        """
        Detect stationary or corner-inset picture-in-picture (PiP) teacher webcam boxes
        containing skin/person/room textures on top of a uniform board/slide canvas.

        Uses vignette-immune chroma blocks, temporal motion (when sample_bgrs provided),
        skin tone anchors, and local card-interior expansion bounded by clean board margins.
        Returns (uint8 binary mask of PiP region, bool whether any chalk/board text borders overlapped).
        """
        h, w = target_bgr.shape[:2]
        mask_out = np.zeros((h, w), dtype=np.uint8)
        if h < 80 or w < 120:
            return mask_out, False

        frames = sample_bgrs if (sample_bgrs and len(sample_bgrs) >= 2) else [target_bgr]
        open_chroma_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
        open_motion_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
        skin_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))

        chroma_stack = []
        skin_stack = []
        gray_stack = []
        for im in frames[:10]:
            if im.shape[:2] != (h, w):
                im = cv2.resize(im, (w, h), interpolation=cv2.INTER_AREA)
            im_i16 = im.astype(np.int16)
            chr_map = (np.max(im_i16, axis=2) - np.min(im_i16, axis=2)) > 10
            chroma_stack.append(cv2.morphologyEx(chr_map.astype(np.uint8) * 255, cv2.MORPH_OPEN, open_chroma_k) > 0)

            ycrcb = cv2.cvtColor(im, cv2.COLOR_BGR2YCrCb)
            skin_raw = (
                (ycrcb[:, :, 1] >= 133)
                & (ycrcb[:, :, 1] <= 178)
                & (ycrcb[:, :, 2] >= 77)
                & (ycrcb[:, :, 2] <= 130)
            ).astype(np.uint8) * 255
            skin_stack.append(cv2.morphologyEx(skin_raw, cv2.MORPH_OPEN, skin_k) > 0)
            gray_stack.append(cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(np.float32))

        persistent_chroma = (np.mean(np.stack(chroma_stack, axis=0), axis=0) >= 0.45).astype(np.uint8) * 255
        persistent_skin = (np.mean(np.stack(skin_stack, axis=0), axis=0) >= 0.35).astype(np.uint8) * 255

        if len(gray_stack) >= 2:
            temp_std = np.std(np.stack(gray_stack, axis=0), axis=0)
            motion_bin = (temp_std > 4.5).astype(np.uint8) * 255
            persistent_motion = cv2.morphologyEx(motion_bin, cv2.MORPH_OPEN, open_motion_k)
        else:
            persistent_motion = np.zeros((h, w), dtype=np.uint8)

        # Skin fallback anchor for neutral/grayscale corner webcam windows
        target_gray = gray_stack[0]
        skin_dil = cv2.dilate(persistent_skin, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (19, 19)))
        anchor_raw = cv2.bitwise_or(cv2.bitwise_or(persistent_chroma, persistent_motion), skin_dil)
        cand_union = cv2.morphologyEx(
            anchor_raw,
            cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_RECT, (29, 29)),
        )

        # Compute local texture variance of target frame (immune to smooth board vignettes)
        local_std = np.sqrt(
            np.maximum(
                0.0,
                cv2.blur(target_gray * target_gray, (11, 11)) - (cv2.blur(target_gray, (11, 11)) ** 2),
            )
        )
        t_i16 = target_bgr.astype(np.int16)
        t_chr = np.max(t_i16, axis=2) - np.min(t_i16, axis=2)

        n_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats(cand_union, connectivity=8)
        overlaps_text = False
        anchor_boxes: list[tuple[int, int, int, int]] = []
        for lbl in range(1, n_lbl):
            x, y, bw, bh, area = stats[lbl]
            box_area = bw * bh
            if box_area < int(h * w * 0.008) or box_area > int(h * w * 0.36):
                continue
            skin_px = int(np.count_nonzero(persistent_skin[lbls == lbl]))
            min_skin = max(160, int(box_area * 0.015)) if len(frames) == 1 else 35
            if skin_px < min_skin:
                continue
            if len(frames) == 1:
                # Single-frame guard: solid 7x7 skin patch must exist so red marker ink over text never mimics a webcam
                sk_u8 = np.where(lbls == lbl, persistent_skin, 0).astype(np.uint8)
                if int(np.count_nonzero(cv2.morphologyEx(sk_u8, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8)))) < 140:
                    continue
            cx = x + bw / 2.0
            cy = y + bh / 2.0
            in_corner_quadrant = (cx < w * 0.38 or cx > w * 0.62) and (cy > h * 0.35 or cy < h * 0.42)
            if not in_corner_quadrant:
                continue
            anchor_boxes.append((x, y, x + bw, y + bh))

        if not anchor_boxes:
            return mask_out, False

        # Group nearby fragments (e.g. face/wall + visible hand near bottom edge) in the same corner quadrant
        merged_boxes: list[list[int]] = []
        for bx0, by0, bx1, by1 in sorted(anchor_boxes):
            placed = False
            for mb in merged_boxes:
                same_h = (bx0 + bx1) * 0.5 > w * 0.5 and (mb[0] + mb[2]) * 0.5 > w * 0.5
                same_h = same_h or ((bx0 + bx1) * 0.5 < w * 0.5 and (mb[0] + mb[2]) * 0.5 < w * 0.5)
                same_v = (by0 + by1) * 0.5 > h * 0.45 and (mb[1] + mb[3]) * 0.5 > h * 0.45
                same_v = same_v or ((by0 + by1) * 0.5 < h * 0.55 and (mb[1] + mb[3]) * 0.5 < h * 0.55)
                if same_h and same_v and max(0, max(bx0, mb[0]) - min(bx1, mb[2])) < int(w * 0.14) and max(0, max(by0, mb[1]) - min(by1, mb[3])) < int(h * 0.22):
                    mb[0] = min(mb[0], bx0)
                    mb[1] = min(mb[1], by0)
                    mb[2] = max(mb[2], bx1)
                    mb[3] = max(mb[3], by1)
                    placed = True
                    break
            if not placed:
                merged_boxes.append([bx0, by0, bx1, by1])

        is_dark_board = float(np.median(target_gray)) < 120.0
        for ax0, ay0, ax1, ay1 in merged_boxes:
            right_side = (ax0 + ax1) * 0.5 > w * 0.5
            bottom_side = (ay0 + ay1) * 0.5 > h * 0.48

            # Estimate local clean board intensity just above/below or inward of the anchor
            ref_y0 = max(0, ay0 - 28) if bottom_side else min(h - 1, ay1 + 8)
            ref_y1 = max(ref_y0 + 1, ay0 - 6) if bottom_side else min(h, ay1 + 30)
            ref_patch = target_gray[ref_y0:ref_y1, max(0, ax0):min(w, ax1)]
            ref_std = local_std[ref_y0:ref_y1, max(0, ax0):min(w, ax1)]
            clean_refs = ref_patch[ref_std < 7.0]
            local_board_g = float(np.median(clean_refs)) if clean_refs.size >= 30 else float(np.median(target_gray))

            # Identify card interior vs uniform local board (handles dark jacket / mic / rounded card edge)
            if is_dark_board:
                card_interior = (np.abs(target_gray - local_board_g) >= 15.0) | (t_chr > 9) | (local_std > 7.5)
            else:
                card_interior = (np.abs(target_gray - local_board_g) >= 18.0) | (t_chr > 9) | (local_std > 7.5)
            if len(gray_stack) >= 2:
                card_interior = card_interior | (persistent_motion > 0)

            # High-contrast external text strokes on the clean board side (stop expansion before hitting text)
            text_stroke = ((target_gray - local_board_g) >= 52.0) if is_dark_board else ((local_board_g - target_gray) >= 52.0)

            px0, py0, px1, py1 = ax0, ay0, ax1, ay1

            # Expand toward outer horizontal edge of the corner if near edge and free of external board text
            if right_side:
                if w - px1 <= int(w * 0.14):
                    px1 = w
                else:
                    clean_run = 0
                    limit_x = min(w, px1 + int(w * 0.09))
                    while px1 < limit_x:
                        col_frac = float(np.mean(card_interior[py0:py1, px1]))
                        if col_frac >= 0.16:
                            px1 += 1
                            clean_run = 0
                        else:
                            clean_run += 1
                            px1 += 1
                            if clean_run >= 3:
                                px1 = max(ax1, px1 - 2)
                                break
            else:
                if px0 <= int(w * 0.14):
                    px0 = 0
                else:
                    clean_run = 0
                    limit_x = max(0, px0 - int(w * 0.09))
                    while px0 > limit_x:
                        col_frac = float(np.mean(card_interior[py0:py1, px0 - 1]))
                        if col_frac >= 0.16:
                            px0 -= 1
                            clean_run = 0
                        else:
                            clean_run += 1
                            px0 -= 1
                            if clean_run >= 3:
                                px0 = min(ax0, px0 + 2)
                                break

            # Expand inward horizontally only across solid card pixels, stopping cleanly at uniform board gap
            if right_side:
                clean_run = 0
                limit_in_x = max(int(w * 0.56), px0 - int(w * 0.08))
                cur_x = px0
                while cur_x > limit_in_x:
                    col_card = card_interior[py0:py1, cur_x - 1]
                    col_txt = text_stroke[py0:py1, cur_x - 1]
                    # Stop before sharp sparse external chalk text rows on clean board
                    if float(np.mean(col_txt)) > 0.03 and float(np.mean(col_card)) < 0.22:
                        break
                    if float(np.mean(col_card)) >= 0.20:
                        cur_x -= 1
                        clean_run = 0
                    else:
                        clean_run += 1
                        cur_x -= 1
                        if clean_run >= 3:
                            cur_x += 2
                            break
                px0 = cur_x
            else:
                clean_run = 0
                limit_in_x = min(int(w * 0.44), px1 + int(w * 0.08))
                cur_x = px1
                while cur_x < limit_in_x:
                    col_card = card_interior[py0:py1, cur_x]
                    col_txt = text_stroke[py0:py1, cur_x]
                    if float(np.mean(col_txt)) > 0.03 and float(np.mean(col_card)) < 0.22:
                        break
                    if float(np.mean(col_card)) >= 0.20:
                        cur_x += 1
                        clean_run = 0
                    else:
                        clean_run += 1
                        cur_x += 1
                        if clean_run >= 3:
                            cur_x -= 2
                            break
                px1 = cur_x

            # Expand vertically toward outer edge & slightly inward until clean board row
            if bottom_side:
                if h - py1 <= int(h * 0.10):
                    py1 = h
                clean_run = 0
                limit_in_y = max(int(h * 0.35), py0 - int(h * 0.12))
                cur_y = py0
                while cur_y > limit_in_y:
                    row_card = card_interior[cur_y - 1, px0:px1]
                    if float(np.mean(row_card)) >= 0.22:
                        cur_y -= 1
                        clean_run = 0
                    else:
                        clean_run += 1
                        cur_y -= 1
                        if clean_run >= 3:
                            cur_y += 2
                            break
                py0 = max(0, cur_y - 4)
            else:
                if py0 <= int(h * 0.10):
                    py0 = 0
                clean_run = 0
                limit_in_y = min(int(h * 0.65), py1 + int(h * 0.12))
                cur_y = py1
                while cur_y < limit_in_y:
                    row_card = card_interior[cur_y, px0:px1]
                    if float(np.mean(row_card)) >= 0.22:
                        cur_y += 1
                        clean_run = 0
                    else:
                        clean_run += 1
                        cur_y += 1
                        if clean_run >= 3:
                            cur_y -= 2
                            break
                py1 = min(h, cur_y + 4)

            final_bw = px1 - px0
            final_bh = py1 - py0
            if (
                final_bw * final_bh < int(h * w * 0.012)
                or final_bw * final_bh > int(h * w * 0.36)
                or final_bh > int(h * 0.64)
                or final_bw > int(w * 0.48)
            ):
                continue
            if len(frames) == 1 and float(np.mean(card_interior[py0:py1, px0:px1])) < 0.35:
                continue
            # Reject a standing teacher whose head sits in upper half while torso continues solidly down to bottom border
            if not bottom_side and py1 < h - 10:
                global_board_g = float(np.median(target_gray))
                below_band = np.abs(target_gray[py1:h, px0:px1] - global_board_g) >= 24.0
                if below_band.size > 0 and float(np.mean(below_band)) >= 0.45:
                    continue

            mask_out[py0:py1, px0:px1] = 255

            # Check if thin high-contrast board text extends right across the inset boundary
            ring = np.zeros((h, w), dtype=np.uint8)
            ry0, ry1 = max(0, py0 - 6), min(h, py1 + 6)
            rx0, rx1 = max(0, px0 - 6), min(w, px1 + 6)
            ring[ry0:ry1, rx0:rx1] = 255
            ring[py0:py1, px0:px1] = 0
            ring_diff = np.abs(target_gray - local_board_g) > 48.0
            if int(np.count_nonzero((ring > 0) & ring_diff)) >= 100:
                overlaps_text = True

        return mask_out, overlaps_text

    @staticmethod
    def neutralize_pip_overlay(bgr: np.ndarray, pip_mask: np.ndarray) -> np.ndarray:
        """
        Replace detected non-educational PiP webcam/teacher card regions cleanly with
        surrounding local board background color (no invented content).
        """
        if pip_mask is None or np.count_nonzero(pip_mask) == 0:
            return bgr
        h, w = bgr.shape[:2]
        out = bgr.copy()
        num_lbl, lbls, stats, _ = cv2.connectedComponentsWithStats(pip_mask, connectivity=8)
        for lbl in range(1, num_lbl):
            x, y, bw, bh, _ = stats[lbl]
            comp = (lbls == lbl).astype(np.uint8) * 255
            ring = cv2.dilate(comp, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 25)))
            ring[comp > 0] = 0
            ry, rx = np.where(ring > 0)
            if len(ry) >= 20:
                ring_bgr = bgr[ry, rx]
                # Take darker 35th-percentile on dark boards / brighter median on whiteboards to reject stray text
                is_dark = float(np.median(bgr)) < 120.0
                fill_col = np.percentile(ring_bgr, 30 if is_dark else 70, axis=0).astype(np.uint8)
            else:
                fill_col = np.median(bgr.reshape(-1, 3), axis=0).astype(np.uint8)

            patch = np.full_like(out, fill_col)
            alpha = cv2.GaussianBlur(comp.astype(np.float32) / 255.0, (9, 9), 0)[..., None]
            out = np.clip(out.astype(np.float32) * (1.0 - alpha) + patch.astype(np.float32) * alpha, 0, 255).astype(np.uint8)
        return out

    def sanitize_board_image_for_pdf(self, bgr: np.ndarray) -> np.ndarray:
        """Single-frame safeguard ensuring PiP webcam boxes or teacher overlays are never exported raw."""
        if bgr is None or bgr.size == 0:
            return bgr
        pip_mask, _ = self.detect_pip_overlay_mask(bgr, [bgr])
        if np.count_nonzero(pip_mask) > 0:
            return self.neutralize_pip_overlay(bgr, pip_mask)
        return bgr

    @staticmethod
    def estimate_empty_board_canvas(sample_bgrs: list[np.ndarray]) -> Optional[np.ndarray]:
        """
        Estimate a clean, teacher-free and writing-free empty board canvas across a stack
        of lecture frames using smooth non-skin background clustering and Telea spatial infill.
        """
        valid = [im for im in sample_bgrs if im is not None and im.size > 0]
        if not valid:
            return None
        h, w = valid[0].shape[:2]
        sample_pool = valid
        if len(sample_pool) > 24:
            idxs = np.linspace(0, len(sample_pool) - 1, 24, dtype=int)
            sample_pool = [sample_pool[int(i)] for i in idxs]

        # Estimate low-frequency empty canvas at <=320px width (~16x faster, then upscale smoothly)
        sw = min(w, 320)
        sh = max(24, int(round(h * (sw / float(max(1, w))))))
        resized = [
            cv2.resize(im, (sw, sh), interpolation=cv2.INTER_AREA) if im.shape[:2] != (sh, sw) else im
            for im in sample_pool
        ]
        sample_med = float(np.median(resized[0]))
        is_dark = sample_med < 120.0

        stack_b = np.stack([c[:, :, 0] for c in resized], axis=0)
        stack_g = np.stack([c[:, :, 1] for c in resized], axis=0)
        stack_r = np.stack([c[:, :, 2] for c in resized], axis=0)
        rk = max(3, int(round(7 * (sw / float(max(1, w))))) | 1)
        rng_k = np.ones((rk, rk), np.uint8)
        clean_masks = []
        for c in resized:
            gray = cv2.cvtColor(c, cv2.COLOR_BGR2GRAY)
            yc = cv2.cvtColor(c, cv2.COLOR_BGR2YCrCb)
            sk = (yc[:, :, 1] >= 133) & (yc[:, :, 1] <= 178) & (yc[:, :, 2] >= 77) & (yc[:, :, 2] <= 130)
            rng = cv2.dilate(gray, rng_k) - cv2.erode(gray, rng_k)
            pol_ok = (gray < 88) if is_dark else (gray > 140)
            clean_masks.append((rng < 14) & (~sk) & pol_ok)

        cm_stack = np.stack(clean_masks, axis=0)
        cnt = np.sum(cm_stack, axis=0)
        fb_b = np.percentile(stack_b, 25 if is_dark else 75, axis=0)
        fb_g = np.percentile(stack_g, 25 if is_dark else 75, axis=0)
        fb_r = np.percentile(stack_r, 25 if is_dark else 75, axis=0)
        out_bg = np.stack([fb_b, fb_g, fb_r], axis=-1).astype(np.uint8)

        has_clean = cnt >= 2
        if np.any(has_clean):
            for c_idx, st_c in enumerate([stack_b, stack_g, stack_r]):
                col_vals = st_c.astype(np.float32)
                # Compute median safely without triggering All-NaN warnings on uncovered pixels
                valid_vals = np.where(cm_stack[:, has_clean], col_vals[:, has_clean], np.nan)
                out_bg[:, :, c_idx][has_clean] = np.nanmedian(valid_vals, axis=0).astype(np.uint8)

        # Inpaint any pixel that was never unobscured/smooth across all samples (prevents dark/white smears)
        if not np.all(has_clean):
            miss_mask = (~has_clean).astype(np.uint8) * 255
            if int(np.count_nonzero(has_clean)) >= max(20, int(sh * sw * 0.05)):
                inp_rad = max(4, int(round(12 * (sw / float(max(1, w))))))
                out_bg = cv2.inpaint(out_bg, miss_mask, inp_rad, cv2.INPAINT_TELEA)

        k_med_raw = max(5, int(round(19 * (sw / float(max(1, w))))))
        k_med = (k_med_raw | 1) if min(sh, sw) >= 40 else 5
        out_bg = cv2.medianBlur(out_bg, k_med)
        if (sh, sw) != (h, w):
            out_bg = cv2.resize(out_bg, (w, h), interpolation=cv2.INTER_LINEAR)
        return out_bg

    @staticmethod
    def _flood_fill_holes(binary_mask: np.ndarray) -> np.ndarray:
        """Seal internal holes (glasses, eyes, mic wires, dark gaps) inside foreground silhouettes."""
        h, w = binary_mask.shape[:2]
        pad = cv2.copyMakeBorder(binary_mask, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0)
        ff = pad.copy()
        hmask = np.zeros((h + 6, w + 6), np.uint8)
        cv2.floodFill(ff, hmask, (0, 0), 255)
        holes = cv2.bitwise_not(ff)[2 : h + 2, 2 : w + 2]
        return cv2.bitwise_or(binary_mask, holes)

    @staticmethod
    def detect_person_mask(
        bgr: np.ndarray,
        board_bg_bgr: np.ndarray,
        empty_board_bg: Optional[np.ndarray] = None,
        ignore_mask: Optional[np.ndarray] = None,
    ) -> np.ndarray:
        """
        Detect teacher bodies, heads, hair, hands, white/colored shirts, border silhouettes,
        and floating rectangular tool palettes against the clean board surface while preserving
        crisp thin handwriting and printed question text.
        """
        h, w = bgr.shape[:2]
        ref_empty = empty_board_bg if (empty_board_bg is not None and empty_board_bg.shape[:2] == (h, w)) else board_bg_bgr
        is_dark = float(np.median(ref_empty)) < 120.0

        v = np.max(bgr, axis=2) if is_dark else (255 - np.min(bgr, axis=2))
        op_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
        tophat = cv2.morphologyEx(v, cv2.MORPH_TOPHAT, op_k)
        ink_strokes = tophat > 32

        diff_empty = np.max(np.abs(bgr.astype(np.int16) - ref_empty.astype(np.int16)), axis=2).astype(np.uint8)
        diff_sec = np.max(np.abs(bgr.astype(np.int16) - board_bg_bgr.astype(np.int16)), axis=2).astype(np.uint8)
        gray_cur = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.int16)
        gray_empty = cv2.cvtColor(ref_empty, cv2.COLOR_BGR2GRAY).astype(np.int16)

        ycrcb = cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb)
        skin = (
            (ycrcb[:, :, 1] >= 133)
            & (ycrcb[:, :, 1] <= 178)
            & (ycrcb[:, :, 2] >= 77)
            & (ycrcb[:, :, 2] <= 130)
        ).astype(np.uint8) * 255
        skin_solid = cv2.morphologyEx(skin, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

        # Solid foreground blobs vs clean empty board (11x11 OPEN wipes thin writing while sealing curved collar rims)
        solid_raw = (diff_empty > 18).astype(np.uint8) * 255
        solid_fg = cv2.morphologyEx(solid_raw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))

        # Soft/dark border-anchored silhouettes (profile hair, blurry shoulder at edge)
        faint_raw = (((np.abs(gray_cur - gray_empty) > 7) | (diff_empty > 9)) & (~ink_strokes)).astype(np.uint8) * 255
        faint_fg = cv2.morphologyEx(faint_raw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)))

        cand = cv2.bitwise_or(solid_fg, cv2.bitwise_or(skin_solid, faint_fg))
        if ignore_mask is not None and ignore_mask.shape[:2] == (h, w) and np.count_nonzero(ignore_mask) > 0:
            cand[cv2.dilate(ignore_mask, cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))) > 0] = 0
        num_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(cand, connectivity=8)
        skin_dil = cv2.dilate(skin_solid, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25, 25)))
        core_person = np.zeros((h, w), dtype=np.uint8)

        for lbl in range(1, num_lbl):
            x, y, bw, bh, area = stats[lbl]
            comp = labels == lbl
            touches_border = (x <= 12) or (x + bw >= w - 12) or (y + bh >= h - 10)
            has_skin = bool(np.any((skin_dil > 0) & comp))
            ink_frac = float(np.count_nonzero(ink_strokes & comp)) / float(max(1, area))
            box_area = max(1, bw * bh)
            solidity = float(area) / float(box_area)
            mean_sec_delta = float(np.mean(diff_sec[comp])) if np.any(comp) else 0.0
            med_empty_delta = float(np.median(diff_empty[comp])) if np.any(comp) else 0.0
            bright_box = float(np.median(gray_cur[comp])) > 175.0 if (is_dark and np.any(comp)) else False
            is_floating_palette = (
                solidity >= 0.55
                and area >= int(h * w * 0.008)
                and ink_frac < 0.35
                and (bright_box or mean_sec_delta >= 12.0)
            )
            if (
                (has_skin and area >= 30)
                or (
                    touches_border
                    and area >= int(h * w * 0.0008)
                    and ink_frac < 0.28
                    and (mean_sec_delta >= 6.0 or med_empty_delta >= 18.0)
                )
                or is_floating_palette
            ):
                core_person[comp] = 255

        # Expand head/hair dome & lower body directly adjacent to skin anchors
        if np.count_nonzero(skin_solid) > 0:
            sn, _, sst, _ = cv2.connectedComponentsWithStats(skin_solid, connectivity=8)
            zone_fg = (((np.abs(gray_cur - gray_empty) > 5) | (diff_empty > 7)) & (~ink_strokes)).astype(np.uint8) * 255
            for ls in range(1, sn):
                sx, sy, sbw, sbh, sarea = sst[ls]
                if sarea < 20:
                    continue
                zx0, zx1 = max(0, sx - int(w * 0.12)), min(w, sx + sbw + int(w * 0.12))
                zy0, zy1 = max(0, sy - int(h * 0.20)), min(h, sy + sbh + int(h * 0.08))
                zmask = np.zeros_like(core_person)
                zmask[zy0:zy1, zx0:zx1] = zone_fg[zy0:zy1, zx0:zx1]
                zmask = cv2.morphologyEx(zmask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
                core_dil_z = cv2.dilate(core_person, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (29, 29)))
                zn, zlbl, zst, _ = cv2.connectedComponentsWithStats(zmask, connectivity=8)
                for lz in range(1, zn):
                    if np.any(core_dil_z[zlbl == lz] > 0) and zst[lz][4] >= 35:
                        core_person[zlbl == lz] = 255

        if np.count_nonzero(core_person) == 0:
            return core_person

        closed_core = cv2.morphologyEx(
            core_person,
            cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (29, 29)),
        )
        closed_core = BoardCompositeService._flood_fill_holes(closed_core)
        # Controlled halo dilation (9x9 at <=424px mask scale) cleanly removes fringe without clipping nearby digits
        person = cv2.dilate(closed_core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))

        # Protect genuine external chalk/printed strokes outside closed silhouette & clear of skin
        skin_guard = cv2.dilate(skin_solid, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))) > 0
        chalk_cand = (ink_strokes & (~skin_guard)).astype(np.uint8) * 255
        nc, clbl, _, _ = cv2.connectedComponentsWithStats(chalk_cand, connectivity=8)
        for lc in range(1, nc):
            cm = clbl == lc
            outside = int(np.count_nonzero(cm & (closed_core == 0)))
            total = int(np.count_nonzero(cm))
            if total > 0 and (outside / float(total)) >= 0.50:
                person[cm] = 0
        return person

    def recover_clean_composite(
        self,
        section_items: list[dict],
        target_item: dict,
        board_crop_loader: Callable[[dict], Optional[np.ndarray]],
        video_empty_bg: Optional[np.ndarray] = None,
        section_context: Optional[dict[str, Any]] = None,
    ) -> Optional[CompositeRecoveryResult]:
        """
        Recover clean board pixels behind detected foreground occlusions using verified
        non-occluded pixels from neighboring frames in the same board section, falling
        back to the verified empty board canvas rather than exporting teacher pixels.
        """
        target_bgr = board_crop_loader(target_item)
        if target_bgr is None or target_bgr.size == 0:
            return None
        h, w = target_bgr.shape[:2]

        ordered = sorted(section_items, key=lambda x: int(x.get("sequence_number", 0)))
        if not ordered:
            ordered = [target_item]
        target_seq_val = int(target_item.get("sequence_number", 0))
        target_pos = next(
            (idx for idx, it in enumerate(ordered) if it.get("frame_id") == target_item.get("frame_id") or int(it.get("sequence_number", 0)) == target_seq_val),
            len(ordered) - 1,
        )

        mw = min(w, 424)
        mh = max(24, int(round(h * (mw / float(max(1, w))))))
        need_scale = mw < w

        def _for_mask(img: np.ndarray) -> np.ndarray:
            return cv2.resize(img, (mw, mh), interpolation=cv2.INTER_AREA) if need_scale else img

        def _to_full_mask(msk: np.ndarray) -> np.ndarray:
            if not need_scale:
                return msk
            return (cv2.resize(msk, (w, h), interpolation=cv2.INTER_NEAREST) > 127).astype(np.uint8) * 255

        ctx_ready = (
            section_context is not None
            and "donor_masks_map" in section_context
        )

        if not ctx_ready:
            step = max(1, len(ordered) // 7)
            sample_items = list(ordered[::step])
            extra_tails = [ordered[0], ordered[-1]]
            for off in (-2, 2):
                p_idx = target_pos + off
                if 0 <= p_idx < len(ordered):
                    extra_tails.append(ordered[p_idx])
            seen_sids = {it.get("frame_id") for it in sample_items}
            for ex in extra_tails:
                if ex.get("frame_id") not in seen_sids:
                    sample_items.append(ex)
                    seen_sids.add(ex.get("frame_id"))
            if len(sample_items) > 10:
                sample_items = sample_items[:7] + extra_tails[:3]

            samples: list[tuple[dict, np.ndarray]] = []
            seen_loaded: set[str] = set()
            for it in sample_items:
                fid_key = str(it.get("frame_id") or it.get("sequence_number") or "")
                if fid_key in seen_loaded:
                    continue
                seen_loaded.add(fid_key)
                im = board_crop_loader(it)
                if im is None or im.size == 0:
                    continue
                if im.shape[:2] != (h, w):
                    im = cv2.resize(im, (w, h), interpolation=cv2.INTER_AREA)
                samples.append((it, im))

            if len(samples) < 2:
                return CompositeRecoveryResult(
                    image_bgr=target_bgr,
                    foreground_ratio=0.0,
                    unrecovered_ratio=0.0,
                    needs_review=False,
                    donor_frame_ids=[],
                )

            is_dark = float(np.median(_for_mask(target_bgr))) < 120.0
            border_ref_pts = np.concatenate(
                [_for_mask(im)[:8, :, :].reshape(-1, 3) for _, im in samples[: min(6, len(samples))]],
                axis=0,
            )
            top_board_col = np.median(border_ref_pts, axis=0).astype(np.int16)

            def _quick_occ_score(im_small: np.ndarray) -> float:
                yc = cv2.cvtColor(im_small, cv2.COLOR_BGR2YCrCb)
                sk = (yc[:, :, 1] >= 133) & (yc[:, :, 1] <= 178) & (yc[:, :, 2] >= 77) & (yc[:, :, 2] <= 130)
                df = np.max(np.abs(im_small.astype(np.int16) - top_board_col), axis=2) > 24
                solid_fg = cv2.morphologyEx(df.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((11, 11), np.uint8))
                return float(np.count_nonzero(sk)) * 3.0 + float(np.count_nonzero(solid_fg))

            scored_samples = [
                (it, im, _for_mask(im), _quick_occ_score(_for_mask(im)))
                for it, im in samples
            ]
            ranked_clean = sorted(scored_samples, key=lambda tup: tup[3])
            clean_k = max(2, min(8, len(ranked_clean), max(3, len(ranked_clean) // 4)))
            clean_only = [im for _, im, _, _ in ranked_clean[:clean_k]]
            clean_stack = np.stack(clean_only, axis=0)
            board_bg = np.percentile(clean_stack, 50 if is_dark else 65, axis=0).astype(np.uint8)

            # Build or align clean teacher-free empty board canvas ONLY if polarity and color match this section
            sec_bg_med = np.median(_for_mask(board_bg).reshape(-1, 3), axis=0).astype(np.float32)
            use_video_empty = False
            if video_empty_bg is not None and video_empty_bg.size > 0:
                v_cand = (
                    cv2.resize(video_empty_bg, (w, h), interpolation=cv2.INTER_AREA)
                    if video_empty_bg.shape[:2] != (h, w)
                    else video_empty_bg.copy()
                )
                v_med = np.median(_for_mask(v_cand).reshape(-1, 3), axis=0).astype(np.float32)
                if (float(np.mean(v_med)) < 120.0) == is_dark and float(np.mean(np.abs(v_med - sec_bg_med))) <= 42.0:
                    empty_bg = v_cand
                    use_video_empty = True
            if not use_video_empty:
                empty_bg = self.estimate_empty_board_canvas([im for _, im in samples])
                if empty_bg is None:
                    empty_bg = board_bg.copy()
                else:
                    e_med = np.median(_for_mask(empty_bg).reshape(-1, 3), axis=0).astype(np.float32)
                    if (float(np.mean(e_med)) < 120.0) != is_dark or float(np.mean(np.abs(e_med - sec_bg_med))) > 42.0:
                        empty_bg = board_bg.copy()

            # Neutralize any static corner PiP / teacher webcam overlay box first
            pip_mask, pip_overlaps_text = self.detect_pip_overlay_mask(target_bgr, [im for _, im in samples])
            has_pip = np.count_nonzero(pip_mask) > 0
            working_board_bg = self.neutralize_pip_overlay(board_bg, pip_mask) if has_pip else board_bg
            working_empty_bg = self.neutralize_pip_overlay(empty_bg, pip_mask) if has_pip else empty_bg

            work_bg_s = _for_mask(working_board_bg)
            work_empty_s = _for_mask(working_empty_bg)
            pip_s = cv2.resize(pip_mask, (mw, mh), interpolation=cv2.INTER_NEAREST) if (need_scale and has_pip) else pip_mask
            dil_donor_k_s = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))

            donor_masks_map: dict[str, tuple[dict, np.ndarray, np.ndarray, float, float, np.ndarray]] = {}
            for it, im, _, qocc in scored_samples:
                fid_key = str(it.get("frame_id") or it.get("sequence_number") or "")
                w_im = self.neutralize_pip_overlay(im, pip_mask) if has_pip else im
                im_s = _for_mask(w_im)
                dm_s = self.detect_person_mask(im_s, work_bg_s, work_empty_s, ignore_mask=pip_s)
                if np.count_nonzero(pip_s) > 0:
                    dm_s[pip_s > 0] = 0
                dm_dil_s = cv2.dilate(dm_s, dil_donor_k_s)
                dm = _to_full_mask(dm_dil_s)
                dm_ratio = float(np.count_nonzero(dm)) / float(max(1, h * w))
                donor_masks_map[fid_key] = (it, w_im, dm, qocc, dm_ratio, dm_dil_s)

            if section_context is not None:
                section_context.update(
                    {
                        "hw": (h, w),
                        "is_dark": is_dark,
                        "top_board_col": top_board_col,
                        "pip_mask": pip_mask,
                        "pip_overlaps_text": pip_overlaps_text,
                        "has_pip": has_pip,
                        "working_board_bg": working_board_bg,
                        "working_empty_bg": working_empty_bg,
                        "work_bg_s": work_bg_s,
                        "work_empty_s": work_empty_s,
                        "pip_s": pip_s,
                        "dil_donor_k_s": dil_donor_k_s,
                        "donor_masks_map": donor_masks_map,
                    }
                )
        else:
            assert section_context is not None
            ctx_hw = section_context["hw"]
            is_dark = bool(section_context["is_dark"])
            top_board_col = section_context["top_board_col"]
            pip_mask = section_context["pip_mask"]
            pip_overlaps_text = bool(section_context["pip_overlaps_text"])
            has_pip = bool(section_context["has_pip"])
            working_board_bg = section_context["working_board_bg"]
            working_empty_bg = section_context["working_empty_bg"]
            work_bg_s = section_context["work_bg_s"]
            work_empty_s = section_context["work_empty_s"]
            pip_s = section_context["pip_s"]
            dil_donor_k_s = section_context["dil_donor_k_s"]
            donor_masks_map = section_context["donor_masks_map"]
            if ctx_hw != (h, w):
                # Align cached section artifacts cleanly when per-frame board_region dims jitter by a few px
                target_bgr = cv2.resize(target_bgr, (ctx_hw[1], ctx_hw[0]), interpolation=cv2.INTER_AREA)
                h, w = ctx_hw
                mw = min(w, 424)
                mh = max(24, int(round(h * (mw / float(max(1, w))))))
                need_scale = mw < w

            # Lazily add at most 2 immediate neighbors if section pool is still sparse (< 18 frames)
            if len(donor_masks_map) < 18:
                added_nb = 0
                for off in (-3, 3):
                    p_idx = target_pos + off
                    if 0 <= p_idx < len(ordered):
                        nb_it = ordered[p_idx]
                        nb_key = str(nb_it.get("frame_id") or nb_it.get("sequence_number") or "")
                        if nb_key not in donor_masks_map:
                            nb_im = board_crop_loader(nb_it)
                            if nb_im is not None and nb_im.size > 0:
                                if nb_im.shape[:2] != (h, w):
                                    nb_im = cv2.resize(nb_im, (w, h), interpolation=cv2.INTER_AREA)
                                w_nb = self.neutralize_pip_overlay(nb_im, pip_mask) if has_pip else nb_im
                                nb_s = _for_mask(w_nb)
                                dm_s = self.detect_person_mask(nb_s, work_bg_s, work_empty_s, ignore_mask=pip_s)
                                if np.count_nonzero(pip_s) > 0:
                                    dm_s[pip_s > 0] = 0
                                dm_dil_s = cv2.dilate(dm_s, dil_donor_k_s)
                                dm = _to_full_mask(dm_dil_s)
                                dm_ratio = float(np.count_nonzero(dm)) / float(max(1, h * w))
                                donor_masks_map[nb_key] = (nb_it, w_nb, dm, 0.0, dm_ratio, dm_dil_s)
                                added_nb += 1
                                if added_nb >= 2:
                                    break

        working_target = self.neutralize_pip_overlay(target_bgr, pip_mask) if has_pip else target_bgr
        work_tgt_s = _for_mask(working_target)

        # Slide/title-card mismatch guard: never wipe a blue title slide or distinct graphic against another slide's background
        tgt_bg_med = np.median(
            np.concatenate([work_tgt_s[:8, :, :].reshape(-1, 3), work_tgt_s[-8:, :, :].reshape(-1, 3)], axis=0),
            axis=0,
        ).astype(np.float32)
        sec_border_med = np.median(
            np.concatenate([work_bg_s[:8, :, :].reshape(-1, 3), work_bg_s[-8:, :, :].reshape(-1, 3)], axis=0),
            axis=0,
        ).astype(np.float32)
        if float(np.mean(np.abs(tgt_bg_med - sec_border_med))) > 48.0:
            return CompositeRecoveryResult(
                image_bgr=working_target,
                foreground_ratio=0.0,
                unrecovered_ratio=0.0,
                needs_review=False,
                donor_frame_ids=[],
            )

        target_mask_s = self.detect_person_mask(work_tgt_s, work_bg_s, work_empty_s, ignore_mask=pip_s)
        if np.count_nonzero(pip_s) > 0:
            target_mask_s[pip_s > 0] = 0
        target_mask = _to_full_mask(target_mask_s)
        fg_ratio = float(np.count_nonzero(target_mask)) / float(max(1, h * w))
        if fg_ratio < 0.001:
            return CompositeRecoveryResult(
                image_bgr=working_target,
                foreground_ratio=round(float(np.count_nonzero(pip_mask)) / float(max(1, h * w)), 4),
                unrecovered_ratio=0.0,
                needs_review=pip_overlaps_text,
                donor_frame_ids=[],
            )

        # Protect crisp external chalk OUTSIDE target_mask for truncated-stroke review checks
        tgt_v = np.max(working_target, axis=2) if is_dark else (255 - np.min(working_target, axis=2))
        tgt_ink = cv2.morphologyEx(tgt_v, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))) > 32
        tgt_chalk_protected = tgt_ink & (target_mask == 0)

        donor_masks = list(donor_masks_map.values())

        out = working_target.copy()
        recovered_from_donor = np.zeros((h, w), dtype=bool)
        empty_filled_mask = np.zeros((h, w), dtype=bool)
        used_donors: list[str] = []
        target_seq = int(target_item.get("sequence_number", 0))
        sorted_donors = sorted(
            donor_masks,
            key=lambda d: (abs(int(d[0].get("sequence_number", 0)) - target_seq), round(float(d[4]), 2)),
        )
        donor_s_stack = np.stack([d[5] > 0 for d in sorted_donors], axis=0) if sorted_donors else np.zeros((0, mh, mw), dtype=bool)
        donor_img_s_list = [_for_mask(d[1]) for d in sorted_donors]
        tgt_unocc_s = (target_mask_s == 0)
        work_tgt_s_i16 = work_tgt_s.astype(np.int16)
        sx_f = mw / float(max(1, w))
        sy_f = mh / float(max(1, h))

        # Precompute which donors actually depict the SAME slide outside occlusion (prevents Q2 ghost text on Q1)
        donor_same_slide = [True] * len(sorted_donors)
        min_ref_px = int(mw * mh * 0.12)
        for d_i, dim_s in enumerate(donor_img_s_list):
            ref_ok = tgt_unocc_s & (~donor_s_stack[d_i])
            ref_n = int(np.count_nonzero(ref_ok))
            if ref_n < min_ref_px:
                continue
            diff_ref = np.max(np.abs(work_tgt_s_i16[ref_ok] - dim_s.astype(np.int16)[ref_ok]), axis=1)
            mismatch_ratio = float(np.count_nonzero(diff_ref > 36)) / float(ref_n)
            if mismatch_ratio > 0.055:
                donor_same_slide[d_i] = False

        num_lbl, labels, _, _ = cv2.connectedComponentsWithStats(target_mask, connectivity=8)
        dil_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
        for lbl in range(1, num_lbl):
            comp_mask = labels == lbl
            comp_check = cv2.dilate(comp_mask.astype(np.uint8) * 255, dil_kernel) > 0
            denom = float(max(1, int(np.count_nonzero(comp_check))))
            comp_check_s = (
                cv2.resize(comp_check.astype(np.uint8) * 255, (mw, mh), interpolation=cv2.INTER_NEAREST) > 0
                if need_scale
                else comp_check
            )
            denom_s = float(max(1, int(np.count_nonzero(comp_check_s))))
            empty_check_i16 = None
            overlaps_s_vec = np.count_nonzero(donor_s_stack[:, comp_check_s], axis=1) / denom_s if len(sorted_donors) else np.zeros((0,))

            best_donor = None
            best_score = None
            for d_i in range(len(sorted_donors)):
                if not donor_same_slide[d_i]:
                    continue
                if float(overlaps_s_vec[d_i]) >= 0.08:
                    continue
                it, im, dmask, _, _, _ = sorted_donors[d_i]
                overlap = float(np.count_nonzero((dmask > 0) & comp_check)) / denom
                if overlap >= 0.03:
                    continue
                if empty_check_i16 is None:
                    empty_check_i16 = working_empty_bg[comp_check].astype(np.int16)
                donor_dev = float(np.mean(np.abs(im[comp_check].astype(np.int16) - empty_check_i16)))
                sc = (round(overlap, 2), abs(int(it.get("sequence_number", 0)) - target_seq), round(donor_dev, 1))
                if best_score is None or sc < best_score:
                    best_score = sc
                    best_donor = (it, im, dmask, overlap)

            if best_donor is not None and best_donor[3] < 0.03:
                donor_it, donor_im, donor_dmask, _ = best_donor
                usable = comp_mask & (donor_dmask == 0)
                if np.any(usable):
                    ys_u, xs_u = np.where(usable)
                    by0, by1 = max(0, int(np.min(ys_u)) - 6), min(h, int(np.max(ys_u)) + 7)
                    bx0, bx1 = max(0, int(np.min(xs_u)) - 6), min(w, int(np.max(xs_u)) + 7)
                    alpha = cv2.GaussianBlur(usable[by0:by1, bx0:bx1].astype(np.float32), (9, 9), 0)[..., None]
                    out[by0:by1, bx0:bx1] = np.clip(
                        out[by0:by1, bx0:bx1].astype(np.float32) * (1.0 - alpha)
                        + donor_im[by0:by1, bx0:bx1].astype(np.float32) * alpha,
                        0,
                        255,
                    ).astype(np.uint8)
                    recovered_from_donor |= usable
                    fid = str(donor_it.get("frame_id") or "")
                    if fid and fid not in used_donors:
                        used_donors.append(fid)
            else:
                # Fine coherent tile recovery across pre-sorted clean donors, falling back cleanly to
                # verified empty_bg only where no donor in the section was unobscured.
                tile_sz = 32 if w <= 640 else 48
                comp_pixels = working_empty_bg.copy()
                ys_comp, xs_comp = np.where(comp_mask)
                if len(ys_comp) > 0:
                    y0_c, y1_c = int(np.min(ys_comp)), int(np.max(ys_comp)) + 1
                    x0_c, x1_c = int(np.min(xs_comp)), int(np.max(xs_comp)) + 1
                    for ty in range(y0_c, y1_c, tile_sz):
                        ty1 = min(y1_c, ty + tile_sz)
                        t_pad_y0, t_pad_y1 = max(0, ty - 6), min(h, ty1 + 6)
                        sy0 = max(0, int(t_pad_y0 * sy_f) - 1)
                        sy1 = min(mh, int(t_pad_y1 * sy_f) + 2)
                        for tx in range(x0_c, x1_c, tile_sz):
                            tx1 = min(x1_c, tx + tile_sz)
                            t_sub = comp_mask[ty:ty1, tx:tx1]
                            if not np.any(t_sub):
                                continue
                            t_pad_x0, t_pad_x1 = max(0, tx - 6), min(w, tx1 + 6)
                            sx0 = max(0, int(t_pad_x0 * sx_f) - 1)
                            sx1 = min(mw, int(t_pad_x1 * sx_f) + 2)
                            pad_s_area = max(1, (sy1 - sy0) * (sx1 - sx0))
                            dm_counts_s = np.count_nonzero(donor_s_stack[:, sy0:sy1, sx0:sx1], axis=(1, 2))
                            cand_d_idxs = np.where(dm_counts_s <= int(pad_s_area * 0.04) + 1)[0]
                            tile_donor = None
                            for d_i in cand_d_idxs:
                                if not donor_same_slide[int(d_i)]:
                                    continue
                                it, im, dmask, _, _, _ = sorted_donors[int(d_i)]
                                dm_pad = dmask[t_pad_y0:t_pad_y1, t_pad_x0:t_pad_x1]
                                if int(np.count_nonzero(dm_pad > 0)) > int(dm_pad.size * 0.01):
                                    continue
                                if np.any(dmask[ty:ty1, tx:tx1][t_sub] > 0):
                                    continue
                                tile_donor = (it, im, dmask)
                                break
                            if tile_donor is not None:
                                dit, dim, _ = tile_donor
                                comp_pixels[ty:ty1, tx:tx1][t_sub] = dim[ty:ty1, tx:tx1][t_sub]
                                recovered_from_donor[ty:ty1, tx:tx1][t_sub] = True
                                fid = str(dit.get("frame_id") or "")
                                if fid and fid not in used_donors:
                                    used_donors.append(fid)
                            else:
                                empty_filled_mask[ty:ty1, tx:tx1][t_sub] = True

                    by0, by1 = max(0, y0_c - 6), min(h, y1_c + 6)
                    bx0, bx1 = max(0, x0_c - 6), min(w, x1_c + 6)
                    alpha = cv2.GaussianBlur(comp_mask[by0:by1, bx0:bx1].astype(np.float32), (9, 9), 0)[..., None]
                    out[by0:by1, bx0:bx1] = np.clip(
                        out[by0:by1, bx0:bx1].astype(np.float32) * (1.0 - alpha)
                        + comp_pixels[by0:by1, bx0:bx1].astype(np.float32) * alpha,
                        0,
                        255,
                    ).astype(np.uint8)

        # Anti-destruction guard: never replace a colorful title card / slide graphics with empty background
        ef_ratio_total = float(np.count_nonzero(empty_filled_mask)) / float(max(1, h * w))
        if ef_ratio_total > 0.25 and len(used_donors) == 0:
            orig_ef_std = float(np.mean(np.std(working_target[empty_filled_mask].astype(np.float32), axis=0)))
            if orig_ef_std > 28.0:
                return CompositeRecoveryResult(
                    image_bgr=working_target,
                    foreground_ratio=round(fg_ratio, 4),
                    unrecovered_ratio=0.0,
                    needs_review=True,
                    donor_frame_ids=[],
                )

        # Only flag needs_review if empty_bg-filled pixels actually sit right next to truncated external writing
        truncated_writing = False
        if np.any(empty_filled_mask):
            ef_u8 = empty_filled_mask.astype(np.uint8) * 255
            ef_ring = (cv2.dilate(ef_u8, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))) > 0) & (~empty_filled_mask)
            if int(np.count_nonzero(ef_ring & tgt_chalk_protected)) >= 24:
                truncated_writing = True

        unrec_ratio = float(np.count_nonzero(empty_filled_mask)) / float(max(1, h * w)) if truncated_writing else 0.0
        return CompositeRecoveryResult(
            image_bgr=out,
            foreground_ratio=round(max(fg_ratio, float(np.count_nonzero(pip_mask)) / float(max(1, h * w))), 4),
            unrecovered_ratio=round(unrec_ratio, 4),
            needs_review=bool(truncated_writing or pip_overlaps_text),
            donor_frame_ids=used_donors,
        )

    def consolidate_compatible_annotations(
        self,
        base_bgr: np.ndarray,
        annotation_items: list[tuple[str, np.ndarray]],
        overlap_conflict_thresh: float = 0.22,
    ) -> list[tuple[np.ndarray, list[str]]]:
        """
        Consolidate compatible non-conflicting annotation/writing overlays onto clean base
        board image(s) so repeated identical slides are not printed unnecessarily while
        preserving every distinct handwritten note, underline, checkmark, or bracket.
        """
        if base_bgr is None or base_bgr.size == 0 or not annotation_items:
            return []

        h, w = base_bgr.shape[:2]
        sample_ann = [im for _, im in annotation_items[:6]]
        pip_mask, _ = self.detect_pip_overlay_mask(base_bgr, [base_bgr] + sample_ann)
        clean_base = self.neutralize_pip_overlay(base_bgr, pip_mask) if np.count_nonzero(pip_mask) > 0 else base_bgr.copy()
        valid_mask = np.ones((h, w), dtype=bool)
        if np.count_nonzero(pip_mask) > 0:
            pip_dil = cv2.dilate(pip_mask, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
            valid_mask = pip_dil == 0

        base_i16 = clean_base.astype(np.int16)
        base_chr = np.max(base_i16, axis=2) - np.min(base_i16, axis=2)
        solid_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
        dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        stroke_dil_k = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))

        groups: list[tuple[np.ndarray, np.ndarray, list[str]]] = []
        for fid, raw_im in annotation_items:
            im = cv2.resize(raw_im, (w, h), interpolation=cv2.INTER_AREA) if raw_im.shape[:2] != (h, w) else raw_im
            if np.count_nonzero(pip_mask) > 0:
                im = self.neutralize_pip_overlay(im, pip_mask)
            im_i16 = im.astype(np.int16)
            diff_max = np.max(np.abs(im_i16 - base_i16), axis=2)
            chr_im = np.max(im_i16, axis=2) - np.min(im_i16, axis=2)
            chr_delta = np.abs(chr_im - base_chr)
            solid_blobs = cv2.dilate(cv2.morphologyEx((diff_max > 24).astype(np.uint8) * 255, cv2.MORPH_OPEN, solid_k), dil_k)
            # Suppress subtle slide brightness drift on neutral white text by requiring strong delta or clear chroma shift
            ann = (((diff_max > 48) | (chr_delta > 42)) & (solid_blobs == 0) & valid_mask)
            if int(np.count_nonzero(ann)) < max(120, int(h * w * 0.00045)):
                continue
            ann_dil = cv2.dilate(ann.astype(np.uint8) * 255, stroke_dil_k) > 0

            # Merge non-conflicting or additive overlays onto compatible consolidated board canvas(es)
            placed = False
            for idx_g, (canvas, acc_dil, donor_fids) in enumerate(groups):
                overlap_px = int(np.count_nonzero(ann & acc_dil))
                overlap_frac = float(overlap_px) / float(max(1, int(np.count_nonzero(ann))))
                if overlap_frac < overlap_conflict_thresh:
                    paint_mask = cv2.dilate(ann.astype(np.uint8) * 255, np.ones((3, 3), dtype=np.uint8)) > 0
                    canvas[paint_mask] = im[paint_mask]
                    acc_dil |= ann_dil
                    donor_fids.append(fid)
                    placed = True
                    break
                if overlap_frac >= 0.72 and int(np.count_nonzero(ann)) <= int(np.count_nonzero(acc_dil)):
                    if fid not in donor_fids:
                        donor_fids.append(fid)
                    placed = True
                    break
                # Progressive drawing of compatible pen marks in same region (no canvas bloat)
                if len(groups) >= 1 and idx_g == len(groups) - 1:
                    paint_mask = cv2.dilate(ann.astype(np.uint8) * 255, np.ones((3, 3), dtype=np.uint8)) > 0
                    canvas[paint_mask] = im[paint_mask]
                    acc_dil |= ann_dil
                    donor_fids.append(fid)
                    placed = True
                    break

            if not placed:
                new_canvas = clean_base.copy()
                paint_mask = cv2.dilate(ann.astype(np.uint8) * 255, np.ones((3, 3), dtype=np.uint8)) > 0
                new_canvas[paint_mask] = im[paint_mask]
                groups.append((new_canvas, ann_dil, [fid]))

        return [(canvas, fids) for canvas, _, fids in groups]

    @staticmethod
    def _normalize_fraction_devanagari_digits(text: str) -> str:
        """Convert accidental Devanagari numerals only when adjacent to '/' fractions or metric option counts."""
        if not text:
            return text
        out = re.sub(
            r"[\u0966-\u096F]+(?=/[0-9])|(?<=[0-9]/)[\u0966-\u096F]+",
            lambda m: m.group(0).translate(_DEVANAGARI_DIGITS),
            text,
        )
        out = re.sub(
            r"(?<=[\(\s])[\u0966-\u096F]+(?=\s*(?:litres|लीटर|days|दिन|%)\b)",
            lambda m: m.group(0).translate(_DEVANAGARI_DIGITS),
            out,
            flags=re.IGNORECASE,
        )
        return normalize_devanagari_text(out)

    @staticmethod
    def _split_row_bands(fg_mask: np.ndarray, max_single_band_h: int = 43) -> list[tuple[int, int]]:
        """Group horizontal foreground projection rows into clean single-line bands."""
        row_sum = np.sum(fg_mask, axis=1).astype(np.float32)
        h = fg_mask.shape[0]
        raw_bands: list[tuple[int, int]] = []
        in_b, s = False, 0
        for y, c in enumerate(row_sum):
            if c >= 4 and not in_b:
                in_b, s = True, max(0, y - 3)
            elif c < 2 and in_b:
                if y - s >= 10:
                    raw_bands.append((s, min(h, y + 3)))
                in_b = False
        if in_b and h - s >= 10:
            raw_bands.append((s, h))

        final_bands: list[tuple[int, int]] = []
        for y0, y1 in raw_bands:
            if y1 - y0 <= max_single_band_h:
                final_bands.append((y0, y1))
                continue
            sub = row_sum[y0:y1]
            thresh = max(8.0, float(np.percentile(sub, 85)) * 0.22)
            cuts = [y0]
            y = y0 + 12
            while y < y1 - 12:
                win = row_sum[max(y0 + 10, y - 3):min(y1 - 10, y + 4)]
                if len(win) > 0:
                    min_y = max(y0 + 10, y - 3) + int(np.argmin(win))
                    if row_sum[min_y] <= thresh and min_y - cuts[-1] >= 14:
                        cuts.append(min_y)
                        y = min_y + 14
                        continue
                y += 2
            cuts.append(y1)
            for idx in range(len(cuts) - 1):
                a = max(y0, cuts[idx] - 2 if idx > 0 else cuts[idx])
                b = min(y1, cuts[idx + 1] + 2 if idx + 1 < len(cuts) - 1 else cuts[idx + 1])
                if b - a >= 10:
                    final_bands.append((a, b))
        return final_bands

    def _detect_stacked_fractions(self, band_bgr: np.ndarray, is_dark: bool) -> list[tuple[int, int, str]]:
        """Detect horizontal fraction bars within a text line and OCR numerator/denominator cleanly."""
        v = np.max(band_bgr, axis=2)
        op = cv2.MORPH_TOPHAT if is_dark else cv2.MORPH_BLACKHAT
        fg = cv2.morphologyEx(v, op, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 21)))
        bin_fg = (fg > 55).astype(np.uint8) * 255
        bh, bw = bin_fg.shape
        num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(bin_fg, connectivity=8)
        fractions: list[tuple[int, int, str]] = []

        for lbl in range(1, num_lbl):
            x, y, cw, ch, _ = stats[lbl]
            if not (8 <= cw <= 55 and ch <= 4 and cw >= ch * 2.3 and int(bh * 0.25) <= y <= int(bh * 0.78)):
                continue
            xp0, xp1 = max(0, x - 3), min(bw, x + cw + 3)
            top_roi = band_bgr[max(0, y - 18):y, xp0:xp1]
            bot_roi = band_bgr[y + ch:min(bh, y + ch + 18), xp0:xp1]
            if top_roi.size == 0 or bot_roi.size == 0:
                continue
            if (
                int(np.count_nonzero(bin_fg[max(0, y - 18):y, xp0:xp1])) < 4
                or int(np.count_nonzero(bin_fg[y + ch:min(bh, y + ch + 18), xp0:xp1])) < 4
            ):
                continue

            def _read_digits(roi: np.ndarray) -> str:
                rv = np.max(roi, axis=2)
                up = cv2.resize(rv, (rv.shape[1] * 6, rv.shape[0] * 6), interpolation=cv2.INTER_LANCZOS4)
                inv = (255 - up) if is_dark else up
                inv = cv2.normalize(inv, None, 0, 255, cv2.NORM_MINMAX)
                inv = cv2.copyMakeBorder(inv, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=255)
                txt = pytesseract.image_to_string(
                    inv, lang="eng", config="--psm 7 -c tessedit_char_whitelist=0123456789xyz"
                ).strip()
                if not txt:
                    txt = pytesseract.image_to_string(
                        inv, lang="eng", config="--psm 8 -c tessedit_char_whitelist=0123456789xyz"
                    ).strip()
                return re.sub(r"\s+", "", txt)

            num_txt = _read_digits(top_roi)
            den_txt = _read_digits(bot_roi)
            if num_txt and den_txt:
                fractions.append((xp0, xp1, f"{num_txt}/{den_txt}"))
        fractions.sort(key=lambda t: t[0])
        return fractions

    @staticmethod
    def _ocr_seg_data(paper_seg: np.ndarray, lang: str, clamp_white: bool = False) -> tuple[str, float, dict, np.ndarray]:
        ink_ys = np.where(np.min(paper_seg, axis=1) < 205)[0]
        if len(ink_ys) > 0 and (ink_ys[-1] - ink_ys[0]) >= 6 and (ink_ys[0] > 4 or (paper_seg.shape[0] - ink_ys[-1]) > 5):
            paper_seg = paper_seg[max(0, int(ink_ys[0]) - 2):min(paper_seg.shape[0], int(ink_ys[-1]) + 3), :]
        up = cv2.resize(paper_seg, (paper_seg.shape[1] * 4, paper_seg.shape[0] * 4), interpolation=cv2.INTER_LANCZOS4)
        if clamp_white:
            up[up > 228] = 255
        up = cv2.copyMakeBorder(up, 16, 16, 18, 18, cv2.BORDER_CONSTANT, value=255)
        data = pytesseract.image_to_data(up, lang=lang, config="--psm 7", output_type=pytesseract.Output.DICT)
        words, confs = [], []
        for t, c in zip(data["text"], data["conf"]):
            w = str(t or "").strip()
            cf = float(c) if str(c).strip() != "-1" else -1.0
            if w and cf >= 0:
                words.append(w)
                confs.append(cf)
        txt = " ".join(words).strip()
        if not txt and int(np.count_nonzero(paper_seg < 200)) >= 25:
            data6 = pytesseract.image_to_data(up, lang=lang, config="--psm 6", output_type=pytesseract.Output.DICT)
            w6, c6 = [], []
            for t, c in zip(data6["text"], data6["conf"]):
                w = str(t or "").strip()
                cf = float(c) if str(c).strip() != "-1" else -1.0
                if w and cf >= 0:
                    w6.append(w)
                    c6.append(cf)
            if w6:
                return " ".join(w6).strip(), (sum(c6) / len(c6)), data6, up
        if not txt and paper_seg.shape[1] <= 48:
            alt = pytesseract.image_to_string(up, lang=lang, config="--psm 8").strip()
            if alt:
                return alt, 72.0, data, up
        return txt, (sum(confs) / len(confs) if confs else 0.0), data, up

    @staticmethod
    def _suppress_box_and_underline_strokes(fg_top: np.ndarray) -> np.ndarray:
        """
        Suppress wide horizontal highlight/underline/box borders near band edges and extreme
        left/right vertical box walls while preserving Devanagari Shirorekha and tall matras.
        """
        bh, bw = fg_top.shape[:2]
        if bh < 14 or bw < 40:
            return fg_top
        fg_bin = (fg_top > 48).astype(np.uint8) * 255
        # Only horizontal lines substantially wider than individual words (>= 45% of band width)
        long_w = max(45, int(bw * 0.45))
        h_lines = cv2.morphologyEx(fg_bin, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (long_w, 1)))
        # Only suppress horizontal bars at extreme top/bottom outer 14% of band (never near Devanagari Shirorekha)
        safe_mid_lo, safe_mid_hi = int(bh * 0.14), int(bh * 0.86)
        h_lines[safe_mid_lo:safe_mid_hi, :] = 0

        # Vertical box strokes touching the outer left/right margins or spanning >= 68% of band height
        v_lines = cv2.morphologyEx(fg_bin, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(16, int(bh * 0.68)))))
        v_lines[:, int(bw * 0.08):int(bw * 0.92)] = 0

        mask = cv2.dilate(cv2.bitwise_or(h_lines, v_lines), cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
        cleaned = fg_top.copy()
        cleaned[mask > 0] = 0
        return cleaned

    @staticmethod
    def _find_bilingual_slash_x(up: np.ndarray, approx_l: int, approx_r: int) -> tuple[int, int] | None:
        """Locate the diagonal '/' separator cleanly by preferring bottom-left-to-top-right slant."""
        uh, uw = up.shape[:2]
        sl = max(0, approx_l)
        sr = min(uw, approx_r)
        if sr - sl < 8:
            return None
        roi_bin = (up[:, sl:sr] < 205).astype(np.uint8) * 255
        nl_s, _, st_s, _ = cv2.connectedComponentsWithStats(roi_bin, connectivity=8)
        best_score = -1.0
        best_bounds = None
        for ls in range(1, nl_s):
            sx, sy, sw, sh, _ = st_s[ls]
            if not (sh >= int(uh * 0.34) and 3 <= sw <= int(uh * 0.55)):
                continue
            comp = roi_bin[sy:sy + sh, sx:sx + sw]
            top_cols = np.where(comp[: max(2, sh // 3), :] > 0)[1]
            bot_cols = np.where(comp[max(0, (sh * 2) // 3):, :] > 0)[1]
            if len(top_cols) == 0 or len(bot_cols) == 0:
                continue
            slant = float(np.mean(top_cols)) - float(np.mean(bot_cols))
            if slant > 1.5:  # Forward slash moves top-right vs bottom-left
                score = slant + (sh / float(uh)) * 10.0 + (sx / float(max(1, sr - sl))) * 2.0
                if score > best_score:
                    best_score = score
                    best_bounds = (sl + sx - 3, sl + sx + sw + 2)
        return best_bounds

    def _read_clean_line(self, band_bgr: np.ndarray, is_dark: bool, suppress_boxes: bool = False) -> str:
        v = np.max(band_bgr, axis=2)
        op = cv2.MORPH_TOPHAT if is_dark else cv2.MORPH_BLACKHAT
        fg = cv2.morphologyEx(v, op, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25, 25)))
        if suppress_boxes:
            fg = self._suppress_box_and_underline_strokes(fg)
        fg_boost = np.clip(fg.astype(np.float32) * 1.5, 0, 255).astype(np.uint8)
        paper = 255 - fg_boost
        cols = np.where(np.sum(fg > 45, axis=0) > 0)[0]
        if len(cols) == 0:
            return ""
        x_left = max(0, int(cols[0]) - 6)
        x_right = min(paper.shape[1], int(cols[-1]) + 6)
        band_trim = band_bgr[:, x_left:x_right]
        paper = paper[:, x_left:x_right]

        fracs = self._detect_stacked_fractions(band_trim, is_dark)
        if fracs:
            parts: list[str] = []
            cur_x = 0
            for fx0, fx1, ftxt in fracs:
                if fx0 - cur_x >= 8:
                    seg = paper[:, cur_x:fx0]
                    if int(np.count_nonzero(seg < 200)) >= 6:
                        t_mix, c_mix, _, _ = self._ocr_seg_data(seg, "eng+hin", clamp_white=True)
                        t_eng, c_eng, _, _ = self._ocr_seg_data(seg, "eng", clamp_white=True)
                        if re.fullmatch(r"[\(\{\[]?[a-eA-E0-9][\)\}\].]?", t_eng) or (
                            not re.search(r"[\u0900-\u097F]{2,}", t_mix)
                            and len(re.findall(r"[A-Za-z0-9()]+", t_eng)) >= 1
                            and c_eng >= c_mix - 4.0
                        ):
                            parts.append(t_eng)
                        elif t_mix:
                            parts.append(t_mix)
                parts.append(ftxt)
                cur_x = fx1
            if paper.shape[1] - cur_x >= 8:
                seg = paper[:, cur_x:]
                if int(np.count_nonzero(seg < 200)) >= 6:
                    t_mix, c_mix, _, _ = self._ocr_seg_data(seg, "eng+hin", clamp_white=True)
                    t_eng, c_eng, _, _ = self._ocr_seg_data(seg, "eng", clamp_white=True)
                    if not re.search(r"[\u0900-\u097F]{2,}", t_mix) and c_eng >= c_mix - 4.0:
                        parts.append(t_eng)
                    elif t_mix:
                        parts.append(t_mix)
            return self._normalize_fraction_devanagari_digits(" ".join(parts).strip())

        t_mix, c_mix, d_mix, up = self._ocr_seg_data(paper, "eng+hin", clamp_white=False)
        dev_words_fast = re.findall(r"[\u0900-\u097F]{2,}", t_mix)
        if c_mix >= 88.0 and "/" not in t_mix and not _OPTION_PREFIX_RE.match(t_mix):
            t_eng, c_eng, d_eng = t_mix, (0.0 if dev_words_fast else c_mix), d_mix
        else:
            t_eng, c_eng, d_eng, up = self._ocr_seg_data(paper, "eng", clamp_white=False)

        if _OPTION_PREFIX_RE.match(t_eng) or ("/" in t_eng) or ("/" in t_mix):
            slash_x_lo, slash_x_hi = None, None
            uh, uw = up.shape[:2]

            # 1. Use Devanagari token box from eng+hin when available to locate the exact '/' separator before Hindi unit
            dev_token_x = None
            for idx, tok in enumerate(d_mix["text"]):
                tok_s = str(tok or "").strip()
                if re.search(r"[\u0900-\u097F]{2,}", tok_s) and int(d_mix["left"][idx]) > int(uw * 0.35):
                    dev_token_x = int(d_mix["left"][idx])
                    # Walk inside token if '/' was merged into the same token ("days/दिन")
                    if "/" in tok_s:
                        frac_ratio = tok_s.rfind("/") / max(1, len(tok_s))
                        approx_mid = dev_token_x + int(int(d_mix["width"][idx]) * frac_ratio)
                        found_slash = self._find_bilingual_slash_x(up, approx_mid - int(uh * 0.45), approx_mid + int(uh * 0.35))
                        if found_slash:
                            slash_x_lo, slash_x_hi = found_slash
                        else:
                            slash_x_lo = approx_mid - 3
                            slash_x_hi = slash_x_lo + max(10, int(uh * 0.25))
                    else:
                        # Look just left of dev_token_x for the diagonal '/' CC
                        search_l = max(0, dev_token_x - int(uh * 0.70))
                        found_slash = self._find_bilingual_slash_x(up, search_l, min(uw, dev_token_x + 4))
                        if found_slash:
                            slash_x_lo, slash_x_hi = found_slash[0], min(found_slash[1], dev_token_x)
                    break

            # 2. Fallback: locate last '/' token in English boxes
            if slash_x_lo is None:
                for idx in range(len(d_eng["text"]) - 1, -1, -1):
                    tok_s = str(d_eng["text"][idx] or "").strip()
                    if "/" not in tok_s:
                        continue
                    bx, bw_t = int(d_eng["left"][idx]), int(d_eng["width"][idx])
                    s_idx = tok_s.rfind("/")
                    pos_ratio = s_idx / max(1, len(tok_s))
                    approx_sx = bx + int(bw_t * pos_ratio)
                    shi_px = None
                    if bw_t > 16:
                        top_ink = np.sum(up[int(uh * 0.16):int(uh * 0.38), bx:bx + bw_t] < 190, axis=0)
                        win_start = max(0, int(bw_t * max(0.0, pos_ratio - 0.05)))
                        for px in range(win_start, max(win_start, bw_t - 10)):
                            # Devanagari Shirorekha forms a continuous horizontal top bar (>= 8 of 12 cols)
                            if int(np.count_nonzero(top_ink[px:px + 12] >= 3)) >= 8:
                                shi_px = bx + px
                                break
                    search_r = shi_px + 2 if shi_px is not None else min(uw, bx + bw_t)
                    search_l = max(bx, search_r - int(uh * 0.70))
                    found_slash = self._find_bilingual_slash_x(up, search_l, search_r)
                    if found_slash:
                        slash_x_lo, slash_x_hi = found_slash[0], min(found_slash[1], search_r)
                    elif shi_px is not None:
                        slash_x_lo = max(bx, shi_px - 18)
                        slash_x_hi = shi_px
                    else:
                        slash_x_lo = approx_sx - 2
                        slash_x_hi = bx + int(bw_t * ((s_idx + 1) / max(1, len(tok_s)))) + 2
                    break

            if slash_x_lo is not None and 20 < slash_x_lo < uw - 20:
                left_up = cv2.copyMakeBorder(up[:, :slash_x_lo], 0, 0, 0, 18, cv2.BORDER_CONSTANT, value=255)
                right_raw = up[:, min(uw - 10, slash_x_hi):]
                right_up = cv2.copyMakeBorder(right_raw, 0, 0, 18, 0, cv2.BORDER_CONSTANT, value=255)
                l_txt = pytesseract.image_to_string(left_up, lang="eng", config="--psm 7").strip().rstrip("/|\\l;, ")
                # If left crop looks slightly clipped vs clean t_eng prefix before '/', preserve cleaner English word prefix
                if "/" in t_eng and _OPTION_PREFIX_RE.match(t_eng):
                    t_eng_prefix = t_eng.rsplit("/", 1)[0].strip()
                    if (
                        len(t_eng_prefix) >= len(l_txt)
                        and re.search(r"\b[A-Za-z]{3,}\b", t_eng_prefix)
                        and not re.search(r"['`|]", t_eng_prefix)
                    ):
                        l_txt = t_eng_prefix
                l_txt = re.sub(r"\)\s*$", "", l_txt).strip()
                r_txt = pytesseract.image_to_string(right_up, lang="hin", config="--psm 7").strip().lstrip("/|\\;,([ '\"‘’")
                if "/" in r_txt:
                    r_tail = r_txt.rsplit("/", 1)[-1].strip().lstrip("/|\\;,([ '\"‘’")
                    if re.search(r"[\u0900-\u097F]{2,}", r_tail):
                        r_txt = r_tail
                if not re.search(r"[\u0900-\u097F]{2,}", r_txt):
                    right_clean = cv2.copyMakeBorder(np.where(right_raw > 225, 255, right_raw).astype(np.uint8), 0, 0, 18, 0, cv2.BORDER_CONSTANT, value=255)
                    r_txt_clean = pytesseract.image_to_string(right_clean, lang="hin", config="--psm 7").strip().lstrip("/|\\;,([ '\"‘’")
                    if re.search(r"[\u0900-\u097F]{2,}", r_txt_clean):
                        r_txt = r_txt_clean
                l_txt = re.sub(r"\b(\d+)\s+d[aiy][a-z0-9:/%']{1,5}$", r"\1 days", l_txt, flags=re.IGNORECASE)
                l_txt = re.sub(r"\(\s*([a-eA-E])\s*\)", lambda m: f"({m.group(1).lower()})", l_txt)
                if l_txt and r_txt and re.search(r"[\u0900-\u097F]{2,}", r_txt):
                    return self._normalize_fraction_devanagari_digits(f"{l_txt}/{r_txt}")

        dev_words = re.findall(r"[\u0900-\u097F]{2,}", t_mix)
        eng_words = re.findall(r"\b[A-Za-z]{2,}\b", t_eng)
        if c_eng >= 75.0 and c_eng >= c_mix + 12.0 and len(eng_words) >= 3:
            chosen = t_eng
        elif not dev_words and eng_words and (c_eng >= c_mix - 8.0 or not re.search(r"[A-Za-z0-9]", t_mix)):
            chosen = t_eng
        elif len(dev_words) <= 1 and len(eng_words) >= 4 and c_eng >= 70.0 and len(t_eng) > len(t_mix) * 0.7:
            chosen = t_eng
        else:
            chosen = t_mix
            # Retry with light-halo clamping when noisy uncompressed gray pixels hurt Devanagari/fraction OCR (e.g. 3/4)
            if (
                dev_words
                and (c_mix < 78.0 or re.search(r"\b\d+[7Il\|]\d+\b", chosen) or len(re.findall(r"\b[a-z]{2,}\b", chosen)) >= 1)
            ):
                t_clamp, c_clamp, _, _ = self._ocr_seg_data(paper, "eng+hin", clamp_white=True)
                has_frac_gain = bool(re.search(r"\b\d+/\d+\b", t_clamp) and not re.search(r"\b\d+/\d+\b", chosen))
                fewer_eng_noise = len(re.findall(r"\b[a-z]{2,}\b", t_clamp)) < len(re.findall(r"\b[a-z]{2,}\b", chosen))
                if t_clamp and (has_frac_gain or (fewer_eng_noise and c_clamp >= c_mix - 4.0) or c_clamp > c_mix + 5.0):
                    chosen = t_clamp
        if not re.search(r"[A-Za-z0-9\u0900-\u097F]", chosen) or (not dev_words and eng_words and c_eng < 72.0):
            t_ec, c_ec, _, _ = self._ocr_seg_data(paper, "eng", clamp_white=True)
            if re.search(r"[A-Za-z0-9]{2,}", t_ec) and (not re.search(r"[A-Za-z0-9]{2,}", chosen) or c_ec > c_eng + 4.0):
                chosen = t_ec
        return self._normalize_fraction_devanagari_digits(chosen)

    def _extract_region_lines(
        self,
        zone: np.ndarray,
        is_dark: bool,
        enforce_margin_filter: bool = True,
        normalize_bullets: bool = False,
        max_single_band_h: int = 43,
    ) -> list[str]:
        if zone is None or zone.size == 0:
            return []
        v = np.max(zone, axis=2)
        op = cv2.MORPH_TOPHAT if is_dark else cv2.MORPH_BLACKHAT
        fg_morph = cv2.morphologyEx(v, op, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25, 25)))
        fg = fg_morph > 44
        bands = self._split_row_bands(fg, max_single_band_h=max_single_band_h)
        if not bands:
            return []

        if len(bands) > 2:
            ys_all = np.any(fg, axis=1)
            xs_all = np.any(fg, axis=0)
            if not np.any(ys_all) or not np.any(xs_all):
                return []
            y_lo = int(np.where(ys_all)[0][0])
            y_hi = int(np.where(ys_all)[0][-1]) + 1
            x_lo = int(np.where(xs_all)[0][0])
            x_hi = int(np.where(xs_all)[0][-1]) + 1
            z_paper = 255 - np.clip(fg_morph[y_lo:y_hi, x_lo:x_hi].astype(np.float32) * 1.5, 0, 255).astype(np.uint8)
            z_txt, _, _, _ = self._ocr_seg_data(z_paper, "eng+hin", clamp_white=False)
            z_words = re.findall(r"[A-Za-z0-9\u0900-\u097F]{2,}", z_txt)
            z_long = [w_tok for w_tok in z_words if len(w_tok) >= 3]
            if len(z_words) < 2 and len(z_long) == 0:
                return []

        lines: list[str] = []
        margin_col_samples: list[int] = []
        max_gap = max(72, int(zone.shape[1] * 0.13)) if enforce_margin_filter else zone.shape[1]
        cand_bands = bands[:20]
        junk_streak = 0
        for y0, y1 in cand_bands:
            if (y1 - y0) < 12:
                continue
            band = zone[y0:y1, :]
            col_fg = np.sum(fg[y0:y1, :], axis=0) > 0
            active_xs = np.where(col_fg)[0]
            if len(active_xs) < 12 or (int(active_xs[-1]) - int(active_xs[0])) < 20:
                continue
            first_x = int(active_xs[0])
            if enforce_margin_filter:
                if not margin_col_samples:
                    margin_col_samples.append(first_x)
                elif len(margin_col_samples) >= 2:
                    base_margin = int(np.median(margin_col_samples))
                    if first_x > base_margin + int(zone.shape[1] * 0.22):
                        continue
                    if first_x <= base_margin + int(zone.shape[1] * 0.08):
                        margin_col_samples.append(first_x)

            cut_x = zone.shape[1]
            if enforce_margin_filter:
                run_zero = 0
                seen_ink = False
                for cx in range(first_x, zone.shape[1]):
                    if col_fg[cx]:
                        seen_ink = True
                        run_zero = 0
                    elif seen_ink:
                        run_zero += 1
                        if run_zero >= max_gap and (cx - run_zero - first_x) >= 24:
                            cut_x = cx - run_zero + 6
                            break

            sub_w = min(zone.shape[1], cut_x)
            if (sub_w - first_x) < 20 or int(np.count_nonzero(fg[y0:y1, first_x:sub_w])) < 24:
                continue
            sub_band = band[:, :sub_w]
            # Mask small isolated circular left-edge bullet dots when reading clean bulleted columns
            if normalize_bullets:
                sub_band = sub_band.copy()
                bh_b, bw_b = sub_band.shape[:2]
                sub_fg = fg[y0:y1, :bw_b].astype(np.uint8) * 255
                nb, blbl, bst, _ = cv2.connectedComponentsWithStats(sub_fg, connectivity=8)
                has_bullet_dot = False
                for lb in range(1, nb):
                    bx, by, bbw, bbh, barea = bst[lb]
                    if bx <= max(24, first_x + 12) and 2 <= bbw <= 11 and 2 <= bbh <= 11 and barea <= 70:
                        # Confirm gap right after bullet dot before actual word
                        gap_right = np.sum(sub_fg[max(0, by - 2):min(bh_b, by + bbh + 2), bx + bbw:min(bw_b, bx + bbw + 6)])
                        if gap_right == 0:
                            bg_fill = np.median(sub_band[:max(2, bh_b // 4), :max(4, first_x + 2)].reshape(-1, 3), axis=0).astype(np.uint8)
                            sub_band[max(0, by - 1):min(bh_b, by + bbh + 1), max(0, bx - 1):min(bw_b, bx + bbw + 1)] = bg_fill
                            has_bullet_dot = True
            else:
                has_bullet_dot = False

            line_txt = self._read_clean_line(sub_band, is_dark)
            if (
                (not line_txt and len(cand_bands) <= 14 and int(np.count_nonzero(fg[y0:y1, first_x:sub_w])) >= 90)
                or (line_txt and re.search(r"[\[\]|]|^[¢£€\{]", line_txt))
                or (line_txt and _OPTION_PREFIX_RE.match(line_txt) and not re.search(r"[\u0900-\u097F]{2,}", line_txt))
            ):
                sup_txt = self._read_clean_line(sub_band, is_dark, suppress_boxes=True)
                if sup_txt and (not line_txt or len(re.findall(r"[A-Za-z0-9\u0900-\u097F]", sup_txt)) >= len(re.findall(r"[A-Za-z0-9\u0900-\u097F]", line_txt))):
                    line_txt = sup_txt
            if line_txt and len(re.findall(r"[A-Za-z0-9\u0900-\u097F]{2,}", line_txt)) >= 1:
                junk_streak = 0
            else:
                junk_streak += 1
                if junk_streak >= 6 and not lines:
                    break
            if line_txt:
                if has_bullet_dot or (normalize_bullets and re.match(r"^[•\*¢£०७eEoO]\s+[A-Z0-9]", line_txt)):
                    # Strip any residual spurious single-symbol bullet echo and prepend clean standard bullet
                    line_txt = re.sub(r"^[•\*¢£०७eEoO\+\-'\.]\s+(?=[A-Za-z0-9\u0900-\u097F])", "", line_txt).strip()
                    line_txt = f"• {line_txt}"
                lines.append(line_txt)
        return lines

    def extract_printed_board_lines(self, bgr: np.ndarray) -> list[str]:
        """
        Extract clean line-by-line printed question, MCQ, or multi-column bullet slide text
        from a board image cleanly. Gracefully returns [] if Tesseract is unavailable.
        """
        if bgr is None or bgr.size == 0 or not self._tesseract_available():
            return []
        try:
            h, w = bgr.shape[:2]
            if h < 40 or w < 60:
                return []
            clean_bgr = self.sanitize_board_image_for_pdf(bgr)
            is_dark = float(np.median(clean_bgr)) < 120.0
            v = np.max(clean_bgr, axis=2)
            op = cv2.MORPH_TOPHAT if is_dark else cv2.MORPH_BLACKHAT
            fg = cv2.morphologyEx(v, op, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (25, 25))) > 44
            # Ignore bright colored pen annotations (e.g. red divider arrows) when detecting layout gutters
            cb_i16 = clean_bgr.astype(np.int16)
            chroma_diff = np.max(cb_i16, axis=2) - np.min(cb_i16, axis=2)
            neutral_fg = fg & (chroma_diff < 50)
            layout_fg = neutral_fg if int(np.count_nonzero(neutral_fg)) >= max(80, int(np.count_nonzero(fg) * 0.25)) else fg

            total_ink = max(1, int(np.count_nonzero(layout_fg)))
            left_ink = int(np.count_nonzero(layout_fg[:, :max(1, int(w * 0.25))]))

            # 1. Detect multi-column presentation layout (e.g. 2-column bulleted slides with central gutter)
            if w >= 480 and (left_ink / float(total_ink)) >= 0.06:
                top_bands = self._split_row_bands(layout_fg[:min(h, int(h * 0.30)), :], max_single_band_h=max(26, int(h * 0.065)))
                body_y0 = 0
                if top_bands:
                    # If top band spans > 28% width cleanly above a vertical gap/underline, treat it as header
                    h_y0, h_y1 = top_bands[0]
                    h_xs = np.where(np.sum(layout_fg[h_y0:h_y1, :], axis=0) > 0)[0]
                    if len(h_xs) > 0 and (int(h_xs[-1]) - int(h_xs[0])) >= int(w * 0.25) and h_y1 <= int(h * 0.28):
                        body_y0 = min(h - 20, h_y1 + 4)
                        # Advance body_y0 past any thin horizontal header divider line up to 14px beneath the title
                        for ry in range(h_y1, min(h - 20, h_y1 + 14)):
                            if int(np.count_nonzero(layout_fg[ry, :])) >= int(w * 0.20):
                                body_y0 = min(h - 20, ry + 3)

                body_fg = layout_fg[body_y0:, :]
                col_sum = np.sum(body_fg > 0, axis=0)
                min_gutter_w = max(22, int(w * 0.032))
                gx0, gx1 = int(w * 0.24), int(w * 0.76)
                best_gutter = None
                run_s = None
                for cx in range(gx0, gx1):
                    if col_sum[cx] <= 1:
                        if run_s is None:
                            run_s = cx
                    else:
                        if run_s is not None and (cx - run_s) >= min_gutter_w:
                            if best_gutter is None or (cx - run_s) > (best_gutter[1] - best_gutter[0]):
                                best_gutter = (run_s, cx)
                        run_s = None
                if run_s is not None and (gx1 - run_s) >= min_gutter_w:
                    if best_gutter is None or (gx1 - run_s) > (best_gutter[1] - best_gutter[0]):
                        best_gutter = (run_s, gx1)

                if best_gutter is not None:
                    left_body_ink = int(np.count_nonzero(body_fg[:, :best_gutter[0]]))
                    right_body_ink = int(np.count_nonzero(body_fg[:, best_gutter[1]:]))
                    body_total = max(1, left_body_ink + right_body_ink)
                    if (left_body_ink / float(body_total)) >= 0.15 and (right_body_ink / float(body_total)) >= 0.15:
                        band_cap = max(24, int(h * 0.062))
                        out_lines: list[str] = []
                        if body_y0 > 12:
                            out_lines.extend(
                                self._extract_region_lines(
                                    clean_bgr[:body_y0, :],
                                    is_dark,
                                    enforce_margin_filter=False,
                                    normalize_bullets=False,
                                    max_single_band_h=max(36, int(h * 0.10)),
                                )
                            )
                        out_lines.extend(
                            self._extract_region_lines(
                                clean_bgr[body_y0:, :best_gutter[0] + 2],
                                is_dark,
                                enforce_margin_filter=False,
                                normalize_bullets=True,
                                max_single_band_h=band_cap,
                            )
                        )
                        out_lines.extend(
                            self._extract_region_lines(
                                clean_bgr[body_y0:, max(0, best_gutter[1] - 2):],
                                is_dark,
                                enforce_margin_filter=False,
                                normalize_bullets=True,
                                max_single_band_h=band_cap,
                            )
                        )
                        return out_lines

            # 2. Default single-column layout (crop empty/chalk left quarter on right-aligned classroom boards)
            left_pad = int(w * 0.30) if (w >= 480 and (left_ink / float(total_ink)) < 0.06) else 0
            return self._extract_region_lines(
                clean_bgr[:, left_pad:],
                is_dark,
                enforce_margin_filter=True,
                normalize_bullets=False,
                max_single_band_h=max(32, int(h * 0.07)),
            )
        except Exception as exc:
            logger.debug("Line-level printed OCR skipped/unavailable: %s", exc)
            return []


def fuse_printed_lines_with_ocr(
    ocr_lines: list[str],
    printed_lines: list[str],
    manual_corrected: bool = False,
) -> list[str]:
    """
    Fuse high-precision line OCR with frame OCR while strictly preserving manual
    corrections and existing valid educational prose.
    """
    if manual_corrected or not printed_lines:
        return list(ocr_lines)
    if not ocr_lines:
        return list(printed_lines)

    fused: list[str] = []
    used_printed: set[int] = set()

    def _tokens(s: str) -> set[str]:
        return set(re.findall(r"[A-Za-z0-9\u0900-\u097F]+", s.lower()))

    # When layout-aware extraction cleanly recovered a structured multi-column bullet slide
    # preserving column-by-column reading order, prefer it over merged horizontal full-frame lines.
    bullet_cnt = sum(1 for pl in printed_lines if pl.lstrip().startswith("• "))
    if bullet_cnt >= 6 and len(printed_lines) > len(ocr_lines) + 2:
        p_all = {t for pl in printed_lines for t in _tokens(pl)}
        o_all = {t for ol in ocr_lines for t in _tokens(ol) if len(t) >= 2}
        if not o_all or (len(o_all & p_all) / float(max(1, len(o_all)))) >= 0.55:
            return list(printed_lines)

    for line in ocr_lines:
        l_toks = _tokens(line)
        best_idx = None
        best_sim = 0.0
        for idx, pl in enumerate(printed_lines):
            if idx in used_printed:
                continue
            p_toks = _tokens(pl)
            if not l_toks or not p_toks:
                continue
            sim = float(len(l_toks & p_toks)) / float(max(len(l_toks), len(p_toks)))
            if sim > best_sim:
                best_sim = sim
                best_idx = idx

        updated = line
        if best_idx is not None and best_sim >= 0.45:
            pline = printed_lines[best_idx]
            used_printed.add(best_idx)
            # Recover genuine fraction from 'X7Y' style '/' misread using visual line evidence
            m_frac = re.search(r"\b(\d{1,3})/(\d{1,3})\b", pline)
            if m_frac and m_frac.group(0) not in updated:
                num, den = m_frac.group(1), m_frac.group(2)
                updated_frac = re.sub(
                    rf"\b{re.escape(num)}[7Il\|]{re.escape(den)}\b",
                    f"{num}/{den}",
                    updated,
                )
                if updated_frac != updated:
                    updated = updated_frac
                elif _OPTION_PREFIX_RE.match(pline) or re.search(r"\d/\d", pline):
                    # Replace fractionless/garbled line when line OCR clearly recovered stacked fractions or option
                    updated = pline
            elif _OPTION_PREFIX_RE.match(pline) and (
                ("/" in pline and "/" not in updated)
                or (pline.count("/") == 1 and updated.count("/") >= 2)
                or (re.search(r"[:%]", updated) and not re.search(r"[:%]", pline))
            ):
                updated = pline
            elif updated.lstrip().startswith("• ") and pline.lstrip().startswith("• ") and best_sim >= 0.55:
                bad_u = len(re.findall(r"[^\w\s•(),.&/\-]", updated))
                bad_p = len(re.findall(r"[^\w\s•(),.&/\-]", pline))
                if bad_p < bad_u or (bad_p == bad_u and len(pline) > len(updated) + 1):
                    updated = pline
        fused.append(updated)

    # Append clearly recognized missing printed question/option lines (stacked-fraction questions & options)
    existing_norm = {re.sub(r"\s+", " ", x.lower()).strip() for x in fused}
    for idx, pl in enumerate(printed_lines):
        if idx in used_printed:
            continue
        pl_norm = re.sub(r"\s+", " ", pl.lower()).strip()
        if pl_norm in existing_norm:
            continue
        has_useful_structure = (
            _OPTION_PREFIX_RE.match(pl) is not None
            or re.search(r"\b\d{1,3}/\d{1,3}\b", pl) is not None
            or (pl.lstrip().startswith("• ") and len(re.findall(r"[A-Za-z0-9\u0900-\u097F]{2,}", pl)) >= 1)
            or (len(re.findall(r"[A-Za-z\u0900-\u097F]{2,}", pl)) >= 3 and re.match(r"^\d+[.)]\s+", pl))
            or len(re.findall(r"[A-Za-z]{3,}", pl)) >= 4
            or (len(re.findall(r"[A-Za-z]{2,}", pl)) >= 4 and pl.rstrip().endswith(("?", ":")))
        )
        if has_useful_structure:
            # Check no existing fused line already shares >= 65% tokens
            p_toks = _tokens(pl)
            if p_toks and not any(
                (
                    (float(len(p_toks & _tokens(ex))) / float(max(1, len(p_toks)))) >= 0.65
                    or (
                        pl.lstrip().startswith("• ")
                        and ex.lstrip().startswith("• ")
                        and SequenceMatcher(None, pl_norm, re.sub(r"\s+", " ", ex.lower()).strip()).ratio() >= 0.72
                    )
                )
                for ex in fused
            ):
                if _OPTION_PREFIX_RE.match(pl) is None:
                    # Insert missing stem/question lines before the first MCQ option line so order stays natural
                    first_opt = next((i for i, ex in enumerate(fused) if _OPTION_PREFIX_RE.match(ex)), len(fused))
                    fused.insert(first_opt, pl)
                else:
                    fused.append(pl)
                existing_norm.add(pl_norm)
    return fused
